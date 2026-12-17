# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from __future__ import annotations

import json
import os
import sys
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest
from click.testing import CliRunner

if TYPE_CHECKING:
    from pathlib import Path

from fsq_agent.adapters.cli import main
from fsq_agent.adapters.cli._quick_test_spec import merge_quick_test_replay_inputs, merge_quick_test_run_inputs
from fsq_agent.adapters.cli._windows_sandbox import (
    SandboxCommandSpec,
    _build_guest_cli_args,
    _effective_sandbox_secret_env,
    _prepare_guest_user_config_snapshot,
    _resolve_effective_sandbox_spec,
    _stage_runtime_secrets,
)
from fsq_agent.adapters.cli._wsb_guest import _load_and_delete_runtime_secrets, _merge_child_environment, run_guest_command
from fsq_agent.application import ApplicationError, QuickTestSpec
from fsq_agent.config import (
    delete_user_runtime_secret,
    list_user_runtime_secret_names,
    load_project_config,
    load_settings,
    load_user_runtime_secrets,
    populate_runtime_secrets_from_env,
    save_openai_provider,
    set_user_runtime_secret,
)
from fsq_agent.core.runtime_secrets import RuntimeSecretStore
from fsq_agent.models import ConfigurationError, RuntimeSecretSettings, validate_runtime_secret_name


def test_runtime_secret_settings_populate_values_preserves_unset_allowlist() -> None:
    settings = RuntimeSecretSettings(allowed_env_names=["MSA_EMAIL", "MSA_PASSWORD", "MSA_EMAIL"])
    assert settings.allowed_env_names == ["MSA_EMAIL", "MSA_PASSWORD"]

    settings.populate_values({"MSA_EMAIL": "alice@example.com", "MSA_PASSWORD": "", "UNRELATED": "leak"})

    assert settings.allowed_env_names == ["MSA_EMAIL", "MSA_PASSWORD"]
    assert settings.private_values() == {"MSA_EMAIL": "alice@example.com"}

    store = RuntimeSecretStore.from_settings(settings)
    assert store.available_names() == ("MSA_EMAIL",)
    assert store.warnings() == ("Runtime secret MSA_PASSWORD is configured but not set.",)
    assert store.resolve("MSA_EMAIL") == "alice@example.com"
    with pytest.raises(ConfigurationError, match="not set"):
        store.resolve("MSA_PASSWORD")


@pytest.mark.parametrize("bad_name", ["", "   ", "FOO=bar", "123_BAD", "BAD-NAME", "A B", "BAD\nNAME"])
def test_validate_runtime_secret_name_rejects_invalid_and_plaintext_pairs(bad_name: str) -> None:
    with pytest.raises(ValueError, match=r"Runtime secret|Invalid runtime secret"):
        validate_runtime_secret_name(bad_name)


def test_user_runtime_secrets_store_crud_isolation_and_precedence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    user_root = tmp_path / ".fsq"
    assert load_user_runtime_secrets(user_root) == {}
    assert list_user_runtime_secret_names(user_root) == ()
    assert not user_root.exists()

    set_user_runtime_secret("MSA_PASSWORD", "stored-pass", user_config_root=user_root)
    set_user_runtime_secret("MSA_EMAIL", "stored@example.com", user_config_root=user_root)
    assert list_user_runtime_secret_names(user_root) == ("MSA_EMAIL", "MSA_PASSWORD")
    assert (user_root / "secrets.json").is_file()
    assert not (user_root / "auth" / "secrets.json").exists()

    # Switching providers must never remove ~/.fsq/secrets.json.
    save_openai_provider(model="gpt-5", api_key="sk-real-provider-key-123456", user_config_root=user_root)
    assert list_user_runtime_secret_names(user_root) == ("MSA_EMAIL", "MSA_PASSWORD")

    # Precedence: os.environ > ~/.fsq/secrets.json, strictly within allowlist.
    monkeypatch.setenv("MSA_EMAIL", "env@example.com")
    monkeypatch.setenv("NOT_ALLOWLISTED", "should-not-load")
    rs = RuntimeSecretSettings(allowed_env_names=["MSA_EMAIL", "MSA_PASSWORD", "MISSING_VAR"])
    populate_runtime_secrets_from_env(rs, user_config_root=user_root)
    assert rs.allowed_env_names == ["MSA_EMAIL", "MSA_PASSWORD", "MISSING_VAR"]
    assert rs.private_values() == {"MSA_EMAIL": "env@example.com", "MSA_PASSWORD": "stored-pass"}

    assert delete_user_runtime_secret("MSA_EMAIL", user_config_root=user_root) is True
    assert delete_user_runtime_secret("MSA_EMAIL", user_config_root=user_root) is False
    assert list_user_runtime_secret_names(user_root) == ("MSA_PASSWORD",)


