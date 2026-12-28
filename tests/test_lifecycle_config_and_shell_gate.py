# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from fsq_agent._capability_bootstrap import build_capability_registry
from fsq_agent.adapters.cli import main
from fsq_agent.adapters.cli._wsb_guest import _merge_child_environment
from fsq_agent.application._case_format import format_case
from fsq_agent.application._quick_test_replay import discover_quick_test_suite_cases
from fsq_agent.application.contracts.cases import CaseFormatRequest
from fsq_agent.case_dsl import FsqCaseLoader, FsqCaseSerializer
from fsq_agent.config import Settings, load_project_config, merge_launch_args
from fsq_agent.execution.lifecycle import (
    _resolve_case_yaml_path,
    _run_shell_command,
    collect_strict_lifecycle_cases,
    resolve_allow_shell_hooks,
    run_strict_lifecycle_case,
)
from fsq_agent.models import (
    ConfigurationError,
    ExecutableStep,
    FailureCategory,
    HarnessActionResult,
    HarnessArtifactRef,
    HarnessContext,
    PostActionDelaySettings,
    StepPhase,
)


class _LifecycleTestHarness:
    def __init__(self, *, fail_action: str | None = None) -> None:
        self.fail_action = fail_action
        self.actions: list[str] = []

    def get_context(self) -> HarnessContext:
        return HarnessContext(platform="android", session_id="s-1")

    def action_space(self) -> dict[str, Any]:
        return {}

    def before_action(self, step: ExecutableStep, context: HarnessContext) -> None:
        return None

    def invoke_action(self, step: ExecutableStep, context: HarnessContext) -> HarnessActionResult:
        self.actions.append(step.action_name)
        if step.action_name == self.fail_action:
            return HarnessActionResult(
                status="failed",
                action_name=step.action_name,
                failure_category="assertion_error",
                error_message=f"Body failure on {step.action_name}",
            )
        return HarnessActionResult(status="passed", action_name=step.action_name, output={"action": step.action_name})

    def after_action(self, step: ExecutableStep, context: HarnessContext, action_result: HarnessActionResult | None) -> None:
        return None

    def capture_artifact(
        self,
        kind: str,
        reason: str,
        context: HarnessContext,
        step_id: str,
        phase: StepPhase,
    ) -> HarnessArtifactRef:
        return HarnessArtifactRef(artifact_id=f"{step_id}-{phase}-{kind}", kind=kind, path=Path(f"artifacts/{step_id}-{phase}.{kind}"))

    def classify_error(self, error: BaseException, phase: StepPhase, step: ExecutableStep) -> FailureCategory:
        return "unknown"


# ---------------------------------------------------------------------------
# 1. Schema & ProjectConfig backward compatibility + new fields
# ---------------------------------------------------------------------------


def test_legacy_fsq_yaml_remains_100_percent_backward_compatible(tmp_path: Path) -> None:
    (tmp_path / "fsq.yaml").write_text(
        "secret_env:\n  - APP_TOKEN\nwindows:\n  app: edge\n  sandbox: wsb\nweb:\n  url: https://example.com\n  target_id: chrome\n",
        encoding="utf-8",
    )
    cfg = load_project_config(tmp_path)
    assert cfg is not None
    assert cfg.windows is not None
    assert cfg.windows.app == "edge"
    assert cfg.windows.sandbox == "wsb"
    assert cfg.windows.isolation is None
    assert cfg.windows.launch_args == []
    assert cfg.windows.case_lifecycle is None
    assert cfg.web is not None
    assert cfg.web.url == "https://example.com"


