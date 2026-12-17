# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import json
import os
import subprocess
import sys
import time
from contextlib import nullcontext
from pathlib import Path
from subprocess import CompletedProcess
from uuid import uuid4

import pytest

from fsq_agent.adapters.cli import _wsb_lease as managed
from fsq_agent.application import ApplicationError, ApplicationErrorCategory, ApplicationErrorCode, QuickTestSandboxMount, QuickTestSandboxSpec

_ID = "00000000-0000-0000-0000-000000000001"
_OTHER_ID = "00000000-0000-0000-0000-000000000002"


class FakeWsb:
    def __init__(self) -> None:
        self.ids = []
        self.calls = []
        self.healthy = True
        self.stop_fails = False
        self.share_fails = False
        self.list_payload = None
        self.next_id = _ID

    def run(self, args, *, timeout, check):
        self.calls.append(tuple(args))
        command = args[0]
        if command == "list":
            payload = self.list_payload if self.list_payload is not None else {"WindowsSandboxEnvironments": [{"Id": wsb_id} for wsb_id in self.ids]}
            return CompletedProcess(args, 0, json.dumps(payload), "")
        if command == "stop":
            if self.stop_fails:
                return CompletedProcess(args, 1, "", "")
            self.ids.remove(args[2])
        if command == "share" and self.share_fails:
            return CompletedProcess(args, 1, "", "")
        if command == "exec":
            assert args[3:5] == ["-r", "ExistingLogin"]
            return CompletedProcess(args, 0, json.dumps({"ExitCode": 0 if self.healthy else 1}), "")
        return CompletedProcess(args, 0, "", "")

    def launch(self, mounts):
        self.calls.append(("launch", *mounts))
        assert not self.ids
        self.ids.append(self.next_id)
        return self.next_id


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    root = tmp_path / "private"
    fake = FakeWsb()
    slot = managed.WsbSlot(root, Path("wsb.exe"), fake.run)
    now = [1000.0]
    watchdogs = []
    monkeypatch.setattr(managed.time, "time", lambda: now[0])
    monkeypatch.setattr(slot, "_spawn_watchdog", watchdogs.append)
    return slot, fake, root / "quick-test" / "wsb-sandbox.json", now, watchdogs


def _start(sandbox, *, mounts=(), setup=None, ttl=60, reset=False, prepare=lambda _: None):
    slot, fake, *_ = sandbox
    return slot.start(mounts=mounts, setup=setup or QuickTestSandboxSpec(), ttl_seconds=ttl, reset=reset, launch=fake.launch, prepare=prepare)


def _mount(path, guest=r"C:\fsq_app", *, readonly=True):
    return QuickTestSandboxMount(host=path, guest=guest, readonly=readonly)


def test_provisional_ownership_written_before_prepare_and_reuse_renews(sandbox, tmp_path):
    slot, fake, state, now, watchdogs = sandbox
    setup = QuickTestSandboxSpec(setup=["echo private-setup-data", "echo second"], setup_timeout_seconds=31)
    app = tmp_path / "app"
    app.mkdir()
    mount = _mount(app)

    def prepare(lease):
        raw = state.read_text(encoding="utf-8")
        assert json.loads(raw)["wsb_id"] == _ID
        assert "private-setup-data" not in raw
        assert lease.phase == "provisioning"
        assert lease.staging_dir.parent == state.parent.parent
        assert lease.staging_dir.is_dir()
        assert len(watchdogs) == 1

    assert _start(sandbox, mounts=[mount], setup=setup, prepare=prepare)["state"] == "running"
    assert ("launch", mount) in fake.calls
    first = state.read_text(encoding="utf-8")
    now[0] += 5
    assert _start(sandbox, mounts=[mount], setup=setup, prepare=lambda _: pytest.fail("reused setup was run"))["health"] is True
    assert len(watchdogs) == 1
    assert json.loads(first)["expires_at"] + 5 == json.loads(state.read_text(encoding="utf-8"))["expires_at"]
    assert json.loads(json.dumps(slot.status()))["mounts"] == [mount.model_dump(mode="json")]


