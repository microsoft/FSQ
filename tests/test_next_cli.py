# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import ast
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from fsq_agent.application import (
    ApplicationError,
    ApplicationErrorCategory,
    ApplicationErrorCode,
    CodingAgentInstallFileResult,
    CodingAgentInstallResult,
    DoctorChecks,
    DoctorCommands,
    DoctorPlatformResult,
    DoctorPrerequisite,
    DoctorResult,
    DoctorStatusDetail,
    ListRunsResult,
    ReadRunLogsResult,
    RunLogEvent,
    RunSummary,
)
from fsq_agent.cli import main
from fsq_agent.models import RunEvent


def test_public_command_tree() -> None:
    result = CliRunner().invoke(main, ["--help"])
    assert result.exit_code == 0
    for command in ("init", "doctor", "case", "ui", "providers", "runs"):
        assert command in result.output
    for removed in ("environments", "run", "report", "playground", "control-plane"):
        assert f"  {removed} " not in result.output


def test_main_does_not_directly_import_agent_or_coding_agent_runtime() -> None:
    source = Path("fsq_agent/adapters/cli/_main.py").read_text(encoding="utf-8")
    imports = [node for node in ast.walk(ast.parse(source)) if isinstance(node, ast.ImportFrom)]
    modules = {node.module for node in imports}
    assert "fsq_agent.agent" not in modules
    assert "fsq_agent.adapters.coding_agent" not in modules


@pytest.mark.parametrize("output", ["human", "json", "jsonl"])
def test_environments_command_is_rejected(output: str) -> None:
    result = CliRunner().invoke(main, ["--output", output, "environments"])

    assert result.exit_code == 2
    if output == "human":
        assert "No such command 'environments'" in result.output
    else:
        payload = json.loads(result.output)
        assert payload["type"] == "error"
        assert payload["error"]["category"] == "request_validation"


def _doctor_result(*, status: str = "partial", warnings: tuple[str, ...] = ()) -> DoctorResult:
    ready = DoctorStatusDetail(status="ready", message="ready")
    unavailable = DoctorStatusDetail(status="unavailable", code="provider.unavailable", message="Provider unavailable.", action="Configure Provider.")
    checks = DoctorChecks(
        configuration=ready,
        runtime=ready,
        target_configuration=ready,
        target_availability=ready,
        strict_core=ready,
        provider=unavailable,
        suggestion_analyzer=unavailable,
        dynamic_agent=unavailable,
    )
    commands = DoctorCommands(case_test=ready, case_test_suggest=unavailable, case_create=unavailable)
    return DoctorResult(
        status=status,
        platforms=[
            DoctorPlatformResult(
                platform="web",
                status=status,
                prerequisites=[DoctorPrerequisite(identifier="appium_connect_runtime", status="unavailable", message="Managed runtime unavailable.", action="Initialize managed runtime.")],
                checks=checks,
                commands=commands,
            )
        ],
        actions=["Configure Provider."],
        warnings=warnings,
    )


@pytest.mark.parametrize("output", ["json", "jsonl"])
def test_doctor_machine_output_is_one_terminal_record(monkeypatch, output: str) -> None:
    monkeypatch.setattr("fsq_agent.adapters.cli._main.diagnose_host", lambda _request: _doctor_result())
    result = CliRunner().invoke(main, ["--output", output, "doctor"])

    assert result.exit_code == 0
    records = result.output.splitlines()
    assert len(records) == 1
    payload = json.loads(records[0])
    assert payload["type"] == "result"
    assert payload["status"] == "partial"
    assert payload["result"]["platforms"][0]["commands"]["case_test"]["status"] == "ready"


def test_doctor_human_output_shows_command_matrix_and_actions(monkeypatch) -> None:
    monkeypatch.setattr("fsq_agent.adapters.cli._main.diagnose_host", lambda _request: _doctor_result())
    result = CliRunner().invoke(main, ["doctor"])

    assert result.exit_code == 0
    assert "Workspace:" not in result.output
    assert "Prerequisites" in result.output
    assert "Managed Appium runtime" in result.output
    assert "fsq case test --suggest" in result.output
    assert "Provider unavailable." in result.output
    assert "Action: Configure Provider." in result.output
    assert "Actions" in result.output


