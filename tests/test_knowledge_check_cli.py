# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from click.testing import CliRunner

from fsq_agent.adapters.cli import main
from fsq_agent.application import ApplicationError, ApplicationErrorCode, KnowledgeCheckRequest, check_knowledge
from fsq_agent.knowledge import MAX_KNOWLEDGE_FILE_BYTES

if TYPE_CHECKING:
    from pathlib import Path


def _write_valid_knowledge_tree(root: Path, *, platform: str = "windows") -> Path:
    knowledge = root / "fsq-tests" / "knowledge"
    pages = knowledge / platform / "pages"
    pages.mkdir(parents=True)
    (knowledge / "project.md").write_text("# Project\nGlobal guidance.\n", encoding="utf-8")
    (knowledge / platform / "index.md").write_text(
        "# Index\n\n```json\n"
        + json.dumps(
            {
                "schema_version": "page_knowledge_index_v1",
                "product": "DemoApp",
                "platform": platform,
                "pages_root": "pages",
                "pages": [
                    {
                        "page_id": "settings",
                        "file": "pages/settings.md",
                        "name": "Settings",
                        "intents": ["open settings"],
                    }
                ],
            }
        )
        + "\n```\n",
        encoding="utf-8",
    )
    (pages / "settings.md").write_text("## Entry Navigation\nPress Alt+F.\n", encoding="utf-8")
    return knowledge


