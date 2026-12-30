# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath, PureWindowsPath
from threading import Event, Thread
from typing import TYPE_CHECKING, Literal

from fsq_agent._capability_bootstrap import build_capability_registry
from fsq_agent._workspace_paths import resolve_workspace_cases_path
from fsq_agent.case_dsl import FsqCaseLoader, FsqExecutableStepAdapter
from fsq_agent.core import CapabilityRegistry, EvidenceRecorder, HarnessInterface, RuntimeSecretStore, StepRunner, StepSequenceRunner
from fsq_agent.models import (
    DEFAULT_ON_CASE_COMPLETE_TIMEOUT_SECONDS,
    DEFAULT_ON_CASE_START_TIMEOUT_SECONDS,
    CapabilityRegistrySnapshot,
    ConfigurationError,
    ExecutableStep,
    FsqCase,
    FsqCaseConfig,
    FsqCaseHook,
    FsqCaseHookAction,
    FsqIsolationMode,
    PostActionDelaySettings,
    ReportArtifact,
    RunExecutionContext,
    RunnerEvent,
    RunnerStepResult,
    SourceRef,
    StepPhaseReport,
)
from fsq_agent.report import CoreEvidenceReportGenerator

from .runs import RunLifecycleService, RunSource, transition_run

if TYPE_CHECKING:
    from fsq_agent.config import Settings

LifecyclePhase = Literal["onCaseStart", "case", "onCaseComplete"]
ResolveSteps = Callable[[list[ExecutableStep], FsqCase], list[ExecutableStep]]
CancellationCheck = Callable[[], None]
CasePathValidator = Callable[[Path], None]
logger = logging.getLogger(__name__)
_PHASE_LABELS = {
    "onCaseStart": "before case",
    "case": "main case",
    "onCaseComplete": "after case",
}
_HOOKS_PREFIX = "@hooks/"
_SHELL_HOOKS_DISABLED_MESSAGE = (
    "Shell lifecycle hooks (runShell) are disabled on host direct runs by default for safety. "
    "Re-run with --allow-shell-hooks to authorize host shell execution, or run inside Windows Sandbox (--sandbox wsb)."
)


def is_wsb_guest_environment(env: Mapping[str, str] | None = None) -> bool:
    """Return True when running inside a Windows Sandbox guest (FSQ_SANDBOX=wsb)."""
    source = os.environ if env is None else env
    return source.get("FSQ_SANDBOX", "").strip().casefold() == "wsb"


def resolve_allow_shell_hooks(explicit: bool | None = None, *, env: Mapping[str, str] | None = None) -> bool:
    """Resolve effective runShell authorization: explicit flag > WSB guest default (True) > host default (False)."""
    if explicit is not None:
        return bool(explicit)
    return is_wsb_guest_environment(env)


def resolve_effective_isolation(
    case_isolation: FsqIsolationMode | None = None,
    platform_isolation: FsqIsolationMode | None = None,
) -> FsqIsolationMode:
    """Resolve effective Case isolation: Case header > fsq.yaml platform > default 'clean'."""
    if case_isolation is not None:
        return case_isolation
    if platform_isolation is not None:
        return platform_isolation
    return "clean"


def create_case_profile_dir(case_id: str) -> Path:
    """Allocate one unique temporary profile directory for an isolated ('clean') Case."""
    slug = re.sub(r"[^a-z0-9]+", "-", case_id.casefold()).strip("-")[:32] or "case"
    return Path(tempfile.mkdtemp(prefix=f"fsq-profile-{slug}-")).resolve()


def _make_writable_and_retry(func: Callable[..., object], path: str, _exc_info: object) -> None:
    target = Path(path)
    with suppress(OSError):
        mode = stat.S_IWRITE | stat.S_IREAD | (stat.S_IEXEC if target.is_dir() else 0)
        target.chmod(mode)
    func(path)


def cleanup_case_profile_dir(
    profile_dir: Path | None,
    *,
    max_attempts: int = 6,
    base_delay_seconds: float = 0.15,
    max_total_wait_seconds: float = 2.8,
) -> tuple[bool, str | None]:
    """Remove a Case temporary profile directory with bounded exponential-backoff retries.

    Tolerates transient Windows file locks (e.g. ``WinError 32`` / ``WinError 5`` / ``EACCES`` / ``EBUSY``)
    while browser background processes finish exiting. Never raises; returns ``(True, None)`` on success
    or ``(False, error_message)`` on failure.
    """
    if profile_dir is None or not profile_dir.exists():
        return True, None
    last_error: OSError | None = None
    attempts = max(1, max_attempts)
    waited_seconds = 0.0
    for attempt in range(attempts):
        if not profile_dir.exists():
            return True, None
        try:
            shutil.rmtree(profile_dir, onerror=_make_writable_and_retry)
        except FileNotFoundError:
            return True, None
        except OSError as exc:
            last_error = exc
            if attempt + 1 < attempts and base_delay_seconds > 0 and max_total_wait_seconds > 0:
                remaining = max_total_wait_seconds - waited_seconds
                if remaining > 0:
                    delay = min(base_delay_seconds * (2**attempt), remaining)
                    time.sleep(delay)
                    waited_seconds += delay
        else:
            return True, None
    detail = f"{type(last_error).__name__}: {last_error}" if last_error is not None else "unknown error"
    return False, detail


def configure_harness_isolation(
    harness: object,
    *,
    isolation: FsqIsolationMode,
    profile_dir: Path | None,
) -> None:
    targets = [harness]
    driver = getattr(harness, "driver", None)
    if driver is not None and driver is not harness:
        targets.append(driver)
    for target in targets:
        configure_isolation = getattr(target, "configure_case_isolation", None)
        if callable(configure_isolation):
            configure_isolation(isolation)
            break
    for target in targets:
        configure_profile = getattr(target, "configure_case_profile_dir", None)
        if callable(configure_profile):
            configure_profile(profile_dir)
            break


_configure_harness_isolation = configure_harness_isolation


def _dedupe_hooks(hooks: list[FsqCaseHook]) -> list[FsqCaseHook]:
    seen: set[str] = set()
    result: list[FsqCaseHook] = []
    for hook in hooks:
        key = json.dumps(hook.model_dump(mode="json", by_alias=True), sort_keys=True, ensure_ascii=False)
        if key not in seen:
            seen.add(key)
            result.append(hook)
    return result


def merge_platform_case_lifecycle(base: object, platform_lifecycle: object | None) -> object:
    """Merge fsq.yaml platform caseLifecycle into Settings.case_lifecycle without duplicating hooks."""
    if platform_lifecycle is None:
        return base
    base_start = list(getattr(base, "on_case_start", []) or [])
    base_complete = list(getattr(base, "on_case_complete", []) or [])
    plat_start = list(getattr(platform_lifecycle, "on_case_start", []) or [])
    plat_complete = list(getattr(platform_lifecycle, "on_case_complete", []) or [])
    return base.model_copy(  # type: ignore[attr-defined]
        update={
            "on_case_start": _dedupe_hooks([*base_start, *plat_start]),
            "on_case_complete": _dedupe_hooks([*plat_complete, *base_complete]),
        }
    )


def _default_hook_timeout_seconds(phase: LifecyclePhase) -> float:
    if phase == "onCaseComplete":
        return DEFAULT_ON_CASE_COMPLETE_TIMEOUT_SECONDS
    return DEFAULT_ON_CASE_START_TIMEOUT_SECONDS


def resolve_project_root_for_hooks(
    *,
    case_path: Path | None = None,
    cases_dir: Path | None = None,
    project_root: Path | None = None,
) -> Path:
    """Resolve <project-root> for @hooks/ lookup and shell hook cwd."""
    if project_root is not None:
        return project_root.resolve()
    start = case_path.parent if case_path is not None else (cases_dir if cases_dir is not None else Path.cwd())
    current = start.resolve()
    for directory in (current, *current.parents):
        if (directory / "fsq.yaml").is_file():
            return directory
        if directory.name == "fsq-tests":
            return directory.parent
        if (directory / ".git").exists():
            return directory
    return (cases_dir or start).resolve()