def test_doctor_unavailable_result_exits_four(monkeypatch) -> None:
    monkeypatch.setattr("fsq_agent.adapters.cli._main.diagnose_host", lambda _request: _doctor_result(status="unavailable"))
    result = CliRunner().invoke(main, ["--output", "json", "doctor"])

    assert result.exit_code == 4
    assert json.loads(result.output)["status"] == "unavailable"


def test_doctor_renders_path_shadowing_warnings_in_human_and_json_output(monkeypatch) -> None:
    warning = "Multiple 'fsq' executables found on PATH (shadowing detected): active=C:\\uv\\fsq.exe; shadowed=C:\\pip\\fsq.exe."
    monkeypatch.setattr("fsq_agent.adapters.cli._main.diagnose_host", lambda _request: _doctor_result(status="ready", warnings=(warning,)))

    human_res = CliRunner().invoke(main, ["doctor"])
    assert human_res.exit_code == 0, human_res.output
    assert "Warnings" in human_res.output
    assert warning in human_res.output

    json_res = CliRunner().invoke(main, ["--output", "json", "doctor"])
    assert json_res.exit_code == 0, json_res.output
    payload = json.loads(json_res.output)
    assert payload["warnings"] == [warning]
    assert payload["result"]["warnings"] == [warning]


def test_case_test_exposes_suggest_option() -> None:
    result = CliRunner().invoke(main, ["case", "test", "--help"])
    assert result.exit_code == 0
    assert "--suggest" in result.output


def test_providers_list_is_not_public() -> None:
    result = CliRunner().invoke(main, ["providers", "list"])
    assert result.exit_code == 2
    assert "No such command" in result.output


def _run_result(**payload):
    return SimpleNamespace(status=payload["status"], model_dump=lambda **_: payload)


def test_case_create_json_maps_application_result(tmp_path: Path, monkeypatch) -> None:
    async def fake_create(_request, *, event_sink=None, agent_factory=None, check_cancelled=None):
        assert event_sink is not None
        event_sink(RunEvent(run_id="run-1", task_id="task-1", type="run_started", title="Started", sequence=1, timestamp=datetime(2026, 1, 1, tzinfo=UTC)).model_dump(mode="json"))
        sys.stdout.flush()
        assert sys.stdout.buffer.getvalue() == b""
        return _run_result(run_id="run-1", task_id="task-1", status="success", summary="passed", report_path=tmp_path / "report.md", candidate_case_path=tmp_path / "recorded.fsq.yaml")

    monkeypatch.setattr("fsq_agent.adapters.cli._main.run_quick_test", fake_create)
    runner = CliRunner()
    with runner.isolated_filesystem(temp_dir=tmp_path):
        result = runner.invoke(main, ["--output", "json", "case", "create", "--platform", "web", "--goal", "Verify search"])
    assert result.exit_code == 0
    assert json.loads(result.output)["result"]["candidate_case_path"].endswith("recorded.fsq.yaml")


@pytest.mark.parametrize("platform", ["android", "web", "windows", "macos"])
def test_case_create_maps_each_platform_and_current_directory(tmp_path: Path, monkeypatch, platform: str) -> None:
    captured = {}

    async def fake_create(request, *, event_sink=None, agent_factory=None, check_cancelled=None):
        captured["request"] = request
        return _run_result(run_id="run-1", task_id="task-1", status="success", summary="passed", report_path=tmp_path / "report.md")

    monkeypatch.setattr("fsq_agent.adapters.cli._main.run_quick_test", fake_create)
    with CliRunner().isolated_filesystem(temp_dir=tmp_path):
        result = CliRunner().invoke(main, ["case", "create", "--platform", platform, "--goal", "Verify search"])
        expected_directory = Path.cwd()

    assert result.exit_code == 0
    assert captured["request"].platform == platform
    assert captured["request"].goal == "Verify search"
    assert captured["request"].project_directory == expected_directory


