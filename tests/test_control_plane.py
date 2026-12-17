# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import asyncio
import base64
import hashlib
import json
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from urllib.parse import urlparse
from urllib.request import Request, urlopen

import pytest

from fsq_agent.adapters.control_plane._evidence import (
    UI_SNAPSHOT_LIMIT_BYTES,
    EvidenceProjection,
    read_replay_frames,
    read_screenshot,
    read_step_artifacts,
    read_ui_snapshot,
    safe_exception_message,
    safe_text,
)
from fsq_agent.adapters.control_plane._execution import PreparedRun, _run_explore
from fsq_agent.adapters.control_plane._replay import read_replay_video, replay_video_metadata, store_replay_video
from fsq_agent.adapters.control_plane._server import _RequestHandler
from fsq_agent.adapters.control_plane._state import BusyError, ControlPlaneState, TaskCancelledError
from fsq_agent.config import Settings, resolve_run_store_root
from fsq_agent.control_plane import ControlPlaneServer, ControlPlaneServerOptions
from fsq_agent.models import (
    HarnessActionResult,
    HarnessArtifactRef,
    HarnessContext,
    RunEvent,
    RunnerEvent,
    RunnerStepResult,
)


def _settings(tmp_path: Path, platform: str = "android") -> Settings:
    settings = Settings(harness={"platform": platform})
    settings.output.root_dir = tmp_path / "output"
    settings.output.runs_dir = settings.output.root_dir / "runs"
    settings.output.runs_dir.mkdir(parents=True, exist_ok=True)
    return settings


def _case(path: Path, *, platform: str = "android", command: str = "waitMs:\n    duration_ms: 1", app_id: bool = True) -> None:
    app = "appId: com.example.app\n" if app_id else ""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"schemaVersion: fsq.ai-test/v1\nname: {path.stem}\nplatform: {platform}\n{app}---\n- {command}\n",
        encoding="utf-8",
    )


def _open_loopback(request: str | Request):
    url = request.full_url if isinstance(request, Request) else request
    parsed = urlparse(url)
    assert parsed.scheme == "http"
    assert parsed.hostname in {"127.0.0.1", "localhost"}
    return urlopen(request, timeout=5)  # noqa: S310 - restricted to this in-process loopback server.


