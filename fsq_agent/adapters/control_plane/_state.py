# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from threading import Condition
from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4

if TYPE_CHECKING:
    from fsq_agent.adapters.cli._windows_sandbox import SandboxRecoveredCandidate

TaskStatus = Literal["preparing", "running", "finalizing", "success", "failed", "inconclusive", "cancelled", "error"]
_TERMINAL_STATUSES = {"success", "failed", "inconclusive", "cancelled", "error"}
_ACTIVE_STATUSES = {"preparing", "running", "finalizing"}


class BusyError(RuntimeError):
    pass


class RequestNotFoundError(KeyError):
    pass


class TaskCancelledError(RuntimeError):
    pass


def _now() -> str:
    return datetime.now(UTC).isoformat()


@dataclass
class TaskRecord:
    request_id: str
    platform: str
    target_id: str | None
    mode: str
    source: dict[str, Any]
    application: str | None = None
    error: dict[str, Any] | None = None
    status: TaskStatus = "preparing"
    started_at: str = field(default_factory=_now)
    completed_at: str | None = None
    run_id: str | None = None
    run_dir: Any | None = None
    sandbox_recording: SandboxRecoveredCandidate | None = None
    events: list[dict[str, Any]] = field(default_factory=list)
    active_step: dict[str, Any] | None = None
    result: dict[str, Any] | None = None
    summary: str = "Preparing run."
    cancel_requested: bool = False
    screenshot: dict[str, Any] | None = None
    ui_snapshot: dict[str, Any] | None = None
    screenshot_revision: int = 0
    ui_snapshot_revision: int = 0
    report_available: bool = False
    evidence_available: bool = False


