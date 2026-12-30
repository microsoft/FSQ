# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from __future__ import annotations

import contextlib
import json
import sys
from pathlib import Path
from subprocess import CompletedProcess
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest

from fsq_agent._capability_bootstrap import build_capability_registry
from fsq_agent.adapters.cli import _windows_sandbox as wsb_runner
from fsq_agent.adapters.cli import _wsb_artifacts as wsb_artifacts
from fsq_agent.adapters.cli import _wsb_lease as wsb_lease
from fsq_agent.application import ApplicationError, ApplicationErrorCode, QuickTestSandboxSpec
from fsq_agent.case_dsl import FsqCaseLoader, FsqExecutableStepAdapter
from fsq_agent.config import Settings
from fsq_agent.drivers.web._playwright import PlaywrightWebDriver

if TYPE_CHECKING:
    from fsq_agent.core import CapabilityRegistry
from fsq_agent.drivers.windows._pywinauto import PywinautoWindowsDriver
from fsq_agent.execution import (
    cleanup_case_profile_dir,
    create_case_profile_dir,
    resolve_effective_isolation,
    run_strict_lifecycle_case,
)
from fsq_agent.harnesses._windows import WindowsHarness
from fsq_agent.models import (
    HarnessActionResult,
    HarnessArtifactRef,
    HarnessContext,
    WebStartBrowserParams,
    WindowsLaunchAppParams,
)


def _create_symlink_or_skip(link_path: Path, target_path: Path, *, target_is_directory: bool = False) -> None:
    try:
        link_path.symlink_to(target_path, target_is_directory=target_is_directory)
    except OSError as exc:
        pytest.skip(f"Symlink creation unavailable on this platform/environment: {exc}")


class _FakeStartedApp:
    def __init__(self, pid: int = 4321) -> None:
        self.process = pid


class _FakeApplicationClass:
    def __init__(self, started_cmds: list[str]) -> None:
        self._started_cmds = started_cmds

    def __call__(self, *, backend: str) -> _FakeApplicationClass:
        return self

    def start(self, cmd: str) -> _FakeStartedApp:
        self._started_cmds.append(cmd)
        return _FakeStartedApp()


def _make_stubbed_windows_driver(
    *,
    app_path: str,
    launch_args: list[str] | None = None,
    case_profile_dir: Path | None = None,
) -> tuple[PywinautoWindowsDriver, list[str]]:
    started_cmds: list[str] = []
    driver = PywinautoWindowsDriver(
        app_path=app_path,
        launch_args=launch_args,
        case_profile_dir=case_profile_dir,
    )
    driver._application_cls = lambda: _FakeApplicationClass(started_cmds)  # type: ignore[method-assign]
    driver._snapshot_pre_launch_state = lambda _norm: (set(), set(), set(), set())  # type: ignore[method-assign]
    driver._resolve_main_window = lambda **_: object()  # type: ignore[method-assign]
    driver._ensure_window_foreground = lambda _win: None  # type: ignore[method-assign]
    driver._settle_browser_after_launch = lambda _norm: None  # type: ignore[method-assign]
    driver._cleanup_owned_target = lambda: None  # type: ignore[method-assign]
    return driver, started_cmds


def _make_minimal_strict_registry() -> CapabilityRegistry:
    return build_capability_registry(platform="windows")


class _ProfileObservingHarness:
    def __init__(self, driver: PywinautoWindowsDriver, *, fail_on_action: str | None = None) -> None:
        self.driver = driver
        self.fail_on_action = fail_on_action
        self.launched_results: list[dict[str, object]] = []
        self.observed_profile_dirs: list[Path | None] = []

    def configure_case_profile_dir(self, profile_dir: Path | None) -> None:
        self.driver.configure_case_profile_dir(profile_dir)

    def get_context(self) -> HarnessContext:
        return HarnessContext(platform="windows", session_id="test-win", metadata={"app_launched": True})

    def action_space(self) -> dict[str, object]:
        return {}

    def before_action(self, _step, _context) -> None:
        return None

    def after_action(self, _step, _context, _action_result) -> None:
        return None

    def capture_artifact(self, kind: str, reason: str, context, step_id: str, phase: str) -> HarnessArtifactRef:
        _ = context
        return HarnessArtifactRef(
            artifact_id=f"{step_id}-{phase}-{kind}",
            kind=kind,
            path=Path(f"artifacts/raw/{step_id}-{phase}-{reason}.{kind}"),
        )

    def classify_error(self, _error: BaseException, _phase: str, _step: object) -> str:
        return "unknown"

    def invoke_action(self, step, _context) -> HarnessActionResult:
        if self.fail_on_action is not None and (step.action_name == self.fail_on_action or step.action_name.endswith(self.fail_on_action)):
            return HarnessActionResult(
                status="failed",
                action_name=step.action_name,
                failure_category="assertion_error",
                error_message=f"Simulated body failure in {step.action_name}",
            )
        if step.action_name in {"launchApp", "launch_app", "windows_launch_app"}:
            self.observed_profile_dirs.append(self.driver._case_profile_dir)
            params = WindowsLaunchAppParams.model_validate(step.params)
            raw = self.driver._launch_app(params)
            self.launched_results.append(raw)
            return HarnessActionResult(status="passed", action_name=step.action_name, output=raw.get("output"))
        if step.action_name in {"killApp", "kill_app", "windows_kill_app"}:
            self.driver._launched = False
            return HarnessActionResult(status="passed", action_name=step.action_name, output={"killed": True})
        return HarnessActionResult(status="passed", action_name=step.action_name, output={"ok": True})