@pytest.mark.parametrize("arguments", [["--goal", "Verify search"], ["--platform", "web"]])
def test_case_create_requires_platform_and_goal(arguments: list[str]) -> None:
    result = CliRunner().invoke(main, ["--output", "json", "case", "create", *arguments])
    assert result.exit_code == 2
    payload = json.loads(result.output)
    assert payload["type"] == "error"
    assert payload["operation"] == "case.create"


def test_case_create_jsonl_emits_events_then_one_terminal_result(tmp_path: Path, monkeypatch) -> None:
    async def fake_create(_request, *, event_sink=None, agent_factory=None, check_cancelled=None):
        assert event_sink is not None
        event_sink(RunEvent(run_id="run-1", task_id="task-1", type="run_started", title="Started", sequence=1, timestamp=datetime(2026, 1, 1, tzinfo=UTC)).model_dump(mode="json"))
        sys.stdout.flush()
        first_records = [json.loads(line) for line in sys.stdout.buffer.getvalue().decode().splitlines()]
        assert [(record["type"], record["event"]["sequence"]) for record in first_records] == [("event", 1)]
        event_sink(RunEvent(run_id="run-1", task_id="task-1", type="run_completed", title="Completed", sequence=2, timestamp=datetime(2026, 1, 1, tzinfo=UTC)).model_dump(mode="json"))
        sys.stdout.flush()
        second_records = [json.loads(line) for line in sys.stdout.buffer.getvalue().decode().splitlines()]
        assert [(record["type"], record["event"]["sequence"]) for record in second_records] == [("event", 1), ("event", 2)]
        return _run_result(run_id="run-1", task_id="task-1", status="success", summary="passed", report_path=tmp_path / "report.md")

    monkeypatch.setattr("fsq_agent.adapters.cli._main.run_quick_test", fake_create)
    result = CliRunner().invoke(main, ["--output", "jsonl", "case", "create", "--platform", "web", "--goal", "Verify search"])
    records = [json.loads(line) for line in result.output.splitlines()]

    assert result.exit_code == 0
    assert [record["type"] for record in records] == ["event", "event", "result"]
    assert all(record["operation"] == "case.create" for record in records)
    assert records[-1]["result"]["run_id"] == "run-1"


def test_case_create_jsonl_emits_event_then_application_error(monkeypatch) -> None:
    async def fail(_request, *, event_sink=None, agent_factory=None, check_cancelled=None):
        assert event_sink is not None
        event_sink(RunEvent(run_id="run-1", task_id="task-1", type="run_started", title="Started", sequence=1, timestamp=datetime(2026, 1, 1, tzinfo=UTC)).model_dump(mode="json"))
        sys.stdout.flush()
        records = [json.loads(line) for line in sys.stdout.buffer.getvalue().decode().splitlines()]
        assert [record["type"] for record in records] == ["event"]
        raise ApplicationError(
            code=ApplicationErrorCode.PROVIDER_UNAVAILABLE,
            category=ApplicationErrorCategory.UNAVAILABLE,
            message="Provider unavailable.",
        )

    monkeypatch.setattr("fsq_agent.adapters.cli._main.run_quick_test", fail)
    result = CliRunner().invoke(main, ["--output", "jsonl", "case", "create", "--platform", "web", "--goal", "Verify search"])
    records = [json.loads(line) for line in result.output.splitlines()]

    assert result.exit_code == 4
    assert [record["type"] for record in records] == ["event", "error"]
    assert all(record["operation"] == "case.create" for record in records)


