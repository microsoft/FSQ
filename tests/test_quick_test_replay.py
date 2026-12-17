# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from fsq_agent.adapters.cli import main as cli_main
from fsq_agent.application import (
    ApplicationError,
    ApplicationErrorCategory,
    ApplicationErrorCode,
    QuickTestReplayRequest,
    QuickTestSuiteReplayRequest,
    replay_quick_test,
    replay_quick_test_suite,
)
from fsq_agent.application import _quick_test_replay as replay_module
from fsq_agent.application import _strict_replay_core as core_module
from fsq_agent.models import AndroidDevice, AndroidDeviceDiscoveryResult, IOSDevice, IOSDeviceDiscoveryResult, WindowsApplicationConfig


def _write_case(path: Path, *, platform: str, app_id: str | None = None, name: str = "sample-case") -> Path:
    header = [
        "schemaVersion: fsq.ai-test/v1",
        f"name: {name}",
        f"platform: {platform}",
    ]
    if app_id is not None:
        header.append(f"appId: {app_id}")
    content = "\n".join(header) + "\n---\n- waitMs:\n    duration_ms: 1\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


class _FakeHarness:
    def __init__(self, *, captured: dict[str, object], platform: str) -> None:
        self.captured = captured
        self.platform = platform
        self.closed = False

    def capture_scope(self, _callback):
        from contextlib import nullcontext

        return nullcontext()

    def get_context(self):
        from fsq_agent.models import HarnessContext

        return HarnessContext(platform=self.platform)

    def action_space(self):
        return []

    def before_action(self, _step, _context) -> None:
        return None

    def invoke_action(self, step, context):
        from fsq_agent.models import HarnessActionResult

        return HarnessActionResult(status="passed", action_name=step.action_name, output={"ok": True})

    def after_action(self, _step, _context, _action_result) -> None:
        return None

    def capture_artifact(self, *_args, **_kwargs):
        raise AssertionError("waitMs should not capture artifacts")

    def classify_error(self, _error, _phase, _step):
        from fsq_agent.models import FailureCategory

        return FailureCategory.UNKNOWN

    def close(self) -> None:
        self.closed = True


def _patch_replay_execution(monkeypatch: pytest.MonkeyPatch, captured: dict[str, object]) -> None:
    def fake_create_harness(
        self,
        *,
        platform: str,
        harness_settings,
        artifact_store,
        ai_assertion_evaluator,
        visual_assertion_policy_resolver,
        runtime_secret_settings,
        app_id=None,
        serial=None,
        bundle_id=None,
        udid=None,
    ):
        captured["platform"] = platform
        captured["app_id"] = app_id
        captured["serial"] = serial
        captured["bundle_id"] = bundle_id
        captured["udid"] = udid
        captured["harness_settings"] = harness_settings.model_copy(deep=True)
        return _FakeHarness(captured=captured, platform=platform)

    monkeypatch.setattr(core_module.HarnessFactory, "create_harness", fake_create_harness)
    monkeypatch.setattr(core_module, "validate_strict_core_settings", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(replay_module, "diagnose_platform_settings", lambda *_args, **_kw: SimpleNamespace(commands=SimpleNamespace(case_test=SimpleNamespace(status="ready"))))
    # Fail loudly if any LLM provider session is constructed during strict replay.
    monkeypatch.setattr(
        "fsq_agent.ai_services._factory.build_model_provider_session",
        lambda *_args, **_kwargs: pytest.fail("Strict replay must never invoke an LLM provider."),
    )


def test_replay_quick_test_exports_from_canonical_boundaries() -> None:
    from fsq_agent import application
    from fsq_agent.application import contracts, quick_test
    from fsq_agent.application.contracts import quick_test as quick_test_contracts

    assert application.replay_quick_test is quick_test.replay_quick_test
    assert application.QuickTestReplayRequest is contracts.QuickTestReplayRequest is quick_test_contracts.QuickTestReplayRequest
    assert application.QuickTestReplayResult is contracts.QuickTestReplayResult is quick_test_contracts.QuickTestReplayResult


@pytest.mark.parametrize("include_preflight_failure", [False, True])
def test_suite_retains_run_artifacts_after_strict_cleanup_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, include_preflight_failure: bool) -> None:
    user_root = tmp_path / "user"
    case = _write_case(tmp_path / "completion.fsq.yaml", platform="macos", app_id="com.apple.Calculator")
    source = case.read_bytes()
    _patch_replay_execution(monkeypatch, {})

    def fail_cleanup(self):
        raise RuntimeError("Private cleanup detail")

    monkeypatch.setattr(_FakeHarness, "close", fail_cleanup)
    paths = [case]
    if include_preflight_failure:
        paths.append(_write_case(tmp_path / "preflight.fsq.yaml", platform="macos"))

    suite = replay_quick_test_suite(QuickTestSuiteReplayRequest(current_directory=tmp_path, case_paths=paths, user_config_root=user_root))
    assert suite.status == "error"
    [directory] = list((user_root / "quick-test/.fsq/runs/macos").iterdir())
    errored = suite.cases[0]
    assert errored.run_id == directory.name
    assert errored.status == "error"
    assert errored.execution_result_path == directory / "execution-result.json"
    assert errored.evidence_manifest_path == directory / "evidence-manifest.json"
    assert errored.report_path == directory / "core-report.md"
    assert errored.report_path.is_file()
    assert json.loads(errored.execution_result_path.read_text(encoding="utf-8"))["outcome"] == "success"
    assert case.read_bytes() == source
    assert "Private cleanup detail" not in suite.model_dump_json()
    persisted = json.loads(suite.suite_result_path.read_text(encoding="utf-8"))
    assert persisted["cases"][0]["run_id"] == directory.name
    if include_preflight_failure:
        preflight = suite.cases[1]
        assert preflight.run_id is preflight.report_path is preflight.execution_result_path is preflight.evidence_manifest_path is None


