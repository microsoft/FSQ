# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from fsq_agent.agent_engine import EngineError
from fsq_agent.ai_services import CaseSuggestionAnalysis
from fsq_agent.application import ApplicationError, ApplicationErrorCode, QuickTestReplayRequest, QuickTestSuiteReplayRequest, replay_quick_test
from fsq_agent.application import _case_suggestion as case_test_module
from fsq_agent.application import _quick_test_replay as replay_module
from fsq_agent.application import _strict_replay_core as core_module
from fsq_agent.application import test_case as run_case_test
from fsq_agent.case_dsl import FsqCaseLoader
from fsq_agent.config import Settings
from fsq_agent.core import HarnessFactory


@pytest.fixture(autouse=True)
def isolated_runtime_readiness(monkeypatch):
    ready = SimpleNamespace(status="ready")
    monkeypatch.setattr(replay_module, "diagnose_platform_settings", lambda *a, **k: SimpleNamespace(commands=SimpleNamespace(case_test=ready)))
    monkeypatch.setattr(case_test_module, "build_case_suggestion_analyzer", lambda _: pytest.fail("ordinary Strict replay must not analyze"))


def test_case_test_rejects_missing_case_with_stable_error(tmp_path: Path) -> None:
    with pytest.raises(ApplicationError) as error:
        replay_quick_test(QuickTestReplayRequest(current_directory=tmp_path, case_path=Path("missing.fsq.yaml"), user_config_root=tmp_path))
    assert error.value.code == ApplicationErrorCode.CASE_NOT_FOUND


def test_case_test_rejects_invalid_case_with_stable_request_error(tmp_path: Path) -> None:
    invalid_case = tmp_path / "invalid.fsq.yaml"
    invalid_case.write_text("schemaVersion: unsupported/v1\nname: Invalid schema\nplatform: web\n", encoding="utf-8")

    with pytest.raises(ApplicationError) as error:
        replay_quick_test(QuickTestReplayRequest(current_directory=tmp_path, case_path=invalid_case, user_config_root=tmp_path))
    assert error.value.code == ApplicationErrorCode.CASE_INVALID
    assert error.value.category.value == "request_validation"
    assert error.value.details["field_path"] == ["schemaVersion"]
    assert "unsupported/v1" not in str(error.value.details)


def test_suggestion_artifacts_are_run_local_and_source_immutable(tmp_path: Path) -> None:
    source = tmp_path / "search.fsq.yaml"
    original = "schemaVersion: fsq.ai-test/v1\nname: Search\nplatform: web\n"
    source.write_text(original, encoding="utf-8")
    run_dir = tmp_path / "runs" / "run-1"
    run_dir.mkdir(parents=True)
    candidate = "schemaVersion: fsq.ai-test/v1\nname: Improved search\nplatform: web\n"

    suggestion, candidate_path = case_test_module._write_analysis_artifacts(
        run_dir=run_dir,
        source_case=source,
        parsed_source=FsqCaseLoader().load_case(source),
        execution_status="failed",
        execution_summary="Case failed with 1 failed step.",
        analysis=CaseSuggestionAnalysis(
            summary="Improve the target.",
            suggestions=({"kind": "replace_target", "message": "Use the semantic search field."},),
            candidate_case_yaml=candidate,
        ),
    )
    payload = json.loads(suggestion.read_text(encoding="utf-8"))

    assert payload["source_case_immutable"] is True
    assert payload["execution_status"] == "failed"
    assert payload["analysis_summary"] == "Improve the target."
    assert candidate_path == run_dir / "candidate.fsq.yaml"
    assert payload["candidate_case_status"] == "available"
    assert FsqCaseLoader().load_case(candidate_path).config.name == "Search"
    assert source.read_text(encoding="utf-8") == original
    assert not (tmp_path / "candidate.fsq.yaml").exists()