def test_lease_is_atomically_staged_outside_quick_test_root(sandbox, monkeypatch):
    _, _, state, _, _ = sandbox
    replace_path = Path.replace
    replacements = []

    def observe_replace(source, target):
        assert target == state
        assert source.parent == state.parent.parent
        assert not list(state.parent.glob("*.tmp"))
        record = json.loads(source.read_text(encoding="utf-8"))
        replacements.append(record["phase"])
        return replace_path(source, target)

    monkeypatch.setattr(Path, "replace", observe_replace)
    _start(sandbox)
    assert replacements == ["provisioning", "ready"]
    assert not list(state.parent.parent.glob("*.tmp"))


def test_lease_replace_rejects_redirected_state_directory(sandbox, tmp_path, monkeypatch):
    slot, _, state, _, _ = sandbox
    _start(sandbox)
    outside = tmp_path / "outside"
    outside.mkdir()
    probe = tmp_path / "probe"
    try:
        probe.symlink_to(outside, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"Windows directory symlinks are unavailable: {exc}")
    lease = slot.reconcile().lease
    assert lease is not None
    fsync = managed.os.fsync

    def redirect_after_flush(fd):
        fsync(fd)
        state.parent.rename(state.parent.with_name("saved-quick-test"))
        probe.rename(state.parent)

    monkeypatch.setattr(managed.os, "fsync", redirect_after_flush)
    with pytest.raises(ApplicationError, match="Failed to update"):
        slot._write(lease)
    assert not list(outside.iterdir())
    assert not list(state.parent.parent.glob("*.tmp"))


@pytest.mark.parametrize("change", ["order", "timeout", "reset"])
def test_setup_fingerprint_and_reset_rebuild_only_verified_instance(sandbox, change):
    slot, fake, _, _, watchdogs = sandbox
    old = QuickTestSandboxSpec(setup=["echo first", "echo second"], setup_timeout_seconds=31)
    _start(sandbox, setup=old)
    first_lease = slot.reconcile().lease
    assert first_lease is not None
    if change == "order":
        new = QuickTestSandboxSpec(setup=list(reversed(old.setup)), setup_timeout_seconds=31)
    elif change == "timeout":
        new = QuickTestSandboxSpec(setup=old.setup, setup_timeout_seconds=32)
    else:
        new = old
    fake.next_id = _OTHER_ID
    assert _start(sandbox, setup=new, reset=change == "reset")["wsb_id"] == _OTHER_ID
    assert ("stop", "--id", _ID, "--raw") in fake.calls
    assert not first_lease.staging_dir.exists()
    assert len(watchdogs) == 2


def test_prepare_failure_clears_managed_vm_and_staging(sandbox):
    slot, fake, state, _, _ = sandbox
    staging = []

    def broken(lease):
        staging.append(lease.staging_dir)
        raise ValueError("setup failed")

    with pytest.raises(ValueError, match="setup failed"):
        _start(sandbox, prepare=broken)
    assert not state.exists()
    assert not staging[0].exists()
    assert not fake.ids
    assert slot.status()["state"] == "stopped"


def test_mounts_append_idempotently_and_reject_active_conflicts(sandbox, tmp_path):
    slot, fake, state, now, _ = sandbox
    target = tmp_path / "app"
    extra = tmp_path / "extra"
    other = tmp_path / "other"
    for directory in (target, extra, other):
        directory.mkdir()
    original = _mount(target)
    _start(sandbox, mounts=[original])
    added = _mount(extra, r"C:\data", readonly=False)
    now[0] += 5
    assert slot.mount(added)["ttl_remaining_seconds"] == 60
    now[0] += 5
    assert slot.mount(_mount(extra, r"c:\DATA", readonly=False))["ttl_remaining_seconds"] == 60
    assert [call for call in fake.calls if call[0] == "share"] == [("share", "--id", _ID, "-f", str(extra), "-s", r"C:\data", "--allow-write", "--raw")]
    before = state.read_bytes()
    now[0] += 5
    for rejected in (_mount(other, r"C:\data\child"), _mount(extra, r"C:\data"), _mount(other, r"C:\fsq_app")):
        with pytest.raises(ApplicationError, match="conflict") as caught:
            slot.mount(rejected)
        assert caught.value.category == ApplicationErrorCategory.UNAVAILABLE
        assert "--reset" in caught.value.action
    assert state.read_bytes() == before
    assert slot.status()["mounts"] == [original.model_dump(mode="json"), added.model_dump(mode="json")]