def test_case_create_jsonl_stdout_write_failure_is_safe(monkeypatch) -> None:
    async def fail_on_event_write(_request, *, event_sink=None, agent_factory=None, check_cancelled=None):
        assert event_sink is not None
        stdout_buffer = sys.stdout.buffer
        original_write = stdout_buffer.write
        failed = False

        def write(value):
            nonlocal failed
            if not failed:
                failed = True
                raise OSError("secret transport detail")
            return original_write(value)

        monkeypatch.setattr(stdout_buffer, "write", write)
        event_sink(RunEvent(run_id="run-1", task_id="task-1", type="run_started", title="Started", sequence=1, timestamp=datetime(2026, 1, 1, tzinfo=UTC)).model_dump(mode="json"))
        pytest.fail("event write failure must stop case creation")

    monkeypatch.setattr("fsq_agent.adapters.cli._main.run_quick_test", fail_on_event_write)
    result = CliRunner().invoke(main, ["--output", "jsonl", "case", "create", "--platform", "web", "--goal", "Verify search"])

    assert result.exit_code == 5
    assert "secret transport detail" not in result.output
    records = [json.loads(line) for line in result.output.splitlines()]
    assert [record["type"] for record in records] == ["error"]
    assert records[0]["operation"] == "case.create"


@pytest.mark.parametrize("transport_error", [BrokenPipeError, OSError])
def test_case_create_jsonl_persistent_stdout_failure_exits_internal_without_retry(monkeypatch, transport_error: type[OSError]) -> None:
    calls = 0
    continued_after_failure = False

    async def fail_on_every_write(_request, *, event_sink=None, agent_factory=None, check_cancelled=None):
        nonlocal calls, continued_after_failure
        calls += 1
        assert event_sink is not None
        stdout_buffer = sys.stdout.buffer

        def write(_value):
            raise transport_error("secret persistent transport detail")

        monkeypatch.setattr(stdout_buffer, "write", write)
        event_sink(RunEvent(run_id="run-1", task_id="task-1", type="run_started", title="Started", sequence=1, timestamp=datetime(2026, 1, 1, tzinfo=UTC)).model_dump(mode="json"))
        continued_after_failure = True
        return _run_result(run_id="run-1", task_id="task-1", status="success", summary="passed", report_path=Path("report.md"))

    monkeypatch.setattr("fsq_agent.adapters.cli._main.run_quick_test", fail_on_every_write)
    result = CliRunner().invoke(main, ["--output", "jsonl", "case", "create", "--platform", "web", "--goal", "Verify search"])

    assert result.exit_code == 5
    assert calls == 1
    assert continued_after_failure is False
    assert result.output == ""
    assert "success" not in result.output
    assert "secret persistent transport detail" not in result.output


def test_case_create_failed_result_uses_exit_one(tmp_path: Path, monkeypatch) -> None:
    async def fake_create(_request, *, event_sink=None, agent_factory=None, check_cancelled=None):
        return _run_result(run_id="run-1", task_id="task-1", status="failed", summary="failed", report_path=tmp_path / "report.md")

    monkeypatch.setattr("fsq_agent.adapters.cli._main.run_quick_test", fake_create)
    result = CliRunner().invoke(main, ["--output", "json", "case", "create", "--platform", "web", "--goal", "Verify search"])
    assert result.exit_code == 1
    assert json.loads(result.output)["result"]["status"] == "failed"


@pytest.mark.parametrize(
    ("category", "expected_exit"),
    [
        (ApplicationErrorCategory.REQUEST_VALIDATION, 2),
        (ApplicationErrorCategory.CONFIGURATION, 3),
        (ApplicationErrorCategory.UNAVAILABLE, 4),
        (ApplicationErrorCategory.INTERNAL, 5),
    ],
)
def test_case_create_maps_application_error_categories(monkeypatch, category: ApplicationErrorCategory, expected_exit: int) -> None:
    async def fail(_request, *, event_sink=None, agent_factory=None, check_cancelled=None):
        raise ApplicationError(code=ApplicationErrorCode.INTERNAL_ERROR, category=category, message="safe failure")

    monkeypatch.setattr("fsq_agent.adapters.cli._main.run_quick_test", fail)
    result = CliRunner().invoke(main, ["--output", "json", "case", "create", "--platform", "web", "--goal", "Verify search"])
    assert result.exit_code == expected_exit
    assert json.loads(result.output)["type"] == "error"