@pytest.mark.parametrize("provider", ["azure_openai", "github_copilot"])
def test_suggest_preserves_deterministic_verdict_with_malformed_credentials(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str) -> None:
    user_root = tmp_path / "user"
    auth = user_root / "auth"
    auth.mkdir(parents=True)
    config = f"version: 3\nprovider:\n  type: {provider}\n  model: gpt-5\n"
    if provider == "azure_openai":
        config += "  base_url: https://example.openai.azure.com/openai/v1/\n"
        (auth / "azure-openai.json").write_text('{"private":"not-for-output"}', encoding="utf-8")
    else:
        (auth / "github-copilot-token.json").write_text('{"private":"not-for-output"}', encoding="utf-8")
        (auth / "github-copilot-provider-token.json").write_text("{}", encoding="utf-8")
    (user_root / "config.yaml").write_text(config, encoding="utf-8")
    source = _write_case(tmp_path / "fallback.fsq.yaml", platform="macos", app_id="com.apple.Calculator")
    source_bytes = source.read_bytes()
    _patch_replay_execution(monkeypatch, {})
    suite = replay_quick_test_suite(QuickTestSuiteReplayRequest(current_directory=tmp_path, case_paths=[source], user_config_root=user_root, suggest=True))
    [case] = suite.cases
    assert suite.status == case.status == "success"
    assert case.suggestion_path is case.candidate_case_path is None
    assert any("case.suggestion_failed" in warning for warning in case.warnings)
    assert "not-for-output" not in suite.model_dump_json()
    assert json.loads(case.execution_result_path.read_text(encoding="utf-8"))["outcome"] == "success"
    assert source.read_bytes() == source_bytes


def test_replay_android_three_tier_precedence_and_runtime_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    work_dir = tmp_path / "worktree"
    work_dir.mkdir()
    user_root = tmp_path / "user-fsq"
    case_path = _write_case(work_dir / "fsq-tests" / "android" / "login" / "smoke.fsq.yaml", platform="android", app_id="com.case.header")

    monkeypatch.setattr(
        core_module.AndroidDeviceDiscovery,
        "discover",
        lambda _self: AndroidDeviceDiscoveryResult(devices=(AndroidDevice(serial="emulator-5554", state="device"),)),
    )

    # Tier 3: Case header appId (no fsq.yaml, no --app)
    captured: dict[str, object] = {}
    _patch_replay_execution(monkeypatch, captured)
    result = replay_quick_test(QuickTestReplayRequest(case_path=case_path, current_directory=work_dir, user_config_root=user_root))
    assert result.status == "success"
    assert captured["app_id"] == "com.case.header"
    assert captured["serial"] == "emulator-5554"
    assert result.resolved_target == {"platform": "android", "app_id": "com.case.header", "device": "emulator-5554", "source": "case_header"}
    assert result.execution_result_path is not None
    assert result.execution_result_path.is_file()
    assert result.report_path is not None
    assert result.report_path.name == "report.html"
    assert result.report_path.is_file()
    assert result.evidence_manifest_path is not None
    assert result.evidence_manifest_path.is_file()
    # Zero Workspace registration / zero .fsq in project directory
    assert not (work_dir / ".fsq").exists()
    assert not (user_root / "config.yaml").exists()
    assert not (user_root / "quick-test/.fsq/config").exists()
    # Tier 2: project fsq.yaml overrides Case header appId
    (work_dir / "fsq.yaml").write_text("android:\n  app: com.project.config\n", encoding="utf-8")
    captured.clear()
    result = replay_quick_test(QuickTestReplayRequest(case_path=case_path, current_directory=work_dir, user_config_root=user_root))
    assert result.status == "success"
    assert captured["app_id"] == "com.project.config"
    assert result.resolved_target["source"] == "project_config"

    # Tier 1: CLI --app and --device override both fsq.yaml and Case header
    captured.clear()
    result = replay_quick_test(
        QuickTestReplayRequest(
            case_path=case_path,
            current_directory=work_dir,
            app="com.cli.override",
            device="pixel-9",
            user_config_root=user_root,
        )
    )
    assert result.status == "success"
    assert captured["app_id"] == "com.cli.override"
    assert captured["serial"] == "pixel-9"
    assert result.resolved_target == {"platform": "android", "app_id": "com.cli.override", "device": "pixel-9", "source": "cli"}