def test_load_settings_populates_allowlisted_runtime_secrets_from_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        """
runtime_secrets:
  allowed_env_names:
    - TEST_ACCOUNT_EMAIL
    - TEST_ACCOUNT_PASSWORD
""",
        encoding="utf-8",
    )
    monkeypatch.setenv("TEST_ACCOUNT_EMAIL", "tester@example.com")
    monkeypatch.delenv("TEST_ACCOUNT_PASSWORD", raising=False)

    settings = load_settings(config_path, user_config_root=tmp_path / "user")

    assert settings.runtime_secrets.allowed_env_names == ["TEST_ACCOUNT_EMAIL", "TEST_ACCOUNT_PASSWORD"]
    assert settings.runtime_secrets.private_values() == {"TEST_ACCOUNT_EMAIL": "tester@example.com"}


def test_project_config_top_level_secret_env_and_cli_merge(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()
    (tmp_path / "fsq.yaml").write_text(
        "secret_env:\n  - MSA_EMAIL\n  - MSA_PASSWORD\n  - MSA_EMAIL\nwindows:\n  app: edge\n",
        encoding="utf-8",
    )
    cfg = load_project_config(tmp_path)
    assert cfg is not None
    assert cfg.secret_env == ["MSA_EMAIL", "MSA_PASSWORD"]

    spec = QuickTestSpec.model_validate({"platform": "windows", "goal": "Sign in", "secret_env": ["MSA_PASSWORD", "MSA_TOTP"]})
    merged_run = merge_quick_test_run_inputs(
        spec=spec,
        platform=None,
        goal=None,
        app=None,
        target_id=None,
        url=None,
        sandbox=None,
        save_case=None,
        project_config=cfg,
        secret_envs=("MSA_TOTP", "EXTRA_SECRET"),
    )
    assert merged_run["secret_env"] == ["MSA_EMAIL", "MSA_PASSWORD", "MSA_TOTP", "EXTRA_SECRET"]

    merged_replay = merge_quick_test_replay_inputs(
        spec=spec,
        case_platform="windows",
        app=None,
        device=None,
        url=None,
        sandbox=None,
        project_config=cfg,
        secret_envs=("EXTRA_SECRET",),
    )
    assert merged_replay["secret_env"] == ["MSA_EMAIL", "MSA_PASSWORD", "MSA_TOTP", "EXTRA_SECRET"]

    with pytest.raises(ApplicationError, match="KEY=VALUE"):
        merge_quick_test_run_inputs(
            spec=spec,
            platform=None,
            goal=None,
            app=None,
            target_id=None,
            url=None,
            sandbox=None,
            save_case=None,
            project_config=cfg,
            secret_envs=("MSA_PASSWORD=plaintext",),
        )


def test_project_config_rejects_plaintext_key_value_in_secret_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / ".git").mkdir()
    (tmp_path / "fsq.yaml").write_text("secret_env:\n  - MSA_PASSWORD=secret123\n", encoding="utf-8")
    with pytest.raises(ConfigurationError) as exc_info:
        load_project_config(tmp_path)
    serialized_ctx = json.dumps(exc_info.value.context)
    assert "secret123" not in serialized_ctx
    assert '"input"' not in serialized_ctx

    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    run_res = runner.invoke(main, ["--output", "json", "quick-test", "run", "--goal", "check"])
    assert run_res.exit_code != 0
    assert "secret123" not in run_res.output

    # Passing a non-`=` invalid secret/token mistakenly as NAME does not echo it back.
    bad_name_res = runner.invoke(main, ["--output", "json", "secrets", "set", "9SuperSecretToken!", "--value-stdin"], input="val\n")
    assert bad_name_res.exit_code == 2
    assert "9SuperSecretToken!" not in bad_name_res.output