@pytest.mark.parametrize("guest", [r"C:\fsq_sandbox\nested", r"C:\fsq_USER_cfg", r"C:\fsq_pybase", r"C:\fsq_site_2", r"C:\fsq_pkg", r"C:\Users", "C:\\fsq_pkg.", r"C:\FSQ_P~1"])
def test_reserved_guest_and_aliases_rejected_before_launch(sandbox, tmp_path, guest):
    host = tmp_path / "input"
    host.mkdir()
    with pytest.raises(ApplicationError) as caught:
        _start(sandbox, mounts=[_mount(host, guest)])
    assert caught.value.category == ApplicationErrorCategory.REQUEST_VALIDATION
    assert not sandbox[1].ids


def test_user_mounts_cannot_reach_private_config_root(sandbox, tmp_path):
    private_root = sandbox[2].parent.parent
    nested = private_root / "auth"
    nested.mkdir(parents=True)
    for source in (tmp_path, private_root, nested):
        with pytest.raises(ApplicationError, match="private"):
            _start(sandbox, mounts=[_mount(source)])
    assert not sandbox[1].ids


def test_unmanaged_and_invalid_ownership_never_authorize_mutations(sandbox, tmp_path):
    slot, fake, state, _, _ = sandbox
    fake.ids.append(_OTHER_ID)
    assert slot.reconcile().state == "unmanaged_wsb_running"
    assert slot.stop()["state"] == "unmanaged_wsb_running"
    with pytest.raises(ApplicationError):
        _start(sandbox, reset=True)
    with pytest.raises(ApplicationError):
        slot.acquire(mounts=(), setup=None)
    assert not state.exists()
    state.parent.mkdir(parents=True)
    outside = tmp_path / "do-not-remove"
    outside.mkdir()
    state.write_text(json.dumps({"wsb_id": _OTHER_ID, "staging_dir": str(outside)}), encoding="utf-8")
    assert slot.status()["state"] == "stale"
    with pytest.raises(ApplicationError):
        slot.stop()
    assert outside.exists()
    assert fake.ids == [_OTHER_ID]
    assert not any(call[0] in {"stop", "share", "exec", "launch"} for call in fake.calls)


def test_valid_looking_ownership_with_foreign_staging_cannot_stop(sandbox, tmp_path):
    slot, fake, state, _, _ = sandbox
    _start(sandbox)
    payload = json.loads(state.read_text(encoding="utf-8"))
    victim = tmp_path / "victim"
    victim.mkdir()
    payload["staging_dir"] = str(victim)
    state.write_text(json.dumps(payload), encoding="utf-8")
    assert slot.reconcile().state == "stale"
    with pytest.raises(ApplicationError):
        slot.stop()
    assert victim.is_dir()
    assert fake.ids == [_ID]


def test_stop_rejects_staging_directory_alias(sandbox, tmp_path):
    slot, fake, state, _, _ = sandbox
    _start(sandbox)
    staging = Path(json.loads(state.read_text(encoding="utf-8"))["staging_dir"])
    outside = tmp_path / "outside"
    staging.rename(outside)
    try:
        staging.symlink_to(outside, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"Windows directory symlinks are unavailable: {exc}")
    assert slot.reconcile().state == "stale"
    with pytest.raises(ApplicationError):
        slot.stop()
    assert outside.is_dir()
    assert fake.ids == [_ID]