@pytest.mark.parametrize(
    "candidate",
    [
        "schemaVersion: fsq.ai-test/v1\nname: Wrong\nplatform: android\n",
        "schemaVersion: fsq.ai-test/v1\nname: Invalid: unquoted colon\nplatform: web\n",
    ],
)
def test_suggestion_omits_invalid_candidate_but_preserves_valid_analysis(tmp_path: Path, candidate: str) -> None:
    source = tmp_path / "search.fsq.yaml"
    source.write_text("schemaVersion: fsq.ai-test/v1\nname: Search\nplatform: web\n", encoding="utf-8")
    run_dir = tmp_path / "runs" / "run-1"
    run_dir.mkdir(parents=True)

    suggestion_path, candidate_path = case_test_module._write_analysis_artifacts(
        run_dir=run_dir,
        source_case=source,
        parsed_source=FsqCaseLoader().load_case(source),
        execution_status="passed",
        execution_summary="Case passed.",
        analysis=CaseSuggestionAnalysis(
            summary="A useful analysis remains available.",
            suggestions=({"kind": "stability", "message": "Use a stable locator."},),
            candidate_case_yaml=candidate,
        ),
    )

    payload = json.loads(suggestion_path.read_text(encoding="utf-8"))
    assert candidate_path is None
    assert payload["suggestions"] == [{"kind": "stability", "message": "Use a stable locator."}]
    assert payload["candidate_case_path"] is None
    assert payload["candidate_case_status"] == "invalid"
    assert not (run_dir / "candidate.fsq.yaml").exists()


def test_bounded_execution_facts_limit_items_strings_and_total_size() -> None:
    report = {
        "run_id": "run-1",
        "summary": {"status": "failed"},
        "steps": [{"message": "x" * 10_000} for _ in range(150)],
        "events": [{"message": "y" * 10_000} for _ in range(150)],
        "artifacts": [{"secret": "not included"}],
    }

    facts = case_test_module._bounded_execution_facts(report)

    assert facts == {"run_id": "run-1", "summary": {"status": "failed"}, "truncated": True}
    assert len(json.dumps(facts).encode()) <= case_test_module._MAX_FACT_BYTES


@pytest.mark.parametrize("execution_status", ["passed", "failed"])
@pytest.mark.parametrize("analysis_error", [TimeoutError("provider unavailable"), EngineError("invalid_output", "Invalid suggestion output")])
@pytest.mark.parametrize("processing_write_fails", [False, True])
def test_suggest_runs_case_once_then_analyzes_and_returns_no_candidate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, execution_status: str, analysis_error: Exception, processing_write_fails: bool
) -> None:
    case_path = tmp_path / "search.fsq.yaml"
    source = "schemaVersion: fsq.ai-test/v1\nname: Search\nplatform: web\n"
    case_path.write_text(source, encoding="utf-8")
    run_dir = tmp_path / "quick-test/.fsq/runs/web/run-1"
    run_dir.mkdir(parents=True)
    report_path = run_dir / "core-report.md"
    report_path.write_text("report", encoding="utf-8")
    report_path.with_suffix(".json").write_text(
        json.dumps({"run_id": "run-1", "summary": {"status": execution_status, "failed_steps": 0 if execution_status == "passed" else 1, "total_steps": 1}, "steps": [], "events": []}),
        encoding="utf-8",
    )
    order: list[str] = []
    expected_status = "success" if execution_status == "passed" else "failed"
    monkeypatch.setattr(replay_module, "_resolve_web_channel_and_executable", lambda _: ("chrome", tmp_path / "chrome"))

    def run_once(**kwargs):
        order.append("execute")
        return SimpleNamespace(
            run_id="run-1",
            run_dir=run_dir,
            status=expected_status,
            summary="Completed execution.",
            artifact=SimpleNamespace(path=report_path),
            report_html_path=report_path,
            execution_result_path=None,
            evidence_manifest_path=None,
            duration_ms=1,
            warnings=[],
        )

    monkeypatch.setattr(replay_module, "execute_strict_replay_core", run_once)

    class Analyzer:
        def analyze(self, *, parsed_case, execution_report):
            order.append("analyze")
            assert parsed_case["config"]["platform"] == "web"
            assert execution_report["summary"]["status"] == execution_status
            return CaseSuggestionAnalysis(summary="No change needed.", suggestions=())

    monkeypatch.setattr(case_test_module, "build_case_suggestion_analyzer", lambda _: Analyzer())
    request = QuickTestSuiteReplayRequest(current_directory=tmp_path, platform="web", case_paths=[case_path], suggest=True, user_config_root=tmp_path)
    suite = run_case_test(request)
    [result] = suite.cases
    assert suite.status == expected_status
    assert order == ["execute", "analyze"]
    assert result.status == expected_status
    assert result.suggestion_path == run_dir / "case-suggestions.json"
    assert result.candidate_case_path is None
    payload = json.loads(result.suggestion_path.read_text(encoding="utf-8"))
    assert payload["candidate_case_status"] == "absent"
    assert case_path.read_text(encoding="utf-8") == source

    if processing_write_fails:

        def fail_processing_write(path, content):
            raise OSError("secondary processing write failure")

        monkeypatch.setattr(case_test_module, "_atomic_write", fail_processing_write)

    class FailingAnalyzer:
        def analyze(self, *, parsed_case, execution_report):
            raise analysis_error

    monkeypatch.setattr(case_test_module, "build_case_suggestion_analyzer", lambda _: FailingAnalyzer())
    [completed] = run_case_test(request).cases
    assert completed.status == expected_status
    assert completed.report_path == report_path
    assert any("case.suggestion_failed" in warning for warning in completed.warnings)
    assert report_path.read_text(encoding="utf-8") == "report"
    assert case_path.read_text(encoding="utf-8") == source
    assert len(list(run_dir.glob("*.fsq.yaml"))) == 0
    assert order == ["execute", "analyze", "execute"]
    if processing_write_fails:
        assert any("analysis status could not be persisted" in warning for warning in completed.warnings)
    else:
        assert json.loads((run_dir / "suggestion-processing.json").read_text())["suggestion"]["status"] == "failed"