@dataclass(frozen=True)
class LifecycleExecutionRequest:
    case_path: Path
    case: FsqCase
    settings: Settings
    harness: HarnessInterface
    output_dir: Path
    run_id: str
    registry: CapabilityRegistry
    registry_snapshot: CapabilityRegistrySnapshot
    resolve_steps: ResolveSteps
    post_action_delay_seconds: PostActionDelaySettings | None = None
    runtime_secret_store: RuntimeSecretStore | None = None
    recorder: EvidenceRecorder | None = None
    resolved_steps_by_path: dict[Path, list[ExecutableStep]] | None = None
    cases_by_path: dict[Path, FsqCase] | None = None
    cancellation_check: CancellationCheck | None = None
    execution_context: RunExecutionContext | None = None
    on_step_complete: Callable[[RunnerStepResult], None] | None = None
    allow_shell_hooks: bool | None = None
    project_root: Path | None = None
    platform_isolation: FsqIsolationMode | None = None


@dataclass(frozen=True)
class LifecycleExecutionResult:
    report: ReportArtifact


class LifecycleExecutionService:
    def __init__(self, *, runner: Callable[..., ReportArtifact] | None = None) -> None:
        self._runner = runner or run_strict_lifecycle_case

    def collect_cases(
        self,
        *,
        case_path: Path,
        case: FsqCase,
        settings: Settings,
        validate_case_path: CasePathValidator | None = None,
        project_root: Path | None = None,
        allow_shell_hooks: bool | None = None,
    ) -> list[tuple[Path, FsqCase]]:
        return collect_strict_lifecycle_cases(
            case_path=case_path,
            case=case,
            settings=settings,
            validate_case_path=validate_case_path,
            project_root=project_root,
            allow_shell_hooks=allow_shell_hooks,
        )

    def execute(self, request: LifecycleExecutionRequest) -> LifecycleExecutionResult:
        return LifecycleExecutionResult(report=self._runner(**request.__dict__))


def run_strict_lifecycle_case(
    *,
    case_path: Path,
    case: FsqCase,
    settings: Settings,
    harness: HarnessInterface,
    output_dir: Path,
    run_id: str,
    registry: CapabilityRegistry,
    registry_snapshot: CapabilityRegistrySnapshot,
    resolve_steps: ResolveSteps,
    post_action_delay_seconds: PostActionDelaySettings | None = None,
    runtime_secret_store: RuntimeSecretStore | None = None,
    recorder: EvidenceRecorder | None = None,
    resolved_steps_by_path: dict[Path, list[ExecutableStep]] | None = None,
    cases_by_path: dict[Path, FsqCase] | None = None,
    cancellation_check: CancellationCheck | None = None,
    execution_context: RunExecutionContext | None = None,
    on_step_complete: Callable[[RunnerStepResult], None] | None = None,
    allow_shell_hooks: bool | None = None,
    project_root: Path | None = None,
    platform_isolation: FsqIsolationMode | None = None,
) -> ReportArtifact:
    lifecycle_recorder = recorder
    executor = _StrictLifecycleExecutor(
        case_path=case_path.resolve(),
        case=case,
        settings=settings,
        harness=harness,
        output_dir=output_dir,
        run_id=run_id,
        registry=registry,
        registry_snapshot=registry_snapshot,
        post_action_delay_seconds=post_action_delay_seconds,
        runtime_secret_store=runtime_secret_store,
        recorder=lifecycle_recorder,
        resolve_steps=resolve_steps,
        resolved_steps_by_path=resolved_steps_by_path or {},
        cases_by_path=cases_by_path or {case_path.resolve(): case},
        cancellation_check=cancellation_check or _no_op,
        execution_context=execution_context,
        on_step_complete=on_step_complete,
        allow_shell_hooks=allow_shell_hooks,
        project_root=project_root,
        platform_isolation=platform_isolation,
    )
    return executor.run()


def collect_strict_lifecycle_cases(
    *,
    case_path: Path,
    case: FsqCase,
    settings: Settings,
    validate_case_path: CasePathValidator | None = None,
    project_root: Path | None = None,
    allow_shell_hooks: bool | None = None,
) -> list[tuple[Path, FsqCase]]:
    cases: list[tuple[Path, FsqCase]] = []
    loader = FsqCaseLoader()
    resolved_project_root = resolve_project_root_for_hooks(case_path=case_path, cases_dir=settings.cases.dir, project_root=project_root)
    shell_allowed = resolve_allow_shell_hooks(allow_shell_hooks)

    def collect(current_path: Path, current_case: FsqCase, stack: tuple[Path, ...], *, include_config: bool) -> None:
        resolved_path = current_path.resolve()
        if validate_case_path is not None:
            validate_case_path(resolved_path)
        if resolved_path in stack:
            raise ConfigurationError(
                "Recursive lifecycle hook runCase detected.",
                context={"case_path": str(resolved_path), "chain": [str(path) for path in (*stack, resolved_path)]},
            )
        stack = (*stack, resolved_path)
        cases.append((resolved_path, current_case))
        hooks = [*current_case.config.on_case_start, *current_case.config.on_case_complete]
        if include_config:
            hooks = [
                *settings.case_lifecycle.on_case_start,
                *hooks,
                *settings.case_lifecycle.on_case_complete,
            ]
        for hook in hooks:
            for action in hook.actions:
                if action.action_name == "runShell":
                    if not shell_allowed:
                        raise ConfigurationError(
                            _SHELL_HOOKS_DISABLED_MESSAGE,
                            context={"code": "lifecycle.shell_hooks_disabled", "case_path": str(resolved_path)},
                        )
                    continue
                if action.action_name != "runCase":
                    continue
                child_path = _resolve_case_yaml_path(action.value, settings.cases.dir, project_root=resolved_project_root)
                if validate_case_path is not None:
                    validate_case_path(child_path)
                collect(child_path, loader.load_case(child_path), stack, include_config=False)

    collect(case_path, case, (), include_config=True)
    return cases


