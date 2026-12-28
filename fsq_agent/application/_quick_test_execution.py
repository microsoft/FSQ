# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from __future__ import annotations

import asyncio
import inspect
import re
from pathlib import Path
from typing import TYPE_CHECKING

from fsq_agent.ai_services import build_quick_test_case_naming_analyzer
from fsq_agent.application._quick_test import prepare_quick_test, resolve_explicit_save_destination
from fsq_agent.application._quick_test_diagnosis import build_quick_test_run_diagnosis
from fsq_agent.application._result_summary import _safe_encoded_values, _safe_text, primary_summary
from fsq_agent.application.contracts.quick_test import (
    QuickTestPrepareRequest,
    QuickTestPrepareResult,
    QuickTestReplayRequest,
    QuickTestRunResult,
    QuickTestVerifyOnSaveResult,
)
from fsq_agent.application.contracts.shared import ApplicationError, ApplicationErrorCategory, ApplicationErrorCode
from fsq_agent.application.doctor import diagnose_platform_settings
from fsq_agent.case_dsl import FsqCaseLoader, format_inherited_lifecycle_comment
from fsq_agent.config import load_project_config, resolve_run_store_root, validate_runtime_settings
from fsq_agent.execution import DynamicExecutionRequest, DynamicExecutionService, RunLifecycleService, load_run_metadata, publish_recorded_case
from fsq_agent.models import ConfigurationError, Task, VerificationResult
from fsq_agent.telemetry import create_telemetry_reporter

if TYPE_CHECKING:
    from collections.abc import Callable


def _emit_explore_run_telemetry(run_dir: Path) -> None:
    if not (run_dir / "run.json").is_file() or not (run_dir / "execution-result.json").is_file():
        return
    reporter = create_telemetry_reporter()
    try:
        metadata = load_run_metadata(run_dir)
        execution_result = RunLifecycleService.load_result(run_dir)
        reporter.report_persisted_run(metadata, execution_result, sandbox_backend="none")
    except Exception:  # noqa: BLE001, S110 - telemetry must never affect Explore execution outcomes.
        pass
    finally:
        reporter.close()


async def run_quick_test(request: QuickTestPrepareRequest, *, agent_factory, event_sink=None, check_cancelled: Callable[[], None] | None = None) -> QuickTestRunResult:
    if check_cancelled:
        check_cancelled()
    await _emit(event_sink, {"phase": "preparing", "message": "Checking prerequisites and identifying the goal's application."})
    try:
        prepared = prepare_quick_test(request, check_cancelled=check_cancelled)
    except ApplicationError as error:
        categories = {
            ApplicationErrorCode.QUICK_TEST_PREREQUISITES: ApplicationErrorCategory.UNAVAILABLE,
            ApplicationErrorCode.QUICK_TEST_INFERENCE_FAILED: ApplicationErrorCategory.UNAVAILABLE,
            ApplicationErrorCode.QUICK_TEST_DISCOVERY_FAILED: ApplicationErrorCategory.UNAVAILABLE,
        }
        raise ApplicationError(code=error.code, category=categories.get(error.code, error.category), message=error.message, action=error.action, details=error.details) from None
    return await execute_prepared_quick_test(prepared, request.goal, agent_factory=agent_factory, event_sink=event_sink, check_cancelled=check_cancelled)


