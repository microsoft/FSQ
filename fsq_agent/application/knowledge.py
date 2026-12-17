# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from fsq_agent.application.contracts.knowledge import KnowledgeCheckDiagnostic, KnowledgeCheckRequest, KnowledgeCheckResult
from fsq_agent.application.contracts.shared import ApplicationError, ApplicationErrorCategory, ApplicationErrorCode
from fsq_agent.config import load_project_config
from fsq_agent.knowledge import MAX_KNOWLEDGE_FILE_BYTES
from fsq_agent.models import ConfigurationError, PageKnowledgeIndex

_KNOWN_PLATFORMS = ("android", "ios", "macos", "web", "windows")
_TEXT_KNOWLEDGE_SUFFIXES = {".md", ".txt"}


def check_knowledge(request: KnowledgeCheckRequest) -> KnowledgeCheckResult:
    """Statically validate a project knowledge directory without LLM calls or runtime startup."""
    resolved_root = _resolve_knowledge_root(request)
    diagnostics: list[KnowledgeCheckDiagnostic] = []
    checked_paths: set[Path] = set()
    platforms: list[str] = []

    _scan_containment_and_symlinks(resolved_root, diagnostics)

    project_md = resolved_root / "project.md"
    if project_md.exists() or project_md.is_symlink():
        _validate_bounded_text_file(
            project_md,
            root=resolved_root,
            rel_label="project.md",
            diagnostics=diagnostics,
            checked_paths=checked_paths,
        )

    for entry in sorted(resolved_root.iterdir(), key=lambda item: item.name):
        if entry.name == "project.md":
            continue
        if entry.is_symlink():
            # Escaping/broken symlinks are already reported by _scan_containment_and_symlinks.
            resolved_entry = _try_resolve(entry)
            if resolved_entry is None or not resolved_entry.is_relative_to(resolved_root) or not resolved_entry.exists():
                continue
            target_entry = resolved_entry
        else:
            target_entry = entry

        if target_entry.is_dir():
            if entry.name in _KNOWN_PLATFORMS:
                platforms.append(entry.name)
                _validate_platform_dir(
                    entry,
                    platform=entry.name,
                    root=resolved_root,
                    diagnostics=diagnostics,
                    checked_paths=checked_paths,
                )
            elif not entry.name.startswith("."):
                diagnostics.append(
                    KnowledgeCheckDiagnostic(
                        severity="warning",
                        code="knowledge.unknown_directory",
                        path=entry.name,
                        message=f"Unexpected subdirectory '{entry.name}' under knowledge root (expected platform name or project.md).",
                    )
                )

    ordered = sorted(diagnostics, key=lambda item: (0 if item.severity == "error" else 1, item.path, item.code, item.message))
    error_count = sum(1 for item in ordered if item.severity == "error")
    warning_count = sum(1 for item in ordered if item.severity == "warning")
    return KnowledgeCheckResult(
        root_path=resolved_root,
        valid=error_count == 0,
        checked_files=len(checked_paths),
        platforms=platforms,
        error_count=error_count,
        warning_count=warning_count,
        diagnostics=ordered,
    )