class _StrictLifecycleExecutor:
    def __init__(
        self,
        *,
        case_path: Path,
        case: FsqCase,
        settings: Settings,
        harness: HarnessInterface,
        output_dir: Path,
        run_id: str,
        registry: CapabilityRegistry,
        registry_snapshot: CapabilityRegistrySnapshot,
        post_action_delay_seconds: PostActionDelaySettings | None,
        runtime_secret_store: RuntimeSecretStore | None,
        recorder: EvidenceRecorder | None,
        resolve_steps: ResolveSteps,
        resolved_steps_by_path: dict[Path, list[ExecutableStep]],
        cases_by_path: dict[Path, FsqCase],
        cancellation_check: CancellationCheck,
        execution_context: RunExecutionContext | None = None,
        on_step_complete: Callable[[RunnerStepResult], None] | None = None,
        allow_shell_hooks: bool | None = None,
        project_root: Path | None = None,
        platform_isolation: FsqIsolationMode | None = None,
    ) -> None:
        self.case_path = case_path
        self.case = case
        self.settings = settings
        self.output_dir = output_dir
        self.run_id = run_id
        self.registry_snapshot = registry_snapshot
        self._harness = harness
        self._registry = registry
        self._post_action_delay_seconds = post_action_delay_seconds
        self._runtime_secret_store = runtime_secret_store
        self._execution_context = execution_context
        self._on_step_complete = on_step_complete
        self._allow_shell_hooks = resolve_allow_shell_hooks(allow_shell_hooks)
        self._project_root = resolve_project_root_for_hooks(case_path=case_path, cases_dir=settings.cases.dir, project_root=project_root)
        self._effective_isolation: FsqIsolationMode = resolve_effective_isolation(case.config.isolation, platform_isolation)
        self._case_profile_dir: Path | None = None
        self._profile_cleanup_failed: bool = False
        self._profile_cleanup_error: str | None = None
        self.step_runner = StepRunner(
            harness=harness,
            capability_registry=registry,
            post_action_delay_seconds=post_action_delay_seconds,
            runtime_secret_store=runtime_secret_store,
            capture_action_before=execution_context.capture_action_before if execution_context is not None else False,
            on_step_complete=on_step_complete,
        )
        self.recorder = _LifecycleRecorder(recorder) if recorder is not None else None
        self.resolve_steps = resolve_steps
        self.resolved_steps_by_path = {path.resolve(): list(steps) for path, steps in resolved_steps_by_path.items()}
        self.cases_by_path = {path.resolve(): loaded_case for path, loaded_case in cases_by_path.items()}
        self.cancellation_check = cancellation_check
        self.loader = FsqCaseLoader()
        self._shell_step_index = 0
        self._run_case_step_index = 0
        self._logged_phase_starts: set[LifecyclePhase] = set()
        self._invocation_counter = 0
        self._invocation_path: tuple[str, ...] = ("root",)
        self._planned_case_steps: dict[tuple[str, ...], list[ExecutableStep]] = {}
        self._planned_hook_steps: dict[tuple[str, ...], ExecutableStep] = {}
        self._completion_depth = 0

    def run(self) -> ReportArtifact:
        lifecycle = RunLifecycleService()
        if not (self.output_dir.resolve() / "run.json").is_file():
            lifecycle.validate_execution_context(
                self.output_dir,
                run_id=self.run_id,
                platform=self.settings.harness.platform,
                execution_context=self._execution_context,
            )
        metadata = lifecycle.ensure_run(
            self.output_dir,
            run_id=self.run_id,
            platform=self.settings.harness.platform,
            mode="strict",
            source=RunSource(kind="case", case_id=self.case.id, case_path=self._safe_case_path(self.case_path)),
        )
        stop = Event()

        def heartbeat():
            while not stop.wait(5):
                lifecycle.heartbeat(self.output_dir)

        thread = Thread(target=heartbeat, daemon=True)
        try:
            try:
                context = lifecycle.bind_context(self.output_dir, metadata, self._execution_context)
                if self.recorder is None:
                    self.recorder = _LifecycleRecorder(
                        EvidenceRecorder(
                            run_id=self.run_id,
                            output_dir=self.output_dir,
                            metadata={
                                "root_case_path": self.case_path.name,
                                "root_case_id": self.case.id,
                                "isolation": self._effective_isolation,
                            },
                            secret_values=tuple(self.settings.runtime_secrets.private_values().values()),
                        )
                    )
                else:
                    raw_metadata = getattr(self.recorder.recorder, "metadata", None)
                    if isinstance(raw_metadata, dict):
                        raw_metadata.setdefault("isolation", self._effective_isolation)
                self.step_runner = StepRunner(
                    harness=self._harness,
                    capability_registry=self._registry,
                    post_action_delay_seconds=self._post_action_delay_seconds,
                    runtime_secret_store=self._runtime_secret_store,
                    capture_action_before=context.capture_action_before,
                    on_step_complete=self._on_step_complete,
                )
                self._plan_case(self.case_path, self.case, (), None, ("root",))
                self._assert_shell_hooks_allowed()
                lifecycle.preflight_steps([step for steps in self.resolved_steps_by_path.values() for step in steps], self.step_runner.runtime_secret_store, registry=self.registry_snapshot)
                if metadata is not None:
                    secrets = tuple(self.settings.runtime_secrets.private_values().values())
                    metadata = lifecycle.snapshot_sources(
                        self.output_dir,
                        metadata,
                        sources={
                            **{
                                f"case-{index}-{self._safe_case_path(path)}": lifecycle.case_source_bytes(self.cases_by_path[path])
                                for index, path in enumerate(dict.fromkeys([self.case_path, *self.cases_by_path]))
                            },
                            "config-lifecycle": self._config_lifecycle_bytes(),
                        },
                        secret_values=secrets,
                        configuration=lifecycle.safe_configuration(self.settings),
                    )
                    recording = self.case.config.properties.get("recording")
                    if isinstance(recording, dict) and isinstance(recording.get("source_run_id"), str):
                        steps = self._source_steps(self.case_path, self.case)
                        mappings = []
                        for item in recording.get("command_mapping", []):
                            if not isinstance(item, dict):
                                continue
                            index = item.get("command_index")
                            if isinstance(index, int) and not isinstance(index, bool) and 0 <= index < len(steps):
                                mappings.append(
                                    {
                                        **{key: item[key] for key in ("command_index", "source_step_id", "step_execution_id", "invocation_path") if key in item},
                                        "current_source_step_id": lifecycle.source_step_id(self.case, index, source_path=self._safe_case_path(self.case_path), secret_values=secrets),
                                        "current_invocation_path": ["root", "body", str(index)],
                                    }
                                )
                        lifecycle.append_lineage(
                            self.output_dir,
                            {"kind": "replay", "originating_run_id": recording["source_run_id"], "case_digest": metadata.source.digest, "command_mapping": mappings},
                            secret_values=secrets,
                        )
                    lifecycle.heartbeat(self.output_dir)
                    if metadata.status == "preparing":
                        metadata = transition_run(self.output_dir, metadata, "running")
                    thread.start()
                self.cancellation_check()
                if self._effective_isolation == "clean":
                    self._case_profile_dir = create_case_profile_dir(self.case.id)
                _configure_harness_isolation(
                    self._harness,
                    isolation=self._effective_isolation,
                    profile_dir=self._case_profile_dir,
                )
                try:
                    self._execute_case(self.case_path, self.case, stack=())
                finally:
                    with suppress(Exception):
                        _configure_harness_isolation(
                            self._harness,
                            isolation=self._effective_isolation,
                            profile_dir=None,
                        )
                    if self._case_profile_dir is not None:
                        close_harness = getattr(self._harness, "close", None)
                        if callable(close_harness):
                            with suppress(Exception):
                                close_harness()
                        else:
                            driver = getattr(self._harness, "driver", None)
                            close_driver = getattr(driver, "close", None) if driver is not None else None
                            if callable(close_driver):
                                with suppress(Exception):
                                    close_driver()
                        cleaned, cleanup_error = cleanup_case_profile_dir(self._case_profile_dir)
                        if not cleaned:
                            self._profile_cleanup_failed = True
                            self._profile_cleanup_error = cleanup_error
                            logger.warning(
                                "Case profile cleanup failed for %s (%s)",
                                self.case.id,
                                cleanup_error,
                            )
                            raw_metadata = getattr(self.recorder.recorder, "metadata", None) if self.recorder is not None else None
                            if isinstance(raw_metadata, dict):
                                raw_metadata["profile_cleanup_failed"] = True
                                if cleanup_error:
                                    raw_metadata["profile_cleanup_error"] = cleanup_error[:300]
                        self._case_profile_dir = None
            except BaseException as exc:
                if metadata is not None:
                    with suppress(Exception):
                        if not (self.output_dir / "execution-result.json").exists():
                            if self.recorder is not None or not (self.output_dir / "evidence-manifest.json").is_file():
                                active_recorder = self.recorder or _LifecycleRecorder(
                                    EvidenceRecorder(
                                        run_id=self.run_id,
                                        output_dir=self.output_dir,
                                        metadata={"root_case_path": self.case_path.name, "root_case_id": self.case.id},
                                        secret_values=tuple(self.settings.runtime_secrets.private_values().values()),
                                    )
                                )
                                active_recorder.write_manifest()
                                error_bundle = active_recorder.build_bundle()
                            else:
                                error_bundle = lifecycle.read_evidence(self.output_dir)
                            cancelled = isinstance(exc, (asyncio.CancelledError, KeyboardInterrupt)) or type(exc).__name__ in {"ExecutionCancelled", "RunCancelled", "TaskCancelledError"}
                            frozen = lifecycle.freeze(
                                self.output_dir,
                                metadata,
                                bundle=error_bundle,
                                status="cancelled" if cancelled else "error",
                                summary="Execution cancelled." if cancelled else f"Execution stopped ({type(exc).__name__}).",
                            )
                            lifecycle.finalize(self.output_dir, metadata, execution_result=frozen)
                raise lifecycle.execution_error(exc, metadata) from exc
            manifest_path = self.recorder.write_manifest()
            frozen = lifecycle.freeze(self.output_dir, metadata, bundle=self.recorder.build_bundle()) if metadata else None
            try:
                artifact = CoreEvidenceReportGenerator().generate_from_manifest(manifest_path)
                processing = {"report": {"status": "success"}}
            except Exception as exc:
                if frozen is None:
                    raise
                artifact = ReportArtifact(run_id=self.run_id, path=self.output_dir / "execution-result.json", evidence_manifest_path=manifest_path)
                processing = {"report": {"status": "failed", "error_type": type(exc).__name__}}
            if metadata is not None:
                lifecycle.finalize(self.output_dir, metadata, execution_result=frozen, processing=processing)
            return artifact
        finally:
            stop.set()
            if thread.is_alive():
                thread.join(timeout=3)

    def _execute_case(self, case_path, case, stack, parent_hook_action=None) -> bool:
        self._check_cancel()
        if case_path in stack:
            raise ConfigurationError("Recursive lifecycle hook runCase detected.")
        stack = (*stack, case_path)
        root = parent_hook_action is None and case_path == self.case_path
        start_ok = True
        interrupted = None
        main_ok = False
        complete_ok = True
        config_complete_ok = True
        try:
            if root:
                start_ok = self._execute_hooks(case_path, case, "onCaseStart", self.settings.case_lifecycle.on_case_start, stack, hook_origin="config", continue_after_failure=False)
            if start_ok:
                start_ok = self._execute_hooks(case_path, case, "onCaseStart", case.config.on_case_start, stack, hook_origin="case", continue_after_failure=False)
            else:
                self._skip_scope((*self._invocation_path, "case", "onCaseStart"), "lifecycle_start_failed")
            if start_ok:
                main_ok = self._execute_case_commands(case_path, case, "case", stack, parent_hook_action)
            else:
                body, teardown = _split_trailing_teardown_steps(self._planned_case_steps[self._invocation_path])
                for leaf in body:
                    self._skip_scope(leaf.invocation_path, "lifecycle_start_failed")
                if teardown:
                    StepSequenceRunner(self.step_runner, self.recorder).run_steps(self.run_id, [], teardown_steps=teardown)
        except BaseException as exc:  # noqa: BLE001 - preserve cancellation while completing eligible hooks.
            interrupted = exc
        finally:
            self._completion_depth += 1
            try:
                complete_ok = self._execute_hooks(
                    case_path, case, "onCaseComplete", case.config.on_case_complete, stack, hook_origin="case", continue_after_failure=True, ignore_cancellation=interrupted is not None
                )
                if root:
                    config_complete_ok = self._execute_hooks(
                        case_path,
                        case,
                        "onCaseComplete",
                        self.settings.case_lifecycle.on_case_complete,
                        stack,
                        hook_origin="config",
                        continue_after_failure=True,
                        ignore_cancellation=interrupted is not None,
                    )
            except BaseException as exc:  # noqa: BLE001 - cleanup does not replace the original interruption.
                interrupted = interrupted or exc
            finally:
                self._completion_depth -= 1
        if interrupted is not None:
            try:
                self._skip_scope(self._invocation_path, "execution_interrupted", status="incomplete")
            except BaseException as persistence_error:  # noqa: BLE001 - preserve the original interruption.
                logging.getLogger(__name__).warning("Interrupted scope persistence failed (%s)", type(persistence_error).__name__)
            raise interrupted
        return start_ok and main_ok and complete_ok and config_complete_ok

    def _source_steps(self, case_path, case):
        resolved = case_path.resolve()
        if resolved not in self.resolved_steps_by_path:
            steps = FsqExecutableStepAdapter(registry_snapshot=self.registry_snapshot).to_executable_steps(case)
            self.resolved_steps_by_path[resolved] = self.resolve_steps(steps, case)
        return list(self.resolved_steps_by_path[resolved])

    def _config_lifecycle_bytes(self):
        content = json.dumps(self.settings.case_lifecycle.model_dump(mode="json", by_alias=True), sort_keys=True, ensure_ascii=False)
        return content.encode("utf-8")

    def _config_hook_identity(self, origin):
        safe = RunLifecycleService.safe_source_text(self._config_lifecycle_bytes().decode("utf-8"), tuple(self.settings.runtime_secrets.private_values().values()))
        return ":config@" + hashlib.sha256(safe.encode("utf-8")).hexdigest() if origin == "config" else ""

    def _assert_shell_hooks_allowed(self) -> None:
        if not self._allow_shell_hooks and any(step.action_name == "runShell" for step in self._planned_hook_steps.values()):
            raise ConfigurationError(
                _SHELL_HOOKS_DISABLED_MESSAGE,
                context={"code": "lifecycle.shell_hooks_disabled", "case_path": str(self.case_path)},
            )

    def _plan_case(self, case_path, case, stack, parent, invocation):
        if case_path in stack:
            raise ConfigurationError("Recursive lifecycle hook runCase detected.")
        stack = (*stack, case_path)
        self.cases_by_path[case_path.resolve()] = case
        previous = self._invocation_path
        self._invocation_path = invocation
        try:
            root = parent is None and case_path == self.case_path
            groups = [("case", "onCaseStart", case.config.on_case_start), ("case", "onCaseComplete", case.config.on_case_complete)]
            if root:
                groups = [("config", "onCaseStart", self.settings.case_lifecycle.on_case_start), *groups, ("config", "onCaseComplete", self.settings.case_lifecycle.on_case_complete)]
            for origin, phase, hooks in groups:
                for hook_index, hook in enumerate(hooks, start=1):
                    for action_index, action in enumerate(hook.actions, start=1):
                        path = (*invocation, origin, phase, str(hook_index), str(action_index))
                        metadata = self._hook_metadata(case_path, case, phase, hook_index, action_index, action, stack, origin, path)
                        if action.action_name == "runCase":
                            container = ExecutableStep(
                                step_id=f"{case.id}-hook-run-case-{origin}-{phase}-{hook_index}-{action_index}",
                                kind="setup" if phase == "onCaseStart" else "teardown",
                                action_name="runCase",
                                source_step_id=RunLifecycleService.source_step_id(
                                    case, action_index, source_path=self._safe_case_path(case_path), secret_values=tuple(self.settings.runtime_secrets.private_values().values())
                                )
                                + f":{origin}:{phase}:{hook_index}:container"
                                + self._config_hook_identity(origin),
                                invocation_path=path,
                                metadata={**metadata, "structural": True},
                            )
                            self._planned_hook_steps[path] = container
                            self.recorder.record_planned_step(container)
                            child_path, child_case = self._resolve_child_case(action.value)
                            self._plan_case(child_path, child_case, stack, metadata, (*path, "child"))
                        else:
                            step = ExecutableStep(
                                step_id=f"{case.id}-shell-{phase}-{hook_index}-{action_index}",
                                kind="setup" if phase == "onCaseStart" else "teardown",
                                action_name="runShell",
                                source_step_id=RunLifecycleService.source_step_id(
                                    case, action_index, source_path=self._safe_case_path(case_path), secret_values=tuple(self.settings.runtime_secrets.private_values().values())
                                )
                                + f":{origin}:{phase}:{hook_index}"
                                + self._config_hook_identity(origin),
                                invocation_path=path,
                                metadata=metadata,
                            )
                            self._planned_hook_steps[path] = step
                            self.recorder.record_planned_step(step)
            steps = [self._annotate_step(step, case_path, case, "case", stack, parent) for step in self._source_steps(case_path, case)]
            self._planned_case_steps[invocation] = steps
            for step in steps:
                self.recorder.record_planned_step(step)
        finally:
            self._invocation_path = previous

    def _skip_scope(self, prefix, reason, *, status="skipped"):
        bundle = self.recorder.build_bundle()
        recorded = {(step.source_step_id or step.step_id, step.invocation_path) for step in bundle.steps if not step.metadata.get("recovered_incomplete")}
        blocker = next(
            (
                step.step_execution_id
                for step in reversed(bundle.steps)
                if step.status in {"failed", "incomplete", "cancelled"} and step.step_execution_id is not None and step.metadata.get("hook_action_name") != "runCase"
            ),
            None,
        )
        for step in bundle.planned_steps:
            key = (step.source_step_id or step.step_id, step.invocation_path)
            if step.invocation_path[: len(prefix)] != prefix or key in recorded:
                continue
            started = any(event.event_type == "step_start" and event.source_step_id == key[0] and event.invocation_path == key[1] for event in bundle.events)
            if started:
                continue
            self.recorder.record_step_result(
                RunnerStepResult(
                    step_id=step.step_id,
                    source_step_id=key[0],
                    invocation_path=key[1],
                    source_ref=step.source_ref,
                    action_name=step.action_name,
                    kind=step.kind,
                    status=status,
                    skip_reason=reason,
                    blocked_by_step=blocker,
                    unavailable_reason="not_executed",
                    metadata=step.metadata,
                )
            )
            recorded.add(key)

    def _safe_case_path(self, case_path):
        root = self.settings.cases.dir or self.case_path.parent
        resolved = case_path.resolve()
        return resolved.relative_to(root.resolve()).as_posix() if resolved.is_relative_to(root.resolve()) else resolved.name

    def _check_cancel(self):
        if not self._completion_depth:
            self.cancellation_check()

    def _hook_metadata(self, case_path, case, phase, hook_index, action_index, action, stack, origin, invocation):
        return {
            "lifecycle_phase": phase,
            "hook_index": hook_index,
            "hook_action_index": action_index,
            "hook_action_name": action.action_name,
            "hook_origin": origin,
            "root_case_path": self._safe_case_path(self.case_path),
            "case_path": self._safe_case_path(case_path),
            "case_id": case.id,
            "hook_chain": [self._safe_case_path(path) for path in stack],
            "value": action.value,
            "invocation_path": invocation,
            "root_invocation": case_path == self.case_path and invocation[0] == "root" and len(invocation) == 5,
        }

    def _execute_hooks(
        self,
        case_path: Path,
        case: FsqCase,
        phase: LifecyclePhase,
        hooks: list[FsqCaseHook],
        stack: tuple[Path, ...],
        *,
        hook_origin: str,
        continue_after_failure: bool,
        ignore_cancellation: bool = False,
    ) -> bool:
        if hooks:
            self._log_phase_start(phase)
        all_passed = True
        for hook_index, hook in enumerate(hooks, start=1):
            effective_timeout = hook.timeout_seconds if hook.timeout_seconds is not None else _default_hook_timeout_seconds(phase)
            for action_index, action in enumerate(hook.actions, start=1):
                if not ignore_cancellation:
                    self._check_cancel()
                passed = self._execute_hook_action(
                    case_path,
                    case,
                    phase,
                    hook_index,
                    action_index,
                    action,
                    stack,
                    hook_origin,
                    timeout_seconds=effective_timeout,
                )
                if not ignore_cancellation:
                    self._check_cancel()
                all_passed = all_passed and passed
                if not passed and not continue_after_failure:
                    self._skip_scope((*self._invocation_path, hook_origin, phase), "lifecycle_start_failed")
                    return False
        return all_passed

    def _execute_hook_action(
        self,
        case_path: Path,
        case: FsqCase,
        phase: LifecyclePhase,
        hook_index: int,
        action_index: int,
        action: FsqCaseHookAction,
        stack: tuple[Path, ...],
        hook_origin: str,
        *,
        timeout_seconds: float | None = None,
    ) -> bool:
        path = (*self._invocation_path, hook_origin, phase, str(hook_index), str(action_index))
        metadata = self._hook_metadata(case_path, case, phase, hook_index, action_index, action, stack, hook_origin, path)
        if action.action_name == "runCase":
            self._check_cancel()
            child_path, child_case = self._resolve_child_case(action.value)
            step_id = self._start_run_case_hook(metadata)
            started_at = datetime.now(UTC)
            started = time.perf_counter()
            previous = self._invocation_path
            self._invocation_path = (*path, "child")
            try:
                passed = self._execute_case(child_path, child_case, stack, parent_hook_action=metadata)
            finally:
                self._invocation_path = previous
            duration_ms = max(0, int((time.perf_counter() - started) * 1000))
            self._finish_run_case_hook(step_id, action.value, metadata, passed, started_at, duration_ms)
            return passed
        return self._execute_shell_hook(
            action.value,
            metadata,
            timeout_seconds=timeout_seconds if timeout_seconds is not None else _default_hook_timeout_seconds(phase),
        )

    def _resolve_child_case(self, path_text: str) -> tuple[Path, FsqCase]:
        stripped = path_text.strip()
        if stripped.startswith(_HOOKS_PREFIX):
            child_path = _resolve_case_yaml_path(stripped, self.settings.cases.dir, project_root=self._project_root)
            if child_path in self.cases_by_path:
                return child_path, self.cases_by_path[child_path]
            return child_path, self.loader.load_case(child_path)
        requested = Path(stripped)
        candidates = (
            [requested]
            if requested.is_absolute()
            else [
                *([self.settings.cases.dir / requested] if self.settings.cases.dir is not None else []),
                Path.cwd() / requested,
            ]
        )
        for candidate in candidates:
            resolved = candidate.resolve()
            if resolved in self.cases_by_path:
                return resolved, self.cases_by_path[resolved]
        child_path = _resolve_case_yaml_path(stripped, self.settings.cases.dir, project_root=self._project_root)
        return child_path, self.loader.load_case(child_path)

    def _execute_case_commands(
        self,
        case_path: Path,
        case: FsqCase,
        phase: LifecyclePhase,
        stack: tuple[Path, ...],
        parent_hook_action: dict[str, object] | None,
    ) -> bool:
        steps = self._planned_case_steps[self._invocation_path]
        if steps:
            self._log_phase_start(_effective_lifecycle_phase(phase, parent_hook_action))
        normal_steps, teardown_steps = _split_trailing_teardown_steps(steps)
        previous_results = {step.step_execution_id or step.step_id for step in self.recorder.build_bundle().steps if not step.metadata.get("recovered_incomplete")}
        StepSequenceRunner(step_runner=self.step_runner, evidence_recorder=self.recorder, cancellation_check=None if self._completion_depth else self.cancellation_check).run_steps(
            run_id=self.run_id,
            steps=normal_steps,
            teardown_steps=teardown_steps,
        )
        self._check_cancel()
        new_steps = [step for step in self.recorder.build_bundle().steps if not step.metadata.get("recovered_incomplete") and (step.step_execution_id or step.step_id) not in previous_results]
        return all(step.status == "passed" for step in new_steps)

    def _annotate_step(
        self,
        step: ExecutableStep,
        case_path: Path,
        case: FsqCase,
        phase: LifecyclePhase,
        stack: tuple[Path, ...],
        parent_hook_action: dict[str, object] | None,
    ) -> ExecutableStep:
        parent_metadata = {"parent_hook_action": parent_hook_action} if parent_hook_action is not None else {}
        if parent_hook_action is not None and "hook_origin" in parent_hook_action:
            parent_metadata["hook_origin"] = parent_hook_action["hook_origin"]
        metadata = {
            **step.metadata,
            "lifecycle_phase": phase,
            "root_case_path": self._safe_case_path(self.case_path),
            "case_path": self._safe_case_path(case_path),
            "hook_chain": [self._safe_case_path(path) for path in stack],
            "invocation_path": self._invocation_path,
            "root_invocation": parent_hook_action is None and case_path == self.case_path,
            "legacy_step_id": step.step_id,
            **parent_metadata,
        }
        source_ref = step.source_ref
        if source_ref is not None:
            source_ref = source_ref.model_copy(
                update={
                    "source_id": self._safe_case_path(case_path),
                    "metadata": {
                        **source_ref.metadata,
                        "lifecycle_phase": phase,
                        "root_case_path": self._safe_case_path(self.case_path),
                        **parent_metadata,
                    },
                }
            )
        step = step.model_copy(
            update={
                "source_step_id": RunLifecycleService.source_step_id(
                    case,
                    step.source_ref.step_index if step.source_ref else 0,
                    source_path=self._safe_case_path(case_path),
                    secret_values=tuple(self.settings.runtime_secrets.private_values().values()),
                ),
                "invocation_path": (*self._invocation_path, "body", str(step.source_ref.step_index if step.source_ref else step.step_id)),
            }
        )
        if phase != "case" or case_path != self.case_path:
            step_id = f"{case.id}-{phase}-step-{step.source_ref.step_index + 1:03d}" if step.source_ref else step.step_id
            return step.model_copy(update={"step_id": step_id, "metadata": metadata, "source_ref": source_ref})
        return step.model_copy(update={"metadata": metadata, "source_ref": source_ref})

    def _resolved_app_path_env(self) -> str:
        platform = self.settings.harness.platform
        if platform == "windows" and self.settings.harness.windows.app_path is not None:
            return str(self.settings.harness.windows.app_path)
        if platform == "macos":
            if self.settings.harness.macos.app_path is not None:
                return str(self.settings.harness.macos.app_path)
            return self.settings.harness.macos.bundle_id or ""
        if platform == "android":
            return self.settings.harness.android.app_id or self.case.config.app_id or ""
        if platform == "ios":
            if self.settings.harness.ios.app_path is not None:
                return str(self.settings.harness.ios.app_path)
            return self.settings.harness.ios.bundle_id or self.case.config.app_id or ""
        if platform == "web":
            return self.settings.harness.web.base_url or ""
        return ""

    def _shell_hook_env(self) -> dict[str, str]:
        env = dict(os.environ)
        env["FSQ_CASE_PATH"] = str(self.case_path)
        env["FSQ_RUN_DIR"] = str(self.output_dir.resolve())
        env["FSQ_PLATFORM"] = self.settings.harness.platform
        env["FSQ_SANDBOX"] = os.environ.get("FSQ_SANDBOX") or "none"
        env["FSQ_APP_PATH"] = self._resolved_app_path_env()
        env["FSQ_CASE_PROFILE_DIR"] = str(self._case_profile_dir) if self._case_profile_dir is not None else ""
        return env

    def _execute_shell_hook(self, command: str, metadata: dict[str, object], *, timeout_seconds: float) -> bool:
        self._shell_step_index += 1
        planned = self._planned_hook_steps[tuple(metadata["invocation_path"])]
        allocated = self.recorder.allocate_step_identity(planned)
        step_id = allocated.step_id
        started_at = datetime.now(UTC)
        started = time.perf_counter()
        self.recorder.record_event(
            RunnerEvent(run_id=self.run_id, event_type="step_start", step_id=step_id, source_step_id=allocated.source_step_id, step_execution_id=step_id, invocation_path=allocated.invocation_path)
        )
        self.recorder.record_event(RunnerEvent(run_id=self.run_id, event_type="phase_start", step_id=step_id, phase="invoke"))
        timed_out = False
        try:
            completed = _run_shell_command(
                command,
                allow_shell_hooks=self._allow_shell_hooks,
                cwd=self._project_root,
                timeout_seconds=timeout_seconds,
                env=self._shell_hook_env(),
            )
            exit_code = completed.returncode
            stdout_length = len((completed.stdout or "").encode("utf-8", errors="replace"))
            stderr_length = len((completed.stderr or "").encode("utf-8", errors="replace"))
            error_message = None if exit_code == 0 else f"Shell hook failed with exit code {exit_code}."
        except subprocess.TimeoutExpired as exc:
            timed_out = True
            exit_code = None
            raw_out = exc.stdout if isinstance(exc.stdout, (str, bytes)) else ""
            raw_err = exc.stderr if isinstance(exc.stderr, (str, bytes)) else ""
            stdout_length = len(raw_out.encode("utf-8", errors="replace")) if isinstance(raw_out, str) else len(raw_out)
            stderr_length = len(raw_err.encode("utf-8", errors="replace")) if isinstance(raw_err, str) else len(raw_err)
            error_message = f"Shell hook timed out after {timeout_seconds:g}s."
        except BaseException as exc:
            if not isinstance(exc, Exception) or type(exc).__name__ in {"TaskCancelledError", "ExecutionCancelled", "RunCancelled"}:
                self.recorder.record_step_result(
                    RunnerStepResult(
                        step_id=step_id,
                        source_step_id=allocated.source_step_id,
                        step_execution_id=step_id,
                        invocation_path=allocated.invocation_path,
                        action_name="runShell",
                        kind=allocated.kind,
                        status="cancelled",
                        failure_category="cancelled",
                        error_message="Execution cancelled.",
                        started_at=started_at,
                        ended_at=datetime.now(UTC),
                        duration_ms=max(0, int((time.perf_counter() - started) * 1000)),
                        unavailable_reason=None,
                        metadata=metadata,
                    )
                )
                raise
            exit_code = None
            stdout_length = 0
            stderr_length = 0
            error_message = f"Shell hook failed to start ({type(exc).__name__})."
        ended_at = datetime.now(UTC)
        duration_ms = max(0, int((time.perf_counter() - started) * 1000))
        status = "passed" if error_message is None else "failed"
        failure_category = None if status == "passed" else ("lifecycle_timeout" if timed_out else "action_error")
        phase_metadata = {
            **metadata,
            "timing_measured": True,
            "command": command,
            "timeout_seconds": timeout_seconds,
            "exit_code": exit_code,
            "stdout_bytes": stdout_length,
            "stderr_bytes": stderr_length,
        }
        result = RunnerStepResult(
            step_id=step_id,
            source_step_id=allocated.source_step_id,
            step_execution_id=step_id,
            invocation_path=allocated.invocation_path,
            action_name="runShell",
            action_status=status,
            kind=allocated.kind,
            unavailable_reason=None,
            source_ref=SourceRef(
                source_type="fsq_hook",
                source_id=str(metadata["case_path"]),
                metadata={key: value for key, value in metadata.items() if key != "hook_chain"},
            ),
            status=status,
            started_at=started_at,
            ended_at=ended_at,
            duration_ms=duration_ms,
            phase_reports=[
                StepPhaseReport(
                    step_id=step_id,
                    phase="invoke",
                    status=status,
                    duration_ms=duration_ms,
                    started_at=started_at,
                    ended_at=ended_at,
                    unavailable_reason=None,
                    failure_category=failure_category,
                    error_message=error_message,
                    metadata=phase_metadata,
                )
            ],
            failure_category=failure_category,
            error_message=error_message,
            metadata=phase_metadata,
        )
        self.recorder.record_event(
            RunnerEvent(
                run_id=self.run_id,
                event_type="action_result",
                step_id=step_id,
                source_step_id=allocated.source_step_id,
                step_execution_id=step_id,
                invocation_path=allocated.invocation_path,
                phase="invoke",
                payload={"status": status, "failure_category": failure_category, "error_message": error_message},
            )
        )
        self.recorder.record_event(
            RunnerEvent(
                run_id=self.run_id,
                event_type="phase_finish",
                step_id=step_id,
                phase="invoke",
                payload={"status": status, "exit_code": exit_code},
            )
        )
        if status != "passed":
            self.recorder.record_event(RunnerEvent(run_id=self.run_id, event_type="step_error", step_id=step_id, phase="invoke"))
        self.recorder.record_event(RunnerEvent(run_id=self.run_id, event_type="step_finish", step_id=step_id, payload={"status": status}))
        self.recorder.record_step_result(result)
        return status == "passed"

    def _start_run_case_hook(self, metadata: dict[str, object]) -> str:
        self._run_case_step_index += 1
        planned = self._planned_hook_steps[tuple(metadata["invocation_path"])]
        step_id = planned.step_id
        self.recorder.record_event(
            RunnerEvent(
                run_id=self.run_id,
                event_type="step_start",
                step_id=step_id,
                source_step_id=planned.source_step_id,
                invocation_path=planned.invocation_path,
                payload={"metadata": {**metadata, "structural": True}, "action_name": "runCase"},
            )
        )
        self.recorder.record_event(RunnerEvent(run_id=self.run_id, event_type="phase_start", step_id=step_id, phase="invoke"))
        return step_id

    def _finish_run_case_hook(
        self,
        step_id: str,
        target: str,
        metadata: dict[str, object],
        passed: bool,
        started_at: datetime,
        duration_ms: int,
    ) -> None:
        child_prefix = (*tuple(metadata["invocation_path"]), "child")
        children = [step for step in self.recorder.build_bundle().steps if step.invocation_path[: len(child_prefix)] == child_prefix and step.metadata.get("hook_action_name") != "runCase"]
        blocking = next((step for state in ("cancelled", "failed", "incomplete") for step in children if step.status == state), None)
        status = blocking.status if blocking is not None else "passed" if passed else "incomplete"
        failure_category = blocking.failure_category if status == "failed" else None
        error_message = blocking.error_message if blocking is not None else None
        phase_metadata = {**metadata, "target": target, "timing_measured": True, "structural": True}
        if status == "incomplete":
            phase_metadata["unresolved_children"] = [
                {
                    "step_execution_id": step.step_execution_id,
                    "status": step.status,
                    "reason": step.error_message,
                    "assertions": [phase.metadata.get("harness_metadata", {}).get("ai_assertion") for phase in step.phase_reports if phase.metadata.get("harness_metadata", {}).get("ai_assertion")],
                }
                for step in children
                if step.status == "incomplete"
            ]
        result = RunnerStepResult(
            step_id=step_id,
            source_step_id=self._planned_hook_steps[tuple(metadata["invocation_path"])].source_step_id,
            action_name="runCase",
            invocation_path=tuple(metadata["invocation_path"]),
            unavailable_reason=None,
            source_ref=SourceRef(
                source_type="fsq_hook",
                source_id=str(metadata["case_path"]),
                metadata={key: value for key, value in phase_metadata.items() if key != "hook_chain"},
            ),
            status=status,
            blocked_by_step=blocking.step_execution_id if blocking is not None else None,
            started_at=started_at,
            ended_at=datetime.now(UTC),
            duration_ms=duration_ms,
            phase_reports=[
                StepPhaseReport(
                    step_id=step_id,
                    phase="invoke",
                    status=status,
                    duration_ms=duration_ms,
                    failure_category=failure_category,
                    error_message=error_message,
                    metadata=phase_metadata,
                )
            ],
            failure_category=failure_category,
            error_message=error_message,
            metadata=phase_metadata,
        )
        if status == "failed":
            self.recorder.record_event(RunnerEvent(run_id=self.run_id, event_type="step_error", step_id=step_id, phase="invoke"))
        self.recorder.record_event(
            RunnerEvent(
                run_id=self.run_id,
                event_type="phase_finish",
                step_id=step_id,
                phase="invoke",
                payload={"status": status},
            )
        )
        self.recorder.record_event(RunnerEvent(run_id=self.run_id, event_type="step_finish", step_id=step_id, payload={"status": status}))
        self.recorder.record_step_result(result)

    def _log_phase_start(self, phase: LifecyclePhase) -> None:
        if phase in self._logged_phase_starts:
            return
        self._logged_phase_starts.add(phase)
        logger.info("Strict phase %s: start", _PHASE_LABELS[phase])


