# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from __future__ import annotations

import asyncio
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fsq_agent.adapters.coding_agent import create_coding_agent_runtime
from fsq_agent.agent import FsqAgent
from fsq_agent.application import ApplicationError
from fsq_agent.application.quick_test import execute_prepared_quick_test
from fsq_agent.execution import RunLifecycleService
from fsq_agent.models import RunEvent

from ._evidence import EvidenceProjection, _safe_details, configured_secret_values, safe_exception_message
from ._state import ControlPlaneState, TaskCancelledError

if TYPE_CHECKING:
    from fsq_agent.application.quick_test import QuickTestPrepareResult


@dataclass(frozen=True)
class PreparedRun:
    request_id: str
    quick_test_preparation: QuickTestPrepareResult
    goal: str


@dataclass
class ExecutionHandle:
    request_id: str
    thread: threading.Thread | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _loop: asyncio.AbstractEventLoop | None = None
    _task: asyncio.Task[None] | None = None

    def attach(self, loop: asyncio.AbstractEventLoop, task: asyncio.Task[None]) -> None:
        with self._lock:
            self._loop = loop
            self._task = task

    def detach(self) -> None:
        with self._lock:
            self._task = None

    def cancel(self) -> None:
        with self._lock:
            loop = self._loop
            task = self._task
            if loop is not None and task is not None and not task.done():
                loop.call_soon_threadsafe(task.cancel)


def start_execution(prepared: PreparedRun, state: ControlPlaneState, *, handle: ExecutionHandle | None = None) -> ExecutionHandle:
    handle = handle or ExecutionHandle(request_id=prepared.request_id)
    thread = threading.Thread(target=_execution_thread, args=(prepared, state, handle), name=f"fsq-control-plane-{prepared.request_id}", daemon=True)
    handle.thread = thread
    thread.start()
    return handle


def _execution_thread(prepared: PreparedRun, state: ControlPlaneState, handle: ExecutionHandle) -> None:
    with asyncio.Runner() as runner:
        loop = runner.get_loop()
        task = loop.create_task(_run_explore(prepared, state))
        handle.attach(loop, task)
        try:
            loop.run_until_complete(task)
        except asyncio.CancelledError:
            state.finish(prepared.request_id, status="cancelled", summary="Run cancelled.")
        finally:
            handle.detach()


async def _run_explore(prepared: PreparedRun, state: ControlPlaneState) -> None:
    settings = prepared.quick_test_preparation.settings
    request_id = prepared.request_id
    projection = EvidenceProjection(state, request_id, Path(settings.output.runs_dir), secret_values=configured_secret_values(settings))
    ios_quick_test = settings.harness.platform == "ios"
    try:
        state.raise_if_cancelled(request_id)
        if not ios_quick_test:
            state.transition(request_id, "running", summary="Explore run is executing.")

        async def progress(event):
            if event.get("type"):
                projection.project_run_event(RunEvent.model_validate(event))
            elif ios_quick_test and event.get("phase") == "running":
                state.transition(request_id, "running", summary=projection.safe_text(event["message"]))
            elif event.get("phase") == "finalizing":
                state.transition(request_id, "finalizing", summary=projection.safe_text(event["message"]))

        result = await execute_prepared_quick_test(
            prepared.quick_test_preparation,
            prepared.goal,
            agent_factory=lambda frozen: FsqAgent.from_settings(frozen, create_coding_agent_runtime),
            event_sink=progress,
            check_cancelled=lambda: state.raise_if_cancelled(request_id),
        )
        if result.run_id:
            projection.bind_run(result.run_id)
            projection.load_persisted_manifest()
            projection.load_persisted_step_ids()
        recorded_yaml = None
        if result.candidate_case_path is not None and result.candidate_case_path.is_file():
            try:
                recorded_yaml = result.candidate_case_path.read_text(encoding="utf-8")
            except OSError:
                recorded_yaml = None
        for warning in result.warnings:
            state.add_event(request_id, {"phase": "finalizing", "label": "Quick Test processing", "level": "warning", "message": projection.safe_text(warning)})
        result_payload: dict[str, Any] = {
            "status": result.status,
            "durationMs": result.duration_ms,
            "suggestedCaseName": result.case_name,
            "recordingDraft": result.recording_draft,
            "hasRecordedCase": bool(recorded_yaml and result.recording_draft is not True),
        }
        if recorded_yaml is not None:
            result_payload["recordedYaml"] = recorded_yaml
        state.finish(
            request_id,
            status=result.status,
            summary=projection.safe_text(result.summary),
            result=result_payload,
            report_available=result.report_path is not None or result.execution_result_path is not None,
        )
    except (asyncio.CancelledError, TaskCancelledError) as exc:
        _finish_explore_error(prepared, state, projection, exc, cancelled=True)
        if isinstance(exc, asyncio.CancelledError):
            raise
    except ApplicationError as exc:
        if ios_quick_test and exc.code.value == "quick_test.prerequisites":
            error = {"code": exc.code.value, "message": projection.safe_text(exc.message), "action": projection.safe_text(exc.action or "")}
            if exc.details:
                error["details"] = _safe_details(exc.details, projection.safe_text)
            state.finish(request_id, status="error", summary=error["message"], error=error)
        else:
            _finish_explore_error(prepared, state, projection, exc)
    except Exception as exc:  # noqa: BLE001 - background failures are normalized into task state.
        _finish_explore_error(prepared, state, projection, exc)


def _finish_explore_error(prepared: PreparedRun, state: ControlPlaneState, projection: EvidenceProjection, exc: BaseException, *, cancelled: bool = False) -> None:
    settings = prepared.quick_test_preparation.settings
    context = exc.details if isinstance(exc, ApplicationError) else getattr(exc, "context", {})
    context = context if isinstance(context, dict) else {}
    run_id = context.get("run_id") or getattr(exc, "run_id", None)
    platform = context.get("platform") or getattr(exc, "platform", None)
    if isinstance(run_id, str) and platform == settings.harness.platform:
        runs_dir = Path(settings.output.runs_dir)
        run_dir = runs_dir / run_id
        if run_dir.resolve().parent == runs_dir.resolve() and run_dir.is_dir():
            projection.bind_run(run_id)
            projection.load_persisted_manifest()
            try:
                frozen = RunLifecycleService.load_result(run_dir)
            except (OSError, ValueError):
                pass
            else:
                verification = context.get("verification") if isinstance(exc, ApplicationError) else None
                if not isinstance(verification, dict):
                    verification = frozen.verification
                verification = _safe_details(RunLifecycleService.safe_value(verification, configured_secret_values(settings)), projection.safe_text)
                state.finish(
                    prepared.request_id,
                    status="error" if isinstance(exc, ApplicationError) else frozen.outcome,
                    summary=projection.safe_text(frozen.summary),
                    result={
                        "status": "error" if isinstance(exc, ApplicationError) else frozen.outcome,
                        "executionStatus": frozen.outcome,
                        "verification": verification,
                        "durationMs": frozen.duration_ms,
                        "processingError": "Execution processing stopped.",
                    },
                    report_available=True,
                )
                return
    state.finish(prepared.request_id, status="cancelled" if cancelled else "error", summary="Run cancelled." if cancelled else safe_exception_message(exc, settings=settings, unexpected=True))


__all__ = ["ExecutionHandle", "PreparedRun", "start_execution"]
