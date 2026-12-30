# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import logging
import re
import time
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import TYPE_CHECKING, Protocol
from urllib.parse import unquote, unquote_plus, urlsplit

from fsq_agent._strict_visual import build_default_visual_assertion_policy_resolver, build_optional_visual_assertion_evaluator
from fsq_agent.agent import Verifier
from fsq_agent.core import ArtifactStore, HarnessFactory, HarnessInterface, RuntimeSecretStore
from fsq_agent.core.evidence import EvidenceRecorder
from fsq_agent.models import (
    ConfigurationError,
    DynamicAgentOutcome,
    EvidenceBundle,
    FsqIsolationMode,
    ReportArtifact,
    ReportGenerationError,
    RunEvent,
    RunExecutionContext,
    RunExecutionResult,
    RunnerEvent,
    RunRuntime,
    RunSource,
    TaskResult,
    ToolExecutionError,
    VerificationResult,
)
from fsq_agent.observation import ExecutionLogger
from fsq_agent.report import ReportGenerator, RunReportService

from .lifecycle import (
    EXPLORE_PRE_START_LIFECYCLE_CONTEXT,
    ExploreLifecycleSession,
    cleanup_case_profile_dir,
    configure_harness_isolation,
    create_case_profile_dir,
    resolve_effective_isolation,
)
from .recording import RecordingResult, RecordingService
from .runs import RunLifecycleService, allocate_run, transition_run

if TYPE_CHECKING:
    from collections.abc import Callable

    from fsq_agent.config import Settings
    from fsq_agent.core.interfaces import AIAssertionEvaluatorProtocol
    from fsq_agent.models import AndroidVisualAssertionPolicy, EvidenceArtifactRef, HarnessContext, RunEventSink, Task


class DynamicAgent(Protocol):
    async def run_in_context(self, task: Task, context: RunExecutionContext, event_sink: RunEventSink | None = None, *, evidence_sink, cancellation_check=None) -> DynamicAgentOutcome: ...


@dataclass(frozen=True)
class DynamicExecutionRequest:
    task: Task
    settings: Settings
    event_sink: RunEventSink | None = None
    record: bool = False
    case_name: str | None = None
    allow_recording_failure: bool = False
    publication_directory: Path | None = None
    cancellation_check: Callable[[], None] | None = None
    report_coordinator: Callable[[TaskResult], None] | None = None
    recording_error_sink: Callable[[Exception], None] | None = None
    requires_web_search_evidence: bool = False
    quick_test_target_id: str | None = None
    quick_test_application: str | None = None
    windows_preset_id: str | None = None
    platform_isolation: FsqIsolationMode | None = None
    allow_shell_hooks: bool | None = None
    project_root: Path | None = None
    harness_factory: Callable[[str], HarnessInterface] | None = None
    ai_assertion_evaluator: AIAssertionEvaluatorProtocol | None = None
    visual_assertion_policy_resolver: Callable[[HarnessContext, int], AndroidVisualAssertionPolicy | None] | None = None


@dataclass(frozen=True)
class DynamicExecutionResult:
    task_result: TaskResult
    recording: RecordingResult | None = None