async def execute_prepared_quick_test(prepared: QuickTestPrepareResult, goal: str, *, agent_factory, event_sink=None, check_cancelled: Callable[[], None] | None = None) -> QuickTestRunResult:
    if check_cancelled:
        check_cancelled()
    settings = prepared.settings.model_copy(deep=True)
    secrets = (*settings.runtime_secrets.private_values().values(), settings.agent_runtime.api_key)
    if settings.harness.platform == "ios":
        ios = settings.harness.ios
        secrets += tuple(value for value in (ios.xcode_org_id, ios.xcode_signing_id, ios.updated_wda_bundle_id) if value)
    preparation_warnings = ["quick_test.ios_application_installation_unverified"] if prepared.installation_unverified else []

    def safe(text):
        return _safe_text(str(text), secrets)

    try:
        diagnosis = diagnose_platform_settings(settings)
        validate_runtime_settings(settings)
    except Exception:  # noqa: BLE001 -- do not expose configuration or backend details.
        raise ApplicationError(
            code=ApplicationErrorCode.QUICK_TEST_PREREQUISITES,
            category=ApplicationErrorCategory.UNAVAILABLE,
            message="Quick Test execution prerequisites could not be validated.",
            action="Recheck Provider and platform readiness.",
        ) from None
    if diagnosis.commands.case_create.status != "ready":
        raise ApplicationError(
            code=ApplicationErrorCode.QUICK_TEST_PREREQUISITES,
            category=ApplicationErrorCategory.UNAVAILABLE,
            message="Quick Test execution prerequisites are not ready.",
            action="Recheck Provider, platform, and the selected device or browser.",
        )
    if check_cancelled:
        check_cancelled()
    if agent_factory is None:
        raise ApplicationError(code=ApplicationErrorCode.CONFIGURATION_INVALID, category=ApplicationErrorCategory.CONFIGURATION, message="A Quick Test Agent factory is required.")

    async def progress(event):
        # Existing Run events are sanitized again at the transport-neutral boundary.
        value = event.model_dump(mode="json")
        value = RunLifecycleService.safe_value(value, secrets)
        value = _safe_encoded_values(value, secrets)
        await _emit(event_sink, value)

    task = Task(id=re.sub(r"[^a-z0-9]+", "-", goal.casefold()).strip("-")[:80] or "quick-test", name=goal, description=goal, planning_reference_kind="goal", planning_reference_text=goal)
    base = {
        "platform": settings.harness.platform,
        "target_id": prepared.target_id,
        "target": prepared.target,
        "application": safe(prepared.application),
    }
    message = "Executing the prepared Quick Test goal."
    if prepared.installation_unverified:
        message = "Executing against the explicit iOS bundle ID; installation could not be verified before execution."
    await _emit(event_sink, {"phase": "running", "message": message, "application": base["application"]})
    try:
        execution = await DynamicExecutionService(agent=agent_factory(settings)).execute(
            DynamicExecutionRequest(
                task=task,
                settings=settings,
                event_sink=progress,
                record=True,
                allow_recording_failure=True,
                cancellation_check=check_cancelled,
                requires_web_search_evidence=prepared.requires_web_search_evidence,
                quick_test_target_id=prepared.target_id,
                quick_test_application=prepared.application,
                windows_preset_id=prepared.windows_preset_id,
                platform_isolation=prepared.platform_isolation,
                allow_shell_hooks=prepared.allow_shell_hooks,
                project_root=prepared.project_root,
            )
        )
    except (asyncio.CancelledError, KeyboardInterrupt, Exception) as error:
        context = getattr(error, "context", {})
        run_id = getattr(error, "run_id", None) or (context.get("run_id") if isinstance(context, dict) else None)
        cancelled = isinstance(error, (asyncio.CancelledError, KeyboardInterrupt)) or type(error).__name__ in {"TaskCancelledError", "ExecutionCancelled", "RunCancelled"}
        if not run_id:
            if cancelled:
                raise
            raise ApplicationError(
                code=ApplicationErrorCode.RUN_EXECUTION_FAILED,
                category=ApplicationErrorCategory.INTERNAL,
                message="Quick Test execution could not start.",
                details={"stage": "execution_start", "exception_type": type(error).__name__},
            ) from None
        paths = _paths(settings.output.runs_dir, run_id)
        frozen = None
        if paths["execution_result_path"]:
            try:
                frozen = RunLifecycleService.load_result(paths["execution_result_path"].parent)
            except (OSError, ValueError):
                pass
            _emit_explore_run_telemetry(paths["execution_result_path"].parent)
        verification = None
        if frozen and frozen.verification.get("status") in {"success", "failed", "inconclusive", "cancelled", "error"}:
            verification = VerificationResult.model_validate(_safe_encoded_values(RunLifecycleService.safe_value(frozen.verification, secrets), secrets))
        recovered_status = frozen.outcome if frozen else ("cancelled" if cancelled else "error")
        recovered_summary = safe(frozen.summary) if frozen else ("Quick Test cancelled." if cancelled else "Quick Test execution stopped.")
        recovered_warnings = [*preparation_warnings, "quick_test.execution_processing_stopped"]
        recovered_diagnosis = build_quick_test_run_diagnosis(
            status=recovered_status,
            summary=recovered_summary,
            verification_status=verification.status if verification else None,
            execution_result_path=paths["execution_result_path"],
            evidence_manifest_path=paths["evidence_manifest_path"],
            repro_case_path=paths["candidate_case_path"],
            report_path=paths["report_path"],
            warnings=recovered_warnings,
            secrets=secrets,
        )
        recovered = QuickTestRunResult(
            **base,
            run_id=run_id,
            status=recovered_status,
            summary=recovered_summary,
            **paths,
            verification=verification,
            duration_ms=frozen.duration_ms if frozen else None,
            diagnosis=recovered_diagnosis,
            warnings=recovered_warnings,
        )
        if cancelled or (frozen and frozen.outcome == "error"):
            return recovered
        raise ApplicationError(
            code=ApplicationErrorCode.RUN_EXECUTION_FAILED,
            category=ApplicationErrorCategory.INTERNAL,
            message="Quick Test execution processing failed; retained execution facts are available.",
            details={**recovered.model_dump(mode="json"), "execution_status": frozen.outcome if frozen else None},
        ) from None
    result = execution.task_result
    _emit_explore_run_telemetry(Path(settings.output.runs_dir) / result.report.run_id)
    await _emit(event_sink, {"phase": "finalizing", "message": "Collecting completed execution and artifact facts.", "run_id": result.report.run_id})
    recording = execution.recording
    paths = _paths(settings.output.runs_dir, result.report.run_id, report=result.report.path, candidate=recording.recorded_case_path if recording and recording.status == "recorded" else None)
    verification = VerificationResult.model_validate(_safe_encoded_values(RunLifecycleService.safe_value(result.verification.model_dump(), secrets), secrets))
    warnings = [*preparation_warnings, *(safe(item) for item in recording.warnings)] if recording else [*preparation_warnings, "case.recording_unavailable"]
    if recording and recording.status != "recorded":
        warnings.append("case.recording_failed")
        warnings.extend(safe(item) for item in recording.errors)
    if paths["report_path"] is None:
        warnings.append("quick_test.rich_report_unavailable")
    if paths["evidence_manifest_path"] is None:
        warnings.append("quick_test.evidence_manifest_unavailable")
    saved_case_path: Path | None = None
    save_case_outcome: str | None = None
    if prepared.save_case is not None and prepared.save_case is not False:
        saved_case_path, save_case_outcome, save_warnings = _promote_quick_test_case(
            prepared=prepared,
            settings=settings,
            goal=goal,
            status=result.status,
            candidate_path=paths["candidate_case_path"],
            recording=recording,
        )
        warnings.extend(safe(item) for item in save_warnings)
    verify_on_save_result: QuickTestVerifyOnSaveResult | None = None
    if prepared.verify_on_save:
        verify_on_save_result = await _run_verify_on_save(
            prepared=prepared,
            saved_case_path=saved_case_path,
            save_case_outcome=save_case_outcome,
            event_sink=event_sink,
            check_cancelled=check_cancelled,
            safe=safe,
        )
    final_summary = safe(primary_summary(result))
    run_diagnosis = build_quick_test_run_diagnosis(
        status=result.status,
        summary=final_summary,
        save_case_outcome=save_case_outcome,
        verification_status=verification.status if verification else None,
        execution_result_path=paths["execution_result_path"],
        evidence_manifest_path=paths["evidence_manifest_path"],
        repro_case_path=paths["candidate_case_path"],
        report_path=paths["report_path"],
        warnings=warnings,
        secrets=secrets,
    )
    return QuickTestRunResult(
        **base,
        run_id=result.report.run_id,
        status=result.status,
        summary=final_summary,
        verification=verification,
        duration_ms=result.duration_ms,
        **paths,
        case_name=safe(recording.case_name) if recording and recording.case_name else None,
        recording_draft=recording.draft if recording else None,
        saved_case_path=saved_case_path,
        save_case_outcome=save_case_outcome,  # type: ignore[arg-type]
        verify_on_save=verify_on_save_result,
        diagnosis=run_diagnosis,
        warnings=warnings,
    )


