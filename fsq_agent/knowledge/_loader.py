# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import json
from pathlib import Path
from typing import Any, Protocol

import yaml

from fsq_agent.models import FsqAgentError, KnowledgeBundle, Task

MAX_KNOWLEDGE_FILE_BYTES = 32 * 1024


def read_bounded_knowledge_text(path: Path, *, max_bytes: int = MAX_KNOWLEDGE_FILE_BYTES) -> tuple[str, bool]:
    if max_bytes <= 0:
        raise ValueError("max_bytes must be a positive integer.")
    with path.open("rb") as handle:
        raw = handle.read(max_bytes + 1)
    if len(raw) <= max_bytes:
        return raw.decode("utf-8"), False
    chunk = raw[:max_bytes]
    for trim in range(4):
        candidate = chunk[: len(chunk) - trim] if trim else chunk
        try:
            return candidate.decode("utf-8"), True
        except UnicodeDecodeError as exc:
            if exc.reason != "unexpected end of data" or exc.end != len(candidate):
                raise
    return chunk.decode("utf-8"), True


class KnowledgeProvider(Protocol):
    def load_for_task(self, task: Task) -> KnowledgeBundle:
        pass


class DirectoryKnowledgeProvider:
    def __init__(self, knowledge_dir: Path) -> None:
        self.knowledge_dir = knowledge_dir.resolve()

    def load_for_task(self, task: Task) -> KnowledgeBundle:
        items: dict[str, Any] = {}
        warnings: list[str] = []
        project_path = self._resolve_path("project.md")
        if project_path.exists():
            try:
                project_knowledge, truncated = self._load_path_with_truncation(project_path)
            except (OSError, UnicodeDecodeError) as exc:
                raise FsqAgentError("Unable to load project knowledge.", context={"path": str(project_path)}) from exc
            if truncated:
                warnings.append(f"Knowledge file 'project.md' exceeded {MAX_KNOWLEDGE_FILE_BYTES} bytes and was truncated.")
            if isinstance(project_knowledge, str) and project_knowledge.strip():
                items["project.md"] = project_knowledge
        for reference in task.knowledge_refs:
            path = self._resolve_path(reference)
            if not path.exists():
                warnings.append(f"Knowledge reference not found: {reference}")
                continue
            try:
                value, truncated = self._load_path_with_truncation(path)
            except (OSError, UnicodeDecodeError) as exc:
                raise FsqAgentError("Unable to load knowledge reference.", context={"path": str(path)}) from exc
            if truncated:
                warnings.append(f"Knowledge reference '{reference}' exceeded {MAX_KNOWLEDGE_FILE_BYTES} bytes and was truncated.")
            items[reference] = value
        return KnowledgeBundle(items=items, warnings=warnings)

    def _resolve_path(self, reference: str) -> Path:
        path = (self.knowledge_dir / reference).resolve()
        try:
            path.relative_to(self.knowledge_dir)
        except ValueError as exc:
            raise FsqAgentError(
                "Knowledge reference must stay within the workspace knowledge directory.",
                context={"reference": reference},
            ) from exc
        return path

    def _load_path(self, path: Path) -> Any:
        value, _ = self._load_path_with_truncation(path)
        return value

    def _load_path_with_truncation(self, path: Path) -> tuple[Any, bool]:
        if path.suffix.lower() == ".json":
            return json.loads(path.read_text(encoding="utf-8")), False
        if path.suffix.lower() in {".yaml", ".yml"}:
            return yaml.safe_load(path.read_text(encoding="utf-8")), False
        return read_bounded_knowledge_text(path)


class PrivateKnowledgeLoader:
    def __init__(self, knowledge_dir: Path, providers: list[KnowledgeProvider] | None = None) -> None:
        self.knowledge_dir = knowledge_dir
        self.providers = providers or [DirectoryKnowledgeProvider(knowledge_dir)]

    def load_for_task(self, task: Task) -> KnowledgeBundle:
        merged = KnowledgeBundle()
        for provider in self.providers:
            bundle = provider.load_for_task(task)
            merged.items.update(bundle.items)
            merged.warnings.extend(bundle.warnings)
        return merged
