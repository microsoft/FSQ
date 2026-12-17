# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from fsq_agent.adapters.cli import _windows_sandbox
from fsq_agent.adapters.cli import main as cli
from fsq_agent.application import ApplicationError, ApplicationErrorCategory, ApplicationErrorCode


def test_start_parses_drives_mount_permissions_setup_and_ttl(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    exe = tmp_path / "app.exe"
    exe.touch()
    captured = {}

    def start(**kwargs):
        captured.update(kwargs)
        return {"status": "running", "wsb_id": "instance"}

    monkeypatch.setattr(_windows_sandbox, "start_managed_windows_sandbox", start)
    result = CliRunner().invoke(
        cli,
        [
            "--output",
            "jsonl",
            "sandbox",
            "start",
            "--backend",
            "wsb",
            "--app",
            "app.exe",
            "--mount",
            r"D:\build artifacts:C:\app",
            "--mount",
            r"x:E:\cache:rw",
            "--setup",
            "first",
            "--setup",
            "second",
            "--ttl",
            "2m",
            "--reset",
        ],
    )
    assert result.exit_code == 0, result.output
    spec = captured["sandbox_spec"]
    assert [(str(mount.host), mount.guest, mount.readonly) for mount in spec.mounts] == [
        (r"D:\build artifacts", r"C:\app", True),
        ("x", r"E:\cache", False),
    ]
    assert spec.setup == ["first", "second"]
    assert Path(captured["app"]).resolve() == exe.resolve()
    assert captured["ttl_seconds"] == 120
    assert captured["reset"] is True
    record = json.loads(result.output)
    assert record["operation"] == "sandbox.start"
    assert record["result"]["wsb_id"] == "instance"


def test_start_resolves_project_defaults_and_cli_app_precedence(monkeypatch, tmp_path):
    (tmp_path / "build").mkdir()
    (tmp_path / "build" / "project.exe").touch()
    child = tmp_path / "subdir"
    child.mkdir()
    (child / "override.exe").touch()
    (tmp_path / "fsq.yaml").write_text("windows:\n  sandbox: wsb\n  app: build/project.exe\n", encoding="utf-8")
    monkeypatch.chdir(child)
    calls = []

    def start(**kwargs):
        calls.append(kwargs)
        return {"status": "running"}

    monkeypatch.setattr(_windows_sandbox, "start_managed_windows_sandbox", start)
    runner = CliRunner()
    result = runner.invoke(cli, ["sandbox", "start"])
    assert result.exit_code == 0, result.output
    assert Path(calls[0]["app"]) == tmp_path / "build" / "project.exe"
    assert calls[0]["ttl_seconds"] == 3600
    assert calls[0]["sandbox_spec"].mounts == []
    result = runner.invoke(cli, ["sandbox", "start", "--app", "override.exe", "--ttl", "0"])
    assert result.exit_code == 0, result.output
    assert Path(calls[1]["app"]) == child / "override.exe"
    assert calls[1]["ttl_seconds"] == 0


@pytest.mark.parametrize(
    "args",
    [
        ["start"],
        ["start", "--backend", "wsb", "--ttl", "-1h"],
        ["start", "--backend", "wsb", "--ttl", "0m"],
        ["start", "--backend", "wsb", "--mount", r"host:C:\guest:invalid"],
        ["start", "--backend", "wsb", "--app", "missing.exe"],
        ["mount", ".", "C:/guest"],
        ["mount", "--backend", "wsb", ".", "relative"],
        ["status", "--backend", "other", "--json"],
    ],
)
def test_invalid_inputs_exit_two_without_runtime(monkeypatch, tmp_path, args):
    monkeypatch.chdir(tmp_path)

    def unexpected(**kwargs):
        pytest.fail("Invalid input must not invoke a lifecycle operation")

    monkeypatch.setattr(_windows_sandbox, f"{args[0]}_managed_windows_sandbox", unexpected)
    outer = [] if "--json" in args else ["--output", "json"]
    result = CliRunner().invoke(cli, [*outer, "sandbox", *args])
    assert result.exit_code == 2, result.output
    record = json.loads(result.output)
    assert record["type"] == "error"
    assert record["operation"] == f"sandbox.{args[0]}"


def test_mount_defaults_read_only_and_runtime_failure_is_unavailable(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    mounts = []

    def mount(*, current_directory, mount):
        assert current_directory == tmp_path
        mounts.append(mount)
        if not mount.readonly:
            raise ApplicationError(
                code=ApplicationErrorCode.ENVIRONMENT_UNAVAILABLE,
                category=ApplicationErrorCategory.UNAVAILABLE,
                message="Incompatible active mount",
                action="Use sandbox start --reset.",
            )
        return {"status": "running"}

    monkeypatch.setattr(_windows_sandbox, "mount_managed_windows_sandbox", mount)
    args = ["--output", "json", "sandbox", "mount", "--backend", "wsb", ".", "C:/guest"]
    runner = CliRunner()
    result = runner.invoke(cli, args)
    assert result.exit_code == 0, result.output
    assert mounts[0].readonly is True
    result = runner.invoke(cli, [*args, "--rw"])
    assert result.exit_code == 4, result.output
    assert mounts[1].readonly is False
    assert json.loads(result.output)["operation"] == "sandbox.mount"


@pytest.mark.parametrize("command", ["status", "stop"])
def test_status_and_stop_json_override_parent_mode(monkeypatch, command):
    data = {"status": "stopped", "mounts": [], "idle_ttl_remaining_seconds": None}
    monkeypatch.setattr(_windows_sandbox, f"{command}_managed_windows_sandbox", lambda: data)
    result = CliRunner().invoke(cli, ["--output", "human", "sandbox", command, "--backend", "wsb", "--json"])
    assert result.exit_code == 0, result.output
    record = json.loads(result.output)
    assert record["operation"] == f"sandbox.{command}"
    assert record["result"] == data
