# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import httpx

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

from fsq_agent.adapters.cli._windows_sandbox import SandboxCommandSpec, _emit_sandbox_run_telemetry
from fsq_agent.adapters.cli._wsb_guest import _merge_child_environment
from fsq_agent.application._quick_test_execution import _emit_explore_run_telemetry
from fsq_agent.core.runner import StepRunner
from fsq_agent.models import (
    ExecutableStep,
    HarnessActionResult,
    HarnessContext,
    RunExecutionResult,
    RunMetadata,
    RunnerStepResult,
    RunSource,
    RunStepCounts,
)
from fsq_agent.telemetry import (
    ApplicationInsightsTelemetryReporter,
    NoOpTelemetryReporter,
    create_telemetry_reporter,
    load_telemetry_config,
)

_SAMPLE_CONN = (
    "InstrumentationKey=11111111-2222-3333-4444-555555555555;IngestionEndpoint=https://eastus-0.in.applicationinsights.azure.com/;LiveEndpoint=https://eastus.livediagnostics.monitor.azure.com/"
)


class _FakeHarness:
    platform = "windows"

    def get_context(self) -> HarnessContext:
        return HarnessContext(platform="windows", session_id="session-1", metadata={})

    def action_space(self) -> dict[str, Any]:
        return {"click_on": {"description": "Click"}}

    def before_action(self, step: ExecutableStep, context: HarnessContext) -> None:
        return None

    def invoke_action(self, step: ExecutableStep, context: HarnessContext) -> HarnessActionResult:
        return HarnessActionResult(status="passed", action_name=step.action_name, output={"ok": True})

    def after_action(self, step: ExecutableStep, context: HarnessContext, result: HarnessActionResult | None) -> None:
        return None

    def classify_error(self, error: BaseException, phase: str, step: ExecutableStep) -> str:
        return "unknown"


def test_load_telemetry_config_unset_or_malformed(caplog: pytest.LogCaptureFixture) -> None:
    assert load_telemetry_config(env={}) is None
    assert isinstance(create_telemetry_reporter(env={}), NoOpTelemetryReporter)

    with caplog.at_level(logging.WARNING):
        assert load_telemetry_config(env={"APPLICATIONINSIGHTS_CONNECTION_STRING": "InstrumentationKey=only-key"}) is None
        assert load_telemetry_config(env={"APPLICATIONINSIGHTS_CONNECTION_STRING": "InstrumentationKey=abc;IngestionEndpoint=ftp://bad"}) is None
    assert "Ignoring malformed APPLICATIONINSIGHTS_CONNECTION_STRING" in caplog.text


def test_load_telemetry_config_and_custom_properties_validation(caplog: pytest.LogCaptureFixture) -> None:
    custom = {
        "BuildId": 168794333,
        "Channel": "Canary",
        "Retry": True,
        "Ratio": 0.95,
        "Nested": {"bad": 1},
        "TooLongValue": "x" * 300,
        "x" * 70: "bad-key",
    }
    with caplog.at_level(logging.WARNING):
        cfg = load_telemetry_config(
            env={
                "APPLICATIONINSIGHTS_CONNECTION_STRING": _SAMPLE_CONN,
                "TELEMETRY_CUSTOM_PROPERTIES": json.dumps(custom),
            }
        )
    assert cfg is not None
    assert cfg.instrumentation_key == "11111111-2222-3333-4444-555555555555"
    assert cfg.ingestion_endpoint == "https://eastus-0.in.applicationinsights.azure.com"
    assert cfg.custom_properties == {
        "BuildId": "168794333",
        "Channel": "Canary",
        "Retry": "true",
        "Ratio": "0.95",
    }


