# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import json
from types import SimpleNamespace

from click.testing import CliRunner

from fsq_agent.cli import main


def test_init_rejects_removed_ios_platform_and_signing_options() -> None:
    runner = CliRunner()
    result = runner.invoke(main, ["--output", "json", "init", "--agent", "skill", "--platform", "ios", "--xcode-org-id", "team"])
    assert result.exit_code == 2
    record = json.loads(result.output)
    assert record["operation"] == "init"
    assert "No such option: --platform" in record["error"]["message"]


def test_ios_case_test_preserves_explicit_device(monkeypatch, tmp_path) -> None:
    case = tmp_path / "smoke.fsq.yaml"
    case.write_text("schemaVersion: fsq.ai-test/v1\nname: Smoke\nplatform: ios\n---\n- waitMs:\n    duration_ms: 10\n", encoding="utf-8")
    seen = []

    def replay(request, *, event_sink):
        seen.append((request.device, request.platform, request.case_paths))
        return SimpleNamespace(status="success", model_dump=lambda **_: {"status": "success"})

    monkeypatch.setattr("fsq_agent.adapters.cli._main.replay_quick_test_suite", replay)
    result = CliRunner().invoke(main, ["--output", "json", "case", "test", str(case), "--device", "Exact-iOS-UDID"])
    assert result.exit_code == 0, result.output
    assert seen == [("Exact-iOS-UDID", "ios", [case])]