def _resolve_knowledge_root(request: KnowledgeCheckRequest) -> Path:
    cwd = request.current_directory.resolve()
    if request.knowledge_path is not None:
        raw_target = request.knowledge_path if request.knowledge_path.is_absolute() else (cwd / request.knowledge_path)
        project_boundary: Path | None = None
    else:
        try:
            project_cfg = load_project_config(cwd)
        except ConfigurationError as exc:
            raise ApplicationError(
                code=ApplicationErrorCode.CONFIGURATION_INVALID,
                category=ApplicationErrorCategory.CONFIGURATION,
                message=str(exc),
                action="Fix or remove the invalid project fsq.yaml and retry.",
            ) from None
        project_boundary = project_cfg.root_dir if project_cfg is not None else cwd
        fsq_tests = project_boundary / "fsq-tests"
        if fsq_tests.is_symlink():
            resolved_tests = _try_resolve(fsq_tests)
            if resolved_tests is None or not resolved_tests.is_relative_to(project_boundary):
                raise ApplicationError(
                    code=ApplicationErrorCode.CONFIGURATION_INVALID,
                    category=ApplicationErrorCategory.REQUEST_VALIDATION,
                    message="Project 'fsq-tests' symlink must not escape the project root.",
                    action="Fix or remove the invalid fsq-tests symlink and retry.",
                )
        raw_target = fsq_tests / "knowledge"

    resolved_target = _try_resolve(raw_target)
    if resolved_target is None:
        raise ApplicationError(
            code=ApplicationErrorCode.CONFIGURATION_INVALID,
            category=ApplicationErrorCategory.REQUEST_VALIDATION,
            message=f"Knowledge directory path could not be resolved safely: {raw_target}",
            action="Remove circular or broken symlinks and retry.",
        )
    if project_boundary is not None and not resolved_target.is_relative_to(project_boundary):
        raise ApplicationError(
            code=ApplicationErrorCode.CONFIGURATION_INVALID,
            category=ApplicationErrorCategory.REQUEST_VALIDATION,
            message="Project knowledge directory must remain inside the project root.",
            action="Remove escaping symlinks under fsq-tests/knowledge and retry.",
        )
    if not raw_target.exists() and not raw_target.is_symlink():
        raise ApplicationError(
            code=ApplicationErrorCode.CONFIGURATION_INVALID,
            category=ApplicationErrorCategory.REQUEST_VALIDATION,
            message=f"Knowledge directory does not exist: {raw_target}",
            action="Create fsq-tests/knowledge/ or pass an explicit knowledge directory path.",
        )
    if not resolved_target.is_dir():
        raise ApplicationError(
            code=ApplicationErrorCode.CONFIGURATION_INVALID,
            category=ApplicationErrorCategory.REQUEST_VALIDATION,
            message=f"Knowledge path must be a directory: {raw_target}",
            action="Point to a valid knowledge directory and retry.",
        )
    return resolved_target


def _try_resolve(path: Path) -> Path | None:
    try:
        return path.resolve(strict=False)
    except (RuntimeError, OSError):
        return None


def _scan_containment_and_symlinks(root: Path, diagnostics: list[KnowledgeCheckDiagnostic]) -> None:
    for current_dir, dir_names, file_names in os.walk(root, followlinks=False):
        current_path = Path(current_dir)
        for name in list(dir_names):
            candidate = current_path / name
            if candidate.is_symlink():
                rel = candidate.relative_to(root).as_posix()
                resolved = _try_resolve(candidate)
                if resolved is None or not resolved.is_relative_to(root):
                    diagnostics.append(
                        KnowledgeCheckDiagnostic(
                            severity="error",
                            code="knowledge.symlink_escape",
                            path=rel,
                            message="Directory symlink escapes or cannot be resolved safely inside the knowledge root.",
                        )
                    )
                    dir_names.remove(name)
                elif not resolved.exists():
                    diagnostics.append(
                        KnowledgeCheckDiagnostic(
                            severity="error",
                            code="knowledge.broken_symlink",
                            path=rel,
                            message="Directory symlink target does not exist.",
                        )
                    )
                    dir_names.remove(name)
        for name in file_names:
            candidate = current_path / name
            if candidate.is_symlink():
                rel = candidate.relative_to(root).as_posix()
                resolved = _try_resolve(candidate)
                if resolved is None or not resolved.is_relative_to(root):
                    diagnostics.append(
                        KnowledgeCheckDiagnostic(
                            severity="error",
                            code="knowledge.symlink_escape",
                            path=rel,
                            message="File symlink escapes or cannot be resolved safely inside the knowledge root.",
                        )
                    )
                elif not resolved.exists():
                    diagnostics.append(
                        KnowledgeCheckDiagnostic(
                            severity="error",
                            code="knowledge.broken_symlink",
                            path=rel,
                            message="File symlink target does not exist.",
                        )
                    )