def test_cli_secrets_set_list_delete_commands(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    user_root = tmp_path / ".fsq"
    monkeypatch.setattr("fsq_agent.config._paths.Path.home", lambda: tmp_path)
    runner = CliRunner()

    # Non-interactive without --value-stdin is rejected with exact machine operation name.
    res = runner.invoke(main, ["--output", "json", "--non-interactive", "secrets", "set", "MSA_PASSWORD"])
    assert res.exit_code == 2
    err_payload = json.loads(res.output)
    assert err_payload["operation"] == "secrets.set"
    assert err_payload["type"] == "error"

    # KEY=VALUE rejected before prompting.
    res = runner.invoke(main, ["secrets", "set", "MSA_PASSWORD=oops"])
    assert res.exit_code == 2

    # --value-stdin works in JSON mode and never echoes the secret value.
    sentinel_input = "SuperSecretValue!987"
    res = runner.invoke(main, ["--output", "json", "secrets", "set", "MSA_PASSWORD", "--value-stdin"], input=f"{sentinel_input}\n")
    assert res.exit_code == 0, res.output
    assert sentinel_input not in res.output
    payload = json.loads(res.output)
    assert payload["operation"] == "secrets.set"
    assert payload["result"] == {"name": "MSA_PASSWORD", "status": "saved"}

    # Interactive prompt works in Human mode.
    res = runner.invoke(main, ["secrets", "set", "MSA_EMAIL"], input="alice@example.com\n")
    assert res.exit_code == 0, res.output
    assert "alice@example.com" not in res.output

    # List emits names only.
    res = runner.invoke(main, ["--output", "json", "secrets", "list"])
    assert res.exit_code == 0
    assert sentinel_input not in res.output
    assert json.loads(res.output)["result"] == {"names": ["MSA_EMAIL", "MSA_PASSWORD"]}

    # Delete removes secret and reports not_found on repeat.
    res = runner.invoke(main, ["--output", "json", "secrets", "delete", "MSA_PASSWORD"])
    assert res.exit_code == 0
    assert json.loads(res.output)["result"] == {"name": "MSA_PASSWORD", "status": "deleted"}

    res = runner.invoke(main, ["--output", "json", "secrets", "delete", "MSA_PASSWORD"])
    assert res.exit_code == 2
    assert json.loads(res.output)["error"]["code"] == "secret.not_found"

    # Stored file lives at ~/.fsq/secrets.json and not under auth/.
    assert (user_root / "secrets.json").is_file()


def test_wsb_runtime_secrets_staging_snapshot_isolation_and_guest_unlink(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    user_root = tmp_path / ".fsq"
    set_user_runtime_secret("MSA_PASSWORD", "wsb-pass-123", user_config_root=user_root)
    set_user_runtime_secret("UNLISTED_SECRET", "never-in-wsb", user_config_root=user_root)
    save_openai_provider(model="gpt-5", api_key="sk-provider-1234567890", user_config_root=user_root)

    # Provider snapshot must NEVER copy ~/.fsq/secrets.json into guest snapshot.
    snapshot_dir = tmp_path / "snapshot"
    _prepare_guest_user_config_snapshot(host_user_root=user_root, snapshot_dir=snapshot_dir, require_provider=True)
    assert not (snapshot_dir / "secrets.json").exists()
    assert not (snapshot_dir / "auth" / "secrets.json").exists()

    # Project fsq.yaml + CLI spec allowlist merge and stage only allowlisted non-empty values.
    project_dir = tmp_path / "repo"
    (project_dir / ".git").mkdir(parents=True)
    (project_dir / "fsq.yaml").write_text("secret_env:\n  - MSA_EMAIL\n", encoding="utf-8")
    monkeypatch.setenv("MSA_EMAIL", "wsb@example.com")

    spec = SandboxCommandSpec(
        kind="case_create",
        current_directory=project_dir,
        output_format="jsonl",
        non_interactive=True,
        goal="Sign in",
        secret_env=("MSA_PASSWORD", "UNSET_VAR"),
    )
    effective_names = _effective_sandbox_secret_env(spec)
    assert effective_names == ("MSA_EMAIL", "MSA_PASSWORD", "UNSET_VAR")

    effective_spec = _resolve_effective_sandbox_spec(spec)
    _, cli_args = _build_guest_cli_args(effective_spec)
    assert "--secret-env" in cli_args
    assert "MSA_EMAIL" in cli_args
    assert "MSA_PASSWORD" in cli_args
    assert "UNSET_VAR" in cli_args
    assert "wsb-pass-123" not in " ".join(cli_args)
    assert "wsb@example.com" not in " ".join(cli_args)

    staging = tmp_path / "staging"
    staging.mkdir()
    _stage_runtime_secrets(effective_names, host_user_root=user_root, staging_dir=staging)
    staged_file = staging / "_runtime_secrets.json"
    assert staged_file.is_file()
    staged_data = json.loads(staged_file.read_text(encoding="utf-8"))
    assert staged_data == {"MSA_EMAIL": "wsb@example.com", "MSA_PASSWORD": "wsb-pass-123"}
    assert "UNLISTED_SECRET" not in staged_data

    # Guest helper reads and immediately deletes the file.
    loaded = _load_and_delete_runtime_secrets(staged_file)
    assert loaded == {"MSA_EMAIL": "wsb@example.com", "MSA_PASSWORD": "wsb-pass-123"}
    assert not staged_file.exists()

    # Even malformed JSON is unconditionally deleted upon read.
    bad_file = staging / "_runtime_secrets.json"
    bad_file.write_text("{not-json", encoding="utf-8")
    with pytest.raises(ValueError, match="Expecting property name"):
        _load_and_delete_runtime_secrets(bad_file)
    assert not bad_file.exists()


def test_wsb_run_guest_command_injects_lp_environment_and_unlinks_secrets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    secrets_file = tmp_path / "_runtime_secrets.json"
    expected_value = "mem-only-sentinel"
    secrets_file.write_text(json.dumps({"MSA_PASSWORD": expected_value}), encoding="utf-8")
    captured_env: dict[str, object] = {}

    class _FakeHandle:
        def Close(self) -> None:
            pass

    def _fake_startup() -> SimpleNamespace:
        return SimpleNamespace(dwFlags=0, hStdInput=None, hStdOutput=None, hStdError=None)

    def _fake_create_process(_app, _cmd, _pa, _ta, _inherit, _flags, env, _cwd, _startup):
        captured_env["lpEnvironment"] = env
        return _FakeHandle(), _FakeHandle(), 1, 2

    fake_win32job = SimpleNamespace(
        CreateJobObject=lambda *a: _FakeHandle(),
        QueryInformationJobObject=lambda _job, info: {"BasicLimitInformation": {"LimitFlags": 0}} if info == 1 else {"ActiveProcesses": 0},
        SetInformationJobObject=lambda *a: None,
        AssignProcessToJobObject=lambda *a: None,
        TerminateJobObject=lambda *a: None,
        JobObjectExtendedLimitInformation=1,
        JobObjectBasicAccountingInformation=2,
        JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE=0x2000,
    )
    fake_win32process = SimpleNamespace(
        STARTUPINFO=_fake_startup,
        CreateProcess=_fake_create_process,
        ResumeThread=lambda _t: None,
        GetExitCodeProcess=lambda _p: 0,
    )
    fake_win32con = SimpleNamespace(STARTF_USESTDHANDLES=0x100, CREATE_SUSPENDED=0x4)
    fake_win32event = SimpleNamespace(WAIT_OBJECT_0=0, WaitForSingleObject=lambda _p, _t: 0)
    fake_win32api = SimpleNamespace(TerminateProcess=lambda *a: None)
    fake_msvcrt = SimpleNamespace(get_osfhandle=lambda fd: fd)

    monkeypatch.setitem(sys.modules, "win32job", fake_win32job)
    monkeypatch.setitem(sys.modules, "win32process", fake_win32process)
    monkeypatch.setitem(sys.modules, "win32con", fake_win32con)
    monkeypatch.setitem(sys.modules, "win32event", fake_win32event)
    monkeypatch.setitem(sys.modules, "win32api", fake_win32api)
    monkeypatch.setitem(sys.modules, "msvcrt", fake_msvcrt)
    monkeypatch.setattr(os, "set_handle_inheritable", lambda *a: None, raising=False)

    out_path = tmp_path / "out.log"
    err_path = tmp_path / "err.log"
    with out_path.open("w", encoding="utf-8") as out_f, err_path.open("w", encoding="utf-8") as err_f:
        rc = run_guest_command(
            [sys.executable, "-V"],
            cwd=str(tmp_path),
            stdout=out_f,
            stderr=err_f,
            cancel_file=tmp_path / "cancel.marker",
            secrets_file=secrets_file,
        )

    assert rc == 0
    assert not secrets_file.exists()
    env_passed = captured_env["lpEnvironment"]
    assert isinstance(env_passed, dict)
    assert env_passed["MSA_PASSWORD"] == expected_value


def test_malformed_user_secrets_file_fails_closed_without_leaking_text(tmp_path: Path) -> None:
    user_root = tmp_path / ".fsq"
    user_root.mkdir()
    leaked_sentinel = "DO_NOT_LEAK_THIS_SECRET_999"
    (user_root / "secrets.json").write_text(f'{{"version": 1, "secrets": {{"A": "{leaked_sentinel}"', encoding="utf-8")

    with pytest.raises(ConfigurationError) as exc_info:
        load_user_runtime_secrets(user_root)
    assert leaked_sentinel not in str(exc_info.value)
    assert leaked_sentinel not in json.dumps(exc_info.value.context)


def test_application_bind_runtime_secrets_merges_project_and_request_allowlist(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from fsq_agent.application._quick_test import _bind_runtime_secrets
    from fsq_agent.config import Settings

    user_root = tmp_path / ".fsq"
    set_user_runtime_secret("MSA_PASSWORD", "stored-secret", user_config_root=user_root)
    monkeypatch.setenv("MSA_EMAIL", "env@example.com")

    (tmp_path / ".git").mkdir()
    (tmp_path / "fsq.yaml").write_text("secret_env:\n  - MSA_EMAIL\n", encoding="utf-8")
    project_cfg = load_project_config(tmp_path)

    settings = Settings()
    _bind_runtime_secrets(
        settings,
        project_config=project_cfg,
        request_secret_env=["MSA_PASSWORD", "UNSET_NAME"],
        user_config_root=user_root,
    )
    assert settings.runtime_secrets.allowed_env_names == ["MSA_EMAIL", "MSA_PASSWORD", "UNSET_NAME"]
    assert settings.runtime_secrets.private_values() == {"MSA_EMAIL": "env@example.com", "MSA_PASSWORD": "stored-secret"}


def test_wsb_attached_finally_unlinks_runtime_secrets_on_exec_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from fsq_agent.adapters.cli import _windows_sandbox as wsb
    from fsq_agent.adapters.cli._wsb_lease import Lease

    user_root = tmp_path / ".fsq"
    set_user_runtime_secret("MSA_PASSWORD", "ephemeral-attached-secret", user_config_root=user_root)
    lease_staging = tmp_path / "lease"
    (lease_staging / "control" / "runs").mkdir(parents=True)
    (lease_staging / "snapshots").mkdir(parents=True)
    (lease_staging / "artifacts").mkdir(parents=True)

    runtime = (tmp_path / "py", (tmp_path / "site",), None)
    (lease_staging / "runtime.json").write_bytes(wsb._runtime_signature(runtime))
    lease = Lease(
        wsb_id="wsb-attached",
        staging_dir=lease_staging,
        mounts=(),
        setup_fingerprint="fp",
        ttl_seconds=3600,
        expires_at=None,
        last_run_id=None,
        phase="ready",
        watchdog_token=None,
    )

    observed_staged: dict[str, bool] = {}

    def _boom_popen(*_args, **_kwargs):
        run_dirs = list((lease_staging / "control" / "runs").iterdir())
        assert len(run_dirs) == 1
        observed_staged["existed_before_exec"] = (run_dirs[0] / "_runtime_secrets.json").is_file()
        raise RuntimeError("simulated wsb exec launch failure")

    monkeypatch.setattr(wsb, "_discover_python_mounts", lambda: runtime)
    monkeypatch.setattr(wsb, "_prepare_guest_user_config_snapshot", lambda **_kw: None)
    monkeypatch.setattr(wsb, "record_artifacts", lambda *_a, **_kw: None)
    monkeypatch.setattr(wsb, "_stage_sandbox_files", lambda **_kw: None)
    monkeypatch.setattr(wsb.subprocess, "Popen", _boom_popen)

    slot = SimpleNamespace(release=lambda *_a, **_kw: None, finish=lambda *_a, **_kw: None)
    spec = SandboxCommandSpec(
        kind="case_create",
        current_directory=tmp_path,
        output_format="jsonl",
        non_interactive=True,
        goal="Sign in",
        secret_env=("MSA_PASSWORD",),
    )
    with pytest.raises(RuntimeError, match="simulated wsb exec launch failure"):
        wsb._execute_attached(
            spec,
            tmp_path / "wsb.exe",
            slot,  # type: ignore[arg-type]
            lease,
            host_user_root=user_root,
            host_mount_root=tmp_path / "runs",
            mount_rebases=[],
            guest_app=None,
            event_callback=None,
            cancel_check=None,
            timeout_seconds=10.0,
        )

    assert observed_staged["existed_before_exec"] is True
    assert list((lease_staging / "control" / "runs").rglob("_runtime_secrets.json")) == []


def test_runtime_secret_settings_assignment_validation_and_non_string_handling(tmp_path: Path) -> None:
    from pydantic import ValidationError

    from fsq_agent.application.secrets import delete_runtime_secret, set_runtime_secret

    rs = RuntimeSecretSettings()
    rs.allowed_env_names = ["MSA_EMAIL", "MSA_PASSWORD", "MSA_EMAIL"]
    assert rs.allowed_env_names == ["MSA_EMAIL", "MSA_PASSWORD"]

    with pytest.raises(ValidationError, match="KEY=VALUE"):
        rs.allowed_env_names = ["BAD=plaintext"]

    with pytest.raises(ValidationError, match="must be a string"):
        rs.allowed_env_names = [b"BYTES_SECRET"]  # type: ignore[list-item]

    with pytest.raises(ApplicationError, match="must be a string"):
        set_runtime_secret(name=123, value="val", user_config_root=tmp_path)  # type: ignore[arg-type]

    with pytest.raises(ApplicationError, match="must be a string"):
        delete_runtime_secret(name=None, user_config_root=tmp_path)  # type: ignore[arg-type]


def test_wsb_attached_permission_error_on_unlink_still_finishes_lease_unhealthy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from fsq_agent.adapters.cli import _windows_sandbox as wsb
    from fsq_agent.adapters.cli._wsb_lease import Lease

    user_root = tmp_path / ".fsq"
    set_user_runtime_secret("MSA_PASSWORD", "locked-secret", user_config_root=user_root)
    lease_staging = tmp_path / "lease_locked"
    (lease_staging / "control" / "runs").mkdir(parents=True)
    (lease_staging / "snapshots").mkdir(parents=True)
    (lease_staging / "artifacts").mkdir(parents=True)

    runtime = (tmp_path / "py", (tmp_path / "site",), None)
    (lease_staging / "runtime.json").write_bytes(wsb._runtime_signature(runtime))
    lease = Lease(
        wsb_id="wsb-locked",
        staging_dir=lease_staging,
        mounts=(),
        setup_fingerprint="fp",
        ttl_seconds=3600,
        expires_at=None,
        last_run_id=None,
        phase="ready",
        watchdog_token=None,
    )

    finish_calls: list[bool] = []
    slot = SimpleNamespace(
        release=lambda *_a, **_kw: None,
        finish=lambda _lease, *, last_run_id, healthy: finish_calls.append(healthy),
    )
    monkeypatch.setattr(wsb, "_discover_python_mounts", lambda: runtime)
    monkeypatch.setattr(wsb, "_prepare_guest_user_config_snapshot", lambda **_kw: None)
    monkeypatch.setattr(wsb, "record_artifacts", lambda *_a, **_kw: None)
    monkeypatch.setattr(wsb, "_stage_sandbox_files", lambda **_kw: None)
    monkeypatch.setattr(wsb.subprocess, "Popen", lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("popen failed")))
    monkeypatch.setattr(wsb, "_unlink_runtime_secrets_best_effort", lambda _dir: False)

    spec = SandboxCommandSpec(
        kind="case_create",
        current_directory=tmp_path,
        output_format="jsonl",
        non_interactive=True,
        goal="Sign in",
        secret_env=("MSA_PASSWORD",),
    )
    with pytest.raises(RuntimeError, match="popen failed"):
        wsb._execute_attached(
            spec,
            tmp_path / "wsb.exe",
            slot,  # type: ignore[arg-type]
            lease,
            host_user_root=user_root,
            host_mount_root=tmp_path / "runs",
            mount_rebases=[],
            guest_app=None,
            event_callback=None,
            cancel_check=None,
            timeout_seconds=10.0,
        )

    assert finish_calls == [False]


def test_wsb_disposable_stages_runtime_secrets_only_after_setup_commands(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from fsq_agent.adapters.cli import _windows_sandbox as wsb
    from fsq_agent.application import QuickTestSandboxSpec

    user_root = tmp_path / ".fsq"
    set_user_runtime_secret("MSA_PASSWORD", "post-setup-secret", user_config_root=user_root)

    observed: dict[str, bool] = {}

    def _fake_run_setup(_wsb_exe, *, sandbox_id, commands, timeout_seconds, staging_dir):
        observed["exists_during_setup"] = (staging_dir / "_runtime_secrets.json").exists()

    def _fake_popen(*_args, **_kwargs):
        raise RuntimeError("stop before guest exec")

    runtime = (tmp_path / "py", (tmp_path / "site",), None)
    monkeypatch.setattr(wsb, "_ensure_no_running_sandboxes", lambda _exe: None)
    monkeypatch.setattr(wsb, "resolve_sandbox_mounts_and_guest_app", lambda **_kw: ((), None, []))
    monkeypatch.setattr(wsb, "_wsb_slot", lambda *_a, **_kw: SimpleNamespace(validate_mounts=lambda _m: None, acquire=lambda **_kw: None))
    monkeypatch.setattr(wsb, "_discover_python_mounts", lambda: runtime)
    monkeypatch.setattr(wsb, "record_artifacts", lambda *_a, **_kw: None)
    monkeypatch.setattr(wsb, "_prepare_guest_user_config_snapshot", lambda **_kw: None)
    monkeypatch.setattr(wsb, "_stage_sandbox_files", lambda **_kw: None)
    monkeypatch.setattr(wsb, "_write_sandbox_setup_scripts", lambda *_a, **_kw: None)
    monkeypatch.setattr(wsb, "_start_sandbox_instance", lambda *_a, **_kw: "wsb-disp-1")
    monkeypatch.setattr(wsb, "_share_sandbox_folders", lambda *_a, **_kw: None)
    monkeypatch.setattr(wsb, "_connect_and_background_sandbox_window", lambda *_a, **_kw: None)
    monkeypatch.setattr(wsb, "_wait_for_existing_login_session", lambda *_a, **_kw: None)
    monkeypatch.setattr(wsb, "_minimize_sandbox_client_window", lambda: None)
    monkeypatch.setattr(wsb, "_run_wsb_command", lambda *_a, **_kw: SimpleNamespace(returncode=0, stdout="", stderr=""))
    monkeypatch.setattr(wsb, "_run_sandbox_setup_commands", _fake_run_setup)
    monkeypatch.setattr(wsb, "_stop_sandbox_instance", lambda *_a, **_kw: None)
    monkeypatch.setattr(wsb, "harvest_artifacts", lambda *_a, **_kw: None)

    staged_before_popen: dict[str, bool] = {}
    orig_stage = wsb._stage_runtime_secrets

    def _spy_stage(names, *, host_user_root, staging_dir):
        orig_stage(names, host_user_root=host_user_root, staging_dir=staging_dir)
        staged_before_popen["exists_after_stage"] = (staging_dir / "_runtime_secrets.json").is_file()

    monkeypatch.setattr(wsb, "_stage_runtime_secrets", _spy_stage)
    monkeypatch.setattr(wsb.subprocess, "Popen", _fake_popen)

    spec = SandboxCommandSpec(
        kind="quick_test_run",
        current_directory=tmp_path,
        output_format="jsonl",
        non_interactive=True,
        goal="Sign in",
        secret_env=("MSA_PASSWORD",),
        sandbox_spec=QuickTestSandboxSpec(backend="wsb", setup=["echo setup"]),
        cli_wsb=False,
    )
    with pytest.raises(RuntimeError, match="stop before guest exec"):
        wsb._execute_in_locked_sandbox(
            spec,
            tmp_path / "wsb.exe",
            user_root,
            event_callback=None,
            on_live_runs=None,
            cancel_check=None,
            timeout_seconds=10.0,
        )

    assert observed["exists_during_setup"] is False
    assert staged_before_popen["exists_after_stage"] is True


def test_secrets_lock_when_config_yaml_absent_and_value_bounds_and_guest_retry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    user_root = tmp_path / ".fsq"
    user_root.mkdir()
    # Pre-provision secrets.json with neither config.yaml nor .config.lock present.
    (user_root / "secrets.json").write_text(json.dumps({"version": 1, "secrets": {"MSA_PASSWORD": "ok"}}), encoding="utf-8")
    assert not (user_root / "config.yaml").exists()
    assert not (user_root / ".config.lock").exists()

    loaded = load_user_runtime_secrets(user_root)
    assert loaded == {"MSA_PASSWORD": "ok"}
    # Lock file was opened/created rather than bypassing _open_provider_lock as ("missing", None).
    assert (user_root / ".config.lock").is_file()

    # NUL byte and >8192 length rejected on set_user_runtime_secret and CLI --value-stdin.
    with pytest.raises(ConfigurationError, match="NUL"):
        set_user_runtime_secret("MSA_PASSWORD", "abc\x00def", user_config_root=user_root)

    with pytest.raises(ConfigurationError, match="8192"):
        set_user_runtime_secret("MSA_PASSWORD", "x" * 8193, user_config_root=user_root)

    monkeypatch.setattr("fsq_agent.config._paths.Path.home", lambda: tmp_path)
    runner = CliRunner()
    nul_res = runner.invoke(main, ["--output", "json", "secrets", "set", "MSA_PASSWORD", "--value-stdin"], input="bad\x00val\n")
    assert nul_res.exit_code == 2
    oversized_res = runner.invoke(main, ["--output", "json", "secrets", "set", "MSA_PASSWORD", "--value-stdin"], input=("a" * 8193) + "\n")
    assert oversized_res.exit_code == 2

    # Guest _load_and_delete_runtime_secrets retries transient PermissionError on unlink.
    flaky_file = tmp_path / "_runtime_secrets.json"
    flaky_file.write_text(json.dumps({"MSA_PASSWORD": "retry-ok"}), encoding="utf-8")
    real_unlink = flaky_file.__class__.unlink
    attempts = {"n": 0}

    def _flaky_unlink(self_path, missing_ok: bool = False) -> None:
        if self_path == flaky_file and attempts["n"] < 2:
            attempts["n"] += 1
            raise PermissionError("WinError 32 simulated share contention")
        real_unlink(self_path, missing_ok=missing_ok)

    monkeypatch.setattr(flaky_file.__class__, "unlink", _flaky_unlink)
    monkeypatch.setattr("fsq_agent.adapters.cli._wsb_guest.time.sleep", lambda _s: None)
    assert _load_and_delete_runtime_secrets(flaky_file) == {"MSA_PASSWORD": "retry-ok"}
    assert attempts["n"] == 2
    assert not flaky_file.exists()

    # Windows case-insensitive environment deduplication.
    merged_env = _merge_child_environment({"msa_password": "stale", "PATH": "C:\\Windows"}, {"MSA_PASSWORD": "fresh"})
    assert merged_env is not None
    assert merged_env["MSA_PASSWORD"] == "fresh"  # noqa: S105
    if sys.platform == "win32":
        assert "msa_password" not in merged_env