class DynamicExecutionService:
    def __init__(self, *, agent: DynamicAgent, recording_service: RecordingService | None = None) -> None:
        self._agent = agent
        self._recording_service = recording_service or RecordingService()

    async def execute(self, request: DynamicExecutionRequest) -> DynamicExecutionResult:
        if request.cancellation_check is not None:
            request.cancellation_check()
        if not callable(getattr(self._agent, "run_in_context", None)):
            raise ConfigurationError("Dynamic execution requires a run_in_context collaborator before actions.")
        settings = request.settings
        if request.requires_web_search_evidence and settings.harness.platform != "web":
            raise ConfigurationError("Web search evidence requires Web execution settings before actions.")
        started = time.perf_counter()
        lifecycle = RunLifecycleService()
        private_values = set(settings.runtime_secrets.private_values().values())
        if settings.harness.platform == "ios" and request.quick_test_target_id is not None:
            ios = settings.harness.ios
            private_values.update(value for value in (ios.xcode_org_id, ios.xcode_signing_id, ios.updated_wda_bundle_id) if value)
        secret_values = tuple(sorted(private_values, key=len, reverse=True))
        root = Path(settings.workspace.root_dir or Path(settings.output.runs_dir).parent.parent.parent)
        safe_task = request.task.model_copy(update={key: _redact_metadata_text(value, secret_values, root) for key, value in request.task.model_dump().items() if isinstance(value, str)})
        safe_source_id = safe_task.id
        for value in secret_values:
            slug_value = re.sub(r"[^a-z0-9]+", "-", value.casefold()).strip("-")
            if slug_value:
                safe_source_id = re.sub(re.escape(slug_value), "***", safe_source_id, flags=re.IGNORECASE)
        metadata = allocate_run(
            workspace=root,
            workspace_name="quick-test",
            platform=settings.harness.platform,
            source_id=safe_source_id,
            mode="explore",
            source=RunSource(kind="goal", goal_summary=safe_task.name[:500]),
            platform_runs_dir=Path(settings.output.runs_dir),
        )
        run_dir = Path(settings.output.runs_dir) / metadata.run_id
        processing = {}
        active_processing = None
        checking_cancellation = False
        last_event_sequence = 0
        failure_notification = None

        def relay(event: RunEvent):
            nonlocal last_event_sequence, failure_notification
            if event.run_id != metadata.run_id:
                raise ValueError("Agent event identity does not match the allocated Run.")
            if event.type == "run_failed":
                failure_notification = event
            elif event.type != "run_completed":
                last_event_sequence = max(last_event_sequence, event.sequence)
                if request.event_sink is not None:
                    return request.event_sink(event)
            return None

        async def terminal_event(frozen: RunExecutionResult, *, error: BaseException | None = None) -> None:
            payload: dict[str, object] = {}
            if failure_notification is not None and frozen.outcome != "success":
                payload.update(RunLifecycleService.safe_value(failure_notification.payload, secret_values))
            if error is not None:
                payload["exception_type"] = type(error).__name__
            payload["status"] = frozen.outcome
            if frozen.outcome != "success":
                exit_code, exit_reason = _terminal_exit_mapping(frozen.outcome)
                payload["exit_code"] = exit_code
                payload["exit_reason"] = exit_reason
                if frozen.primary_failure:
                    payload["primary_failure"] = RunLifecycleService.safe_value(frozen.primary_failure, secret_values)
            verification_status = frozen.verification["status"]
            if verification_status not in {frozen.outcome, "not_requested"}:
                payload["verification_status"] = verification_status
            event = RunEvent(
                run_id=metadata.run_id,
                task_id=safe_task.id,
                type="run_failed" if error is not None else "run_completed",
                title="Execution interrupted" if error is not None else "Execution completed",
                message=frozen.summary,
                sequence=last_event_sequence + 1,
                payload=payload,
            )
            if (run_dir / "events.jsonl").is_symlink():
                raise ValueError("Run events must remain contained.")
            ExecutionLogger(run_dir.parent).write_run_event(event)
            if request.event_sink is not None:
                dispatched = request.event_sink(event)
                if inspect.isawaitable(dispatched):
                    await dispatched

        def check_cancellation():
            nonlocal checking_cancellation
            if request.cancellation_check is not None:
                checking_cancellation = True
                request.cancellation_check()
                checking_cancellation = False

        recording = None
        heartbeat = None
        recorder = None
        primary_failure = False
        try:
            configuration = lifecycle.safe_configuration(settings)
            if request.quick_test_target_id is not None:
                target_private_values = (*secret_values, settings.agent_runtime.api_key)
                target = _quick_test_target(settings, request.quick_test_target_id, request.quick_test_application, target_private_values)
                configuration["quick_test_target"] = lifecycle.safe_value(target, target_private_values)
            metadata = lifecycle.snapshot_sources(
                run_dir, metadata, sources={"goal": request.task.planning_reference_text or request.task.description}, secret_values=secret_values, configuration=configuration
            )
            effective_isolation = resolve_effective_isolation(None, request.platform_isolation)
            lifecycle_session = ExploreLifecycleSession(
                task_id=safe_task.id,
                settings=settings,
                run_dir=run_dir,
                run_id=metadata.run_id,
                allow_shell_hooks=request.allow_shell_hooks,
                project_root=request.project_root,
                cancellation_check=check_cancellation,
            )
            lifecycle_session.preflight()
            metadata = transition_run(run_dir, metadata, "running")
            lifecycle.heartbeat(run_dir)
            heartbeat = asyncio.create_task(self._heartbeat(run_dir))
            recorder = EvidenceRecorder(
                run_id=metadata.run_id,
                output_dir=run_dir,
                metadata={"isolation": effective_isolation},
                secret_values=secret_values,
            )
            has_lifecycle_override = lifecycle_session.has_any_hooks or request.platform_isolation is not None or request.project_root is not None
            case_profile_dir: Path | None = create_case_profile_dir(safe_task.id) if (has_lifecycle_override and effective_isolation == "clean") else None
            shared_harness: HarnessInterface | None = None
            interrupted_for_complete = False
            try:
                if lifecycle_session.requires_harness:
                    if request.harness_factory is not None:
                        shared_harness = request.harness_factory(metadata.run_id)
                    else:
                        evaluator = request.ai_assertion_evaluator if request.ai_assertion_evaluator is not None else build_optional_visual_assertion_evaluator(settings)
                        effective_policy_resolver = (
                            request.visual_assertion_policy_resolver
                            if request.visual_assertion_policy_resolver is not None
                            else build_default_visual_assertion_policy_resolver(settings)
                            if evaluator is not None
                            else None
                        )
                        shared_harness = HarnessFactory().create_harness(
                            platform=settings.harness.platform,
                            harness_settings=settings.harness,
                            artifact_store=ArtifactStore(run_dir, secret_values=secret_values),
                            ai_assertion_evaluator=evaluator,
                            visual_assertion_policy_resolver=effective_policy_resolver,
                            visual_ai_eligible=True if evaluator is not None else None,
                            runtime_secret_settings=settings.runtime_secrets,
                            app_id=settings.harness.android.app_id if settings.harness.platform == "android" else None,
                            serial=settings.harness.android.serial if settings.harness.platform == "android" else None,
                            bundle_id=(settings.harness.ios.bundle_id if settings.harness.platform == "ios" else settings.harness.macos.bundle_id if settings.harness.platform == "macos" else None),
                            udid=settings.harness.ios.udid if settings.harness.platform == "ios" else None,
                        )
                    configure_harness_isolation(shared_harness, isolation=effective_isolation, profile_dir=case_profile_dir)
                start_ok = lifecycle_session.run_on_case_start(
                    recorder=recorder,
                    harness=shared_harness,
                    case_profile_dir=case_profile_dir,
                    effective_isolation=effective_isolation,
                )
                if not start_ok:
                    outcome = DynamicAgentOutcome(
                        task=safe_task,
                        steps=[],
                        verification=VerificationResult(
                            status="failed",
                            summary="Prerequisite onCaseStart lifecycle hook failed before Explore Agent started.",
                            diagnostics=["lifecycle_start_failed"],
                        ),
                        duration_ms=int((time.perf_counter() - started) * 1000),
                    )
                else:
                    pre_start_context = EXPLORE_PRE_START_LIFECYCLE_CONTEXT if lifecycle_session.has_start_hooks else None
                    context = lifecycle.context(run_dir, metadata)
                    if has_lifecycle_override:
                        context = context.model_copy(
                            update={
                                "isolation": effective_isolation,
                                "case_profile_dir": case_profile_dir,
                                "pre_start_lifecycle_context": pre_start_context,
                                "shared_harness": shared_harness,
                            }
                        )
                    outcome = await self._agent.run_in_context(safe_task, context, relay, evidence_sink=recorder, cancellation_check=check_cancellation)
                    _validate_outcome_identity(outcome, safe_task)
            except BaseException:
                interrupted_for_complete = True
                raise
            finally:
                with suppress(Exception):
                    lifecycle_session.run_on_case_complete(
                        recorder=recorder,
                        harness=shared_harness,
                        case_profile_dir=case_profile_dir,
                        effective_isolation=effective_isolation,
                        ignore_cancellation=interrupted_for_complete,
                    )
                if shared_harness is not None:
                    with suppress(Exception):
                        configure_harness_isolation(shared_harness, isolation=effective_isolation, profile_dir=None)
                    with suppress(Exception):
                        shared_harness.close()
                if case_profile_dir is not None:
                    cleaned, cleanup_error = cleanup_case_profile_dir(case_profile_dir)
                    if not cleaned:
                        logging.getLogger(__name__).warning("Case profile cleanup failed for %s (%s)", safe_task.id, cleanup_error)
                        raw_meta = getattr(recorder, "metadata", None)
                        if isinstance(raw_meta, dict):
                            raw_meta["profile_cleanup_failed"] = True
                            if cleanup_error:
                                raw_meta["profile_cleanup_error"] = cleanup_error[:300]
            check_cancellation()
            in_memory_bundle = recorder.build_bundle()
            if not in_memory_bundle.steps and not in_memory_bundle.events and not in_memory_bundle.planned_steps and not (run_dir / "evidence-manifest.json").is_file():
                recorder.record_event(RunnerEvent(run_id=metadata.run_id, event_type="session_finish", payload={"capability_execution": "not_requested"}))
            if (run_dir / "evidence-events.jsonl").is_file() or not (run_dir / "evidence-manifest.json").is_file():
                recorder.write_manifest()
            bundle = lifecycle.read_evidence(run_dir)
            verification = Verifier.reconcile_execution_evidence(outcome.verification, [step.model_dump(mode="json") for step in bundle.steps])
            if verification is not outcome.verification:
                outcome = outcome.model_copy(update={"verification": verification})
            web_evidence_gap = request.requires_web_search_evidence and outcome.verification.status == "success" and not _has_web_search_evidence(bundle, run_dir)
            if web_evidence_gap:
                outcome = outcome.model_copy(
                    update={
                        "verification": outcome.verification.model_copy(
                            update={
                                "status": "inconclusive",
                                "summary": "Web search could not be confirmed: recorded browser activity with usable nonblank HTTP(S) page observations is missing.",
                                "satisfied_criteria": [],
                                "diagnostics": [*outcome.verification.diagnostics, "web_search_evidence_missing"],
                            }
                        )
                    }
                )
            frozen = lifecycle.freeze(
                run_dir,
                metadata,
                bundle=bundle,
                verification=outcome.verification.model_copy(update={"summary": _redact_metadata_text(outcome.verification.summary, secret_values, root)}),
                summary=_redact_metadata_text(outcome.verification.summary, secret_values, root),
                fatal_errors=outcome.errors,
                preserve_evidence_error=web_evidence_gap,
                secret_values=secret_values,
                duration_ms=int((time.perf_counter() - started) * 1000),
            )
            await terminal_event(frozen)
            active_processing = "report"
            processing[active_processing] = {"status": "pending"}
            try:
                report = ReportGenerator(settings.output.runs_dir, secret_values=secret_values).generate(metadata.run_id, outcome.task, outcome.steps, outcome.verification)
                processing["report"] = {"status": "success"}
            except Exception as exc:  # noqa: BLE001 - isolate derived processing failures from frozen execution.
                report = ReportArtifact(run_id=metadata.run_id, path=run_dir / "execution-result.json", evidence_manifest_path=bundle.manifest_path)
                processing["report"] = {"status": "failed", "error_type": type(exc).__name__}
            result = TaskResult(
                task_id=request.task.id,
                status=frozen.outcome,
                steps=outcome.steps,
                verification=outcome.verification,
                report=report,
                duration_ms=frozen.duration_ms,
            )
            active_processing = None
            if request.report_coordinator is not None:
                active_processing = "report"
                try:
                    request.report_coordinator(result.model_copy(deep=True))
                except Exception as exc:  # noqa: BLE001 - isolate derived processing failures from frozen execution.
                    processing["report"] = {"status": "failed", "error_type": type(exc).__name__}
            active_processing = None
            if request.record:
                active_processing = "recording"
                processing[active_processing] = {"status": "pending"}
                try:
                    recording = self._recording_service.record(
                        run_dir=run_dir,
                        task=outcome.task,
                        result=result,
                        settings=settings,
                        allow_failure=request.allow_recording_failure,
                        publication_directory=request.publication_directory,
                        case_name=request.case_name,
                        windows_preset_id=request.windows_preset_id,
                    )
                    processing["recording"] = {"status": "success" if recording.status == "recorded" else "failed"}
                    processing["publication"] = {"status": recording.publication_status, "errors": list(recording.publication_errors)}
                    if recording.published_case_path is not None:
                        processing["publication"]["published_case_path"] = recording.published_case_path.name
                except Exception as exc:  # noqa: BLE001 - isolate derived processing failures from frozen execution.
                    processing["recording"] = {"status": "failed", "error_type": type(exc).__name__}
                    if request.recording_error_sink is not None:
                        request.recording_error_sink(exc)
            active_processing = None
            lifecycle.finalize(run_dir, metadata, execution_result=frozen, processing=processing, runtime=RunRuntime(provider=settings.agent_runtime.provider, model=settings.agent_runtime.model))
            return DynamicExecutionResult(task_result=result, recording=recording)
        except BaseException as exc:
            primary_failure = True
            if active_processing is not None:
                processing[active_processing] = {"status": "cancelled" if isinstance(exc, (asyncio.CancelledError, KeyboardInterrupt)) else "failed", "error_type": type(exc).__name__}
            try:
                if recorder is not None and not recorder.write_failed and (run_dir / "evidence-events.jsonl").is_file():
                    with suppress(OSError, ValueError):
                        recorder.write_manifest()
                try:
                    bundle = lifecycle.read_evidence(run_dir)
                except (OSError, ValueError):
                    bundle = EvidenceBundle(bundle_id=f"{metadata.run_id}-evidence", run_id=metadata.run_id)
                if (run_dir / "execution-result.json").is_file():
                    frozen = lifecycle.load_result(run_dir)
                else:
                    cancelled = (
                        checking_cancellation or isinstance(exc, (asyncio.CancelledError, KeyboardInterrupt)) or type(exc).__name__ in {"ExecutionCancelled", "RunCancelled", "TaskCancelledError"}
                    )
                    frozen = lifecycle.freeze(
                        run_dir, metadata, bundle=bundle, status="cancelled" if cancelled else "error", summary="Execution cancelled." if cancelled else f"Execution stopped ({type(exc).__name__})."
                    )
                    with suppress(BaseException):
                        await terminal_event(frozen, error=exc)
                lifecycle.finalize(run_dir, metadata, execution_result=frozen, processing=processing)
            except BaseException as persistence_error:  # noqa: BLE001 - preserve the original execution failure.
                logging.getLogger(__name__).warning("Run finalization failed (%s)", type(persistence_error).__name__)
            cancelled = checking_cancellation or isinstance(exc, (asyncio.CancelledError, KeyboardInterrupt)) or type(exc).__name__ in {"ExecutionCancelled", "RunCancelled", "TaskCancelledError"}
            if cancelled:
                exc.run_id = metadata.run_id
                exc.platform = metadata.platform
                raise
            raise ToolExecutionError("Run execution failed.", context={"run_id": metadata.run_id, "platform": metadata.platform, "exception_type": type(exc).__name__}) from exc
        finally:
            if heartbeat is not None:
                heartbeat.cancel()
                try:
                    with suppress(asyncio.CancelledError):
                        await heartbeat
                except BaseException as cleanup_error:
                    if not primary_failure:
                        raise ToolExecutionError(
                            "Run heartbeat failed.", context={"run_id": metadata.run_id, "platform": metadata.platform, "exception_type": type(cleanup_error).__name__}
                        ) from cleanup_error
                    logging.getLogger(__name__).warning("Run heartbeat cleanup failed (%s)", type(cleanup_error).__name__)

    @staticmethod
    async def _heartbeat(run_dir: Path) -> None:
        while True:
            await asyncio.sleep(5)
            RunLifecycleService.heartbeat(run_dir)


