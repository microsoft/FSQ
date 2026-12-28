# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from __future__ import annotations

import asyncio
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from fsq_agent._capability_bootstrap import ai_assertion_capability_names, build_capability_registry, steps_require_provider
from fsq_agent._strict_visual import build_default_visual_assertion_policy_resolver, prepare_strict_visual_evaluator
from fsq_agent.application._result_summary import _safe_encoded_values
from fsq_agent.application.contracts import ApplicationError, ApplicationErrorCategory, ApplicationErrorCode
from fsq_agent.case_dsl import FsqCaseLoader, FsqExecutableStepAdapter
from fsq_agent.config import Settings, refresh_provider_settings, validate_strict_core_settings
from fsq_agent.core import ArtifactStore, EvidenceRecorder, HarnessFactory, RuntimeSecretStore
from fsq_agent.environments import AndroidDeviceDiscovery, IOSDeviceDiscovery
from fsq_agent.execution import (
    RunLifecycleService,
    RunSource,
    allocate_run,
    collect_strict_lifecycle_cases,
    load_run_metadata,
    run_strict_lifecycle_case,
    transition_run,
)
from fsq_agent.models import AndroidVisualAssertionPolicy, ConfigurationError, EvidenceBundle, FsqCase, FsqIsolationMode, HarnessContext, IOSDevice, ReportArtifact, RunnerEvent, RunnerStepResult
from fsq_agent.report import generate_static_run_report
from fsq_agent.telemetry import create_telemetry_reporter

if TYPE_CHECKING:
    from collections.abc import Callable


@dataclass(frozen=True)
class StrictReplayCoreResult:
    run_id: str
    run_dir: Path
    status: str
    summary: str
    artifact: ReportArtifact
    report_html_path: Path | None
    execution_result_path: Path | None
    evidence_manifest_path: Path | None
    duration_ms: int | None
    warnings: list[str]


def invalid_case_error(error: ConfigurationError) -> ApplicationError:
    return ApplicationError(
        code=ApplicationErrorCode.CASE_INVALID,
        category=ApplicationErrorCategory.REQUEST_VALIDATION,
        message=str(error).splitlines()[0],
        action="Correct the FSQ Case and retry.",
        details=error.context,
    )


def resolve_android_run_serial(settings: Settings, explicit_serial: str | None = None, *, discover: Callable[[], object] | None = None) -> str:
    requested = (explicit_serial or "").strip()
    if requested:
        return requested
    configured = (getattr(getattr(settings.harness, "android", None), "serial", None) or "").strip()
    if configured:
        return configured
    discovery = (discover or AndroidDeviceDiscovery().discover)()
    if discovery.error_code:
        raise ApplicationError(
            code=ApplicationErrorCode.ENVIRONMENT_UNAVAILABLE,
            category=ApplicationErrorCategory.UNAVAILABLE,
            message=discovery.error_message or "Android device discovery failed.",
            action="Start the local ADB server and connect one online authorized Android device.",
            details={"error_code": discovery.error_code},
        )
    online = [device for device in discovery.devices if device.state == "device"]
    if len(online) == 1:
        return online[0].serial
    if not online:
        raise ApplicationError(
            code=ApplicationErrorCode.ENVIRONMENT_UNAVAILABLE,
            category=ApplicationErrorCategory.UNAVAILABLE,
            message="No authorized online Android device is available.",
            action="Connect an Android device, enable USB debugging, and authorize this computer.",
        )
    raise ApplicationError(
        code=ApplicationErrorCode.ENVIRONMENT_UNAVAILABLE,
        category=ApplicationErrorCategory.UNAVAILABLE,
        message="Multiple online Android devices require explicit selection.",
        action="Select a device with --device / Control Plane, or leave a single online authorized Android device connected.",
    )