def test_replay_ios_and_macos_runtime_app_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    work_dir = tmp_path / "repo"
    work_dir.mkdir()
    user_root = tmp_path / "user-fsq"

    ios_case = _write_case(work_dir / "ios.fsq.yaml", platform="ios", app_id="com.apple.Preferences")
    monkeypatch.setattr(
        core_module.IOSDeviceDiscovery,
        "discover",
        lambda _self: IOSDeviceDiscoveryResult(devices=(IOSDevice(udid="SIM-UDID-1", name="iPhone 16", kind="simulator", state="booted"),)),
    )
    captured: dict[str, object] = {}
    _patch_replay_execution(monkeypatch, captured)
    ios_result = replay_quick_test(QuickTestReplayRequest(case_path=ios_case, current_directory=work_dir, app="com.override.ios", device="SIM-UDID-1", user_config_root=user_root))
    assert ios_result.status == "success"
    assert captured["bundle_id"] == "com.override.ios"
    assert captured["udid"] == "SIM-UDID-1"
    assert ios_result.resolved_target == {"platform": "ios", "bundle_id": "com.override.ios", "device": "SIM-UDID-1", "source": "cli"}

    macos_case = _write_case(work_dir / "macos.fsq.yaml", platform="macos", app_id="com.apple.TextEdit")
    captured.clear()
    mac_result = replay_quick_test(QuickTestReplayRequest(case_path=macos_case, current_directory=work_dir, app="com.apple.Calculator", user_config_root=user_root))
    assert mac_result.status == "success"
    assert captured["bundle_id"] == "com.apple.Calculator"
    assert mac_result.resolved_target == {"platform": "macos", "bundle_id": "com.apple.Calculator", "source": "cli"}


def test_strict_physical_ios_signing_uses_only_local_operator_configuration(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    user_root = tmp_path / "user"
    source = _write_case(tmp_path / "ios.fsq.yaml", platform="ios", app_id="com.example.app")
    captured: dict[str, object] = {}
    _patch_replay_execution(monkeypatch, captured)
    monkeypatch.setattr(
        core_module.IOSDeviceDiscovery,
        "discover",
        lambda _self: IOSDeviceDiscoveryResult(devices=(IOSDevice(udid="physical-1", name="Device", kind="device", state="connected"),)),
    )
    request = QuickTestReplayRequest(case_path=source, current_directory=tmp_path, device="physical-1", user_config_root=user_root)
    with pytest.raises(ApplicationError) as error:
        replay_quick_test(request)
    assert error.value.details["reason"] == "ios_wda_signing_required"
    assert not (user_root / "quick-test").exists()
    assert not captured

    user_root.mkdir(exist_ok=True)
    signing = user_root / "ios-signing.yaml"
    signing.write_text("xcode_org_id: PRIVATE_TEAM\nxcode_signing_id: PRIVATE_IDENTITY\n", encoding="utf-8")
    result = replay_quick_test(request)
    assert result.status == "success"
    assert captured["udid"] == "physical-1"
    assert captured["bundle_id"] == "com.example.app"
    assert captured["harness_settings"].ios.xcode_org_id == "PRIVATE_TEAM"
    assert "PRIVATE_TEAM" not in result.model_dump_json()
    assert "PRIVATE_TEAM" not in result.execution_result_path.read_text(encoding="utf-8")


def test_replay_does_not_run_a_case_changed_after_selection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import hashlib

    source = _write_case(tmp_path / "selected.fsq.yaml", platform="macos", app_id="com.apple.Calculator")
    expected = hashlib.sha256(source.read_bytes()).hexdigest()
    _write_case(source, platform="macos", app_id="com.apple.TextEdit")
    monkeypatch.setattr(core_module.HarnessFactory, "create_harness", lambda *a, **k: pytest.fail("changed source must not start a Harness"))
    with pytest.raises(ApplicationError) as error:
        replay_quick_test(QuickTestReplayRequest(case_path=source, current_directory=tmp_path, user_config_root=tmp_path), expected_source_sha256=expected)
    assert error.value.code == ApplicationErrorCode.RUN_SOURCE_CHANGED
    assert not (tmp_path / "quick-test").exists()


def test_replay_windows_preset_lookup_env_expansion_and_local_exe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    work_dir = tmp_path / "win-repo"
    work_dir.mkdir()
    user_root = tmp_path / "user-fsq"

    fake_local_app_data = tmp_path / "LocalAppData"
    canary_exe = fake_local_app_data / "Microsoft" / "Edge SxS" / "Application" / "msedge.exe"
    canary_exe.parent.mkdir(parents=True)
    canary_exe.write_bytes(b"MZ")
    monkeypatch.setenv("FSQ_TEST_LOCALAPPDATA", str(fake_local_app_data))

    custom_exe = work_dir / "out" / "Default" / "msedge.exe"
    custom_exe.parent.mkdir(parents=True)
    custom_exe.write_bytes(b"MZ")

    fake_catalogue = (
        WindowsApplicationConfig(
            id="edge-canary",
            name="Microsoft Edge Canary",
            description="Microsoft Edge Canary channel browser",
            path_candidates=(r"$FSQ_TEST_LOCALAPPDATA/Microsoft/Edge SxS/Application/msedge.exe",),
            window_title_re=".*Edge.*",
        ),
    )
    monkeypatch.setattr(replay_module, "load_windows_application_catalogue", lambda: fake_catalogue)

    win_case = _write_case(work_dir / "win.fsq.yaml", platform="windows", app_id="edge-canary")
    captured: dict[str, object] = {}
    _patch_replay_execution(monkeypatch, captured)

    # Case header preset resolution with env var expansion + window_title_re
    preset_result = replay_quick_test(QuickTestReplayRequest(case_path=win_case, current_directory=work_dir, user_config_root=user_root))
    assert preset_result.status == "success"
    win_settings = captured["harness_settings"].windows
    assert win_settings.app_path == canary_exe.resolve()
    assert win_settings.window_title_re == ".*Edge.*"
    assert preset_result.resolved_target["preset_id"] == "edge-canary"
    assert preset_result.resolved_target["source"] == "case_header"

    # CLI --app local repo-relative .exe override
    captured.clear()
    exe_result = replay_quick_test(QuickTestReplayRequest(case_path=win_case, current_directory=work_dir, app="out/Default/msedge.exe", user_config_root=user_root))
    assert exe_result.status == "success"
    win_settings = captured["harness_settings"].windows
    assert win_settings.app_path == custom_exe.resolve()
    assert win_settings.window_title_re is None
    assert exe_result.resolved_target == {"platform": "windows", "app_path": str(custom_exe.resolve()), "source": "cli"}


@pytest.mark.parametrize("platform", ["android", "ios", "macos", "windows"])
def test_replay_native_case_missing_app_fails_without_llm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: str) -> None:
    work_dir = tmp_path / "empty-dir"
    work_dir.mkdir()
    case_path = _write_case(work_dir / f"{platform}.fsq.yaml", platform=platform, app_id=None)
    monkeypatch.setattr(
        "fsq_agent.ai_services._factory.build_model_provider_session",
        lambda *_args, **_kwargs: pytest.fail("Missing target must never call LLM."),
    )
    with pytest.raises(ApplicationError) as exc_info:
        replay_quick_test(QuickTestReplayRequest(case_path=case_path, current_directory=work_dir, user_config_root=tmp_path / "user"))
    assert exc_info.value.code == ApplicationErrorCode.QUICK_TEST_APPLICATION_MISSING
    assert exc_info.value.category == ApplicationErrorCategory.REQUEST_VALIDATION
    assert "--app" in (exc_info.value.action or "")
    assert "fsq.yaml" in (exc_info.value.action or "")