# ---------------------------------------------------------------------------
# 1. Effective isolation precedence & Case profile lifecycle
# ---------------------------------------------------------------------------


def test_resolve_effective_isolation_precedence() -> None:
    assert resolve_effective_isolation(None, None) == "clean"
    assert resolve_effective_isolation(None, "none") == "none"
    assert resolve_effective_isolation(None, "clean") == "clean"
    assert resolve_effective_isolation("clean", "none") == "clean"
    assert resolve_effective_isolation("none", "clean") == "none"


def test_clean_case_reuses_same_profile_dir_across_multiple_launches_and_cleans_up(tmp_path: Path) -> None:
    case_path = tmp_path / "restart.fsq.yaml"
    case_path.write_text(
        "schemaVersion: fsq.ai-test/v1\n"
        "name: CrossRestartPersistence\n"
        "platform: windows\n"
        "---\n"
        "- launchApp:\n"
        "    extra_args:\n"
        "      - https://first.example.test\n"
        "- killApp\n"
        "- launchApp:\n"
        "    extra_args:\n"
        "      - https://second.example.test\n",
        encoding="utf-8",
    )
    case = FsqCaseLoader().load_case(case_path)
    registry = _make_minimal_strict_registry()
    snapshot = registry.snapshot()
    steps = FsqExecutableStepAdapter(registry_snapshot=snapshot).to_executable_steps(case)

    driver, _cmds = _make_stubbed_windows_driver(
        app_path=r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        launch_args=["--inprivate", "--lang=en-US", "https://platform.example.test"],
    )
    harness = _ProfileObservingHarness(driver)
    settings = Settings()
    settings.harness.platform = "windows"
    settings.cases.dir = tmp_path
    run_dir = tmp_path / "run"
    run_dir.mkdir()

    try:
        run_strict_lifecycle_case(
            case_path=case_path,
            case=case,
            settings=settings,
            harness=harness,  # type: ignore[arg-type]
            output_dir=run_dir,
            run_id="run-clean-restart",
            registry=registry,
            registry_snapshot=snapshot,
            resolve_steps=lambda s, _c: s,
            resolved_steps_by_path={case_path.resolve(): steps},
            cases_by_path={case_path.resolve(): case},
        )
    finally:
        driver.close()

    assert len(harness.launched_results) == 2
    assert len(harness.observed_profile_dirs) == 2
    profile_dir = harness.observed_profile_dirs[0]
    assert profile_dir is not None
    assert harness.observed_profile_dirs[1] == profile_dir

    first_args = harness.launched_results[0]["output"]["launch_args"]
    second_args = harness.launched_results[1]["output"]["launch_args"]
    expected_flag = f"--user-data-dir={profile_dir}"
    assert expected_flag in first_args
    assert expected_flag in second_args
    # Platform launchArgs merged with step extra_args (step positional URL overrides platform URL).
    assert "--inprivate" in first_args
    assert "--lang=en-US" in first_args
    assert "https://first.example.test" in first_args
    assert "https://platform.example.test" not in first_args
    assert "https://second.example.test" in second_args

    # Profile directory must be removed after Case completion.
    assert not profile_dir.exists()

    manifest = json.loads((run_dir / "evidence-manifest.json").read_text(encoding="utf-8"))
    assert manifest["metadata"]["isolation"] == "clean"


