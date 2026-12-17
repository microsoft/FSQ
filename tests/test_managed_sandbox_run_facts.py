# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.


import pytest

from fsq_agent.config import resolve_run_store_root
from fsq_agent.execution import RunLifecycleService, RunSource, allocate_run, load_run_metadata, sandbox_run_provenance, transition_run


@pytest.mark.parametrize("reused", [True, False, None])
@pytest.mark.parametrize("mode", ["explore", "strict"])
def test_sandbox_run_fact_persists_from_allocation_to_terminal(tmp_path, monkeypatch, reused, mode):
    monkeypatch.setenv("SANDBOX_REUSED", "true")
    source = RunSource(kind="goal", goal_summary="example")
    with sandbox_run_provenance(reused):
        metadata = allocate_run(workspace=tmp_path, workspace_name="example", platform="windows", source_id="example", mode=mode, source=source)
    run_dir = tmp_path / ".fsq" / "runs" / "windows" / metadata.run_id
    expected = {} if reused is None else {"sandbox_reused": reused}
    assert load_run_metadata(run_dir).provenance == expected

    metadata = RunLifecycleService.snapshot_sources(run_dir, metadata, sources={}, configuration={"sandbox_reused": not reused})
    metadata = transition_run(run_dir, metadata, "error")
    persisted = load_run_metadata(run_dir)
    assert persisted == metadata
    assert {key: value for key, value in persisted.provenance.items() if key == "sandbox_reused"} == expected
    assert "sandbox_reused" not in persisted.provenance["configuration"]
    if reused is not None:
        assert persisted.provenance["sandbox_reused"] is reused

    native = allocate_run(workspace=tmp_path, workspace_name="example", platform="windows", source_id="native", mode=mode, source=source)
    assert "sandbox_reused" not in native.provenance


def test_sandbox_run_fact_persists_when_execution_creates_metadata(tmp_path):
    with sandbox_run_provenance(False):
        RunLifecycleService.ensure_run(tmp_path, run_id="single", platform="windows", mode="strict", source=RunSource(kind="case", case_id="single"))
    assert load_run_metadata(tmp_path).provenance["sandbox_reused"] is False


def test_resolving_run_store_does_not_change_the_managed_lease(tmp_path):
    root = tmp_path / "quick-test"
    root.mkdir()
    lease = root / "wsb-sandbox.json"
    original = b"existing lease state"
    lease.write_bytes(original)

    assert resolve_run_store_root(tmp_path) == root
    assert lease.read_bytes() == original
    assert not (root / ".fsq").exists()