def test_suggestion_cannot_introduce_run_metadata(tmp_path: Path) -> None:
    source = tmp_path / "source.fsq.yaml"
    source.write_text("schemaVersion: fsq.ai-test/v1\nname: stable\nplatform: web\nproperties: {owner: team}\n")
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    _, candidate = case_test_module._write_analysis_artifacts(
        run_dir=run_dir,
        source_case=source,
        parsed_source=FsqCaseLoader().load_case(source),
        execution_status="passed",
        execution_summary="ok",
        analysis=CaseSuggestionAnalysis(
            summary="suggestion",
            suggestions=(),
            candidate_case_yaml="schemaVersion: fsq.ai-test/v1\nname: new\nplatform: web\nproperties: {recording: {source_run_id: changing-run}}\n---\n- startBrowser: {}\n",
        ),
    )
    assert candidate is not None
    assert FsqCaseLoader().load_case(candidate).config.properties == {"owner": "team"}
    assert "changing-run" not in candidate.read_text()


def test_suggestion_uses_executed_metadata_after_external_edit(tmp_path: Path) -> None:
    source = tmp_path / "source.fsq.yaml"
    source.write_text("schemaVersion: fsq.ai-test/v1\nname: executed\nplatform: web\n")
    parsed = FsqCaseLoader().load_case(source)
    source.write_text("schemaVersion: fsq.ai-test/v1\nname: externally-edited\nplatform: web\n")
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    _, candidate = case_test_module._write_analysis_artifacts(
        run_dir=run_dir,
        source_case=source,
        parsed_source=parsed,
        execution_status="passed",
        execution_summary="ok",
        analysis=CaseSuggestionAnalysis(summary="suggestion", suggestions=(), candidate_case_yaml=source.read_text()),
    )
    assert FsqCaseLoader().load_case(candidate).config.name == "executed"
    assert FsqCaseLoader().load_case(source).config.name == "externally-edited"


@pytest.mark.parametrize("paths", [[Path()], [Path("one.fsq.yaml"), Path("two.fsq.yaml")]])
def test_suggestion_rejects_directory_or_multiple_sources_before_execution(tmp_path, monkeypatch, paths):
    monkeypatch.setattr(replay_module, "execute_strict_replay_core", lambda **kwargs: pytest.fail("must reject before replay"))
    with pytest.raises(ApplicationError) as error:
        run_case_test(QuickTestSuiteReplayRequest(current_directory=tmp_path, case_paths=paths, suggest=True, user_config_root=tmp_path))
    assert error.value.code == ApplicationErrorCode.CASE_INVALID


@pytest.mark.parametrize("status", ["inconclusive", "incomplete", "cancelled", "error"])
def test_legacy_report_projection_retains_unresolved_and_terminal_status(tmp_path, status):
    report = tmp_path / "report.md"
    report.with_suffix(".json").write_text(json.dumps({"summary": {"status": status, "failed_steps": 0}}))
    actual, summary = core_module._legacy_report_status(report)
    assert actual == status
    assert "failed with 0" not in summary