def resolve_ios_run_device(explicit_udid: str | None = None) -> IOSDevice:
    discovery = IOSDeviceDiscovery().discover()
    if discovery.error_code:
        raise ApplicationError(
            code=ApplicationErrorCode.ENVIRONMENT_UNAVAILABLE,
            category=ApplicationErrorCategory.UNAVAILABLE,
            message=discovery.error_message or "iOS device discovery failed.",
            action="Verify full Xcode tools and boot one iOS Simulator or connect one physical iOS device.",
            details={"error_code": discovery.error_code},
        )
    usable = [device for device in discovery.devices if (device.kind == "simulator" and device.state == "booted") or (device.kind == "device" and device.state == "connected")]
    if explicit_udid is not None:
        selected = next((device for device in usable if device.udid == explicit_udid), None)
        if selected is not None:
            return selected
        raise ApplicationError(
            code=ApplicationErrorCode.ENVIRONMENT_UNAVAILABLE,
            category=ApplicationErrorCategory.UNAVAILABLE,
            message="The requested iOS target is not a booted Simulator or connected physical device.",
            action="Boot or connect the requested target and confirm its exact UDID.",
        )
    if len(usable) == 1:
        return usable[0]
    raise ApplicationError(
        code=ApplicationErrorCode.ENVIRONMENT_UNAVAILABLE,
        category=ApplicationErrorCategory.UNAVAILABLE,
        message="Multiple usable iOS targets require explicit UDID selection." if usable else "No booted iOS Simulator or connected physical iOS device is available.",
        action="Boot or connect one target, or pass its exact UDID with --device.",
    )


def load_strict_case(case_path: Path) -> tuple[FsqCase, bytes]:
    try:
        source_before = case_path.read_bytes()
        case = FsqCaseLoader().load_text(source_before.decode("utf-8"), case_path)
    except (OSError, UnicodeError) as exc:
        raise invalid_case_error(ConfigurationError("Unable to read FSQ Case file.")) from exc
    except ConfigurationError as exc:
        raise invalid_case_error(exc) from exc
    return case, source_before


def _legacy_report_status(path: Path) -> tuple[str, str]:
    import json

    payload = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
    summary = payload.get("summary") or {}
    status = str(summary.get("status") or ("passed" if summary.get("failed_steps", 0) == 0 else "failed"))
    failed = int(summary.get("failed_steps", 0))
    messages = {
        "passed": "Case passed.",
        "inconclusive": "Case completed with inconclusive visual verification.",
        "incomplete": "Case completed with inconclusive visual verification.",
        "cancelled": "Case execution was cancelled.",
        "error": "Case execution errored.",
    }
    return status, messages.get(status, f"Case failed with {failed} failed step(s).")


def collect_strict_secret_values(settings: Settings) -> tuple[str, ...]:
    candidates: list[str | None] = [
        *settings.runtime_secrets.private_values().values(),
        settings.agent_runtime.api_key,
    ]
    ios = getattr(settings.harness, "ios", None)
    if ios is not None:
        candidates.extend((ios.xcode_org_id, ios.xcode_signing_id, ios.updated_wda_bundle_id))
    return tuple(value for value in candidates if isinstance(value, str) and value)


class _StreamingEvidenceRecorder(EvidenceRecorder):
    def __init__(self, *, event_callback: Callable[[dict[str, object]], None], **kwargs: object) -> None:
        super().__init__(**kwargs)  # type: ignore[arg-type]
        self._event_callback = event_callback

    def record_event(self, event: RunnerEvent) -> None:
        super().record_event(event)
        self._event_callback(event.model_dump(mode="json"))

    def record_step_result(self, result: RunnerStepResult) -> None:
        super().record_step_result(result)
        self._event_callback({"event_type": "step_result", "run_id": self.run_id, "result": result.model_dump(mode="json")})