def test_fsq_yaml_accepts_isolation_launch_args_and_case_lifecycle_aliases(tmp_path: Path) -> None:
    (tmp_path / "fsq.yaml").write_text(
        "windows:\n"
        "  app: edge\n"
        "  isolation: none\n"
        "  launchArgs:\n"
        "    - --inprivate\n"
        "    - https://platform.example.com\n"
        "  caseLifecycle:\n"
        "    onCaseStart:\n"
        "      - runCase: '@hooks/setup.fsq.yaml'\n"
        "        timeoutSec: 90\n"
        "    onCaseComplete:\n"
        "      - runShell: echo done\n"
        "        timeoutSec: 30\n",
        encoding="utf-8",
    )
    cfg = load_project_config(tmp_path)
    assert cfg is not None
    assert cfg.windows is not None
    assert cfg.windows.isolation == "none"
    assert cfg.windows.launch_args == ["--inprivate", "https://platform.example.com"]
    assert cfg.windows.case_lifecycle is not None
    assert cfg.windows.case_lifecycle.on_case_start[0].actions[0].value == "@hooks/setup.fsq.yaml"
    assert cfg.windows.case_lifecycle.on_case_start[0].timeout_seconds == 90.0
    assert cfg.windows.case_lifecycle.on_case_complete[0].timeout_seconds == 30.0


def test_fsq_yaml_rejects_state_keep_and_invalid_isolation(tmp_path: Path) -> None:
    (tmp_path / "fsq.yaml").write_text("windows:\n  app: edge\n  state: keep\n", encoding="utf-8")
    with pytest.raises(ConfigurationError):
        load_project_config(tmp_path)

    (tmp_path / "fsq.yaml").write_text("windows:\n  app: edge\n  isolation: keep\n", encoding="utf-8")
    with pytest.raises(ConfigurationError):
        load_project_config(tmp_path)


def test_case_config_isolation_and_hook_timeout_roundtrip(tmp_path: Path) -> None:
    case_path = tmp_path / "iso.fsq.yaml"
    case_path.write_text(
        "schemaVersion: fsq.ai-test/v1\nname: Isolation Case\nplatform: web\nisolation: none\nonCaseStart:\n  - runShell: prepare\n    timeoutSec: 45\n---\n- startBrowser: {}\n",
        encoding="utf-8",
    )
    case = FsqCaseLoader().load_case(case_path)
    assert case.config.isolation == "none"
    assert case.config.on_case_start[0].timeout_seconds == 45.0

    snapshot = build_capability_registry(platform="web").snapshot()
    serialized = FsqCaseSerializer(snapshot).serialize(case)
    assert b"isolation: none\n" in serialized
    assert b"timeoutSec: 45\n" in serialized
    reloaded = FsqCaseLoader().load_text(serialized.decode("utf-8"), case_path)
    assert reloaded.config.isolation == "none"
    assert reloaded.config.on_case_start[0].timeout_seconds == 45.0