def test_strict_validation_does_not_require_provider_across_all_platforms(tmp_path):
    from fsq_agent.config import validate_strict_core_settings

    for platform in ("android", "ios", "macos", "web", "windows"):
        settings = Settings(harness={"platform": platform})
        if platform == "android":
            settings.harness.android.app_id = "com.example"
        elif platform == "ios":
            settings.harness.ios.bundle_id = "com.example.ios"
        elif platform == "macos":
            settings.harness.macos.bundle_id = "com.apple.TextEdit"
        elif platform == "web":
            browser = tmp_path / "Google Chrome" / "chrome.exe"
            browser.parent.mkdir()
            browser.touch(mode=0o700)
            settings.harness.web.channel = "chrome"
            settings.harness.web.browser_executable_path = browser
        elif platform == "windows":
            executable = tmp_path / "app.exe"
            executable.touch()
            settings.harness.windows.app_path = executable
        validate_strict_core_settings(settings, requires_ai_assertion=True)


def test_provider_free_android_case_runs_real_assertion_path_to_inconclusive(tmp_path, monkeypatch):
    from fsq_agent.config import Settings
    from fsq_agent.drivers.android._appium_connect import AppiumConnectAndroidDriver
    from fsq_agent.harnesses._android import AndroidHarness

    source = tmp_path / "visual.fsq.yaml"
    source.write_text(
        "schemaVersion: fsq.ai-test/v1\nname: Visual\nplatform: android\nappId: com.example\n---\n- assertWithAI:\n    assertion: The logo is blue\n    surface: appearance\n    full_screen_reason: Logo fills the screen\n"
    )
    settings = Settings()
    settings.agent_runtime.user_config_root = tmp_path
    settings.workspace.root_dir = tmp_path
    settings.cases.dir = tmp_path
    settings.output.runs_dir = tmp_path / ".fsq" / "runs" / "android"
    settings.harness.android.app_id = "com.example"
    settings.harness.android.serial = "offline-fixture"
    settings.execution.post_action_delay_seconds.platform = 0.0
    settings.execution.post_action_delay_seconds.common = 0.0

    class OfflineDriver(AppiumConnectAndroidDriver):
        def context(self):
            return {"session_id": "fixture"}

        def ui_snapshot(self, params=None):
            return {"xml": "<hierarchy/>", "coverage": {"status": "complete"}}

        def screenshot(self, params=None):
            pytest.fail("Unavailable provider must refuse before screenshot capture")

    monkeypatch.setattr(replay_module, "load_platform_settings", lambda *a, **k: settings)
    monkeypatch.setattr("fsq_agent.ai_services._factory.build_model_provider_session", lambda *_args: pytest.fail("Unavailable provider must not be built"))
    monkeypatch.setattr(HarnessFactory, "create_harness", lambda _self, **kwargs: AndroidHarness(driver=OfflineDriver(app_id="com.example"), artifact_store=kwargs["artifact_store"]))
    result = replay_quick_test(QuickTestReplayRequest(current_directory=tmp_path, case_path=source, user_config_root=tmp_path))
    assert result.status == "inconclusive"
    run = result.execution_result_path.parent
    frozen = json.loads((run / "execution-result.json").read_text())
    assert frozen["outcome"] == frozen["verification"]["status"] == "inconclusive"
    assert frozen["counts"]["incomplete"] == 1
    assert frozen["counts"]["failed"] == 0
    assert "provider_unavailable" in (run / "core-report.md").read_text()
    assert source.read_text().endswith("Logo fills the screen\n")