def test_live_listing_shape_is_required_and_fails_closed(sandbox):
    slot, fake, state, _, _ = sandbox
    for bad in ({}, {"WindowsSandboxEnvironments": None}, {"WindowsSandboxEnvironments": [{"Id": "not-a-uuid"}]}):
        fake.list_payload = bad
        with pytest.raises(ApplicationError, match="environment list"):
            _start(sandbox)
        with pytest.raises(ApplicationError, match="environment list"):
            slot.stop()
    assert not state.exists()
    assert not any(call[0] == "launch" for call in fake.calls)


def test_dead_lease_cleanup_does_not_stop_replacement(sandbox):
    slot, fake, state, _, _ = sandbox
    _start(sandbox)
    lease = slot.reconcile().lease
    assert lease is not None
    fake.ids[:] = [_OTHER_ID]
    assert slot.reconcile().state == "unmanaged_wsb_running"
    assert not state.exists()
    assert not lease.staging_dir.exists()
    assert not any(call[0] == "stop" for call in fake.calls)


def test_status_existing_login_and_stop_failure_retain_ownership(sandbox):
    slot, fake, state, _, _ = sandbox
    _start(sandbox)
    fake.healthy = False
    assert slot.status()["state"] == "stale"
    assert slot.status()["health"] is False
    with pytest.raises(ApplicationError, match="ExistingLogin"):
        slot.acquire(mounts=(), setup=None)
    fake.stop_fails = True
    before = state.read_bytes()
    with pytest.raises(ApplicationError, match="stop"):
        slot.stop()
    assert state.read_bytes() == before
    fake.stop_fails = False
    assert slot.stop()["state"] == "stopped"
    assert slot.stop()["state"] == "stopped"
    assert not state.exists()


def test_attached_finish_renews_and_abandoned_attachment_quarantines(sandbox):
    slot, fake, state, now, _ = sandbox
    assert slot.acquire(mounts=(), setup=None) is None
    _start(sandbox)
    with pytest.raises(ApplicationError, match="setup"):
        slot.acquire(mounts=(), setup=QuickTestSandboxSpec(setup=["echo conflict"]))
    lease = slot.acquire(mounts=(), setup=None)
    assert lease is not None
    now[0] += 100
    slot.finish(lease, last_run_id="first-run", healthy=True)
    assert slot.status()["state"] == "running"
    assert slot.status()["last_run_id"] == "first-run"
    assert slot.status()["ttl_remaining_seconds"] == 60
    assert slot.acquire(mounts=(), setup=None) is not None
    assert slot.reconcile().state == "stopped"
    assert not state.exists()
    assert not fake.ids


def test_unhealthy_finish_stops_only_current_owned_attachment(sandbox):
    slot, fake, state, _, _ = sandbox
    _start(sandbox)
    first = slot.acquire(mounts=(), setup=None)
    assert first is not None
    slot.finish(first, last_run_id=None, healthy=False)
    assert not state.exists()
    assert not fake.ids
    fake.next_id = _OTHER_ID
    _start(sandbox)
    slot.finish(first, last_run_id=None, healthy=False)
    assert slot.status()["wsb_id"] == _OTHER_ID


def test_failed_share_cannot_leave_untracked_mapping_or_renew(sandbox, tmp_path):
    slot, fake, state, now, _ = sandbox
    target = tmp_path / "app"
    target.mkdir()
    _start(sandbox)
    before = json.loads(state.read_bytes())
    now[0] += 5
    fake.share_fails = True
    fake.stop_fails = True
    with pytest.raises(ApplicationError, match="share"):
        slot.mount(_mount(target))
    assert json.loads(state.read_bytes())["expires_at"] == before["expires_at"]
    assert slot.status()["state"] == "stale"
    assert fake.ids == [_ID]