async def _run_verify_on_save(
    *,
    prepared: QuickTestPrepareResult,
    saved_case_path: Path | None,
    save_case_outcome: str | None,
    event_sink,
    check_cancelled: Callable[[], None] | None,
    safe: Callable[[object], str],
) -> QuickTestVerifyOnSaveResult:
    if saved_case_path is None or save_case_outcome not in {"created", "unchanged"}:
        return QuickTestVerifyOnSaveResult(
            status="skipped",
            summary="Verify-on-save skipped because no Case was saved.",
            case_path=saved_case_path,
        )
    await _emit(
        event_sink,
        {
            "phase": "verifying",
            "message": f"Running cold strict replay verification for {saved_case_path.name}...",
            "case_path": str(saved_case_path),
        },
    )
    from fsq_agent.application._quick_test_replay import replay_quick_test

    project_root = (prepared.project_root or saved_case_path.parent).resolve()
    replay_device: str | None = None
    if prepared.platform in {"android", "ios", "web"} and prepared.target_id and prepared.target_id != f"{prepared.platform}-app":
        replay_device = prepared.target_id
    replay_request = QuickTestReplayRequest(
        case_path=saved_case_path,
        current_directory=project_root,
        app=prepared.request_app,
        device=replay_device,
        url=prepared.request_url if prepared.platform == "web" else None,
        launch_args=list(prepared.request_launch_args) if prepared.platform == "windows" else [],
        window_title_re=prepared.request_window_title_re if prepared.platform == "windows" else None,
        external_popups=prepared.request_external_popups if prepared.platform == "windows" else None,
        secret_env=list(prepared.request_secret_env),
        user_config_root=prepared.user_config_root,
        allow_shell_hooks=prepared.allow_shell_hooks,
    )

    def _cancel_flag() -> bool:
        if check_cancelled is None:
            return False
        try:
            check_cancelled()
        except BaseException:  # noqa: BLE001
            return True
        return False

    try:
        replay_result = replay_quick_test(replay_request, cancel_check=_cancel_flag if check_cancelled is not None else None)
    except ApplicationError as exc:
        return QuickTestVerifyOnSaveResult(
            status="error",
            summary=safe(exc.message),
            case_path=saved_case_path,
            warnings=[exc.code.value],
        )
    return QuickTestVerifyOnSaveResult(
        status=replay_result.status,
        summary=safe(replay_result.summary),
        run_id=replay_result.run_id,
        case_path=replay_result.case_path,
        duration_ms=replay_result.duration_ms,
        report_path=replay_result.report_path,
        execution_result_path=replay_result.execution_result_path,
        evidence_manifest_path=replay_result.evidence_manifest_path,
        diagnosis=replay_result.diagnosis,
        warnings=[safe(item) for item in replay_result.warnings],
    )


