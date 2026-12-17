# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

from fsq_agent.adapters.cli import main
from fsq_agent.agent_engine import EngineError, ModelResult
from fsq_agent.ai_services import QuickTestCaseNameSuggestion, QuickTestCaseNamingAnalyzer
from fsq_agent.application import (
    ApplicationError,
    ApplicationErrorCategory,
    ApplicationErrorCode,
    QuickTestChoice,
    QuickTestContextResult,
    QuickTestPrepareRequest,
    QuickTestPrepareResult,
    execute_prepared_quick_test,
    prepare_quick_test,
)
from fsq_agent.case_dsl import FsqCaseLoader, FsqCaseSerializer
from fsq_agent.config import Settings, load_project_config, load_windows_application_catalogue
from fsq_agent.execution import DynamicExecutionResult, RecordingResult, RecordingService
from fsq_agent.models import (
    ConfigurationError,
    ReportArtifact,
    RunEvent,
    Task,
    TaskResult,
    VerificationResult,
    WindowsTarget,
)


class _NamingSession:
    def __init__(self, response: object) -> None:
        self.response = response
        self.requests = []
        self.closed = False

    def complete_sync(self, request, **_controls):
        self.requests.append(request)
        if isinstance(self.response, BaseException):
            raise self.response
        if request.output is not None and isinstance(self.response, ModelResult):
            parsed = request.output.parse(self.response.text)
            return ModelResult(self.response.text, parsed_output=parsed)
        return self.response

    def close_sync(self) -> None:
        self.closed = True


# ---------------------------------------------------------------------------
# 1. Optional project config (fsq.yaml) & Windows edge-dev preset
# ---------------------------------------------------------------------------


def test_load_project_config_returns_none_when_absent(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    nested = repo / "src" / "app"
    nested.mkdir(parents=True)

    assert load_project_config(nested) is None


def test_load_project_config_walks_upward_and_stops_at_git_root(tmp_path: Path) -> None:
    # Outer fsq.yaml above .git must NOT be picked up.
    (tmp_path / "fsq.yaml").write_text("windows:\n  app: edge\n", encoding="utf-8")
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    nested = repo / "a" / "b"
    nested.mkdir(parents=True)

    assert load_project_config(nested) is None

    # Adding fsq.yaml inside repo root is discovered from nested dir.
    (repo / "fsq.yaml").write_text(
        "windows:\n  app: out/Default/msedge.exe\n  sandbox: wsb\nweb:\n  url: http://localhost:3000\n",
        encoding="utf-8",
    )
    loaded = load_project_config(nested)
    assert loaded is not None
    assert loaded.root_dir == repo.resolve()
    assert loaded.windows is not None
    assert loaded.windows.app == "out/Default/msedge.exe"
    assert loaded.windows.sandbox == "wsb"
    assert loaded.web is not None
    assert loaded.web.url == "http://localhost:3000"


@pytest.mark.parametrize(
    "content",
    [
        "unknown_platform:\n  app: foo\n",
        "windows:\n  app: edge\n  extra_key: 1\n",
        "web:\n  app: chrome\n",
        "macos:\n  sandbox: wsb\n",
        "windows:\n  app: edge\nwindows:\n  app: chrome\n",
        "windows:\n  app: ../outside/app.exe\n",
        "windows:\n  app: /abs/path/app.exe\n",
        "windows:\n  app: C:\\Windows\\notepad.exe\n",
    ],
)
def test_load_project_config_rejects_invalid_schema_duplicates_and_escapes(tmp_path: Path, content: str) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "fsq.yaml").write_text(content, encoding="utf-8")

    with pytest.raises(ConfigurationError):
        load_project_config(repo)


