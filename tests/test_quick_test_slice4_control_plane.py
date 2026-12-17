# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from __future__ import annotations

import hashlib
import json
import time
from contextlib import nullcontext
from threading import Event
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest
import yaml

from fsq_agent.adapters.control_plane._quick_test import QUICK_TEST_CASE_MAX_BYTES, QUICK_TEST_CASES_LIMIT
from fsq_agent.ai_services import QuickTestCaseNameSuggestion
from fsq_agent.application import QuickTestReplayResult
from fsq_agent.application.contracts.shared import result_record
from fsq_agent.config import resolve_run_store_root
from fsq_agent.control_plane import ControlPlaneServer, ControlPlaneServerOptions
from fsq_agent.execution import RunLifecycleService, RunSource, allocate_run
from fsq_agent.models import EvidenceBundle, ExecutableStep, RunEvent, RunnerEvent, RunnerStepResult, VerificationResult

if TYPE_CHECKING:
    from pathlib import Path

PREFIX = "/api/control-plane"


def _write_valid_case(path: Path, *, platform: str = "windows", name: str = "edge-dark-mode", app_id: str | None = "edge-canary") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    app_line = f"appId: {app_id}\n" if app_id else ""
    path.write_text(
        f"schemaVersion: fsq.ai-test/v1\nname: {name}\nplatform: {platform}\n{app_line}---\n- waitMs:\n    duration_ms: 1\n",
        encoding="utf-8",
    )


def _seed_completed_quick_test(
    server: ControlPlaneServer,
    tmp_path: Path,
    *,
    platform: str = "windows",
    status: str = "success",
    goal: str = "Open Edge Canary settings and switch to dark mode",
    app: str | None = "edge-canary",
    sandbox: str | None = None,
    write_recording: bool = True,
    recording_draft: bool = False,
) -> tuple[str, str]:
    source: dict[str, object] = {"goal": goal}
    if app is not None:
        source["app"] = app
    if sandbox is not None:
        source["sandbox"] = sandbox
    request_id = server.state.reserve(
        platform=platform,
        target_id=None,
        mode="explore",
        source=source,
    )
    run_id = f"qt-{platform}-20261201-abcdef"
    run_dir = tmp_path / "runs" / platform / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    if write_recording:
        _write_valid_case(run_dir / "recorded.fsq.yaml", platform=platform, name="recorded-case", app_id="edge-canary" if platform == "windows" else None)
    server.state.bind_run(request_id, run_id, run_dir)
    server.state.finish(
        request_id,
        status=status,
        summary="Completed Quick Test.",
        result={"status": status, "durationMs": 24300, "recordingDraft": recording_draft},
        report_available=True,
    )
    return request_id, run_id


