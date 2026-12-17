# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from __future__ import annotations

import contextlib
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from fsq_agent.adapters.cli import _windows_sandbox as runner
from fsq_agent.adapters.cli import _wsb_artifacts as artifacts
from fsq_agent.adapters.cli import main
from fsq_agent.application import ApplicationError, QuickTestSandboxSpec
from fsq_agent.models import RunMetadata, RunSource


def test_attached_runs_keep_separate_reports_and_do_not_share_ownership_file(monkeypatch, tmp_path):
    user_root = tmp_path / "user"
    quick_root = user_root / "quick-test"
    quick_root.mkdir(parents=True)
    state_file = quick_root / "wsb-sandbox.json"
    state_file.write_text("verified host lease", encoding="utf-8")
    staging = user_root / "wsb-staging-test"
    staging.mkdir()
    lease = SimpleNamespace(staging_dir=staging, wsb_id="active-id", mounts=())
    finished = []
    slot = SimpleNamespace(acquire=lambda **_: lease, finish=lambda finished_lease, **kwargs: finished.append((finished_lease, kwargs)))
    shares = []
    directories = []
    monkeypatch.setattr(runner.sys, "platform", "win32")
    monkeypatch.setattr(runner, "_resolve_wsb_executable", lambda: Path("wsb.exe"))
    monkeypatch.setattr(runner, "slot_lock", contextlib.nullcontext)
    monkeypatch.setattr(runner, "_wsb_slot", lambda *args: slot)
    monkeypatch.setattr(runner, "_discover_python_mounts", lambda: (tmp_path, (), None))
    monkeypatch.setattr(runner, "_share_wsb_folder", lambda _, __, host, guest, *, writable: shares.append((host, guest, writable)))
    monkeypatch.setattr(runner, "_stage_sandbox_runtime", lambda *args: None)
    monkeypatch.setattr(runner, "_connect_and_background_sandbox_window", lambda *args, **kwargs: None)
    monkeypatch.setattr(runner, "_wait_for_existing_login_session", lambda *args, **kwargs: None)
    monkeypatch.setattr(runner, "_run_wsb_command", lambda *args, **kwargs: None)
    runner._prepare_warm_sandbox(Path("wsb.exe"), QuickTestSandboxSpec(), lease)

    def no_disposable(*args, **kwargs):
        pytest.fail("warm execution must not start or stop a disposable sandbox")

    monkeypatch.setattr(runner, "_start_sandbox_instance", no_disposable)
    monkeypatch.setattr(runner, "_stop_sandbox_instance", no_disposable)

    class Guest:
        def __init__(self, args, **kwargs):
            directories.append(args[args.index("-c") + 1])
            self.args = args

        def poll(self):
            return 0

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(runner, "subprocess", SimpleNamespace(Popen=Guest, DEVNULL=runner.subprocess.DEVNULL, TimeoutExpired=runner.subprocess.TimeoutExpired))

    original_rename, original_rmtree = Path.rename, artifacts.shutil.rmtree
    sleeps = []
    faults = set()

    def fail_once(operation, path, winerror):
        if len(directories) == 1 and operation not in faults:
            faults.add(operation)
            error = PermissionError(13, "transient Windows filesystem error", str(path))
            error.winerror = winerror
            raise error

    def rename(path, target):
        if path.name == "artifact" and target.name == "iteration-1":
            fail_once("rename", path, 5)
        return original_rename(path, target)

    def rmtree(path, *args, **kwargs):
        directory = Path(path)
        if directory.name.startswith(".wsb-publication-"):
            fail_once("cleanup", path, 33)
        if directory == staging / "artifacts/.fsq" and len(directories) == 1:
            nested = directory / "already-removed"
            if "mirror_clear" not in faults:
                nested.unlink()
                fail_once("mirror_clear", path, 32)
            assert not nested.exists()
        return original_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(Path, "rename", rename)
    monkeypatch.setattr(artifacts.shutil, "rmtree", rmtree)
    monkeypatch.setattr(artifacts, "time", SimpleNamespace(monotonic=lambda: 0.25 * len(sleeps), sleep=sleeps.append))

    original_copystat = artifacts.shutil.copystat
    skipped_timestamps = []

    def copystat(source, destination, **kwargs):
        if Path(source) == staging / "artifacts/.fsq/runs/windows/iteration-1":
            skipped_timestamps.append(Path(source))
            error = PermissionError(13, "Windows could not preserve directory timestamps")
            error.winerror = 5
            raise error
        return original_copystat(source, destination, **kwargs)

    monkeypatch.setattr(artifacts.shutil, "copystat", copystat)

    case = tmp_path / "smoke.fsq.yaml"
    case.write_text("schemaVersion: fsq.ai-test/v1\nname: Fixture\nplatform: windows\n---\n- waitMs:\n    duration_ms: 10\n", encoding="utf-8")

    def collect(*, staging_dir, guest_mount_root, host_mount_root, **_):
        command = json.loads((staging_dir / "command.json").read_text(encoding="utf-8"))
        assert command["sandbox_reused"] is True
        strict = "test" in command["cli_args"]
        if strict:
            assert (staging_dir / "case_src/000/smoke.fsq.yaml").read_bytes() == case.read_bytes()
        mirrored_root = staging / "artifacts"
        assert not any(mirrored_root.iterdir())
        run_id = f"iteration-{len(directories)}"
        run = mirrored_root / ".fsq" / "runs" / "windows" / run_id
        run.mkdir(parents=True)
        (mirrored_root / ".fsq/already-removed").touch()
        (run / "report.html").write_text(run_id, encoding="utf-8")
        (staging_dir / "done.marker").touch()
        (staging_dir / "cleanup.marker").touch()
        (staging_dir / "exit_code.txt").write_text("0", encoding="ascii")
        completed = {"run_id": run_id, "report_path": str(host_mount_root / run.relative_to(mirrored_root) / "report.html")}
        return 0, {"type": "result", "result": {"cases": [completed]} if strict else completed}, ""

    monkeypatch.setattr(runner, "_stream_and_collect_guest_result", collect)
    outcomes = [
        runner.execute_in_windows_sandbox(runner.SandboxCommandSpec(kind, tmp_path, "jsonl", True, goal="verify", case_path=case, user_config_root=user_root, cli_wsb=True))
        for kind in ("quick_test_run", "case_create", "case_test")
    ]

    assert len(set(directories)) == 3
    for index, outcome in enumerate(outcomes, 1):
        assert outcome.exit_code == 0
        run_id = f"iteration-{index}"
        payload = outcome.terminal_record["result"]
        completed = payload["cases"][0] if "cases" in payload else payload
        assert completed["run_id"] == run_id
        assert Path(completed["report_path"]).read_text(encoding="utf-8") == run_id
    assert finished == [(lease, {"last_run_id": f"iteration-{index}", "healthy": True}) for index in range(1, 4)]
    assert faults == {"rename", "cleanup", "mirror_clear"}
    assert sleeps == [0.25] * 3
    assert skipped_timestamps == [staging / "artifacts/.fsq/runs/windows/iteration-1"]
    assert state_file.read_text(encoding="utf-8") == "verified host lease"
    assert any(host == staging / "artifacts" and writable for host, _, writable in shares)
    assert all(not state_file.is_relative_to(host) for host, _guest, writable in shares if writable)