class _LifecycleRecorder:
    def __init__(self, recorder: EvidenceRecorder) -> None:
        self.recorder = recorder

    def allocate_step_identity(self, step: ExecutableStep) -> ExecutableStep:
        return self.recorder.allocate_step_identity(step)

    def record_planned_step(self, step: ExecutableStep) -> None:
        self.recorder.record_planned_step(step)

    def record_event(self, event: RunnerEvent) -> None:
        self.recorder.record_event(event)

    def record_step_result(self, result: RunnerStepResult) -> None:
        self.recorder.record_step_result(result)
        result = next(step for step in reversed(self.recorder.build_bundle().steps) if step.step_id == result.step_id and step.invocation_path == result.invocation_path)
        action = _result_action_label(result)
        phase = _PHASE_LABELS[_result_lifecycle_phase(result)]
        suffix = f": {result.error_message}" if result.status != "passed" and result.error_message else ""
        logger.info("Strict %s action %s: %s%s", phase, action, result.status, suffix)

    def build_bundle(self):
        return self.recorder.build_bundle()

    def write_manifest(self) -> Path:
        return self.recorder.write_manifest()


def _is_unsafe_relative_hook_path(raw: str) -> bool:
    if not raw or raw.startswith("~"):
        return True
    if PurePosixPath(raw).is_absolute():
        return True
    win = PureWindowsPath(raw)
    if win.is_absolute() or bool(win.drive) or raw.startswith("\\\\"):
        return True
    posix_parts = PurePosixPath(raw.replace("\\", "/")).parts
    win_parts = PureWindowsPath(raw).parts
    return ".." in posix_parts or ".." in win_parts