def test_watchdog_follows_renewal_and_same_identity_only(sandbox, monkeypatch):
    slot, fake, state, now, watchdogs = sandbox
    _start(sandbox, ttl=0)
    assert watchdogs == []
    assert slot.status()["ttl_remaining_seconds"] is None
    _start(sandbox, ttl=30)
    (watcher,) = watchdogs
    _start(sandbox, ttl=0)
    _start(sandbox, ttl=30)
    _, current = watchdogs
    assert current.watchdog_token != watcher.watchdog_token
    assert slot._watchdog_step(watcher.wsb_id, watcher.watchdog_token) is None
    now[0] += 29
    _start(sandbox, ttl=30)
    now[0] += 2
    assert slot._watchdog_step(current.wsb_id, current.watchdog_token) > 0
    assert fake.ids == [_ID]
    waits = []

    class Lock:
        def __enter__(self):
            waits.append("locked")

        def __exit__(self, *_):
            waits.append("released")

    monkeypatch.setattr(managed, "slot_lock", Lock)
    now[0] += 30
    managed._run_watchdog(slot, current.wsb_id, current.watchdog_token)
    assert waits == ["locked", "released"]
    assert not state.exists()
    assert not current.staging_dir.exists()
    assert fake.ids == []
    assert len(watchdogs) == 2


def test_disposable_fallback_validates_mounts_even_without_a_lease(sandbox, tmp_path):
    slot, fake, state, _, _ = sandbox
    with pytest.raises(ApplicationError, match="private"):
        slot.acquire(mounts=[_mount(tmp_path, readonly=False)], setup=None)
    assert not state.exists()
    assert fake.calls == []


def test_expiry_never_stops_a_replacement_instance(sandbox):
    slot, fake, state, now, watchdogs = sandbox
    _start(sandbox)
    (watcher,) = watchdogs
    fake.ids[:] = [_OTHER_ID]
    now[0] += 61
    assert slot._watchdog_step(watcher.wsb_id, watcher.watchdog_token) is None
    assert fake.ids == [_OTHER_ID]
    assert not state.exists()
    assert not watcher.staging_dir.exists()
    assert not any(call[0] == "stop" for call in fake.calls)


@pytest.mark.parametrize("cleanup", ["watchdog", "reconcile", "stop"])
def test_teardown_recovers_after_verified_stop_and_does_not_repeat_after_delete_failure(sandbox, monkeypatch, cleanup):
    slot, fake, state, now, watchdogs = sandbox
    _start(sandbox)
    (watcher,) = watchdogs
    recovered = []

    def recover(lease):
        assert not fake.ids
        assert lease.staging_dir.is_dir()
        assert state.is_file()
        recovered.append(lease)

    monkeypatch.setattr(slot, "_recover", recover)
    remove = managed.shutil.rmtree
    attempts = 0

    def fail_first_delete(path):
        nonlocal attempts
        assert recovered
        attempts += 1
        if attempts == 1:
            raise OSError("test staging delete failed")
        remove(path)

    monkeypatch.setattr(managed.shutil, "rmtree", fail_first_delete)
    if cleanup == "watchdog":
        now[0] += 61
        assert slot._watchdog_step(watcher.wsb_id, watcher.watchdog_token) is not None
    elif cleanup == "reconcile":
        fake.ids.clear()
        assert slot.reconcile().state == "stale"
    else:
        with pytest.raises(ApplicationError, match="staging"):
            slot.stop()
    assert state.is_file()
    assert slot.reconcile().state == "stopped"
    assert len(recovered) == 1
    assert not state.exists()


def test_recovery_is_deferred_until_stop_is_confirmed_and_retried_on_failure(sandbox, monkeypatch):
    slot, fake, state, _, _ = sandbox
    _start(sandbox)
    recovered = []

    def recover(lease):
        assert not fake.ids
        assert lease.staging_dir.is_dir()
        recovered.append(lease)
        if len(recovered) == 1:
            raise OSError("test recovery failure")

    monkeypatch.setattr(slot, "_recover", recover)
    fake.stop_fails = True
    with pytest.raises(ApplicationError, match="Failed to stop"):
        slot.stop()
    assert not recovered
    fake.stop_fails = False
    with pytest.raises(ApplicationError, match="recover"):
        slot.stop()
    assert state.is_file()
    assert slot.status()["state"] == "stopped"
    assert len(recovered) == 2
    assert not state.exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows named mutex")