def _validate_bounded_text_file(
    path: Path,
    *,
    root: Path,
    rel_label: str,
    diagnostics: list[KnowledgeCheckDiagnostic],
    checked_paths: set[Path],
) -> str | None:
    resolved = _try_resolve(path)
    if resolved is None or not resolved.is_relative_to(root):
        if not path.is_symlink():
            diagnostics.append(
                KnowledgeCheckDiagnostic(
                    severity="error",
                    code="knowledge.symlink_escape",
                    path=rel_label,
                    message="Knowledge file escapes the knowledge root.",
                )
            )
        return None
    if not resolved.exists():
        return None
    if not resolved.is_file():
        diagnostics.append(
            KnowledgeCheckDiagnostic(
                severity="error",
                code="knowledge.invalid_file",
                path=rel_label,
                message="Expected a regular file.",
            )
        )
        return None
    checked_paths.add(resolved)
    try:
        with resolved.open("rb") as handle:
            raw = handle.read(MAX_KNOWLEDGE_FILE_BYTES + 1)
    except OSError:
        diagnostics.append(
            KnowledgeCheckDiagnostic(
                severity="error",
                code="knowledge.unreadable_file",
                path=rel_label,
                message="Knowledge file could not be read.",
            )
        )
        return None
    if len(raw) > MAX_KNOWLEDGE_FILE_BYTES:
        diagnostics.append(
            KnowledgeCheckDiagnostic(
                severity="error",
                code="knowledge.file_too_large",
                path=rel_label,
                message=f"File exceeds the {MAX_KNOWLEDGE_FILE_BYTES}-byte (32 KiB) per-file knowledge budget.",
            )
        )
        return None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        diagnostics.append(
            KnowledgeCheckDiagnostic(
                severity="error",
                code="knowledge.invalid_utf8",
                path=rel_label,
                message="Knowledge file is not valid UTF-8.",
            )
        )
        return None


def _extract_json_block(text: str) -> Any | None:
    stripped = text.strip()
    if stripped.startswith("{"):
        try:
            return json.loads(stripped)
        except json.JSONDecodeError:
            return None
    match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.DOTALL | re.IGNORECASE)
    if not match:
        return None
    try:
        return json.loads(match.group(1))
    except json.JSONDecodeError:
        return None


def _safe_page_rel_path(value: str) -> Path | None:
    normalized = value.replace("\\", "/").strip()
    if not normalized:
        return None
    candidate = Path(normalized)
    if candidate.is_absolute() or ".." in candidate.parts:
        return None
    if candidate.parts and candidate.parts[0] == "pages":
        return candidate
    return Path("pages") / candidate