def test_knowledge_check_valid_default_and_fsq_yaml_discovery(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_valid_knowledge_tree(tmp_path, platform="windows")
    (tmp_path / "fsq.yaml").write_text("{}\n", encoding="utf-8")
    nested = tmp_path / "src" / "feature"
    nested.mkdir(parents=True)

    monkeypatch.chdir(nested)
    runner = CliRunner()
    human = runner.invoke(main, ["knowledge", "check"])
    assert human.exit_code == 0, human.output
    assert "Valid knowledge:" in human.output
    assert "checked 3 files" in human.output

    machine = runner.invoke(main, ["knowledge", "check", "--json"])
    assert machine.exit_code == 0, machine.output
    envelope = json.loads(machine.output)
    assert envelope["operation"] == "knowledge.check"
    assert envelope["type"] == "result"
    payload = envelope["result"]
    assert payload["valid"] is True
    assert payload["platforms"] == ["windows"]
    assert payload["checked_files"] == 3
    assert payload["error_count"] == 0
    assert payload["warning_count"] == 0


def test_knowledge_check_detects_dead_links_oversized_schema_and_warnings(tmp_path: Path) -> None:
    knowledge = _write_valid_knowledge_tree(tmp_path, platform="web")
    # Oversized project.md (> 32 KiB)
    (knowledge / "project.md").write_bytes(b"a" * (MAX_KNOWLEDGE_FILE_BYTES + 1))
    # Dead link + duplicate page_id + platform mismatch in web/index.md
    (knowledge / "web" / "index.md").write_text(
        json.dumps(
            {
                "schema_version": "page_knowledge_index_v1",
                "product": "Demo",
                "platform": "windows",
                "pages_root": "pages",
                "pages": [
                    {"page_id": "settings", "file": "pages/settings.md", "name": "Settings"},
                    {"page_id": "settings", "file": "pages/settings.md", "name": "Dup"},
                    {"page_id": "ghost", "file": "pages/ghost.md", "name": "Ghost"},
                ],
            }
        ),
        encoding="utf-8",
    )
    # Invalid UTF-8 page and unindexed page
    (knowledge / "web" / "pages" / "bad_utf8.md").write_bytes(b"\xff\xfe\xfd")
    (knowledge / "web" / "pages" / "extra.md").write_text("# Unindexed\n", encoding="utf-8")
    # Unknown top-level subdir
    (knowledge / "misc_notes").mkdir()

    runner = CliRunner()
    res = runner.invoke(main, ["knowledge", "check", str(knowledge), "--json"])
    assert res.exit_code == 1, res.output
    payload = json.loads(res.output)["result"]
    assert payload["valid"] is False
    codes = {item["code"] for item in payload["diagnostics"]}
    assert {
        "knowledge.file_too_large",
        "knowledge.platform_mismatch",
        "knowledge.duplicate_page_id",
        "knowledge.missing_page",
        "knowledge.invalid_utf8",
        "knowledge.unindexed_page",
        "knowledge.unknown_directory",
    }.issubset(codes)


def test_knowledge_check_warns_only_exits_zero(tmp_path: Path) -> None:
    knowledge = _write_valid_knowledge_tree(tmp_path, platform="macos")
    (knowledge / "macos" / "pages" / "unlisted.md").write_text("# Draft\n", encoding="utf-8")

    runner = CliRunner()
    res = runner.invoke(main, ["knowledge", "check", str(knowledge), "--json"])
    assert res.exit_code == 0, res.output
    payload = json.loads(res.output)["result"]
    assert payload["valid"] is True
    assert payload["error_count"] == 0
    assert payload["warning_count"] == 1
    assert payload["diagnostics"][0]["code"] == "knowledge.unindexed_page"


def test_knowledge_check_rejects_missing_and_escaping_or_circular_symlinks(tmp_path: Path) -> None:
    runner = CliRunner()
    missing = runner.invoke(main, ["knowledge", "check", str(tmp_path / "does-not-exist"), "--json"])
    assert missing.exit_code == 2
    assert json.loads(missing.output)["type"] == "error"

    knowledge = _write_valid_knowledge_tree(tmp_path, platform="windows")
    outside = tmp_path / "secret.md"
    outside.write_text("outside", encoding="utf-8")
    escape_link = knowledge / "windows" / "pages" / "escape.md"
    loop_a = knowledge / "loop_a"
    loop_b = knowledge / "loop_b"
    try:
        escape_link.symlink_to(outside)
        loop_a.symlink_to(loop_b)
        loop_b.symlink_to(loop_a)
    except OSError:
        pytest.skip("Symlink creation is not permitted in this environment.")

    result = check_knowledge(KnowledgeCheckRequest(current_directory=tmp_path, knowledge_path=knowledge))
    assert result.valid is False
    by_path = {item.path: item for item in result.diagnostics if item.severity == "error"}
    assert by_path["windows/pages/escape.md"].code == "knowledge.symlink_escape"
    assert by_path["loop_a"].code in {"knowledge.symlink_escape", "knowledge.broken_symlink"}
    assert by_path["loop_b"].code in {"knowledge.symlink_escape", "knowledge.broken_symlink"}

    # Escaping default fsq-tests/knowledge symlink fails root resolution
    bad_repo = tmp_path / "bad_repo"
    (bad_repo / "fsq-tests").mkdir(parents=True)
    outside_dir = tmp_path / "outside_knowledge"
    outside_dir.mkdir()
    try:
        (bad_repo / "fsq-tests" / "knowledge").symlink_to(outside_dir)
    except OSError:
        pytest.skip("Symlink creation is not permitted in this environment.")
    with pytest.raises(ApplicationError) as exc_info:
        check_knowledge(KnowledgeCheckRequest(current_directory=bad_repo))
    assert exc_info.value.code == ApplicationErrorCode.CONFIGURATION_INVALID


def test_knowledge_check_json_usage_error_and_unparseable_index_no_spurious_warnings(tmp_path: Path) -> None:
    runner = CliRunner()
    bad_usage = runner.invoke(main, ["knowledge", "check", "--json", "--unknown-flag"])
    assert bad_usage.exit_code == 2
    envelope = json.loads(bad_usage.output)
    assert envelope["type"] == "error"
    assert envelope["operation"] == "knowledge.check"

    knowledge = _write_valid_knowledge_tree(tmp_path, platform="windows")
    (knowledge / "windows" / "index.md").write_text("# Broken index without JSON\n", encoding="utf-8")
    res = runner.invoke(main, ["knowledge", "check", str(knowledge), "--json"])
    assert res.exit_code == 1
    payload = json.loads(res.output)["result"]
    codes = [item["code"] for item in payload["diagnostics"]]
    assert "knowledge.index_invalid" in codes
    assert "knowledge.unindexed_page" not in codes