def test_case_create_unexpected_error_is_safe(monkeypatch) -> None:
    async def fail(_request, *, event_sink=None, agent_factory=None, check_cancelled=None):
        raise RuntimeError("secret backend detail")

    monkeypatch.setattr("fsq_agent.adapters.cli._main.run_quick_test", fail)
    result = CliRunner().invoke(main, ["--output", "json", "case", "create", "--platform", "web", "--goal", "Verify search"])
    assert result.exit_code == 5
    assert "RuntimeError" in result.output
    assert "secret backend detail" not in result.output


@pytest.fixture
def case_file(tmp_path: Path, monkeypatch) -> Path:
    source = tmp_path / "search.fsq.yaml"
    source.write_bytes(b"case fixture")
    monkeypatch.setattr(
        "fsq_agent.adapters.cli._main.discover_quick_test_suite_cases",
        lambda *, platform=None, **_: (platform or "web", [SimpleNamespace(case_path=source)]),
    )
    return source


def _suite_result(request, **case):
    status = case["status"]
    warnings = case.get("warnings", [])
    return _run_result(
        suite_id="suite-1",
        status=status,
        passed=int(status == "success"),
        total=1,
        cases=[{**case, "case_path": str(request.case_paths[0]), "report_path": str(case["report_path"])}],
        warnings=warnings,
    )


def test_case_test_failure_uses_exit_one_and_jsonl_terminal_record(tmp_path: Path, monkeypatch, case_file: Path) -> None:
    monkeypatch.setattr(
        "fsq_agent.adapters.cli._main.replay_quick_test_suite", lambda request, **_: _suite_result(request, run_id="run-1", status="failed", summary="failed", report_path=tmp_path / "core-report.md")
    )
    runner = CliRunner()
    with runner.isolated_filesystem(temp_dir=tmp_path):
        result = runner.invoke(main, ["--output", "jsonl", "case", "test", "--platform", "web", str(case_file)])
    assert result.exit_code == 1
    terminal = json.loads(result.output)
    assert terminal["type"] == "result"
    assert terminal["result"]["status"] == "failed"


@pytest.mark.parametrize("platform", ["android", "web", "windows", "macos"])
@pytest.mark.parametrize("suggest", [False, True])
def test_case_test_maps_platform_path_suggest_and_current_directory(tmp_path: Path, monkeypatch, platform: str, suggest: bool, case_file: Path) -> None:
    captured = {}

    def fake_test(request, **_):
        captured["request"] = request
        return _suite_result(request, run_id="run-1", status="success", summary="passed", report_path=tmp_path / "report.md")

    monkeypatch.setattr("fsq_agent.adapters.cli._main.replay_quick_test_suite", fake_test)
    arguments = ["case", "test", "--platform", platform, str(case_file)]
    if suggest:
        arguments.append("--suggest")
    with CliRunner().isolated_filesystem(temp_dir=tmp_path):
        result = CliRunner().invoke(main, arguments)
        expected_directory = Path.cwd()

    assert result.exit_code == 0
    assert captured["request"].platform == platform
    assert captured["request"].case_paths == [case_file]
    assert captured["request"].suggest is suggest
    assert captured["request"].current_directory == expected_directory


def test_case_test_requires_case_path() -> None:
    result = CliRunner().invoke(main, ["--output", "json", "case", "test", "--platform", "web"])
    assert result.exit_code == 2
    payload = json.loads(result.output)
    assert payload["type"] == "error"
    assert payload["operation"] == "case.test"


@pytest.mark.parametrize("multiple", [False, True])
def test_case_suggest_rejects_directory_or_multiple_explicit_files(monkeypatch, case_file: Path, multiple: bool) -> None:
    monkeypatch.setattr("fsq_agent.adapters.cli._main.replay_quick_test_suite", lambda *a, **k: pytest.fail("suggest usage must fail before execution"))
    paths = [str(case_file), str(case_file)] if multiple else [str(case_file.parent)]
    result = CliRunner().invoke(main, ["--output", "json", "case", "test", *paths, "--suggest"])
    assert result.exit_code == 2, result.output
    error = json.loads(result.output)
    assert error["operation"] == "case.test"
    assert "exactly one explicit Case file" in error["error"]["message"]


