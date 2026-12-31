# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from __future__ import annotations

import asyncio
import inspect
import json
import os
import re
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fsq_agent._capability_bootstrap import build_capability_registry
from fsq_agent.ai_services import build_case_repair_analyzer, build_quick_test_case_naming_analyzer
from fsq_agent.application._quick_test import prepare_quick_test, resolve_explicit_save_destination
from fsq_agent.application._quick_test_diagnosis import build_quick_test_run_diagnosis
from fsq_agent.application._result_summary import _safe_encoded_values, _safe_text, primary_summary
from fsq_agent.application.contracts.quick_test import (
    QuickTestPrepareRequest,
    QuickTestPrepareResult,
    QuickTestReplayRequest,
    QuickTestRunResult,
    QuickTestStaticCheckResult,
    QuickTestVerifyOnSaveResult,
)
from fsq_agent.application.contracts.shared import ApplicationError, ApplicationErrorCategory, ApplicationErrorCode
from fsq_agent.application.doctor import diagnose_platform_settings
from fsq_agent.case_dsl import (
    REPAIR_ASSERTION_WEAKENED_ERROR_CODE,
    FsqCaseLoader,
    format_inherited_lifecycle_comment,
    run_case_static_check,
    summarize_repair_changes,
    validate_repair_assertion_guardrail,
)
from fsq_agent.config import load_project_config, resolve_run_store_root, validate_runtime_settings
from fsq_agent.execution import DynamicExecutionRequest, DynamicExecutionService, RunLifecycleService, load_run_metadata, publish_recorded_case
from fsq_agent.models import ConfigurationError, Task, VerificationResult
from fsq_agent.telemetry import create_telemetry_reporter

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence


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
    save_requested = prepared.save_case is not None and prepared.save_case is not False
    effective_verify = prepared.verify_on_save or prepared.auto_repair
    candidate_path = paths["candidate_case_path"]
    recording_eligible = result.status == "success" and recording is not None and recording.status == "recorded" and not recording.draft and candidate_path is not None and candidate_path.is_file()

    static_check_result: QuickTestStaticCheckResult | None = None
    saved_case_path: Path | None = None
    save_case_outcome: str | None = None
    verify_on_save_result: QuickTestVerifyOnSaveResult | None = None

    if save_requested and recording_eligible and candidate_path is not None:
        # Stage A: unified static check (hard errors always enforced; hygiene warnings gated by prepared.static_check).
        static_check_result = run_recorded_case_static_check(
            candidate_path,
            include_warnings=prepared.static_check,
            project_root=prepared.project_root,
            recording_skipped_calls=recording.skipped_tool_calls if recording is not None else (),
        )
        for warning in static_check_result.warnings:
            safe_warning = safe(warning)
            if safe_warning not in warnings:
                warnings.append(safe_warning)
        if not static_check_result.passed:
            save_case_outcome = "failed"
            for err in static_check_result.errors:
                safe_err = safe(err)
                if safe_err not in warnings:
                    warnings.append(safe_err)
            if effective_verify:
                verify_on_save_result = QuickTestVerifyOnSaveResult(
                    status="skipped",
                    summary="Verify-on-save skipped because Stage A static check failed.",
                    case_path=candidate_path,
                )
        elif effective_verify:
            # Stage B: Verify-Before-Publish — cold strict replay on Run-local candidate BEFORE touching target repo.
            first_replay = await _run_candidate_cold_replay(
                prepared=prepared,
                candidate_path=candidate_path,
                event_sink=event_sink,
                check_cancelled=check_cancelled,
                safe=safe,
            )
            if first_replay.status == "success":
                saved_case_path, save_case_outcome, save_warnings = _promote_quick_test_case(
                    prepared=prepared,
                    settings=settings,
                    goal=goal,
                    status=result.status,
                    candidate_path=candidate_path,
                    recording=recording,
                )
                warnings.extend(safe(item) for item in save_warnings)
                verify_on_save_result = first_replay.model_copy(update={"case_path": saved_case_path or candidate_path})
            elif prepared.auto_repair and first_replay.status not in {"cancelled", "skipped"}:
                await _emit(
                    event_sink,
                    {
                        "phase": "repairing",
                        "message": "Cold strict replay failed; running single-round guarded auto-repair...",
                        "case_path": str(candidate_path),
                    },
                )
                repaired_path, repair_summary, repair_error_code, repair_message = attempt_guarded_single_round_repair(
                    settings=settings,
                    goal=goal,
                    candidate_path=candidate_path,
                    replay_result=first_replay,
                    project_root=prepared.project_root,
                    safe=safe,
                )
                if repaired_path is None:
                    save_case_outcome = "skipped"
                    merged_warnings = list(first_replay.warnings)
                    if repair_error_code and repair_error_code not in merged_warnings:
                        merged_warnings.append(repair_error_code)
                    verify_on_save_result = first_replay.model_copy(
                        update={
                            "status": "failed",
                            "summary": repair_message,
                            "repaired": False,
                            "repair_summary": [],
                            "repair_error_code": repair_error_code,
                            "warnings": merged_warnings,
                        }
                    )
                else:
                    second_replay = await _run_candidate_cold_replay(
                        prepared=prepared,
                        candidate_path=repaired_path,
                        event_sink=event_sink,
                        check_cancelled=check_cancelled,
                        safe=safe,
                    )
                    if second_replay.status == "success":
                        saved_case_path, save_case_outcome, save_warnings = _promote_quick_test_case(
                            prepared=prepared,
                            settings=settings,
                            goal=goal,
                            status=result.status,
                            candidate_path=repaired_path,
                            recording=recording,
                            repaired=True,
                        )
                        warnings.extend(safe(item) for item in save_warnings)
                        static_check_result = run_recorded_case_static_check(
                            repaired_path,
                            include_warnings=prepared.static_check,
                            project_root=prepared.project_root,
                        )
                        verify_on_save_result = second_replay.model_copy(
                            update={
                                "case_path": saved_case_path or repaired_path,
                                "repaired": True,
                                "repair_summary": repair_summary,
                            }
                        )
                    else:
                        save_case_outcome = "skipped"
                        verify_on_save_result = second_replay.model_copy(
                            update={
                                "repaired": False,
                                "repair_summary": repair_summary,
                            }
                        )
            else:
                # Verify failed without auto-repair: zero target repo writes, preserve candidate in <run_dir>.
                save_case_outcome = "skipped"
                verify_on_save_result = first_replay
        else:
            saved_case_path, save_case_outcome, save_warnings = _promote_quick_test_case(
                prepared=prepared,
                settings=settings,
                goal=goal,
                status=result.status,
                candidate_path=candidate_path,
                recording=recording,
            )
            warnings.extend(safe(item) for item in save_warnings)
    elif save_requested:
        saved_case_path, save_case_outcome, save_warnings = _promote_quick_test_case(
            prepared=prepared,
            settings=settings,
            goal=goal,
            status=result.status,
            candidate_path=candidate_path,
            recording=recording,
        )
        warnings.extend(safe(item) for item in save_warnings)
        if effective_verify:
            verify_on_save_result = QuickTestVerifyOnSaveResult(
                status="skipped",
                summary="Verify-on-save skipped because no Case was saved.",
                case_path=saved_case_path,
            )
    elif effective_verify:
        verify_on_save_result = QuickTestVerifyOnSaveResult(
            status="skipped",
            summary="Verify-on-save skipped because no Case was saved.",
            case_path=None,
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
        static_check=static_check_result,
        verify_on_save=verify_on_save_result,
        diagnosis=run_diagnosis,
        warnings=warnings,
    )