class ControlPlaneState:
    def __init__(self) -> None:
        self._condition = Condition()
        self._revision = 0
        self._current_request_id: str | None = None
        self._tasks: dict[str, TaskRecord] = {}

    def reserve(self, *, platform: str, target_id: str | None, mode: str, source: dict[str, Any]) -> str:
        with self._condition:
            if self._current_request_id is not None:
                raise BusyError("Another Control Plane task is active.")
            request_id = str(uuid4())
            self._tasks[request_id] = TaskRecord(
                request_id=request_id,
                platform=platform,
                target_id=target_id,
                mode=mode,
                source=dict(source),
            )
            self._current_request_id = request_id
            self._notify()
            return request_id

    def bind_preparation(self, request_id: str, *, target_id: str, application: str) -> None:
        with self._condition:
            task = self._require(request_id)
            task.target_id = target_id
            task.application = application
            self._notify()

    def update_source(self, request_id: str, values: dict[str, Any]) -> None:
        with self._condition:
            task = self._require(request_id)
            task.source.update(values)
            self._notify()

    def update_case_step_result(self, request_id: str, step_id: str, result: dict[str, Any], *, source_index: int | None = None) -> None:
        if not step_id:
            return
        with self._condition:
            task = self._require(request_id)
            steps = task.source.get("caseSteps")
            if not isinstance(steps, list):
                return
            for index, step in enumerate(steps):
                if isinstance(step, dict) and (step.get("stepId") == step_id or step.get("sourceStepId") == step_id or (source_index is not None and step.get("index") == source_index)):
                    updated = {**step, **result}
                    execution_id = result.get("stepExecutionId")
                    if execution_id:
                        attempts = [item for item in step.get("attempts", []) if item.get("stepExecutionId") != execution_id]
                        attempts.append(dict(result))
                        updated["attempts"] = attempts
                    updated_steps = list(steps)
                    updated_steps[index] = updated
                    task.source["caseSteps"] = updated_steps
                    self._notify()
                    return

    def transition(self, request_id: str, status: TaskStatus, *, summary: str | None = None) -> None:
        with self._condition:
            task = self._require(request_id)
            if task.status in _TERMINAL_STATUSES:
                return
            task.status = status
            if summary is not None:
                task.summary = summary
            if status in _TERMINAL_STATUSES:
                self._mark_unfinished_strict_steps_incomplete(task)
                task.completed_at = _now()
                if self._current_request_id == request_id:
                    self._current_request_id = None
            self._notify()

    def bind_run(self, request_id: str, run_id: str, run_dir: Any | None = None) -> None:
        with self._condition:
            task = self._require(request_id)
            task.run_id = run_id
            if run_dir is not None:
                task.run_dir = run_dir
            self._notify()

    def bind_sandbox_recording(self, request_id: str, recording: SandboxRecoveredCandidate) -> None:
        with self._condition:
            self._require(request_id).sandbox_recording = recording

    def add_event(self, request_id: str, event: dict[str, Any]) -> None:
        with self._condition:
            task = self._require(request_id)
            if task.status in _TERMINAL_STATUSES:
                return
            normalized = dict(event)
            normalized["sequence"] = len(task.events) + 1
            task.events.append(normalized)
            if normalized.get("stepId"):
                task.active_step = {"stepId": normalized["stepId"], "label": normalized.get("label")}
            self._notify()

    def annotate_event_step(self, request_id: str, sequence: int, step_id: str) -> None:
        if sequence <= 0 or not step_id:
            return
        with self._condition:
            task = self._require(request_id)
            for event in task.events:
                if event.get("sequence") == sequence and event.get("stepId") != step_id:
                    event["stepId"] = step_id
                    self._notify()
                    return

    def set_artifact(self, request_id: str, kind: str, artifact: dict[str, Any]) -> None:
        with self._condition:
            task = self._require(request_id)
            if kind == "screenshot":
                if task.screenshot and task.screenshot.get("path") == artifact.get("path"):
                    return
                task.screenshot_revision += 1
                task.screenshot = {**artifact, "revision": task.screenshot_revision}
            elif kind == "ui_snapshot":
                if task.ui_snapshot and task.ui_snapshot.get("path") == artifact.get("path"):
                    return
                task.ui_snapshot_revision += 1
                task.ui_snapshot = {**artifact, "revision": task.ui_snapshot_revision}
            else:
                return
            task.evidence_available = True
            self._notify()

    def finish(self, request_id: str, *, status: TaskStatus, summary: str, result: dict[str, Any] | None = None, report_available: bool = False, error: dict[str, Any] | None = None) -> None:
        with self._condition:
            task = self._require(request_id)
            if task.status in _TERMINAL_STATUSES:
                return
            task.result = result
            task.error = dict(error) if error else None
            task.report_available = report_available
            for kind in ("screenshot", "ui_snapshot"):
                artifact = getattr(task, kind)
                if artifact and artifact.pop("liveMedia", None) is not None:
                    artifact.pop("stagedPath")
                    try:
                        persisted = artifact["path"].is_file()
                    except OSError:
                        persisted = False
                    if persisted:
                        # A request during the handoff may have found neither copy readable.
                        field = f"{kind}_revision"
                        revision = getattr(task, field) + 1
                        setattr(task, field, revision)
                        artifact["revision"] = revision
                    else:
                        setattr(task, kind, None)
            task.evidence_available = bool(task.screenshot or task.ui_snapshot)
            self._mark_unfinished_strict_steps_incomplete(task)
            task.status = status
            task.summary = summary
            task.completed_at = _now()
            if self._current_request_id == request_id:
                self._current_request_id = None
            self._notify()

    def request_cancel(self, request_id: str) -> dict[str, Any]:
        with self._condition:
            task = self._require(request_id)
            if task.status in _TERMINAL_STATUSES:
                return self._snapshot(task)
            task.cancel_requested = True
            task.summary = "Cancellation requested."
            self._notify()
            return self._snapshot(task)

    def raise_if_cancelled(self, request_id: str) -> None:
        with self._condition:
            if self._require(request_id).cancel_requested:
                raise TaskCancelledError("Cancelled by user.")

    def is_cancel_requested(self, request_id: str) -> bool:
        with self._condition:
            return self._require(request_id).cancel_requested

    def snapshot(self, request_id: str, *, after_sequence: int = 0) -> dict[str, Any]:
        with self._condition:
            return self._snapshot(self._require(request_id), after_sequence=after_sequence)

    def bootstrap(self) -> dict[str, Any]:
        with self._condition:
            active = self._tasks.get(self._current_request_id or "")
            platforms = [
                {"id": "android", "label": "Android"},
                {"id": "ios", "label": "iOS"},
                {"id": "web", "label": "Web"},
                {"id": "windows", "label": "Windows"},
                {"id": "macos", "label": "macOS"},
            ]
            return {
                "apiVersion": "1.0",
                "platforms": platforms,
                "quickTestPlatforms": platforms,
                "busy": active is not None,
                "activeTask": self._summary(active) if active else None,
            }

    def wait_for_update(self, request_id: str, *, after_sequence: int, revision: int, timeout: float) -> tuple[dict[str, Any], int]:
        with self._condition:
            if self._revision == revision:
                self._condition.wait(timeout)
            return self._snapshot(self._require(request_id), after_sequence=after_sequence), self._revision

    def revision(self) -> int:
        with self._condition:
            return self._revision

    def artifact(self, request_id: str, kind: str) -> tuple[dict[str, Any] | None, str | None]:
        with self._condition:
            task = self._require(request_id)
            value = task.screenshot if kind == "screenshot" else task.ui_snapshot
            return (dict(value) if value else None), task.run_id

    def run_directory(self, request_id: str):
        with self._condition:
            return self._require(request_id).run_dir

    def sandbox_recording(self, request_id: str) -> SandboxRecoveredCandidate | None:
        with self._condition:
            return self._require(request_id).sandbox_recording

    def find_request_id_by_run_id(self, run_id: str) -> str | None:
        if not isinstance(run_id, str) or not run_id.strip():
            return None
        with self._condition:
            for task in reversed(list(self._tasks.values())):
                if task.run_id == run_id:
                    return task.request_id
        return None

    def _snapshot(self, task: TaskRecord, *, after_sequence: int = 0) -> dict[str, Any]:
        events_after = 0 if task.status in _TERMINAL_STATUSES else after_sequence
        return {
            **self._summary(task),
            "source": dict(task.source),
            "startedAt": task.started_at,
            "completedAt": task.completed_at,
            "cancelRequested": task.cancel_requested,
            "events": [dict(event) for event in task.events if event["sequence"] > events_after],
            "activeStep": dict(task.active_step) if task.active_step else None,
            "result": dict(task.result) if task.result else None,
            "error": dict(task.error) if task.error else None,
            "suggestedCaseName": (task.result or {}).get("suggestedCaseName"),
            "recordingDraft": (task.result or {}).get("recordingDraft"),
            "summary": task.summary,
            "screenshotRevision": task.screenshot_revision,
            "uiSnapshotRevision": task.ui_snapshot_revision,
            "evidenceAvailable": task.evidence_available,
            "reportAvailable": task.report_available,
            "terminal": task.status in _TERMINAL_STATUSES,
        }

    def _summary(self, task: TaskRecord) -> dict[str, Any]:
        return {
            "requestId": task.request_id,
            "workflow": "quick-test",
            "application": task.application,
            "runId": task.run_id,
            "platform": task.platform,
            "targetId": task.target_id,
            "mode": task.mode,
            "status": task.status,
        }

    def _mark_unfinished_strict_steps_incomplete(self, task: TaskRecord) -> None:
        if task.mode != "strict":
            return
        steps = task.source.get("caseSteps")
        if not isinstance(steps, list):
            return
        if any(isinstance(step, dict) and not step.get("status") for step in steps):
            task.source["caseSteps"] = [
                {**step, "status": "incomplete", "message": "No authoritative final result is available for this action."} if isinstance(step, dict) and not step.get("status") else step
                for step in steps
            ]

    def _require(self, request_id: str) -> TaskRecord:
        task = self._tasks.get(request_id)
        if task is None:
            raise RequestNotFoundError(request_id)
        return task

    def _notify(self) -> None:
        self._revision += 1
        self._condition.notify_all()


__all__ = ["BusyError", "ControlPlaneState", "RequestNotFoundError", "TaskCancelledError"]