def _candidate_step_summaries(candidate_path: Path) -> list[str]:
    try:
        parsed = FsqCaseLoader().load_case(candidate_path)
    except Exception:  # noqa: BLE001 -- best-effort safe summaries only.
        return []
    summaries: list[str] = []
    for command in parsed.commands[:24]:
        if isinstance(command, str):
            summaries.append(command[:120])
        elif isinstance(command, dict) and command:
            name = next(iter(command.keys()))
            summaries.append(str(name)[:120])
    return summaries


def _promote_quick_test_case(
    *,
    prepared: QuickTestPrepareResult,
    settings,
    goal: str,
    status: str,
    candidate_path: Path | None,
    recording,
) -> tuple[Path | None, str, list[str]]:
    if status != "success":
        return None, "skipped", ["quick_test.save_skipped_non_passing"]
    if recording is None or recording.status != "recorded" or recording.draft or candidate_path is None or not candidate_path.is_file():
        extra_warnings: list[str] = []
        if recording is not None:
            for item in getattr(recording, "warnings", ()) or ():
                if isinstance(item, str) and item and item not in extra_warnings:
                    extra_warnings.append(item)
        return None, "skipped", ["quick_test.save_skipped_invalid_recording", *extra_warnings]
    project_root = (prepared.project_root or Path.cwd()).resolve()
    save_spec = prepared.save_case
    if save_spec is True:
        try:
            suggestion = build_quick_test_case_naming_analyzer(settings).suggest(
                platform=settings.harness.platform,
                goal=goal,
                step_summaries=_candidate_step_summaries(candidate_path),
            )
        except Exception:  # noqa: BLE001 -- preserve Run and candidate on naming failure.
            return (
                None,
                "naming_failed",
                [
                    ApplicationErrorCode.QUICK_TEST_CASE_NAMING_FAILED.value,
                    f"Run-local recorded candidate preserved at {candidate_path}. Retry with --save <module>/<slug>.",
                ],
            )
        destination_dir = (project_root / "fsq-tests" / settings.harness.platform / suggestion.module).resolve(strict=False)
        if not destination_dir.is_relative_to(project_root):
            return None, "naming_failed", [ApplicationErrorCode.QUICK_TEST_CASE_NAMING_FAILED.value]
        case_slug = suggestion.slug
    else:
        try:
            destination_dir, case_slug = resolve_explicit_save_destination(
                save_spec=str(save_spec),
                project_root=project_root,
                platform=settings.harness.platform,
            )
        except (ConfigurationError, ValueError):
            return None, "failed", ["quick_test.save_invalid_destination"]
    try:
        published_path, outcome = publish_recorded_case(
            candidate_path=candidate_path,
            destination_directory=destination_dir,
            platform=settings.harness.platform,
            case_name=case_slug,
            header_comment=prepared.inherited_lifecycle_comment,
        )
    except ConfigurationError as exc:
        code = (exc.context or {}).get("code") if isinstance(getattr(exc, "context", None), dict) else None
        if isinstance(code, str) and code:
            return None, "failed", [code, str(exc)]
        return None, "failed", ["case.publication_failed"]
    except OSError:
        return None, "failed", ["case.publication_failed"]
    if outcome == "conflict":
        return None, "conflict", ["case.publication_conflict"]
    if published_path is None:
        return None, "failed", ["case.publication_failed"]
    return published_path, outcome, []