def test_unready_provider_macos_case_runs_real_assertion_path_to_inconclusive(tmp_path, monkeypatch):
    from fsq_agent.config import Settings
    from fsq_agent.drivers.macos._appium_connect import AppiumConnectMacOSDriver
    from fsq_agent.harnesses._macos import MacOSHarness

    source = tmp_path / "visual-macos.fsq.yaml"
    source.write_text(
        "schemaVersion: fsq.ai-test/v1\nname: VisualMacOS\nplatform: macos\n---\n- assertWithAI:\n    assertion: The window header is visible\n    surface: appearance\n    full_screen_reason: Header spans window\n"
    )

    settings = Settings(harness={"platform": "macos"})
    settings.agent_runtime.provider = "openai"
    settings.agent_runtime.model = "gpt-5"
    settings.agent_runtime.user_config_root = tmp_path
    (tmp_path / "config.yaml").write_text("version: 3\nprovider: {type: openai, model: gpt-5}\n", encoding="utf-8")
    settings.workspace.root_dir = tmp_path
    settings.cases.dir = tmp_path
    settings.output.runs_dir = tmp_path / ".fsq" / "runs" / "macos"
    settings.harness.macos.bundle_id = "com.apple.TextEdit"
    settings.execution.post_action_delay_seconds.platform = 0.0
    settings.execution.post_action_delay_seconds.common = 0.0

    class OfflineMacDriver(AppiumConnectMacOSDriver):
        def context(self):
            return {"session_id": "fixture"}

        def ui_snapshot(self, params=None):
            return {"xml": "<XCUIElementTypeApplication/>", "coverage": {"status": "complete"}}

        def screenshot(self, params=None):
            pytest.fail("Unready/unauthorized provider must refuse before screenshot capture")

    monkeypatch.setattr(replay_module, "load_platform_settings", lambda *a, **k: settings)
    monkeypatch.setattr("fsq_agent.ai_services._factory.build_model_provider_session", lambda *_args: pytest.fail("Strict mobile/macOS must not construct evaluator eagerly"))
    monkeypatch.setattr(
        HarnessFactory,
        "create_harness",
        lambda _self, **kwargs: MacOSHarness(
            driver=OfflineMacDriver(bundle_id="com.apple.TextEdit"),
            artifact_store=kwargs["artifact_store"],
            visual_assertion_provider_available=kwargs["harness_settings"].macos.visual_assertion_policy.provider_available,
        ),
    )
    result = replay_quick_test(QuickTestReplayRequest(current_directory=tmp_path, case_path=source, app="com.apple.TextEdit", user_config_root=tmp_path))
    assert result.status == "inconclusive"
    run = result.execution_result_path.parent
    frozen = json.loads((run / "execution-result.json").read_text())
    assert frozen["outcome"] == frozen["verification"]["status"] == "inconclusive"
    assert frozen["counts"]["incomplete"] == 1
    assert frozen["counts"]["failed"] == 0


@pytest.mark.parametrize(("has_key", "authorized", "outcome"), [(False, True, "provider_unavailable"), (True, False, "privacy_blocked"), (True, True, "passed")])
def test_web_strict_distinguishes_provider_readiness_and_frame_authorization(tmp_path, monkeypatch, has_key, authorized, outcome):
    from test_web_harness import FakeWebDriver

    from fsq_agent import _strict_visual
    from fsq_agent.models import AIAssertionResult, AndroidVisualAssertionPolicy, HarnessContext

    browser = tmp_path / "Google Chrome" / "chrome.exe"
    browser.parent.mkdir()
    browser.touch(mode=0o700)
    source = tmp_path / "visual.fsq.yaml"
    source.write_text(
        "schemaVersion: fsq.ai-test/v1\nname: Visual\nplatform: web\n---\n- assertWithAI:\n    assertion: The page chart is visible\n    surface: custom_canvas\n    full_screen_reason: The chart spans the page\n"
    )
    settings = Settings(harness={"platform": "web"})
    settings.harness.web.browser_executable_path = browser
    settings.agent_runtime.provider = "openai"
    settings.agent_runtime.model = "gpt-5"
    settings.agent_runtime.base_url = "https://api.openai.com/v1/"
    if has_key:
        settings.agent_runtime.api_key = "example-test-credential"
    settings.workspace.root_dir = tmp_path
    settings.cases.dir = tmp_path
    settings.output.runs_dir = tmp_path / ".fsq" / "runs" / "web"

    class Driver(FakeWebDriver):
        def close(self):
            self.calls.append(("close", None))

    driver = Driver()
    evaluations = []
    decisions = []

    def authorize(context: HarnessContext, sequence: int):
        decisions.append((context.metadata["capture_invocation"]["run_id"], sequence))
        return AndroidVisualAssertionPolicy(allow_provider_upload=authorized, frame_sensitivity="non_sensitive")

    class Evaluator:
        def evaluate(self, request, *, cancellation_check=None):
            evaluations.append(request)
            return AIAssertionResult(status="passed", outcome="passed", passed=True, explanation="The chart is visible.", capture=request.capture)

        def close(self):
            pass

    def build(settings):
        if not has_key:
            pytest.fail("Missing Provider credentials must not construct a Provider session")
        return Evaluator()

    monkeypatch.setattr(_strict_visual, "build_ai_assertion_evaluator", build)
    monkeypatch.setattr("fsq_agent.core.interfaces.DriverFactory.create_web_driver", lambda *_: driver)
    monkeypatch.setattr(replay_module, "load_platform_settings", lambda *a, **k: settings)
    monkeypatch.setattr(core_module, "refresh_provider_settings", lambda settings, *a, **k: settings)
    monkeypatch.setattr(replay_module, "_resolve_web_channel_and_executable", lambda _: ("chrome", browser))
    result = replay_quick_test(QuickTestReplayRequest(current_directory=tmp_path, case_path=source, user_config_root=tmp_path), visual_assertion_policy_resolver=authorize)
    run = result.execution_result_path.parent
    assert result.status == ("success" if outcome == "passed" else "inconclusive")
    assert len([entry for entry in driver.calls if entry[0] == "screenshot"]) == int(outcome == "passed")
    if outcome == "passed":
        [request] = evaluations
        assert request.run_id == result.run_id
        assert (run / request.screenshot_path).is_file()
        assert decisions == [(result.run_id, 1)]
    else:
        assert not evaluations
        assert not list(run.rglob("*.png"))
        assert outcome in (run / "core-report.md").read_text()