def test_clean_chromium_profile_preconfigures_isolated_downloads_and_preserves_on_relaunch(tmp_path: Path) -> None:
    profile_dir = tmp_path / "case-profile"
    profile_dir.mkdir()
    driver, cmds = _make_stubbed_windows_driver(
        app_path=r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        case_profile_dir=profile_dir,
    )
    try:
        # 1. First launch creates <profile_dir>/Downloads and <profile_dir>/Default/Preferences.
        first = driver._launch_app(WindowsLaunchAppParams())
        assert first["status"] == "passed"
        downloads_dir = profile_dir / "Downloads"
        prefs_path = profile_dir / "Default" / "Preferences"
        assert downloads_dir.is_dir()
        assert prefs_path.is_file()
        prefs = json.loads(prefs_path.read_text(encoding="utf-8"))
        assert prefs["download"] == {
            "default_directory": str(downloads_dir),
            "directory_upgrade": True,
            "prompt_for_download": False,
        }
        assert prefs["savefile"] == {"default_directory": str(downloads_dir)}
        assert f"--user-data-dir={profile_dir}" in cmds[0]

        # 2. Simulate a file downloaded during the Case and browser-written preference keys.
        downloaded_file = downloads_dir / "sample-1.pdf"
        downloaded_file.write_bytes(b"%PDF-1.4")
        prefs["browser"] = {"check_default_browser": False}
        prefs["download"]["extensions_to_open"] = "pdf"
        prefs_path.write_text(json.dumps(prefs), encoding="utf-8")

        # 3. Second launch within the same Case reuses Downloads without clearing files or overwriting keys.
        second = driver._launch_app(WindowsLaunchAppParams())
        assert second["status"] == "passed"
        assert downloaded_file.read_bytes() == b"%PDF-1.4"
        merged_prefs = json.loads(prefs_path.read_text(encoding="utf-8"))
        assert merged_prefs["browser"] == {"check_default_browser": False}
        assert merged_prefs["download"]["extensions_to_open"] == "pdf"
        assert merged_prefs["download"]["default_directory"] == str(downloads_dir)
        assert merged_prefs["download"]["directory_upgrade"] is True
        assert merged_prefs["download"]["prompt_for_download"] is False
        assert merged_prefs["savefile"]["default_directory"] == str(downloads_dir)
    finally:
        driver.close()

    # 4. Non-Chromium apps do not get Chromium Preferences or Downloads created inside profile_dir.
    non_chromium_profile = tmp_path / "notepad-profile"
    non_chromium_profile.mkdir()
    notepad_driver, _ = _make_stubbed_windows_driver(
        app_path=r"C:\Windows\System32\notepad.exe",
        case_profile_dir=non_chromium_profile,
    )
    try:
        res = notepad_driver._launch_app(WindowsLaunchAppParams())
        assert res["status"] == "passed"
        assert not (non_chromium_profile / "Downloads").exists()
        assert not (non_chromium_profile / "Default" / "Preferences").exists()
    finally:
        notepad_driver.close()

    # 5. Cleanup removes profile_dir including Downloads.
    ok, err = cleanup_case_profile_dir(profile_dir)
    assert ok is True
    assert err is None
    assert not profile_dir.exists()