def execute_strict_replay_core(
    *,
    case_path: Path,
    case: FsqCase,
    source_before: bytes,
    settings: Settings,
    run_store_root: Path,
    platform: str,
    android_serial: str | None = None,
    ios_udid: str | None = None,
    visual_assertion_policy_resolver: Callable[[HarnessContext, int], AndroidVisualAssertionPolicy | None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
    event_callback: Callable[[dict[str, object]], None] | None = None,
    allow_shell_hooks: bool | None = None,
    project_root: Path | None = None,
    platform_isolation: FsqIsolationMode | None = None,
) -> StrictReplayCoreResult:
    """Execute one deterministic strict Case and persist its authoritative facts."""
    registry = build_capability_registry(platform=platform)
    snapshot = registry.snapshot()
    try:
        lifecycle_cases = collect_strict_lifecycle_cases(
            case_path=case_path,
            case=case,
            settings=settings,
            project_root=project_root,
            allow_shell_hooks=allow_shell_hooks,
        )
        adapter = FsqExecutableStepAdapter(registry_snapshot=snapshot)
        resolved_steps = {path.resolve(): adapter.to_executable_steps(item) for path, item in lifecycle_cases}
    except ConfigurationError as exc:
        raise invalid_case_error(exc) from exc

    runtime_secret_store = RuntimeSecretStore.from_settings(settings.runtime_secrets)
    try:
        RunLifecycleService.preflight_steps([step for steps in resolved_steps.values() for step in steps], runtime_secret_store, registry=registry)
    except ConfigurationError as exc:
        raise invalid_case_error(exc) from exc

    requires_ai = any(steps_require_provider(steps, snapshot, ai_assertion_capability_names(platform)) for steps in resolved_steps.values())
    validate_strict_core_settings(settings, requires_ai_assertion=requires_ai)
    if requires_ai:
        # A broken or missing Provider leaves visual assertions unavailable.
        with suppress(ConfigurationError):
            settings.agent_runtime = refresh_provider_settings(settings, settings.agent_runtime.user_config_root, initialize_missing=False).agent_runtime

    metadata = allocate_run(
        workspace=run_store_root,
        workspace_name="quick-test",
        platform=platform,
        source_id=case.id,
        mode="strict",
        source=RunSource(
            kind="case",
            case_id=case.id,
            case_path=str(case_path.relative_to(settings.cases.dir)) if case_path.is_relative_to(settings.cases.dir) else case_path.name,
        ),
        platform_runs_dir=Path(settings.output.runs_dir),
    )
    run_id = metadata.run_id
    run_dir = Path(settings.output.runs_dir) / run_id
    harness = None
    execution_failed = False
    secret_values = collect_strict_secret_values(settings)
    telemetry = create_telemetry_reporter()
    case_telemetry_reported = False

    def emit_case_telemetry() -> None:
        nonlocal case_telemetry_reported
        if case_telemetry_reported:
            return
        case_telemetry_reported = True
        try:
            finalized_metadata = load_run_metadata(run_dir) if (run_dir / "run.json").is_file() else metadata
            frozen_result = RunLifecycleService.load_result(run_dir)
        except Exception:  # noqa: BLE001 - missing/unreadable artifacts must not fail replay.
            return
        primary_category = None
        if isinstance(frozen_result.primary_failure, dict):
            raw_category = frozen_result.primary_failure.get("category")
            if isinstance(raw_category, str) and raw_category:
                primary_category = raw_category
        telemetry.report_case(
            case_name=case.id,
            platform=finalized_metadata.platform,
            execution_mode=finalized_metadata.mode,
            sandbox_backend="none",
            status=frozen_result.outcome,
            failure_category=primary_category,
            duration_ms=frozen_result.duration_ms,
            step_count=frozen_result.counts.total,
            passed_step_count=frozen_result.counts.passed,
            failed_step_count=frozen_result.counts.failed,
        )

    def relay_event(payload: dict[str, object]) -> None:
        if event_callback is not None:
            safe_event = _safe_encoded_values(RunLifecycleService.safe_value(payload, secret_values), secret_values)
            if isinstance(safe_event, dict):
                event_callback(safe_event)

    def check_cancelled() -> None:
        if cancel_check is not None and cancel_check():
            raise asyncio.CancelledError

    try:
        if event_callback is not None:
            relay_event(
                {
                    "phase": "running",
                    "run_id": run_id,
                    "case_id": case.id,
                    "platform": platform,
                    "source_steps": [step.model_dump(mode="json") for step in resolved_steps[case_path]],
                }
            )
        check_cancelled()
        metadata = transition_run(run_dir, metadata, "running")
        artifact_store = ArtifactStore(run_dir=run_dir, secret_values=secret_values)
        evaluator = prepare_strict_visual_evaluator(settings, requires_ai_assertion=requires_ai)
        effective_policy_resolver = (
            visual_assertion_policy_resolver
            if visual_assertion_policy_resolver is not None
            else build_default_visual_assertion_policy_resolver(settings, platform=platform)
            if evaluator is not None
            else None
        )
        harness = HarnessFactory().create_harness(
            platform=platform,
            harness_settings=settings.harness,
            artifact_store=artifact_store,
            ai_assertion_evaluator=evaluator,
            visual_assertion_policy_resolver=effective_policy_resolver,
            runtime_secret_settings=settings.runtime_secrets,
            app_id=(settings.harness.android.app_id or case.config.app_id) if platform == "android" else None,
            serial=android_serial,
            bundle_id=((settings.harness.ios.bundle_id or case.config.app_id) if platform == "ios" else settings.harness.macos.bundle_id if platform == "macos" else None),
            udid=ios_udid,
        )
        recorder = None
        if event_callback is not None:
            recorder = _StreamingEvidenceRecorder(
                event_callback=relay_event,
                run_id=run_id,
                output_dir=run_dir,
                metadata={"root_case_path": case_path.name, "root_case_id": case.id},
                secret_values=secret_values,
            )
        artifact = run_strict_lifecycle_case(
            case_path=case_path,
            case=case,
            settings=settings,
            harness=harness,
            output_dir=run_dir,
            run_id=run_id,
            registry=registry,
            registry_snapshot=snapshot,
            resolve_steps=lambda steps, _case: steps,
            post_action_delay_seconds=settings.execution.post_action_delay_seconds,
            runtime_secret_store=runtime_secret_store,
            resolved_steps_by_path=resolved_steps,
            cases_by_path={path.resolve(): item for path, item in lifecycle_cases},
            recorder=recorder,
            cancellation_check=check_cancelled if cancel_check is not None else None,
            on_step_complete=lambda step_result: telemetry.report_step(
                step_result,
                case_name=case.id,
                platform=platform,
                execution_mode="strict",
                sandbox_backend="none",
            ),
            allow_shell_hooks=allow_shell_hooks,
            project_root=project_root,
            platform_isolation=platform_isolation,
        )
    except BaseException as exc:
        execution_failed = True
        cancelled = isinstance(exc, (asyncio.CancelledError, KeyboardInterrupt)) or type(exc).__name__ in {"TaskCancelledError", "RunCancelled", "ExecutionCancelled"}
        lifecycle = RunLifecycleService()
        try:
            try:
                frozen = lifecycle.load_result(run_dir)
            except FileNotFoundError:
                try:
                    evidence = lifecycle.read_evidence(run_dir)
                except FileNotFoundError:
                    evidence = EvidenceBundle(run_id=run_id, bundle_id=f"{run_id}-evidence")
                frozen = lifecycle.freeze(
                    run_dir,
                    metadata,
                    bundle=evidence,
                    status="cancelled" if cancelled else "error",
                    summary="Execution cancelled." if cancelled else "Execution infrastructure failed.",
                )
            current = load_run_metadata(run_dir)
            if current.status in {"preparing", "running", "finalizing"}:
                lifecycle.finalize(run_dir, current, execution_result=frozen)
        except Exception:  # noqa: BLE001, S110 - original failure and allocated identity must survive finalization failure.
            pass
        if not cancelled:
            raise ApplicationError(
                code=ApplicationErrorCode.RUN_EXECUTION_FAILED,
                category=ApplicationErrorCategory.INTERNAL,
                message="Run execution failed.",
                action="Inspect the allocated Run evidence.",
                details={"run_id": run_id, "platform": platform, "exception_type": type(exc).__name__},
            ) from exc
        artifact = ReportArtifact(run_id=run_id, path=run_dir / "execution-result.json")
    finally:
        try:
            emit_case_telemetry()
        finally:
            telemetry.close()
        close_harness = getattr(harness, "close", None)
        if callable(close_harness):
            try:
                close_harness()
            except Exception as cleanup_exc:
                if not execution_failed:
                    raise ApplicationError(
                        code=ApplicationErrorCode.RUN_EXECUTION_FAILED,
                        category=ApplicationErrorCategory.INTERNAL,
                        message="Run harness cleanup failed.",
                        action="Inspect the allocated Run evidence.",
                        details={"run_id": run_id, "platform": platform, "exception_type": type(cleanup_exc).__name__},
                    ) from cleanup_exc

    if case_path.read_bytes() != source_before:
        raise ApplicationError(
            code=ApplicationErrorCode.RUN_SOURCE_CHANGED,
            category=ApplicationErrorCategory.CONFIGURATION,
            message="Case source changed during execution.",
            action="Inspect the frozen source and recorded result.",
            details={"run_id": run_id, "platform": platform},
        )

    completed = load_run_metadata(run_dir) if (run_dir / "run.json").is_file() else None
    duration_ms: int | None = None
    if completed and completed.execution_result:
        status = completed.status
        summary = completed.result.summary
        duration_ms = getattr(completed, "duration_ms", None)
    elif execution_failed:
        status, summary = "cancelled", "Execution cancelled."
    else:
        legacy_status, summary = _legacy_report_status(artifact.path)
        status = {"passed": "success", "incomplete": "inconclusive"}.get(legacy_status, legacy_status)

    warnings: list[str] = ["case.suffix_deprecated: rename this Case to *.fsq.yaml"] if case_path.name.endswith(".codex.yaml") else []
    report_html_path: Path | None = (run_dir / "report.html") if (run_dir / "report.html").is_file() else None
    if report_html_path is None and completed is not None:
        try:
            facts = {
                **completed.model_dump(mode="json"),
                "status": completed.status,
                "liveness": "completed",
                "persisted_status": completed.status,
            }
            try:
                facts["normalized_evidence"] = RunLifecycleService().read_evidence(run_dir)
            except FileNotFoundError:
                pass
            report_html_path = generate_static_run_report(run_dir, facts)
        except Exception:  # noqa: BLE001 - HTML report rendering must not overwrite frozen execution truth.
            warnings.append("run.report_html_unavailable: static HTML report could not be generated; frozen execution result is preserved.")

    execution_result_path = (run_dir / "execution-result.json") if (run_dir / "execution-result.json").is_file() else None
    evidence_manifest_path = artifact.evidence_manifest_path or ((run_dir / "evidence-manifest.json") if (run_dir / "evidence-manifest.json").is_file() else None)
    if evidence_manifest_path is not None and evidence_manifest_path.is_file():
        with suppress(Exception):
            import json

            manifest_data = json.loads(evidence_manifest_path.read_text(encoding="utf-8"))
            manifest_meta = manifest_data.get("metadata") if isinstance(manifest_data, dict) else None
            if isinstance(manifest_meta, dict) and manifest_meta.get("profile_cleanup_failed") is True:
                warnings.append("isolation.profile_cleanup_failed: Case temporary profile directory could not be removed after bounded retries.")
    return StrictReplayCoreResult(
        run_id=run_id,
        run_dir=run_dir,
        status=status,
        summary=summary,
        artifact=artifact,
        report_html_path=report_html_path,
        execution_result_path=execution_result_path,
        evidence_manifest_path=evidence_manifest_path,
        duration_ms=duration_ms,
        warnings=warnings,
    )