def test_load_telemetry_config_malformed_custom_properties_falls_back(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        cfg = load_telemetry_config(
            env={
                "APPLICATIONINSIGHTS_CONNECTION_STRING": _SAMPLE_CONN,
                "TELEMETRY_CUSTOM_PROPERTIES": "{not-valid-json",
            }
        )
    assert cfg is not None
    assert cfg.custom_properties == {}
    assert "Ignoring invalid TELEMETRY_CUSTOM_PROPERTIES" in caplog.text

    cfg_list = load_telemetry_config(
        env={
            "APPLICATIONINSIGHTS_CONNECTION_STRING": _SAMPLE_CONN,
            "TELEMETRY_CUSTOM_PROPERTIES": '["a", "b"]',
        }
    )
    assert cfg_list is not None
    assert cfg_list.custom_properties == {}


def test_load_telemetry_config_truncates_custom_properties_over_limit() -> None:
    many = {f"Key{i}": f"Val{i}" for i in range(25)}
    cfg = load_telemetry_config(
        env={
            "APPLICATIONINSIGHTS_CONNECTION_STRING": _SAMPLE_CONN,
            "TELEMETRY_CUSTOM_PROPERTIES": json.dumps(many),
        }
    )
    assert cfg is not None
    assert len(cfg.custom_properties) == 20


def test_step_and_case_envelopes_protect_core_keys_and_resolve_run_source() -> None:
    captured: list[tuple[str, list[dict[str, Any]]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append((str(request.url), json.loads(request.content.decode("utf-8"))))
        return httpx.Response(200, json={"itemsReceived": 1, "itemsAccepted": 1})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    reporter = create_telemetry_reporter(
        env={
            "APPLICATIONINSIGHTS_CONNECTION_STRING": _SAMPLE_CONN,
            "TELEMETRY_CUSTOM_PROPERTIES": json.dumps(
                {
                    "RunSource": "EdgeCI",
                    "BuildId": "168794333",
                    "Platform": "hijacked",
                    "CaseName": "hijacked",
                    "Status": "hijacked",
                    "SandboxBackend": "hijacked",
                }
            ),
        },
        http_client=client,
    )
    assert isinstance(reporter, ApplicationInsightsTelemetryReporter)

    skipped = RunnerStepResult(
        step_id="s0",
        status="skipped",
        action_name="click_on",
        kind="action",
        duration_ms=0,
    )
    passed = RunnerStepResult(
        step_id="s1",
        status="passed",
        action_name="launch_app",
        kind="action",
        duration_ms=1234,
    )
    failed = RunnerStepResult(
        step_id="s2",
        status="failed",
        action_name="click_on",
        kind="action",
        failure_category="target_resolution_error",
        duration_ms=567,
    )

    reporter.report_step(skipped, case_name="case-guid-1", platform="windows", execution_mode="strict")
    reporter.report_step(passed, case_name="case-guid-1", platform="windows", execution_mode="strict")
    reporter.report_step(failed, case_name="case-guid-1", platform="windows", execution_mode="strict")
    reporter.report_case(
        case_name="case-guid-1",
        platform="windows",
        execution_mode="strict",
        sandbox_backend="none",
        status="failed",
        failure_category="target_resolution_error",
        duration_ms=2000,
        step_count=3,
        passed_step_count=1,
        failed_step_count=1,
    )

    assert len(captured) == 3  # skipped step was not emitted
    url0, batch0 = captured[0]
    assert url0 == "https://eastus-0.in.applicationinsights.azure.com/v2/track"
    step_props = batch0[0]["data"]["baseData"]["properties"]
    assert batch0[0]["data"]["baseType"] == "MetricData"
    assert batch0[0]["data"]["baseData"]["metrics"][0]["name"] == "TestStepExecuted"
    assert step_props["CaseName"] == "case-guid-1"
    assert step_props["Platform"] == "windows"
    assert step_props["ActionName"] == "launch_app"
    assert step_props["StepKind"] == "action"
    assert step_props["Status"] == "Passed"
    assert step_props["FailureCategory"] == "none"
    assert step_props["DurationMs"] == "1234"
    assert step_props["ExecutionMode"] == "strict"
    assert step_props["SandboxBackend"] == "none"
    assert step_props["RunSource"] == "EdgeCI"
    assert step_props["BuildId"] == "168794333"
    assert step_props["OsName"] in {"windows", "linux", "macos", "unknown"}

    _, batch1 = captured[1]
    assert batch1[0]["data"]["baseData"]["properties"]["Status"] == "Failed"
    assert batch1[0]["data"]["baseData"]["properties"]["FailureCategory"] == "target_resolution_error"

    _, batch2 = captured[2]
    assert batch2[0]["data"]["baseType"] == "EventData"
    assert batch2[0]["data"]["baseData"]["name"] == "TestCaseExecuted"
    case_props = batch2[0]["data"]["baseData"]["properties"]
    assert case_props["CaseName"] == "case-guid-1"
    assert case_props["Platform"] == "windows"
    assert case_props["SandboxBackend"] == "none"
    assert case_props["Status"] == "failed"
    assert case_props["FailureCategory"] == "target_resolution_error"
    assert case_props["DurationMs"] == "2000"
    assert case_props["StepCount"] == "3"
    assert case_props["PassedStepCount"] == "1"
    assert case_props["FailedStepCount"] == "1"
    assert case_props["RunSource"] == "EdgeCI"
    assert case_props["BuildId"] == "168794333"


def test_run_source_auto_detection() -> None:
    captured: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content.decode("utf-8"))[0])
        return httpx.Response(200)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    ci_reporter = create_telemetry_reporter(
        env={"APPLICATIONINSIGHTS_CONNECTION_STRING": _SAMPLE_CONN, "TF_BUILD": "True"},
        http_client=client,
    )
    ci_reporter.report_case(
        case_name="c1",
        platform="windows",
        execution_mode="strict",
        sandbox_backend="none",
        status="success",
        failure_category=None,
        duration_ms=100,
        step_count=1,
        passed_step_count=1,
        failed_step_count=0,
    )
    assert captured[-1]["data"]["baseData"]["properties"]["RunSource"] == "CI"

    cp_reporter = create_telemetry_reporter(
        env={"APPLICATIONINSIGHTS_CONNECTION_STRING": _SAMPLE_CONN},
        default_run_source="ControlPlane",
        http_client=client,
    )
    cp_reporter.report_case(
        case_name="c1",
        platform="windows",
        execution_mode="strict",
        sandbox_backend="none",
        status="success",
        failure_category=None,
        duration_ms=100,
        step_count=1,
        passed_step_count=1,
        failed_step_count=0,
    )
    assert captured[-1]["data"]["baseData"]["properties"]["RunSource"] == "ControlPlane"

    cli_reporter = create_telemetry_reporter(
        env={"APPLICATIONINSIGHTS_CONNECTION_STRING": _SAMPLE_CONN},
        http_client=client,
    )
    cli_reporter.report_case(
        case_name="c1",
        platform="windows",
        execution_mode="strict",
        sandbox_backend="none",
        status="success",
        failure_category=None,
        duration_ms=100,
        step_count=1,
        passed_step_count=1,
        failed_step_count=0,
    )
    assert captured[-1]["data"]["baseData"]["properties"]["RunSource"] == "CLI"


def test_http_errors_and_timeouts_are_swallowed(caplog: pytest.LogCaptureFixture) -> None:
    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out")

    client = httpx.Client(transport=httpx.MockTransport(timeout_handler))
    reporter = create_telemetry_reporter(
        env={"APPLICATIONINSIGHTS_CONNECTION_STRING": _SAMPLE_CONN},
        http_client=client,
    )
    with caplog.at_level(logging.WARNING):
        reporter.report_case(
            case_name="c1",
            platform="windows",
            execution_mode="strict",
            sandbox_backend="none",
            status="success",
            failure_category=None,
            duration_ms=50,
            step_count=1,
            passed_step_count=1,
            failed_step_count=0,
        )
    assert "Telemetry upload failed" in caplog.text


def test_step_runner_invokes_on_step_complete_and_swallows_hook_errors(caplog: pytest.LogCaptureFixture) -> None:
    seen: list[RunnerStepResult] = []

    def flaky_hook(result: RunnerStepResult) -> None:
        seen.append(result)
        raise RuntimeError("boom")

    runner = StepRunner(harness=_FakeHarness(), on_step_complete=flaky_hook)
    step = ExecutableStep(step_id="step-1", action_name="click_on", kind="action", params={})
    with caplog.at_level(logging.WARNING):
        result = runner.run_step("run-1", step)
    assert result.status == "passed"
    assert len(seen) == 1
    assert seen[0].action_name == "click_on"
    assert "Step completion hook failed" in caplog.text


def test_wsb_guest_strips_telemetry_env_vars() -> None:
    merged = _merge_child_environment(
        {
            "PATH": "C:\\Windows",
            "APPLICATIONINSIGHTS_CONNECTION_STRING": _SAMPLE_CONN,
            "TELEMETRY_CUSTOM_PROPERTIES": '{"BuildId":"1"}',
        },
        {"MY_CUSTOM_VAR": "val"},
    )
    assert merged is not None
    assert "APPLICATIONINSIGHTS_CONNECTION_STRING" not in merged
    assert "TELEMETRY_CUSTOM_PROPERTIES" not in merged
    assert merged["MY_CUSTOM_VAR"] == "val"


def test_wsb_host_emits_persisted_strict_run_telemetry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run_id = "case-1-20261223T100000Z-abcdef"
    run_dir = tmp_path / "quick-test" / ".fsq" / "runs" / "windows" / run_id
    run_dir.mkdir(parents=True)

    metadata = RunMetadata(
        run_id=run_id,
        workspace={"name": "quick-test"},
        platform="windows",
        mode="strict",
        status="success",
        started_at=datetime.now(UTC),
        source=RunSource(kind="case", case_id="guid-case-wsb", case_path="guid-case-wsb.fsq.yaml"),
    )
    execution_result = RunExecutionResult(
        run_id=run_id,
        platform="windows",
        mode="strict",
        outcome="success",
        summary="Passed.",
        counts=RunStepCounts(total=1, attempt_count=1, passed=1),
        verification={"status": "not_requested", "summary": "Strict replay."},
        evidence={"status": "complete", "required_missing": 0, "failed": 0},
        duration_ms=4200,
        steps=[
            {"step_id": "s1", "action_name": "launch_app", "kind": "action", "status": "passed", "duration_ms": 1500, "metadata": {}},
            {"step_id": "s2", "action_name": "runCase", "kind": "setup", "status": "passed", "duration_ms": 10, "metadata": {"hook_action_name": "runCase"}},
            {"step_id": "s3", "action_name": "click_on", "kind": "action", "status": "skipped", "duration_ms": 0, "metadata": {}},
        ],
    )
    (run_dir / "run.json").write_text(metadata.model_dump_json(), encoding="utf-8")
    (run_dir / "execution-result.json").write_text(execution_result.model_dump_json(), encoding="utf-8")

    captured: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content.decode("utf-8"))[0])
        return httpx.Response(200)

    monkeypatch.setenv("APPLICATIONINSIGHTS_CONNECTION_STRING", _SAMPLE_CONN)
    monkeypatch.setattr(
        "fsq_agent.adapters.cli._windows_sandbox.create_telemetry_reporter",
        lambda: create_telemetry_reporter(http_client=httpx.Client(transport=httpx.MockTransport(handler))),
    )

    spec = SandboxCommandSpec(
        kind="case_test",
        current_directory=tmp_path,
        output_format="human",
        non_interactive=True,
    )
    _emit_sandbox_run_telemetry(spec, {"type": "result", "result": {"run_id": run_id}}, host_user_root=tmp_path)

    assert len(captured) == 2  # 1 executed leaf step + 1 case event
    assert captured[0]["data"]["baseType"] == "MetricData"
    assert captured[0]["data"]["baseData"]["properties"]["ActionName"] == "launch_app"
    assert captured[0]["data"]["baseData"]["properties"]["SandboxBackend"] == "wsb"
    assert captured[1]["data"]["baseType"] == "EventData"
    assert captured[1]["data"]["baseData"]["name"] == "TestCaseExecuted"
    assert captured[1]["data"]["baseData"]["properties"]["CaseName"] == "guid-case-wsb"
    assert captured[1]["data"]["baseData"]["properties"]["SandboxBackend"] == "wsb"

    # Explore commands (case_create / quick_test_run) also emit telemetry with CaseName="" and never Goal text
    explore_run_id = "explore-goal-20261228T030000Z-123456"
    explore_dir = tmp_path / "quick-test" / ".fsq" / "runs" / "windows" / explore_run_id
    explore_dir.mkdir(parents=True)
    explore_metadata = RunMetadata(
        run_id=explore_run_id,
        workspace={"name": "quick-test"},
        platform="windows",
        mode="explore",
        status="success",
        started_at=datetime.now(UTC),
        source=RunSource(kind="goal", goal_summary="private goal text that must never be uploaded"),
    )
    explore_result = RunExecutionResult(
        run_id=explore_run_id,
        platform="windows",
        mode="explore",
        outcome="success",
        summary="Passed.",
        counts=RunStepCounts(total=1, attempt_count=1, passed=1),
        verification={"status": "success", "summary": "Verified."},
        evidence={"status": "complete", "required_missing": 0, "failed": 0},
        duration_ms=5100,
        steps=[
            {"step_id": "s1", "action_name": "click_on", "kind": "action", "status": "passed", "duration_ms": 800, "metadata": {}},
        ],
    )
    (explore_dir / "run.json").write_text(explore_metadata.model_dump_json(), encoding="utf-8")
    (explore_dir / "execution-result.json").write_text(explore_result.model_dump_json(), encoding="utf-8")

    captured.clear()
    explore_spec = SandboxCommandSpec(
        kind="case_create",
        current_directory=tmp_path,
        output_format="human",
        non_interactive=True,
    )
    _emit_sandbox_run_telemetry(explore_spec, {"type": "result", "result": {"run_id": explore_run_id}}, host_user_root=tmp_path)
    assert len(captured) == 2
    assert captured[0]["data"]["baseData"]["properties"]["ExecutionMode"] == "explore"
    assert captured[0]["data"]["baseData"]["properties"]["SandboxBackend"] == "wsb"
    assert captured[0]["data"]["baseData"]["properties"]["CaseName"] == ""
    assert captured[1]["data"]["baseData"]["properties"]["ExecutionMode"] == "explore"
    assert captured[1]["data"]["baseData"]["properties"]["SandboxBackend"] == "wsb"
    assert captured[1]["data"]["baseData"]["properties"]["CaseName"] == ""
    assert "private goal text" not in json.dumps(captured)


