# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from pathlib import Path

import pytest

from fsq_agent.knowledge import MAX_KNOWLEDGE_FILE_BYTES, DirectoryKnowledgeProvider, PrivateKnowledgeLoader, read_bounded_knowledge_text
from fsq_agent.models import FsqAgentError, KnowledgeBundle, Task


def test_directory_knowledge_provider_loads_project_knowledge_for_every_task(tmp_path: Path) -> None:
    (tmp_path / "project.md").write_text("Global Edge login knowledge.", encoding="utf-8")

    bundle = DirectoryKnowledgeProvider(tmp_path).load_for_task(Task(description="Run a case."))

    assert bundle.items["project.md"] == "Global Edge login knowledge."


def test_private_knowledge_loader_aggregates_provider_bundles(tmp_path: Path) -> None:
    class StaticProvider:
        def load_for_task(self, task: Task) -> KnowledgeBundle:
            return KnowledgeBundle(items={"static": task.description}, warnings=["static warning"])

    bundle = PrivateKnowledgeLoader(tmp_path, providers=[StaticProvider()]).load_for_task(Task(description="Use provider."))

    assert bundle.items == {"static": "Use provider."}
    assert bundle.warnings == ["static warning"]


def test_directory_knowledge_provider_keeps_task_references(tmp_path: Path) -> None:
    (tmp_path / "project.md").write_text("Global knowledge.", encoding="utf-8")
    (tmp_path / "case.md").write_text("Case-specific knowledge.", encoding="utf-8")

    bundle = DirectoryKnowledgeProvider(tmp_path).load_for_task(Task(description="Run.", knowledge_refs=["case.md"]))

    assert bundle.items["project.md"] == "Global knowledge."
    assert bundle.items["case.md"] == "Case-specific knowledge."


def test_directory_knowledge_provider_omits_blank_project_knowledge(tmp_path: Path) -> None:
    (tmp_path / "project.md").write_text(" \n\t", encoding="utf-8")

    bundle = DirectoryKnowledgeProvider(tmp_path).load_for_task(Task(description="Run."))

    assert "project.md" not in bundle.items


def test_directory_knowledge_provider_rejects_references_outside_knowledge_root(tmp_path: Path) -> None:
    knowledge_dir = tmp_path / "knowledge"
    knowledge_dir.mkdir()
    outside = tmp_path / "outside.md"
    outside.write_text("outside", encoding="utf-8")
    provider = DirectoryKnowledgeProvider(knowledge_dir)

    for reference in ("../outside.md", str(outside)):
        with pytest.raises(FsqAgentError, match="workspace knowledge"):
            provider.load_for_task(Task(description="Run.", knowledge_refs=[reference]))

    linked = knowledge_dir / "linked.md"
    try:
        linked.symlink_to(outside)
    except OSError:
        return
    with pytest.raises(FsqAgentError, match="workspace knowledge"):
        provider.load_for_task(Task(description="Run.", knowledge_refs=[linked.name]))


def test_read_bounded_knowledge_text_truncates_utf8_cleanly_at_32k_limit(tmp_path: Path) -> None:
    exact = tmp_path / "exact.md"
    exact.write_bytes(b"a" * MAX_KNOWLEDGE_FILE_BYTES)
    text, truncated = read_bounded_knowledge_text(exact)
    assert truncated is False
    assert len(text) == MAX_KNOWLEDGE_FILE_BYTES

    # CJK character '中' is 3 bytes in UTF-8; 32768 % 3 == 2, so slicing at 32768 splits a codepoint.
    oversized = tmp_path / "oversized.md"
    oversized.write_text("中" * (MAX_KNOWLEDGE_FILE_BYTES // 3 + 50), encoding="utf-8")
    bounded_text, was_truncated = read_bounded_knowledge_text(oversized)
    assert was_truncated is True
    assert len(bounded_text.encode("utf-8")) <= MAX_KNOWLEDGE_FILE_BYTES
    assert bounded_text == "中" * (MAX_KNOWLEDGE_FILE_BYTES // 3)

    invalid = tmp_path / "invalid.md"
    invalid.write_bytes(b"\xff\xfe" + b"a" * MAX_KNOWLEDGE_FILE_BYTES)
    with pytest.raises(UnicodeDecodeError):
        read_bounded_knowledge_text(invalid)


def test_directory_knowledge_provider_truncates_oversized_text_and_records_warnings(tmp_path: Path) -> None:
    (tmp_path / "project.md").write_text("p" * (MAX_KNOWLEDGE_FILE_BYTES + 128), encoding="utf-8")
    (tmp_path / "notes.md").write_text("n" * (MAX_KNOWLEDGE_FILE_BYTES + 64), encoding="utf-8")

    bundle = DirectoryKnowledgeProvider(tmp_path).load_for_task(Task(description="Run.", knowledge_refs=["notes.md"]))

    assert len(bundle.items["project.md"].encode("utf-8")) == MAX_KNOWLEDGE_FILE_BYTES
    assert len(bundle.items["notes.md"].encode("utf-8")) == MAX_KNOWLEDGE_FILE_BYTES
    assert any("project.md" in warning and "truncated" in warning for warning in bundle.warnings)
    assert any("notes.md" in warning and "truncated" in warning for warning in bundle.warnings)
