# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from pathlib import Path

import pytest

from fsq_agent.application import ListRunsRequest, ReadRunLogsRequest, ShowRunRequest, configure_azure_openai, list_runs, read_run_logs, show_run
from fsq_agent.config import load_user_provider_config


def test_run_queries_list_show_and_stream_logs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run = tmp_path / "quick-test/.fsq" / "runs" / "web" / "run-1"
    run.mkdir(parents=True)
    (run / "report.json").write_text('{"summary":{"status":"passed"}}', encoding="utf-8")
    (run / "events.jsonl").write_text('{"type":"started"}\n{"type":"completed"}\n', encoding="utf-8")

    assert [item.run_id for item in list_runs(ListRunsRequest(user_config_root=tmp_path)).runs] == ["run-1"]
    assert show_run(ShowRunRequest(user_config_root=tmp_path, run_id="run-1")).run.artifacts.report == "report.json"
    assert len(read_run_logs(ReadRunLogsRequest(user_config_root=tmp_path, run_id="run-1")).events) == 2


@pytest.mark.parametrize("run_id", ["../escape", "missing"])
def test_run_queries_reject_escape_and_missing_runs(tmp_path: Path, run_id: str, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(Exception, match="Run was not found"):
        show_run(ShowRunRequest(user_config_root=tmp_path, run_id=run_id))


def test_configure_provider_uses_user_config_without_workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("fsq_agent.providers._azure_openai.verify_azure_openai_candidate", lambda **_kwargs: None)
    result = configure_azure_openai(base_url="https://example.openai.azure.com", model="gpt-5", api_key="secret", user_config_root=tmp_path)

    saved = load_user_provider_config(tmp_path)
    assert result.provider == "azure_openai"
    assert result.auth_mode == "api_key"
    assert result.model == "gpt-5"
    assert saved.provider is not None
    assert saved.provider.type == "azure_openai"
    assert saved.provider.auth_mode == "api_key"
    assert not (tmp_path / ".env").exists()