@pytest.mark.parametrize(
    "fault, operation, path_category, finish_failure, id_source",
    [
        ("copy_file", "artifact_copy", "run_artifacts", "recovery", "mirror"),
        ("copy_file", "artifact_copy", "run_artifacts", "recovery_cleanup", "mirror"),
        ("copy_file", "artifact_copy", "run_artifacts", "temporary_cleanup", "mirror"),
        ("nested_scan", "artifact_copy", "run_artifacts", None, "mirror"),
        ("nested_mkdir", "artifact_copy", "run_artifacts", None, "mirror"),
        ("host_root", "artifact_install", "host_run_store", None, "mirror"),
        ("rename", "artifact_install", "run_artifacts", "stop", "path"),
        ("rename", "artifact_install", "run_artifacts", None, "mirror"),
        ("cleanup", "artifact_install", "run_artifacts", None, "mirror"),
        ("journal_unlink", "journal_unlink", "publication_journal", None, "mirror"),
        ("mirror_clear", "mirror_clear", "artifact_mirror", None, "mirror"),
        ("mirror_clear", "mirror_clear", "artifact_mirror", None, "mismatch"),
        ("mirror_clear", "mirror_clear", "artifact_mirror", None, "malformed"),
        ("mirror_clear", "mirror_clear", "artifact_mirror", None, "two_fields"),
        ("mirror_clear", "mirror_clear", "artifact_mirror", None, "incomplete_v2"),
        ("mirror_clear", "mirror_clear", "artifact_mirror", None, "malformed_evidence"),
        ("mirror_clear", "mirror_clear", "artifact_mirror", None, "no_schema"),
        ("mirror_clear", "mirror_clear", "artifact_mirror", None, "wrong_timestamp"),
        ("mirror_clear", "mirror_clear", "artifact_mirror", None, "historical"),
    ],
)
def test_attached_finalization_reports_only_safe_primary_and_secondary_facts(tmp_path, monkeypatch, fault, operation, path_category, finish_failure, id_source):
    user_root = tmp_path / "user"
    wsb_executable = Path("wsb.exe")
    sandbox_id = "00000000-0000-0000-0000-000000000001"
    running = False
    successful_run_id = "verify-20261203T123456Z-a1b2c3"
    historical_id = "historical-20261202T123456Z-a1b2c3"
    terminal_run_id = historical_id if id_source == "historical" else r"C:\guest-private\arbitrary-filename" if id_source == "path" else successful_run_id
    started_at = datetime(2026, 12, 3, 12, 34, 56, tzinfo=UTC)
    prior_start = started_at - timedelta(days=1)

    def run_record(run_id, moment):
        return RunMetadata(run_id=run_id, workspace={"name": "fixture"}, platform="windows", mode="explore", status="success", started_at=moment, source=RunSource(kind="goal"))

    evidence = Path(".fsq/runs/windows") / successful_run_id / "nested" / "private-evidence-name"
    host_root = runner.resolve_run_store_root(user_root)
    if id_source == "historical":
        historical_run = host_root / ".fsq/runs/windows" / historical_id
        historical_run.mkdir(parents=True)
        (historical_run / "run.json").write_text(run_record(historical_id, prior_start).model_dump_json(), encoding="utf-8")
    staging = user_root / f"wsb-staging-{sandbox_id}"
    journal = staging / ".artifact-publication.json"
    mirror = staging / "artifacts"
    injections = []
    sleeps = []
    collected = False
    copy_started = False

    def command(args, **_):
        nonlocal running
        if args[0] == "stop" and finish_failure != "stop":
            running = False
        if args[0] == "list":
            return SimpleNamespace(returncode=0, stdout=json.dumps({"WindowsSandboxEnvironments": [{"Id": sandbox_id}] if running else []}))
        return SimpleNamespace(returncode=0, stdout='{"ExitCode": 0}')

    def collect(*, staging_dir, **_):
        nonlocal collected
        (staging_dir / "cleanup.marker").touch()
        target = mirror / evidence
        target.parent.mkdir(parents=True)
        target.write_text("private payload", encoding="utf-8")
        if id_source == "malformed":
            metadata = "{invalid JSON"
        elif id_source in {"two_fields", "incomplete_v2"}:
            fields = {"run_id": successful_run_id, "platform": "windows"}
            if id_source == "incomplete_v2":
                fields["schema_version"] = "fsq.run/v2"
            metadata = json.dumps(fields)
        else:
            metadata_id = historical_id if id_source == "mismatch" else successful_run_id
            moment = prior_start if id_source in {"mismatch", "wrong_timestamp"} else started_at
            record = run_record(metadata_id, moment)
            metadata = record.model_dump_json(exclude={"schema_version"} if id_source == "no_schema" else None)
            if id_source == "malformed_evidence":
                malformed = json.loads(metadata)
                malformed["evidence"] = {"status": []}
                metadata = json.dumps(malformed)
        (target.parent.parent / "run.json").write_text(metadata, encoding="utf-8")
        collected = True
        return 0, {"type": "result", "result": {"run_id": terminal_run_id, "warnings": ["private guest warning"]}}, "private guest stderr"

    def fail_io(*, secondary=False):
        if running:
            assert journal.is_file() == (operation != "mirror_clear")
        injections.append(running)
        error = PermissionError(13, "private exception", str(mirror / evidence), None, str(user_root / "private-target"))
        error.winerror = 33 if secondary else 5
        raise error

    def copy_artifact(source, destination, *args):
        if fault == "copy_file" and (running or finish_failure == "recovery"):
            fail_io(secondary=not running)
        original_copy(source, destination, *args)

    def rename(path, destination):
        if fault == "rename" and path.name == "artifact" and running:
            fail_io()
        return original_rename(path, destination)

    def unlink(path, *args, **kwargs):
        if fault == "journal_unlink" and path == journal and running:
            fail_io()
        return original_unlink(path, *args, **kwargs)

    def clear(path):
        if fault == "mirror_clear" and running:
            (path / evidence.parent.parent / "run.json").unlink()
            fail_io()
        original_clear(path)

    def cleanup(directory):
        original_cleanup(directory)
        if fault == "cleanup" and running:
            fail_io()
        if (finish_failure == "temporary_cleanup" and running) or (finish_failure == "recovery_cleanup" and not running):
            fail_io(secondary=True)

    def scandir(path):
        # Match the copy's Path directly; POSIX rmtree also calls scandir with an fd.
        if fault == "nested_scan" and running and copy_started and path == (mirror / evidence).parent:
            fail_io()
        return original_scandir(path)

    def mkdir(path, *args, **kwargs):
        nonlocal copy_started
        if Path(path).name == "artifact":
            copy_started = True
        if fault == "nested_mkdir" and running and Path(path).parts[-2:] == ("artifact", "nested"):
            fail_io()
        return original_mkdir(path, *args, **kwargs)

    def lstat(path, *args, **kwargs):
        # Fail the harvest probe once without obscuring later lease verification.
        if fault == "host_root" and running and collected and path == host_root and not injections:
            fail_io()
        return original_lstat(path, *args, **kwargs)

    slot = runner.WsbSlot(user_root, wsb_executable, command, recover=lambda lease: runner._recover_attached_artifacts(lease, user_root=user_root))
    original_copy, original_rename, original_unlink = runner._copy_run_artifact, Path.rename, Path.unlink
    original_clear, original_cleanup = artifacts.clear_artifact_mirror, artifacts.tempfile.TemporaryDirectory.cleanup
    original_scandir, original_mkdir, original_lstat = artifacts.os.scandir, artifacts.os.mkdir, Path.lstat
    monkeypatch.setattr(runner, "_require_wsb_executable", lambda: wsb_executable)
    monkeypatch.setattr(runner, "slot_lock", contextlib.nullcontext)
    monkeypatch.setattr(runner, "_wsb_slot", lambda *_: slot)
    monkeypatch.setattr(runner, "_discover_python_mounts", lambda: (tmp_path, (), None))
    monkeypatch.setattr(runner.subprocess, "Popen", lambda *args, **kwargs: SimpleNamespace(poll=lambda: 0, wait=lambda timeout: 0))
    monkeypatch.setattr(runner, "_stream_and_collect_guest_result", collect)
    monkeypatch.setattr(runner, "_copy_run_artifact", copy_artifact)
    monkeypatch.setattr(Path, "rename", rename)
    monkeypatch.setattr(Path, "unlink", unlink)
    monkeypatch.setattr(artifacts, "clear_artifact_mirror", clear)
    monkeypatch.setattr(artifacts, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(artifacts, "time", SimpleNamespace(monotonic=lambda: sum(sleeps), sleep=sleeps.append))
    monkeypatch.setattr(artifacts.tempfile.TemporaryDirectory, "cleanup", cleanup)
    monkeypatch.setattr(artifacts.os, "scandir", scandir)
    monkeypatch.setattr(artifacts.os, "mkdir", mkdir)
    monkeypatch.setattr(Path, "lstat", lstat)

    def prepare(_lease):
        for directory in (mirror, staging / "control/runs", staging / "snapshots"):
            directory.mkdir(parents=True)
        (staging / "runtime.json").write_bytes(runner._runtime_signature((tmp_path, (), None)))

    # Create an owned slot using only the in-process fake Windows Sandbox command.
    def launch(_):
        nonlocal running
        running = True
        return sandbox_id

    slot.start(mounts=(), setup=QuickTestSandboxSpec(), ttl_seconds=0, reset=False, launch=launch, prepare=prepare)
    monkeypatch.setattr("fsq_agent.adapters.cli._main.execute_in_windows_sandbox", lambda spec, **kw: runner.execute_in_windows_sandbox(replace(spec, user_config_root=user_root), **kw))
    cli = CliRunner()
    with cli.isolated_filesystem(temp_dir=tmp_path):
        outcome = cli.invoke(main, ["--output", "json", "quick-test", "run", "--platform", "windows", "--sandbox", "wsb", "--goal", "verify"])
    assert outcome.exit_code == 5, outcome.output
    record = json.loads(outcome.output)
    assert record["diagnosis"]["stage"] == "execution"
    error = record["error"]
    assert error["category"] == "internal"
    details = error["details"]
    assert details["operation"] == operation
    assert details["path_category"] == path_category
    assert details["errno"] == 13
    assert details["winerror"] == 5
    assert details.get("run_id") == (successful_run_id if id_source == "mirror" else None)
    assert not any(token in outcome.output for token in ("private", "arbitrary-filename", sandbox_id, historical_id))
    retries = fault in {"rename", "cleanup"} or finish_failure in {"temporary_cleanup", "recovery_cleanup"}
    assert sleeps == ([0.25] * 8 if retries else [])
    if finish_failure in {"recovery", "recovery_cleanup"}:
        recovery_operation = "artifact_copy" if finish_failure == "recovery" else "artifact_install"
        assert details["finish_failure"] == {"stage": "cleanup", "operation": recovery_operation, "path_category": "run_artifacts", "errno": 13, "winerror": 33, "exception_type": "PermissionError"}
        assert "temporary_cleanup_failure" not in details
        assert injections == [True, *([False] * (9 if finish_failure == "recovery_cleanup" else 1))]
        assert not running
        assert journal.is_file()
        assert (mirror / evidence).is_file()
        if finish_failure == "recovery_cleanup":
            assert (host_root / evidence).read_text(encoding="utf-8") == "private payload"
    elif finish_failure == "stop":
        assert details["finish_failure"]["stage"] == "stop"
        assert injections == [True] * 9
        assert running
        assert journal.is_file()
        assert (mirror / evidence).is_file()
    elif finish_failure == "temporary_cleanup":
        assert details["temporary_cleanup_failure"]["winerror"] == 33
        assert details["temporary_cleanup_failure"]["operation"] == "artifact_install"
        assert not running
    else:
        assert "finish_failure" not in details
        assert not running
        assert not staging.exists()
        if fault in {"rename", "cleanup"}:
            assert injections == [True] * 9
            assert (host_root / evidence).read_text(encoding="utf-8") == "private payload"


def test_cli_wsb_opt_in_excludes_other_callers(monkeypatch, tmp_path):
    specs = []

    def execute(spec, **_):
        specs.append(spec)
        return runner.SandboxExecutionOutcome(0, {"type": "result", "result": {"status": "success"}}, "")

    monkeypatch.setattr("fsq_agent.adapters.cli._main.execute_in_windows_sandbox", execute)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "fsq.yaml").write_text("windows:\n  app: notepad\n  sandbox: wsb\n", encoding="utf-8")
    case = tmp_path / "fixture.fsq.yaml"
    case.touch()
    monkeypatch.setattr("fsq_agent.adapters.cli._main.discover_quick_test_suite_cases", lambda **_: ("windows", [SimpleNamespace(case_path=case)]))
    result = CliRunner().invoke(main, ["--output", "json", "case", "test", str(case), "--platform", "windows"])
    assert result.exit_code == 0, result.output
    assert specs[0].cli_wsb is True
    assert specs[0].app == "notepad"
    assert specs[0].app_source == "project_config"
    assert not runner.SandboxCommandSpec("quick_test_run", Path.cwd(), "human", False).cli_wsb


