# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from __future__ import annotations

import difflib
import os
import stat
import tempfile
from pathlib import Path

from fsq_agent._capability_bootstrap import build_capability_registry
from fsq_agent.application.contracts.cases import CaseFormatBatchRequest, CaseFormatBatchResult, CaseFormatDiagnostic, CaseFormatRequest, CaseFormatResult
from fsq_agent.application.contracts.shared import ApplicationError, ApplicationErrorCategory, ApplicationErrorCode
from fsq_agent.case_dsl import (
    FsqCaseLoader,
    FsqCaseSerializer,
    check_case_hygiene,
    extract_inherited_lifecycle_header,
    is_fsq_case_file,
    validate_case_lifecycle_references,
)
from fsq_agent.models import ConfigurationError


def format_case(request: CaseFormatRequest) -> CaseFormatResult:
    path = request.case_path if request.case_path.is_absolute() else request.current_directory / request.case_path
    path = path.resolve()
    base = {"path": path, "mode": request.mode, "warnings": ["case.suffix_deprecated: rename this Case to *.fsq.yaml"] if path.name.endswith(".codex.yaml") else []}
    try:
        if not is_fsq_case_file(path):
            _invalid("Unsupported Case filename.", "case.suffix")
        before = path.read_bytes()
        source_stat = path.stat()
        before_text = before.decode("utf-8")
        inherited_header = extract_inherited_lifecycle_header(before_text)
        case = FsqCaseLoader().load_text(before_text, path)
        if case.config.platform not in {"web", "android", "windows", "macos", "ios"}:
            _invalid("Unsupported platform.", "case.platform", ["platform"])
        snapshot = build_capability_registry(platform=case.config.platform).snapshot()
        canonical = FsqCaseSerializer(snapshot).serialize(case, header_comment=inherited_header)
        validate_case_lifecycle_references(case)
        hygiene_warnings = check_case_hygiene(case)
    except (ConfigurationError, UnicodeError, FileNotFoundError) as exc:
        context = exc.context if isinstance(exc, ConfigurationError) else {}
        errors = context.get("validation_errors") or [{"loc": context.get("field_path", []), "msg": str(exc) if isinstance(exc, ConfigurationError) else "Invalid or unavailable Case input."}]
        diagnostics = [
            CaseFormatDiagnostic(code=context.get("code", "case.invalid"), message=error["msg"], file=str(path), step_index=context.get("step_index"), field_path=error["loc"]) for error in errors
        ]
        return CaseFormatResult(**base, valid=False, diagnostics=diagnostics)
    different = before != canonical
    diff = (
        "".join(difflib.unified_diff(before.decode("utf-8").splitlines(keepends=True), canonical.decode("utf-8").splitlines(keepends=True), fromfile=str(path), tofile=str(path)))
        if request.mode == "diff"
        else None
    )
    changed = False
    if request.mode == "write" and different:
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", delete=False) as handle:
                temporary = handle.name
                handle.write(canonical)
                handle.flush()
                os.fsync(handle.fileno())
            Path(temporary).chmod(stat.S_IMODE(source_stat.st_mode))
            if path.read_bytes() != before or path.stat().st_mtime_ns != source_stat.st_mtime_ns:
                raise OSError("Case changed during formatting.")
            Path(temporary).replace(path)
            changed = True
        finally:
            if temporary is not None and Path(temporary).exists():
                Path(temporary).unlink()
    warnings = [*base["warnings"], *hygiene_warnings]
    return CaseFormatResult(
        path=base["path"],
        mode=base["mode"],
        warnings=warnings,
        valid=True,
        formatted=not different or changed,
        changed=changed,
        needs_formatting=different,
        diff=diff,
    )


def _invalid(message: str, code: str, field_path: list[str] | None = None) -> None:
    raise ConfigurationError(message, context={"code": code, "field_path": field_path or []})


