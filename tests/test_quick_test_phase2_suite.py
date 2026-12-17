# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from __future__ import annotations

import json
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from fsq_agent.application import (
    ApplicationError,
    ApplicationErrorCode,
    QuickTestDiagnosis,
    QuickTestReplayRequest,
    QuickTestReplayResult,
    QuickTestSuiteReplayRequest,
    replay_quick_test_suite,
)


def _write_case(path: Path, *, name: str, platform: str = "windows", tags: list[str] | None = None, app_id: str | None = "notepad") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "schemaVersion: fsq.ai-test/v1",
        f"name: {name}",
        f"platform: {platform}",
    ]
    if app_id is not None and platform != "web":
        lines.append(f"appId: {app_id}")
    if tags:
        lines.append("tags:")
        lines.extend(f"  - {tag}" for tag in tags)
    lines.extend(["---", "- waitMs:", "    duration_ms: 1", ""])
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def test_suite_replay_single_and_multi_file_unified_contract(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_a = _write_case(tmp_path / "fsq-tests" / "windows" / "auth" / "01-login.fsq.yaml", name="login-smoke", tags=["smoke", "auth"])
    _write_case(tmp_path / "fsq-tests" / "windows" / "cart" / "02-checkout.fsq.yaml", name="checkout-flow", tags=["regression"])

    executed: list[str] = []

    def _fake_replay(request: QuickTestReplayRequest, *, event_sink=None, visual_assertion_policy_resolver=None, cancel_check=None) -> QuickTestReplayResult:
        executed.append(request.case_path.name)
        return QuickTestReplayResult(
            run_id=f"run-{len(executed)}",
            platform="windows",
            case_id=request.case_path.stem.replace(".fsq", ""),
            case_path=request.case_path,
            status="success",
            summary="Passed",
            duration_ms=120,
            report_path=tmp_path / f"report-{len(executed)}.html",
        )

    monkeypatch.setattr("fsq_agent.application._quick_test_replay.replay_quick_test", _fake_replay)

    single = replay_quick_test_suite(
        QuickTestSuiteReplayRequest(
            case_paths=[case_a],
            current_directory=tmp_path,
            user_config_root=tmp_path / "user-cfg",
        )
    )
    assert single.total == 1
    assert single.passed == 1
    assert single.status == "success"
    assert len(single.cases) == 1
    assert single.suite_result_path is not None
    assert single.suite_result_path.is_file()
    persisted = json.loads(single.suite_result_path.read_text(encoding="utf-8"))
    assert persisted["suite_id"] == single.suite_id
    assert persisted["total"] == 1

    executed.clear()
    junit_path = tmp_path / "reports" / "junit.xml"
    md_path = tmp_path / "reports" / "summary.md"
    multi = replay_quick_test_suite(
        QuickTestSuiteReplayRequest(
            case_paths=[tmp_path / "fsq-tests"],
            current_directory=tmp_path,
            junit_xml_path=junit_path,
            markdown_summary_path=md_path,
            user_config_root=tmp_path / "user-cfg",
        )
    )
    assert executed == ["01-login.fsq.yaml", "02-checkout.fsq.yaml"]
    assert multi.total == 2
    assert multi.passed == 2
    assert multi.status == "success"
    assert multi.junit_xml_path == junit_path.resolve()
    assert multi.markdown_summary_path == md_path.resolve()
    root = ET.fromstring(junit_path.read_text(encoding="utf-8"))  # noqa: S314
    assert root.tag == "testsuite"
    assert root.attrib["tests"] == "2"
    assert root.attrib["failures"] == "0"
    assert len(root.findall("testcase")) == 2
    md_text = md_path.read_text(encoding="utf-8")
    assert "## FSQ Quick Test Replay Summary (`windows`)" in md_text
    assert "| `01-login` | `success` |" in md_text


@pytest.mark.parametrize("junit_name", ["smoke.fsq.yaml", "summary.md", "user/quick-test/.fsq/runs/web/run-1/run.json"])
def test_suite_export_paths_cannot_replace_sources_each_other_or_run_history(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, junit_name: str) -> None:
    source = _write_case(tmp_path / "smoke.fsq.yaml", name="smoke")
    original = source.read_bytes()
    monkeypatch.setattr("fsq_agent.application._quick_test_replay.replay_quick_test", lambda *a, **k: pytest.fail("output aliases must fail before replay"))
    request = QuickTestSuiteReplayRequest(
        case_paths=[source],
        current_directory=tmp_path,
        junit_xml_path=Path(junit_name),
        markdown_summary_path=Path("summary.md"),
        user_config_root=tmp_path / "user",
    )
    with pytest.raises(ApplicationError) as error:
        replay_quick_test_suite(request)
    assert error.value.code == ApplicationErrorCode.CASE_INVALID
    assert source.read_bytes() == original
    assert not (tmp_path / "summary.md").exists()
    assert not (request.user_config_root / "quick-test").exists()


def test_suite_replay_preflight_multi_platform_and_zero_matches(tmp_path: Path) -> None:
    _write_case(tmp_path / "fsq-tests" / "windows" / "a.fsq.yaml", name="win-a", platform="windows", tags=["smoke"])
    _write_case(tmp_path / "fsq-tests" / "web" / "b.fsq.yaml", name="web-b", platform="web", tags=["web"], app_id=None)

    with pytest.raises(ApplicationError) as exc_info:
        replay_quick_test_suite(
            QuickTestSuiteReplayRequest(
                case_paths=[tmp_path / "fsq-tests"],
                current_directory=tmp_path,
                user_config_root=tmp_path / "user-cfg",
            )
        )
    assert exc_info.value.code == ApplicationErrorCode.QUICK_TEST_PLATFORM_REQUIRED

    with pytest.raises(ApplicationError) as exc_zero:
        replay_quick_test_suite(
            QuickTestSuiteReplayRequest(
                case_paths=[tmp_path / "fsq-tests"],
                current_directory=tmp_path,
                platform="windows",
                tags=["nonexistent"],
                user_config_root=tmp_path / "user-cfg",
            )
        )
    assert exc_zero.value.code == ApplicationErrorCode.QUICK_TEST_NO_CASES_MATCHED


def test_suite_replay_tag_or_filter_and_fail_fast(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_case(tmp_path / "fsq-tests" / "windows" / "a.fsq.yaml", name="alpha-login", tags=["smoke"])
    _write_case(tmp_path / "fsq-tests" / "windows" / "b.fsq.yaml", name="beta-checkout", tags=["p0"])
    _write_case(tmp_path / "fsq-tests" / "windows" / "c.fsq.yaml", name="gamma-settings", tags=["p1"])

    calls: list[str] = []

    def _fake_replay(request: QuickTestReplayRequest, *, event_sink=None, visual_assertion_policy_resolver=None, cancel_check=None) -> QuickTestReplayResult:
        calls.append(request.case_path.name)
        failed = request.case_path.name == "a.fsq.yaml"
        return QuickTestReplayResult(
            run_id=f"run-{len(calls)}",
            platform="windows",
            case_id=request.case_path.stem.replace(".fsq", ""),
            case_path=request.case_path,
            status="failed" if failed else "success",
            summary="Assertion failed" if failed else "Passed",
            duration_ms=50,
            diagnosis=QuickTestDiagnosis(stage="execution", failure_category="assertion_failed", summary="Button missing") if failed else None,
        )

    monkeypatch.setattr("fsq_agent.application._quick_test_replay.replay_quick_test", _fake_replay)

    junit_path = tmp_path / "fail-fast.xml"
    result = replay_quick_test_suite(
        QuickTestSuiteReplayRequest(
            case_paths=[tmp_path / "fsq-tests"],
            current_directory=tmp_path,
            tags=["smoke", "p0"],
            fail_fast=True,
            junit_xml_path=junit_path,
            user_config_root=tmp_path / "user-cfg",
        )
    )
    assert calls == ["a.fsq.yaml"]
    assert result.total == 2
    assert result.failed == 1
    assert result.skipped == 1
    assert result.status == "failed"
    assert result.cases[1].status == "skipped"
    assert result.cases[1].run_id is None
    root = ET.fromstring(junit_path.read_text(encoding="utf-8"))  # noqa: S314
    assert root.attrib["failures"] == "1"
    assert root.attrib["skipped"] == "1"
    assert root.find(".//failure") is not None
    assert root.find(".//skipped") is not None


def test_suite_replay_cancel_check_marks_remaining_skipped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_case(tmp_path / "fsq-tests" / "windows" / "a.fsq.yaml", name="alpha")
    _write_case(tmp_path / "fsq-tests" / "windows" / "b.fsq.yaml", name="beta")

    cancelled_flag = {"stop": False}

    def _fake_replay(request: QuickTestReplayRequest, *, event_sink=None, visual_assertion_policy_resolver=None, cancel_check=None) -> QuickTestReplayResult:
        cancelled_flag["stop"] = True
        return QuickTestReplayResult(
            run_id="run-1",
            platform="windows",
            case_id="alpha",
            case_path=request.case_path,
            status="success",
            summary="Passed",
            duration_ms=20,
        )

    monkeypatch.setattr("fsq_agent.application._quick_test_replay.replay_quick_test", _fake_replay)

    result = replay_quick_test_suite(
        QuickTestSuiteReplayRequest(
            case_paths=[tmp_path / "fsq-tests"],
            current_directory=tmp_path,
            user_config_root=tmp_path / "user-cfg",
        ),
        cancel_check=lambda: cancelled_flag["stop"],
    )
    assert result.status == "cancelled"
    assert result.passed == 1
    assert result.skipped == 1


def test_cli_quick_test_replay_multi_path_wsb_single_instance_and_exports(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from click.testing import CliRunner

    from fsq_agent.adapters.cli import main as cli_main
    from fsq_agent.adapters.cli._windows_sandbox import SandboxCommandSpec, SandboxExecutionOutcome, _build_guest_cli_args

    case_a = _write_case(tmp_path / "fsq-tests" / "windows" / "auth" / "01-login.fsq.yaml", name="login", tags=["smoke"])
    case_b = _write_case(tmp_path / "fsq-tests" / "windows" / "cart" / "02-cart.fsq.yaml", name="cart", tags=["smoke"])

    captured_specs: list[SandboxCommandSpec] = []

    def _fake_wsb(spec: SandboxCommandSpec, **_kw) -> SandboxExecutionOutcome:
        captured_specs.append(spec)
        return SandboxExecutionOutcome(
            exit_code=0,
            terminal_record={
                "type": "result",
                "status": "success",
                "result": {
                    "suite_id": "wsb-suite-1",
                    "platform": "windows",
                    "status": "success",
                    "total": 2,
                    "passed": 2,
                    "failed": 0,
                    "inconclusive": 0,
                    "error": 0,
                    "skipped": 0,
                    "duration_ms": 100,
                    "cases": [],
                    "warnings": [],
                },
            },
            stderr_text="",
        )

    monkeypatch.setattr("fsq_agent.adapters.cli._main.execute_in_windows_sandbox", _fake_wsb)
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    junit_out = tmp_path / "out" / "junit.xml"
    md_out = tmp_path / "out" / "summary.md"
    res = runner.invoke(
        cli_main,
        [
            "--output",
            "json",
            "quick-test",
            "replay",
            str(tmp_path / "fsq-tests"),
            "--tag",
            "smoke",
            "--fail-fast",
            "--sandbox",
            "wsb",
            "--junit-xml",
            str(junit_out),
            "--markdown-summary",
            str(md_out),
        ],
    )
    assert res.exit_code == 0, res.output
    assert len(captured_specs) == 1
    spec = captured_specs[0]
    assert spec.case_paths == (case_a.resolve(), case_b.resolve())
    assert spec.fail_fast is True
    assert spec.junit_xml_path == junit_out
    assert spec.markdown_summary_path == md_out

    external_files, guest_args = _build_guest_cli_args(
        spec,
        guest_app=None,
    )
    assert len(external_files) == 2
    assert "--fail-fast" in guest_args
    assert "--junit-xml" in guest_args
    assert "--markdown-summary" in guest_args


def test_format_cases_directory_write_validates_all_before_modifying_any(tmp_path: Path) -> None:
    from fsq_agent.application import CaseFormatBatchRequest, format_cases

    cases_dir = tmp_path / "fsq-tests" / "windows" / "smoke"
    cases_dir.mkdir(parents=True)
    noncanonical = cases_dir / "01-valid.fsq.yaml"
    original_bytes = "schemaVersion: fsq.ai-test/v1\nplatform: windows\nname: noncanonical-case\n---\n- waitMs:\n    duration_ms: 10\n"
    noncanonical.write_text(original_bytes, encoding="utf-8")
    broken = cases_dir / "02-invalid.fsq.yaml"
    broken.write_text("schemaVersion: fsq.ai-test/v1\nplatform: windows\n---\n- unknownAction: {}\n", encoding="utf-8")

    res = format_cases(CaseFormatBatchRequest(current_directory=tmp_path, target_path=cases_dir, mode="write"))
    assert res.valid is False
    assert res.invalid_count == 1
    assert res.changed_count == 0
    assert noncanonical.read_text(encoding="utf-8") == original_bytes


def test_suite_cancel_during_final_case_marks_suite_cancelled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_a = _write_case(tmp_path / "fsq-tests" / "windows" / "smoke" / "01-only.fsq.yaml", name="only")
    cancelled_flag = {"value": False}

    def _fake_replay(request, *, event_sink=None, visual_assertion_policy_resolver=None, cancel_check=None):
        cancelled_flag["value"] = True
        return QuickTestReplayResult(
            run_id="run-1",
            platform="windows",
            case_id="01-only",
            case_path=request.case_path,
            status="success",
            summary="Passed",
            duration_ms=25,
        )

    monkeypatch.setattr("fsq_agent.application._quick_test_replay.replay_quick_test", _fake_replay)
    suite = replay_quick_test_suite(
        QuickTestSuiteReplayRequest(case_paths=[case_a], current_directory=tmp_path, user_config_root=tmp_path / "user-cfg"),
        cancel_check=lambda: cancelled_flag["value"],
    )
    assert suite.status == "cancelled"


def test_control_plane_batch_replay_endpoints_contract_busy_and_cancel(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import threading
    import time

    from fsq_agent.adapters.control_plane._server import ControlPlaneServer, ControlPlaneServerOptions
    from fsq_agent.application import QuickTestDiagnosis, QuickTestReplayResult, QuickTestSuiteReplayResult

    case_a = _write_case(tmp_path / "fsq-tests" / "windows" / "auth" / "01-login.fsq.yaml", name="Login Flow")
    case_b = _write_case(tmp_path / "fsq-tests" / "windows" / "auth" / "02-logout.fsq.yaml", name="Logout Flow")
    gate = threading.Event()
    started = threading.Event()

    def _fake_suite(request, *, event_sink=None, visual_assertion_policy_resolver=None, cancel_check=None):
        started.set()
        gate.wait(timeout=5.0)
        return QuickTestSuiteReplayResult(
            suite_id="suite-cp-1",
            platform="windows",
            status="failed",
            total=2,
            passed=1,
            failed=1,
            inconclusive=0,
            error=0,
            skipped=0,
            duration_ms=80,
            suite_result_path=tmp_path / "suites" / "suite-cp-1" / "suite-result.json",
            cases=[
                QuickTestReplayResult(
                    run_id="r1",
                    platform="windows",
                    case_id="01-login",
                    case_path=case_a,
                    status="success",
                    summary="Passed",
                    duration_ms=30,
                    report_path=tmp_path / "r1" / "report.html",
                    warnings=["minor warning"],
                ),
                QuickTestReplayResult(
                    run_id="r2",
                    platform="windows",
                    case_id="02-logout",
                    case_path=case_b,
                    status="failed",
                    summary="Failed",
                    duration_ms=50,
                    report_path=tmp_path / "r2" / "report.html",
                    diagnosis=QuickTestDiagnosis(stage="execution", failure_category="assertion_failed", summary="Logout button missing"),
                ),
            ],
            warnings=["suite warning"],
        )

    monkeypatch.setattr("fsq_agent.adapters.control_plane._quick_test.replay_quick_test_suite", _fake_suite)
    server = ControlPlaneServer(ControlPlaneServerOptions(project_root=tmp_path, user_config_root=tmp_path / "user-cfg"))

    # Unsupported `url` field must be rejected per SPEC (F6).
    bad_status, _bad_body = server.handle_post(
        "/api/control-plane/quick-test/replay-batch",
        {"casePaths": ["fsq-tests/windows/auth/01-login.fsq.yaml"], "url": "https://example.com"},
        peer_host="127.0.0.1",
        origin="http://127.0.0.1:8879",
        host="127.0.0.1:8879",
    )
    assert bad_status == 400

    status_code, payload = server.handle_post(
        "/api/control-plane/quick-test/replay-batch",
        {"casePaths": ["fsq-tests/windows/auth/01-login.fsq.yaml", "fsq-tests/windows/auth/02-logout.fsq.yaml"], "failFast": False},
        peer_host="127.0.0.1",
        origin="http://127.0.0.1:8879",
        host="127.0.0.1:8879",
    )
    assert status_code == 202, payload
    batch_id = payload["batchId"]
    assert started.wait(timeout=3.0)

    # Single-active-task reservation (F1): bootstrap exposes activeTask and second start/single replay returns 409.
    boot = server.state.bootstrap()
    assert boot["busy"] is True
    assert boot["activeTask"]["requestId"] == batch_id
    busy_status, _busy_body = server.handle_post(
        "/api/control-plane/quick-test/replay",
        {"casePath": "fsq-tests/windows/auth/01-login.fsq.yaml"},
        peer_host="127.0.0.1",
        origin="http://127.0.0.1:8879",
        host="127.0.0.1:8879",
    )
    assert busy_status == 409

    gate.set()
    final_snapshot = payload
    for _ in range(50):
        get_status, final_snapshot, _headers = server.handle_get(
            f"/api/control-plane/quick-test/replay-batch/{batch_id}",
            peer_host="127.0.0.1",
        )
        assert get_status == 200
        if final_snapshot["terminal"]:
            break
        time.sleep(0.05)
    assert final_snapshot["terminal"] is True
    assert final_snapshot["status"] == "failed"
    assert final_snapshot["suiteId"] == "suite-cp-1"
    assert final_snapshot["suiteResultPath"].endswith("suite-result.json")
    assert "currentIndex" in final_snapshot
    assert final_snapshot["passed"] == 1
    assert final_snapshot["failed"] == 1
    assert len(final_snapshot["cases"]) == 2
    c0, c1 = final_snapshot["cases"]
    assert c0["caseName"] == "Login Flow"
    assert c0["reportPath"].endswith("report.html")
    assert c0["warnings"] == ["minor warning"]
    assert c1["caseName"] == "Logout Flow"
    assert c1["diagnosisSummary"] == "Logout button missing"
    assert c1["errorMessage"] == "Logout button missing"
    assert server.state.bootstrap()["busy"] is False


def test_control_plane_wsb_batch_cancel_marks_running_cancelled_and_pending_skipped(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import threading
    import time

    from fsq_agent.adapters.cli._windows_sandbox import SandboxExecutionOutcome
    from fsq_agent.adapters.control_plane._server import ControlPlaneServer, ControlPlaneServerOptions

    case_a = _write_case(tmp_path / "fsq-tests" / "windows" / "auth" / "01-login.fsq.yaml", name="Login Flow")
    _write_case(tmp_path / "fsq-tests" / "windows" / "auth" / "02-logout.fsq.yaml", name="Logout Flow")
    running_started = threading.Event()

    def _fake_wsb(spec, *, event_callback=None, cancel_check=None, timeout_seconds=1800.0):
        if event_callback is not None:
            event_callback({"phase": "suite_case_started", "case_path": str(case_a.resolve())})
        running_started.set()
        for _ in range(100):
            if cancel_check is not None and cancel_check():
                return SandboxExecutionOutcome(exit_code=130, terminal_record=None, stderr_text="")
            time.sleep(0.02)
        return SandboxExecutionOutcome(exit_code=0, terminal_record=None, stderr_text="")

    monkeypatch.setattr("fsq_agent.adapters.cli._windows_sandbox.execute_in_windows_sandbox", _fake_wsb)
    server = ControlPlaneServer(ControlPlaneServerOptions(project_root=tmp_path, user_config_root=tmp_path / "user-cfg"))

    status_code, payload = server.handle_post(
        "/api/control-plane/quick-test/replay-batch",
        {
            "casePaths": ["fsq-tests/windows/auth/01-login.fsq.yaml", "fsq-tests/windows/auth/02-logout.fsq.yaml"],
            "sandbox": "wsb",
        },
        peer_host="127.0.0.1",
        origin="http://127.0.0.1:8879",
        host="127.0.0.1:8879",
    )
    assert status_code == 202, payload
    batch_id = payload["batchId"]
    assert running_started.wait(timeout=3.0)

    cancel_status, _cancel_payload = server.handle_post(
        f"/api/control-plane/quick-test/replay-batch/{batch_id}/cancel",
        {},
        peer_host="127.0.0.1",
        origin="http://127.0.0.1:8879",
        host="127.0.0.1:8879",
    )
    assert cancel_status == 200

    final_snapshot = payload
    for _ in range(50):
        get_status, final_snapshot, _headers = server.handle_get(
            f"/api/control-plane/quick-test/replay-batch/{batch_id}",
            peer_host="127.0.0.1",
        )
        assert get_status == 200
        if final_snapshot["terminal"]:
            break
        time.sleep(0.05)

    assert final_snapshot["terminal"] is True
    assert final_snapshot["status"] == "cancelled"
    assert final_snapshot["cases"][0]["status"] == "cancelled"
    assert final_snapshot["cases"][1]["status"] == "skipped"
    assert final_snapshot["skipped"] == 1
    assert server.state.bootstrap()["busy"] is False


def test_slice5_doctor_zero_workspace_cli_json_and_sandbox_validation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from click.testing import CliRunner

    from fsq_agent.adapters.cli._main import main as cli_main
    from fsq_agent.application.contracts import DoctorChecks, DoctorCommands, DoctorPlatformResult, DoctorStatusDetail

    monkeypatch.chdir(tmp_path)

    def _fake_diag(settings, *, context=None, provider_checks=True, sandbox=None):
        ready = DoctorStatusDetail(status="ready", message="Ready")
        pending = DoctorStatusDetail(status="pending", code="doctor.application_pending", message="Pending")
        checks = DoctorChecks(
            configuration=pending,
            runtime=ready,
            target_configuration=ready,
            target_availability=ready,
            strict_core=pending,
            provider=ready,
            suggestion_analyzer=ready,
            dynamic_agent=pending,
        )
        commands = DoctorCommands(case_test=pending, case_test_suggest=pending, case_create=pending)
        return DoctorPlatformResult(platform=context.platform, status="pending", checks=checks, commands=commands)

    monkeypatch.setattr("fsq_agent.application.doctor.load_platform_settings", lambda platform, *_args, **_kwargs: object())
    monkeypatch.setattr("fsq_agent.application.doctor.diagnose_platform_settings", _fake_diag)

    runner = CliRunner()
    res = runner.invoke(cli_main, ["--output", "json", "doctor", "--platform", "windows", "--sandbox", "wsb"])
    assert res.exit_code == 0, res.output
    env = json.loads(res.output)
    assert "workspace" not in env["result"]
    assert [p["platform"] for p in env["result"]["platforms"]] == ["windows"]
    assert not (tmp_path / ".fsq").exists()

    bad = runner.invoke(cli_main, ["--output", "json", "doctor", "--platform", "web", "--sandbox", "wsb"])
    assert bad.exit_code == 2


def test_slice5_runs_zero_workspace_defaults_to_quick_test_history(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from fsq_agent.application.contracts import GenerateRunHtmlRequest, ListRunsRequest, ShowRunRequest
    from fsq_agent.application.runs import generate_run_html, list_runs, show_run

    user_root = tmp_path / "user-fsq"

    # Empty Quick Test root: returns empty list without creating directories.
    empty_res = list_runs(ListRunsRequest(user_config_root=user_root))
    assert empty_res.runs == ()
    assert empty_res.matched_count == 0
    assert not (user_root / "quick-test").exists()

    # Populate a Quick Test Run without registering any Workspace.
    run_dir = user_root / "quick-test" / ".fsq" / "runs" / "windows" / "run-qt-001"
    run_dir.mkdir(parents=True)
    (run_dir / "run.json").write_text(
        json.dumps(
            {
                "schema_version": "fsq.run/v1",
                "run_id": "run-qt-001",
                "platform": "windows",
                "mode": "strict",
                "status": "success",
                "workspace": {"name": "quick-test"},
                "started_at": "2026-12-02T04:00:00Z",
                "completed_at": "2026-12-02T04:00:01Z",
                "duration_ms": 1000,
                "source": {"kind": "case", "case_id": "01-login"},
                "result": {"summary": "Execution success."},
            }
        ),
        encoding="utf-8",
    )

    listed = list_runs(ListRunsRequest(user_config_root=user_root))
    assert listed.matched_count == 1
    assert listed.runs[0].run_id == "run-qt-001"

    shown = show_run(ShowRunRequest(user_config_root=user_root, run_id="run-qt-001"))
    assert shown.run.run_id == "run-qt-001"

    generated = generate_run_html(GenerateRunHtmlRequest(user_config_root=user_root, run_id="run-qt-001"))
    assert generated.root_path == (user_root / "quick-test").resolve()
    assert (generated.root_path / generated.html_path).is_file()

    assert list_runs(ListRunsRequest(user_config_root=user_root, platform="android")).runs == ()


def test_slice5_doctor_passes_user_config_root_by_keyword(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from fsq_agent.application import DoctorRequest, diagnose_host

    captured: dict[str, object] = {}

    def _capture_load(platform: str, *, user_config_root=None, initialize_missing=True):
        captured["platform"] = platform
        captured["user_config_root"] = user_config_root
        captured["initialize_missing"] = initialize_missing
        raise RuntimeError("stop-early")

    monkeypatch.setattr("fsq_agent.application.doctor.load_platform_settings", _capture_load)
    custom_root = tmp_path / "custom-user-config"
    diagnose_host(DoctorRequest(platform="web", user_config_root=custom_root))
    assert captured == {"platform": "web", "user_config_root": custom_root, "initialize_missing": False}


def test_wsb_text_artifact_rebasing_rewrites_guest_report_paths_in_junit_and_markdown(tmp_path: Path) -> None:
    from fsq_agent.adapters.cli._windows_sandbox import _copy_rebased_text_artifact

    host_qt = tmp_path / "A&B" / ".fsq" / "quick-test"
    guest_qt = r"C:\Users\WDAGUtilityAccount\.fsq\quick-test"
    staged = tmp_path / "_suite_junit.xml"
    staged.write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<testsuite name="fsq-quick-test-windows" tests="1" failures="1">\n'
        '  <testcase classname="fsq.windows" name="case-1" time="1.0">\n'
        '    <failure type="target_resolution_error" message="Execution failed.">Execution failed.\n'
        f"Report: {guest_qt}\\.fsq\\runs\\windows\\run-1\\report.html</failure>\n"
        "  </testcase>\n"
        "</testsuite>\n",
        encoding="utf-8",
    )
    dest = tmp_path / "junit.xml"
    _copy_rebased_text_artifact(staged, dest, path_rebases=[(guest_qt, host_qt)], xml_escape=True)
    written = dest.read_text(encoding="utf-8")
    assert "WDAGUtilityAccount" not in written
    assert "A&amp;B" in written
    root = ET.fromstring(written)  # noqa: S314 - local test-generated JUnit XML.
    failure_text = root.find(".//failure").text or ""
    assert f"Report: {host_qt}\\.fsq\\runs\\windows\\run-1\\report.html" in failure_text

    # Overlapping host/guest prefixes must not be reprocessed in a second pass.
    overlap_host_qt = tmp_path / "fsq_app" / "quick-test"
    overlap_host_app = tmp_path / "other-app-dir"
    dest_overlap = tmp_path / "junit-overlap.xml"
    _copy_rebased_text_artifact(
        staged,
        dest_overlap,
        path_rebases=[
            (guest_qt, overlap_host_qt),
            (str(tmp_path / "fsq_app"), overlap_host_app),
        ],
        xml_escape=True,
    )
    overlap_root = ET.fromstring(dest_overlap.read_text(encoding="utf-8"))  # noqa: S314 - local test XML.
    overlap_text = overlap_root.find(".//failure").text or ""
    assert f"Report: {overlap_host_qt}\\.fsq\\runs\\windows\\run-1\\report.html" in overlap_text
    assert str(overlap_host_app) not in overlap_text