def test_slot_mutex_excludes_an_independent_windows_process(monkeypatch):
    mutex = rf"Local\FSQ.test.{uuid4()}"
    monkeypatch.setattr(managed, "_MUTEX_NAME", mutex)
    code = (
        "import sys\n"
        "from fsq_agent.adapters.cli import _wsb_lease as managed\n"
        "managed._MUTEX_NAME = sys.argv[1]\n"
        "sys.stdin.readline()\n"
        "print('waiting', flush=True)\n"
        "with managed.slot_lock():\n"
        "    print('acquired', flush=True)\n"
    )
    with subprocess.Popen(  # noqa: S603
        [sys.executable, "-c", code, mutex], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    ) as child:
        assert child.stdin is not None
        assert child.stdout is not None
        with managed.slot_lock():
            child.stdin.write("go\n")
            child.stdin.flush()
            assert child.stdout.readline().strip() == "waiting"
            with pytest.raises(subprocess.TimeoutExpired):
                child.wait(timeout=0.3)
        assert child.wait(timeout=5) == 0
        assert child.stdout.readline().strip() == "acquired"


def test_attach_does_not_compare_setup_when_only_mounts_or_backend_were_supplied(sandbox, tmp_path):
    slot, _, _, _, _ = sandbox
    app = tmp_path / "app"
    app.mkdir()
    _start(sandbox, setup=QuickTestSandboxSpec(setup=["echo configured"]))
    with pytest.raises(ApplicationError, match="setup"):
        slot.acquire(mounts=(), setup=QuickTestSandboxSpec(setup=[]))
    with pytest.raises(ApplicationError, match="setup"):
        slot.acquire(mounts=(), setup=QuickTestSandboxSpec(setup_timeout_seconds=120))
    requested = QuickTestSandboxSpec(backend="wsb", mounts=[_mount(app)])
    lease = slot.acquire(mounts=requested.mounts, setup=requested)
    assert lease is not None
    assert lease.mounts == tuple(requested.mounts)
    slot.finish(lease, last_run_id=None, healthy=True)


def test_implicit_app_mount_reuses_an_existing_readonly_parent(sandbox, tmp_path):
    slot, fake, _, _, _ = sandbox
    app = tmp_path / "build"
    output = app / "output"
    output.mkdir(parents=True)
    original = _mount(app, guest=r"C:\product")
    _start(sandbox, mounts=(original,))
    request = _mount(output, guest=r"C:\fsq_app")
    lease = slot.acquire(mounts=(request,), setup=None, prefer_existing_app_mount=True)
    assert lease is not None
    assert lease.mounts == (original,)
    assert not any(command[0] == "share" for command in fake.calls)
    slot.finish(lease, last_run_id=None, healthy=True)


def test_start_closes_newly_launched_vm_if_fresh_staging_cannot_be_created(sandbox):
    _, fake, state, _, _ = sandbox
    outside = state.parent.parent / f"wsb-staging-{_ID}"
    outside.mkdir(parents=True)
    keep = outside / "keep"
    keep.write_text("not ours", encoding="utf-8")
    with pytest.raises(ApplicationError, match="staging"):
        _start(sandbox, prepare=lambda _: pytest.fail("unverified staging was prepared"))
    assert not fake.ids
    assert not state.exists()
    assert keep.read_text(encoding="utf-8") == "not ours"


@pytest.mark.parametrize("other_instance", [False, True])
def test_start_rolls_back_record_failure_only_with_unambiguous_launch_identity(sandbox, monkeypatch, other_instance):
    slot, fake, state, _, _ = sandbox

    def fail_write(_):
        if other_instance:
            fake.ids.append(_OTHER_ID)
        raise ApplicationError(code=ApplicationErrorCode.ENVIRONMENT_UNAVAILABLE, category=ApplicationErrorCategory.UNAVAILABLE, message="test write failed")

    monkeypatch.setattr(slot, "_write", fail_write)
    with pytest.raises(ApplicationError, match="test write failed"):
        _start(sandbox, prepare=lambda _: pytest.fail("invalid ownership was prepared"))
    assert not state.exists()
    assert fake.ids == ([_ID, _OTHER_ID] if other_instance else [])
    assert (state.parent.parent / f"wsb-staging-{_ID}").exists() is other_instance