def test_case_test_applies_suite_flags_before_submission(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)

    def write_case(filename, *, platform, tag):
        path = tmp_path / filename
        path.write_text(f"schemaVersion: fsq.ai-test/v1\nname: Fixture\nplatform: {platform}\ntags: [{tag}]\n---\n- waitMs:\n    duration_ms: 10\n", encoding="utf-8")
        return path

    selected = write_case("settings-smoke.fsq.yaml", platform="windows", tag="smoke")
    write_case("settings-slow.fsq.yaml", platform="windows", tag="slow")
    write_case("other-smoke.fsq.yaml", platform="windows", tag="smoke")
    write_case("settings-web.fsq.yaml", platform="web", tag="smoke")
    requests = []

    def replay(request, **_):
        requests.append(request)
        return _suite_result(request, run_id="run-1", status="success", report_path=tmp_path / "report.md")

    monkeypatch.setattr("fsq_agent.adapters.cli._main.replay_quick_test_suite", replay)
    result = CliRunner().invoke(
        main,
        [
            "--output",
            "json",
            "case",
            "test",
            str(tmp_path),
            "--tag",
            "smoke",
            "--filter",
            "settings-*",
            "--fail-fast",
            "--spec",
            "-",
            "--junit-xml",
            "ci/results.xml",
            "--markdown-summary",
            "ci/summary.md",
        ],
        input='{"platform": "windows"}',
    )
    assert result.exit_code == 0, result.output
    [request] = requests
    assert request.case_paths == [selected]
    assert request.fail_fast is True
    assert request.junit_xml_path == Path("ci/results.xml")
    assert request.markdown_summary_path == Path("ci/summary.md")


def test_case_test_json_exposes_run_local_artifacts_and_warning(tmp_path: Path, monkeypatch, case_file: Path) -> None:
    monkeypatch.setattr(
        "fsq_agent.adapters.cli._main.replay_quick_test_suite",
        lambda request, **_: _suite_result(
            request,
            run_id="run-1",
            status="success",
            summary="passed",
            report_path=tmp_path / "report.md",
            evidence_manifest_path=tmp_path / "evidence.json",
            suggestion_path=tmp_path / "case-suggestions.json",
            candidate_case_path=tmp_path / "candidate.fsq.yaml",
            warnings=["case.suffix_deprecated: rename this Case to *.fsq.yaml"],
        ),
    )
    result = CliRunner().invoke(main, ["--output", "json", "case", "test", "--platform", "web", str(case_file), "--suggest"])
    payload = json.loads(result.output)

    assert result.exit_code == 0
    assert payload["warnings"] == ["case.suffix_deprecated: rename this Case to *.fsq.yaml"]
    assert payload["result"]["cases"][0]["suggestion_path"].endswith("case-suggestions.json")
    assert payload["result"]["cases"][0]["candidate_case_path"].endswith("candidate.fsq.yaml")


def test_case_test_human_suggest_reports_artifacts_and_source_immutability(tmp_path: Path, monkeypatch, case_file: Path) -> None:
    monkeypatch.setattr(
        "fsq_agent.adapters.cli._main.replay_quick_test_suite",
        lambda request, **_: _suite_result(
            request,
            run_id="run-1",
            status="success",
            summary="passed",
            report_path=tmp_path / "report.md",
            suggestion_path=tmp_path / "case-suggestions.json",
            candidate_case_path=tmp_path / "candidate.fsq.yaml",
        ),
    )
    result = CliRunner().invoke(main, ["case", "test", "--platform", "web", str(case_file), "--suggest"])

    assert result.exit_code == 0
    assert f"Suggestions: {tmp_path / 'case-suggestions.json'}" in result.output
    assert f"Candidate Case: {tmp_path / 'candidate.fsq.yaml'}" in result.output
    assert case_file.read_bytes() == b"case fixture"