@pytest.mark.parametrize("bad_timeout", ["0", "-5", "true", "3601"])
def test_case_hook_rejects_invalid_timeout_sec(tmp_path: Path, bad_timeout: str) -> None:
    case_path = tmp_path / "bad_timeout.fsq.yaml"
    case_path.write_text(
        f"schemaVersion: fsq.ai-test/v1\nname: Bad\nplatform: web\nonCaseStart:\n  - runShell: prepare\n    timeoutSec: {bad_timeout}\n---\n[]\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigurationError):
        FsqCaseLoader().load_case(case_path)


# ---------------------------------------------------------------------------
# 2. merge_launch_args pure function boundary tests
# ---------------------------------------------------------------------------


def test_merge_launch_args_deduplicates_flags_and_overrides_url_by_specificity() -> None:
    assert merge_launch_args(None, None, None) == []
    assert merge_launch_args(
        ["--inprivate", "--lang=en-US", "https://platform.example.com"],
        ["--inprivate", "--disable-gpu", "https://hook.example.com"],
        ["--lang=zh-CN", "--new-window", "https://step.example.com"],
    ) == ["--inprivate", "--lang=zh-CN", "--disable-gpu", "--new-window", "https://step.example.com"]

    # Hook URL overrides platform URL when step has only flags
    assert merge_launch_args(
        ["--inprivate", "https://platform.example.com"],
        ["https://hook.example.com"],
        ["--new-window"],
    ) == ["--inprivate", "--new-window", "https://hook.example.com"]

    # Platform URL preserved when neither hook nor step supplies a URL
    assert merge_launch_args(
        ["--inprivate", "https://platform.example.com"],
        ["--disable-gpu"],
        [],
    ) == ["--inprivate", "--disable-gpu", "https://platform.example.com"]


# ---------------------------------------------------------------------------
# 3. @hooks/ resolution, anti-symlink escape, and Suite exclusion
# ---------------------------------------------------------------------------


def test_resolve_hooks_prefix_and_reject_traversal_and_symlink_escape(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    hooks_dir = project / "fsq-tests" / "hooks"
    hooks_dir.mkdir(parents=True)
    setup_hook = hooks_dir / "setup.fsq.yaml"
    setup_hook.write_text("schemaVersion: fsq.ai-test/v1\nname: Setup\nplatform: android\n---\n- tapOn:\n    target: OK\n", encoding="utf-8")

    resolved = _resolve_case_yaml_path("@hooks/setup.fsq.yaml", None, project_root=project)
    assert resolved == setup_hook.resolve()

    with pytest.raises(ConfigurationError, match="safe relative path"):
        _resolve_case_yaml_path("@hooks/../outside.fsq.yaml", None, project_root=project)

    with pytest.raises(ConfigurationError, match="safe relative path"):
        _resolve_case_yaml_path("@hooks//etc/passwd", None, project_root=project)

    outside = tmp_path / "outside.fsq.yaml"
    outside.write_text("schemaVersion: fsq.ai-test/v1\nname: Outside\nplatform: android\n---\n[]\n", encoding="utf-8")
    escape_link = hooks_dir / "escape.fsq.yaml"
    escape_link.symlink_to(outside)

    with pytest.raises(ConfigurationError, match="symlink"):
        _resolve_case_yaml_path("@hooks/escape.fsq.yaml", None, project_root=project)


def test_suite_discovery_excludes_fsq_tests_hooks_by_default(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    hooks_dir = project / "fsq-tests" / "hooks"
    mod_dir = project / "fsq-tests" / "android" / "login"
    hooks_dir.mkdir(parents=True)
    mod_dir.mkdir(parents=True)

    (hooks_dir / "setup.fsq.yaml").write_text(
        "schemaVersion: fsq.ai-test/v1\nname: Hook Setup\nplatform: android\n---\n- launchApp: {}\n",
        encoding="utf-8",
    )
    real_case = mod_dir / "sign_in.fsq.yaml"
    real_case.write_text(
        "schemaVersion: fsq.ai-test/v1\nname: Sign In\nplatform: android\n---\n- launchApp: {}\n",
        encoding="utf-8",
    )

    platform, discovered = discover_quick_test_suite_cases(
        case_paths=[project / "fsq-tests"],
        current_directory=project,
    )
    assert platform == "android"
    assert [item.case_path for item in discovered] == [real_case.resolve()]


# ---------------------------------------------------------------------------
# 4. runShell security gate: host default deny, --allow-shell-hooks allow, WSB guest allow
# ---------------------------------------------------------------------------


def test_run_shell_gate_denies_host_by_default_and_allows_explicit_or_wsb_guest(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FSQ_SANDBOX", raising=False)
    assert resolve_allow_shell_hooks(None) is False
    assert resolve_allow_shell_hooks(True) is True
    assert resolve_allow_shell_hooks(False) is False

    with pytest.raises(ConfigurationError, match="--allow-shell-hooks"):
        _run_shell_command("echo blocked")

    monkeypatch.setenv("FSQ_SANDBOX", "wsb")
    assert resolve_allow_shell_hooks(None) is True
    assert resolve_allow_shell_hooks(False) is False

    # WSB guest bootstrap helper always injects FSQ_SANDBOX=wsb
    guest_env = _merge_child_environment({"PATH": "/bin"}, {})
    assert guest_env["FSQ_SANDBOX"] == "wsb"


def test_lifecycle_preflight_blocks_run_shell_on_host_and_runs_with_allow_flag_and_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FSQ_SANDBOX", raising=False)
    project = tmp_path / "proj"
    cases_dir = project / "fsq-tests" / "android"
    cases_dir.mkdir(parents=True)
    (project / "fsq.yaml").write_text("android:\n  app: com.example.app\n", encoding="utf-8")

    out_file = tmp_path / "env_dump.json"
    scripts_dir = project / "scripts"
    scripts_dir.mkdir(parents=True)
    dump_script = scripts_dir / "dump_env.py"
    dump_script.write_text(
        "import json, os, pathlib, sys\n"
        "pathlib.Path(sys.argv[1]).write_text(json.dumps({\n"
        "    'cwd': os.getcwd(),\n"
        "    'FSQ_CASE_PATH': os.environ.get('FSQ_CASE_PATH'),\n"
        "    'FSQ_RUN_DIR': os.environ.get('FSQ_RUN_DIR'),\n"
        "    'FSQ_PLATFORM': os.environ.get('FSQ_PLATFORM'),\n"
        "    'FSQ_SANDBOX': os.environ.get('FSQ_SANDBOX'),\n"
        "    'FSQ_APP_PATH': os.environ.get('FSQ_APP_PATH'),\n"
        "}))\n",
        encoding="utf-8",
    )
    py_exe = str(sys.executable)
    out_arg = str(out_file)
    if sys.platform == "win32":
        py_ps = py_exe.replace("'", "''")
        out_ps = out_arg.replace("'", "''")
        script_cmd = f"& '{py_ps}' scripts/dump_env.py '{out_ps}'"
    else:
        py_sh = py_exe.replace("'", "'\"'\"'")
        out_sh = out_arg.replace("'", "'\"'\"'")
        script_cmd = f"'{py_sh}' scripts/dump_env.py '{out_sh}'"
    case_path = cases_dir / "demo.fsq.yaml"
    case_path.write_text(
        f"schemaVersion: fsq.ai-test/v1\nname: Demo\nplatform: android\nappId: com.example.app\nonCaseStart:\n  - runShell: {json.dumps(script_cmd)}\n---\n- launchApp: {{}}\n",
        encoding="utf-8",
    )
    case = FsqCaseLoader().load_case(case_path)
    settings = Settings(cases={"dir": cases_dir})
    registry = build_capability_registry(platform="android")

    # 1. Host default: blocked at preflight before any action runs
    with pytest.raises(ConfigurationError, match="--allow-shell-hooks"):
        collect_strict_lifecycle_cases(case_path=case_path, case=case, settings=settings, project_root=project)
    assert not out_file.exists()

    # 2. Explicit allow_shell_hooks=True: runs with cwd=<project-root> and FSQ_* env vars
    run_dir = tmp_path / "runs" / "allowed"
    harness = _LifecycleTestHarness()
    run_strict_lifecycle_case(
        case_path=case_path,
        case=case,
        settings=settings,
        harness=harness,
        output_dir=run_dir,
        run_id="allowed",
        registry=registry,
        registry_snapshot=registry.snapshot(),
        resolve_steps=lambda steps, _c: steps,
        post_action_delay_seconds=PostActionDelaySettings(platform=0, common=0),
        allow_shell_hooks=True,
        project_root=project,
    )
    assert harness.actions == ["launch_app"]
    dumped = json.loads(out_file.read_text(encoding="utf-8"))
    assert Path(dumped["cwd"]).resolve() == project.resolve()
    assert Path(dumped["FSQ_CASE_PATH"]).resolve() == case_path.resolve()
    assert Path(dumped["FSQ_RUN_DIR"]).resolve() == run_dir.resolve()
    assert dumped["FSQ_PLATFORM"] == "android"
    assert dumped["FSQ_SANDBOX"] == "none"
    assert dumped["FSQ_APP_PATH"] == "com.example.app"


# ---------------------------------------------------------------------------
# 5. Hook timeout (lifecycle_timeout) & cleanup never overwriting Body root cause
# ---------------------------------------------------------------------------


def test_cleanup_hook_timeout_is_recorded_independently_and_never_overwrites_body_primary_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    case_path = tmp_path / "timeout_cleanup.fsq.yaml"
    case_path.write_text(
        "schemaVersion: fsq.ai-test/v1\nname: Cleanup Timeout\nplatform: android\nonCaseComplete:\n  - runShell: slow-cleanup\n    timeoutSec: 2\n---\n- launchApp: {}\n",
        encoding="utf-8",
    )

    def fake_shell(command: str, *, timeout_seconds: float | None = None, **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(cmd=command, timeout=timeout_seconds or 2.0, output="", stderr="")

    monkeypatch.setattr("fsq_agent.execution.lifecycle._run_shell_command", fake_shell)

    case = FsqCaseLoader().load_case(case_path)
    registry = build_capability_registry(platform="android")
    run_dir = tmp_path / "runs" / "cleanup-timeout"
    harness = _LifecycleTestHarness(fail_action="launch_app")

    run_strict_lifecycle_case(
        case_path=case_path,
        case=case,
        settings=Settings(cases={"dir": tmp_path}),
        harness=harness,
        output_dir=run_dir,
        run_id="cleanup-timeout",
        registry=registry,
        registry_snapshot=registry.snapshot(),
        resolve_steps=lambda steps, _c: steps,
        post_action_delay_seconds=PostActionDelaySettings(platform=0, common=0),
        allow_shell_hooks=True,
    )

    frozen = json.loads((run_dir / "execution-result.json").read_text(encoding="utf-8"))
    assert frozen["outcome"] == "failed"
    # Primary failure MUST remain the Body failure, NOT the cleanup timeout!
    assert frozen["primary_failure"]["category"] == "assertion_error"
    assert "Body failure on launch_app" in frozen["primary_failure"]["message"]

    # Cleanup timeout is recorded independently with failure_category="lifecycle_timeout"
    cleanup_steps = [step for step in frozen["steps"] if step["action_name"] == "runShell"]
    assert len(cleanup_steps) == 1
    assert cleanup_steps[0]["status"] == "failed"
    assert cleanup_steps[0]["failure_category"] == "lifecycle_timeout"
    assert "timed out" in (cleanup_steps[0]["error_message"] or "")


# ---------------------------------------------------------------------------
# 6. Static validation via fsq case format --check (@hooks/, runShell, cycles)
# ---------------------------------------------------------------------------


def test_case_format_validates_hooks_script_paths_containment_and_cycles(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    hooks_dir = project / "fsq-tests" / "hooks"
    scripts_dir = project / "scripts"
    cases_dir = project / "fsq-tests" / "web"
    hooks_dir.mkdir(parents=True)
    scripts_dir.mkdir(parents=True)
    cases_dir.mkdir(parents=True)
    (project / "fsq.yaml").write_text("web:\n  url: https://example.com\n", encoding="utf-8")

    (hooks_dir / "ok.fsq.yaml").write_text("schemaVersion: fsq.ai-test/v1\nname: OK\nplatform: web\n---\n[]\n", encoding="utf-8")
    (scripts_dir / "setup.sh").write_text("#!/bin/sh\necho ok\n", encoding="utf-8")

    valid_case = cases_dir / "valid.fsq.yaml"
    valid_case.write_text(
        "schemaVersion: fsq.ai-test/v1\nname: Valid\nplatform: web\nonCaseStart:\n  - runCase: '@hooks/ok.fsq.yaml'\n  - runShell: ./scripts/setup.sh\n---\n[]\n",
        encoding="utf-8",
    )
    ok_res = format_case(CaseFormatRequest(current_directory=project, case_path=valid_case, mode="check"))
    assert ok_res.valid is True

    # Missing @hooks/ target
    missing_hook = cases_dir / "missing_hook.fsq.yaml"
    missing_hook.write_text(
        "schemaVersion: fsq.ai-test/v1\nname: Missing\nplatform: web\nonCaseStart:\n  - runCase: '@hooks/missing.fsq.yaml'\n---\n[]\n",
        encoding="utf-8",
    )
    res = format_case(CaseFormatRequest(current_directory=project, case_path=missing_hook, mode="check"))
    assert res.valid is False
    assert res.diagnostics[0].code == "case.hook_not_found"

    # Escaping @hooks/ path
    escape_hook = cases_dir / "escape_hook.fsq.yaml"
    escape_hook.write_text(
        "schemaVersion: fsq.ai-test/v1\nname: Escape\nplatform: web\nonCaseStart:\n  - runCase: '@hooks/../outside.fsq.yaml'\n---\n[]\n",
        encoding="utf-8",
    )
    res = format_case(CaseFormatRequest(current_directory=project, case_path=escape_hook, mode="check"))
    assert res.valid is False
    assert res.diagnostics[0].code == "case.hook_path_escape"

    # Missing runShell script
    missing_script = cases_dir / "missing_script.fsq.yaml"
    missing_script.write_text(
        "schemaVersion: fsq.ai-test/v1\nname: Missing Script\nplatform: web\nonCaseStart:\n  - runShell: ./scripts/nope.sh\n---\n[]\n",
        encoding="utf-8",
    )
    res = format_case(CaseFormatRequest(current_directory=project, case_path=missing_script, mode="check"))
    assert res.valid is False
    assert res.diagnostics[0].code == "case.hook_not_found"

    # Circular runCase cycle: a.fsq.yaml -> @hooks/b.fsq.yaml -> @hooks/a_loop.fsq.yaml -> @hooks/b.fsq.yaml
    (hooks_dir / "b.fsq.yaml").write_text(
        "schemaVersion: fsq.ai-test/v1\nname: B\nplatform: web\nonCaseStart:\n  - runCase: '@hooks/a_loop.fsq.yaml'\n---\n[]\n",
        encoding="utf-8",
    )
    (hooks_dir / "a_loop.fsq.yaml").write_text(
        "schemaVersion: fsq.ai-test/v1\nname: A Loop\nplatform: web\nonCaseStart:\n  - runCase: '@hooks/b.fsq.yaml'\n---\n[]\n",
        encoding="utf-8",
    )
    cycle_case = cases_dir / "cycle.fsq.yaml"
    cycle_case.write_text(
        "schemaVersion: fsq.ai-test/v1\nname: Cycle\nplatform: web\nonCaseStart:\n  - runCase: '@hooks/b.fsq.yaml'\n---\n[]\n",
        encoding="utf-8",
    )
    res = format_case(CaseFormatRequest(current_directory=project, case_path=cycle_case, mode="check"))
    assert res.valid is False
    assert res.diagnostics[0].code == "case.hook_cycle"


# ---------------------------------------------------------------------------
# 7. CLI --allow-shell-hooks flag & absence of duplicate _case_lifecycle.py
# ---------------------------------------------------------------------------


def test_cli_exposes_allow_shell_hooks_on_case_and_quick_test_commands() -> None:
    runner = CliRunner()
    for args in (
        ["case", "test", "--help"],
        ["case", "create", "--help"],
        ["quick-test", "replay", "--help"],
        ["quick-test", "run", "--help"],
    ):
        result = runner.invoke(main, args)
        assert result.exit_code == 0, result.output
        assert "--allow-shell-hooks" in result.output


def test_duplicate_cli_case_lifecycle_module_is_removed() -> None:
    duplicate_path = Path(__file__).resolve().parent.parent / "fsq_agent" / "adapters" / "cli" / "_case_lifecycle.py"
    assert not duplicate_path.exists()
