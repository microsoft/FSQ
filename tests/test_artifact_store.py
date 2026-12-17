# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import json
from pathlib import Path

from fsq_agent.core import ArtifactStore


def test_artifact_store_writes_json_artifact_with_relative_ref(tmp_path: Path) -> None:
    store = ArtifactStore(run_dir=tmp_path)

    ref = store.write_json(
        kind="ui_tree",
        step_id="step-1",
        phase="finalize",
        name="UI Tree",
        payload={"nodes": [{"text": "Login"}]},
    )

    expected_path = tmp_path / ref.path
    assert expected_path.exists()
    assert json.loads(expected_path.read_text(encoding="utf-8")) == {"nodes": [{"text": "Login"}]}
    assert "step-1-finalize-ui-tree" in ref.artifact_id
    assert ref.kind == "ui_tree"
    assert ref.path.parent == Path("artifacts/ui-trees")
    assert ref.mime_type == "application/json"
    assert ref.step_id == "step-1"
    assert ref.phase == "finalize"


def test_artifact_store_writes_text_log_artifact(tmp_path: Path) -> None:
    store = ArtifactStore(run_dir=tmp_path)

    ref = store.write_text(
        kind="log",
        step_id="step-1",
        phase="invoke",
        name="Driver Log",
        text="tap started\ntap finished\n",
    )

    expected_path = tmp_path / ref.path
    assert expected_path.read_text(encoding="utf-8") == "tap started\ntap finished\n"
    assert "step-1-invoke-driver-log" in ref.artifact_id
    assert ref.kind == "log"
    assert ref.path.parent == Path("artifacts/logs")
    assert ref.mime_type == "text/plain"


def test_artifact_store_writes_screenshot_bytes_artifact(tmp_path: Path) -> None:
    store = ArtifactStore(run_dir=tmp_path)

    ref = store.write_bytes(
        kind="screenshot",
        step_id="step-1",
        phase="finalize",
        name="Screen",
        data=b"fake-png",
    )

    expected_path = tmp_path / ref.path
    assert expected_path.read_bytes() == b"fake-png"
    assert "step-1-finalize-screen" in ref.artifact_id
    assert ref.kind == "screenshot"
    assert ref.path.parent == Path("artifacts/screenshots")
    assert ref.mime_type == "image/png"


def test_artifact_store_bounds_long_step_id_and_name_filenames_while_preserving_uniqueness(tmp_path: Path) -> None:
    store = ArtifactStore(run_dir=tmp_path)
    long_prefix = "right-click-favorites-bar-folder-copy-and-paste"
    long_name = "after-action-" + ("x" * 60)

    ref1 = store.write_bytes(
        kind="screenshot",
        step_id=f"{long_prefix}-step-001",
        phase="finalize",
        name=long_name,
        data=b"png-1",
    )
    ref2 = store.write_bytes(
        kind="screenshot",
        step_id=f"{long_prefix}-step-002",
        phase="finalize",
        name=long_name,
        data=b"png-2",
    )

    assert (tmp_path / ref1.path).read_bytes() == b"png-1"
    assert (tmp_path / ref2.path).read_bytes() == b"png-2"
    assert ref1.step_id == f"{long_prefix}-step-001"
    assert ref2.step_id == f"{long_prefix}-step-002"
    assert ref1.artifact_id != ref2.artifact_id
    assert ref1.capture_occurrence == 1
    assert ref2.capture_occurrence == 1
    assert len(ref1.path.name) <= 96
    assert len(ref2.path.name) <= 96