def _validate_platform_dir(
    platform_dir: Path,
    *,
    platform: str,
    root: Path,
    diagnostics: list[KnowledgeCheckDiagnostic],
    checked_paths: set[Path],
) -> None:
    resolved_platform_dir = _try_resolve(platform_dir)
    if resolved_platform_dir is None or not resolved_platform_dir.is_relative_to(root):
        return

    indexed_files: set[Path] = set()
    index_parsed = False
    index_path = platform_dir / "index.md"
    index_present = index_path.exists() or index_path.is_symlink()
    if index_present:
        index_rel = f"{platform}/index.md"
        index_text = _validate_bounded_text_file(
            index_path,
            root=root,
            rel_label=index_rel,
            diagnostics=diagnostics,
            checked_paths=checked_paths,
        )
        if index_text is not None:
            payload = _extract_json_block(index_text)
            if not isinstance(payload, dict):
                diagnostics.append(
                    KnowledgeCheckDiagnostic(
                        severity="error",
                        code="knowledge.index_invalid",
                        path=index_rel,
                        message="index.md must contain a valid JSON object block matching page_knowledge_index_v1.",
                    )
                )
            else:
                try:
                    parsed_index = PageKnowledgeIndex.model_validate(payload)
                except ValidationError as exc:
                    first_issue = exc.errors(include_url=False)[0] if exc.errors(include_url=False) else None
                    detail = f" ({first_issue['msg']})" if first_issue else ""
                    diagnostics.append(
                        KnowledgeCheckDiagnostic(
                            severity="error",
                            code="knowledge.index_invalid",
                            path=index_rel,
                            message=f"index.md failed page_knowledge_index_v1 validation{detail}.",
                        )
                    )
                else:
                    index_parsed = True
                    if parsed_index.platform != platform:
                        diagnostics.append(
                            KnowledgeCheckDiagnostic(
                                severity="error",
                                code="knowledge.platform_mismatch",
                                path=index_rel,
                                message=f"index.md platform '{parsed_index.platform}' does not match directory '{platform}'.",
                            )
                        )
                    seen_page_ids: set[str] = set()
                    for entry in parsed_index.pages:
                        page_id = entry.page_id.strip()
                        if not page_id:
                            diagnostics.append(
                                KnowledgeCheckDiagnostic(
                                    severity="error",
                                    code="knowledge.index_invalid",
                                    path=index_rel,
                                    message="Index page entry has an empty page_id.",
                                )
                            )
                            continue
                        if page_id in seen_page_ids:
                            diagnostics.append(
                                KnowledgeCheckDiagnostic(
                                    severity="error",
                                    code="knowledge.duplicate_page_id",
                                    path=index_rel,
                                    message=f"Duplicate page_id '{page_id}' in index.md.",
                                )
                            )
                            continue
                        seen_page_ids.add(page_id)
                        safe_rel = _safe_page_rel_path(entry.file)
                        if safe_rel is None:
                            diagnostics.append(
                                KnowledgeCheckDiagnostic(
                                    severity="error",
                                    code="knowledge.invalid_page_path",
                                    path=index_rel,
                                    message=f"Unsafe or empty page file path for page_id '{page_id}': {entry.file!r}.",
                                )
                            )
                            continue
                        target_path = resolved_platform_dir / safe_rel
                        target_rel = f"{platform}/{safe_rel.as_posix()}"
                        resolved_target = _try_resolve(target_path)
                        if resolved_target is None or not resolved_target.is_relative_to(resolved_platform_dir):
                            diagnostics.append(
                                KnowledgeCheckDiagnostic(
                                    severity="error",
                                    code="knowledge.symlink_escape",
                                    path=target_rel,
                                    message=f"Indexed page '{page_id}' escapes platform knowledge directory.",
                                )
                            )
                            continue
                        if not resolved_target.is_file():
                            diagnostics.append(
                                KnowledgeCheckDiagnostic(
                                    severity="error",
                                    code="knowledge.missing_page",
                                    path=target_rel,
                                    message=f"Indexed page '{page_id}' does not exist or is not a regular file.",
                                )
                            )
                            continue
                        indexed_files.add(resolved_target)
                        _validate_bounded_text_file(
                            target_path,
                            root=root,
                            rel_label=target_rel,
                            diagnostics=diagnostics,
                            checked_paths=checked_paths,
                        )

    pages_dir = platform_dir / "pages"
    if pages_dir.exists() or pages_dir.is_symlink():
        resolved_pages = _try_resolve(pages_dir)
        if resolved_pages is None or not resolved_pages.is_relative_to(resolved_platform_dir):
            return
        if not resolved_pages.is_dir():
            diagnostics.append(
                KnowledgeCheckDiagnostic(
                    severity="error",
                    code="knowledge.invalid_directory",
                    path=f"{platform}/pages",
                    message="'pages' must be a directory.",
                )
            )
            return
        for current_dir, _dir_names, file_names in os.walk(resolved_pages, followlinks=False):
            current_path = Path(current_dir)
            for name in sorted(file_names):
                candidate = current_path / name
                if candidate.suffix.lower() not in _TEXT_KNOWLEDGE_SUFFIXES:
                    continue
                rel_label = candidate.relative_to(root).as_posix()
                resolved_candidate = _try_resolve(candidate)
                if resolved_candidate is None or not resolved_candidate.is_relative_to(resolved_platform_dir):
                    continue
                if resolved_candidate not in checked_paths:
                    _validate_bounded_text_file(
                        candidate,
                        root=root,
                        rel_label=rel_label,
                        diagnostics=diagnostics,
                        checked_paths=checked_paths,
                    )
                if index_parsed and resolved_candidate.is_file() and resolved_candidate not in indexed_files:
                    diagnostics.append(
                        KnowledgeCheckDiagnostic(
                            severity="warning",
                            code="knowledge.unindexed_page",
                            path=rel_label,
                            message="Page file exists under pages/ but is not referenced in index.md.",
                        )
                    )


__all__ = [
    "KnowledgeCheckDiagnostic",
    "KnowledgeCheckRequest",
    "KnowledgeCheckResult",
    "check_knowledge",
]