def test_cleanup_case_profile_dir_retries_transient_winerror32_and_caps_backoff(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import shutil

    from fsq_agent.execution import lifecycle as lifecycle_mod

    profile_dir = tmp_path / "locked-profile"
    profile_dir.mkdir()
    (profile_dir / "journal.baj").write_bytes(b"cache")

    real_rmtree = shutil.rmtree
    attempts = 0
    sleeps: list[float] = []

    def flaky_rmtree(path: Path, *args: object, **kwargs: object) -> None:
        nonlocal attempts
        attempts += 1
        if attempts <= 2:
            exc = PermissionError(13, "The process cannot access the file because it is being used by another process")
            exc.winerror = 32  # type: ignore[attr-defined]
            raise exc
        real_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(lifecycle_mod.shutil, "rmtree", flaky_rmtree)
    monkeypatch.setattr(lifecycle_mod.time, "sleep", sleeps.append)

    ok, err = cleanup_case_profile_dir(profile_dir)
    assert ok is True
    assert err is None
    assert not profile_dir.exists()
    assert attempts == 3
    assert sleeps == [0.15, 0.30]

    # Exhausting retries returns (False, detail) safely without raising and stays within max_total_wait_seconds.
    stuck_dir = tmp_path / "stuck-profile"
    stuck_dir.mkdir()
    stuck_sleeps: list[float] = []

    def always_locked(_path: Path, *_args: object, **_kwargs: object) -> None:
        exc = PermissionError(13, "[WinError 32] locked")
        exc.winerror = 32  # type: ignore[attr-defined]
        raise exc

    monkeypatch.setattr(lifecycle_mod.shutil, "rmtree", always_locked)
    monkeypatch.setattr(lifecycle_mod.time, "sleep", stuck_sleeps.append)

    ok_stuck, err_stuck = cleanup_case_profile_dir(stuck_dir)
    assert ok_stuck is False
    assert err_stuck is not None
    assert "PermissionError" in err_stuck
    assert len(stuck_sleeps) == 5
    assert sum(stuck_sleeps) == pytest.approx(2.8)


def test_strict_lifecycle_closes_harness_after_on_case_complete_and_before_profile_cleanup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fsq_agent.execution import lifecycle as lifecycle_mod

    hooks_dir = tmp_path / "fsq-tests" / "hooks"
    hooks_dir.mkdir(parents=True)
    cleanup_hook = hooks_dir / "after.fsq.yaml"
    cleanup_hook.write_text(
        "schemaVersion: fsq.ai-test/v1\nname: AfterHook\nplatform: windows\n---\n- killApp\n",
        encoding="utf-8",
    )
    case_path = tmp_path / "clean-order.fsq.yaml"
    case_path.write_text(
        "schemaVersion: fsq.ai-test/v1\nname: CleanOrderCase\nplatform: windows\nisolation: clean\nonCaseComplete:\n  - runCase: '@hooks/after.fsq.yaml'\n---\n- launchApp\n",
        encoding="utf-8",
    )
    case = FsqCaseLoader().load_case(case_path)
    hook_case = FsqCaseLoader().load_case(cleanup_hook)
    registry = _make_minimal_strict_registry()
    snapshot = registry.snapshot()
    adapter = FsqExecutableStepAdapter(registry_snapshot=snapshot)
    case_steps = adapter.to_executable_steps(case)
    hook_steps = adapter.to_executable_steps(hook_case)

    events: list[str] = []
    driver, _ = _make_stubbed_windows_driver(app_path=r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")

    class _OrderHarness(_ProfileObservingHarness):
        def __init__(self) -> None:
            super().__init__(driver)
            self.closed = False

        def invoke_action(self, step, _context) -> HarnessActionResult:
            assert not self.closed, "harness must stay open during body and onCaseComplete"
            events.append(f"action:{step.action_name}")
            return super().invoke_action(step, _context)

        def close(self) -> None:
            self.closed = True
            events.append("harness_close")
            self.driver.close()

    real_cleanup = lifecycle_mod.cleanup_case_profile_dir

    def tracked_cleanup(profile_dir: Path | None) -> tuple[bool, str | None]:
        events.append("cleanup_case_profile_dir")
        return real_cleanup(profile_dir)

    monkeypatch.setattr(lifecycle_mod, "cleanup_case_profile_dir", tracked_cleanup)

    settings = Settings()
    settings.harness.platform = "windows"
    settings.cases.dir = tmp_path
    harness = _OrderHarness()
    run_dir = tmp_path / "run-order"
    run_dir.mkdir()

    run_strict_lifecycle_case(
        case_path=case_path,
        case=case,
        settings=settings,
        harness=harness,  # type: ignore[arg-type]
        output_dir=run_dir,
        run_id="run-clean-order",
        registry=registry,
        registry_snapshot=snapshot,
        resolve_steps=lambda steps, _c: steps,
        resolved_steps_by_path={case_path.resolve(): case_steps, cleanup_hook.resolve(): hook_steps},
        cases_by_path={case_path.resolve(): case, cleanup_hook.resolve(): hook_case},
        project_root=tmp_path,
    )

    assert events == ["action:launch_app", "action:kill_app", "harness_close", "cleanup_case_profile_dir"]
    assert harness.closed is True


def test_isolation_none_does_not_inject_user_data_dir(tmp_path: Path) -> None:
    case_path = tmp_path / "no-isolation.fsq.yaml"
    case_path.write_text(
        "schemaVersion: fsq.ai-test/v1\nname: NoIsolation\nplatform: windows\nisolation: none\n---\n- launchApp\n",
        encoding="utf-8",
    )
    case = FsqCaseLoader().load_case(case_path)
    registry = _make_minimal_strict_registry()
    snapshot = registry.snapshot()
    steps = FsqExecutableStepAdapter(registry_snapshot=snapshot).to_executable_steps(case)

    driver, _cmds = _make_stubbed_windows_driver(
        app_path=r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        launch_args=["--disable-features=Test"],
    )
    harness = _ProfileObservingHarness(driver)
    settings = Settings()
    settings.harness.platform = "windows"
    settings.cases.dir = tmp_path
    run_dir = tmp_path / "run-none"
    run_dir.mkdir()

    try:
        run_strict_lifecycle_case(
            case_path=case_path,
            case=case,
            settings=settings,
            harness=harness,  # type: ignore[arg-type]
            output_dir=run_dir,
            run_id="run-none",
            registry=registry,
            registry_snapshot=snapshot,
            resolve_steps=lambda s, _c: s,
            resolved_steps_by_path={case_path.resolve(): steps},
            cases_by_path={case_path.resolve(): case},
        )
    finally:
        driver.close()

    assert harness.observed_profile_dirs == [None]
    launched_args = harness.launched_results[0]["output"]["launch_args"]
    assert not any(arg.casefold().startswith("--user-data-dir") for arg in launched_args)
    manifest = json.loads((run_dir / "evidence-manifest.json").read_text(encoding="utf-8"))
    assert manifest["metadata"]["isolation"] == "none"


def test_explicit_user_data_dir_and_non_chromium_app_are_respected(tmp_path: Path) -> None:
    profile_dir = tmp_path / "case-profile"
    profile_dir.mkdir()

    # Explicit --user-data-dir in step extra_args must not be overwritten.
    driver, _ = _make_stubbed_windows_driver(
        app_path=r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        launch_args=["--lang=en-US", "--flag=platform", "https://platform.example.test"],
        case_profile_dir=profile_dir,
    )
    try:
        driver.configure_hook_launch_args(["--flag=hook", "https://hook.example.test"])
        result = driver._launch_app(
            WindowsLaunchAppParams(
                extra_args=[
                    "--user-data-dir=C:\\CustomProfile",
                    "--flag=step",
                    "https://step.example.test",
                ]
            )
        )
        args = result["output"]["launch_args"]
        assert "--user-data-dir=C:\\CustomProfile" in args
        assert f"--user-data-dir={profile_dir}" not in args
        assert "--flag=step" in args
        assert "--flag=hook" not in args
        assert "--flag=platform" not in args
        assert "https://step.example.test" in args
        assert "https://hook.example.test" not in args
        assert "https://platform.example.test" not in args
    finally:
        driver.close()

    # Non-Chromium executable (notepad.exe) must not receive --user-data-dir.
    notepad_driver, _ = _make_stubbed_windows_driver(
        app_path=r"C:\Windows\System32\notepad.exe",
        case_profile_dir=profile_dir,
    )
    try:
        result = notepad_driver._launch_app(WindowsLaunchAppParams())
        assert not any(arg.casefold().startswith("--user-data-dir") for arg in result["output"]["launch_args"])
    finally:
        notepad_driver.close()


def test_profile_cleanup_failure_logs_diagnostic_without_masking_body_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_path = tmp_path / "failing-body.fsq.yaml"
    case_path.write_text(
        "schemaVersion: fsq.ai-test/v1\nname: FailingBody\nplatform: windows\n---\n- waitMs:\n    duration_ms: 10\n",
        encoding="utf-8",
    )
    case = FsqCaseLoader().load_case(case_path)
    registry = _make_minimal_strict_registry()
    snapshot = registry.snapshot()
    steps = FsqExecutableStepAdapter(registry_snapshot=snapshot).to_executable_steps(case)

    driver, _ = _make_stubbed_windows_driver(app_path=r"C:\Program Files\Brave\brave.exe")
    harness = _ProfileObservingHarness(driver, fail_on_action="wait_ms")
    settings = Settings()
    settings.harness.platform = "windows"
    settings.cases.dir = tmp_path
    run_dir = tmp_path / "run-fail-cleanup"
    run_dir.mkdir()

    created_dirs: list[Path] = []
    real_create = create_case_profile_dir

    def track_create(case_id: str) -> Path:
        created = real_create(case_id)
        created_dirs.append(created)
        return created

    monkeypatch.setattr("fsq_agent.execution.lifecycle.create_case_profile_dir", track_create)
    monkeypatch.setattr("fsq_agent.execution.lifecycle.cleanup_case_profile_dir", lambda _p: (False, "PermissionError: locked"))

    try:
        run_strict_lifecycle_case(
            case_path=case_path,
            case=case,
            settings=settings,
            harness=harness,  # type: ignore[arg-type]
            output_dir=run_dir,
            run_id="run-fail-cleanup",
            registry=registry,
            registry_snapshot=snapshot,
            resolve_steps=lambda s, _c: s,
            resolved_steps_by_path={case_path.resolve(): steps},
            cases_by_path={case_path.resolve(): case},
        )
    finally:
        driver.close()
        for created in created_dirs:
            cleanup_case_profile_dir(created)

    execution_result = json.loads((run_dir / "execution-result.json").read_text(encoding="utf-8"))
    assert execution_result["outcome"] == "failed"
    assert execution_result["primary_failure"]["category"] == "assertion_error"
    assert "Simulated body failure" in execution_result["primary_failure"]["message"]

    manifest = json.loads((run_dir / "evidence-manifest.json").read_text(encoding="utf-8"))
    assert manifest["metadata"]["profile_cleanup_failed"] is True
    assert "PermissionError: locked" in manifest["metadata"]["profile_cleanup_error"]


def test_windows_harness_forwards_profile_dir_and_playwright_clean_creates_fresh_context(tmp_path: Path) -> None:
    driver, _ = _make_stubbed_windows_driver(app_path=r"C:\Edge\msedge.exe")
    harness = WindowsHarness(driver=driver)
    profile_dir = tmp_path / "profile"
    profile_dir.mkdir()
    try:
        harness.configure_case_profile_dir(profile_dir)
        assert driver._case_profile_dir == profile_dir
        harness.configure_case_profile_dir(None)
        assert driver._case_profile_dir is None
    finally:
        driver.close()

    # Playwright clean isolation uses fresh new_context() per start_browser.
    created_contexts: list[object] = []

    class _FakeContext:
        def new_page(self) -> object:
            return SimpleNamespace(url="about:blank", close=lambda: None)

        def close(self) -> None:
            return None

    class _FakeBrowser:
        def new_context(self, **kwargs) -> _FakeContext:
            ctx = _FakeContext()
            created_contexts.append(ctx)
            return ctx

        def close(self) -> None:
            return None

    class _FakePlaywright:
        chromium = SimpleNamespace(launch=lambda **kwargs: _FakeBrowser())

        def stop(self) -> None:
            return None

    web_driver = PlaywrightWebDriver(channel="chrome", executable_path=tmp_path / "chrome", headless=True, isolation="clean")
    web_driver.configure_case_isolation("clean")
    assert web_driver.isolation == "clean"
    fake_sync_api = SimpleNamespace(sync_playwright=lambda: SimpleNamespace(start=_FakePlaywright))
    orig = sys.modules.get("playwright.sync_api")
    orig_pkg = sys.modules.get("playwright")
    sys.modules["playwright"] = SimpleNamespace(sync_api=fake_sync_api)  # type: ignore[assignment]
    sys.modules["playwright.sync_api"] = fake_sync_api  # type: ignore[assignment]
    try:
        res = web_driver.start_browser(WebStartBrowserParams())
        assert res["status"] == "passed"
        assert len(created_contexts) == 1
    finally:
        web_driver.close()
        if orig is None:
            sys.modules.pop("playwright.sync_api", None)
        else:
            sys.modules["playwright.sync_api"] = orig
        if orig_pkg is None:
            sys.modules.pop("playwright", None)
        else:
            sys.modules["playwright"] = orig_pkg


# ---------------------------------------------------------------------------
# 2. WSB staging of fsq-tests/hooks/ & fsq-tests/scripts/ + containment
# ---------------------------------------------------------------------------


def test_wsb_stage_project_lifecycle_assets_copies_hooks_and_scripts_and_skips_private_dirs(tmp_path: Path) -> None:
    project_root = tmp_path / "project"
    (project_root / "fsq-tests" / "hooks" / "auth").mkdir(parents=True)
    (project_root / "fsq-tests" / "hooks" / "auth" / "login.fsq.yaml").write_text("name: Login\n", encoding="utf-8")
    (project_root / "fsq-tests" / "hooks" / ".git").mkdir(parents=True)
    (project_root / "fsq-tests" / "hooks" / ".git" / "secret").write_text("nope", encoding="utf-8")
    (project_root / "fsq-tests" / "scripts" / "win").mkdir(parents=True)
    (project_root / "fsq-tests" / "scripts" / "win" / "reset.ps1").write_text("Write-Output ok\n", encoding="utf-8")

    staging_dir = tmp_path / "staging"
    staging_dir.mkdir()

    staged = wsb_artifacts.stage_project_lifecycle_assets(project_root, staging_dir)
    assert "fsq-tests/hooks/auth/login.fsq.yaml" in staged
    assert "fsq-tests/scripts/win/reset.ps1" in staged
    assert (staging_dir / "fsq-tests" / "hooks" / "auth" / "login.fsq.yaml").read_text(encoding="utf-8") == "name: Login\n"
    assert (staging_dir / "fsq-tests" / "scripts" / "win" / "reset.ps1").read_text(encoding="utf-8") == "Write-Output ok\n"
    assert not (staging_dir / "fsq-tests" / "hooks" / ".git").exists()


def test_wsb_stage_project_lifecycle_assets_rejects_escaping_symlink(tmp_path: Path) -> None:
    project_root = tmp_path / "project"
    hooks_dir = project_root / "fsq-tests" / "hooks"
    hooks_dir.mkdir(parents=True)
    outside = tmp_path / "outside.fsq.yaml"
    outside.write_text("name: Escaped\n", encoding="utf-8")
    _create_symlink_or_skip(hooks_dir / "escape.fsq.yaml", outside)

    staging_dir = tmp_path / "staging"
    staging_dir.mkdir()
    with pytest.raises(ApplicationError) as exc_info:
        wsb_artifacts.stage_project_lifecycle_assets(project_root, staging_dir)
    assert exc_info.value.code == ApplicationErrorCode.CONFIGURATION_INVALID


def test_wsb_resolve_effective_sandbox_spec_merges_project_launch_args(tmp_path: Path) -> None:
    (tmp_path / "fsq.yaml").write_text(
        "windows:\n  launchArgs:\n    - --lang=en-US\n    - --flag=platform\n    - https://platform.example.test\n",
        encoding="utf-8",
    )
    spec = wsb_runner.SandboxCommandSpec(
        kind="case_test",
        output_format="json",
        non_interactive=True,
        current_directory=tmp_path,
        launch_args=("--flag=cli", "https://cli.example.test"),
    )
    effective = wsb_runner._resolve_effective_sandbox_spec(spec)
    assert effective.launch_args == ("--lang=en-US", "--flag=cli", "https://cli.example.test")


# ---------------------------------------------------------------------------
# 3. WSB slot taint circuit-breaker on clean onCaseComplete failure/timeout
# ---------------------------------------------------------------------------


class _FakeWsbCli:
    def __init__(self, wsb_id: str) -> None:
        self.ids: list[str] = []
        self.next_id = wsb_id
        self.stopped: list[str] = []

    def run(self, args, *, timeout, check):
        cmd = args[0]
        if cmd == "list":
            return CompletedProcess(args, 0, json.dumps({"WindowsSandboxEnvironments": [{"Id": i} for i in self.ids]}), "")
        if cmd == "stop":
            target_id = args[2]
            self.stopped.append(target_id)
            if target_id in self.ids:
                self.ids.remove(target_id)
            return CompletedProcess(args, 0, "", "")
        if cmd == "exec":
            return CompletedProcess(args, 0, json.dumps({"ExitCode": 0}), "")
        return CompletedProcess(args, 0, "", "")

    def launch(self, _mounts) -> str:
        self.ids.append(self.next_id)
        return self.next_id


def test_wsb_slot_taint_circuit_breaker_marks_and_recycles_on_next_acquire(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    wsb_id = "00000000-0000-0000-0000-0000000000aa"
    root = tmp_path / "private"
    fake = _FakeWsbCli(wsb_id)
    slot = wsb_lease.WsbSlot(root, Path("wsb.exe"), fake.run)
    monkeypatch.setattr(wsb_lease.time, "time", lambda: 1000.0)
    monkeypatch.setattr(slot, "_spawn_watchdog", lambda _lease: None)

    started = slot.start(mounts=(), setup=QuickTestSandboxSpec(), ttl_seconds=60, reset=False, launch=fake.launch, prepare=lambda _l: None)
    assert started["state"] == "running"
    assert started["tainted"] is False

    lease = slot.acquire(mounts=(), setup=None)
    assert lease is not None
    slot.finish(lease, last_run_id="run-1", healthy=True, taint_reason="clean_case_on_case_complete_timeout")

    status = slot.status()
    assert status["state"] == "running"
    assert status["tainted"] is True
    assert status["taint_reason"] == "clean_case_on_case_complete_timeout"

    # Next scheduling must recycle/stop the tainted slot rather than reusing dirty state.
    next_lease = slot.acquire(mounts=(), setup=None)
    assert next_lease is None
    assert wsb_id in fake.stopped
    assert slot.status()["state"] == "stopped"


def test_wsb_detect_taint_reason_for_clean_on_case_complete_failure_timeout_and_none(tmp_path: Path) -> None:
    host_root = tmp_path / "runs_root"

    def write_manifest(run_id: str, metadata: dict[str, object], steps: list[dict[str, object]]) -> None:
        manifest_dir = host_root / ".fsq" / "runs" / "windows" / run_id
        manifest_dir.mkdir(parents=True, exist_ok=True)
        (manifest_dir / "evidence-manifest.json").write_text(
            json.dumps({"metadata": metadata, "steps": steps}),
            encoding="utf-8",
        )

    # 1) clean + onCaseComplete timeout -> clean_case_on_case_complete_timeout
    write_manifest(
        "run-timeout",
        {"isolation": "clean"},
        [{"status": "failed", "failure_category": "lifecycle_timeout", "metadata": {"lifecycle_phase": "onCaseComplete"}}],
    )
    assert wsb_runner._detect_wsb_slot_taint_reason(host_root, {"type": "result", "result": {"run_id": "run-timeout"}}) == "clean_case_on_case_complete_timeout"

    # 2) clean + onCaseComplete failure -> clean_case_on_case_complete_failed
    write_manifest(
        "run-fail",
        {"isolation": "clean"},
        [{"status": "failed", "failure_category": "action_error", "metadata": {"lifecycle_phase": "onCaseComplete"}}],
    )
    assert wsb_runner._detect_wsb_slot_taint_reason(host_root, {"type": "result", "result": {"run_id": "run-fail"}}) == "clean_case_on_case_complete_failed"

    # 3) clean + profile_cleanup_failed -> clean_case_profile_cleanup_failed
    write_manifest("run-profile-fail", {"isolation": "clean", "profile_cleanup_failed": True}, [])
    assert wsb_runner._detect_wsb_slot_taint_reason(host_root, {"type": "result", "result": {"run_id": "run-profile-fail"}}) == "clean_case_profile_cleanup_failed"

    # 4) isolation: none + onCaseComplete failure -> NOT tainted
    write_manifest(
        "run-none",
        {"isolation": "none"},
        [{"status": "failed", "failure_category": "action_error", "metadata": {"lifecycle_phase": "onCaseComplete"}}],
    )
    assert wsb_runner._detect_wsb_slot_taint_reason(host_root, {"type": "result", "result": {"run_id": "run-none"}}) is None


def test_wsb_attached_execution_passes_taint_reason_and_appends_warning(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    user_root = tmp_path / "user"
    staging = user_root / "wsb-staging-taint"
    (staging / "control" / "runs").mkdir(parents=True)
    (staging / "snapshots").mkdir(parents=True)
    (staging / "artifacts").mkdir(parents=True)
    lease = SimpleNamespace(staging_dir=staging, wsb_id="active-id", mounts=())
    finished: list[tuple[object, dict[str, object]]] = []
    slot = SimpleNamespace(acquire=lambda **_: lease, finish=lambda finished_lease, **kwargs: finished.append((finished_lease, kwargs)))

    monkeypatch.setattr(wsb_runner.sys, "platform", "win32")
    monkeypatch.setattr(wsb_runner, "_resolve_wsb_executable", lambda: Path("wsb.exe"))
    monkeypatch.setattr(wsb_runner, "slot_lock", contextlib.nullcontext)
    monkeypatch.setattr(wsb_runner, "_wsb_slot", lambda *args: slot)
    monkeypatch.setattr(wsb_runner, "_discover_python_mounts", lambda: (tmp_path, (), None))
    monkeypatch.setattr(wsb_runner, "_ensure_warm_runtime", lambda *args: None)
    monkeypatch.setattr(wsb_runner, "_finish_guest_invocation", lambda *args: True)
    monkeypatch.setattr(wsb_runner, "harvest_artifacts", lambda *args, **kwargs: None)
    monkeypatch.setattr(wsb_runner, "_emit_sandbox_run_telemetry", lambda *args, **kwargs: None)

    class _GuestProc:
        def __init__(self, args, **kwargs) -> None:
            self.args = args

        def poll(self) -> int:
            return 0

        def wait(self, timeout=None) -> int:
            return 0

    monkeypatch.setattr(
        wsb_runner,
        "subprocess",
        SimpleNamespace(Popen=_GuestProc, DEVNULL=wsb_runner.subprocess.DEVNULL, TimeoutExpired=wsb_runner.subprocess.TimeoutExpired),
    )

    host_mount_root = user_root / "quick-test"
    manifest_dir = host_mount_root / ".fsq" / "runs" / "windows" / "tainted-run-1"
    manifest_dir.mkdir(parents=True)
    (manifest_dir / "evidence-manifest.json").write_text(
        json.dumps(
            {
                "metadata": {"isolation": "clean"},
                "steps": [{"status": "failed", "failure_category": "lifecycle_timeout", "metadata": {"lifecycle_phase": "onCaseComplete"}}],
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(
        wsb_runner,
        "_stream_and_collect_guest_result",
        lambda **kwargs: (0, {"type": "result", "result": {"run_id": "tainted-run-1", "warnings": []}}, ""),
    )

    case_file = tmp_path / "case.fsq.yaml"
    case_file.write_text("schemaVersion: fsq.ai-test/v1\nname: CleanCase\nplatform: windows\n---\n- waitMs:\n    duration_ms: 10\n", encoding="utf-8")
    spec = wsb_runner.SandboxCommandSpec(
        kind="case_test",
        output_format="json",
        non_interactive=True,
        current_directory=tmp_path,
        case_paths=(case_file,),
        user_config_root=user_root,
        cli_wsb=True,
    )
    outcome = wsb_runner.execute_in_windows_sandbox(spec)
    assert finished == [(lease, {"last_run_id": "tainted-run-1", "healthy": True, "taint_reason": "clean_case_on_case_complete_timeout"})]
    assert outcome.terminal_record is not None
    warnings = outcome.terminal_record["result"]["warnings"]
    assert any("wsb.slot_tainted:" in w and "clean_case_on_case_complete_timeout" in w for w in warnings)