def test_unverifiable_native_start_never_adopts_an_id_from_list(sandbox):
    slot, fake, state, _, _ = sandbox

    def unreadable_start(_):
        fake.ids.append(_OTHER_ID)
        return "missing-native-id"

    with pytest.raises(ApplicationError, match="verifiable environment ID"):
        slot.start(mounts=(), setup=QuickTestSandboxSpec(), ttl_seconds=0, reset=False, launch=unreadable_start, prepare=lambda _: pytest.fail("unverified VM"))
    assert fake.ids == [_OTHER_ID]
    assert fake.calls == [("list", "--raw")]
    assert not state.exists()


def test_start_broker_transports_structured_application_errors(sandbox, monkeypatch):
    _, _, state, _, _ = sandbox
    expected = ApplicationError(
        code=ApplicationErrorCode.CONFIGURATION_INVALID,
        category=ApplicationErrorCategory.REQUEST_VALIDATION,
        message="invalid start",
        action="repair the request",
        details={"stage": "start"},
    )

    class Broker:
        returncode = 0

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def communicate(self, request, *, timeout):
            assert timeout > 0
            assert json.loads(request)["setup"]["setup"] == ["echo not in argv"]
            return json.dumps(expected.to_record()).encode(), None

    def spawn(entry, args, *, stdin, stdout, cancel_handle):
        assert entry == "_provision_main"
        assert args == [str(state.parent.parent), "wsb.exe", "42"]
        assert cancel_handle == 42
        assert stdin == stdout == subprocess.PIPE
        return Broker()

    monkeypatch.setattr(managed, "_provision_cancel_event", lambda: nullcontext((42, lambda: pytest.fail("unexpected cancellation"))))
    monkeypatch.setattr(managed, "_spawn_detached", spawn)
    with pytest.raises(ApplicationError, match="invalid start") as caught:
        managed.start_managed_slot(state.parent.parent, Path("wsb.exe"), mounts=(), setup=QuickTestSandboxSpec(setup=["echo not in argv"]), ttl_seconds=0, reset=False)
    actual = caught.value
    assert (actual.code, actual.category, actual.action, actual.details) == (expected.code, expected.category, expected.action, expected.details)


def _start_instrumented_foreground(root, mutex, ttl, *, interrupt_queued=False):
    broker_preamble = """
import sys, time
from pathlib import Path
from subprocess import CompletedProcess
from fsq_agent.adapters.cli import _windows_sandbox as runner, _wsb_lease as managed
root = Path(sys.argv[1])
identity = "00000000-0000-0000-0000-000000000001"

def launch(executable, mounts):
    (root / "native-launch").touch()
    deadline = time.monotonic() + 15
    while not (root / "return-native-id").exists():
        if time.monotonic() >= deadline:
            raise RuntimeError("test controller abandoned native launch")
        time.sleep(0.01)
    return identity

def run(args, **kwargs):
    if args[0] == "list":
        environments = f'{{"Id": "{identity}"}}' if (root / "native-launch").exists() else ""
        return CompletedProcess(args, 0, '{"WindowsSandboxEnvironments": [' + environments + ']}', "")
    assert args[0] == "exec"
    return CompletedProcess(args, 0, '{"ExitCode": 0}', "")

def make_slot(user_root, executable):
    slot = managed.WsbSlot(user_root, executable, run)
    slot._spawn_watchdog = lambda lease: (root / "watchdog").write_text(lease.watchdog_token)
    return slot

def prepare(executable, setup, lease):
    assert setup.setup == ["echo private-setup-data"]
    assert lease.phase == "provisioning"
    (root / "prepared").touch()

runner._wsb_slot = make_slot
runner._launch_with_mounts = launch
runner._prepare_warm_sandbox = prepare
"""
    if interrupt_queued:
        broker_preamble += """
from contextlib import contextmanager
native_lock = managed.slot_lock

@contextmanager
def mark_waiting(**kwargs):
    (root / "broker-queued").touch()
    with native_lock(**kwargs):
        yield

managed.slot_lock = mark_waiting
"""
    foreground = f"""
import _thread, subprocess, sys, threading, time
from pathlib import Path
from fsq_agent.adapters.cli import _wsb_lease as managed
from fsq_agent.application import QuickTestSandboxSpec
native_popen = subprocess.Popen

def instrument_child(args, **kwargs):
    assert all("private-setup-data" not in arg for arg in args)
    code = args.index("-c") + 1
    args[code] = {broker_preamble!r} + "managed._MUTEX_NAME = " + repr(sys.argv[2]) + "\\n" + args[code] + "\\n(root / 'broker-finished').touch()"
    return native_popen(args, **kwargs)

managed.subprocess.Popen = instrument_child
root = Path(sys.argv[1])

def interrupt_when_queued():
    while not (root / "broker-queued").exists():
        time.sleep(0.01)
    _thread.interrupt_main()

if {interrupt_queued!r}:
    threading.Thread(target=interrupt_when_queued, daemon=True).start()
try:
    managed.start_managed_slot(
        root, Path("wsb.exe"), mounts=(), setup=QuickTestSandboxSpec(setup=["echo private-setup-data"]),
        ttl_seconds={ttl}, reset=False,
    )
except KeyboardInterrupt:
    raise SystemExit(130) from None
"""
    return subprocess.Popen(  # noqa: S603
        [sys.executable, "-c", foreground, str(root), mutex], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )


