# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from click.testing import CliRunner
from pydantic import ValidationError

from fsq_agent.adapters.cli import main as cli_main
from fsq_agent.adapters.cli._windows_sandbox import (
    SandboxCommandSpec,
    SandboxExecutionOutcome,
    _build_guest_cli_args,
    _parse_wsb_raw_exit_code,
    _recover_sandbox_recorded_case,
    _run_sandbox_setup_commands,
    render_wsb_config_xml,
    resolve_sandbox_mounts_and_guest_app,
    sanitize_setup_stderr,
    strip_sandbox_paths_from_case_yaml,
)
from fsq_agent.application import (
    ApplicationError,
    ApplicationErrorCategory,
    ApplicationErrorCode,
    QuickTestDiagnosis,
    QuickTestSandboxMount,
    QuickTestSandboxSpec,
    QuickTestSpec,
    QuickTestTargetSpec,
)
from fsq_agent.application._quick_test_diagnosis import build_quick_test_error_diagnosis, build_quick_test_run_diagnosis
from fsq_agent.application.contracts import (
    QuickTestDiagnosis as ContractsQuickTestDiagnosis,
)
from fsq_agent.application.contracts import (
    QuickTestSandboxMount as ContractsQuickTestSandboxMount,
)
from fsq_agent.application.contracts import (
    QuickTestSandboxSpec as ContractsQuickTestSandboxSpec,
)
from fsq_agent.application.contracts import (
    QuickTestSpec as ContractsQuickTestSpec,
)
from fsq_agent.application.contracts import (
    QuickTestTargetSpec as ContractsQuickTestTargetSpec,
)
from fsq_agent.application.quick_test import (
    QuickTestDiagnosis as ResourceQuickTestDiagnosis,
)
from fsq_agent.application.quick_test import (
    QuickTestSandboxMount as ResourceQuickTestSandboxMount,
)
from fsq_agent.application.quick_test import (
    QuickTestSandboxSpec as ResourceQuickTestSandboxSpec,
)
from fsq_agent.application.quick_test import (
    QuickTestSpec as ResourceQuickTestSpec,
)
from fsq_agent.application.quick_test import (
    QuickTestTargetSpec as ResourceQuickTestTargetSpec,
)

# ---------------------------------------------------------------------------
# 1. Structured QuickTest contracts & exports
# ---------------------------------------------------------------------------


def test_slice3_contracts_exported_identically_and_forbid_extra_fields(tmp_path: Path) -> None:
    assert QuickTestTargetSpec is ContractsQuickTestTargetSpec is ResourceQuickTestTargetSpec
    assert QuickTestSandboxMount is ContractsQuickTestSandboxMount is ResourceQuickTestSandboxMount
    assert QuickTestSandboxSpec is ContractsQuickTestSandboxSpec is ResourceQuickTestSandboxSpec
    assert QuickTestSpec is ContractsQuickTestSpec is ResourceQuickTestSpec
    assert QuickTestDiagnosis is ContractsQuickTestDiagnosis is ResourceQuickTestDiagnosis

    spec = QuickTestSpec(
        platform="windows",
        goal="Open Edge Canary and toggle dark mode",
        acceptance_criteria=["Dark theme is active"],
        target=QuickTestTargetSpec(app_id="edge-canary"),
        sandbox=QuickTestSandboxSpec(
            backend="wsb",
            mounts=[QuickTestSandboxMount(host=tmp_path, guest=r"C:\fsq_app", readonly=True)],
            setup=["echo ready"],
            setup_timeout_seconds=60,
        ),
        save_case="settings/dark-mode",
    )
    assert spec.target is not None
    assert spec.target.app_id == "edge-canary"
    assert spec.sandbox is not None
    assert spec.sandbox.setup_timeout_seconds == 60

    with pytest.raises(ValidationError):
        QuickTestSpec.model_validate({"platform": "windows", "goal": "Test", "unknown_field": 123})
    with pytest.raises(ValidationError):
        QuickTestTargetSpec(app_id="edge", app_path="out/msedge.exe")
    with pytest.raises(ValidationError):
        QuickTestSandboxMount(host=tmp_path, guest=r"C:\fsq_app\..\escape")
    with pytest.raises(ValidationError):
        QuickTestSandboxMount(host=tmp_path, guest="relative/path")

    diag = QuickTestDiagnosis(
        stage="sandbox_setup",
        failure_category="environment.unavailable",
        failed_step=None,
        summary="Setup failed",
        key_screenshots=[],
        runtime_errors=[{"exit_code": 1}],
        repro_case_path=None,
        report_path=None,
    )
    assert diag.stage == "sandbox_setup"
    with pytest.raises(ValidationError):
        QuickTestDiagnosis.model_validate({"stage": "invalid_stage", "failure_category": "x", "summary": "y"})


# ---------------------------------------------------------------------------
# 2. CLI --spec <-|file> parsing, stdin JSON/YAML, conflicts, 3-tier precedence
# ---------------------------------------------------------------------------


