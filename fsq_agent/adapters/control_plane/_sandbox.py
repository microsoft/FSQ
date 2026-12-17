# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from __future__ import annotations

import re
from typing import TYPE_CHECKING, TypeVar

from pydantic import ValidationError

from fsq_agent.application import ApplicationError, ApplicationErrorCategory, ApplicationErrorCode
from fsq_agent.config import resolve_run_store_root
from fsq_agent.execution import load_run_metadata
from fsq_agent.models import ConfigurationError, RunEvent

from ._evidence import EvidenceProjection, safe_text

if TYPE_CHECKING:
    from collections.abc import Set
    from pathlib import Path

    from pydantic import BaseModel

    from fsq_agent.adapters.cli._windows_sandbox import SandboxExecutionOutcome
    from fsq_agent.application.quick_test import QuickTestReplayResult, QuickTestSuiteReplayResult

_Result = TypeVar("_Result", bound="BaseModel")
_RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,255}")


def read_sandbox_result(outcome: SandboxExecutionOutcome, operation: str, result_type: type[_Result]) -> _Result:
    record = outcome.terminal_record
    if record is None and outcome.exit_code == 130:
        raise ApplicationError(
            code=ApplicationErrorCode.RUN_CANCELLED,
            category=ApplicationErrorCategory.INTERNAL,
            message="Windows Sandbox execution was cancelled.",
        )
    if isinstance(record, dict) and record.get("schema_version") == "fsq.machine/v1" and record.get("operation") == operation:
        if record.get("type") == "result":
            try:
                return result_type.model_validate(record.get("result"))
            except ValidationError as exc:
                raise _invalid_sandbox_result() from exc
        if record.get("type") == "error" and isinstance(error := record.get("error"), dict):
            try:
                code = ApplicationErrorCode(error.get("code"))
                category = ApplicationErrorCategory(error.get("category"))
            except (TypeError, ValueError) as exc:
                raise _invalid_sandbox_result() from exc
            raise ApplicationError(
                code=code,
                category=category,
                message=safe_text(error.get("message") or "Windows Sandbox execution failed."),
                action=safe_text(error.get("action") or "Inspect the Run and retry."),
                details=error.get("details") if isinstance(error.get("details"), dict) else None,
            )
    raise _invalid_sandbox_result()


def validate_sandbox_replay_cases(suite: QuickTestSuiteReplayResult, expected: Set[Path]) -> None:
    if suite.platform != "windows" or suite.total != len(expected) or len(suite.cases) != len(expected):
        raise _invalid_sandbox_result()
    if any(item.platform != "windows" for item in suite.cases) or {item.case_path for item in suite.cases} != expected:
        raise _invalid_sandbox_result()


def single_replay_case(suite: QuickTestSuiteReplayResult, case_path: Path) -> QuickTestReplayResult:
    validate_sandbox_replay_cases(suite, {case_path})
    item = suite.cases[0]
    if item.status == "skipped" and suite.status != "cancelled":
        raise _invalid_sandbox_result()
    return item


def _invalid_sandbox_result() -> ApplicationError:
    return ApplicationError(
        code=ApplicationErrorCode.INTERNAL_ERROR,
        category=ApplicationErrorCategory.INTERNAL,
        message="Windows Sandbox did not return a valid result for this operation.",
        action="Inspect the saved Run artifacts.",
    )


def recovered_run(user_root: Path | None, run_id: object, *, mode: str) -> tuple[Path | None, Path | None]:
    """Use a recovered Run's facts, never external or guest-supplied artifact paths."""
    if not isinstance(run_id, str) or not _RUN_ID.fullmatch(run_id):
        return None, None
    try:
        run_dir = resolve_run_store_root(user_root) / ".fsq/runs/windows" / run_id
        if run_dir.is_symlink() or run_dir.resolve() != run_dir:
            return None, None
        metadata_path = run_dir / "run.json"
        if not metadata_path.is_file() or metadata_path.is_symlink() or metadata_path.resolve() != metadata_path:
            return None, None
        metadata = load_run_metadata(run_dir)
        if (metadata.platform, metadata.run_id, metadata.mode) != ("windows", run_id, mode):
            return None, None
        artifacts = metadata.artifacts
        for name in (artifacts.html_report, artifacts.report, artifacts.report_markdown, metadata.execution_result, artifacts.execution_result):
            if name is None:
                continue
            artifact = run_dir / name
            if artifact.is_relative_to(run_dir) and artifact.is_file() and not artifact.is_symlink() and artifact.resolve() == artifact:
                return run_dir, artifact
    except (ConfigurationError, OSError, RuntimeError, ValueError):
        return None, None
    return run_dir, None


def bind_recovered_run(projection: EvidenceProjection, user_root: Path | None, run_id: str | None, *, mode: str) -> tuple[Path | None, bool]:
    run_dir, artifact = recovered_run(user_root, run_id, mode=mode)
    if run_dir is not None and run_id is not None:
        if projection.run_dir != run_dir:
            projection = EvidenceProjection(projection.state, projection.request_id, run_dir.parent)
            projection.bind_run(run_id)
        projection.load_persisted_manifest()
    return run_dir, artifact is not None


def project_sandbox_event(projection: EvidenceProjection, event: dict[str, object], *, mode: str) -> None:
    run_id = event.get("run_id")
    if run_id is not None and (not isinstance(run_id, str) or not _RUN_ID.fullmatch(run_id)):
        return
    try:
        if mode == "strict" and projection.project_strict_event(event, platform="windows"):
            return
        if mode == "explore" and "type" in event:
            parsed = RunEvent.model_validate(event)
            if projection.run_dir is None or projection.run_dir.name == parsed.run_id:
                projection.project_run_event(parsed)
            return
    except ValidationError:
        return  # An invalid progress record must not replace the guest's terminal verdict.
    if event.get("phase") == "finalizing":
        projection.state.transition(projection.request_id, "finalizing", summary="Finalizing Sandbox evidence and report.")
    projection.state.add_event(
        projection.request_id,
        {
            "phase": safe_text(event.get("phase") or "running", limit=100),
            "label": "Windows Sandbox",
            "message": safe_text(event.get("message") or event.get("title") or "Windows Sandbox progress."),
            "level": "info",
        },
    )