def _terminal_exit_mapping(outcome: str) -> tuple[int, str]:
    if outcome == "cancelled":
        return 130, "interrupted"
    if outcome == "error":
        return 5, "internal_error"
    if outcome == "inconclusive":
        return 1, "inconclusive"
    return 1, "case_failed"


def _validate_outcome_identity(outcome: DynamicAgentOutcome, task: Task) -> None:
    if outcome.task.id != task.id:
        raise ValueError("Agent task identity does not match the allocated Run task.")


def _has_web_search_evidence(bundle: EvidenceBundle, run_dir: Path) -> bool:
    """Minimum observed browser support, not a semantic verdict about a site."""
    if bundle.run_id != run_dir.name:
        return False
    activities = {
        event.step_execution_id
        for event in bundle.events
        if event.run_id == bundle.run_id and event.event_type == "action_result" and event.phase == "invoke" and event.payload.get("status") == "passed" and event.step_execution_id
    }
    artifacts = {ref.artifact_id: ref for ref in bundle.artifacts}
    for step in bundle.steps:
        identity = step.step_execution_id
        if identity not in activities or step.action_status != "passed":
            continue
        for phase in step.phase_reports:
            for ref in phase.artifact_refs:
                if (
                    ref.kind == "ui_snapshot"
                    and ref.availability == "available"
                    and ref.step_id == ref.step_execution_id == identity
                    and ref.phase == phase.phase
                    and artifacts.get(ref.artifact_id) == ref
                    and _usable_web_observation(ref, run_dir)
                ):
                    return True
    return False