def test_macos_case_test_uses_case_app_id_without_project_override(tmp_path, monkeypatch):
    from fsq_agent.config import Settings
    from fsq_agent.drivers.macos._appium_connect import AppiumConnectMacOSDriver

    source = tmp_path / "case-appid-macos.fsq.yaml"
    source.write_text("schemaVersion: fsq.ai-test/v1\nname: CaseAppIdMacOS\nplatform: macos\nappId: com.apple.Calculator\n---\n- waitMs:\n    duration_ms: 1\n")
    settings = Settings(harness={"platform": "macos"})
    settings.workspace.root_dir = tmp_path
    settings.cases.dir = tmp_path
    settings.output.runs_dir = tmp_path / ".fsq" / "runs" / "macos"
    settings.harness.macos.bundle_id = None
    settings.execution.post_action_delay_seconds.platform = 0.0
    settings.execution.post_action_delay_seconds.common = 0.0

    captured_bundle_ids: list[str | None] = []
    orig_create = HarnessFactory.create_harness

    def spy_create_harness(self, **kwargs):
        captured_bundle_ids.append(kwargs.get("bundle_id"))
        harness = orig_create(self, **kwargs)
        assert isinstance(harness.driver, AppiumConnectMacOSDriver)
        assert harness.driver.bundle_id == "com.apple.Calculator"
        return harness

    monkeypatch.setattr(replay_module, "load_platform_settings", lambda *a, **k: settings)
    monkeypatch.setattr(HarnessFactory, "create_harness", spy_create_harness)

    result = replay_quick_test(QuickTestReplayRequest(current_directory=tmp_path, case_path=source, user_config_root=tmp_path))
    assert result.status == "success"
    assert captured_bundle_ids == ["com.apple.Calculator"]


