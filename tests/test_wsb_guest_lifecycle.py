# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from fsq_agent.adapters.cli import _wsb_guest as guest


@pytest.mark.parametrize("interrupt", [False, True])
def test_attached_guest_provider_snapshot_restores_previous_configuration(tmp_path, interrupt):
    cfg = tmp_path / "config.yaml"
    cfg.write_bytes(b"original guest configuration")
    auth = tmp_path / "auth"
    auth.mkdir()
    (auth / "original.json").write_bytes(b"original guest credentials")

    def isolated_run():
        with guest.isolated_guest_user_config(tmp_path):
            assert not cfg.exists()
            assert not auth.exists()
            cfg.write_bytes(b"invocation snapshot")
            auth.mkdir()
            (auth / "temporary.json").touch()
            if interrupt:
                raise KeyboardInterrupt

    if interrupt:
        with pytest.raises(KeyboardInterrupt):
            isolated_run()
    else:
        isolated_run()
    assert cfg.read_bytes() == b"original guest configuration"
    assert {item.name for item in auth.iterdir()} == {"original.json"}
    assert (auth / "original.json").read_bytes() == b"original guest credentials"
    assert {item.name for item in tmp_path.iterdir()} == {"auth", "config.yaml"}


@pytest.mark.skipif(os.name != "nt", reason="Windows process job and interrupt delivery")
def test_job_cancellation_gives_guest_cli_time_to_finalize(tmp_path):
    marker = tmp_path / "cancel.marker"
    marker.touch()
    result = tmp_path / "finalized.txt"
    code = """
import runpy, sys, time
from pathlib import Path
try:
    runpy.run_path(sys.argv[1])['watch_guest_cancellation'](Path(sys.argv[2]))
    while True:
        time.sleep(0.05)
except KeyboardInterrupt:
    Path(sys.argv[3]).write_text('same Run finalized', encoding='utf-8')
    sys.exit(130)
"""
    command = [sys.executable, "-c", code, str(Path(guest.__file__).resolve()), str(marker), str(result)]
    with (tmp_path / "out").open("w", encoding="utf-8") as out, (tmp_path / "err").open("w", encoding="utf-8") as err:
        exit_code = guest.run_guest_command(command, cwd=str(tmp_path), stdout=out, stderr=err, cancel_file=marker)
    assert exit_code == 130
    assert result.read_text(encoding="utf-8") == "same Run finalized"