def run_recorded_case_static_check(
    candidate_path: Path,
    *,
    include_warnings: bool = True,
    project_root: Path | None = None,
    recording_skipped_calls: Sequence[Mapping[str, Any]] = (),
    text_override: str | None = None,
) -> QuickTestStaticCheckResult:
    """Run the unified Stage A static check on a recorded candidate Case."""
    try:
        text = text_override if text_override is not None else candidate_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return QuickTestStaticCheckResult(
            enabled=include_warnings,
            passed=False,
            errors=["case.invalid: Recorded candidate Case is unreadable or not valid UTF-8."],
            warnings=[],
        )
    static_res = run_case_static_check(
        text=text,
        path=candidate_path,
        registry_snapshot_factory=lambda platform: build_capability_registry(platform=platform).snapshot(),
        project_root=project_root,
        include_warnings=include_warnings,
        recording_skipped_calls=recording_skipped_calls,
    )
    return QuickTestStaticCheckResult(
        enabled=include_warnings,
        passed=static_res.valid,
        errors=[f"{item.code}: {item.message}" for item in static_res.errors],
        warnings=list(static_res.warnings),
    )


_NON_SNAPSHOT_JSON_NAMES = frozenset({"run.json", "manifest.json", "recording.json", "execution-result.json"})


def _load_uia_snapshot_excerpt(evidence_manifest_path: Path | None) -> str | None:
    if evidence_manifest_path is None or not evidence_manifest_path.is_file():
        return None
    run_dir = evidence_manifest_path.parent.resolve()
    try:
        manifest = json.loads(evidence_manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        manifest = None
    artifacts = manifest.get("artifacts") if isinstance(manifest, dict) else None
    if isinstance(artifacts, list):
        for item in reversed(artifacts):
            if not isinstance(item, dict):
                continue
            kind = str(item.get("kind") or "").lower()
            rel = item.get("relative_path") or item.get("path")
            if not isinstance(rel, str) or not rel:
                continue
            if Path(rel).name in _NON_SNAPSHOT_JSON_NAMES:
                continue
            if any(marker in kind for marker in ("uia", "ui_snapshot", "ui_tree", "hierarchy", "dom", "snapshot", "tree")) or "ui-snapshots" in rel:
                candidate = (run_dir / rel).resolve()
                if candidate.is_relative_to(run_dir) and candidate.is_file() and candidate.stat().st_size <= 256 * 1024:
                    try:
                        return candidate.read_text(encoding="utf-8", errors="replace")[:8000]
                    except OSError:
                        continue
    snapshots_dir = run_dir / "artifacts" / "ui-snapshots"
    if snapshots_dir.is_dir():
        for candidate in sorted(snapshots_dir.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
            resolved = candidate.resolve()
            if resolved.is_relative_to(run_dir) and resolved.is_file() and resolved.stat().st_size <= 256 * 1024:
                try:
                    return resolved.read_text(encoding="utf-8", errors="replace")[:8000]
                except OSError:
                    continue
    return None


def _collect_failure_screenshot_paths(replay_result: QuickTestVerifyOnSaveResult) -> list[str]:
    paths: list[str] = []
    seen: set[str] = set()
    run_dir = replay_result.evidence_manifest_path.parent.resolve() if replay_result.evidence_manifest_path is not None else None

    def _add(raw_path: str) -> None:
        if not raw_path or raw_path in seen:
            return
        candidate = Path(raw_path)
        if not candidate.is_absolute() and run_dir is not None:
            candidate = (run_dir / candidate).resolve()
        resolved_str = str(candidate)
        if resolved_str not in seen:
            seen.add(resolved_str)
            paths.append(resolved_str)

    diag = replay_result.diagnosis
    if diag is not None:
        for item in diag.key_screenshots:
            if isinstance(item, str) and item.strip():
                _add(item.strip())

    if replay_result.evidence_manifest_path is not None and replay_result.evidence_manifest_path.is_file() and run_dir is not None:
        try:
            manifest = json.loads(replay_result.evidence_manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            manifest = None
        artifacts = manifest.get("artifacts") if isinstance(manifest, dict) else None
        if isinstance(artifacts, list):
            for item in reversed(artifacts):
                if len(paths) >= 4:
                    break
                if not isinstance(item, dict):
                    continue
                kind = str(item.get("kind") or "").lower()
                rel = item.get("relative_path") or item.get("path")
                if not isinstance(rel, str) or not rel:
                    continue
                if "screenshot" in kind or rel.lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
                    candidate = (run_dir / rel).resolve()
                    if candidate.is_relative_to(run_dir) and candidate.is_file():
                        _add(str(candidate))
    return paths


def _write_atomic_bytes(path: Path, data: bytes) -> None:
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def attempt_guarded_single_round_repair(
    *,
    settings: Any,
    goal: str,
    candidate_path: Path,
    replay_result: QuickTestVerifyOnSaveResult,
    project_root: Path | None = None,
    candidate_text_override: str | None = None,
    safe: Callable[[object], str] = str,
) -> tuple[Path | None, list[str], str | None, str]:
    """Perform at most one guarded repair round and enforce deterministic assertion + static-check guardrails.

    Returns `(repaired_path, repair_summary, error_code, message)`.
    """
    try:
        original_text = candidate_text_override if candidate_text_override is not None else candidate_path.read_text(encoding="utf-8")
        original_case = FsqCaseLoader().load_text(original_text, candidate_path)
    except (OSError, UnicodeError, ConfigurationError) as exc:
        return None, [], "repair.source_invalid", safe(f"Auto-repair could not load candidate Case: {exc}")

    snapshot = build_capability_registry(platform=original_case.config.platform).snapshot()
    diag = replay_result.diagnosis
    failed_step = diag.failed_step if diag is not None else None
    diagnosis_dict = diag.model_dump(mode="json") if diag is not None else None
    screenshot_paths = _collect_failure_screenshot_paths(replay_result)
    uia_excerpt = _load_uia_snapshot_excerpt(replay_result.evidence_manifest_path)

    try:
        proposal = build_case_repair_analyzer(settings).repair(
            goal=goal,
            candidate_case_yaml=original_text,
            failed_step=failed_step,
            error_summary=replay_result.summary,
            diagnosis=diagnosis_dict,
            screenshot_paths=screenshot_paths,
            uia_snapshot_excerpt=uia_excerpt,
        )
    except Exception as exc:  # noqa: BLE001 -- preserve Run and candidate on repair failure.
        return None, [], "repair.analyzer_failed", safe(f"Auto-repair analyzer failed ({type(exc).__name__}).")

    if not proposal.repaired_case_yaml or not proposal.repaired_case_yaml.strip():
        return None, [], "repair.no_candidate", safe(proposal.summary or "Auto-repair did not propose a repaired Case.")

    repaired_path = candidate_path.parent / "repaired.fsq.yaml"
    try:
        repaired_case = FsqCaseLoader().load_text(proposal.repaired_case_yaml, repaired_path)
    except ConfigurationError as exc:
        return None, [], str((exc.context or {}).get("code", "case.invalid")), safe(str(exc))

    # Engine-level deterministic assertion-weakening hard guardrail (never trust LLM self-restraint).
    try:
        validate_repair_assertion_guardrail(original_case, repaired_case, snapshot)
    except ConfigurationError as exc:
        code = str((exc.context or {}).get("code", REPAIR_ASSERTION_WEAKENED_ERROR_CODE))
        return None, [], code, safe(str(exc))

    # Re-run Stage A hard static checks on the repaired Case (e.g. reject absolute coordinates / invalid params).
    static_res = run_case_static_check(
        text=proposal.repaired_case_yaml,
        path=repaired_path,
        registry_snapshot_factory=lambda platform: build_capability_registry(platform=platform).snapshot(),
        project_root=project_root,
        include_warnings=False,
    )
    if not static_res.valid or static_res.canonical_bytes is None:
        first_err = static_res.errors[0] if static_res.errors else None
        err_code = first_err.code if first_err is not None else "case.invalid"
        err_msg = first_err.message if first_err is not None else "Repaired Case failed Stage A static check."
        return None, [], err_code, safe(f"Auto-repair rejected by static check ({err_code}): {err_msg}")

    try:
        _write_atomic_bytes(repaired_path, static_res.canonical_bytes)
    except OSError as exc:
        return None, [], "repair.write_failed", safe(f"Failed to persist repaired candidate Case: {exc}")

    repair_summary = summarize_repair_changes(original_case, repaired_case, snapshot)
    return repaired_path, repair_summary, None, safe(proposal.summary)


async def _run_candidate_cold_replay(
    *,
    prepared: QuickTestPrepareResult,
    candidate_path: Path,
    event_sink,
    check_cancelled: Callable[[], None] | None,
    safe: Callable[[object], str],
) -> QuickTestVerifyOnSaveResult:
    await _emit(
        event_sink,
        {
            "phase": "verifying",
            "message": f"Running cold strict replay verification for {candidate_path.name}...",
            "case_path": str(candidate_path),
        },
    )
    from fsq_agent.application._quick_test_replay import replay_quick_test

    project_root = (prepared.project_root or candidate_path.parent).resolve()
    replay_device: str | None = None
    if prepared.platform in {"android", "ios", "web"} and prepared.target_id and prepared.target_id != f"{prepared.platform}-app":
        replay_device = prepared.target_id
    replay_request = QuickTestReplayRequest(
        case_path=candidate_path,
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
            case_path=candidate_path,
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
    repaired: bool = False,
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
            repaired=repaired,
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
    repaired: bool = False,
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
            repaired=repaired,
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