@pytest.mark.parametrize(
    ("category", "expected_exit"),
    [
        (ApplicationErrorCategory.REQUEST_VALIDATION, 2),
        (ApplicationErrorCategory.CONFIGURATION, 3),
        (ApplicationErrorCategory.UNAVAILABLE, 4),
        (ApplicationErrorCategory.INTERNAL, 5),
    ],
)
def test_case_test_maps_application_error_categories(monkeypatch, case_file: Path, category: ApplicationErrorCategory, expected_exit: int) -> None:
    def fail(_request, **_):
        raise ApplicationError(code=ApplicationErrorCode.INTERNAL_ERROR, category=category, message="safe failure")

    monkeypatch.setattr("fsq_agent.adapters.cli._main.replay_quick_test_suite", fail)
    result = CliRunner().invoke(main, ["--output", "json", "case", "test", "--platform", "web", str(case_file)])
    assert result.exit_code == expected_exit
    assert json.loads(result.output)["type"] == "error"


def test_case_test_unexpected_error_is_safe(monkeypatch, case_file: Path) -> None:
    def fail(_request, **_):
        raise RuntimeError("secret backend detail")

    monkeypatch.setattr("fsq_agent.adapters.cli._main.replay_quick_test_suite", fail)
    result = CliRunner().invoke(main, ["--output", "json", "case", "test", "--platform", "web", str(case_file)])
    assert result.exit_code == 5
    assert "RuntimeError" in result.output
    assert "secret backend detail" not in result.output


def test_legacy_commands_are_rejected_as_usage_errors() -> None:
    for command in ("run", "replay", "report", "playground", "control-plane"):
        result = CliRunner().invoke(main, [command])
        assert result.exit_code == 2
        assert "No such command" in result.output


def test_non_interactive_provider_configuration_is_rejected(tmp_path: Path) -> None:
    runner = CliRunner()
    with runner.isolated_filesystem(temp_dir=tmp_path):
        result = runner.invoke(main, ["--non-interactive", "providers", "configure", "github_copilot"])
    assert result.exit_code == 2
    assert "Human interactive mode" in result.output


def test_ui_starts_control_plane_from_non_workspace_directory(tmp_path: Path, monkeypatch) -> None:
    captured = {}
    monkeypatch.setattr("fsq_agent.adapters.cli._main.run_control_plane", lambda options: captured.update(options=options))

    runner = CliRunner()
    with runner.isolated_filesystem(temp_dir=tmp_path):
        assert not (Path.cwd() / ".fsq").exists()
        result = runner.invoke(main, ["ui", "--host", "127.0.0.2", "--port", "9000", "--no-open-browser"])
    assert result.exit_code == 0
    options = captured["options"]
    assert options.host == "127.0.0.2"
    assert options.port == 9000
    assert options.open_browser is False


def test_internal_error_human_output_exposes_only_safe_exception_type(monkeypatch) -> None:
    def fail() -> None:
        raise RuntimeError("secret backend detail")

    monkeypatch.setattr("fsq_agent.adapters.cli._main.provider_status", fail)
    result = CliRunner().invoke(main, ["providers", "status"])
    assert result.exit_code == 5
    assert "Diagnostic: RuntimeError" in result.output
    assert "secret backend detail" not in result.output
    assert "Traceback" not in result.output


def test_internal_error_machine_output_contains_only_safe_exception_type(monkeypatch) -> None:
    def fail() -> None:
        raise RuntimeError("secret backend detail")

    monkeypatch.setattr("fsq_agent.adapters.cli._main.provider_status", fail)
    for output in ("json", "jsonl"):
        result = CliRunner().invoke(main, ["--output", output, "providers", "status"])
        assert result.exit_code == 5
        payload = json.loads(result.output)
        assert payload["error"]["details"] == {"exception_type": "RuntimeError"}
        assert "secret backend detail" not in result.output
        assert "Traceback" not in result.output