def _post_json(url: str, payload: dict[str, object]) -> dict[str, object]:
    request = Request(url, method="POST", data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"})  # noqa: S310
    with _open_loopback(request) as response:
        return json.loads(response.read())


def _wait_for_terminal(url: str) -> dict[str, object]:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        with _open_loopback(url) as response:
            snapshot = json.loads(response.read())
        if snapshot["terminal"]:
            return snapshot
        time.sleep(0.01)
    raise AssertionError("Control Plane run did not reach a terminal state")


@pytest.mark.parametrize("disconnect_error", [ConnectionAbortedError, ConnectionResetError, BrokenPipeError])
def test_request_handler_closes_connection_when_client_disconnects(
    monkeypatch: pytest.MonkeyPatch,
    disconnect_error: type[OSError],
) -> None:
    def raise_disconnect(_handler: BaseHTTPRequestHandler) -> None:
        raise disconnect_error()

    monkeypatch.setattr(BaseHTTPRequestHandler, "handle_one_request", raise_disconnect)
    handler = object.__new__(_RequestHandler)
    handler.close_connection = False

    handler.handle_one_request()

    assert handler.close_connection is True


def test_state_holds_single_active_task_through_cancellation() -> None:
    state = ControlPlaneState()
    request_id = state.reserve(platform="android", target_id="serial", mode="explore", source={"goal": "Do it"})

    snapshot = state.request_cancel(request_id)

    assert snapshot["status"] == "preparing"
    assert snapshot["cancelRequested"] is True
    with pytest.raises(BusyError):
        state.reserve(platform="web", target_id="chrome", mode="explore", source={"goal": "Other"})
    with pytest.raises(TaskCancelledError):
        state.raise_if_cancelled(request_id)

    state.finish(request_id, status="cancelled", summary="Run cancelled.")
    replacement = state.reserve(platform="web", target_id="chrome", mode="explore", source={"goal": "Other"})
    assert replacement != request_id


@pytest.mark.asyncio
async def test_explore_cancelled_before_async_task_starts_remains_cancelled(tmp_path: Path) -> None:
    settings = _settings(tmp_path, "web")
    state = ControlPlaneState()
    request_id = state.reserve(platform="web", target_id="chrome", mode="explore", source={"goal": "Cancel immediately"})
    prepared = PreparedRun(request_id, SimpleNamespace(settings=settings), "Cancel immediately")
    state.request_cancel(request_id)
    await _run_explore(prepared, state)
    snapshot = state.snapshot(request_id)
    assert snapshot["status"] == "cancelled"
    assert snapshot["summary"] == "Run cancelled."


def test_state_sequences_resumable_snapshots_and_releases_only_after_finalizing() -> None:
    state = ControlPlaneState()
    request_id = state.reserve(platform="web", target_id="chrome", mode="strict", source={"casePath": "a.fsq.yaml"})
    state.transition(request_id, "running")
    state.add_event(request_id, {"label": "one"})
    state.add_event(request_id, {"label": "two"})
    state.transition(request_id, "finalizing")

    snapshot = state.snapshot(request_id, after_sequence=1)

    assert [event["label"] for event in snapshot["events"]] == ["two"]
    assert snapshot["status"] == "finalizing"
    with pytest.raises(BusyError):
        state.reserve(platform="android", target_id="device", mode="explore", source={"goal": "blocked"})

    state.finish(request_id, status="success", summary="done", result={"status": "success"})
    assert state.snapshot(request_id)["terminal"] is True


def test_state_cancellation_during_finalizing_preserves_execution_authority() -> None:
    state = ControlPlaneState()
    request_id = state.reserve(platform="web", target_id="chrome", mode="explore", source={"goal": "Go"})
    state.transition(request_id, "running")
    state.transition(request_id, "finalizing")

    state.request_cancel(request_id)
    state.finish(request_id, status="success", summary="completed", result={"status": "success"}, report_available=True)

    snapshot = state.snapshot(request_id)
    assert snapshot["status"] == "success"
    assert snapshot["summary"] == "completed"
    assert snapshot["result"] == {"status": "success"}
    assert snapshot["cancelRequested"] is True


def test_state_cancel_on_terminal_task_is_idempotent_and_does_not_mutate() -> None:
    state = ControlPlaneState()
    request_id = state.reserve(platform="web", target_id="chrome", mode="explore", source={"goal": "Go"})
    state.finish(request_id, status="success", summary="done", result={"status": "success"}, report_available=True)
    before = state.snapshot(request_id)
    revision = state.revision()

    first = state.request_cancel(request_id)
    second = state.request_cancel(request_id)
    state.finish(request_id, status="failed", summary="late failure")

    assert first == second == before
    assert state.snapshot(request_id) == before
    assert state.revision() == revision


def test_evidence_projection_rejects_escape_and_reads_latest_artifacts(tmp_path: Path) -> None:
    state = ControlPlaneState()
    request_id = state.reserve(platform="android", target_id="device", mode="explore", source={"goal": "Go"})
    runs_dir = tmp_path / "runs"
    run_dir = runs_dir / "run-1"
    screenshot = run_dir / "artifacts" / "screen.png"
    snapshot = run_dir / "artifacts" / "tree.json"
    screenshot.parent.mkdir(parents=True)
    screenshot.write_bytes(b"png-data")
    snapshot.write_text('{"node":"safe"}', encoding="utf-8")
    outside = tmp_path / "secret.png"
    outside.write_bytes(b"secret")
    projection = EvidenceProjection(state, request_id, runs_dir, secret_values=("super-secret",))
    projection.bind_run("run-1")

    projection.project_runner_event(RunnerEvent(run_id="run-1", event_type="artifact_captured", step_id="step-1", payload={"kind": "screenshot", "path": "artifacts/screen.png"}))
    projection.project_runner_event(RunnerEvent(run_id="run-1", event_type="artifact_captured", step_id="step-1", payload={"kind": "ui_snapshot", "path": "artifacts/tree.json"}))
    projection.project_runner_event(RunnerEvent(run_id="run-1", event_type="artifact_captured", payload={"kind": "screenshot", "path": str(outside)}))
    projection.project_run_event(RunEvent(run_id="run-1", task_id="task", type="planning_update", title="Plan", message="token=super-secret"))

    screen_ref, _ = state.artifact(request_id, "screenshot")
    tree_ref, _ = state.artifact(request_id, "ui_snapshot")
    data, headers = read_screenshot(screen_ref)
    tree, _ = read_ui_snapshot(tree_ref)
    assert data == b"png-data"
    assert headers["X-Evidence-Revision"] == "1"
    assert tree["content"] == '{"node":"safe"}'
    assert "super-secret" not in json.dumps(state.snapshot(request_id))


@pytest.mark.parametrize(
    ("ready_title", "failure_title", "failure_category"),
    [("SDK agent ready", "SDK run failed", "sdk_error"), ("Agent runtime ready", "Agent run failed", "agent_runtime_error")],
)
def test_evidence_projection_preserves_runtime_labels_as_data(tmp_path: Path, ready_title: str, failure_title: str, failure_category: str) -> None:
    state = ControlPlaneState()
    request_id = state.reserve(platform="android", target_id="device", mode="explore", source={"goal": "Go"})
    projection = EvidenceProjection(state, request_id, tmp_path / "runs")
    projection.project_run_event(RunEvent(run_id="run-1", task_id="task", type="planning_update", title=ready_title))
    projection.project_run_event(
        RunEvent(run_id="run-1", task_id="task", type="run_failed", title=failure_title, message="Runtime failed.", payload={"failure_category": failure_category, "failure_reason": failure_category})
    )

    events = state.snapshot(request_id)["events"]
    assert [event["label"] for event in events] == [ready_title, failure_title]
    assert "status" not in events[0]
    assert events[1]["status"] == "failed"
    assert events[1]["payload"] == {"failure_category": failure_category, "failure_reason": failure_category}


def test_strict_step_results_project_to_case_steps_without_event_status_override(tmp_path: Path) -> None:
    state = ControlPlaneState()
    request_id = state.reserve(
        platform="android",
        target_id="device",
        mode="strict",
        source={"casePath": "recorded.fsq.yaml", "caseSteps": [{"stepId": "step-1", "index": 1, "authoredActionName": "tapOn", "actionName": "tap_on", "kind": "action"}]},
    )
    projection = EvidenceProjection(state, request_id, tmp_path / "runs")

    projection.project_runner_event(RunnerEvent(run_id="run-1", event_type="step_finish", step_id="step-1"))
    projection.project_step_result(RunnerStepResult(step_id="step-1", status="failed", duration_ms=12700, failure_category="target_resolution_error", error_message="Target was not found."))

    step = state.snapshot(request_id)["source"]["caseSteps"][0]
    assert step["status"] == "failed"
    assert step["durationMs"] == 12700
    assert step["failureCategory"] == "target_resolution_error"
    assert step["message"] == "Target was not found."


def test_strict_step_projection_preserves_exception_type_when_redacting_local_path(tmp_path: Path) -> None:
    long_local_path = "C:/Users/toyu/fsq_workspace/ws_001/.fsq/runs/android/" + ("very-long-segment/" * 12) + "artifact.png"
    state = ControlPlaneState()
    request_id = state.reserve(
        platform="android",
        target_id="device",
        mode="strict",
        source={"casePath": "recorded.fsq.yaml", "caseSteps": [{"stepId": "step-1", "index": 1, "authoredActionName": "launchApp", "actionName": "launch_app", "kind": "setup"}]},
    )
    projection = EvidenceProjection(state, request_id, tmp_path / "runs")

    projection.project_step_result(
        RunnerStepResult(
            step_id="step-1",
            status="failed",
            failure_category="action_error",
            error_message=f"FileNotFoundError: [Errno 2] No such file or directory: '{long_local_path}' (local path length: {len(long_local_path)})",
        )
    )

    step = state.snapshot(request_id)["source"]["caseSteps"][0]
    assert step["message"] == f"FileNotFoundError: [Errno 2] No such file or directory: '[local path]' (local path length: {len(long_local_path)})"


def test_terminal_strict_steps_without_results_are_marked_skipped() -> None:
    state = ControlPlaneState()
    request_id = state.reserve(
        platform="android",
        target_id="device",
        mode="strict",
        source={
            "casePath": "recorded.fsq.yaml",
            "caseSteps": [
                {"stepId": "step-1", "index": 1, "authoredActionName": "tapOn", "actionName": "tap_on", "kind": "action", "status": "failed"},
                {"stepId": "step-2", "index": 2, "authoredActionName": "assertVisible", "actionName": "assert_visible", "kind": "assertion"},
            ],
        },
    )

    state.finish(request_id, status="failed", summary="done")

    steps = state.snapshot(request_id)["source"]["caseSteps"]
    assert steps[0]["status"] == "failed"
    assert steps[1]["status"] == "incomplete"
    assert steps[1]["message"] == "No authoritative final result is available for this action."


def test_persisted_manifest_hydrates_strict_case_step_results(tmp_path: Path) -> None:
    state = ControlPlaneState()
    request_id = state.reserve(
        platform="android",
        target_id="device",
        mode="strict",
        source={"casePath": "recorded.fsq.yaml", "caseSteps": [{"stepId": "step-1", "index": 1, "authoredActionName": "tapOn", "actionName": "tap_on", "kind": "action"}]},
    )
    runs_dir = tmp_path / "runs"
    run_dir = runs_dir / "run-1"
    run_dir.mkdir(parents=True)
    (run_dir / "evidence-manifest.json").write_text(
        json.dumps({"steps": [{"step_id": "step-1", "status": "failed", "duration_ms": 12, "failure_category": "target_resolution_error", "error_message": "Target was not found."}]}),
        encoding="utf-8",
    )
    projection = EvidenceProjection(state, request_id, runs_dir)
    projection.bind_run("run-1")

    projection.load_persisted_manifest()

    step = state.snapshot(request_id)["source"]["caseSteps"][0]
    assert step["status"] == "failed"
    assert step["durationMs"] == 12
    assert step["failureCategory"] == "target_resolution_error"
    assert step["message"] == "Target was not found."


def test_evidence_projection_preserves_dynamic_runner_step_id(tmp_path: Path) -> None:
    state = ControlPlaneState()
    request_id = state.reserve(platform="windows", target_id="edge", mode="explore", source={"goal": "Go"})
    projection = EvidenceProjection(state, request_id, tmp_path / "runs")

    projection.project_run_event(
        RunEvent(
            run_id="run-1",
            task_id="task",
            type="tool_call_completed",
            title="Tool returned output",
            tool_name="click_on",
            payload={"runner_step_id": "agent-click-on-2", "status": "passed"},
        )
    )

    assert state.snapshot(request_id)["events"][0]["stepId"] == "agent-click-on-2"


def test_evidence_projection_selects_only_dynamic_rows_with_real_runner_step_ids(tmp_path: Path) -> None:
    state = ControlPlaneState()
    request_id = state.reserve(platform="windows", target_id="edge", mode="explore", source={"goal": "Go"})
    projection = EvidenceProjection(state, request_id, tmp_path / "runs")

    projection.project_run_event(RunEvent(run_id="run-1", task_id="task", type="tool_call_started", title="Tool call started", tool_name="click_on", tool_call_id="call-1"))
    projection.project_run_event(
        RunEvent(
            run_id="run-1",
            task_id="task",
            type="tool_call_completed",
            title="Tool returned output",
            tool_name="click_on",
            tool_call_id="call-1",
            payload={"runner_step_id": "agent-click-on-2", "status": "passed"},
        )
    )

    events = state.snapshot(request_id)["events"]
    assert "stepId" not in events[0]
    assert events[1]["stepId"] == "agent-click-on-2"

    projection.project_run_event(
        RunEvent(
            run_id="run-1",
            task_id="task",
            type="planning_update",
            title="Plan",
            payload={"step_id": "not-a-tool-step"},
        )
    )
    assert "stepId" not in state.snapshot(request_id)["events"][-1]


def test_evidence_projection_does_not_fabricate_status_for_generic_run_events(tmp_path: Path) -> None:
    state = ControlPlaneState()
    request_id = state.reserve(platform="windows", target_id="edge", mode="explore", source={"goal": "Go"})
    projection = EvidenceProjection(state, request_id, tmp_path / "runs")

    projection.project_run_event(
        RunEvent(
            run_id="run-1",
            task_id="task",
            type="tool_call_started",
            title="Tool call started",
            tool_name="read_knowledge_index",
            tool_call_id="call-1",
            tool_arguments={"query": "cats", "path": str(tmp_path / "secret" / "input.txt")},
            payload={"tool_origin": "agent_tool", "unsafe_path": str(tmp_path / "secret" / "file.txt")},
        )
    )
    projection.project_run_event(
        RunEvent(
            run_id="run-1",
            task_id="task",
            type="tool_call_completed",
            title="Tool returned output",
            tool_name="read_knowledge_index",
            payload={},
        )
    )

    events = state.snapshot(request_id)["events"]
    assert "status" not in events[0]
    assert events[0]["toolCallId"] == "call-1"
    assert events[0]["toolArguments"]["query"] == "cats"
    assert events[0]["payload"]["tool_origin"] == "agent_tool"
    assert str(tmp_path) not in json.dumps(events[0])
    assert events[1]["status"] == "completed"


def test_persisted_dynamic_events_hydrate_terminal_action_step_ids(tmp_path: Path) -> None:
    state = ControlPlaneState()
    request_id = state.reserve(platform="windows", target_id="edge", mode="explore", source={"goal": "Go"})
    runs_dir = tmp_path / "runs"
    run_dir = runs_dir / "run-1"
    run_dir.mkdir(parents=True)
    projection = EvidenceProjection(state, request_id, runs_dir)
    projection.bind_run("run-1")
    state.add_event(request_id, {"label": "click_on", "toolCallId": "call-1"})
    state.add_event(request_id, {"label": "click_on", "toolCallId": "call-1"})
    (run_dir / "events.jsonl").write_text(
        "\n".join(
            [
                json.dumps({"type": "tool_call_started", "sequence": 1, "tool_call_id": "call-1", "payload": {}}),
                json.dumps({"type": "tool_call_completed", "sequence": 2, "tool_call_id": "call-1", "payload": {"runner_step_id": "agent-click-on-2"}}),
            ]
        ),
        encoding="utf-8",
    )

    projection.load_persisted_step_ids()

    events = state.snapshot(request_id)["events"]
    assert events[0]["stepId"] == "agent-click-on-2"
    assert events[1]["stepId"] == "agent-click-on-2"
    state.finish(request_id, status="success", summary="done")
    assert len(state.snapshot(request_id, after_sequence=2)["events"]) == 2


def test_state_freezes_bound_run_directory(tmp_path: Path) -> None:
    state = ControlPlaneState()
    request_id = state.reserve(platform="windows", target_id="edge", mode="explore", source={"goal": "Go"})
    run_dir = (tmp_path / "runs" / "run-1").resolve()

    state.bind_run(request_id, "run-1", run_dir)

    assert state.run_directory(request_id) == run_dir


def test_terminal_step_artifacts_and_replay_frames_are_contained_and_ordered(tmp_path: Path) -> None:
    run_dir = tmp_path / "runs" / "run-1"
    artifacts_dir = run_dir / "artifacts"
    artifacts_dir.mkdir(parents=True)
    (artifacts_dir / "before.png").write_bytes(b"before")
    (artifacts_dir / "after.png").write_bytes(b"after")
    (artifacts_dir / "before.json").write_text('{"value":"before"}', encoding="utf-8")
    (artifacts_dir / "after.json").write_text('{"value":"after"}', encoding="utf-8")
    (run_dir / "evidence-manifest.json").write_text(
        json.dumps(
            {
                "artifacts": [
                    {"kind": "screenshot", "path": "artifacts/after.png", "step_id": "step-1", "phase": "finalize", "created_at": "2026-08-12T00:00:02Z"},
                    {"kind": "ui_snapshot", "path": "artifacts/before.json", "step_id": "step-1", "phase": "prepare", "created_at": "2026-08-12T00:00:01Z"},
                    {"kind": "screenshot", "path": "artifacts/before.png", "step_id": "step-1", "phase": "prepare", "created_at": "2026-08-12T00:00:01Z"},
                    {"kind": "ui_snapshot", "path": "artifacts/after.json", "step_id": "step-1", "phase": "finalize", "created_at": "2026-08-12T00:00:02Z"},
                    {"kind": "screenshot", "path": "../escape.png", "step_id": "step-1", "phase": "finalize"},
                ]
            }
        ),
        encoding="utf-8",
    )

    step = read_step_artifacts(run_dir, "step-1")
    replay = read_replay_frames(run_dir)

    assert [(item["kind"], item["phase"]) for item in step["artifacts"] if "error" not in item] == [
        ("screenshot", "before"),
        ("screenshot", "after"),
        ("ui_snapshot", "before"),
        ("ui_snapshot", "after"),
    ]
    assert base64.b64decode(step["artifacts"][0]["contentBase64"]) == b"before"
    assert [base64.b64decode(frame["contentBase64"]) for frame in replay["frames"]] == [b"before", b"after"]
    assert all("path" not in item for item in [*step["artifacts"], *replay["frames"]])


def test_step_and_replay_artifact_read_failures_are_item_local(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run_dir = tmp_path / "run"
    artifacts = run_dir / "artifacts"
    artifacts.mkdir(parents=True)
    (artifacts / "bad.json").write_bytes(b"\xff\xfe")
    (run_dir / "evidence-manifest.json").write_text(
        json.dumps(
            {
                "artifacts": [
                    {"kind": "ui_snapshot", "path": "artifacts/bad.json", "step_id": "step-1", "phase": "prepare"},
                    {"kind": "screenshot", "path": "artifacts/missing.png", "step_id": "step-1", "phase": "prepare"},
                ]
            }
        ),
        encoding="utf-8",
    )

    step = read_step_artifacts(run_dir, "step-1")
    replay = read_replay_frames(run_dir)

    assert [(artifact["kind"], artifact["error"]) for artifact in step["artifacts"]] == [
        ("screenshot", "Screenshot is unreadable."),
        ("ui_snapshot", "UI snapshot is unreadable or is not UTF-8."),
    ]
    assert replay["available"] is False
    assert replay["frames"][0]["error"] == "Replay frame is unreadable."

    blocked = artifacts / "blocked.png"
    blocked.write_bytes(b"png")
    original_is_file = Path.is_file
    monkeypatch.setattr(Path, "is_file", lambda path, **kwargs: (_ for _ in ()).throw(PermissionError()) if path == blocked else original_is_file(path, **kwargs))
    (run_dir / "evidence-manifest.json").write_text(
        json.dumps({"artifacts": [{"kind": "screenshot", "path": "artifacts/blocked.png", "step_id": "step-2", "phase": "prepare"}]}),
        encoding="utf-8",
    )
    assert read_step_artifacts(run_dir, "step-2")["artifacts"][0]["error"] == "Screenshot is unreadable."
    monkeypatch.setattr(Path, "is_file", original_is_file)
    original_stat = Path.stat
    monkeypatch.setattr(Path, "stat", lambda path, **kwargs: (_ for _ in ()).throw(PermissionError()) if path == blocked else original_stat(path, **kwargs))
    assert read_step_artifacts(run_dir, "step-2")["artifacts"][0]["error"] == "Screenshot is unreadable."


def test_control_plane_replay_video_storage_metadata_and_ranges(tmp_path: Path) -> None:
    run_dir = tmp_path / "run-1"
    run_dir.mkdir()
    webm = b"\x1a\x45\xdf\xa3\x87\x42\x82\x84webm\x18\x53\x80\x67\x80"

    stored = store_replay_video(run_dir, "video/webm;codecs=vp8", base64.b64encode(webm).decode())
    metadata = replay_video_metadata(run_dir, "/api/control-plane/runs/request/replay-video/file")
    status, body, headers = read_replay_video(run_dir, "bytes=8-11")

    assert stored["available"] is True
    assert metadata["videoUrl"].endswith("/replay-video/file")
    assert (run_dir / "control-plane-replay" / "replay.webm").read_bytes() == webm
    assert (status, body) == (206, b"webm")
    assert headers == {"Content-Type": "video/webm", "Accept-Ranges": "bytes", "Content-Range": f"bytes 8-11/{len(webm)}"}
    with pytest.raises(ValueError, match="valid WebM"):
        store_replay_video(run_dir, "video/webm", base64.b64encode(b"not-webm").decode())
    with pytest.raises(ValueError, match="valid WebM"):
        store_replay_video(run_dir, "video/webm", base64.b64encode(b"\x1a\x45\xdf\xa3arbitrary-webm-bytes").decode())
    with pytest.raises(ValueError, match="valid WebM"):
        store_replay_video(run_dir, "video/webm", base64.b64encode(b"\x1a\x45\xdf\xa3\x89xx\x42\x82\x84webm\x18\x53\x80\x67\x80").decode())
    with pytest.raises(ValueError, match="valid WebM"):
        store_replay_video(run_dir, "video/webm", base64.b64encode(b"\x1a\x45\xdf\xa3\x87\x42\x82\x84webm\x18\x53\x80\x67").decode())
    with pytest.raises(ValueError, match="valid WebM"):
        store_replay_video(run_dir, "video/webm", base64.b64encode(b"\x1a\x45\xdf\xa3\x87\x42\x82\x84webm\x18\x53\x80\x67arbitrary").decode())
    with pytest.raises(ValueError, match="valid WebM"):
        store_replay_video(run_dir, "video/webm", base64.b64encode(webm + b"trailing").decode())
    unknown_segment = b"\x1a\x45\xdf\xa3\x87\x42\x82\x84webm\x18\x53\x80\x67\xff" + b"\x1f\x43\xb6\x75\x80"
    store_replay_video(run_dir, "video/webm", base64.b64encode(unknown_segment).decode())
    large_segment_payload = b"\x1f\x43\xb6\x75\x50\x00" + (b"x" * 4096)
    large_segment = b"\x1a\x45\xdf\xa3\x87\x42\x82\x84webm\x18\x53\x80\x67\x50\x06" + large_segment_payload
    store_replay_video(run_dir, "video/webm", base64.b64encode(large_segment).decode())
    assert replay_video_metadata(run_dir, "/video")["available"] is True
    video_path = run_dir / "control-plane-replay" / "replay.webm"
    video_path.write_bytes(b"invalid-existing-video")
    assert replay_video_metadata(run_dir, "/video")["available"] is False
    with pytest.raises(FileNotFoundError):
        read_replay_video(run_dir, None)


def test_server_terminal_evidence_and_replay_routes(tmp_path: Path) -> None:
    settings = _settings(tmp_path, "windows")
    server = ControlPlaneServer(ControlPlaneServerOptions(static_path=tmp_path))
    request_id = server.state.reserve(platform="windows", target_id="edge", mode="explore", source={"goal": "Go"})
    run_dir = settings.output.runs_dir / "run-1"
    artifact = run_dir / "artifacts" / "step.png"
    artifact.parent.mkdir(parents=True)
    artifact.write_bytes(b"png")
    (run_dir / "evidence-manifest.json").write_text(
        json.dumps({"artifacts": [{"kind": "screenshot", "path": "artifacts/step.png", "step_id": "step-1", "phase": "prepare", "created_at": "2026-08-12T00:00:01Z"}]}),
        encoding="utf-8",
    )
    server.state.bind_run(request_id, "run-1", run_dir.resolve())

    active_status, active_payload, _ = server.handle_get(f"/api/control-plane/runs/{request_id}/step-artifacts/step-1")
    server.state.finish(request_id, status="success", summary="done")
    step_status, step_payload, _ = server.handle_get(f"/api/control-plane/runs/{request_id}/step-artifacts/step-1")
    replay_status, replay_payload, _ = server.handle_get(f"/api/control-plane/runs/{request_id}/replay")
    upload_status, upload = server.handle_post(
        f"/api/control-plane/runs/{request_id}/replay-video",
        {"mimeType": "video/webm", "videoBase64": base64.b64encode(b"\x1a\x45\xdf\xa3\x87\x42\x82\x84webm\x18\x53\x80\x67\x80").decode()},
    )
    metadata_status, metadata, _ = server.handle_get(f"/api/control-plane/runs/{request_id}/replay-video")
    range_status, range_body, range_headers = server.handle_replay_video_file(request_id, "bytes=1-3")

    assert (active_status, active_payload["code"]) == (409, "run_not_terminal")
    assert step_status == replay_status == upload_status == metadata_status == 200
    assert step_payload["artifacts"][0]["phase"] == "before"
    assert base64.b64decode(replay_payload["frames"][0]["contentBase64"]) == b"png"
    assert upload["videoUrl"] == metadata["videoUrl"]
    assert (range_status, range_body, range_headers["Content-Range"]) == (206, b"\x45\xdf\xa3", "bytes 1-3/17")


def test_safe_messages_redact_paths_credentials_and_configured_runtime_secrets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONTROL_PLANE_TEST_SECRET", "runtime-secret-value")
    settings = _settings(tmp_path)
    settings.runtime_secrets.set_values({"CONTROL_PLANE_TEST_SECRET": "runtime-secret-value"})
    message = safe_exception_message(
        ValueError(f"Failed at {tmp_path / 'private' / 'case.yaml'} with Bearer abc123 api_key=key-value and runtime-secret-value"),
        settings=settings,
    )

    assert "abc123" not in message
    assert "key-value" not in message
    assert "runtime-secret-value" not in message
    assert str(tmp_path) not in message
    assert "[local path]" in message
    assert safe_exception_message(RuntimeError("backend repr SecretObject(value='x')"), unexpected=True) == "An unexpected Control Plane error occurred."
    assert len(safe_text("x" * 2000, limit=64)) == 64


def test_sse_generator_yields_status_only_then_full_terminal_snapshot() -> None:
    server = ControlPlaneServer(ControlPlaneServerOptions(open_browser=False))
    request_id = server.state.reserve(platform="web", target_id="chrome", mode="explore", source={"goal": "Go"})
    server.state.add_event(request_id, {"label": "one"})
    stream = server.sse_snapshots(request_id, after_sequence=1, timeout=0)

    status_only = next(stream)
    server.state.finish(request_id, status="success", summary="done")
    terminal = next(stream)

    assert status_only["events"] == []
    assert status_only["status"] == "preparing"
    assert terminal["events"] == [{"label": "one", "sequence": 1}]
    assert terminal["terminal"] is True


def test_screenshot_endpoint_includes_frozen_platform_header(tmp_path: Path) -> None:
    server = ControlPlaneServer(ControlPlaneServerOptions(static_path=tmp_path))
    request_id = server.state.reserve(platform="windows", target_id="app", mode="explore", source={"goal": "Go"})
    screenshot = tmp_path / "screen.png"
    screenshot.write_bytes(b"png")
    server.state.set_artifact(request_id, "screenshot", {"path": screenshot, "mimeType": "image/png"})

    status, body, headers = server.handle_get(f"/api/control-plane/runs/{request_id}/screen")

    assert (status, body) == (200, b"png")
    assert headers["X-Evidence-Platform"] == "windows"


def test_ui_snapshot_limit_is_local_to_read(tmp_path: Path) -> None:
    path = tmp_path / "large.txt"
    path.write_bytes(b"x" * (UI_SNAPSHOT_LIMIT_BYTES + 1))
    with pytest.raises(OverflowError, match="512 KiB"):
        read_ui_snapshot({"path": path, "revision": 1})


def test_server_static_fallback_and_traversal_are_control_plane_scoped(tmp_path: Path) -> None:
    static = tmp_path / "static"
    entry = static / "control-plane" / "index.html"
    entry.parent.mkdir(parents=True)
    entry.write_text("control plane", encoding="utf-8")
    (static / "asset.js").write_text("asset", encoding="utf-8")
    server = ControlPlaneServer(ControlPlaneServerOptions(static_path=static, open_browser=False))

    assert server.static_response("/")[:2] == (200, b"control plane")
    assert server.static_response("/devices")[:2] == (200, b"control plane")
    assert server.static_response("/asset.js")[:2] == (200, b"asset")
    assert server.static_response("/../secret.txt")[0] == 404
    assert server.static_response("/missing.js")[0] == 404


def test_server_start_requires_frontend_build(tmp_path: Path) -> None:
    server = ControlPlaneServer(ControlPlaneServerOptions(static_path=tmp_path, open_browser=False))
    with pytest.raises(FileNotFoundError, match=r"npm ci.*npm run build"):
        server.start()


def test_server_bootstrap_and_errors_use_structured_shape(tmp_path: Path) -> None:
    server = ControlPlaneServer(ControlPlaneServerOptions(static_path=tmp_path))
    status, payload, _ = server.handle_get("/api/control-plane/bootstrap")

    assert status == 200
    assert payload["apiVersion"] == "1.0"
    assert payload["busy"] is False
    assert "workspace" not in payload
    assert [platform["id"] for platform in payload["platforms"]] == ["android", "ios", "web", "windows", "macos"]


@pytest.mark.parametrize(
    ("method", "suffix"),
    [
        ("GET", "/workspaces"),
        ("POST", "/workspaces"),
        ("POST", "/workspaces/pick-parent-directory"),
        ("GET", "/workspaces/previous"),
        ("GET", "/workspaces/previous/entries"),
        ("GET", "/workspaces/previous/file"),
        ("POST", "/workspaces/previous/platforms"),
        ("PUT", "/workspaces/previous/platforms/web"),
        ("GET", "/readiness"),
        ("POST", "/readiness"),
        ("GET", "/targets"),
        ("GET", "/cases"),
        ("POST", "/runs"),
        ("POST", "/runs/old-request/save-yaml"),
    ],
)
def test_legacy_control_plane_routes_are_not_exposed(tmp_path: Path, method: str, suffix: str) -> None:
    server = ControlPlaneServer(ControlPlaneServerOptions(user_config_root=tmp_path))
    address = f"/api/control-plane{suffix}"
    if method == "GET":
        status, error, _ = server.handle_get(address)
    else:
        handle = server.handle_post if method == "POST" else server.handle_put
        status, error = handle(address, {})
    assert status == 404
    assert error["code"] == "not_found"
    assert set(error) == {"code", "message", "action"}


def test_server_error_boundary_redacts_validation_and_hides_unexpected_repr(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    server = ControlPlaneServer(ControlPlaneServerOptions(static_path=tmp_path))
    monkeypatch.setattr(
        "fsq_agent.adapters.control_plane._server._list_history",
        lambda *_args: (_ for _ in ()).throw(ValueError(f"Invalid file {tmp_path / 'secret' / 'config.yaml'} api_key=credential-value")),
    )

    status, validation, _ = server.handle_get("/api/control-plane/history", {"platform": ["web"]})
    monkeypatch.setattr(server.state, "bootstrap", lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("BackendObject(secret='raw')")))
    unexpected_status, unexpected, _ = server.handle_get("/api/control-plane/bootstrap")

    assert status == 400
    assert "credential-value" not in validation["message"]
    assert str(tmp_path) not in validation["message"]
    assert unexpected_status == 500
    assert unexpected["message"] == "An unexpected Control Plane error occurred."
    assert "BackendObject" not in json.dumps(unexpected)


def test_server_actual_http_dispatches_json(tmp_path: Path) -> None:
    static = tmp_path / "static"
    entry = static / "control-plane" / "index.html"
    entry.parent.mkdir(parents=True)
    entry.write_text("control plane", encoding="utf-8")
    server = ControlPlaneServer(ControlPlaneServerOptions(port=0, static_path=static, open_browser=False))
    server.start()
    try:
        with urlopen(f"{server.url}/api/control-plane/bootstrap", timeout=5) as response:  # noqa: S310 - loopback test server.
            payload = json.loads(response.read())
        with urlopen(f"{server.url}/", timeout=5) as response:  # noqa: S310 - loopback test server.
            body = response.read()
    finally:
        server.stop()

    assert payload["apiVersion"] == "1.0"
    assert body == b"control plane"


def test_server_actual_http_run_paths_sse_evidence_and_cancellation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    static = tmp_path / "static"
    entry = static / "control-plane" / "index.html"
    entry.parent.mkdir(parents=True)
    entry.write_text("control plane", encoding="utf-8")
    settings = _settings(tmp_path, "web")
    case_path = tmp_path / "fsq-tests" / "web" / "strict.fsq.yaml"
    _case(case_path, platform="web", app_id=False)
    run_dir = resolve_run_store_root(tmp_path / "user") / ".fsq" / "runs" / "web" / "strict-run"
    run_dir.mkdir(parents=True)
    for name, data in (("screen.png", b"png-evidence"), ("tree.json", b'{"role":"window"}')):
        (run_dir / name).write_bytes(data)
    (run_dir / "evidence-manifest.json").write_text(
        json.dumps({"artifacts": [{"kind": "screenshot", "path": "screen.png"}, {"kind": "ui_snapshot", "path": "tree.json"}]}),
        encoding="utf-8",
    )
    entering_cancellation = Event()

    def prepare(*args, **kwargs):
        return SimpleNamespace(settings=settings, application="Example", target_id="chrome")

    async def execute(prepared, goal, *, event_sink, **kwargs):
        await event_sink(RunEvent(run_id="explore-run", task_id="task", type="run_started", title="Explore started").model_dump(mode="json"))
        if goal == "Cancel this run":
            entering_cancellation.set()
            await asyncio.Event().wait()
        return SimpleNamespace(
            status="success",
            run_id="explore-run",
            summary="Explore complete",
            candidate_case_path=None,
            warnings=[],
            duration_ms=1,
            case_name=None,
            recording_draft=None,
            report_path=None,
            execution_result_path=None,
        )

    def replay(request, *, event_sink, expected_source_sha256, **kwargs):
        assert expected_source_sha256 == hashlib.sha256(case_path.read_bytes()).hexdigest()
        event_sink(
            {
                "phase": "running",
                "platform": "web",
                "run_id": "strict-run",
                "source_steps": [{"step_id": "source", "action_name": "wait_ms", "kind": "action", "metadata": {"authored_action_name": "waitMs"}}],
            }
        )
        event_sink(
            {
                "event_type": "step_result",
                "run_id": "strict-run",
                "result": RunnerStepResult(step_id="invocation", source_step_id="source", status="passed", metadata={"root_invocation": True}).model_dump(mode="json"),
            }
        )
        return SimpleNamespace(
            status="success",
            run_id="strict-run",
            summary="Strict complete",
            warnings=[],
            duration_ms=1,
            resolved_target={"channel": "chrome"},
            report_path=None,
            execution_result_path=None,
        )

    monkeypatch.setattr("fsq_agent.adapters.control_plane._quick_test.prepare_quick_test", prepare)
    monkeypatch.setattr("fsq_agent.adapters.control_plane._execution.execute_prepared_quick_test", execute)
    monkeypatch.setattr("fsq_agent.adapters.control_plane._quick_test.replay_quick_test", replay)
    server = ControlPlaneServer(ControlPlaneServerOptions(port=0, static_path=static, project_root=tmp_path, user_config_root=tmp_path / "user", open_browser=False))
    server.start()
    try:
        explore = _post_json(f"{server.url}/api/control-plane/quick-test/runs", {"platform": "web", "targetId": "chrome", "goal": "Verify available platform"})
        with _open_loopback(f"{server.url}/api/control-plane/runs/{explore['requestId']}/stream") as response:
            for raw in response:
                line = raw.decode()
                if line.startswith("data: ") and json.loads(line[6:])["terminal"]:
                    terminal = json.loads(line[6:])
                    break
            else:
                pytest.fail("SSE closed before a terminal snapshot")
        assert terminal["workflow"] == "quick-test"
        assert {"workspaceName", "platformRevision"}.isdisjoint(terminal)
        assert terminal["events"][0]["label"] == "Explore started"

        strict = _post_json(f"{server.url}/api/control-plane/quick-test/replay", {"casePath": "fsq-tests/web/strict.fsq.yaml"})
        strict_snapshot = _wait_for_terminal(f"{server.url}/api/control-plane/runs/{strict['requestId']}")
        assert strict_snapshot["status"] == "success"
        row = strict_snapshot["source"]["caseSteps"][0]
        assert (row["authoredActionName"], row["stepId"], row["status"]) == ("waitMs", "invocation", "passed")
        with _open_loopback(f"{server.url}/api/control-plane/runs/{strict['requestId']}/screen") as response:
            assert response.read() == b"png-evidence"
            assert response.headers["Content-Type"] == "image/png"
        with _open_loopback(f"{server.url}/api/control-plane/runs/{strict['requestId']}/ui-snapshot") as response:
            assert json.loads(response.read())["content"] == '{"role":"window"}'

        cancelling = _post_json(f"{server.url}/api/control-plane/quick-test/runs", {"platform": "web", "targetId": "chrome", "goal": "Cancel this run"})
        assert entering_cancellation.wait(5)
        cancelled = _post_json(f"{server.url}/api/control-plane/runs/{cancelling['requestId']}/cancel", {})
        assert cancelled["cancelRequested"] is True
        terminal = _wait_for_terminal(f"{server.url}/api/control-plane/runs/{cancelling['requestId']}")
        assert terminal["status"] == "cancelled"
    finally:
        server.stop()


def test_strict_http_cancellation_reaches_shared_teardown(tmp_path, monkeypatch):
    from fsq_agent.application import _quick_test_replay, _strict_replay_core
    from fsq_agent.models import AndroidTarget

    case = tmp_path / "fsq-tests" / "android" / "cleanup.fsq.yaml"
    _case(case, command="launchApp: {}\n- waitMs: {duration_ms: 1}\n- killApp: {}")
    server = ControlPlaneServer(ControlPlaneServerOptions(project_root=tmp_path, user_config_root=tmp_path / "user"))
    release = Event()
    launched = Event()
    actions = []

    class Harness:
        def get_context(self):
            return HarnessContext(platform="android")

        def before_action(self, step, context):
            return None

        def invoke_action(self, step, context):
            actions.append(step.action_name)
            if step.action_name == "launch_app":
                launched.set()
                assert release.wait(5)
            return HarnessActionResult(status="passed", action_name=step.action_name)

        def after_action(self, *args):
            return None

        def capture_artifact(self, kind, reason, context, step_id, phase):
            return HarnessArtifactRef(artifact_id=f"{step_id}-{kind}-{phase}", kind=kind, availability="not_applicable", unavailable_reason="test_harness")

        def classify_error(self, *args):
            return "unknown"

    ready = SimpleNamespace(commands=SimpleNamespace(case_test=SimpleNamespace(status="ready")))
    monkeypatch.setattr(_quick_test_replay, "diagnose_platform_settings", lambda *_args, **_kwargs: ready)
    monkeypatch.setattr(_quick_test_replay, "resolve_android_run_serial", lambda *_args: "device")
    monkeypatch.setattr(_quick_test_replay, "_resolve_explicit_native_app", lambda **_kwargs: (AndroidTarget(app_id="com.example.app"), "Example", None))
    monkeypatch.setattr(_strict_replay_core, "validate_strict_core_settings", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(_strict_replay_core.HarnessFactory, "create_harness", lambda *_args, **_kwargs: Harness())
    status, accepted = server.handle_post("/api/control-plane/quick-test/replay", {"casePath": "fsq-tests/android/cleanup.fsq.yaml", "device": "device"})
    assert status == 202
    try:
        assert launched.wait(5)
        request_id = accepted["requestId"]
        assert server.handle_post(f"/api/control-plane/runs/{request_id}/cancel", {})[1]["cancelRequested"]
    finally:
        release.set()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        terminal = server.state.snapshot(request_id)
        if terminal["terminal"]:
            break
        time.sleep(0.01)
    else:
        pytest.fail("Strict replay never reached a terminal state.")
    assert terminal["status"] == "cancelled"
    assert actions == ["launch_app", "kill_app"]
    assert terminal["runId"]
    assert terminal["reportAvailable"]
    assert not server.state.bootstrap()["busy"]