def test_cli_quick_test_run_spec_stdin_json_and_file_yaml(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen_requests = []

    async def fake_run(request, **_kwargs):
        seen_requests.append(request)
        return SimpleNamespace(
            status="success",
            model_dump=lambda **_kw: {"status": "success", "run_id": "run-spec-1", "summary": "Passed"},
        )

    monkeypatch.setattr("fsq_agent.adapters.cli._main.run_quick_test", fake_run)
    monkeypatch.chdir(tmp_path)

    # JSON from stdin
    spec_payload = {
        "platform": "windows",
        "goal": "Verify settings",
        "acceptance_criteria": ["Theme switches to dark"],
        "target": {"app_id": "edge-canary"},
        "save_case": "settings/dark-mode",
    }
    runner = CliRunner()
    res = runner.invoke(
        cli_main,
        ["--output", "json", "quick-test", "run", "--spec", "-"],
        input=json.dumps(spec_payload),
    )
    assert res.exit_code == 0, res.output
    assert len(seen_requests) == 1
    assert seen_requests[0].platform == "windows"
    assert seen_requests[0].app == "edge-canary"
    assert seen_requests[0].save_case == "settings/dark-mode"
    assert "Theme switches to dark" in seen_requests[0].goal

    # YAML from file
    yaml_file = tmp_path / "run-spec.yaml"
    yaml_file.write_text(
        "platform: macos\ngoal: Open Calculator\ntarget:\n  app_id: com.apple.Calculator\nsave_case: true\n",
        encoding="utf-8",
    )
    res_yaml = runner.invoke(cli_main, ["--output", "json", "quick-test", "run", "--spec", str(yaml_file)])
    assert res_yaml.exit_code == 0, res_yaml.output
    assert seen_requests[-1].platform == "macos"
    assert seen_requests[-1].app == "com.apple.Calculator"
    assert seen_requests[-1].save_case is True

    # Windows target.launch_args and target.window_title_re forwarded cleanly alongside --app
    res_win_opts = runner.invoke(
        cli_main,
        ["--output", "json", "quick-test", "run", "--platform", "windows", "--app", "edge-canary", "--spec", "-"],
        input=json.dumps({"goal": "Open profile", "target": {"launch_args": ["--flag=1"], "window_title_re": "^Edge.*"}}),
    )
    assert res_win_opts.exit_code == 0, res_win_opts.output
    assert seen_requests[-1].app == "edge-canary"
    assert seen_requests[-1].launch_args == ["--flag=1"]
    assert seen_requests[-1].window_title_re == "^Edge.*"

    # Non-Windows platform or invalid regex in --spec fails with exit 2
    res_mac_args = runner.invoke(
        cli_main,
        ["--output", "json", "quick-test", "run", "--spec", "-"],
        input=json.dumps({"platform": "macos", "goal": "Open Calc", "target": {"launch_args": ["--bad"]}}),
    )
    assert res_mac_args.exit_code == 2
    assert json.loads(res_mac_args.output)["error"]["code"] == "case.invalid"

    res_bad_re = runner.invoke(
        cli_main,
        ["--output", "json", "quick-test", "run", "--spec", "-"],
        input=json.dumps({"platform": "windows", "goal": "Open Edge", "target": {"window_title_re": "[unclosed"}}),
    )
    assert res_bad_re.exit_code == 2
    assert json.loads(res_bad_re.output)["error"]["code"] == "case.invalid"


def test_cli_quick_test_run_spec_conflict_and_unknown_field_rejected_with_diagnosis(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()

    # Unknown field in --spec fails with exit 2 and inline diagnosis
    bad_spec = runner.invoke(
        cli_main,
        ["--output", "json", "quick-test", "run", "--spec", "-"],
        input=json.dumps({"platform": "windows", "goal": "Test", "extra_bogus": True}),
    )
    assert bad_spec.exit_code == 2
    bad_env = json.loads(bad_spec.output)
    assert bad_env["type"] == "error"
    assert bad_env["diagnosis"]["stage"] == "preparation"
    assert bad_env["diagnosis"]["failure_category"] == "case.invalid"

    # Conflicting --platform vs spec.platform fails with exit 2
    conflict_res = runner.invoke(
        cli_main,
        ["--output", "json", "quick-test", "run", "--platform", "macos", "--spec", "-"],
        input=json.dumps({"platform": "windows", "goal": "Test"}),
    )
    assert conflict_res.exit_code == 2
    conflict_env = json.loads(conflict_res.output)
    assert conflict_env["type"] == "error"
    assert "Conflicting" in conflict_env["error"]["message"]
    assert conflict_env["diagnosis"]["stage"] == "preparation"


def test_cli_quick_test_replay_spec_stdin_and_platform_mismatch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_path = tmp_path / "sample.fsq.yaml"
    case_path.write_text(
        "schemaVersion: fsq.ai-test/v1\nname: Sample\nplatform: macos\nappId: com.apple.Calculator\n---\n- waitMs: 50\n",
        encoding="utf-8",
    )
    seen_requests = []
    monkeypatch.setattr(
        "fsq_agent.adapters.cli._main.replay_quick_test_suite",
        lambda req, **_kw: (
            seen_requests.append(req)
            or SimpleNamespace(
                status="failed",
                model_dump=lambda **_kw: {
                    "suite_id": "suite-fail-1",
                    "platform": "macos",
                    "status": "failed",
                    "total": 1,
                    "passed": 0,
                    "failed": 1,
                    "inconclusive": 0,
                    "error": 0,
                    "skipped": 0,
                    "duration_ms": 10,
                    "cases": [
                        {
                            "status": "failed",
                            "run_id": "replay-fail-1",
                            "platform": "macos",
                            "case_id": "sample",
                            "case_path": str(case_path),
                            "summary": "Assertion failed on step 1",
                            "diagnosis": {
                                "stage": "execution",
                                "failure_category": "assertion_failed",
                                "summary": "Assertion failed on step 1",
                                "repro_case_path": str(case_path),
                            },
                            "warnings": [],
                        }
                    ],
                    "warnings": [],
                },
            )
        ),
    )
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()

    res = runner.invoke(
        cli_main,
        ["--output", "json", "quick-test", "replay", str(case_path), "--spec", "-"],
        input=json.dumps({"platform": "macos", "target": {"app_id": "com.apple.Notes"}}),
    )
    assert res.exit_code == 1
    assert seen_requests[-1].app == "com.apple.Notes"
    env = json.loads(res.output)
    assert env["type"] == "result"
    assert env["result"]["cases"][0]["diagnosis"]["stage"] == "execution"
    assert env["result"]["cases"][0]["diagnosis"]["repro_case_path"] == str(case_path)
    # Platform mismatch rejected with exit 2
    mismatch = runner.invoke(
        cli_main,
        ["--output", "json", "quick-test", "replay", str(case_path), "--spec", "-"],
        input=json.dumps({"platform": "windows"}),
    )
    assert mismatch.exit_code == 2
    mismatch_env = json.loads(mismatch.output)
    assert mismatch_env["diagnosis"]["stage"] == "preparation"

    # Windows Case accepts target.launch_args and target.window_title_re via --spec
    win_case = tmp_path / "win-sample.fsq.yaml"
    win_case.write_text(
        "schemaVersion: fsq.ai-test/v1\nname: WinSample\nplatform: windows\nappId: notepad\n---\n- waitMs: 50\n",
        encoding="utf-8",
    )
    win_res = runner.invoke(
        cli_main,
        ["--output", "json", "quick-test", "replay", str(win_case), "--app", "notepad", "--spec", "-"],
        input=json.dumps({"target": {"launch_args": ["--arg1"], "window_title_re": ".*Notepad.*"}}),
    )
    assert win_res.exit_code == 1
    assert seen_requests[-1].app == "notepad"
    assert seen_requests[-1].launch_args == ["--arg1"]
    assert seen_requests[-1].window_title_re == ".*Notepad.*"

    # Non-Windows Case rejects target.launch_args in --spec with exit 2
    non_win_args = runner.invoke(
        cli_main,
        ["--output", "json", "quick-test", "replay", str(case_path), "--spec", "-"],
        input=json.dumps({"target": {"launch_args": ["--arg1"]}}),
    )
    assert non_win_args.exit_code == 2
    assert json.loads(non_win_args.output)["error"]["code"] == "case.invalid"

    # Invalid window_title_re regex in --spec rejected with exit 2
    bad_re = runner.invoke(
        cli_main,
        ["--output", "json", "quick-test", "replay", str(win_case), "--spec", "-"],
        input=json.dumps({"target": {"window_title_re": "[unclosed"}}),
    )
    assert bad_re.exit_code == 2
    assert json.loads(bad_re.output)["error"]["code"] == "case.invalid"


# ---------------------------------------------------------------------------
# 3. Diagnosis sanitization & stage attribution
# ---------------------------------------------------------------------------


def test_diagnosis_sanitizes_secrets_and_attributes_stages(tmp_path: Path) -> None:
    exec_result = tmp_path / "execution-result.json"
    exec_result.write_text(
        json.dumps(
            {
                "steps": [
                    {"index": 0, "status": "passed", "action": "launch"},
                    {"index": 1, "status": "failed", "action": "click", "error": "Boom api_key=SUPER_SECRET_TOKEN"},
                ]
            }
        ),
        encoding="utf-8",
    )
    manifest = tmp_path / "evidence-manifest.json"
    manifest.write_text(
        json.dumps({"artifacts": [{"kind": "screenshot", "relative_path": "shots/step1.png"}]}),
        encoding="utf-8",
    )

    diag = build_quick_test_run_diagnosis(
        status="failed",
        summary="Failed with SUPER_SECRET_TOKEN in message",
        execution_result_path=exec_result,
        evidence_manifest_path=manifest,
        report_path=tmp_path / "report.html",
        secrets=("SUPER_SECRET_TOKEN",),
    )
    assert diag is not None
    assert diag.stage == "execution"
    assert diag.failed_step == 2
    assert diag.runtime_errors[0]["step"] == 2
    assert "SUPER_SECRET_TOKEN" not in diag.summary
    assert "SUPER_SECRET_TOKEN" not in json.dumps(diag.runtime_errors)
    assert len(diag.key_screenshots) == 1

    # Real RunnerStepResult / RunExecutionResult schema projection (1-based failed_step, step_id, action_name, error_message, primary_failure)
    real_exec = tmp_path / "real-execution-result.json"
    real_exec.write_text(
        json.dumps(
            {
                "primary_failure": {
                    "step_id": "case.fsq.yaml@abc:step:2-invocation-1-attempt-1",
                    "category": "assertion_error",
                    "message": "Expected Dark theme toggle to be checked token=SUPER_SECRET_TOKEN",
                },
                "steps": [
                    {
                        "step_id": "step-0",
                        "source_ref": {"source_type": "fsq_case", "step_index": 0},
                        "status": "passed",
                        "action_name": "launchApp",
                    },
                    {
                        "step_id": "step-1",
                        "source_ref": {"source_type": "fsq_case", "step_index": 1},
                        "status": "passed",
                        "action_name": "click",
                    },
                    {
                        "step_id": "case.fsq.yaml@abc:step:2-invocation-1-attempt-1",
                        "source_ref": {"source_type": "fsq_case", "step_index": 2},
                        "status": "failed",
                        "action_name": "assertVisible",
                        "capability": "windows.assert_visible",
                        "failure_category": "assertion_error",
                        "error_message": None,
                        "phase_reports": [{"phase": "invoke", "status": "failed", "error_message": "Element 'Dark' not visible api_key=SUPER_SECRET_TOKEN"}],
                    },
                    {
                        "step_id": "step-3",
                        "source_ref": {"source_type": "fsq_case", "step_index": 3},
                        "status": "blocked",
                        "action_name": "closeApp",
                        "skip_reason": "blocked_by_previous_failure",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    real_diag = build_quick_test_run_diagnosis(
        status="failed",
        summary="Strict replay failed.",
        execution_result_path=real_exec,
        secrets=("SUPER_SECRET_TOKEN",),
    )
    assert real_diag is not None
    assert real_diag.stage == "execution"
    assert real_diag.failed_step == 3
    assert real_diag.failure_category == "assertion_error"
    assert len(real_diag.runtime_errors) == 2
    first_err = real_diag.runtime_errors[0]
    assert first_err["step"] == 3
    assert first_err["step_id"] == "case.fsq.yaml@abc:step:2-invocation-1-attempt-1"
    assert first_err["action"] == "assertVisible"
    assert first_err["capability"] == "windows.assert_visible"
    assert first_err["failure_category"] == "assertion_error"
    assert "Element 'Dark' not visible" in first_err["message"]
    assert "SUPER_SECRET_TOKEN" not in json.dumps(real_diag.runtime_errors)
    assert real_diag.runtime_errors[1]["step"] == 4
    assert real_diag.runtime_errors[1]["reason"] == "blocked_by_previous_failure"

    # Passing run with save_case conflict -> stage == "save_case"
    save_diag = build_quick_test_run_diagnosis(
        status="success",
        summary="Passed",
        save_case_outcome="conflict",
        warnings=["case.publication_conflict"],
    )
    assert save_diag is not None
    assert save_diag.stage == "save_case"
    assert save_diag.failure_category == "save_case.conflict"

    # Passing run without save error -> None
    assert build_quick_test_run_diagnosis(status="success", summary="All good") is None

    # Sandbox setup error -> stage == "sandbox_setup"
    setup_err = ApplicationError(
        code=ApplicationErrorCode.ENVIRONMENT_UNAVAILABLE,
        category=ApplicationErrorCategory.UNAVAILABLE,
        message="Windows Sandbox setup command #1 failed",
        details={"stage": "sandbox_setup", "exit_code": 7, "stderr_excerpt": "fatal"},
    )
    err_diag = build_quick_test_error_diagnosis(setup_err)
    assert err_diag.stage == "sandbox_setup"
    assert err_diag.runtime_errors[0]["exit_code"] == 7
    assert err_diag.runtime_errors[0]["stderr_excerpt"] == "fatal"

    # Empty string fields in error details (and nested list/dict runtime_errors) stay "" instead of fallback summary text
    empty_stderr_err = ApplicationError(
        code=ApplicationErrorCode.ENVIRONMENT_UNAVAILABLE,
        category=ApplicationErrorCategory.UNAVAILABLE,
        message="",
        details={"stage": "sandbox_setup", "exit_code": 1, "stderr_excerpt": ""},
    )
    empty_stderr_diag = build_quick_test_error_diagnosis(empty_stderr_err)
    assert empty_stderr_diag.summary == "Quick Test did not pass."
    assert empty_stderr_diag.runtime_errors[0]["stderr_excerpt"] == ""

    nested_empty_exec = tmp_path / "nested-empty-execution-result.json"
    nested_empty_exec.write_text(
        json.dumps({"errors": [{"stderr_excerpt": "", "notes": ["", "ok"], "meta": {"detail": ""}}]}),
        encoding="utf-8",
    )
    nested_empty_diag = build_quick_test_run_diagnosis(
        status="failed",
        summary="",
        execution_result_path=nested_empty_exec,
    )
    assert nested_empty_diag is not None
    assert nested_empty_diag.summary == "Quick Test did not pass."
    assert nested_empty_diag.runtime_errors == [{"stderr_excerpt": "", "notes": ["", "ok"], "meta": {"detail": ""}}]


def test_diagnosis_failed_step_enforces_strict_one_based_int() -> None:
    with pytest.raises(ValidationError):
        QuickTestDiagnosis(stage="execution", failure_category="execution.failed", summary="fail", failed_step=0)
    with pytest.raises(ValidationError):
        QuickTestDiagnosis(stage="execution", failure_category="execution.failed", summary="fail", failed_step=True)  # type: ignore[arg-type]

    zero_err = ApplicationError(
        code=ApplicationErrorCode.RUN_EXECUTION_FAILED,
        category=ApplicationErrorCategory.INTERNAL,
        message="Step failed",
        details={"failed_step": 0},
    )
    assert build_quick_test_error_diagnosis(zero_err).failed_step is None

    bool_err = ApplicationError(
        code=ApplicationErrorCode.RUN_EXECUTION_FAILED,
        category=ApplicationErrorCategory.INTERNAL,
        message="Step failed",
        details={"failed_step": True},
    )
    assert build_quick_test_error_diagnosis(bool_err).failed_step is None

    valid_err = ApplicationError(
        code=ApplicationErrorCode.RUN_EXECUTION_FAILED,
        category=ApplicationErrorCategory.INTERNAL,
        message="Step failed",
        details={"failed_step": 2},
    )
    assert build_quick_test_error_diagnosis(valid_err).failed_step == 2


# ---------------------------------------------------------------------------
# 4. Windows Sandbox: mounts XML, auto .exe mount/rebase, setup timeout/fail,
#    quick_test_replay guest args, and host-side --save promotion gate
# ---------------------------------------------------------------------------


def test_wsb_mounts_xml_and_auto_local_exe_readonly_mount(tmp_path: Path) -> None:
    app_dir = tmp_path / "out" / "Default"
    app_dir.mkdir(parents=True)
    exe_path = app_dir / "msedge.exe"
    exe_path.write_bytes(b"MZ")

    # Auto-mount when sandbox.mounts is omitted
    mounts, guest_app, rebases = resolve_sandbox_mounts_and_guest_app(
        app="out/Default/msedge.exe",
        current_directory=tmp_path,
        sandbox_spec=QuickTestSandboxSpec(backend="wsb"),
    )
    assert len(mounts) == 1
    assert mounts[0].host == app_dir.resolve()
    assert mounts[0].guest == r"C:\fsq_app"
    assert mounts[0].readonly is True
    assert guest_app == r"C:\fsq_app\msedge.exe"
    assert rebases == [(r"C:\fsq_app", app_dir.resolve())]

    xml = render_wsb_config_xml(mounts)
    assert "<MappedFolders>" in xml
    assert "<SandboxFolder>C:\\fsq_app</SandboxFolder>" in xml
    assert "<ReadOnly>true</ReadOnly>" in xml

    # Explicit mount covering exe rebases under custom guest path
    explicit_mounts, explicit_guest_app, _ = resolve_sandbox_mounts_and_guest_app(
        app="out/Default/msedge.exe",
        current_directory=tmp_path,
        sandbox_spec=QuickTestSandboxSpec(
            backend="wsb",
            mounts=[QuickTestSandboxMount(host=tmp_path / "out", guest=r"C:\custom_build", readonly=False)],
        ),
    )
    assert len(explicit_mounts) == 1
    assert explicit_guest_app == r"C:\custom_build\Default\msedge.exe"
    assert "<ReadOnly>false</ReadOnly>" in render_wsb_config_xml(explicit_mounts)


def test_wsb_setup_commands_failure_and_timeout_attribute_sandbox_setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    wsb_exe = tmp_path / "wsb.exe"
    wsb_exe.write_bytes(b"")

    # Non-zero exit code with secret in stderr
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *_a, **_kw: subprocess.CompletedProcess(
            args=[],
            returncode=42,
            stdout="",
            stderr="Install failed: api_key=LEAKED_SECRET_123",
        ),
    )
    with pytest.raises(ApplicationError) as fail_exc:
        _run_sandbox_setup_commands(wsb_exe, sandbox_id="sb-1", commands=["installer.exe /S"], timeout_seconds=30)
    assert fail_exc.value.details["stage"] == "sandbox_setup"
    assert fail_exc.value.details["exit_code"] == 42
    assert "LEAKED_SECRET_123" not in str(fail_exc.value.details["stderr_excerpt"])
    assert "[REDACTED]" in str(fail_exc.value.details["stderr_excerpt"])

    # Timeout
    def raise_timeout(*_a, **_kw):
        raise subprocess.TimeoutExpired(cmd="wsb", timeout=1, stderr=b"stuck token=SECRET_XYZ")

    monkeypatch.setattr(subprocess, "run", raise_timeout)
    with pytest.raises(ApplicationError) as timeout_exc:
        _run_sandbox_setup_commands(wsb_exe, sandbox_id="sb-1", commands=["hang.cmd"], timeout_seconds=1)
    assert timeout_exc.value.details["stage"] == "sandbox_setup"
    assert timeout_exc.value.details["reason"] == "setup_timeout"
    assert "SECRET_XYZ" not in str(timeout_exc.value.details["stderr_excerpt"])
    assert "SECRET_XYZ" not in sanitize_setup_stderr("token=SECRET_XYZ")

    # Staging-dir mode: wsb.exe exec returns 0 on host, while guest _setup_rc_0.txt exits 7 with guest stderr
    staging = tmp_path / "wsb-staging"
    staging.mkdir()

    def fake_staged_exec(cmd, **_kw):
        assert cmd == [
            str(wsb_exe),
            "exec",
            "--id",
            "sb-1",
            "-r",
            "ExistingLogin",
            "-c",
            r"cmd.exe /d /c C:\fsq_sandbox\_setup_cmd_0.cmd",
            "--raw",
        ]
        assert "-d" not in cmd
        assert (staging / "_setup_inner_0.cmd").is_file()
        assert (staging / "_setup_cmd_0.cmd").is_file()
        (staging / "_setup_stderr_0.log").write_text("Installer failed: token=GUEST_SECRET_777\n", encoding="utf-8")
        (staging / "_setup_rc_0.txt").write_text("7\n", encoding="utf-8")
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_staged_exec)
    with pytest.raises(ApplicationError) as staged_fail:
        _run_sandbox_setup_commands(wsb_exe, sandbox_id="sb-1", commands=["setup.exe /quiet"], timeout_seconds=10, staging_dir=staging)
    assert staged_fail.value.details["stage"] == "sandbox_setup"
    assert staged_fail.value.details["reason"] == "setup_failed"
    assert staged_fail.value.details["exit_code"] == 7
    assert "Installer failed" in str(staged_fail.value.details["stderr_excerpt"])
    assert "GUEST_SECRET_777" not in str(staged_fail.value.details["stderr_excerpt"])

    # Staging-dir mode timeout when _setup_rc_0.txt never materializes and wait_for_guest_rc=True
    def fake_staged_no_rc(cmd, **_kw):
        assert cmd[cmd.index("-c") + 1] == r"cmd.exe /d /c C:\fsq_sandbox\_setup_cmd_0.cmd"
        (staging / "_setup_stderr_0.log").write_text("Hanging on lock api_key=HANG_SECRET\n", encoding="utf-8")
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_staged_no_rc)
    monkeypatch.setattr("fsq_agent.adapters.cli._windows_sandbox.time.sleep", lambda _s: None)
    clock_ticks = iter([100.0, 100.1, 100.5, 101.5])
    monkeypatch.setattr("fsq_agent.adapters.cli._windows_sandbox.time.monotonic", lambda: next(clock_ticks, 102.0))
    with pytest.raises(ApplicationError) as staged_timeout:
        _run_sandbox_setup_commands(
            wsb_exe,
            sandbox_id="sb-1",
            commands=["hang.exe"],
            timeout_seconds=1,
            staging_dir=staging,
            wait_for_guest_rc=True,
        )
    assert staged_timeout.value.details["stage"] == "sandbox_setup"
    assert staged_timeout.value.details["reason"] == "setup_timeout"
    assert "Hanging on lock" in str(staged_timeout.value.details["stderr_excerpt"])
    assert "HANG_SECRET" not in str(staged_timeout.value.details["stderr_excerpt"])


def test_wsb_setup_commands_raw_json_exit_code_and_live_cmd_wrapper(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert _parse_wsb_raw_exit_code('{\n  "ExitCode": 7\n}\n') == 7
    assert _parse_wsb_raw_exit_code('{"ExitCode": 0}') == 0
    assert _parse_wsb_raw_exit_code('{"ExitCode": true}') is None
    assert _parse_wsb_raw_exit_code('{"ExitCode": "7"}') is None
    assert _parse_wsb_raw_exit_code("[]") is None
    assert _parse_wsb_raw_exit_code("not-json") is None
    assert _parse_wsb_raw_exit_code(None) is None

    wsb_exe = tmp_path / "wsb.exe"
    wsb_exe.write_bytes(b"")
    real_subprocess_run = subprocess.run

    # 1. Exact real `wsb.exe exec --raw` JSON output with staging_dir=None
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda cmd, **_kw: subprocess.CompletedProcess(
            args=cmd,
            returncode=0,
            stdout='{\n  "ExitCode": 7\n}\n',
            stderr="",
        ),
    )
    with pytest.raises(ApplicationError) as no_staging_exc:
        _run_sandbox_setup_commands(wsb_exe, sandbox_id="sb-raw-1", commands=["exit /b 7"], timeout_seconds=10, staging_dir=None)
    assert no_staging_exc.value.code == ApplicationErrorCode.ENVIRONMENT_UNAVAILABLE
    assert no_staging_exc.value.details["stage"] == "sandbox_setup"
    assert no_staging_exc.value.details["reason"] == "setup_failed"
    assert no_staging_exc.value.details["command_index"] == 0
    assert no_staging_exc.value.details["exit_code"] == 7
    assert no_staging_exc.value.details["stderr_excerpt"] == ""

    # 2. Exact real `wsb.exe exec --raw` JSON output with staging_dir + _setup_stderr_0.log (no _setup_rc_0.txt, must NOT hang polling)
    staging = tmp_path / "wsb-raw-staging"
    staging.mkdir()

    expected_wrapper_0 = (
        "@echo off\r\n"
        r"cmd.exe /d /c C:\fsq_sandbox\_setup_inner_0.cmd 1>C:\fsq_sandbox\_setup_stdout_0.log 2>C:\fsq_sandbox\_setup_stderr_0.log"
        "\r\n"
        'set "__FSQ_RC=%ERRORLEVEL%"\r\n'
        r"(echo(%__FSQ_RC%) 1>C:\fsq_sandbox\_setup_rc_0.tmp"
        "\r\n"
        r"move /Y C:\fsq_sandbox\_setup_rc_0.tmp C:\fsq_sandbox\_setup_rc_0.txt 1>nul 2>nul"
        "\r\n"
        "exit /b %__FSQ_RC%\r\n"
    )

    def fake_raw_staged_exec(cmd, **_kw):
        assert (staging / "_setup_cmd_0.cmd").read_bytes() == expected_wrapper_0.encode("ascii")
        (staging / "_setup_stderr_0.log").write_text("Setup step boom: secret=RAW_GUEST_SECRET_456\n", encoding="utf-8")
        return subprocess.CompletedProcess(
            args=cmd,
            returncode=0,
            stdout='{\n  "ExitCode": 7\n}\n',
            stderr="",
        )

    monkeypatch.setattr(subprocess, "run", fake_raw_staged_exec)
    with pytest.raises(ApplicationError) as staged_raw_exc:
        _run_sandbox_setup_commands(
            wsb_exe,
            sandbox_id="sb-raw-2",
            commands=["setup.cmd"],
            timeout_seconds=10,
            staging_dir=staging,
            wait_for_guest_rc=True,
        )
    assert staged_raw_exc.value.code == ApplicationErrorCode.ENVIRONMENT_UNAVAILABLE
    assert staged_raw_exc.value.details["stage"] == "sandbox_setup"
    assert staged_raw_exc.value.details["reason"] == "setup_failed"
    assert staged_raw_exc.value.details["command_index"] == 0
    assert staged_raw_exc.value.details["exit_code"] == 7
    assert "Setup step boom" in str(staged_raw_exc.value.details["stderr_excerpt"])
    assert "RAW_GUEST_SECRET_456" not in str(staged_raw_exc.value.details["stderr_excerpt"])
    assert "[REDACTED]" in str(staged_raw_exc.value.details["stderr_excerpt"])

    # 3. Live execution of generated _setup_cmd_{i}.cmd via cmd.exe /d /c on Windows
    if sys.platform == "win32":
        live_staging = tmp_path / "wsb-live-cmd"
        live_staging.mkdir()

        def fake_live_wsb_exec(cmd, **_kw):
            exec_arg = cmd[cmd.index("-c") + 1]
            wrapper_name = exec_arg.rsplit("\\", 1)[-1]
            wrapper_path = live_staging / wrapper_name
            assert wrapper_path.is_file()
            wrapper_text = wrapper_path.read_text(encoding="ascii")
            assert r'"C:\fsq_sandbox' not in wrapper_text
            if wrapper_name == "_setup_cmd_0.cmd":
                assert wrapper_path.read_bytes() == expected_wrapper_0.encode("ascii")
            use_rel_cwd = " " in str(live_staging) or not str(live_staging).isascii()
            host_dir_token = "." if use_rel_cwd else str(live_staging)
            host_wrapper = live_staging / f"_host{wrapper_name}"
            host_wrapper.write_bytes(wrapper_text.replace(r"C:\fsq_sandbox", host_dir_token).encode("ascii"))
            wrapper_arg = rf".\_host{wrapper_name}" if use_rel_cwd else str(host_wrapper)
            inner_completed = real_subprocess_run(
                ["cmd.exe", "/d", "/c", wrapper_arg],
                cwd=str(live_staging),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
                check=False,
            )
            return subprocess.CompletedProcess(
                args=cmd,
                returncode=0,
                stdout=f'{{\n  "ExitCode": {inner_completed.returncode}\n}}\n',
                stderr="",
            )

        monkeypatch.setattr(subprocess, "run", fake_live_wsb_exec)
        with pytest.raises(ApplicationError) as live_cmd_exc:
            _run_sandbox_setup_commands(
                wsb_exe,
                sandbox_id="sb-live-win32",
                commands=[
                    "echo Setup ok",
                    "echo Live wrapper error token=LIVE_CMD_SECRET_999 1>&2 & exit /b 7",
                ],
                timeout_seconds=10,
                staging_dir=live_staging,
                wait_for_guest_rc=True,
            )
        assert (live_staging / "_setup_rc_0.txt").read_text(encoding="utf-8").strip() == "0"
        assert "Setup ok" in (live_staging / "_setup_stdout_0.log").read_text(encoding="utf-8")
        assert (live_staging / "_setup_rc_1.txt").read_text(encoding="utf-8").strip() == "7"
        assert "Live wrapper error" in (live_staging / "_setup_stderr_1.log").read_text(encoding="utf-8")
        assert live_cmd_exc.value.details["stage"] == "sandbox_setup"
        assert live_cmd_exc.value.details["reason"] == "setup_failed"
        assert live_cmd_exc.value.details["command_index"] == 1
        assert live_cmd_exc.value.details["exit_code"] == 7
        assert "Live wrapper error" in str(live_cmd_exc.value.details["stderr_excerpt"])
        assert "LIVE_CMD_SECRET_999" not in str(live_cmd_exc.value.details["stderr_excerpt"])
        assert "[REDACTED]" in str(live_cmd_exc.value.details["stderr_excerpt"])


def test_wsb_quick_test_replay_guest_args_and_strip_sandbox_paths(tmp_path: Path) -> None:
    case_path = tmp_path / "win.fsq.yaml"
    case_path.write_text(
        "schemaVersion: fsq.ai-test/v1\nname: Win\nplatform: windows\n---\n- waitMs: 50\n",
        encoding="utf-8",
    )
    spec = SandboxCommandSpec(
        kind="quick_test_replay",
        current_directory=tmp_path,
        output_format="json",
        non_interactive=True,
        case_path=case_path,
        app="out/msedge.exe",
    )
    external_case, args = _build_guest_cli_args(
        spec,
        guest_app=r"C:\fsq_app\msedge.exe",
    )
    assert external_case == [(rf"C:\fsq_sandbox\case_src\000\{case_path.name}", case_path.resolve())]
    assert "quick-test" in args
    assert "replay" in args
    assert "--app" in args
    assert args[args.index("--app") + 1] == r"C:\fsq_app\msedge.exe"

    # Strip sandbox paths from recorded YAML before host promotion
    raw_yaml = "schemaVersion: fsq.ai-test/v1\nname: Win\nplatform: windows\nappId: C:\\fsq_app\\msedge.exe\n---\n- waitMs: 50\n"
    cleaned = strip_sandbox_paths_from_case_yaml(raw_yaml)
    header = next(yaml.safe_load_all(cleaned))
    assert "appId" not in header


@pytest.mark.parametrize(("command", "operation"), [(("quick-test", "run"), "quick-test.run"), (("case", "create"), "case.create")])
@pytest.mark.parametrize("output", ["json", "jsonl"])
def test_wsb_explore_app_and_save_promotes_on_host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command, operation, output) -> None:
    from hashlib import sha256

    from fsq_agent.execution import RunLifecycleService, RunSource, allocate_run
    from fsq_agent.models import EvidenceBundle, RunnerStepResult, VerificationResult

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    root = tmp_path / ".fsq" / "quick-test"
    run = allocate_run(workspace=root, workspace_name="quick-test", platform="windows", source_id="fixture", mode="explore", source=RunSource(kind="goal", goal_summary="Verify the fixture"))
    run_dir = root / ".fsq/runs/windows" / run.run_id
    candidate = run_dir / "recorded.fsq.yaml"
    original_candidate = b"schemaVersion: fsq.ai-test/v1\nname: Dark Mode\nplatform: windows\nappId: 'C:\\fsq_app\\fixture.exe'\n---\n- waitMs:\n    duration_ms: 100\n"
    candidate.write_bytes(original_candidate)
    mapping = [{"command_index": 0, "source_step_id": "source", "step_execution_id": "execution", "invocation_path": ["root", "0"]}]
    (run_dir / "recording.json").write_text(
        json.dumps(
            {
                "status": "recorded",
                "validation_status": "passed",
                "draft": False,
                "source_run_id": run.run_id,
                "source_status": "success",
                "command_mapping": mapping,
            }
        ),
        encoding="utf-8",
    )
    lifecycle = RunLifecycleService()
    step = RunnerStepResult(step_id="execution", step_execution_id="execution", source_step_id="source", invocation_path=("root", "0"), status="passed")
    bundle = EvidenceBundle(bundle_id="fixture", run_id=run.run_id, completeness="complete", steps=[step])
    frozen = lifecycle.freeze(run_dir, run, bundle=bundle, verification=VerificationResult(status="success", summary="Passed"))
    lifecycle.finalize(run_dir, run, execution_result=frozen)
    frozen_record = (run_dir / "execution-result.json").read_bytes()
    captured_specs: list[SandboxCommandSpec] = []

    def fake_wsb(spec: SandboxCommandSpec, **_kw) -> SandboxExecutionOutcome:
        captured_specs.append(spec)
        terminal_record = {
            "type": "result",
            "status": "success",
            "result": {
                "status": "success",
                "run_id": run.run_id,
                "summary": "Dark mode enabled",
                "candidate_case_path": str(candidate),
                "recording_draft": False,
                "warnings": [],
            },
        }
        recovered = _recover_sandbox_recorded_case(host_mount_root=root, terminal_record=terminal_record, mounts=())
        return SandboxExecutionOutcome(0, terminal_record, "", recovered_candidate=recovered)

    monkeypatch.setattr("fsq_agent.adapters.cli._main.execute_in_windows_sandbox", fake_wsb)
    monkeypatch.chdir(tmp_path)

    runner = CliRunner()
    args = ["--output", output, *command, "--platform", "windows", "--app", "edge-canary", "--sandbox", "wsb", "--goal", "Enable dark mode", "--save", "settings/dark-mode"]
    res = runner.invoke(cli_main, args)
    assert res.exit_code == 0, res.output
    assert captured_specs[0].app == "edge-canary"
    assert captured_specs[0].save_case == "settings/dark-mode"
    env = json.loads(res.output)
    assert env["operation"] == operation
    saved_path = tmp_path / "fsq-tests" / "windows" / "settings" / "dark-mode.fsq.yaml"
    assert saved_path.is_file()
    assert env["result"]["save_case_outcome"] == "created"
    assert Path(env["result"]["saved_case_path"]) == saved_path.resolve()
    published = saved_path.read_bytes()
    relation = json.loads((run_dir / "lineage.jsonl").read_text(encoding="utf-8").splitlines()[-1])
    assert relation["candidate_digest"] == sha256(original_candidate).hexdigest()
    assert relation["case_digest"] == sha256(published).hexdigest()
    assert relation["originating_run_id"] == run.run_id
    assert relation["command_mapping"] == mapping
    assert (run_dir / relation["saved_snapshot_path"]).read_bytes() == published
    assert b"fsq_app" not in published

    original = b"A different pre-existing Case.\n"
    saved_path.write_bytes(original)
    conflict = runner.invoke(cli_main, args)
    assert conflict.exit_code == 1, conflict.output
    failure = json.loads(conflict.output)
    assert failure["type"] == "result"
    assert failure["operation"] == operation
    assert failure["status"] == "failed"
    assert failure["result"]["status"] == "success"
    assert failure["result"]["save_case_outcome"] == "conflict"
    assert failure["error"]["code"] == ("case.publication_conflict" if operation == "case.create" else "quick_test.save_case_conflict")
    assert failure["result"]["diagnosis"]["stage"] == "save_case"
    assert saved_path.read_bytes() == original
    assert candidate.read_bytes() == original_candidate
    assert (run_dir / "execution-result.json").read_bytes() == frozen_record


# ---------------------------------------------------------------------------
# 5. Bundled SKILL.md reflects Slice 3 unified CLI, --spec, WSB, diagnosis
# ---------------------------------------------------------------------------