def test_runs_logs_jsonl_emits_one_record_per_event(tmp_path: Path, monkeypatch) -> None:
    runner = CliRunner()
    with runner.isolated_filesystem(temp_dir=tmp_path):
        monkeypatch.setattr(
            "fsq_agent.adapters.cli._main.read_run_logs",
            lambda _request: ReadRunLogsResult(
                run_id="run-1",
                platform="web",
                filters={},
                matched_count=2,
                returned_count=2,
                truncated=False,
                events=(RunLogEvent(sequence=1, label="started"), RunLogEvent(sequence=2, label="completed")),
            ),
        )
        result = runner.invoke(main, ["--output", "jsonl", "runs", "logs", "run-1"])
    assert result.exit_code == 0
    records = [json.loads(line) for line in result.output.splitlines()]
    assert [record["type"] for record in records] == ["event", "event", "result"]
    assert [record["event"]["label"] for record in records[:-1]] == ["started", "completed"]
    assert records[-1]["result"]["returned_count"] == 2


def test_runs_list_rejects_invalid_status_as_usage_error() -> None:
    result = CliRunner().invoke(main, ["--output", "json", "runs", "list", "--status", "not-a-status"])
    assert result.exit_code == 2
    payload = json.loads(result.output)
    assert payload["error"]["category"] == "request_validation"


def test_runs_use_canonical_platform_directory(tmp_path: Path, monkeypatch) -> None:
    runner = CliRunner()
    with runner.isolated_filesystem(temp_dir=tmp_path):
        monkeypatch.setattr(
            "fsq_agent.adapters.cli._main.list_runs",
            lambda _request: ListRunsResult(
                platforms=("web",),
                filters={},
                matched_count=1,
                returned_count=1,
                truncated=False,
                runs=(RunSummary(run_id="run-1", platform="web", mode="strict", status="success"),),
            ),
        )

        result = runner.invoke(main, ["--output", "json", "runs", "list"])

    assert result.exit_code == 0
    assert json.loads(result.output)["result"]["runs"][0]["run_id"] == "run-1"


def test_init_agent_codex_is_rejected() -> None:
    result = CliRunner().invoke(main, ["init", "--agent", "codex"])
    assert result.exit_code == 2
    assert "Invalid value for '--agent'" in result.output


def test_init_agent_skill_is_independent_of_platform(monkeypatch, tmp_path: Path) -> None:
    captured = {}
    monkeypatch.setattr(
        "fsq_agent.adapters.cli._main.install_coding_agent",
        lambda request: (
            captured.update(request=request)
            or CodingAgentInstallResult(
                agent="skill",
                project_directory=request.project_directory,
                files=(CodingAgentInstallFileResult(path=request.project_directory / ".agents/skills/fsq/SKILL.md", status="created"),),
            )
        ),
    )
    runner = CliRunner()
    with runner.isolated_filesystem(temp_dir=tmp_path):
        result = runner.invoke(main, ["--output", "json", "init", "--agent", "skill"])
        current = Path.cwd().resolve()

    assert result.exit_code == 0, result.output
    assert captured["request"].agent == "skill"
    assert captured["request"].project_directory == current
    assert "workspace_root" not in json.loads(result.output)["result"]
    assert json.loads(result.output)["result"]["agent"] == "skill"


def test_init_rejects_removed_agents_md_update_option() -> None:
    result = CliRunner().invoke(main, ["init", "--agent", "skill", "--update-agents-md"])

    assert result.exit_code == 2
    assert "No such option: --update-agents-md" in result.output


@pytest.mark.parametrize("arguments", [[], ["--app-id", "com.example", "--agent", "skill"], ["--agent", "skill", "--platform", "android", "--no-overwrite"]])
def test_init_rejects_missing_or_mismatched_modes_before_application(monkeypatch, arguments: list[str]) -> None:
    monkeypatch.setattr("fsq_agent.adapters.cli._main.install_coding_agent", lambda _request: pytest.fail("agent installation must not run"))

    result = CliRunner().invoke(main, ["init", *arguments])

    assert result.exit_code == 2