def _assert_contained_no_symlink_escape(root_dir: Path, candidate: Path, *, label: str) -> Path:
    resolved_root = root_dir.resolve()
    probe = candidate
    while True:
        if probe.is_symlink() or probe.exists():
            try:
                resolved_probe = probe.resolve(strict=False)
            except OSError as exc:
                raise ConfigurationError(f"Unable to resolve {label} path.", context={"code": "case.hook_path_escape"}) from exc
            if not resolved_probe.is_relative_to(resolved_root):
                raise ConfigurationError(f"{label} escapes containment root via symlink.", context={"code": "case.hook_path_escape"})
        if probe == resolved_root or probe.parent == probe:
            break
        probe = probe.parent
    resolved_candidate = candidate.resolve(strict=False)
    if not resolved_candidate.is_relative_to(resolved_root):
        raise ConfigurationError(f"{label} escapes containment root.", context={"code": "case.hook_path_escape"})
    return resolved_candidate


def _resolve_hooks_root(project_root: Path) -> Path:
    resolved_project = project_root.resolve()
    fsq_tests_dir = _assert_contained_no_symlink_escape(resolved_project, resolved_project / "fsq-tests", label="fsq-tests directory")
    return _assert_contained_no_symlink_escape(resolved_project, fsq_tests_dir / "hooks", label="fsq-tests/hooks directory")