def _wait_terminal(server: ControlPlaneServer, request_id: str, timeout: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        snap = server.state.snapshot(request_id)
        if snap["terminal"]:
            return snap
        time.sleep(0.02)
    raise AssertionError(f"Task {request_id} did not reach terminal state")


def _allocate_recovered_run(user_root, *, mode, status="success"):
    root = resolve_run_store_root(user_root)
    source = RunSource(kind="goal", goal_summary="Verify settings") if mode == "explore" else RunSource(kind="case", case_id="wsb-replay")
    metadata = allocate_run(workspace=root, workspace_name="quick-test", platform="windows", source_id="fixture", mode=mode, source=source)
    run_dir = root / ".fsq/runs/windows" / metadata.run_id
    result = RunLifecycleService.freeze(
        run_dir,
        metadata,
        bundle=EvidenceBundle(
            bundle_id="evidence",
            run_id=metadata.run_id,
            completeness="complete",
            steps=[RunnerStepResult(step_id="wait", step_execution_id="wait", source_step_id="source-wait", invocation_path=("root", "0"), status="passed")],
        ),
        verification=VerificationResult(status="success", summary="Observed settings.") if mode == "explore" else None,
        status=status,
    )
    return run_dir, metadata, result


def _mock_wsb_explore(monkeypatch, app_id):
    from fsq_agent.adapters.cli import _windows_sandbox

    captured = []

    def execute(spec, *, event_callback=None, on_live_runs=None, cancel_check=None):
        captured.append(spec)
        run_dir, metadata, result = _allocate_recovered_run(spec.user_config_root, mode="explore")
        recorded = run_dir / "recorded.fsq.yaml"
        _write_valid_case(recorded, name="recorded-case", app_id=app_id)
        contents = recorded.read_bytes()
        (run_dir / "recording.json").write_text(
            json.dumps(
                {
                    "status": "recorded",
                    "validation_status": "passed",
                    "draft": False,
                    "source_run_id": metadata.run_id,
                    "source_status": "success",
                    "command_mapping": [{"command_index": 0, "step_execution_id": "wait", "source_step_id": "source-wait", "invocation_path": ["root", "0"]}],
                }
            ),
            encoding="utf-8",
        )
        RunLifecycleService.finalize(run_dir, metadata, execution_result=result)
        event_callback(RunEvent(run_id=metadata.run_id, task_id="fixture", type="planning_update", title="Inspecting settings").model_dump(mode="json"))
        publication = _windows_sandbox.strip_sandbox_paths_from_case_yaml(contents.decode("utf-8")).encode("utf-8")
        payload = {
            "platform": "windows",
            "target_id": "windows-app",
            "target": {"app_path": str(run_dir / "fixture.exe")},
            "application": "Edge Canary",
            "run_id": metadata.run_id,
            "status": "success",
            "summary": "Guest verified settings.",
            "duration_ms": 1200,
            "candidate_case_path": str(recorded),
            "case_name": "recorded-case",
            "recording_draft": False,
            "execution_result_path": str(run_dir / "execution-result.json"),
        }
        return _windows_sandbox.SandboxExecutionOutcome(
            exit_code=0,
            terminal_record=result_record(payload, operation="quick-test.run", status="success"),
            stderr_text="",
            recovered_candidate=_windows_sandbox.SandboxRecoveredCandidate(path=recorded, publication_bytes=publication, sha256=hashlib.sha256(contents).hexdigest()),
        )

    monkeypatch.setattr(_windows_sandbox, "execute_in_windows_sandbox", execute)
    return captured


@pytest.mark.parametrize("explicit", [False, True])
def test_quick_test_runs_uses_disposable_windows_sandbox_and_recovers_recording(monkeypatch, tmp_path, explicit):
    captured = _mock_wsb_explore(monkeypatch, r"C:\fsq_app\fixture.exe")
    project = tmp_path / "project"
    launch = project / "subdir"
    launch.mkdir(parents=True)
    (project / "fsq.yaml").write_text("windows:\n  app: tools/fixture.exe\n  sandbox: wsb\n", encoding="utf-8")
    user_root = tmp_path / "user"
    server = ControlPlaneServer(ControlPlaneServerOptions(user_config_root=user_root, project_root=launch))
    body = {"platform": "windows", "goal": "Open Edge Canary settings"}
    if explicit:
        body.update(app="edge-canary", sandbox="wsb")
    status, payload = server.handle_post(f"{PREFIX}/quick-test/runs", body)
    assert status == 202
    snap = _wait_terminal(server, payload["requestId"])
    assert snap["status"] == "success"
    assert snap["source"]["sandbox"] == "wsb"
    assert snap["result"]["durationMs"] == 1200
    assert snap["result"]["hasRecordedCase"] is True
    assert "appId" not in snap["result"]["recordedYaml"]
    assert len(captured) == 1
    spec = captured[0]
    assert spec.kind == "quick_test_run"
    assert spec.current_directory == launch
    assert not spec.cli_wsb
    assert spec.recover_candidate
    assert spec.save_case is None
    assert (spec.app, spec.app_source) == (("edge-canary", "cli") if explicit else (str(project / "tools/fixture.exe"), "project_config"))
    run_id = snap["runId"]
    run_dir = resolve_run_store_root(user_root) / ".fsq/runs/windows" / run_id
    recorded = run_dir / "recorded.fsq.yaml"
    before = recorded.read_bytes()
    assert snap["reportAvailable"]
    assert server.handle_get(f"{PREFIX}/history/windows/{run_id}")[0] == 200
    planning = next(event for event in snap["events"] if event["message"] == "Inspecting settings")
    assert "status" not in planning
    assert not (launch / "fsq-tests").exists()
    saved_status, saved = server.handle_post(f"{PREFIX}/quick-test/save-case", {"runId": run_id, "module": "settings", "slug": "fixture"})
    assert saved_status == 200, saved
    assert "appId" not in (launch / saved["path"]).read_text(encoding="utf-8")
    assert recorded.read_bytes() == before
    relation = json.loads((run_dir / "lineage.jsonl").read_text(encoding="utf-8").splitlines()[-1])
    assert relation["originating_run_id"] == run_id
    assert relation["candidate_digest"] == hashlib.sha256(before).hexdigest()
    assert (run_dir / relation["saved_snapshot_path"]).read_bytes() == (launch / saved["path"]).read_bytes()
    assert not (resolve_run_store_root(user_root) / "sandbox-candidates").exists()


@pytest.mark.parametrize(
    "body",
    [
        {"platform": "macos", "goal": "Test", "sandbox": "wsb"},
        {"platform": "android", "goal": "Test", "sandbox": "wsb"},
        {"platform": "windows", "goal": "Test", "sandbox": "docker"},
        {"platform": "web", "goal": "Test", "app": "edge-canary"},
        {"platform": "windows", "goal": "Test", "app": "   "},
        {"platform": "windows", "goal": "Test", "app": "bad\x00app"},
    ],
)
def test_quick_test_runs_rejects_invalid_app_or_sandbox(body, tmp_path):
    server = ControlPlaneServer(ControlPlaneServerOptions(user_config_root=tmp_path / "user", project_root=tmp_path / "proj"))
    status, _ = server.handle_post(f"{PREFIX}/quick-test/runs", body)
    assert status == 400
    assert not server.state.bootstrap()["busy"]


def test_quick_test_name_suggestion_success_and_non_blocking_degradation(monkeypatch, tmp_path):
    server = ControlPlaneServer(ControlPlaneServerOptions(user_config_root=tmp_path / "user", project_root=tmp_path / "proj"))
    _, run_id = _seed_completed_quick_test(server, tmp_path)

    class _FakeAnalyzer:
        def suggest(self, *, platform, goal, step_summaries=()):
            assert platform == "windows"
            assert "dark mode" in goal
            return QuickTestCaseNameSuggestion(module="settings", slug="edge-canary-dark-mode", title="Edge Canary Dark Mode")

    monkeypatch.setattr("fsq_agent.adapters.control_plane._quick_test.build_quick_test_case_naming_analyzer", lambda _s: _FakeAnalyzer())
    status, payload = server.handle_post(f"{PREFIX}/quick-test/name-suggestion", {"runId": run_id})
    assert status == 200
    assert payload == {
        "suggested": True,
        "module": "settings",
        "slug": "edge-canary-dark-mode",
        "path": "fsq-tests/windows/settings/edge-canary-dark-mode.fsq.yaml",
        "title": "Edge Canary Dark Mode",
    }

    # Provider failure degrades non-blockingly with 200 and suggested=False.
    def _boom(_settings):
        raise RuntimeError("provider unavailable")

    monkeypatch.setattr("fsq_agent.adapters.control_plane._quick_test.build_quick_test_case_naming_analyzer", _boom)
    status_deg, payload_deg = server.handle_post(f"{PREFIX}/quick-test/name-suggestion", {"runId": run_id})
    assert status_deg == 200
    assert payload_deg["suggested"] is False
    assert payload_deg["module"] == ""
    assert payload_deg["slug"] == ""
    assert payload_deg["reason"]


def test_quick_test_save_case_atomic_unchanged_conflict_and_project_config(monkeypatch, tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    server = ControlPlaneServer(ControlPlaneServerOptions(user_config_root=tmp_path / "user", project_root=proj))
    _mock_wsb_explore(monkeypatch, "edge-canary")
    accepted_status, accepted = server.handle_post(f"{PREFIX}/quick-test/runs", {"platform": "windows", "goal": "Verify settings", "app": "edge-canary", "sandbox": "wsb"})
    assert accepted_status == 202
    run_id = _wait_terminal(server, accepted["requestId"])["runId"]

    # 1. Create
    status, created = server.handle_post(
        f"{PREFIX}/quick-test/save-case",
        {"runId": run_id, "module": "settings", "slug": "edge-canary-dark-mode", "updateProjectConfig": True},
    )
    assert status == 200
    assert created["status"] == "created"
    assert created["path"] == "fsq-tests/windows/settings/edge-canary-dark-mode.fsq.yaml"
    assert created["projectConfigUpdated"] is True
    saved_file = proj / "fsq-tests" / "windows" / "settings" / "edge-canary-dark-mode.fsq.yaml"
    assert saved_file.is_file()
    fsq_yaml = yaml.safe_load((proj / "fsq.yaml").read_text(encoding="utf-8"))
    assert fsq_yaml == {"windows": {"app": "edge-canary", "sandbox": "wsb"}}

    # 2. Same bytes -> unchanged
    status2, unchanged = server.handle_post(
        f"{PREFIX}/quick-test/save-case",
        {"runId": run_id, "module": "settings", "slug": "edge-canary-dark-mode"},
    )
    assert status2 == 200
    assert unchanged["status"] == "unchanged"

    # 3. Different bytes -> 409 conflict without overwriting
    original_modified = "schemaVersion: fsq.ai-test/v1\nname: different\nplatform: windows\n---\n- waitMs:\n    duration_ms: 99\n"
    saved_file.write_text(original_modified, encoding="utf-8")
    status3, conflict = server.handle_post(
        f"{PREFIX}/quick-test/save-case",
        {"runId": run_id, "module": "settings", "slug": "edge-canary-dark-mode"},
    )
    assert status3 == 409
    assert conflict["code"] == "case.publication_conflict"
    assert saved_file.read_text(encoding="utf-8") == original_modified


def test_quick_test_save_case_rejects_non_passed_invalid_segments_and_symlinks(tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    server = ControlPlaneServer(ControlPlaneServerOptions(user_config_root=tmp_path / "user", project_root=proj))

    # Non-passed run rejected with 409.
    _, failed_run_id = _seed_completed_quick_test(server, tmp_path, status="failed")
    status_fail, err_fail = server.handle_post(
        f"{PREFIX}/quick-test/save-case",
        {"runId": failed_run_id, "module": "settings", "slug": "bad-run"},
    )
    assert status_fail == 409
    assert err_fail["code"] == "quick_test.save_requires_passed"

    # Invalid segments rejected with 400.
    _, passed_run_id = _seed_completed_quick_test(server, tmp_path, status="success")
    for bad_module, bad_slug in [("../escape", "ok"), ("ok", "con"), ("Bad_Upper", "ok"), ("ok", "a/b")]:
        st, _ = server.handle_post(f"{PREFIX}/quick-test/save-case", {"runId": passed_run_id, "module": bad_module, "slug": bad_slug})
        assert st == 400

    # Symlink directory rejected with 400.
    outside = tmp_path / "outside"
    outside.mkdir()
    (proj / "fsq-tests").symlink_to(outside, target_is_directory=True)
    st_sym, err_sym = server.handle_post(f"{PREFIX}/quick-test/save-case", {"runId": passed_run_id, "module": "settings", "slug": "dark-mode"})
    assert st_sym == 400
    assert err_sym["code"] == "invalid_quick_test_path"


def test_quick_test_cases_list_groups_bounds_and_rejects_symlinks(tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    server = ControlPlaneServer(ControlPlaneServerOptions(user_config_root=tmp_path / "user", project_root=proj))

    # Absent fsq-tests/ returns empty list without creating directory.
    st_empty, empty_data, _ = server.handle_get(f"{PREFIX}/quick-test/cases")
    assert st_empty == 200
    assert empty_data == {"root": "fsq-tests", "cases": [], "groups": [], "truncated": False}
    assert not (proj / "fsq-tests").exists()

    # Create valid cases, an oversized case, and a symlinked file.
    _write_valid_case(proj / "fsq-tests" / "windows" / "settings" / "dark-mode.fsq.yaml", platform="windows", name="Dark Mode")
    _write_valid_case(proj / "fsq-tests" / "android" / "login" / "sign-in.fsq.yaml", platform="android", name="Sign In", app_id="com.example.app")
    oversized = proj / "fsq-tests" / "windows" / "settings" / "huge.fsq.yaml"
    oversized.write_text("x" * (QUICK_TEST_CASE_MAX_BYTES + 10), encoding="utf-8")

    outside_case = tmp_path / "outside.fsq.yaml"
    _write_valid_case(outside_case, platform="windows", name="Outside")
    (proj / "fsq-tests" / "windows" / "settings" / "linked.fsq.yaml").symlink_to(outside_case)

    st_list, data, _ = server.handle_get(f"{PREFIX}/quick-test/cases")
    assert st_list == 200
    paths = [item["path"] for item in data["cases"]]
    assert "fsq-tests/windows/settings/dark-mode.fsq.yaml" in paths
    assert "fsq-tests/android/login/sign-in.fsq.yaml" in paths
    assert "fsq-tests/windows/settings/linked.fsq.yaml" not in paths
    huge_entry = next(item for item in data["cases"] if item["slug"] == "huge")
    assert huge_entry["validationStatus"] == "invalid"
    assert huge_entry["selectable"] is False
    dark_entry = next(item for item in data["cases"] if item["slug"] == "dark-mode")
    assert dark_entry["validationStatus"] == "validated"
    assert "schemaVersion: fsq.ai-test/v1" in dark_entry["yamlPreview"]
    assert {(g["platform"], g["module"]) for g in data["groups"]} == {("android", "login"), ("windows", "settings")}
    assert QUICK_TEST_CASES_LIMIT == 500


def test_quick_test_replay_streams_progress_and_retains_duration_and_baseline(monkeypatch, tmp_path):
    proj = tmp_path / "proj"
    case_path = proj / "fsq-tests" / "windows" / "settings" / "dark-mode.fsq.yaml"
    _write_valid_case(case_path, platform="windows", name="Dark Mode", app_id="edge-canary")

    captured_requests: list[object] = []

    def fake_replay(request, **_kwargs):
        captured_requests.append(request)
        report_dir = tmp_path / "replay-run"
        report_dir.mkdir(parents=True, exist_ok=True)
        report_html = report_dir / "report.html"
        report_html.write_text("<html>ok</html>", encoding="utf-8")
        return QuickTestReplayResult(
            run_id="replay-20261201-123456",
            platform="windows",
            case_id="dark-mode",
            case_path=request.case_path,
            status="success",
            summary="Strict replay passed.",
            duration_ms=6800,
            report_path=report_html,
            resolved_target={"platform": "windows", "preset_id": "edge-beta"},
            warnings=[],
        )

    monkeypatch.setattr("fsq_agent.adapters.control_plane._quick_test.replay_quick_test", fake_replay)
    server = ControlPlaneServer(ControlPlaneServerOptions(user_config_root=tmp_path / "user", project_root=proj))
    status, accepted = server.handle_post(
        f"{PREFIX}/quick-test/replay",
        {
            "casePath": "fsq-tests/windows/settings/dark-mode.fsq.yaml",
            "app": "edge-beta",
            "baselineRunId": "qt-windows-20261201-abcdef",
            "baselineDurationMs": 24300,
        },
    )
    assert status == 202
    snap = _wait_terminal(server, accepted["requestId"])
    assert snap["workflow"] == "quick-test"
    assert snap["mode"] == "strict"
    assert snap["status"] == "success"
    assert snap["runId"] == "replay-20261201-123456"
    assert snap["reportAvailable"] is True
    assert snap["result"]["durationMs"] == 6800
    assert snap["result"]["baselineDurationMs"] == 24300
    assert snap["result"]["baselineRunId"] == "qt-windows-20261201-abcdef"
    assert "schemaVersion: fsq.ai-test/v1" in snap["result"]["caseYaml"]
    assert captured_requests[0].app == "edge-beta"


def test_quick_test_replay_rejects_traversal_and_symlink(tmp_path):
    proj = tmp_path / "proj"
    (proj / "fsq-tests" / "windows" / "settings").mkdir(parents=True)
    outside = tmp_path / "outside.fsq.yaml"
    _write_valid_case(outside, platform="windows", name="Outside")
    (proj / "fsq-tests" / "windows" / "settings" / "link.fsq.yaml").symlink_to(outside)

    server = ControlPlaneServer(ControlPlaneServerOptions(user_config_root=tmp_path / "user", project_root=proj))
    for bad_path in ["../outside.fsq.yaml", "/etc/passwd", "fsq-tests/windows/settings/link.fsq.yaml", "other/test.fsq.yaml"]:
        st, _ = server.handle_post(f"{PREFIX}/quick-test/replay", {"casePath": bad_path})
        assert st == 400
    assert not server.state.bootstrap()["busy"]


def test_replay_rejects_replaced_source_before_run_allocation(monkeypatch, tmp_path):
    from fsq_agent.adapters.control_plane import _quick_test

    case = tmp_path / "fsq-tests" / "windows" / "original.fsq.yaml"
    _write_valid_case(case, platform="windows", name="Original", app_id="edge-canary")
    replay = _quick_test.replay_quick_test
    queued, release = Event(), Event()

    def replay_after_change(request, **kwargs):
        queued.set()
        assert release.wait(3)
        return replay(request, **kwargs)

    monkeypatch.setattr(_quick_test, "replay_quick_test", replay_after_change)
    server = ControlPlaneServer(ControlPlaneServerOptions(project_root=tmp_path, user_config_root=tmp_path / "user"))
    path = f"{PREFIX}/quick-test/replay"
    body = {"casePath": "fsq-tests/windows/original.fsq.yaml"}
    assert server.handle_post(path, {**body, "device": "x" * 257})[0] == 400
    assert not server.state.bootstrap()["busy"]
    status, accepted = server.handle_post(path, body)
    assert status == 202
    try:
        assert queued.wait(3)
        _write_valid_case(case, platform="windows", name="Changed", app_id="edge-canary")
    finally:
        release.set()
    terminal = _wait_terminal(server, accepted["requestId"])
    assert terminal["status"] == "error"
    assert terminal["error"]["code"] == "run.source_changed"
    assert terminal["runId"] is None
    assert not server.state.bootstrap()["busy"]
    assert not (tmp_path / "user").exists()


def test_save_case_rejects_missing_or_non_string_name_with_400(tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    server = ControlPlaneServer(ControlPlaneServerOptions(user_config_root=tmp_path / "user", project_root=proj))
    _, run_id = _seed_completed_quick_test(server, tmp_path)

    for bad_body in [
        {"runId": run_id, "module": None, "slug": "valid"},
        {"runId": run_id, "module": 123, "slug": "valid"},
        {"runId": run_id, "module": "valid", "slug": ["bad"]},
    ]:
        st, body = server.handle_post(f"{PREFIX}/quick-test/save-case", bad_body)
        assert st == 400
        assert body["code"] == "invalid_quick_test_name"


def test_save_case_persists_wsb_sandbox_even_when_app_is_absolute_host_path(monkeypatch, tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    server = ControlPlaneServer(ControlPlaneServerOptions(user_config_root=tmp_path / "user", project_root=proj))
    _mock_wsb_explore(monkeypatch, r"C:\fsq_app\fixture.exe")
    status, accepted = server.handle_post(f"{PREFIX}/quick-test/runs", {"platform": "windows", "goal": "Verify settings", "app": r"C:\Tools\MyApp.exe", "sandbox": "wsb"})
    assert status == 202
    run_id = _wait_terminal(server, accepted["requestId"])["runId"]

    st, body = server.handle_post(
        f"{PREFIX}/quick-test/save-case",
        {"runId": run_id, "module": "sandbox", "slug": "wsb-only-default", "updateProjectConfig": True},
    )
    assert st == 200
    assert body["status"] == "created"
    assert body["projectConfigUpdated"] is True
    parsed = yaml.safe_load((proj / "fsq.yaml").read_text(encoding="utf-8"))
    assert parsed == {"windows": {"sandbox": "wsb"}}


@pytest.mark.parametrize(("app_override", "status"), [(None, "success"), ("edge-beta", "failed"), (None, "cancelled")])
def test_quick_test_replay_reads_sandbox_suite_case_and_binds_report(monkeypatch, tmp_path, app_override, status):
    project = tmp_path / "project"
    launch = project / "subdir"
    case_path = launch / "fsq-tests/windows/browser/wsb-replay.fsq.yaml"
    _write_valid_case(case_path, name="Wsb Replay", app_id="edge-canary")
    (project / "fsq.yaml").write_text("windows:\n  app: tools/fixture.exe\n  sandbox: wsb\n", encoding="utf-8")
    captured = []
    projected = Event()
    stop = Event()
    draining = Event()
    publish = Event()

    def execute(spec, *, event_callback, on_live_runs, cancel_check):
        captured.append(spec)
        staged_run, metadata, result = _allocate_recovered_run(tmp_path / "invocation", mode="strict", status=status)
        run_dir = resolve_run_store_root(spec.user_config_root) / ".fsq/runs/windows" / metadata.run_id
        RunLifecycleService.finalize(staged_run, metadata, execution_result=result)
        close_live_runs = on_live_runs(staged_run.parent)
        for path, content in (("artifacts/screenshots/live.png", b"sandbox-frame"), ("artifacts/ui-snapshots/live.json", b'{"role":"window"}')):
            target = staged_run / path
            target.parent.mkdir(parents=True)
            target.write_bytes(content)
        identity = {"step_id": "wait-attempt", "source_step_id": "source-wait", "step_execution_id": "wait-attempt", "invocation_path": ("root", "0")}
        suite_fields = {"suite_id": "suite-1", "case_index": 1, "total": 1, "case_id": "wsb-replay"}
        step = ExecutableStep(step_id="source-wait", action_name="waitMs", kind="action", metadata={"authored_action_name": "wait_ms"})
        event_callback({**suite_fields, "phase": "running", "platform": "windows", "run_id": metadata.run_id, "source_steps": [step.model_dump(mode="json")]})
        start = RunnerEvent(event_type="step_start", run_id=metadata.run_id, **identity, payload={"action_name": "waitMs", "message": "Guest step 1"})
        event_callback({**suite_fields, **start.model_dump(mode="json")})
        for kind, path in (("screenshot", "artifacts/screenshots/live.png"), ("ui_snapshot", str(run_dir / "artifacts/ui-snapshots/live.json"))):
            capture = RunnerEvent(event_type="artifact_captured", run_id=metadata.run_id, **identity, payload={"kind": kind, "path": path})
            event_callback({**suite_fields, **capture.model_dump(mode="json")})
        step_result = RunnerStepResult(**identity, status="passed" if status == "success" else status, duration_ms=83)
        event_callback({**suite_fields, "event_type": "step_result", "run_id": metadata.run_id, "result": step_result.model_dump(mode="json")})
        projected.set()
        assert stop.wait(5)
        close_live_runs()
        draining.set()
        assert publish.wait(5)
        run_dir.parent.mkdir(parents=True, exist_ok=True)
        staged_run.rename(run_dir)
        case = {
            "platform": "windows",
            "case_id": "wsb-replay",
            "case_path": str(case_path),
            "status": status,
            "run_id": metadata.run_id,
            "duration_ms": 4200,
            "summary": "Outcome from the Case.",
            "execution_result_path": str(run_dir / "execution-result.json"),
            "resolved_target": {"source": "project_config" if app_override is None else "cli", "application": "Edge"},
        }
        suite = _sandbox_suite([case], status=status)
        return SimpleNamespace(exit_code={"success": 0, "failed": 1, "cancelled": 130}[status], terminal_record=result_record(suite, operation="quick-test.replay", status=status))

    monkeypatch.setattr("fsq_agent.adapters.cli._windows_sandbox.execute_in_windows_sandbox", execute)
    server = ControlPlaneServer(ControlPlaneServerOptions(user_config_root=tmp_path / "user", project_root=launch))
    request = {"casePath": "fsq-tests/windows/browser/wsb-replay.fsq.yaml", "baselineDurationMs": 20000}
    if app_override:
        request.update(app=app_override, sandbox="wsb")
    code, accepted = server.handle_post(f"{PREFIX}/quick-test/replay", request)
    assert code == 202
    try:
        assert projected.wait(5)
        live = server.state.snapshot(accepted["requestId"])
        assert not live["terminal"]
        assert live["runId"]
        [step] = live["source"]["caseSteps"]
        assert (step["index"], step["authoredActionName"], step["actionName"]) == (1, "wait_ms", "waitMs")
        assert step["sourceStepId"] == "source-wait"
        assert step["stepExecutionId"] == "wait-attempt"
        assert step["invocationPath"] == ["root", "0"]
        assert step["status"] == ("passed" if status == "success" else status)
        assert step["durationMs"] == 83
        progress = next(event for event in live["events"] if event["message"] == "Guest step 1")
        assert progress["stepId"] == "wait-attempt"
        media = f"{PREFIX}/runs/{accepted['requestId']}"
        assert not (resolve_run_store_root(server.options.user_config_root) / ".fsq/runs/windows" / live["runId"]).exists()
        screen_status, image, headers = server.handle_get(f"{media}/screen")
        assert (screen_status, image, headers["X-Evidence-Revision"]) == (200, b"sandbox-frame", "1")
        tree_status, tree, _ = server.handle_get(f"{media}/ui-snapshot")
        assert (tree_status, tree["content"], tree["revision"]) == (200, '{"role":"window"}', 1)
        stop.set()
        assert draining.wait(5)
        interim_status, error, _ = server.handle_get(f"{media}/ui-snapshot")
        assert interim_status == 404
        assert error["code"] == "evidence_unavailable"
    finally:
        stop.set()
        publish.set()
    snap = _wait_terminal(server, accepted["requestId"])
    assert (snap["status"], snap["summary"]) == (status, "Outcome from the Case.")
    assert snap["result"]["durationMs"] == 4200
    assert snap["result"]["baselineDurationMs"] == 20000
    assert snap["result"]["resolvedTarget"]["source"] == ("cli" if app_override else "project_config")
    assert snap["result"]["caseYaml"].encode() == case_path.read_bytes()
    assert snap["source"]["caseSteps"] == live["source"]["caseSteps"]
    assert snap["runId"] == live["runId"]
    assert snap["reportAvailable"]
    terminal = next(server.sse_snapshots(accepted["requestId"], after_sequence=live["events"][-1]["sequence"]))
    assert terminal["uiSnapshotRevision"] > live["uiSnapshotRevision"]
    assert terminal["screenshotRevision"] > live["screenshotRevision"]
    assert server.handle_get(f"{PREFIX}/history/windows/{snap['runId']}")[0] == 200
    screen_status, image, headers = server.handle_get(f"{media}/screen")
    assert (screen_status, image, headers["X-Evidence-Revision"]) == (200, b"sandbox-frame", str(terminal["screenshotRevision"]))
    tree_status, tree, _ = server.handle_get(f"{media}/ui-snapshot")
    assert (tree_status, tree["content"], tree["revision"]) == (200, '{"role":"window"}', terminal["uiSnapshotRevision"])
    assert len(captured) == 1
    spec = captured[0]
    assert spec.kind == "quick_test_replay"
    assert not spec.cli_wsb
    assert spec.expected_case_digests == {case_path: hashlib.sha256(case_path.read_bytes()).hexdigest()}
    assert (spec.app, spec.app_source) == ((app_override, "cli") if app_override else (str(project / "tools/fixture.exe"), "project_config"))


def _sandbox_suite(cases, *, status):
    return {
        "suite_id": "suite-1",
        "platform": "windows",
        "status": status,
        "total": len(cases),
        "duration_ms": 4900,
        "passed": sum(case["status"] == "success" for case in cases),
        "failed": sum(case["status"] == "failed" for case in cases),
        "inconclusive": 0,
        "error": 0,
        "skipped": 0,
        "cases": cases,
    }


@pytest.mark.parametrize("foreign_case", [False, True])
def test_sandbox_batch_forwards_project_app_and_reads_suite_result(monkeypatch, tmp_path, foreign_case):
    project = tmp_path / "project"
    launch = project / "subdir"
    selected = ["fsq-tests/windows/first.fsq.yaml", "fsq-tests/windows/second.fsq.yaml"]
    for path in selected:
        _write_valid_case(launch / path)
    (project / "fsq.yaml").write_text("windows:\n  app: tools/fixture.exe\n  sandbox: wsb\n", encoding="utf-8")
    seen = []

    def execute(spec, *, event_callback, cancel_check):
        seen.append((spec.kind, spec.app, spec.app_source, spec.cli_wsb))
        cases = [{"platform": "windows", "case_path": str(launch / path), "case_id": str(index), "status": "failed", "summary": "Observed a mismatch."} for index, path in enumerate(selected)]
        if foreign_case:
            cases[0]["case_path"] = str(project / "not-selected.fsq.yaml")
        return SimpleNamespace(exit_code=1, terminal_record=result_record(_sandbox_suite(cases, status="failed"), operation="quick-test.replay", status="failed"))

    monkeypatch.setattr("fsq_agent.adapters.cli._windows_sandbox.execute_in_windows_sandbox", execute)
    server = ControlPlaneServer(ControlPlaneServerOptions(user_config_root=tmp_path / "user", project_root=launch))
    code, accepted = server.handle_post(f"{PREFIX}/quick-test/replay-batch", {"casePaths": selected})
    assert code == 202
    terminal = _wait_terminal(server, accepted["batchId"])
    assert terminal["status"] == ("error" if foreign_case else "failed")
    code, batch, _ = server.handle_get(f"{PREFIX}/quick-test/replay-batch/{accepted['batchId']}")
    assert code == 200
    if foreign_case:
        assert batch["errorDetail"]["code"] == "internal.error"
        assert [case["casePath"] for case in batch["cases"]] == selected
    else:
        assert [case["errorMessage"] for case in batch["cases"]] == ["Observed a mismatch."] * 2
    assert seen == [("quick_test_replay", str(project / "tools/fixture.exe"), "project_config", False)]


@pytest.mark.parametrize("replacement", ["edited", "symlink"])
def test_sandbox_batch_rejects_replaced_second_case_before_guest_launch(monkeypatch, tmp_path, replacement):
    from fsq_agent.adapters.cli import _windows_sandbox as runner

    project = tmp_path / "project"
    selected = ["fsq-tests/windows/first.fsq.yaml", "fsq-tests/windows/second.fsq.yaml"]
    first, second = [project / name for name in selected]
    _write_valid_case(first, name="First Case")
    _write_valid_case(second, name="Selected Case")
    outside = tmp_path / second.name
    outside.write_bytes(second.read_bytes())
    link = tmp_path / "replacement"
    if replacement == "symlink":
        try:
            link.symlink_to(outside)
        except OSError as exc:
            if getattr(exc, "winerror", None) != 1314:
                raise
            pytest.skip("Windows file symlinks require Developer Mode or elevated privileges")
    real_execute = runner.execute_in_windows_sandbox

    def replace_before_staging(spec, **kwargs):
        if replacement == "symlink":
            second.unlink()
            link.rename(second)
        else:
            _write_valid_case(second, name="Edited after admission")
        return real_execute(spec, **kwargs)

    launch_attempts = []

    def unexpected_launch(*args, **kwargs):
        launch_attempts.append(args)
        raise AssertionError("No guest may start with a replaced batch source")

    monkeypatch.setattr(runner, "execute_in_windows_sandbox", replace_before_staging)
    monkeypatch.setattr(runner, "_require_wsb_executable", lambda: tmp_path / "wsb.exe")
    monkeypatch.setattr(runner, "slot_lock", nullcontext)
    monkeypatch.setattr(runner, "_ensure_no_running_sandboxes", lambda _: None)
    monkeypatch.setattr(runner, "_discover_python_mounts", lambda: (tmp_path, (), None))
    monkeypatch.setattr(runner, "_start_sandbox_instance", unexpected_launch)
    server = ControlPlaneServer(ControlPlaneServerOptions(user_config_root=tmp_path / "user", project_root=project))
    code, accepted = server.handle_post(f"{PREFIX}/quick-test/replay-batch", {"casePaths": selected, "sandbox": "wsb"})
    assert code == 202
    terminal = _wait_terminal(server, accepted["batchId"])
    assert terminal["status"] == "error"
    assert terminal["error"]["code"] == "run.source_changed"
    assert terminal["runId"] is None
    assert not launch_attempts


def test_sandbox_live_screen_rejects_artifact_replaced_by_symlink(tmp_path):
    from fsq_agent.adapters.control_plane._evidence import EvidenceProjection

    server = ControlPlaneServer(ControlPlaneServerOptions(user_config_root=tmp_path / "user", project_root=tmp_path))
    request_id = server.state.reserve(platform="windows", target_id=None, mode="explore", source={"sandbox": "wsb"})
    stage_runs = tmp_path / "staging/.fsq/runs/windows"
    live = stage_runs / "sandbox-run/artifacts/screenshots/current.png"
    live.parent.mkdir(parents=True)
    live.write_bytes(b"original-image")
    outside = tmp_path / "private.png"
    outside.write_bytes(b"private-bytes")
    link = tmp_path / "redirected.png"
    try:
        link.symlink_to(outside)
    except OSError as exc:
        if getattr(exc, "winerror", None) != 1314:
            raise
        pytest.skip("Windows file symlinks require Developer Mode or elevated privileges")
    persisted_runs = resolve_run_store_root(server.options.user_config_root) / ".fsq/runs/windows"
    projection = EvidenceProjection(server.state, request_id, persisted_runs)
    close_live_runs = projection.bind_live_runs(stage_runs)
    projection.project_run_event(
        RunEvent(
            run_id="sandbox-run",
            task_id="fixture",
            type="tool_call_completed",
            title="Captured Screen",
            payload={"artifact_refs": [{"kind": "screenshot", "path": "artifacts/screenshots/current.png"}]},
        )
    )
    endpoint = f"{PREFIX}/runs/{request_id}/screen"
    assert server.handle_get(endpoint)[:2] == (200, b"original-image")
    live.unlink()
    link.rename(live)
    status, error, _ = server.handle_get(endpoint)
    assert status == 404
    assert error["code"] == "evidence_unavailable"
    assert str(outside) not in error["message"]
    close_live_runs()
    server.state.finish(request_id, status="error", summary="Guest did not publish artifacts.")
    assert not server.state.snapshot(request_id)["evidenceAvailable"]