def test_sandbox_ci_destination_cannot_replace_the_source_case(monkeypatch, tmp_path):
    case = tmp_path / "smoke.fsq.yaml"
    original = b"schemaVersion: fsq.ai-test/v1\nname: Fixture\nplatform: windows\n---\n- waitMs:\n    duration_ms: 10\n"
    case.write_bytes(original)
    monkeypatch.setattr("fsq_agent.adapters.cli._main.execute_in_windows_sandbox", lambda *a, **k: pytest.fail("must reject unsafe export before Windows Sandbox"))
    result = CliRunner().invoke(main, ["--output", "json", "case", "test", str(case), "--sandbox", "wsb", "--markdown-summary", str(case)])
    assert result.exit_code == 2, result.output
    assert json.loads(result.output)["operation"] == "case.test"
    assert case.read_bytes() == original


def test_cancelled_batch_does_not_start_a_vm_after_waiting_for_the_slot(monkeypatch, tmp_path):
    cancelled = False

    @contextlib.contextmanager
    def wait_for_slot():
        nonlocal cancelled
        cancelled = True
        yield

    monkeypatch.setattr(runner, "slot_lock", wait_for_slot)
    monkeypatch.setattr(runner, "_require_wsb_executable", lambda: Path("wsb.exe"))
    monkeypatch.setattr(runner, "resolve_run_store_root", lambda *_: pytest.fail("a cancelled batch cannot prepare a guest"))
    spec = runner.SandboxCommandSpec("quick_test_replay", tmp_path, "json", True, user_config_root=tmp_path)
    outcome = runner.execute_in_windows_sandbox(spec, cancel_check=lambda: cancelled)
    assert outcome.exit_code == 130
    assert outcome.terminal_record is None