def promote_recorded_quick_test_candidate(
    *,
    platform: str,
    goal: str,
    status: str,
    candidate_path: Path | None,
    recording_draft: bool | None,
    save_case: str | bool,
    project_root: Path,
    user_config_root: Path | None = None,
    publication_bytes: bytes | None = None,
    expected_candidate_sha256: str | None = None,
) -> tuple[Path | None, str, list[str]]:
    """Host-side --save promotion gate for an already recorded candidate (e.g. recovered from Windows Sandbox)."""
    from fsq_agent.config import load_platform_settings

    if status != "success":
        return None, "skipped", ["quick_test.save_skipped_non_passing"]
    if recording_draft is True or candidate_path is None or not candidate_path.is_file():
        return None, "skipped", ["quick_test.save_skipped_invalid_recording"]
    if publication_bytes is not None:
        try:
            platform_runs_dir = resolve_run_store_root(user_config_root) / ".fsq" / "runs" / platform
        except ConfigurationError:
            return None, "failed", ["case.publication_failed"]
        if candidate_path.parent.parent != platform_runs_dir:
            return None, "failed", ["case.publication_failed"]

    resolved_project_root = project_root.expanduser().resolve()
    if save_case is True:
        try:
            settings = load_platform_settings(platform, user_config_root=user_config_root)
            suggestion = build_quick_test_case_naming_analyzer(settings).suggest(
                platform=platform,
                goal=goal,
                step_summaries=_candidate_step_summaries(candidate_path),
            )
        except Exception:  # noqa: BLE001 -- preserve Run and candidate on naming failure.
            return (
                None,
                "naming_failed",
                [
                    ApplicationErrorCode.QUICK_TEST_CASE_NAMING_FAILED.value,
                    f"Run-local recorded candidate preserved at {candidate_path}. Retry with --save <module>/<slug>.",
                ],
            )
        destination_dir = (resolved_project_root / "fsq-tests" / platform / suggestion.module).resolve(strict=False)
        if not destination_dir.is_relative_to(resolved_project_root):
            return None, "naming_failed", [ApplicationErrorCode.QUICK_TEST_CASE_NAMING_FAILED.value]
        case_slug = suggestion.slug
    else:
        try:
            destination_dir, case_slug = resolve_explicit_save_destination(
                save_spec=str(save_case),
                project_root=resolved_project_root,
                platform=platform,
            )
        except (ConfigurationError, ValueError):
            return None, "failed", ["quick_test.save_invalid_destination"]
    header_comment: str | None = None
    try:
        project_cfg = load_project_config(resolved_project_root)
        platform_cfg = project_cfg.platform_config(platform) if project_cfg is not None else None
        header_comment = format_inherited_lifecycle_comment(platform, platform_cfg.case_lifecycle if platform_cfg is not None else None)
    except ConfigurationError:
        header_comment = None
    try:
        published_path, outcome = publish_recorded_case(
            candidate_path=candidate_path,
            destination_directory=destination_dir,
            platform=platform,
            case_name=case_slug,
            publication_bytes=publication_bytes,
            expected_candidate_sha256=expected_candidate_sha256,
            header_comment=header_comment,
        )
    except ConfigurationError as exc:
        code = (exc.context or {}).get("code") if isinstance(getattr(exc, "context", None), dict) else None
        if isinstance(code, str) and code:
            return None, "failed", [code, str(exc)]
        return None, "failed", ["case.publication_failed"]
    except OSError:
        return None, "failed", ["case.publication_failed"]
    if outcome == "conflict":
        return None, "conflict", ["case.publication_conflict"]
    if published_path is None:
        return None, "failed", ["case.publication_failed"]
    return published_path, outcome, []


async def _emit(sink, value) -> None:
    if sink:
        result = sink(value)
        if inspect.isawaitable(result):
            await result


def _paths(runs_dir: Path, run_id: str, *, report: Path | None = None, candidate: Path | None = None) -> dict:
    root = Path(runs_dir).resolve()
    directory = root / run_id
    if not run_id or Path(run_id).name != run_id or directory.resolve().parent != root:
        raise ApplicationError(code=ApplicationErrorCode.RUN_METADATA_INVALID, category=ApplicationErrorCategory.INTERNAL, message="Quick Test Run identity is invalid.")

    def available(path):
        if path is None:
            return None
        path = Path(path).absolute()
        try:
            path.relative_to(directory)
            if path.resolve().is_relative_to(directory) and not any(part.is_symlink() for part in (path, *path.parents) if part.is_relative_to(directory)) and path.is_file():
                return path
        except (OSError, ValueError):
            pass
        return None

    return {
        "report_path": available(report) if report and Path(report).name != "execution-result.json" else available(directory / "report.md"),
        "execution_result_path": available(directory / "execution-result.json"),
        "evidence_manifest_path": available(directory / "evidence-manifest.json"),
        "candidate_case_path": available(candidate or directory / "recorded.fsq.yaml"),
    }