def _usable_web_observation(ref: EvidenceArtifactRef, run_dir: Path) -> bool:
    relative = ref.path
    if relative is None or relative.is_absolute() or ".." in relative.parts or ref.size_bytes is None or not ref.sha256 or run_dir.is_symlink():
        return False
    root = run_dir.resolve()
    path = root / relative
    try:
        if not path.resolve().is_relative_to(root) or any(item.is_symlink() for item in (path, *path.parents) if item != root and item.is_relative_to(root)):
            return False
        data = RunReportService.read_fact_bytes(path)
        if len(data) != ref.size_bytes or hashlib.sha256(data).hexdigest() != ref.sha256:
            return False
        observation = json.loads(data)
        if not isinstance(observation, dict):
            return False
        url = observation.get("url")
        if not isinstance(url, str) or any(char.isspace() or ord(char) < 32 for char in url) or "\\" in url:
            return False
        parsed = urlsplit(url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username is not None or parsed.password is not None or parsed.port == 0:
            return False
        # These are the two WebUI snapshot layouts captured by the Web harness.
        # A URL, screenshot or title alone does not supply usable page content.
        kind = observation.get("snapshot_type")
        content = observation.get("snapshot") if kind == "aria" else observation.get("text") if kind == "text" else None
        return isinstance(content, str) and bool(content.strip())
    except (OSError, ValueError, ReportGenerationError):
        return False


def _quick_test_target(settings: Settings, target_id: str, application: str | None, private_values: tuple[str, ...]) -> dict[str, str | None]:
    platform = settings.harness.platform
    target: dict[str, str | None] = {"target_id": target_id}
    if platform == "android":
        target["app_id"] = settings.harness.android.app_id
    elif platform == "web":
        target["browser_channel"] = settings.harness.web.channel
        url = settings.harness.web.base_url
        if url is not None:
            decoded, form_decoded = unquote(url), unquote_plus(url)
            if any(value and (value in decoded or value in form_decoded) for value in private_values):
                url = "[redacted URL]"
            else:
                url = RuntimeSecretStore.sanitize_urls(url, whole_url=True)
        target["base_url"] = url
    elif platform == "macos":
        macos = settings.harness.macos
        target["bundle_id"] = macos.bundle_id
        target["application_name"] = macos.app_path.name if macos.app_path else None
    elif platform == "ios":
        ios = settings.harness.ios
        target["bundle_id"] = ios.bundle_id
        target["application_name"] = ios.app_path.name if ios.app_path else None
    elif platform == "windows":
        path = settings.harness.windows.app_path
        target["application_name"] = path.name if path else None
        if path is not None:
            identity = PureWindowsPath(path).as_posix()
            # Compare private values conservatively without changing the executable identity being hashed.
            comparable_path = identity.casefold()
            decoded_path = unquote(identity).replace("\\", "/").casefold()
            comparable_secrets = (value.replace("\\", "/").casefold() for value in private_values if value)
            if not any(value in comparable_path or value in decoded_path for value in comparable_secrets):
                # Only a normalized identifier is retained, never the local path or a digest of a known private value.
                target["application_identity"] = f"sha256:{hashlib.sha256(identity.encode()).hexdigest()}"
        if application:
            target["application_label"] = PureWindowsPath(application).name
    return target


def _redact_metadata_text(text: str, private_values: tuple[str, ...], workspace: Path) -> str:
    roots = {str(workspace.resolve()), workspace.resolve().as_posix()}
    if workspace.is_absolute():
        roots.update((str(workspace), workspace.as_posix()))
    roots.update(root.replace("\\", "\\\\") for root in tuple(roots))
    for root in sorted(roots, key=len, reverse=True):
        text = re.sub(re.escape(root), "<workspace>", text, flags=re.IGNORECASE if workspace.drive else 0)
    for value in private_values:
        if value:
            text = text.replace(value, "***")
    return text
