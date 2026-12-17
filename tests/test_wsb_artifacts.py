# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from fsq_agent.adapters.cli import _wsb_artifacts as artifacts
from fsq_agent.adapters.cli._windows_sandbox import _copy_run_artifact


def _link(path: Path, target: Path) -> None:
    try:
        path.symlink_to(target, target_is_directory=target.is_dir())
    except OSError as exc:
        if os.name != "nt" or exc.winerror != 1314:
            raise
        pytest.skip("Creating symlinks requires Developer Mode or elevated privileges")


def _case(path: Path, *hooks: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    metadata = {"schemaVersion": "fsq.ai-test/v1", "platform": "windows", "name": path.stem, "onCaseStart": [{"runCase": hook} for hook in hooks]}
    path.write_text(yaml.safe_dump(metadata), encoding="utf-8")
    return path


def test_disposable_replay_keeps_relative_case_paths_and_only_their_dependencies(tmp_path):
    host = tmp_path / "host"
    mirror = tmp_path / "mirror"
    selected = _case(host / "input/selected.fsq.yaml", "sibling.codex.yaml", "../unrelated.fsq.yaml", "notes.yaml")
    sibling = _case(host / "input/sibling.codex.yaml", r"nested\child.fsq.yaml")
    child = _case(host / "input/nested/child.fsq.yaml", "sibling.codex.yaml", ".fsq/private.fsq.yaml")
    second = _case(host / "other/selected.fsq.yaml")
    for relative in ("unrelated.fsq.yaml", "input/unrelated.fsq.yaml", "input/notes.yaml", "input/.fsq/private.fsq.yaml", "input/.git/private.fsq.yaml"):
        _case(host / relative)
    lease_state = host / "wsb-sandbox.json"
    lease_state.write_bytes(b"host lease state")

    artifacts.stage_case_tree(selected, mirror / "000")
    artifacts.stage_case_tree(second, mirror / "001")

    expected = {Path("000") / source.relative_to(selected.parent): source.read_bytes() for source in (selected, sibling, child)}
    expected[Path("001") / second.name] = second.read_bytes()
    assert {path.relative_to(mirror): path.read_bytes() for path in mirror.rglob("*") if path.is_file()} == expected
    assert lease_state.read_bytes() == b"host lease state"


def test_disposable_replay_stages_selected_run_candidate_outside_harvest_roots(tmp_path):
    host = tmp_path / "host"
    mirror = tmp_path / "mirror"
    run_inputs = tmp_path / "run-inputs"
    relative = Path(".fsq/runs/windows/existing-run")
    selected = _case(host / relative / "recorded.fsq.yaml", "dependency.fsq.yaml")
    dependency = _case(host / relative / "dependency.fsq.yaml")
    _case(host / relative / "unrelated.fsq.yaml")
    (host / relative / "recording.json").write_text("private metadata", encoding="utf-8")

    artifacts.stage_case_tree(selected, run_inputs)

    assert {path.relative_to(run_inputs) for path in run_inputs.rglob("*") if path.is_file()} == {Path(source.name) for source in (selected, dependency)}
    assert not (mirror / ".fsq/runs").exists()


def test_disposable_replay_rejects_redirected_relative_case_dependency(tmp_path):
    host = tmp_path / "host"
    selected = _case(host / "selected.fsq.yaml", "child.fsq.yaml")
    outside = _case(tmp_path / "child.fsq.yaml")
    _link(host / "child.fsq.yaml", outside)

    mirror = tmp_path / "mirror"
    with pytest.raises(OSError, match="Redirected"):
        artifacts.stage_case_tree(selected, mirror)
    assert not (mirror / "child.fsq.yaml").exists()


def test_failed_publication_retains_run_and_descriptor_for_recovery(tmp_path):
    lease = tmp_path / "lease"
    mirror = lease / "mirror"
    host = tmp_path / "host"
    run = Path(".fsq/runs/windows/run-id")
    mirror.mkdir(parents=True)
    artifacts.record_artifacts(lease, mirror, host)
    (mirror / run).mkdir(parents=True)
    (mirror / run / "evidence").write_bytes(b"evidence")
    (host / run).mkdir(parents=True)
    with pytest.raises(FileExistsError, match="artifact identity"):
        artifacts.harvest_artifacts(lease)
    assert (mirror / run / "evidence").read_bytes() == b"evidence"
    (host / run).rmdir()
    artifacts.harvest_artifacts(lease)
    artifacts.harvest_artifacts(lease)
    assert (host / run / "evidence").read_bytes() == b"evidence"


@pytest.fixture
def pending_run_artifact(tmp_path):
    lease = tmp_path / "lease"
    mirror = lease / "mirror"
    journal = lease / ".artifact-publication.json"
    host = tmp_path / "host"
    evidence = Path(".fsq/runs/windows/run-id/evidence")
    mirror.mkdir(parents=True)
    artifacts.record_artifacts(lease, mirror, host)
    (mirror / evidence).parent.mkdir(parents=True)
    (mirror / evidence).write_bytes(b"evidence")
    return lease, mirror, journal, host, evidence


@pytest.mark.parametrize("operation", ["rename", "cleanup"])
@pytest.mark.parametrize("platform, winerror, retry", [("win32", 5, True), ("win32", 32, True), ("win32", 33, True), ("win32", 65, False), ("win32", None, False), ("linux", 5, False)])
def test_harvest_only_retries_transient_windows_install_errors(pending_run_artifact, monkeypatch, operation, platform, winerror, retry):
    lease, mirror, journal, host, evidence = pending_run_artifact
    error = PermissionError(13, "private exception", str(host / evidence))
    error.winerror = winerror
    original_rename, original_rmtree = Path.rename, artifacts.shutil.rmtree
    sleeps = []

    def fail_before_retry():
        assert journal.is_file()
        if not sleeps:
            raise error

    def rename(path, target):
        if target == (host / evidence).parent:
            fail_before_retry()
        return original_rename(path, target)

    def rmtree(path, *args, **kwargs):
        if Path(path).parent == host / ".fsq/runs/windows":
            fail_before_retry()
        return original_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(artifacts, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setattr(artifacts, "time", SimpleNamespace(monotonic=lambda: sum(sleeps), sleep=sleeps.append))
    if operation == "rename":
        monkeypatch.setattr(Path, "rename", rename)
    else:
        monkeypatch.setattr(artifacts.shutil, "rmtree", rmtree)

    if retry:
        artifacts.harvest_artifacts(lease)
        assert sleeps == [0.25]
        assert (host / evidence).read_bytes() == b"evidence"
        assert not list((host / ".fsq/runs/windows").glob(".wsb-publication-*"))
        assert not journal.exists()
        assert not list(mirror.iterdir())
    else:
        with pytest.raises(PermissionError) as failure:
            artifacts.harvest_artifacts(lease)
        assert failure.value is error
        assert not sleeps
        assert journal.is_file()
        assert (mirror / evidence).read_bytes() == b"evidence"
        assert (host / evidence).is_file() == (operation == "cleanup")


def test_harvest_does_not_accept_inaccessible_publication_as_removed(pending_run_artifact, monkeypatch):
    lease, mirror, journal, host, evidence = pending_run_artifact
    original_rmtree, original_exists = artifacts.shutil.rmtree, os.path.exists
    blocked = None
    sleeps = []
    error = PermissionError(13, "private cleanup failure")
    error.winerror = 5

    def rmtree(path, *args, **kwargs):
        nonlocal blocked
        if Path(path).parent == host / ".fsq/runs/windows":
            assert journal.is_file()
            blocked = os.fspath(path)
            raise error
        return original_rmtree(path, *args, **kwargs)

    def exists(path):
        # TemporaryDirectory's retry probe can report false for an inaccessible directory.
        return False if path == blocked else original_exists(path)

    monkeypatch.setattr(artifacts.shutil, "rmtree", rmtree)
    monkeypatch.setattr(os.path, "exists", exists)
    monkeypatch.setattr(artifacts, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(artifacts, "time", SimpleNamespace(monotonic=lambda: sum(sleeps), sleep=sleeps.append))

    with pytest.raises(PermissionError) as failure:
        artifacts.harvest_artifacts(lease)
    assert failure.value is error
    assert sleeps == [0.25] * 8
    assert journal.is_file()
    assert (mirror / evidence).read_bytes() == (host / evidence).read_bytes() == b"evidence"


@pytest.mark.parametrize("appears_during", ["rename", "sleep"])
@pytest.mark.parametrize("existing_bytes", [b"evidence", b"different bytes", pytest.param(None, id="redirected")])
def test_harvest_rechecks_target_before_retrying_rename(pending_run_artifact, tmp_path, monkeypatch, appears_during, existing_bytes):
    lease, mirror, journal, host, evidence = pending_run_artifact
    target_dir = (host / evidence).parent
    outside = tmp_path / "outside"
    if existing_bytes is None:
        outside.mkdir()
        (outside / evidence.name).write_bytes(b"outside evidence")
    original_rename = Path.rename
    sleeps = []

    def create_target():
        if existing_bytes is None:
            _link(target_dir, outside)
        else:
            target_dir.mkdir()
            (host / evidence).write_bytes(existing_bytes)

    def rename(path, target):
        if target == target_dir:
            assert not target.exists(), "must not rename over an existing target"
            if appears_during == "rename":
                create_target()
            error = PermissionError(13, "private exception", str(target))
            error.winerror = 5
            raise error
        return original_rename(path, target)

    def sleep(delay):
        sleeps.append(delay)
        create_target()

    monkeypatch.setattr(artifacts, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(artifacts, "time", SimpleNamespace(monotonic=lambda: sum(sleeps), sleep=sleep))
    monkeypatch.setattr(Path, "rename", rename)

    if existing_bytes == b"evidence":
        artifacts.harvest_artifacts(lease)
        assert not journal.exists()
        assert not list(mirror.iterdir())
    else:
        error_type, match = (OSError, "Redirected Windows Sandbox artifact path") if existing_bytes is None else (FileExistsError, "artifact identity")
        with pytest.raises(error_type, match=match):
            artifacts.harvest_artifacts(lease)
        assert journal.is_file()
        assert (mirror / evidence).read_bytes() == b"evidence"
    if existing_bytes is None:
        assert target_dir.is_symlink()
        assert (outside / evidence.name).read_bytes() == b"outside evidence"
    else:
        assert (host / evidence).read_bytes() == existing_bytes
    assert sleeps == ([0.25] if appears_during == "sleep" else [])


def test_harvest_never_publishes_files_outside_run_and_suite_trees(tmp_path):
    lease = tmp_path / "lease"
    mirror = lease / "mirror"
    host = tmp_path / "host"
    mirror.mkdir(parents=True)
    artifacts.record_artifacts(lease, mirror, host)
    candidate = mirror / "fsq-tests/windows/guest-only.fsq.yaml"
    candidate.parent.mkdir(parents=True)
    candidate.write_bytes(b"guest-only")
    mapped_identity = mirror.stat().st_ino

    artifacts.harvest_artifacts(lease)

    assert not list(mirror.iterdir())
    assert mirror.stat().st_ino == mapped_identity
    assert not host.exists()


def test_clear_mirror_unlinks_redirected_entries_without_traversing_them(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / "sentinel"
    sentinel.write_bytes(b"exterior data")
    mirror = tmp_path / "mirror"
    (mirror / "nested").mkdir(parents=True)
    _link(mirror / "redirected-directory", outside)
    _link(mirror / "nested/redirected-file", sentinel)

    artifacts.clear_artifact_mirror(mirror)

    assert not list(mirror.iterdir())
    assert sentinel.read_bytes() == b"exterior data"
    _link(mirror / "redirected-root", outside)
    with pytest.raises(OSError, match="Redirected"):
        artifacts.clear_artifact_mirror(mirror / "redirected-root")
    assert sentinel.read_bytes() == b"exterior data"


@pytest.mark.parametrize("winerror, retry", [(32, True), (33, True), (5, False), (None, False)])
def test_clear_mirror_only_retries_transient_windows_sharing_errors(tmp_path, monkeypatch, winerror, retry):
    mirror = tmp_path / "mirror"
    mirror.mkdir()
    locked = mirror / "locked"
    locked.touch()
    error = PermissionError(13, "private exception", str(locked))
    error.winerror = winerror
    original_unlink = Path.unlink
    sleeps = []

    def unlink(path, *args, **kwargs):
        if path == locked and not sleeps:
            raise error
        return original_unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", unlink)
    monkeypatch.setattr(artifacts, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(artifacts, "time", SimpleNamespace(monotonic=lambda: 0.25 * len(sleeps), sleep=sleeps.append))
    if retry:
        artifacts.clear_artifact_mirror(mirror)
        assert sleeps == [0.25]
        assert not list(mirror.iterdir())
    else:
        with pytest.raises(PermissionError) as failure:
            artifacts.clear_artifact_mirror(mirror)
        assert failure.value is error
        assert not sleeps
        assert locked.is_file()


@pytest.mark.parametrize("redirect", [False, True])
def test_clear_mirror_exhausts_retry_without_following_redirects(tmp_path, monkeypatch, redirect):
    mirror = tmp_path / "mirror"
    mirror.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / "sentinel"
    sentinel.touch()
    if redirect:
        _link(mirror / "redirect", outside)
    locked = mirror / "locked"
    locked.touch()
    error = PermissionError(13, "private exception", str(locked))
    error.winerror = 32
    original_unlink = Path.unlink
    sleeps = []

    def unlink(path, *args, **kwargs):
        if path == locked:
            raise error
        return original_unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", unlink)
    monkeypatch.setattr(artifacts, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(artifacts, "time", SimpleNamespace(monotonic=lambda: 0.25 * len(sleeps), sleep=sleeps.append))
    with pytest.raises(PermissionError) as failure:
        artifacts.clear_artifact_mirror(mirror)
    assert failure.value is error
    assert sleeps == [0.25] * 8
    assert locked.is_file()
    assert sentinel.is_file()


def test_replay_harvests_suite_and_keeps_existing_reports(tmp_path):
    lease = tmp_path / "lease"
    mirror = lease / "mirror"
    host = tmp_path / "host"
    old = host / ".fsq/suites/old-suite"
    new = mirror / ".fsq/suites/new-suite"
    mirror.mkdir(parents=True)
    artifacts.record_artifacts(lease, mirror, host)
    for path in (old, new):
        path.mkdir(parents=True)
        (path / "report.json").write_text(path.name, encoding="utf-8")
    artifacts.harvest_artifacts(lease)
    assert (old / "report.json").read_text(encoding="utf-8") == "old-suite"
    assert (host / ".fsq/suites/new-suite/report.json").read_text(encoding="utf-8") == "new-suite"
    assert not list(mirror.iterdir())


def test_retrying_harvest_preserves_completed_host_suite_export_outcomes(tmp_path):
    lease = tmp_path / "lease"
    mirror = lease / "mirror"
    host = tmp_path / "host"
    mirror.mkdir(parents=True)
    artifacts.record_artifacts(lease, mirror, host)
    suite_ref = Path(".fsq/suites/completed")
    source = mirror / suite_ref
    collision = host / suite_ref
    source.mkdir(parents=True)
    collision.mkdir(parents=True)
    guest_summary = {
        "suite_id": "completed",
        "status": "failed",
        "junit_xml_path": r"C:\fsq_sandbox\_suite_junit.xml",
        "markdown_summary_path": r"C:\fsq_sandbox\_suite_summary.md",
        "warnings": [],
    }
    (source / "suite-result.json").write_text(json.dumps(guest_summary), encoding="utf-8")
    exports = {
        "suite_id": "completed",
        "junit_xml_path": None,
        "markdown_summary_path": str(tmp_path / "summary.md"),
        "warnings": ["quick_test.junit_export_failed: completed Case results are preserved."],
    }
    with pytest.raises(FileExistsError, match="artifact identity"):
        artifacts.harvest_artifacts(lease, rebase_artifact=_copy_run_artifact, suite_exports=exports)
    collision.rmdir()

    artifacts.harvest_artifacts(lease, rebase_artifact=_copy_run_artifact)

    summary = json.loads((collision / "suite-result.json").read_text(encoding="utf-8"))
    assert summary == {**guest_summary, **exports}
