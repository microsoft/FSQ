# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import json
import runpy
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "run-case-with-evidence.py"


def test_failed_case_in_suite_still_exports_its_evidence(monkeypatch, tmp_path):
    artifacts = tmp_path / "artifacts"
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), "reviewed.fsq.yaml", "--platform", "web", "--artifacts", str(artifacts)])

    def run(command, **_options):
        if command[6:8] == ["case", "test"]:
            record = {"type": "result", "operation": "case.test", "result": {"status": "failed", "cases": [{"run_id": "recorded-failure"}]}}
            return subprocess.CompletedProcess(command, 1, stdout=json.dumps(record), stderr="")
        assert command[6:9] == ["runs", "export", "recorded-failure"]
        destination = Path(command[-1])
        if destination.name == "report.json":
            return subprocess.CompletedProcess(command, 5, stdout="export failed", stderr="")
        destination.write_text("exported", encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", run)
    assert runpy.run_path(str(SCRIPT))["main"]() == 1
    assert (artifacts / "report.html").read_text(encoding="utf-8") == "exported"
    status = json.loads((artifacts / "export-status.json").read_text(encoding="utf-8"))
    assert status == {
        "run_id": "recorded-failure",
        "test_exit_code": 1,
        "export_errors": [{"format": "json", "exit_code": 5, "output": "export failed"}],
    }