def _resolve_case_yaml_path(path_text: str, cases_dir: Path | None, *, project_root: Path | None = None) -> Path:
    stripped = path_text.strip()
    if stripped.startswith(_HOOKS_PREFIX):
        rel = stripped[len(_HOOKS_PREFIX) :]
        if _is_unsafe_relative_hook_path(rel):
            raise ConfigurationError(
                f"Lifecycle hook path must be a safe relative path under fsq-tests/hooks/: {path_text}",
                context={"code": "case.hook_path_escape", "path": path_text},
            )
        resolved_project = resolve_project_root_for_hooks(cases_dir=cases_dir, project_root=project_root)
        hooks_root = _resolve_hooks_root(resolved_project)
        candidate = _assert_contained_no_symlink_escape(hooks_root, hooks_root / rel.replace("\\", "/"), label="Lifecycle hook path")
        if candidate.exists() and candidate.is_file():
            return candidate
        raise FileNotFoundError(f"Lifecycle hook Case YAML not found: {path_text}")

    requested = Path(stripped)
    if cases_dir is not None:
        try:
            candidate = resolve_workspace_cases_path(requested, cases_dir)
        except ConfigurationError as exc:
            raise ValueError("Case lifecycle dependency escapes the workspace cases directory.") from exc
        if candidate.exists() and candidate.is_file():
            return candidate
        raise FileNotFoundError(f"Case YAML not found: {path_text}")
    candidates = (
        [requested]
        if requested.is_absolute()
        else [
            Path.cwd() / requested,
        ]
    )
    for candidate in candidates:
        if candidate.exists() and candidate.is_file():
            return candidate.resolve()
    raise FileNotFoundError(f"Case YAML not found: {path_text}")