def _discover_case_files_in_directory(root_dir: Path) -> list[Path]:
    resolved_root = root_dir.resolve()
    discovered: list[tuple[str, Path]] = []
    for dirpath, dirnames, filenames in os.walk(resolved_root, followlinks=False):
        current = Path(dirpath)
        safe_dirnames: list[str] = []
        for dirname in sorted(dirnames):
            child_dir = current / dirname
            if child_dir.is_symlink():
                target = child_dir.resolve()
                if not target.is_relative_to(resolved_root):
                    raise ApplicationError(
                        code=ApplicationErrorCode.CASE_INVALID,
                        category=ApplicationErrorCategory.REQUEST_VALIDATION,
                        message=f"Symlink escapes Case directory root: {child_dir}",
                        action="Remove symlinks pointing outside the target directory.",
                    )
                continue
            safe_dirnames.append(dirname)
        dirnames[:] = safe_dirnames
        for filename in sorted(filenames):
            candidate = current / filename
            if not is_fsq_case_file(candidate):
                continue
            if candidate.is_symlink():
                target = candidate.resolve()
                if not target.is_relative_to(resolved_root):
                    raise ApplicationError(
                        code=ApplicationErrorCode.CASE_INVALID,
                        category=ApplicationErrorCategory.REQUEST_VALIDATION,
                        message=f"Symlink escapes Case directory root: {candidate}",
                        action="Remove symlinks pointing outside the target directory.",
                    )
            resolved_file = candidate.resolve()
            if not resolved_file.is_relative_to(resolved_root):
                raise ApplicationError(
                    code=ApplicationErrorCode.CASE_INVALID,
                    category=ApplicationErrorCategory.REQUEST_VALIDATION,
                    message=f"Case file escapes directory root: {candidate}",
                    action="Keep Case files contained within the target directory.",
                )
            rel_key = resolved_file.relative_to(resolved_root).as_posix()
            discovered.append((rel_key, resolved_file))
    discovered.sort(key=lambda item: item[0])
    seen: set[Path] = set()
    ordered: list[Path] = []
    for _, resolved_file in discovered:
        if resolved_file not in seen:
            seen.add(resolved_file)
            ordered.append(resolved_file)
    return ordered


def format_cases(request: CaseFormatBatchRequest) -> CaseFormatBatchResult:
    raw_target = request.target_path if request.target_path.is_absolute() else request.current_directory / request.target_path
    if not raw_target.exists():
        raise ApplicationError(
            code=ApplicationErrorCode.CASE_NOT_FOUND,
            category=ApplicationErrorCategory.REQUEST_VALIDATION,
            message=f"Case path not found: {request.target_path}",
            action="Provide an existing *.fsq.yaml Case file or directory.",
        )
    resolved_target = raw_target.resolve()
    if resolved_target.is_dir():
        case_files = _discover_case_files_in_directory(resolved_target)
        if not case_files:
            raise ApplicationError(
                code=ApplicationErrorCode.CASE_NOT_FOUND,
                category=ApplicationErrorCategory.REQUEST_VALIDATION,
                message=f"No *.fsq.yaml Case files found under directory: {request.target_path}",
                action="Check the target directory path or add at least one *.fsq.yaml Case.",
            )
        root_path = resolved_target
    else:
        case_files = [resolved_target]
        root_path = resolved_target.parent

    if request.mode == "write" and len(case_files) > 1:
        preflight = [format_case(CaseFormatRequest(current_directory=request.current_directory, case_path=file_path, mode="check")) for file_path in case_files]
        if any(not item.valid for item in preflight):
            results = [item.model_copy(update={"mode": "write", "changed": False}) for item in preflight]
        else:
            results = [format_case(CaseFormatRequest(current_directory=request.current_directory, case_path=file_path, mode="write")) for file_path in case_files]
    else:
        results = [format_case(CaseFormatRequest(current_directory=request.current_directory, case_path=file_path, mode=request.mode)) for file_path in case_files]
    valid_count = sum(1 for item in results if item.valid)
    invalid_count = len(results) - valid_count
    formatted_count = sum(1 for item in results if item.valid and item.formatted)
    changed_count = sum(1 for item in results if item.changed)
    needs_formatting_count = sum(1 for item in results if item.needs_formatting)
    warnings = [f"{item.path.name}: {warning}" for item in results for warning in item.warnings]
    return CaseFormatBatchResult(
        root_path=root_path,
        mode=request.mode,
        total=len(results),
        valid_count=valid_count,
        formatted_count=formatted_count,
        changed_count=changed_count,
        needs_formatting_count=needs_formatting_count,
        invalid_count=invalid_count,
        valid=invalid_count == 0,
        formatted=invalid_count == 0 and all(item.formatted for item in results),
        changed=changed_count > 0,
        needs_formatting=needs_formatting_count > 0,
        files=results,
        warnings=warnings,
    )