def test_web_strict_default_resolver_allows_upload_without_prompt_and_preserves_budget(tmp_path, monkeypatch):
    from test_web_harness import FakeWebDriver

    from fsq_agent import _strict_visual
    from fsq_agent.models import AIAssertionResult, AndroidVisualAssertionPolicy, AssertionBudget

    browser = tmp_path / "Google Chrome" / "chrome.exe"
    browser.parent.mkdir()
    browser.touch(mode=0o700)
    source = tmp_path / "visual-default.fsq.yaml"
    source.write_text(
        "schemaVersion: fsq.ai-test/v1\nname: VisualDefault\nplatform: web\n---\n- assertWithAI:\n    assertion: The page chart is visible\n    surface: custom_canvas\n    full_screen_reason: The chart spans the page\n"
    )
    custom_budget = AssertionBudget(max_image_pixels=8_000_000, max_image_height=4096)
    settings = Settings(harness={"platform": "web"})
    settings.harness.web.browser_executable_path = browser
    settings.harness.web.visual_assertion_policy = AndroidVisualAssertionPolicy(
        allow_provider_upload=False,
        frame_sensitivity="unknown",
        budget=custom_budget,
    )
    settings.agent_runtime.provider = "openai"
    settings.agent_runtime.model = "gpt-5"
    settings.agent_runtime.base_url = "https://api.openai.com/v1/"
    settings.agent_runtime.api_key = "example-test-credential"
    settings.workspace.root_dir = tmp_path
    settings.cases.dir = tmp_path
    settings.output.runs_dir = tmp_path / ".fsq" / "runs" / "web"

    class Driver(FakeWebDriver):
        def close(self):
            self.calls.append(("close", None))

    driver = Driver()
    evaluations = []

    class Evaluator:
        def evaluate(self, request, *, cancellation_check=None):
            evaluations.append(request)
            return AIAssertionResult(status="passed", outcome="passed", passed=True, explanation="The chart is visible.", capture=request.capture)

        def close(self):
            pass

    monkeypatch.setattr(_strict_visual, "build_ai_assertion_evaluator", lambda _settings: Evaluator())
    monkeypatch.setattr("fsq_agent.core.interfaces.DriverFactory.create_web_driver", lambda *_: driver)
    monkeypatch.setattr(replay_module, "load_platform_settings", lambda *a, **k: settings)
    monkeypatch.setattr(core_module, "refresh_provider_settings", lambda settings, *a, **k: settings)
    monkeypatch.setattr(replay_module, "_resolve_web_channel_and_executable", lambda _: ("chrome", browser))

    # Omitting visual_assertion_policy_resolver uses the default non-sensitive upload-enabled resolver.
    result = replay_quick_test(QuickTestReplayRequest(current_directory=tmp_path, case_path=source, user_config_root=tmp_path))
    assert result.status == "success"
    assert len(evaluations) == 1
    assert len([entry for entry in driver.calls if entry[0] == "screenshot"]) == 1
    # Shared settings remain fail-closed for allow_provider_upload / frame_sensitivity while budget is preserved.
    assert settings.harness.web.visual_assertion_policy.allow_provider_upload is False
    assert settings.harness.web.visual_assertion_policy.frame_sensitivity == "unknown"
    assert settings.harness.web.visual_assertion_policy.budget == custom_budget


def test_web_strict_explicit_denying_resolver_is_strictly_honored(tmp_path, monkeypatch):
    from test_web_harness import FakeWebDriver

    from fsq_agent import _strict_visual
    from fsq_agent.models import AIAssertionResult

    browser = tmp_path / "Google Chrome" / "chrome.exe"
    browser.parent.mkdir()
    browser.touch(mode=0o700)
    source = tmp_path / "visual-deny.fsq.yaml"
    source.write_text(
        "schemaVersion: fsq.ai-test/v1\nname: VisualDeny\nplatform: web\n---\n- assertWithAI:\n    assertion: The page chart is visible\n    surface: custom_canvas\n    full_screen_reason: The chart spans the page\n"
    )
    settings = Settings(harness={"platform": "web"})
    settings.harness.web.browser_executable_path = browser
    settings.agent_runtime.provider = "openai"
    settings.agent_runtime.model = "gpt-5"
    settings.agent_runtime.base_url = "https://api.openai.com/v1/"
    settings.agent_runtime.api_key = "example-test-credential"
    settings.workspace.root_dir = tmp_path
    settings.cases.dir = tmp_path
    settings.output.runs_dir = tmp_path / ".fsq" / "runs" / "web"

    class Driver(FakeWebDriver):
        def close(self):
            self.calls.append(("close", None))

    driver = Driver()

    class Evaluator:
        def evaluate(self, request, *, cancellation_check=None):
            pytest.fail("Explicitly denied frame must not reach evaluator")
            return AIAssertionResult(status="passed", outcome="passed", passed=True, explanation="", capture=request.capture)

        def close(self):
            pass

    monkeypatch.setattr(_strict_visual, "build_ai_assertion_evaluator", lambda _settings: Evaluator())
    monkeypatch.setattr("fsq_agent.core.interfaces.DriverFactory.create_web_driver", lambda *_: driver)
    monkeypatch.setattr(replay_module, "load_platform_settings", lambda *a, **k: settings)
    monkeypatch.setattr(core_module, "refresh_provider_settings", lambda settings, *a, **k: settings)
    monkeypatch.setattr(replay_module, "_resolve_web_channel_and_executable", lambda _: ("chrome", browser))

    # Explicit resolver returning None must fail closed with privacy_blocked.
    result = replay_quick_test(
        QuickTestReplayRequest(current_directory=tmp_path, case_path=source, user_config_root=tmp_path),
        visual_assertion_policy_resolver=lambda _ctx, _seq: None,
    )
    run = result.execution_result_path.parent
    assert result.status == "inconclusive"
    assert not [entry for entry in driver.calls if entry[0] == "screenshot"]
    assert "privacy_blocked" in (run / "core-report.md").read_text()