@pytest.mark.skipif(os.name != "nt", reason="Windows detached process and named mutex")
def test_detached_broker_cancels_an_explicitly_interrupted_start_before_slot_opens(tmp_path, monkeypatch):
    root = tmp_path / "private"
    root.mkdir()
    (root / "return-native-id").touch()
    mutex = rf"Local\FSQ.test.{uuid4()}"
    monkeypatch.setattr(managed, "_MUTEX_NAME", mutex)
    with managed.slot_lock():
        parent = _start_instrumented_foreground(root, mutex, 0, interrupt_queued=True)
        try:
            assert parent.wait(timeout=15) == 130
        finally:
            if parent.poll() is None:
                parent.kill()
                parent.wait(timeout=5)
        assert (root / "broker-queued").exists()
        deadline = time.monotonic() + 5
        while not (root / "broker-finished").exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert (root / "broker-finished").exists(), "The broker did not cancel while the slot was still held"
    assert not (root / "native-launch").exists()
    assert not (root / "quick-test" / "wsb-sandbox.json").exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows detached process and named mutex")
@pytest.mark.parametrize("ttl", [0, 60])
def test_detached_broker_finishes_native_launch_after_foreground_process_dies(tmp_path, ttl):
    root = tmp_path / "private"
    state = root / "quick-test" / "wsb-sandbox.json"
    # The native launch has completed inside the broker except for reporting its ID.
    # Terminating the foreground CLI closes both IPC pipes but must not kill provisioning.
    parent = _start_instrumented_foreground(root, rf"Local\FSQ.test.{uuid4()}", ttl)
    try:
        deadline = time.monotonic() + 15
        while not (root / "native-launch").exists() and parent.poll() is None and time.monotonic() < deadline:
            time.sleep(0.01)
        assert (root / "native-launch").exists()
        assert not state.exists()
    finally:
        parent.kill()
        parent.wait(timeout=5)
        if root.exists():
            (root / "return-native-id").touch()

    deadline = time.monotonic() + 15
    while not (root / "broker-finished").exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert (root / "broker-finished").exists(), "The detached broker did not complete managed startup"
    record = json.loads(state.read_text(encoding="utf-8"))
    assert record["phase"] == "ready"
    assert record["wsb_id"] == _ID
    assert record["ttl_seconds"] == ttl
    assert (record["expires_at"] is None) is (ttl == 0)
    assert (root / "prepared").exists()
    assert (root / "watchdog").exists() is bool(ttl)
    assert "private-setup-data" not in json.dumps(record)