def _effective_lifecycle_phase(phase: LifecyclePhase, parent_hook_action: dict[str, object] | None) -> LifecyclePhase:
    if parent_hook_action is None:
        return phase
    parent_phase = parent_hook_action.get("lifecycle_phase")
    if parent_phase in {"onCaseStart", "onCaseComplete"}:
        return parent_phase  # type: ignore[return-value]
    return phase


def _result_lifecycle_phase(result: RunnerStepResult) -> LifecyclePhase:
    source_metadata = result.source_ref.metadata if result.source_ref is not None else {}
    parent = source_metadata.get("parent_hook_action") or result.metadata.get("parent_hook_action")
    if isinstance(parent, dict) and parent.get("lifecycle_phase") in {"onCaseStart", "onCaseComplete"}:
        return parent["lifecycle_phase"]  # type: ignore[return-value]
    lifecycle = source_metadata.get("lifecycle_phase") or result.metadata.get("lifecycle_phase")
    if lifecycle in {"onCaseStart", "onCaseComplete", "case"}:
        return lifecycle  # type: ignore[return-value]
    return "case"


def _result_action_label(result: RunnerStepResult) -> str:
    source_metadata = result.source_ref.metadata if result.source_ref is not None else {}
    hook_action = source_metadata.get("hook_action_name") or result.metadata.get("hook_action_name")
    command = result.metadata.get("command") or _phase_metadata_value(result, "command")
    if hook_action == "runShell":
        return f"runShell: {command}" if command else "runShell"
    if hook_action == "runCase":
        target = result.metadata.get("value") or result.metadata.get("target")
        return f"runCase: {target}" if target else "runCase"
    return str(hook_action or "unknown")