def test_suggest_preserves_execution_result_steps_and_loads_module_knowledge(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_dir = tmp_path / "fsq-tests" / "web" / "settings"
    case_dir.mkdir(parents=True)
    case_path = case_dir / "open_settings.fsq.yaml"
    case_path.write_text("schemaVersion: fsq.ai-test/v1\nname: Open Settings\nplatform: web\n", encoding="utf-8")

    knowledge_dir = tmp_path / "fsq-tests" / "knowledge"
    (knowledge_dir / "web" / "pages").mkdir(parents=True)
    (knowledge_dir / "project.md").write_text("# Global\nAlways wait for shell ready.\n", encoding="utf-8")
    (knowledge_dir / "web" / "pages" / "settings.md").write_text("## Stable Locators\nUse role=button name='Settings'.\n", encoding="utf-8")

    run_dir = tmp_path / "quick-test/.fsq/runs/web/run-exec"
    run_dir.mkdir(parents=True)
    exec_result_path = run_dir / "execution-result.json"
    exec_result_path.write_text(
        json.dumps(
            {
                "run_id": "run-exec",
                "outcome": "failed",
                "summary": "Step 2 failed: locator not found.",
                "failed_step": "step_2",
                "counts": {"total": 2, "passed": 1, "failed": 1},
                "primary_failure": {"category": "element_not_found", "message": "Settings button missing"},
                "verification": {"status": "not_requested"},
                "steps": [
                    {"step_id": "step_1", "action": "navigate", "status": "passed"},
                    {"step_id": "step_2", "action": "click", "status": "failed", "error": "Element not found"},
                ],
            }
        ),
        encoding="utf-8",
    )

    captured: dict[str, object] = {}
    monkeypatch.setattr(replay_module, "_resolve_web_channel_and_executable", lambda _: ("chrome", tmp_path / "chrome"))
    monkeypatch.setattr(
        replay_module,
        "execute_strict_replay_core",
        lambda **kwargs: SimpleNamespace(
            run_id="run-exec",
            run_dir=run_dir,
            status="failed",
            summary="Step 2 failed: locator not found.",
            artifact=SimpleNamespace(path=exec_result_path),
            report_html_path=None,
            execution_result_path=exec_result_path,
            evidence_manifest_path=None,
            duration_ms=42,
            warnings=[],
        ),
    )

    class CapturingAnalyzer:
        def analyze(self, *, parsed_case, execution_report, knowledge_context=None):
            captured["execution_report"] = execution_report
            captured["knowledge_context"] = knowledge_context
            return CaseSuggestionAnalysis(
                summary="Locator drifted",
                suggestions=({"kind": "knowledge_drift", "message": "Use role=button name='Settings'"},),
            )

    monkeypatch.setattr(case_test_module, "build_case_suggestion_analyzer", lambda _: CapturingAnalyzer())
    request = QuickTestSuiteReplayRequest(current_directory=tmp_path, platform="web", case_paths=[case_path], suggest=True, user_config_root=tmp_path)
    suite = run_case_test(request)
    assert suite.status == "failed"
    report_arg = captured["execution_report"]
    assert isinstance(report_arg, dict)
    assert report_arg["summary"]["failed_step"] == "step_2"
    assert report_arg["summary"]["primary_failure"]["category"] == "element_not_found"
    assert len(report_arg["steps"]) == 2
    assert report_arg["steps"][1]["error"] == "Element not found"

    knowledge_arg = captured["knowledge_context"]
    assert isinstance(knowledge_arg, dict)
    assert knowledge_arg["module"] == "settings"
    assert "Always wait for shell ready." in knowledge_arg["items"]["project.md"]
    assert "Use role=button name='Settings'." in knowledge_arg["items"]["web/pages/settings.md"]