def test_load_project_config_rejects_symlink_escape(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_exe = outside / "evil.exe"
    outside_exe.write_text("", encoding="utf-8")

    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    link_dir = repo / "out"
    link_dir.symlink_to(outside, target_is_directory=True)
    (repo / "fsq.yaml").write_text("windows:\n  app: out/evil.exe\n", encoding="utf-8")

    with pytest.raises(ConfigurationError) as failure:
        load_project_config(repo)
    assert failure.value.context.get("reason") == "symlink_escape"


def test_windows_catalogue_includes_edge_dev_preset() -> None:
    catalogue = {entry.id: entry for entry in load_windows_application_catalogue()}
    assert {"edge", "edge-beta", "edge-dev", "edge-canary", "chrome", "notepad", "calculator"} <= set(catalogue)
    edge_dev = catalogue["edge-dev"]
    assert edge_dev.name == "Microsoft Edge Dev"
    assert any("Edge Dev" in path for path in edge_dev.path_candidates)
    assert "Edge Dev" in edge_dev.window_title_re


# ---------------------------------------------------------------------------
# 2. QuickTestCaseNamingAnalyzer
# ---------------------------------------------------------------------------


def test_case_naming_analyzer_returns_valid_suggestion_and_uses_low_effort() -> None:
    session = _NamingSession(ModelResult('{"module":"settings","slug":"edge-canary-dark-mode","title":"Edge Canary Dark Mode"}'))
    analyzer = QuickTestCaseNamingAnalyzer(session)
    suggestion = analyzer.suggest(platform="windows", goal="Open Edge Canary and toggle dark mode", step_summaries=["launchApp", "click"])
    assert suggestion == QuickTestCaseNameSuggestion(module="settings", slug="edge-canary-dark-mode", title="Edge Canary Dark Mode")
    assert session.closed is True
    assert len(session.requests) == 1
    assert session.requests[0].reasoning_effort == "low"


@pytest.mark.parametrize(
    "payload",
    [
        '{"module":"../escape","slug":"ok","title":null}',
        '{"module":"Settings","slug":"ok","title":null}',
        '{"module":"settings/sub","slug":"ok","title":null}',
        '{"module":"con","slug":"ok","title":null}',
        '{"module":"settings","slug":"nul","title":null}',
        '{"module":"settings","slug":"a.b","title":null}',
        '{"module":"settings","slug":"com1","title":null}',
        '{"module":"settings","slug":"ok","title":null,"extra":1}',
    ],
)
def test_case_naming_analyzer_rejects_invalid_segments_and_reserved_names(payload: str) -> None:
    session = _NamingSession(ModelResult(payload))
    analyzer = QuickTestCaseNamingAnalyzer(session)
    with pytest.raises((EngineError, ValueError)):
        analyzer.suggest(platform="windows", goal="Test goal")
    assert session.closed is True


def test_case_naming_analyzer_propagates_engine_error_and_closes_session() -> None:
    session = _NamingSession(EngineError("provider_unavailable", "Down"))
    analyzer = QuickTestCaseNamingAnalyzer(session)
    with pytest.raises(EngineError):
        analyzer.suggest(platform="windows", goal="Test goal")
    assert session.closed is True


# ---------------------------------------------------------------------------
# 3. RecordingService._metadata_doc Windows preset vs local .exe appId
# ---------------------------------------------------------------------------


def _write_windows_recorded_run(run_dir: Path, *, windows_preset_id: str | None, app_path: Path) -> RecordingResult:
    run_dir.mkdir(parents=True, exist_ok=True)
    events = [
        RunEvent(
            run_id=run_dir.name,
            task_id="task-1",
            type="tool_call_started",
            title="Wait",
            tool_name="wait_ms",
            tool_call_id="call-1",
            tool_arguments={"ms": 250},
            payload={"tool_origin": "common", "step_kind": "action", "replay": {"kind": "fsq_command", "command": "waitMs"}},
        ),
        RunEvent(
            run_id=run_dir.name,
            task_id="task-1",
            type="tool_call_completed",
            title="Wait",
            tool_name="wait_ms",
            tool_call_id="call-1",
            payload={"tool_origin": "common", "replay": {"kind": "fsq_command", "alias": "waitMs"}, "duration_ms": 250, "reason": "settle"},
        ),
    ]
    (run_dir / "events.jsonl").write_text("\n".join(item.model_dump_json() for item in events) + "\n", encoding="utf-8")
    settings = Settings()
    settings.harness.platform = "windows"
    settings.harness.windows.app_path = app_path
    result = TaskResult(
        task_id="task-1",
        status="success",
        steps=[],
        verification=VerificationResult(status="success", summary="Passed"),
        report=ReportArtifact(run_id=run_dir.name, path=run_dir / "report.md"),
    )
    return RecordingService().record(
        run_dir=run_dir,
        task=Task(id="task-1", name="Verify dark mode", description="Verify dark mode", planning_reference_kind="goal", planning_reference_text="Verify dark mode"),
        result=result,
        settings=settings,
        publication_directory=None,
        windows_preset_id=windows_preset_id,
    )


def test_recording_service_sets_logical_app_id_for_windows_preset_and_omits_for_local_exe(tmp_path: Path) -> None:
    exe = tmp_path / "out" / "Default" / "msedge.exe"
    exe.parent.mkdir(parents=True)
    exe.write_text("", encoding="utf-8")

    preset_rec = _write_windows_recorded_run(tmp_path / "run-preset", windows_preset_id="edge-canary", app_path=exe)
    assert preset_rec.status == "recorded"
    preset_meta = next(yaml.safe_load_all(preset_rec.recorded_case_path.read_text(encoding="utf-8")))
    assert preset_meta["appId"] == "edge-canary"

    local_rec = _write_windows_recorded_run(tmp_path / "run-local", windows_preset_id=None, app_path=exe)
    assert local_rec.status == "recorded"
    assert local_rec.recorded_case_path is not None
    local_meta = next(yaml.safe_load_all(local_rec.recorded_case_path.read_text(encoding="utf-8")))
    assert "appId" not in local_meta

    # Path-like values passed as windows_preset_id must never be persisted as appId.
    bogus_rec = _write_windows_recorded_run(tmp_path / "run-bogus", windows_preset_id=r"C:\fsq_app\msedge.exe", app_path=exe)
    assert bogus_rec.recorded_case_path is not None
    bogus_meta = next(yaml.safe_load_all(bogus_rec.recorded_case_path.read_text(encoding="utf-8")))
    assert "appId" not in bogus_meta


# ---------------------------------------------------------------------------
# 4. 3-tier precedence & explicit --app resolution in prepare_quick_test
# ---------------------------------------------------------------------------


def test_prepare_quick_test_precedence_cli_overrides_fsq_yaml_and_skips_llm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    yaml_exe = repo / "out" / "yaml_app.exe"
    yaml_exe.parent.mkdir(parents=True)
    yaml_exe.write_text("", encoding="utf-8")
    cli_exe = repo / "out" / "cli_app.exe"
    cli_exe.write_text("", encoding="utf-8")
    (repo / "fsq.yaml").write_text("windows:\n  app: out/yaml_app.exe\n", encoding="utf-8")

    fake_settings = Settings()
    fake_settings.harness.platform = "windows"

    monkeypatch.setattr("fsq_agent.application._quick_test.load_platform_settings", lambda *_a, **_kw: fake_settings.model_copy(deep=True))
    monkeypatch.setattr(
        "fsq_agent.application._quick_test._context",
        lambda *_a, **_kw: SimpleNamespace(can_start=True, choices=(), checks=()),
    )
    monkeypatch.setattr("fsq_agent.application._quick_test.build_quick_test_intent_analyzer", lambda *_a, **_kw: pytest.fail("LLM intent must be skipped when --app or fsq.yaml resolves target"))
    monkeypatch.setattr("fsq_agent.application._quick_test.validate_runtime_settings", lambda *_a, **_kw: None)
    monkeypatch.setattr("fsq_agent.application._quick_test.PlatformRuntimeService.check_target_availability", lambda *_a, **_kw: (True, "ok", ""))
    # Tier 2: fsq.yaml used when --app omitted.
    from_yaml = prepare_quick_test(QuickTestPrepareRequest(platform="windows", goal="Toggle dark mode", project_directory=repo, user_config_root=tmp_path / "user"))
    assert isinstance(from_yaml.target, WindowsTarget)
    assert from_yaml.target.app_path == yaml_exe.resolve()
    assert from_yaml.windows_preset_id is None

    # Tier 1: CLI --app overrides fsq.yaml.
    from_cli = prepare_quick_test(QuickTestPrepareRequest(platform="windows", goal="Toggle dark mode", app="out/cli_app.exe", project_directory=repo, user_config_root=tmp_path / "user"))
    assert isinstance(from_cli.target, WindowsTarget)
    assert from_cli.target.app_path == cli_exe.resolve()

    # Missing explicit --app fails fast with quick_test.target_not_found without calling LLM.
    with pytest.raises(ApplicationError) as failure:
        prepare_quick_test(QuickTestPrepareRequest(platform="windows", goal="Toggle dark mode", app="out/missing.exe", project_directory=repo, user_config_root=tmp_path / "user"))
    assert failure.value.code == ApplicationErrorCode.QUICK_TEST_TARGET_NOT_FOUND


def test_prepare_quick_test_windows_preset_expands_env_and_records_preset_id(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    local_app_data = tmp_path / "LocalAppData"
    edge_dev_exe = local_app_data / "Microsoft" / "Edge Dev" / "Application" / "msedge.exe"
    edge_dev_exe.parent.mkdir(parents=True)
    edge_dev_exe.write_text("", encoding="utf-8")

    # On POSIX os.path.expandvars uses $VAR, so simulate Windows %LOCALAPPDATA% expansion deterministically.
    monkeypatch.setattr(
        "fsq_agent.application._quick_test.os.path.expandvars",
        lambda raw: raw.replace("%LOCALAPPDATA%", str(local_app_data)).replace("\\", "/"),
    )
    fake_settings = Settings()
    fake_settings.harness.platform = "windows"

    monkeypatch.setattr("fsq_agent.application._quick_test.load_platform_settings", lambda *_a, **_kw: fake_settings.model_copy(deep=True))
    monkeypatch.setattr("fsq_agent.application._quick_test._context", lambda *_a, **_kw: SimpleNamespace(can_start=True, choices=(), checks=()))
    monkeypatch.setattr("fsq_agent.application._quick_test.validate_runtime_settings", lambda *_a, **_kw: None)
    monkeypatch.setattr("fsq_agent.application._quick_test.PlatformRuntimeService.check_target_availability", lambda *_a, **_kw: (True, "ok", ""))

    prepared = prepare_quick_test(QuickTestPrepareRequest(platform="windows", goal="Open Edge Dev settings", app="edge-dev", project_directory=tmp_path, user_config_root=tmp_path / "user"))
    assert prepared.windows_preset_id == "edge-dev"
    assert isinstance(prepared.target, WindowsTarget)
    assert prepared.target.app_path == edge_dev_exe.resolve()
    assert prepared.target.window_title_re == ".*Microsoft.*Edge Dev"


# ---------------------------------------------------------------------------
# 5. --save promotion gate (bare --save, explicit path, idempotent, conflict, non-passed, naming failure)
# ---------------------------------------------------------------------------


def _run_save_scenario(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    save_case: str | bool | None,
    run_status: str = "success",
    recording_draft: bool = False,
    naming_result: QuickTestCaseNameSuggestion | Exception | None = None,
    command_ms: int = 250,
):
    project_root = tmp_path / "project"
    project_root.mkdir(exist_ok=True)
    runs_dir = tmp_path / "runs"
    run_id = f"run-{command_ms}"
    run_dir = runs_dir / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    exe = project_root / "app.exe"
    exe.write_text("", encoding="utf-8")

    # Build a canonical recorded.fsq.yaml inside run_dir.
    yaml_text = f"schemaVersion: fsq.ai-test/v1\nname: case-orig\ndescription: Toggle dark mode\nplatform: windows\nappId: edge-canary\n---\n- waitMs:\n    duration_ms: {command_ms}\n"
    candidate = run_dir / "recorded.fsq.yaml"
    candidate.write_text(yaml_text, encoding="utf-8")
    (run_dir / "report.md").write_text("# Report\n", encoding="utf-8")
    (run_dir / "execution-result.json").write_text("{}", encoding="utf-8")
    (run_dir / "evidence-manifest.json").write_text("{}", encoding="utf-8")

    settings = Settings()
    settings.harness.platform = "windows"
    settings.harness.windows.app_path = exe
    settings.workspace.root_dir = tmp_path / "qt-ws"
    settings.output.runs_dir = runs_dir

    prepared = QuickTestPrepareResult(
        platform="windows",
        target_id="windows-app",
        target=WindowsTarget(app_path=exe),
        application="Microsoft Edge Canary",
        settings=settings,
        windows_preset_id="edge-canary",
        project_root=project_root,
        save_case=save_case,
    )

    recording = RecordingResult(
        status="recorded",
        recording_path=run_dir / "recording.json",
        recorded_case_path=candidate,
        published_case_path=None,
        command_count=1,
        required_runtime_secret_names=(),
        warnings=(),
        skipped_tool_calls=(),
        errors=(),
        validation_status="passed",
        draft=recording_draft,
        case_name="case-orig",
    )
    task_result = TaskResult(
        task_id="task-1",
        status=run_status,  # type: ignore[arg-type]
        steps=[],
        verification=VerificationResult(status=run_status, summary="Done"),  # type: ignore[arg-type]
        report=ReportArtifact(run_id=run_id, path=run_dir / "report.md"),
        duration_ms=100,
    )

    class _FakeDynamicService:
        def __init__(self, **_kw):
            pass

        async def execute(self, _req):
            return DynamicExecutionResult(task_result=task_result, recording=recording)

    monkeypatch.setattr(
        "fsq_agent.application._quick_test_execution.diagnose_platform_settings", lambda *_a, **_kw: SimpleNamespace(commands=SimpleNamespace(case_create=SimpleNamespace(status="ready")))
    )
    monkeypatch.setattr("fsq_agent.application._quick_test_execution.validate_runtime_settings", lambda *_a, **_kw: None)
    monkeypatch.setattr("fsq_agent.application._quick_test_execution.DynamicExecutionService", _FakeDynamicService)

    if naming_result is None:
        monkeypatch.setattr(
            "fsq_agent.application._quick_test_execution.build_quick_test_case_naming_analyzer",
            lambda *_a, **_kw: pytest.fail("LLM naming must not be invoked"),
        )
    else:

        class _FakeNaming:
            def suggest(self, **_kw):
                if isinstance(naming_result, Exception):
                    raise naming_result
                return naming_result

        monkeypatch.setattr("fsq_agent.application._quick_test_execution.build_quick_test_case_naming_analyzer", lambda *_a, **_kw: _FakeNaming())

    return asyncio.run(execute_prepared_quick_test(prepared, "Toggle dark mode", agent_factory=lambda _s: object())), project_root, candidate


def test_quick_test_save_bare_uses_llm_naming_and_writes_canonical_yaml(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    result, project_root, _ = _run_save_scenario(
        tmp_path,
        monkeypatch,
        save_case=True,
        naming_result=QuickTestCaseNameSuggestion(module="settings", slug="dark-mode", title="Dark mode"),
    )
    expected = project_root / "fsq-tests" / "windows" / "settings" / "dark-mode.fsq.yaml"
    assert result.save_case_outcome == "created"
    assert result.saved_case_path == expected.resolve()
    assert expected.is_file()
    # Saved bytes must already be canonical (matching FsqCaseLoader + FsqCaseSerializer).
    loaded = FsqCaseLoader().load_case(expected)
    assert loaded.config.name == "dark-mode"
    assert loaded.config.app_id == "edge-canary"
    from fsq_agent._capability_bootstrap import build_capability_registry

    canonical = FsqCaseSerializer(build_capability_registry(platform="windows").snapshot()).serialize(loaded)
    assert expected.read_bytes() == canonical


def test_quick_test_save_explicit_skips_llm_is_idempotent_and_detects_conflict(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    first, project_root, _ = _run_save_scenario(tmp_path, monkeypatch, save_case="settings/dark-mode", naming_result=None, command_ms=250)
    dest = project_root / "fsq-tests" / "windows" / "settings" / "dark-mode.fsq.yaml"
    assert first.save_case_outcome == "created"
    assert first.saved_case_path == dest.resolve()
    original_bytes = dest.read_bytes()

    # Identical bytes -> unchanged (idempotent).
    second, _, _ = _run_save_scenario(tmp_path, monkeypatch, save_case="settings/dark-mode", naming_result=None, command_ms=250)
    assert second.save_case_outcome == "unchanged"
    assert second.saved_case_path == dest.resolve()
    assert dest.read_bytes() == original_bytes

    # Differing bytes -> conflict, existing file and Run-local candidate preserved.
    third, _, third_candidate = _run_save_scenario(tmp_path, monkeypatch, save_case="settings/dark-mode", naming_result=None, command_ms=500)
    assert third.save_case_outcome == "conflict"
    assert third.saved_case_path is None
    assert "case.publication_conflict" in third.warnings
    assert dest.read_bytes() == original_bytes
    assert third_candidate.is_file()


def test_quick_test_save_skipped_on_non_passing_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    result, project_root, candidate = _run_save_scenario(
        tmp_path,
        monkeypatch,
        save_case="settings/dark-mode",
        run_status="failed",
        naming_result=None,
    )
    assert result.status == "failed"
    assert result.save_case_outcome == "skipped"
    assert result.saved_case_path is None
    assert not (project_root / "fsq-tests").exists()
    assert candidate.is_file()


def test_quick_test_save_naming_failure_preserves_run_and_candidate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    result, project_root, candidate = _run_save_scenario(
        tmp_path,
        monkeypatch,
        save_case=True,
        naming_result=EngineError("provider_unavailable", "Down"),
    )
    assert result.status == "success"
    assert result.save_case_outcome == "naming_failed"
    assert result.saved_case_path is None
    assert "quick_test.case_naming_failed" in result.warnings
    assert result.candidate_case_path == candidate
    assert candidate.is_file()
    assert not (project_root / "fsq-tests").exists()


def test_cli_quick_test_run_passes_app_and_save_flags(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    captured: list[QuickTestPrepareRequest] = []

    async def _fake_run(request: QuickTestPrepareRequest, **_kw):
        captured.append(request)
        from fsq_agent.application.contracts.quick_test import QuickTestRunResult

        return QuickTestRunResult(
            platform="windows",
            target_id="windows-app",
            target=WindowsTarget(app_path=tmp_path / "app.exe"),
            application="Microsoft Edge Dev",
            run_id="run-1",
            status="success",
            summary="Passed",
            saved_case_path=tmp_path / "fsq-tests" / "windows" / "settings" / "dark-mode.fsq.yaml",
            save_case_outcome="created",
        )

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("fsq_agent.adapters.cli._main.run_quick_test", _fake_run)
    runner = CliRunner()

    # Bare --save
    res_bare = runner.invoke(main, ["--output", "json", "quick-test", "run", "--platform", "windows", "--app", "edge-dev", "--goal", "Check dark mode", "--save"])
    assert res_bare.exit_code == 0, res_bare.output
    assert captured[-1].app == "edge-dev"
    assert captured[-1].save_case is True
    payload = json.loads(res_bare.output)
    assert payload["result"]["save_case_outcome"] == "created"

    # Explicit --save <module>/<slug>
    res_explicit = runner.invoke(
        main,
        ["--output", "json", "quick-test", "run", "--platform", "windows", "--app", "edge-dev", "--goal", "Check dark mode", "--save", "settings/dark-mode"],
    )
    assert res_explicit.exit_code == 0, res_explicit.output
    assert captured[-1].save_case == "settings/dark-mode"


@pytest.mark.parametrize("outcome", ["conflict", "naming_failed", "failed"])
def test_cli_quick_test_run_exits_case_failed_on_save_failure(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, outcome: str) -> None:
    monkeypatch.chdir(tmp_path)

    async def fake_run(request, **_kw):
        return SimpleNamespace(
            status="success",
            save_case_outcome=outcome,
            model_dump=lambda **_k: {"status": "success", "run_id": "r-1", "save_case_outcome": outcome, "summary": "Passed"},
        )

    monkeypatch.setattr("fsq_agent.adapters.cli._main.run_quick_test", fake_run)
    for out_mode in ("json", "jsonl"):
        result = CliRunner().invoke(
            main,
            ["--output", out_mode, "--non-interactive", "quick-test", "run", "--platform", "windows", "--goal", "Check", "--save", "settings/dark-mode"],
        )
        assert result.exit_code == 1, result.output
        records = [json.loads(line) for line in result.output.splitlines() if line.strip()]
        terminal = records[-1]
        assert terminal["type"] == "result"
        assert terminal["status"] == "failed"
        assert terminal["result"]["status"] == "success"
        assert terminal["result"]["save_case_outcome"] == outcome
        if outcome == "conflict":
            assert terminal["error"]["code"] == "quick_test.save_case_conflict"
            assert terminal["result"]["diagnosis"]["stage"] == "save_case"
        else:
            assert "error" not in terminal


def test_cli_quick_test_run_delegates_app_and_save_with_wsb_sandbox(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from fsq_agent.adapters.cli._windows_sandbox import SandboxExecutionOutcome

    (tmp_path / "fsq.yaml").write_text("windows:\n  sandbox: wsb\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    seen_specs = []
    monkeypatch.setattr(
        "fsq_agent.adapters.cli._main.execute_in_windows_sandbox",
        lambda spec, **_kw: (
            seen_specs.append(spec)
            or SandboxExecutionOutcome(
                exit_code=0,
                terminal_record={"type": "result", "status": "success", "result": {"status": "success", "run_id": "wsb-1"}},
                stderr_text="",
            )
        ),
    )

    res_app = CliRunner().invoke(
        main,
        ["--output", "json", "--non-interactive", "quick-test", "run", "--platform", "windows", "--app", "edge-dev", "--goal", "Check"],
    )
    assert res_app.exit_code == 0, res_app.output
    assert seen_specs[-1].app == "edge-dev"

    res_save = CliRunner().invoke(
        main,
        ["--output", "json", "--non-interactive", "quick-test", "run", "--platform", "windows", "--save", "settings/check", "--goal", "Check"],
    )
    assert seen_specs[-1].save_case == "settings/check"
    assert res_save.exit_code == 0, res_save.output
    assert json.loads(res_save.output)["result"]["save_case_outcome"] == "skipped"


@pytest.mark.parametrize("bad_save", ["/abs/case.fsq.yaml", "../escape.fsq.yaml", "BadModule/slug", "con/slug"])
def test_prepare_quick_test_rejects_invalid_save_destination_before_inference(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bad_save: str) -> None:
    monkeypatch.setattr("fsq_agent.application._quick_test.build_quick_test_intent_analyzer", lambda *_a, **_kw: pytest.fail("must not infer"))
    with pytest.raises(ApplicationError) as exc_info:
        prepare_quick_test(
            QuickTestPrepareRequest(
                platform="windows",
                goal="Verify dark mode",
                project_directory=tmp_path,
                save_case=bad_save,
            )
        )
    assert exc_info.value.code == ApplicationErrorCode.CASE_INVALID


def test_prepare_quick_test_rejects_save_destination_symlink_escape(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    (project / "link").symlink_to(outside)
    with pytest.raises(ApplicationError) as exc_info:
        prepare_quick_test(
            QuickTestPrepareRequest(
                platform="windows",
                goal="Verify dark mode",
                project_directory=project,
                save_case="link/escaped.fsq.yaml",
            )
        )
    assert exc_info.value.code == ApplicationErrorCode.CASE_INVALID


def test_quick_test_save_explicit_relative_fsq_yaml_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    result, project_root, _ = _run_save_scenario(
        tmp_path,
        monkeypatch,
        save_case="custom/dir/my-case.fsq.yaml",
        naming_result=None,
    )
    expected = project_root / "custom" / "dir" / "my-case.fsq.yaml"
    assert result.save_case_outcome == "created"
    assert result.saved_case_path == expected.resolve()
    assert expected.is_file()


def test_prepare_quick_test_rejects_app_on_web() -> None:
    with pytest.raises(ValueError, match="not supported for Web"):
        QuickTestPrepareRequest(platform="web", goal="Open example", app="chrome")


def test_prepare_quick_test_uses_fsq_yaml_web_url_and_target_id_precedence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "fsq.yaml").write_text("web:\n  url: https://from-config.example\n  target_id: edge\n", encoding="utf-8")
    seen_requests: list[QuickTestPrepareRequest] = []

    def fake_context(req, _settings):
        seen_requests.append(req)
        return QuickTestContextResult(
            platform="web",
            can_start=False,
            choices=[QuickTestChoice(id="edge", label="Edge", selectable=True, status="ready")],
            checks=[],
            target_id=req.target_id,
        )

    monkeypatch.setattr("fsq_agent.application._quick_test._context", fake_context)
    with pytest.raises(ApplicationError):
        prepare_quick_test(QuickTestPrepareRequest(platform="web", goal="Verify title", project_directory=tmp_path))
    assert seen_requests[-1].url == "https://from-config.example"
    assert seen_requests[-1].target_id == "edge"

    with pytest.raises(ApplicationError):
        prepare_quick_test(
            QuickTestPrepareRequest(
                platform="web",
                goal="Verify title",
                url="https://from-cli.example",
                target_id="chrome",
                project_directory=tmp_path,
            )
        )
    assert seen_requests[-1].url == "https://from-cli.example"
    assert seen_requests[-1].target_id == "chrome"


def test_prepare_quick_test_windows_launch_args_and_window_title_re_and_rejections(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess

    repo = tmp_path / "win-repo"
    repo.mkdir()
    exe = repo / "app.exe"
    exe.write_bytes(b"MZ")

    fake_settings = Settings()
    fake_settings.harness.platform = "windows"

    validated_snapshots: list[tuple[list[str], str | None]] = []

    monkeypatch.setattr("fsq_agent.application._quick_test.load_platform_settings", lambda *_a, **_kw: fake_settings.model_copy(deep=True))
    monkeypatch.setattr("fsq_agent.application._quick_test._context", lambda *_a, **_kw: SimpleNamespace(can_start=True, choices=(), checks=()))
    monkeypatch.setattr(
        "fsq_agent.application._quick_test.validate_runtime_settings",
        lambda s: validated_snapshots.append((list(s.harness.windows.launch_args), s.harness.windows.window_title_re)),
    )
    monkeypatch.setattr("fsq_agent.application._quick_test.PlatformRuntimeService.check_target_availability", lambda *_a, **_kw: (True, "ok", ""))
    prepared = prepare_quick_test(
        QuickTestPrepareRequest(
            platform="windows",
            goal="Open custom profile",
            app="app.exe",
            project_directory=repo,
            user_config_root=tmp_path / "user",
            launch_args=["--user-data-dir=C:\\temp\\p 1", "--no-first-run"],
            window_title_re="^Custom Window.*",
        )
    )
    assert isinstance(prepared.target, WindowsTarget)
    assert prepared.target.window_title_re == "^Custom Window.*"
    assert prepared.target.launch_args == subprocess.list2cmdline(["--user-data-dir=C:\\temp\\p 1", "--no-first-run"])
    assert validated_snapshots[-1] == (["--user-data-dir=C:\\temp\\p 1", "--no-first-run"], "^Custom Window.*")
    assert prepared.settings.harness.windows.launch_args == ["--user-data-dir=C:\\temp\\p 1", "--no-first-run"]
    assert prepared.settings.harness.windows.window_title_re == "^Custom Window.*"

    # Non-Windows platform rejects launch_args and window_title_re with CASE_INVALID
    with pytest.raises(ApplicationError) as non_win_args:
        prepare_quick_test(
            QuickTestPrepareRequest(
                platform="macos",
                goal="Open Calculator",
                launch_args=["--flag"],
            )
        )
    assert non_win_args.value.code == ApplicationErrorCode.CASE_INVALID
    assert non_win_args.value.category == ApplicationErrorCategory.REQUEST_VALIDATION

    with pytest.raises(ApplicationError) as non_win_title:
        prepare_quick_test(
            QuickTestPrepareRequest(
                platform="web",
                goal="Open site",
                window_title_re=".*Site.*",
            )
        )
    assert non_win_title.value.code == ApplicationErrorCode.CASE_INVALID
    assert non_win_title.value.category == ApplicationErrorCategory.REQUEST_VALIDATION

    # Invalid window_title_re regex raises CASE_INVALID
    with pytest.raises(ApplicationError) as bad_re:
        prepare_quick_test(
            QuickTestPrepareRequest(
                platform="windows",
                goal="Open custom profile",
                app="app.exe",
                project_directory=repo,
                window_title_re="[unclosed",
            )
        )
    assert bad_re.value.code == ApplicationErrorCode.CASE_INVALID
    assert bad_re.value.category == ApplicationErrorCategory.REQUEST_VALIDATION