def test_replay_web_compat_and_mutually_exclusive_flags(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    work_dir = tmp_path / "web-dir"
    work_dir.mkdir()
    user_root = tmp_path / "user-fsq"
    web_case = _write_case(work_dir / "web.fsq.yaml", platform="web")
    native_case = _write_case(work_dir / "mac.fsq.yaml", platform="macos", app_id="com.apple.Calculator")

    with pytest.raises(ApplicationError) as exc_info:
        replay_quick_test(QuickTestReplayRequest(case_path=web_case, current_directory=work_dir, app="chrome", user_config_root=user_root))
    assert exc_info.value.code == ApplicationErrorCode.CASE_INVALID
    assert exc_info.value.category == ApplicationErrorCategory.REQUEST_VALIDATION

    with pytest.raises(ApplicationError) as exc_info:
        replay_quick_test(QuickTestReplayRequest(case_path=native_case, current_directory=work_dir, url="https://example.com", user_config_root=user_root))
    assert exc_info.value.code == ApplicationErrorCode.CASE_INVALID
    assert exc_info.value.category == ApplicationErrorCategory.REQUEST_VALIDATION

    fake_chrome = tmp_path / "Google Chrome.app" / "Contents" / "MacOS" / "Google Chrome"
    fake_chrome.parent.mkdir(parents=True)
    fake_chrome.write_bytes(b"bin")
    fake_chrome.chmod(0o755)
    monkeypatch.setattr(
        replay_module.PlatformRuntimeService,
        "discover_web_executables",
        lambda _self, channel: [fake_chrome] if channel == "chrome" else [],
    )
    monkeypatch.setattr(replay_module.PlatformRuntimeService, "web_executable_matches_channel", lambda _self, channel, path: channel == "chrome" and path == fake_chrome)

    captured: dict[str, object] = {}
    _patch_replay_execution(monkeypatch, captured)
    result = replay_quick_test(QuickTestReplayRequest(case_path=web_case, current_directory=work_dir, device="chrome", url="https://example.com/demo", user_config_root=user_root))
    assert result.status == "success"
    assert captured["harness_settings"].web.channel == "chrome"
    assert captured["harness_settings"].web.base_url == "https://example.com/demo"
    assert result.resolved_target["url"] == "https://example.com/demo"


def test_cli_quick_test_replay_zero_workspace_smoke_and_sandbox_rejection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    isolated_dir = tmp_path / "fresh-worktree"
    isolated_dir.mkdir()
    user_root = tmp_path / "user-fsq"
    case_path = _write_case(isolated_dir / "fsq-tests" / "macos" / "calc" / "smoke.fsq.yaml", platform="macos", app_id="com.apple.Calculator")
    win_case = _write_case(isolated_dir / "fsq-tests" / "windows" / "notepad" / "smoke.fsq.yaml", platform="windows", app_id="notepad")

    monkeypatch.chdir(isolated_dir)
    monkeypatch.setattr(replay_module, "_run_store_root", lambda _root: user_root / "quick-test")
    captured: dict[str, object] = {}
    _patch_replay_execution(monkeypatch, captured)

    runner = CliRunner()
    res = runner.invoke(cli_main, ["--output", "json", "quick-test", "replay", str(case_path), "--app", "com.apple.Notes"])
    assert res.exit_code == 0, res.output
    envelope = json.loads(res.output)
    assert envelope["schema_version"] == "fsq.machine/v1"
    assert envelope["operation"] == "quick-test.replay"
    assert envelope["status"] == "success"
    assert envelope["result"]["platform"] == "macos"
    assert envelope["result"]["total"] == 1
    assert envelope["result"]["passed"] == 1
    assert envelope["result"]["cases"][0]["resolved_target"]["bundle_id"] == "com.apple.Notes"
    assert Path(envelope["result"]["cases"][0]["report_path"]).is_file()
    assert Path(envelope["result"]["cases"][0]["execution_result_path"]).is_file()
    assert not (isolated_dir / ".fsq").exists()

    # --sandbox wsb on Windows Case now delegates to Windows Sandbox runner (quick_test_replay)
    from fsq_agent.adapters.cli._windows_sandbox import SandboxExecutionOutcome

    delegated_specs = []
    monkeypatch.setattr(
        "fsq_agent.adapters.cli._main.execute_in_windows_sandbox",
        lambda spec, **_kw: (
            delegated_specs.append(spec)
            or SandboxExecutionOutcome(
                exit_code=0,
                terminal_record={"type": "result", "status": "success", "result": {"status": "success", "run_id": "wsb-run-1"}},
                stderr_text="",
            )
        ),
    )
    wsb_res = runner.invoke(cli_main, ["--output", "json", "quick-test", "replay", str(win_case), "--sandbox", "wsb"])
    assert wsb_res.exit_code == 0, wsb_res.output
    assert delegated_specs
    assert delegated_specs[-1].kind == "quick_test_replay"
    # --sandbox wsb on non-Windows Case must also fail explicitly (exit 2)
    non_win_wsb = runner.invoke(cli_main, ["--output", "json", "quick-test", "replay", str(case_path), "--sandbox", "wsb"])
    assert non_win_wsb.exit_code == 2
    non_win_env = json.loads(non_win_wsb.output)
    assert non_win_env["type"] == "error"
    assert non_win_env["error"]["category"] == "request_validation"

    # Non-existent Case path exits 2 cleanly
    missing_res = runner.invoke(cli_main, ["--output", "json", "quick-test", "replay", "missing.fsq.yaml"])
    assert missing_res.exit_code == 2
    missing_env = json.loads(missing_res.output)
    assert missing_env["error"]["code"] == "case.not_found"


def test_replay_project_config_target_id_web_ambiguity_and_desktop_device_rejection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    work_dir = tmp_path / "cfg-repo"
    work_dir.mkdir()
    user_root = tmp_path / "user-fsq"

    # 1. Android fsq.yaml target_id honored when --device omitted
    android_case = _write_case(work_dir / "android.fsq.yaml", platform="android", app_id="com.case.app")
    (work_dir / "fsq.yaml").write_text("android:\n  target_id: emulator-7777\n", encoding="utf-8")
    captured: dict[str, object] = {}
    _patch_replay_execution(monkeypatch, captured)
    res_android = replay_quick_test(QuickTestReplayRequest(case_path=android_case, current_directory=work_dir, user_config_root=user_root))
    assert res_android.status == "success"
    assert captured["serial"] == "emulator-7777"
    assert res_android.resolved_target["device"] == "emulator-7777"

    # 2. Web multiple browser channels without --device or fsq.yaml target_id raises explicit ambiguity error (no silent selection)
    web_case = _write_case(work_dir / "web.fsq.yaml", platform="web")
    fake_chrome = tmp_path / "Google Chrome.app" / "Contents" / "MacOS" / "Google Chrome"
    fake_edge = tmp_path / "Microsoft Edge.app" / "Contents" / "MacOS" / "Microsoft Edge"
    for exe in (fake_chrome, fake_edge):
        exe.parent.mkdir(parents=True)
        exe.write_bytes(b"bin")
        exe.chmod(0o755)
    monkeypatch.setattr(
        replay_module.PlatformRuntimeService,
        "discover_web_executables",
        lambda _self, channel: [fake_chrome] if channel == "chrome" else ([fake_edge] if channel == "msedge" else []),
    )
    monkeypatch.setattr(
        replay_module.PlatformRuntimeService,
        "web_executable_matches_channel",
        lambda _self, channel, path: (channel == "chrome" and path == fake_chrome) or (channel == "msedge" and path == fake_edge),
    )
    with pytest.raises(ApplicationError) as ambig_exc:
        replay_quick_test(QuickTestReplayRequest(case_path=web_case, current_directory=work_dir, user_config_root=user_root))
    assert ambig_exc.value.code == ApplicationErrorCode.QUICK_TEST_INSUFFICIENT
    assert ambig_exc.value.category == ApplicationErrorCategory.REQUEST_VALIDATION

    # 3. Web fsq.yaml target_id + url honored when CLI flags omitted
    (work_dir / "fsq.yaml").write_text("web:\n  target_id: msedge\n  url: https://cfg.example.com\n", encoding="utf-8")
    captured.clear()
    res_web = replay_quick_test(QuickTestReplayRequest(case_path=web_case, current_directory=work_dir, user_config_root=user_root))
    assert res_web.status == "success"
    assert captured["harness_settings"].web.channel == "msedge"
    assert captured["harness_settings"].web.base_url == "https://cfg.example.com"
    assert res_web.resolved_target["source"] == "project_config"

    # 4. --device rejected on desktop platforms (macos/windows)
    mac_case = _write_case(work_dir / "mac.fsq.yaml", platform="macos", app_id="com.apple.Calculator")
    with pytest.raises(ApplicationError) as dev_exc:
        replay_quick_test(QuickTestReplayRequest(case_path=mac_case, current_directory=work_dir, device="dev-1", user_config_root=user_root))
    assert dev_exc.value.code == ApplicationErrorCode.CASE_INVALID
    assert dev_exc.value.category == ApplicationErrorCategory.REQUEST_VALIDATION

    # 5. Legacy *.codex.yaml emits deprecation warning
    legacy_case = _write_case(work_dir / "legacy.codex.yaml", platform="macos", app_id="com.apple.Calculator")
    captured.clear()
    res_legacy = replay_quick_test(QuickTestReplayRequest(case_path=legacy_case, current_directory=work_dir, user_config_root=user_root))
    assert res_legacy.status == "success"
    assert any("case.suffix_deprecated" in warning for warning in res_legacy.warnings)
    # 6. CLI invalid fsq.yaml exits 3 (CONFIGURATION_INVALID) and inherited windows.sandbox: wsb exits 2
    runner = CliRunner()
    monkeypatch.chdir(work_dir)
    (work_dir / "fsq.yaml").write_text("unknown_top_key: true\n", encoding="utf-8")
    bad_cfg = runner.invoke(cli_main, ["--output", "json", "quick-test", "replay", str(mac_case)])
    assert bad_cfg.exit_code == 3
    bad_cfg_env = json.loads(bad_cfg.output)
    assert bad_cfg_env["error"]["code"] == "configuration.invalid"
    assert bad_cfg_env["error"]["category"] == "configuration"

    win_case = _write_case(work_dir / "win.fsq.yaml", platform="windows", app_id="notepad")
    (work_dir / "fsq.yaml").write_text("windows:\n  sandbox: wsb\n", encoding="utf-8")
    inherited_specs = []
    from fsq_agent.adapters.cli._windows_sandbox import SandboxExecutionOutcome

    monkeypatch.setattr(
        "fsq_agent.adapters.cli._main.execute_in_windows_sandbox",
        lambda spec, **_kw: (
            inherited_specs.append(spec)
            or SandboxExecutionOutcome(
                exit_code=0,
                terminal_record={"type": "result", "status": "success", "result": {"status": "success", "run_id": "wsb-inherited"}},
                stderr_text="",
            )
        ),
    )
    inherited_wsb = runner.invoke(cli_main, ["--output", "json", "quick-test", "replay", str(win_case)])
    assert inherited_wsb.exit_code == 0, inherited_wsb.output
    assert inherited_specs
    assert inherited_specs[-1].kind == "quick_test_replay"


def test_replay_quick_test_windows_launch_args_and_window_title_re_and_rejections(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    work_dir = tmp_path / "win-replay"
    work_dir.mkdir()
    user_root = tmp_path / "user-fsq"
    exe = work_dir / "app.exe"
    exe.write_bytes(b"MZ")
    win_case = _write_case(work_dir / "win.fsq.yaml", platform="windows")
    mac_case = _write_case(work_dir / "mac.fsq.yaml", platform="macos", app_id="com.apple.Calculator")

    captured: dict[str, object] = {}
    _patch_replay_execution(monkeypatch, captured)

    res = replay_quick_test(
        QuickTestReplayRequest(
            case_path=win_case,
            current_directory=work_dir,
            app="app.exe",
            launch_args=["--profile-directory=Default", "--lang=en-US"],
            window_title_re=".*Custom Edge.*",
            user_config_root=user_root,
        )
    )
    assert res.status == "success"
    assert captured["harness_settings"].windows.launch_args == ["--profile-directory=Default", "--lang=en-US"]
    assert captured["harness_settings"].windows.window_title_re == ".*Custom Edge.*"
    assert res.resolved_target["launch_args"] == ["--profile-directory=Default", "--lang=en-US"]
    assert res.resolved_target["window_title_re"] == ".*Custom Edge.*"

    # Non-Windows Case rejects launch_args and window_title_re with CASE_INVALID
    with pytest.raises(ApplicationError) as non_win_exc:
        replay_quick_test(
            QuickTestReplayRequest(
                case_path=mac_case,
                current_directory=work_dir,
                launch_args=["--foo"],
                user_config_root=user_root,
            )
        )
    assert non_win_exc.value.code == ApplicationErrorCode.CASE_INVALID
    assert non_win_exc.value.category == ApplicationErrorCategory.REQUEST_VALIDATION

    # Invalid regex rejected with CASE_INVALID
    with pytest.raises(ApplicationError) as bad_re_exc:
        replay_quick_test(
            QuickTestReplayRequest(
                case_path=win_case,
                current_directory=work_dir,
                app="app.exe",
                window_title_re="[unclosed",
                user_config_root=user_root,
            )
        )
    assert bad_re_exc.value.code == ApplicationErrorCode.CASE_INVALID
    assert bad_re_exc.value.category == ApplicationErrorCategory.REQUEST_VALIDATION


def test_replay_quick_test_event_sink_and_cli_jsonl_progress(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    work_dir = tmp_path / "stream-replay"
    work_dir.mkdir()
    user_root = tmp_path / "user-fsq"
    mac_case = _write_case(work_dir / "mac.fsq.yaml", platform="macos", app_id="com.apple.Calculator")

    captured: dict[str, object] = {}
    _patch_replay_execution(monkeypatch, captured)

    seen_events: list[dict[str, object]] = []
    res = replay_quick_test(
        QuickTestReplayRequest(case_path=mac_case, current_directory=work_dir, user_config_root=user_root),
        event_sink=seen_events.append,
    )
    assert res.status == "success"
    assert seen_events[0]["phase"] == "preparing"
    [allocation] = [ev for ev in seen_events if ev.get("phase") == "running"]
    assert allocation["run_id"] == res.run_id
    assert allocation["source_steps"][0]["metadata"]["authored_action_name"] == "waitMs"
    assert any(ev.get("event_type") == "step_start" for ev in seen_events)
    assert any(ev.get("event_type") == "step_result" and ev["result"]["status"] == "passed" for ev in seen_events)
    assert seen_events[-1]["phase"] == "finalizing"
    assert seen_events[-1]["run_id"] == res.run_id

    # CLI --output jsonl emits event records followed by a single terminal result record (no duplicate events)
    monkeypatch.chdir(work_dir)
    monkeypatch.setattr(
        "fsq_agent.application._quick_test_replay.replay_quick_test",
        lambda req, *, event_sink=None, visual_assertion_policy_resolver=None, cancel_check=None: (
            (event_sink({"phase": "preparing", "message": "Preparing..."}) if event_sink else None),
            (event_sink({"phase": "running", "event_type": "step_start", "step_id": "step-1"}) if event_sink else None),
            (event_sink({"phase": "finalizing", "run_id": res.run_id, "status": "success", "message": "Finalizing..."}) if event_sink else None),
            res,
        )[-1],
    )
    cli_res = CliRunner().invoke(cli_main, ["--output", "jsonl", "quick-test", "replay", str(mac_case)])
    assert cli_res.exit_code == 0, cli_res.output
    records = [json.loads(line) for line in cli_res.output.splitlines() if line.strip()]
    event_records = [rec for rec in records if rec["type"] == "event"]
    result_records = [rec for rec in records if rec["type"] == "result"]
    phases = [rec["event"]["phase"] for rec in event_records]
    assert phases[0] == "suite_preparing"
    assert "suite_case_started" in phases
    assert "preparing" in phases
    assert "running" in phases
    assert "finalizing" in phases
    assert "suite_case_completed" in phases
    assert phases[-1] == "suite_finalizing"
    assert len(result_records) == 1
    assert records[-1]["type"] == "result"


def test_cli_quick_test_replay_wsb_forwards_app_source_from_project_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from fsq_agent.adapters.cli._windows_sandbox import SandboxExecutionOutcome

    work_dir = tmp_path / "wsb-src-repo"
    work_dir.mkdir()
    win_case = _write_case(work_dir / "win.fsq.yaml", platform="windows")
    (work_dir / "fsq.yaml").write_text("windows:\n  app: edge-canary\n  sandbox: wsb\n", encoding="utf-8")

    seen_specs = []
    monkeypatch.setattr(
        "fsq_agent.adapters.cli._main.execute_in_windows_sandbox",
        lambda spec, **_kw: (
            seen_specs.append(spec)
            or SandboxExecutionOutcome(
                exit_code=0,
                terminal_record={"type": "result", "status": "success", "result": {"status": "success", "run_id": "wsb-src-1"}},
                stderr_text="",
            )
        ),
    )
    monkeypatch.chdir(work_dir)
    runner = CliRunner()

    # Inherited from fsq.yaml -> app_source == "project_config"
    cfg_res = runner.invoke(cli_main, ["--output", "json", "quick-test", "replay", str(win_case)])
    assert cfg_res.exit_code == 0, cfg_res.output
    assert seen_specs[-1].app == "edge-canary"
    assert seen_specs[-1].app_source == "project_config"

    # Explicit CLI --app -> app_source == "cli"
    cli_res = runner.invoke(cli_main, ["--output", "json", "quick-test", "replay", str(win_case), "--app", "notepad"])
    assert cli_res.exit_code == 0, cli_res.output
    assert seen_specs[-1].app == "notepad"
    assert seen_specs[-1].app_source == "cli"


def test_replay_quick_test_event_sink_redacts_api_key_and_percent_encoded_secrets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    work_dir = tmp_path / "secret-stream-replay"
    work_dir.mkdir()
    user_root = tmp_path / "user-fsq"
    ios_case = _write_case(work_dir / "ios-secret.fsq.yaml", platform="ios", app_id="com.apple.Preferences")

    monkeypatch.setattr(
        core_module.IOSDeviceDiscovery,
        "discover",
        lambda _self: IOSDeviceDiscoveryResult(devices=(IOSDevice(udid="SIM-UDID-1", name="iPhone 16", kind="simulator", state="booted"),)),
    )

    raw_load_platform_settings = replay_module.load_platform_settings

    def fake_load_settings(platform: str, *, user_config_root: Path | None = None, load_provider=True):
        loaded = raw_load_platform_settings(platform, user_config_root=user_config_root, load_provider=load_provider)
        loaded.agent_runtime.api_key = "sk-live-agent-secret-999"
        loaded.runtime_secrets.set_values({"OAUTH_STATE": "secret/token=123"})
        loaded.harness.ios.xcode_org_id = "TEAMSECRET9"
        loaded.harness.ios.xcode_signing_id = "Apple Dev Secret Identity"
        loaded.harness.ios.updated_wda_bundle_id = "com.private.wda.secret"
        return loaded

    monkeypatch.setattr(replay_module, "load_platform_settings", fake_load_settings)

    class _LeakingHarness(_FakeHarness):
        def before_action(self, _step, _context) -> None:
            raise RuntimeError("Upstream failed using sk-live-agent-secret-999 and redirect https://auth.example.com/callback?next=secret%2Ftoken%3D123 for TEAMSECRET9 / com.private.wda.secret")

    def fake_create_harness(self, *, platform: str, **_kwargs):
        return _LeakingHarness(captured={}, platform=platform)

    monkeypatch.setattr(core_module.HarnessFactory, "create_harness", fake_create_harness)
    monkeypatch.setattr(core_module, "validate_strict_core_settings", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(replay_module, "diagnose_platform_settings", lambda *_args, **_kw: SimpleNamespace(commands=SimpleNamespace(case_test=SimpleNamespace(status="ready"))))

    seen_events: list[dict[str, object]] = []
    res = replay_quick_test(
        QuickTestReplayRequest(case_path=ios_case, current_directory=work_dir, user_config_root=user_root),
        event_sink=seen_events.append,
    )
    assert res.status == "failed"
    assert any(ev.get("event_type") in {"step_error", "phase_finish"} for ev in seen_events)

    serialized_events = json.dumps(seen_events)
    assert "sk-live-agent-secret-999" not in serialized_events
    assert "secret%2Ftoken%3D123" not in serialized_events
    assert "secret/token=123" not in serialized_events
    assert "TEAMSECRET9" not in serialized_events
    assert "com.private.wda.secret" not in serialized_events


def test_cli_quick_test_wsb_subdirectory_resolves_project_relative_exe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from fsq_agent.adapters.cli._windows_sandbox import SandboxExecutionOutcome

    project_root = tmp_path / "win-project"
    nested_cwd = project_root / "sub" / "nested"
    nested_cwd.mkdir(parents=True)
    exe_file = project_root / "build" / "app.exe"
    exe_file.parent.mkdir(parents=True)
    exe_file.write_bytes(b"MZ")
    (project_root / "fsq.yaml").write_text("windows:\n  app: build/app.exe\n  sandbox: wsb\n", encoding="utf-8")
    win_case = _write_case(project_root / "cases" / "smoke.fsq.yaml", platform="windows")

    seen_specs = []
    monkeypatch.setattr(
        "fsq_agent.adapters.cli._main.execute_in_windows_sandbox",
        lambda spec, **_kw: (
            seen_specs.append(spec)
            or SandboxExecutionOutcome(
                exit_code=0,
                terminal_record={"type": "result", "status": "success", "result": {"status": "success", "run_id": "wsb-sub-1"}},
                stderr_text="",
            )
        ),
    )
    monkeypatch.chdir(nested_cwd)
    runner = CliRunner()

    replay_res = runner.invoke(cli_main, ["--output", "json", "quick-test", "replay", str(win_case), "--sandbox", "wsb"])
    assert replay_res.exit_code == 0, replay_res.output
    assert seen_specs[-1].kind == "quick_test_replay"
    assert seen_specs[-1].app == str(exe_file.resolve())
    assert seen_specs[-1].app_source == "project_config"

    run_res = runner.invoke(
        cli_main,
        ["--output", "json", "quick-test", "run", "--platform", "windows", "--goal", "Verify main window", "--sandbox", "wsb"],
    )
    assert run_res.exit_code == 0, run_res.output
    assert seen_specs[-1].kind == "quick_test_run"
    assert seen_specs[-1].app == str(exe_file.resolve())
    assert seen_specs[-1].app_source == "project_config"

    # Invalid fsq.yaml app path (e.g. parent traversal when resolve_app_path rejects it) maps to CONFIGURATION_INVALID (exit 3)
    from fsq_agent.config import ProjectConfig

    monkeypatch.setattr(
        ProjectConfig,
        "resolve_app_path",
        lambda _self, _raw: (_ for _ in ()).throw(replay_module.ConfigurationError("Project fsq.yaml path escapes the project root.", context={"field": "app", "reason": "path_escape"})),
    )
    bad_replay = runner.invoke(cli_main, ["--output", "json", "quick-test", "replay", str(win_case), "--sandbox", "wsb"])
    assert bad_replay.exit_code == 3, bad_replay.output
    assert json.loads(bad_replay.output)["error"]["code"] == "configuration.invalid"