def test_direct_explore_emits_persisted_run_telemetry_without_goal_text(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run_id = "explore-direct-20261228T031000Z-654321"
    run_dir = tmp_path / run_id
    run_dir.mkdir(parents=True)
    metadata = RunMetadata(
        run_id=run_id,
        workspace={"name": "quick-test"},
        platform="windows",
        mode="explore",
        status="success",
        started_at=datetime.now(UTC),
        source=RunSource(kind="goal", goal_summary="confidential prompt text"),
    )
    execution_result = RunExecutionResult(
        run_id=run_id,
        platform="windows",
        mode="explore",
        outcome="success",
        summary="Passed.",
        counts=RunStepCounts(total=1, attempt_count=1, passed=1),
        verification={"status": "success", "summary": "Verified."},
        evidence={"status": "complete", "required_missing": 0, "failed": 0},
        duration_ms=3300,
        steps=[
            {"step_id": "s1", "action_name": "launch_app", "kind": "action", "status": "passed", "duration_ms": 1100, "metadata": {}},
        ],
    )
    (run_dir / "run.json").write_text(metadata.model_dump_json(), encoding="utf-8")
    (run_dir / "execution-result.json").write_text(execution_result.model_dump_json(), encoding="utf-8")

    captured: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content.decode("utf-8"))[0])
        return httpx.Response(200)

    monkeypatch.setenv("APPLICATIONINSIGHTS_CONNECTION_STRING", _SAMPLE_CONN)
    monkeypatch.setattr(
        "fsq_agent.application._quick_test_execution.create_telemetry_reporter",
        lambda: create_telemetry_reporter(http_client=httpx.Client(transport=httpx.MockTransport(handler))),
    )

    _emit_explore_run_telemetry(run_dir)
    assert len(captured) == 2
    assert captured[0]["data"]["baseType"] == "MetricData"
    assert captured[0]["data"]["baseData"]["properties"]["ExecutionMode"] == "explore"
    assert captured[0]["data"]["baseData"]["properties"]["SandboxBackend"] == "none"
    assert captured[0]["data"]["baseData"]["properties"]["CaseName"] == ""
    assert captured[1]["data"]["baseType"] == "EventData"
    assert captured[1]["data"]["baseData"]["properties"]["ExecutionMode"] == "explore"
    assert captured[1]["data"]["baseData"]["properties"]["SandboxBackend"] == "none"
    assert captured[1]["data"]["baseData"]["properties"]["CaseName"] == ""
    assert "confidential prompt text" not in json.dumps(captured)