def _phase_metadata_value(result: RunnerStepResult, key: str) -> object | None:
    for phase_report in result.phase_reports:
        if key in phase_report.metadata:
            return phase_report.metadata[key]
    return None


def _run_shell_command(
    command: str,
    *,
    allow_shell_hooks: bool | None = None,
    cwd: Path | None = None,
    timeout_seconds: float | None = None,
    env: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    if not resolve_allow_shell_hooks(allow_shell_hooks, env=env):
        raise ConfigurationError(
            _SHELL_HOOKS_DISABLED_MESSAGE,
            context={"code": "lifecycle.shell_hooks_disabled"},
        )
    run_kwargs: dict[str, object] = {
        "capture_output": True,
        "text": True,
    }
    if cwd is not None:
        run_kwargs["cwd"] = str(cwd)
    if timeout_seconds is not None:
        run_kwargs["timeout"] = timeout_seconds
    if env is not None:
        run_kwargs["env"] = dict(env)
    if sys.platform == "win32":
        # PowerShell is a fixed platform executable; only trusted, operator-authored command text is dynamic.
        return subprocess.run(  # noqa: S603
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],  # noqa: S607
            check=False,
            **run_kwargs,
        )
    # Strict lifecycle commands are trusted, operator-authored configuration.
    return subprocess.run(command, shell=True, check=False, **run_kwargs)  # noqa: S602


def _split_trailing_teardown_steps(steps: list[ExecutableStep]) -> tuple[list[ExecutableStep], list[ExecutableStep]]:
    split_at = len(steps)
    while split_at > 0 and steps[split_at - 1].kind == "teardown":
        split_at -= 1
    return steps[:split_at], steps[split_at:]


def _no_op() -> None:
    return None


EXPLORE_PRE_START_LIFECYCLE_CONTEXT = (
    "Prerequisite onCaseStart lifecycle hooks have already completed (the target application/window and isolated profile are ready). "
    "Start directly from the current UI state to accomplish the user goal without repeating setup or relaunching unnecessarily."
)


class ExploreLifecycleSession:
    """Coordinates fsq.yaml platform onCaseStart/onCaseComplete hooks for Explore (case create) parity."""

    def __init__(
        self,
        *,
        task_id: str,
        settings: Settings,
        run_dir: Path,
        run_id: str,
        allow_shell_hooks: bool | None = None,
        project_root: Path | None = None,
        cancellation_check: CancellationCheck | None = None,
    ) -> None:
        self._task_id = task_id
        self._settings = settings
        self._run_dir = run_dir.resolve()
        self._run_id = run_id
        self._allow_shell_hooks = allow_shell_hooks
        self._project_root = project_root
        self._cancellation_check = cancellation_check or _no_op
        self._virtual_case_path = (self._run_dir / "explore-root.fsq.yaml").resolve()
        self._virtual_case = FsqCase(
            path=self._virtual_case_path,
            config=FsqCaseConfig(
                schemaVersion="fsq.ai-test/v1",
                name=task_id,
                platform=settings.harness.platform,
            ),
            commands=[],
        )
        self._cases_by_path: dict[Path, FsqCase] = {self._virtual_case_path: self._virtual_case}
        self._executor: _StrictLifecycleExecutor | None = None

    @property
    def has_start_hooks(self) -> bool:
        return bool(self._settings.case_lifecycle.on_case_start)

    @property
    def has_complete_hooks(self) -> bool:
        return bool(self._settings.case_lifecycle.on_case_complete)

    @property
    def has_any_hooks(self) -> bool:
        return self.has_start_hooks or self.has_complete_hooks

    @property
    def requires_harness(self) -> bool:
        hooks = [*self._settings.case_lifecycle.on_case_start, *self._settings.case_lifecycle.on_case_complete]
        return any(action.action_name == "runCase" for hook in hooks for action in hook.actions)

    def preflight(self) -> None:
        if not self.has_any_hooks:
            return
        collected = collect_strict_lifecycle_cases(
            case_path=self._virtual_case_path,
            case=self._virtual_case,
            settings=self._settings,
            project_root=self._project_root,
            allow_shell_hooks=self._allow_shell_hooks,
        )
        self._cases_by_path = {path.resolve(): loaded for path, loaded in collected}

    def _ensure_executor(
        self,
        *,
        recorder: EvidenceRecorder,
        harness: HarnessInterface | None,
        case_profile_dir: Path | None,
        effective_isolation: FsqIsolationMode,
    ) -> _StrictLifecycleExecutor:
        if self._executor is not None:
            return self._executor
        registry = build_capability_registry(platform=self._settings.harness.platform)
        snapshot = registry.snapshot()
        secret_store = RuntimeSecretStore.from_settings(self._settings.runtime_secrets)
        executor = _StrictLifecycleExecutor(
            case_path=self._virtual_case_path,
            case=self._virtual_case,
            settings=self._settings,
            harness=harness,  # type: ignore[arg-type]
            output_dir=self._run_dir,
            run_id=self._run_id,
            registry=registry,
            registry_snapshot=snapshot,
            post_action_delay_seconds=self._settings.execution.post_action_delay_seconds,
            runtime_secret_store=secret_store,
            recorder=recorder,
            resolve_steps=lambda steps, _case: list(steps),
            resolved_steps_by_path={},
            cases_by_path=dict(self._cases_by_path),
            cancellation_check=self._cancellation_check,
            allow_shell_hooks=self._allow_shell_hooks,
            project_root=self._project_root,
            platform_isolation=effective_isolation,
        )
        executor._case_profile_dir = case_profile_dir
        executor._plan_case(self._virtual_case_path, self._virtual_case, (), None, ("root",))
        executor._assert_shell_hooks_allowed()
        self._executor = executor
        return executor

    def run_on_case_start(
        self,
        *,
        recorder: EvidenceRecorder,
        harness: HarnessInterface | None,
        case_profile_dir: Path | None,
        effective_isolation: FsqIsolationMode,
    ) -> bool:
        if not self.has_start_hooks:
            return True
        executor = self._ensure_executor(
            recorder=recorder,
            harness=harness,
            case_profile_dir=case_profile_dir,
            effective_isolation=effective_isolation,
        )
        return executor._execute_hooks(
            self._virtual_case_path,
            self._virtual_case,
            "onCaseStart",
            self._settings.case_lifecycle.on_case_start,
            (self._virtual_case_path,),
            hook_origin="config",
            continue_after_failure=False,
        )

    def run_on_case_complete(
        self,
        *,
        recorder: EvidenceRecorder,
        harness: HarnessInterface | None,
        case_profile_dir: Path | None,
        effective_isolation: FsqIsolationMode,
        ignore_cancellation: bool = False,
    ) -> bool:
        if not self.has_complete_hooks:
            return True
        executor = self._ensure_executor(
            recorder=recorder,
            harness=harness,
            case_profile_dir=case_profile_dir,
            effective_isolation=effective_isolation,
        )
        executor._completion_depth += 1
        try:
            return executor._execute_hooks(
                self._virtual_case_path,
                self._virtual_case,
                "onCaseComplete",
                self._settings.case_lifecycle.on_case_complete,
                (self._virtual_case_path,),
                hook_origin="config",
                continue_after_failure=True,
                ignore_cancellation=ignore_cancellation,
            )
        finally:
            executor._completion_depth -= 1