def test_doctor_preserves_readiness_if_sandbox_housekeeping_fails(monkeypatch, tmp_path):
    root = tmp_path / ".fsq" / "quick-test"
    root.mkdir(parents=True)
    (root / "wsb-sandbox.json").touch()
    monkeypatch.setattr(runner.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(runner.sys, "platform", "win32")

    def unavailable():
        raise runner._sandbox_unavailable("WSB CLI not found", "Restore Windows Sandbox.")

    monkeypatch.setattr(runner, "_require_wsb_executable", unavailable)
    monkeypatch.setattr(runner, "slot_lock", contextlib.nullcontext)
    monkeypatch.setattr("fsq_agent.environments.providers._windows._locate_wsb_executable", lambda: None)
    with CliRunner().isolated_filesystem(temp_dir=tmp_path):
        result = CliRunner().invoke(main, ["--output", "json", "doctor", "--platform", "windows", "--sandbox", "wsb"])
    message = json.loads(result.output)
    assert message["type"] == "result"
    assert any("managed Sandbox state could not be reconciled" in warning for warning in message["result"]["warnings"])
    assert any(platform["platform"] == "windows" for platform in message["result"]["platforms"])


@pytest.mark.parametrize("journal_kind", ["quick-test", "project", "wrong-host", "wrong-run"])
def test_stop_recovers_only_verified_legacy_quick_test_history(monkeypatch, tmp_path, journal_kind):
    user_root = tmp_path / "user"
    quick_root = user_root / "quick-test"
    quick_root.mkdir(parents=True)
    project = tmp_path / "project"
    project.mkdir()
    sandbox_id = "00000000-0000-0000-0000-000000000001"
    staging = user_root / f"wsb-staging-{sandbox_id}"
    mirror_name = "case-workspace" if journal_kind == "project" else "quick-workspace"
    mirror = staging / mirror_name
    run = mirror / ".fsq/runs/windows/run-id"
    suite = mirror / ".fsq/suites/suite-id"
    run.mkdir(parents=True)
    suite.mkdir(parents=True)
    run_record = {"run_id": "different" if journal_kind == "wrong-run" else "run-id", "platform": "windows"}
    (run / "run.json").write_text(json.dumps(run_record), encoding="utf-8")
    (run / "report.md").write_bytes(b"recoverable Run evidence")
    suite_bytes = b'{"suite_id": "suite-id", "platform": "windows"}'
    (suite / "suite-result.json").write_bytes(suite_bytes)
    (mirror / "guest-only.fsq.yaml").touch()
    journal = staging / ".workspace-publication.json"
    journal.write_text(json.dumps({"mirror": mirror_name, "host": str(project if journal_kind in {"wrong-host", "project"} else quick_root)}), encoding="utf-8")
    monkeypatch.setattr(runner, "_run_wsb_command", lambda *_args, **_kwargs: SimpleNamespace(returncode=0, stdout='{"WindowsSandboxEnvironments": []}'))
    slot = runner._wsb_slot(user_root, Path("wsb.exe"))
    lease = runner.Lease(sandbox_id, staging, (), "0" * 64, 0, None, None, "attached", None)
    slot._write(lease)

    if journal_kind.startswith("wrong-"):
        with pytest.raises(ApplicationError, match="Failed to recover"):
            slot.stop()
        assert journal.is_file()
        assert not (quick_root / ".fsq/runs/windows/run-id").exists()
    else:
        assert slot.stop()["state"] == "stopped"
        assert not staging.exists()
        if journal_kind == "quick-test":
            assert (quick_root / run.relative_to(mirror) / "report.md").read_bytes() == b"recoverable Run evidence"
            assert (quick_root / suite.relative_to(mirror) / "suite-result.json").read_bytes() == suite_bytes
            assert not (quick_root / "guest-only.fsq.yaml").exists()
        else:
            assert not (quick_root / ".fsq/runs").exists()
    assert not list(project.iterdir())
    assert not (user_root / "config.yaml").exists()


@pytest.mark.parametrize(
    ("kind", "cli_wsb", "stop_succeeds", "recorded", "export_failure"),
    [
        ("quick_test_replay", False, True, False, None),
        ("quick_test_replay", True, True, False, "missing_junit"),
        ("quick_test_replay", True, False, False, None),
        ("quick_test_replay", True, True, True, None),
        ("case_test", True, True, False, None),
        ("case_test", True, True, False, "replace_junit"),
    ],
)
def test_disposable_replay_keeps_lease_private_and_publishes_only_after_stop(monkeypatch, tmp_path, kind, cli_wsb, stop_succeeds, recorded, export_failure):
    user_root = tmp_path / "user"
    quick_root = user_root / "quick-test"
    quick_root.mkdir(parents=True)
    lease_file = quick_root / "wsb-sandbox.json"
    if kind == "quick_test_replay":
        lease_file.write_text("invalid lease must not become guest-writable", encoding="utf-8")
    source_dir = quick_root / ".fsq/runs/windows/existing-run" if recorded else quick_root
    source_dir.mkdir(parents=True, exist_ok=True)
    case = source_dir / ("recorded.fsq.yaml" if recorded else "smoke.fsq.yaml")
    source = "schemaVersion: fsq.ai-test/v1\nname: Smoke\nplatform: windows\n"
    case.write_text(source + "onCaseStart: {runCase: child.fsq.yaml}\n---\n- launchApp\n", encoding="utf-8")
    (source_dir / "child.fsq.yaml").write_text(source + "---\n- uiSnapshot\n", encoding="utf-8")
    if recorded:
        (source_dir / "recording.json").write_text("private Run metadata", encoding="utf-8")
    staging_root = tmp_path / "disposable-staging"
    junit = tmp_path / "ci" / "junit.xml"
    markdown = tmp_path / "ci" / "summary.md"
    report_suffix = ".fsq/runs/windows/run-id/report.md"
    status = "failed" if export_failure else "success"
    if export_failure == "replace_junit":
        junit.mkdir(parents=True)
    staging_root.mkdir()
    monkeypatch.setattr(runner, "tempfile", SimpleNamespace(mkdtemp=lambda **_: str(staging_root), NamedTemporaryFile=runner.tempfile.NamedTemporaryFile))
    running = False
    sandbox_id = "00000000-0000-0000-0000-000000000001"

    def start(*args, **kwargs):
        nonlocal running
        running = True
        return sandbox_id

    shares = {}
    monkeypatch.setattr(runner, "_require_wsb_executable", lambda: Path("wsb.exe"))
    monkeypatch.setattr(runner, "slot_lock", contextlib.nullcontext)
    monkeypatch.setattr(runner, "_discover_python_mounts", lambda: (tmp_path, (), None))
    monkeypatch.setattr(runner, "_stage_sandbox_runtime", lambda *args, **kwargs: None)
    monkeypatch.setattr(runner, "_start_sandbox_instance", start)
    monkeypatch.setattr(runner, "_connect_and_background_sandbox_window", lambda *args, **kwargs: None)
    monkeypatch.setattr(runner, "_wait_for_existing_login_session", lambda *args, **kwargs: None)

    def command(_executable, args, **_):
        nonlocal running
        if args[0] == "stop" and stop_succeeds:
            running = False
        environments = [{"Id": sandbox_id}] if running else []
        return SimpleNamespace(returncode=0, stdout=json.dumps({"WindowsSandboxEnvironments": environments}) if args[0] == "list" else "")

    def collect(*, staging_dir, guest_mount_root, host_mount_root, **_):
        inputs = staging_dir / "case_src/000"
        assert (inputs / case.name).is_file()
        assert (inputs / "child.fsq.yaml").is_file()
        if recorded:
            assert not (inputs / "recording.json").exists()
            assert not (shares[guest_mount_root] / ".fsq/runs/windows/existing-run").exists()
        assert not any(lease_file.is_relative_to(host) for host in shares.values())
        suite = shares[guest_mount_root] / ".fsq" / "suites" / "one"
        suite.mkdir(parents=True)
        guest_report = guest_mount_root.replace("\\", "/") + "/" + report_suffix
        suite_result = {
            "suite_id": "one",
            "status": status,
            "suite_result_path": str(host_mount_root / suite.relative_to(shares[guest_mount_root]) / "suite-result.json"),
            "junit_xml_path": r"C:\fsq_sandbox\_suite_junit.xml",
            "markdown_summary_path": r"C:\fsq_sandbox\_suite_summary.md",
            "cases": [{"run_id": "run-id", "status": status, "report_path": guest_report}],
            "warnings": ["original guest warning"],
        }
        (suite / "suite-result.json").write_text(json.dumps(suite_result), encoding="utf-8")
        if export_failure != "missing_junit":
            (staging_dir / "_suite_junit.xml").write_text(f'<testcase report="{guest_report}"/>', encoding="utf-8")
        (staging_dir / "_suite_summary.md").write_text(f"Report: {guest_report}", encoding="utf-8")
        assert not junit.is_file()
        assert not markdown.exists()
        return int(status == "failed"), {"type": "result", "status": status, "result": suite_result}, ""

    monkeypatch.setattr(runner, "_run_wsb_command", command)
    monkeypatch.setattr(runner, "_share_wsb_folder", lambda _, __, host, guest, *, writable: shares.update({guest: host}) if writable else None)
    monkeypatch.setattr(runner, "_stream_and_collect_guest_result", collect)
    monkeypatch.setattr(runner.subprocess, "Popen", lambda *args, **kwargs: SimpleNamespace(poll=lambda: 0, wait=lambda timeout: 0))
    spec = runner.SandboxCommandSpec(kind, tmp_path, "json", True, case_path=case, user_config_root=user_root, cli_wsb=cli_wsb, junit_xml_path=junit, markdown_summary_path=markdown)
    if stop_succeeds:
        outcome = runner.execute_in_windows_sandbox(spec)
        assert outcome.exit_code == int(status == "failed")
        assert outcome.terminal_record["status"] == status
        payload = outcome.terminal_record["result"]
        suite = json.loads(Path(payload["suite_result_path"]).read_text(encoding="utf-8"))
        report_ref = (quick_root / report_suffix).as_posix()
        assert suite["cases"][0]["report_path"] == report_ref
        assert payload["status"] == suite["status"] == status
        assert payload["cases"][0]["status"] == suite["cases"][0]["status"] == status
        assert payload["cases"][0]["run_id"] == "run-id"
        assert suite["warnings"] == payload["warnings"]
        if export_failure:
            assert payload["junit_xml_path"] is None
            assert suite["junit_xml_path"] is None
            assert payload["warnings"][0] == "original guest warning"
            assert payload["warnings"][-1].startswith("quick_test.junit_export_failed:")
            assert not junit.is_file()
        else:
            assert Path(payload["junit_xml_path"]) == junit
            assert report_ref in junit.read_text(encoding="utf-8")
        assert Path(payload["markdown_summary_path"]) == markdown
        assert report_ref in markdown.read_text(encoding="utf-8")
        assert suite["markdown_summary_path"] == str(markdown)
        assert not staging_root.exists()
    else:
        with pytest.raises(ApplicationError, match="still running"):
            runner.execute_in_windows_sandbox(spec)
        assert not (quick_root / ".fsq" / "suites").exists()
        assert (staging_root / "artifacts/.fsq/suites/one/suite-result.json").is_file()
        assert not (staging_root / "user_cfg").exists()
        assert not junit.exists()
        assert not markdown.exists()
    if kind == "quick_test_replay":
        assert lease_file.read_text(encoding="utf-8") == "invalid lease must not become guest-writable"
