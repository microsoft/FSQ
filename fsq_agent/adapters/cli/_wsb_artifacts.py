# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""Stage selected Case inputs and recover quiescent Sandbox Run and suite artifacts."""

from __future__ import annotations

import contextlib
import filecmp
import json
import os
import re
import shutil
import stat
import sys
import tempfile
import time
from hashlib import sha256
from pathlib import Path, PureWindowsPath
from typing import TYPE_CHECKING

from fsq_agent.application import ApplicationError, ApplicationErrorCategory, ApplicationErrorCode, normalize_application_error
from fsq_agent.case_dsl import FsqCaseLoader, is_fsq_case_file
from fsq_agent.config import resolve_run_store_root
from fsq_agent.models import ConfigurationError, RunMetadata

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence


_RUNS = Path(".fsq/runs/windows")
_SUITES = Path(".fsq/suites")
_JOURNAL = ".artifact-publication.json"
_LEGACY_JOURNAL = ".workspace-publication.json"
_PRIVATE_INPUT_DIRECTORIES = {".fsq", ".git"}
_LIFECYCLE_ASSET_SUBDIRS = ("hooks", "scripts")
# Match the format minted by Execution's Run allocator before using a guest-supplied ID as a path component.
_ALLOCATED_RUN_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,59}-(?P<timestamp>[0-9]{8}T[0-9]{6}Z)-[a-f0-9]{6}")
_MAX_RUN_METADATA_BYTES = 64 * 1024


def _exception_facts(error: BaseException) -> dict[str, object]:
    facts: dict[str, object] = {"exception_type": type(error).__name__}
    if isinstance(error, OSError):
        for key in ("errno", "winerror"):
            value = getattr(error, key, None)
            if type(value) is int:
                facts[key] = value
    return facts


class _ArtifactFinalizationError(ApplicationError):
    def __init__(self, error: OSError, *, operation: str, path_category: str) -> None:
        normalized = normalize_application_error(error)
        super().__init__(
            code=normalized.code,
            category=normalized.category,
            message="Failed to finalize Windows Sandbox Run artifacts on the host.",
            action="Inspect the Run artifacts and check `fsq sandbox status` before retrying.",
            details={"operation": operation, "path_category": path_category, **_exception_facts(error)},
        )


@contextlib.contextmanager
def _artifact_io(diagnose_io: bool, operation: str, path_category: str) -> Iterator[None]:
    try:
        yield
    except OSError as exc:
        if not diagnose_io:
            raise
        raise _ArtifactFinalizationError(exc, operation=operation, path_category=path_category) from exc


def _redirected(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _mode(path: Path) -> int | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if _redirected(info):
        raise OSError("Redirected Windows Sandbox artifact path")
    return info.st_mode


def _directory(path: Path) -> bool:
    for component in (*reversed(path.parents), path):
        mode = _mode(component)
        if mode is None:
            return False
        if not stat.S_ISDIR(mode):
            raise OSError("Invalid Windows Sandbox artifact directory")
    return True


def _file(path: Path) -> bool:
    if not _directory(path.parent):
        return False
    mode = _mode(path)
    if mode is not None and not stat.S_ISREG(mode):
        raise OSError("Invalid Windows Sandbox artifact file")
    return mode is not None


def _corroborated_run_id(mirror: Path, run_id: str | None) -> str | None:
    if run_id is None or (match := _ALLOCATED_RUN_ID.fullmatch(run_id)) is None:
        return None
    metadata = mirror / _RUNS / run_id / "run.json"
    try:
        if not _file(metadata):
            return None
        with metadata.open("rb") as handle:
            raw = handle.read(_MAX_RUN_METADATA_BYTES + 1)
        if len(raw) > _MAX_RUN_METADATA_BYTES:
            return None
        parsed = json.loads(raw)
        if not isinstance(parsed, dict) or parsed.get("schema_version") != "fsq.run/v2":
            return None
        record = RunMetadata.model_validate(parsed)
    except (OSError, ValueError, TypeError, RecursionError):
        return None  # Corroboration never supersedes a harvest failure.
    if record.run_id == run_id and record.platform == "windows" and record.started_at is not None and record.started_at.strftime("%Y%m%dT%H%M%SZ") == match["timestamp"]:
        return run_id
    return None


def _validate_tree(root: Path) -> None:
    for path in root.iterdir():
        mode = _mode(path)
        if mode is not None and stat.S_ISDIR(mode):
            _validate_tree(path)
        elif mode is None or not stat.S_ISREG(mode):
            raise OSError("Invalid Windows Sandbox artifact")


def _check_roots(mirror: Path, host: Path, *, diagnose_io: bool = False) -> None:
    if any(not root.is_absolute() or ".." in root.parts for root in (mirror, host)):
        raise ValueError("Invalid Windows Sandbox artifact roots")
    if mirror.is_relative_to(host) or host.is_relative_to(mirror):
        raise ValueError("Windows Sandbox artifact staging overlaps the host Run store")
    with _artifact_io(diagnose_io, "artifact_install", "host_run_store"):
        _directory(host)
    with _artifact_io(diagnose_io, "artifact_copy", "artifact_mirror"):
        _directory(mirror)


def _replay_hooks(content: bytes, source: Path) -> tuple[str, ...]:
    try:
        case = FsqCaseLoader().load_text(content.decode("utf-8"), source)
    except (ConfigurationError, UnicodeError):
        # Preserve the selected input; the guest reports invalid Case content.
        return ()
    return tuple(action.value for hook in (*case.config.on_case_start, *case.config.on_case_complete) for action in hook.actions if action.action_name == "runCase")


def stage_case_tree(selected: Path, destination: Path, *, expected_case_sha256: str | None = None) -> None:
    """Copy the selected Case and relative runCase dependencies, never the project tree."""
    root = selected.parent
    pending = [selected]
    seen: set[Path] = set()
    while pending:
        requested = pending.pop()
        source = Path(os.path.normpath(requested))
        if source in seen or not source.is_relative_to(root):
            continue
        relative = source.relative_to(root)
        if source != selected and (not is_fsq_case_file(source) or any(part.casefold() in _PRIVATE_INPUT_DIRECTORIES for part in relative.parts)):
            continue
        seen.add(source)
        expected = expected_case_sha256 if source == selected else None
        content = _read_case_input(requested, expected)
        if content is None:
            if source == selected:
                raise FileNotFoundError("Missing Windows Sandbox replay source Case")
            continue
        target = destination / relative
        _directory(target.parent)
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as file:
            file.write(content)
        for hook in _replay_hooks(content, source):
            child = PureWindowsPath(hook.strip())
            if not child.anchor and all(":" not in part and not PureWindowsPath(part).is_reserved() for part in child.parts):
                pending.append(root.joinpath(*child.parts))


def _safe_resolve_asset_path(path: Path, *, label: str) -> Path:
    try:
        return path.resolve(strict=False)
    except (RuntimeError, OSError) as exc:
        raise ApplicationError(
            code=ApplicationErrorCode.CONFIGURATION_INVALID,
            category=ApplicationErrorCategory.CONFIGURATION,
            message=f"Project lifecycle asset path '{label}' could not be resolved safely.",
            action="Fix or remove the invalid symlink or path under fsq-tests/ and retry.",
        ) from exc


def _copy_contained_lifecycle_asset_tree(
    source_dir: Path,
    dest_dir: Path,
    *,
    boundary_root: Path,
    label: str,
    rel_prefix: str,
    staged: list[str],
    _visited: set[Path] | None = None,
) -> None:
    visited = _visited if _visited is not None else set()
    resolved_source = _safe_resolve_asset_path(source_dir, label=label)
    if not resolved_source.is_relative_to(boundary_root):
        raise ApplicationError(
            code=ApplicationErrorCode.CONFIGURATION_INVALID,
            category=ApplicationErrorCategory.CONFIGURATION,
            message=f"Project lifecycle asset path '{label}' must remain inside {boundary_root.name}.",
            action="Remove escaping symlinks or paths under fsq-tests/ and retry.",
        )
    if resolved_source in visited:
        return
    visited.add(resolved_source)
    dest_dir.mkdir(parents=True, exist_ok=True)
    for current_root, dir_names, file_names in os.walk(source_dir, followlinks=False):
        current_path = Path(current_root)
        rel_dir = current_path.relative_to(source_dir)
        target_dir = dest_dir / rel_dir
        target_dir.mkdir(parents=True, exist_ok=True)
        for dir_name in list(dir_names):
            if dir_name.casefold() in _PRIVATE_INPUT_DIRECTORIES:
                dir_names.remove(dir_name)
                continue
            candidate_dir = current_path / dir_name
            try:
                dir_info = candidate_dir.lstat()
            except OSError as exc:
                raise ApplicationError(
                    code=ApplicationErrorCode.CONFIGURATION_INVALID,
                    category=ApplicationErrorCategory.CONFIGURATION,
                    message=f"Project lifecycle asset directory '{label}' could not be inspected safely.",
                    action="Fix or remove the invalid directory under fsq-tests/ and retry.",
                ) from exc
            if _redirected(dir_info):
                resolved_dir = _safe_resolve_asset_path(candidate_dir, label=f"{label}/{dir_name}")
                if not resolved_dir.is_relative_to(boundary_root):
                    raise ApplicationError(
                        code=ApplicationErrorCode.CONFIGURATION_INVALID,
                        category=ApplicationErrorCategory.CONFIGURATION,
                        message=f"Project lifecycle asset symlink under '{label}' must not escape the project boundary.",
                        action="Remove escaping symlinks under fsq-tests/ and retry.",
                    )
                dir_names.remove(dir_name)
                if resolved_dir.is_dir():
                    child_rel = (Path(rel_prefix) / rel_dir / dir_name).as_posix()
                    _copy_contained_lifecycle_asset_tree(
                        resolved_dir,
                        target_dir / dir_name,
                        boundary_root=boundary_root,
                        label=label,
                        rel_prefix=child_rel,
                        staged=staged,
                        _visited=visited,
                    )
        for file_name in sorted(file_names):
            candidate_file = current_path / file_name
            resolved_file = _safe_resolve_asset_path(candidate_file, label=f"{label}/{file_name}")
            if not resolved_file.is_relative_to(boundary_root):
                raise ApplicationError(
                    code=ApplicationErrorCode.CONFIGURATION_INVALID,
                    category=ApplicationErrorCategory.CONFIGURATION,
                    message=f"Project lifecycle asset symlink under '{label}' must not escape the project boundary.",
                    action="Remove escaping symlinks under fsq-tests/ and retry.",
                )
            if resolved_file.is_file():
                shutil.copyfile(resolved_file, target_dir / file_name)
                staged.append((Path(rel_prefix) / rel_dir / file_name).as_posix())


def stage_project_lifecycle_assets(project_root: Path, destination: Path) -> tuple[str, ...]:
    """Copy existing fsq-tests/hooks and fsq-tests/scripts into the WSB guest workspace safely."""
    resolved_root = _safe_resolve_asset_path(project_root.expanduser(), label="project_root")
    fsq_tests_dir = resolved_root / "fsq-tests"
    if not fsq_tests_dir.exists() and not fsq_tests_dir.is_symlink():
        return ()
    resolved_fsq_tests = _safe_resolve_asset_path(fsq_tests_dir, label="fsq-tests")
    if not resolved_fsq_tests.is_relative_to(resolved_root) or not resolved_fsq_tests.is_dir():
        raise ApplicationError(
            code=ApplicationErrorCode.CONFIGURATION_INVALID,
            category=ApplicationErrorCategory.CONFIGURATION,
            message="Project path 'fsq-tests' must be a contained directory.",
            action="Fix or remove the invalid fsq-tests path and retry.",
        )
    staged: list[str] = []
    for subdir_name in _LIFECYCLE_ASSET_SUBDIRS:
        source_subdir = resolved_fsq_tests / subdir_name
        if not source_subdir.exists() and not source_subdir.is_symlink():
            continue
        label = f"fsq-tests/{subdir_name}"
        resolved_subdir = _safe_resolve_asset_path(source_subdir, label=label)
        if not resolved_subdir.is_relative_to(resolved_fsq_tests) or not resolved_subdir.is_dir():
            raise ApplicationError(
                code=ApplicationErrorCode.CONFIGURATION_INVALID,
                category=ApplicationErrorCategory.CONFIGURATION,
                message=f"Project lifecycle asset path '{label}' must be a contained directory.",
                action=f"Fix or remove the invalid {label} path and retry.",
            )
        _copy_contained_lifecycle_asset_tree(
            resolved_subdir,
            destination / "fsq-tests" / subdir_name,
            boundary_root=resolved_subdir,
            label=label,
            rel_prefix=label,
            staged=staged,
        )
    return tuple(staged)


def _read_case_input(source: Path, expected_sha256: str | None) -> bytes | None:
    try:
        content = source.read_bytes() if _file(source) else None
    except OSError:
        if expected_sha256 is None:
            raise
        content = None
    if expected_sha256 is not None and (content is None or sha256(content).hexdigest() != expected_sha256):
        raise ApplicationError(
            code=ApplicationErrorCode.RUN_SOURCE_CHANGED,
            category=ApplicationErrorCategory.CONFIGURATION,
            message="Case source changed after it was selected for replay.",
            action="Review the current Case and submit a new request.",
        )
    return content


def record_artifacts(lease_root: Path, mirror: Path, host: Path, *, path_rebases: Sequence[tuple[str, Path]] = ()) -> None:
    """Persist host-owned recovery intent before starting a guest invocation."""
    relative = mirror.relative_to(lease_root)
    if not relative.parts or ".." in relative.parts:
        raise ValueError("Invalid Windows Sandbox artifact journal paths")
    _check_roots(mirror, host)
    if not _directory(mirror) or any(mirror.iterdir()):
        raise OSError("Windows Sandbox artifact staging must be empty")
    descriptor = {"mirror": relative.as_posix(), "host": str(host), "path_rebases": [(guest, str(path)) for guest, path in path_rebases]}
    _write_journal(lease_root / _JOURNAL, descriptor, create_only=True)


def _write_journal(path: Path, descriptor: dict[str, object], *, create_only: bool = False) -> None:
    fd, name = tempfile.mkstemp(prefix=".artifact-publication-", dir=path.parent)
    temp = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump(descriptor, file)
            file.flush()
            os.fsync(file.fileno())
        if create_only:
            os.link(temp, path)
        else:
            temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def _same_tree(source: Path, destination: Path) -> bool:
    if not _directory(destination):
        return False
    _validate_tree(destination)
    source_entries = {path.name: path for path in source.iterdir()}
    destination_entries = {path.name: path for path in destination.iterdir()}
    if source_entries.keys() != destination_entries.keys():
        return False
    return all(
        _same_tree(path, destination_entries[name]) if path.is_dir() else destination_entries[name].is_file() and filecmp.cmp(path, destination_entries[name], shallow=False)
        for name, path in source_entries.items()
    )


def _copy_artifact_tree(source: Path, destination: Path, copy_file: Callable[[str, str], object]) -> None:
    """Copy a validated tree without copytree's string-only aggregation of nested I/O errors."""
    destination.mkdir()
    with os.scandir(source) as entries:
        for entry in entries:
            info = entry.stat(follow_symlinks=False)
            if _redirected(info):
                raise OSError("Redirected Windows Sandbox artifact path")
            target = destination / entry.name
            if stat.S_ISDIR(info.st_mode):
                _copy_artifact_tree(source / entry.name, target, copy_file)
            elif stat.S_ISREG(info.st_mode):
                copy_file(entry.path, str(target))
            else:
                raise OSError("Invalid Windows Sandbox artifact")
    try:
        shutil.copystat(source, destination)
    except OSError as exc:
        # Match copytree's best-effort Windows directory metadata copy, not file or directory creation.
        if getattr(exc, "winerror", None) is None:
            raise


def _transient_install_error(error: OSError) -> bool:
    return sys.platform == "win32" and getattr(error, "winerror", None) in (5, 32, 33)


def _wait_for_install_retry(deadline: float | None) -> float | None:
    now = time.monotonic()
    if deadline is None:
        deadline = now + 2.0
    if now >= deadline:
        return None
    time.sleep(min(0.25, deadline - now))
    return deadline


def _already_published(staged: Path, target: Path) -> bool:
    if not _directory(target):
        return False
    if _same_tree(staged, target):
        return True  # Recovery after a crash following publication.
    raise FileExistsError("A Windows Sandbox artifact identity already exists on the host")


def _install_artifact(staged: Path, target: Path) -> None:
    deadline: float | None = None
    while not _already_published(staged, target):
        try:
            staged.rename(target)
        except OSError as exc:
            if not _transient_install_error(exc):
                raise
            # Access denied can also mean the destination appeared during rename.
            if _already_published(staged, target):
                return
            deadline = _wait_for_install_retry(deadline)
            if deadline is None:
                raise
        else:
            return


def _cleanup_publication(temporary: tempfile.TemporaryDirectory[str], directory: Path) -> None:
    deadline: float | None = None
    failure: OSError | None = None
    while True:
        try:
            temporary.cleanup()
            # After a failure cleanup() can return without removal: it detached
            # the finalizer and its existence probe treats access errors as absence.
            if failure is None or _mode(directory) is None:
                return
        except OSError as exc:
            failure = exc
        if not _transient_install_error(failure):
            raise failure
        deadline = _wait_for_install_retry(deadline)
        if deadline is None:
            raise failure


def _publish_directories(
    mirror: Path,
    host: Path,
    relative: Path,
    copy_file: Callable[[str, str], object],
    *,
    verify_legacy_identity: bool = False,
    diagnose_io: bool = False,
) -> None:
    category = "run_artifacts" if relative == _RUNS else "suite_artifacts"

    source = mirror / relative
    with _artifact_io(diagnose_io, "artifact_copy", category):
        if not _directory(source):
            return
        destination = host / relative
        with _artifact_io(diagnose_io, "artifact_install", category):
            _directory(destination)
            destination.mkdir(parents=True, exist_ok=True)
        for item in source.iterdir():
            mode = _mode(item)
            if mode is None or not stat.S_ISDIR(mode):
                continue
            if not diagnose_io:
                _validate_tree(item)
            if verify_legacy_identity:
                _validate_legacy_identity(item, runs=relative == _RUNS)
            target = destination / item.name
            with _artifact_io(diagnose_io, "artifact_install", category):
                temporary = tempfile.TemporaryDirectory(prefix=".wsb-publication-", dir=destination)
                publication = Path(temporary.name)
            primary: _ArtifactFinalizationError | None = None
            try:
                staged = publication / "artifact"
                if diagnose_io:
                    with _artifact_io(True, "artifact_copy", category):
                        _copy_artifact_tree(item, staged, copy_file)
                else:
                    shutil.copytree(item, staged, copy_function=copy_file)
                with _artifact_io(diagnose_io, "artifact_install", category):
                    _install_artifact(staged, target)
            except _ArtifactFinalizationError as exc:
                primary = exc
                raise
            finally:
                try:
                    with _artifact_io(diagnose_io, "artifact_install", category):
                        _cleanup_publication(temporary, publication)
                except _ArtifactFinalizationError as cleanup:
                    if primary is None:
                        raise
                    primary.details["temporary_cleanup_failure"] = cleanup.details


def _validate_legacy_identity(directory: Path, *, runs: bool) -> None:
    metadata = directory / ("run.json" if runs else "suite-result.json")
    identity = "run_id" if runs else "suite_id"
    if _file(metadata):
        record = json.loads(metadata.read_text(encoding="utf-8"))
        if not isinstance(record, dict) or record.get(identity) != directory.name or record.get("platform") != "windows":
            raise ValueError("Invalid managed Quick Test artifact identity")


def clear_artifact_mirror(mirror: Path) -> None:
    """Empty our mapped directory without replacing it or following redirects."""
    if not mirror.is_absolute() or mirror == Path(mirror.anchor) or ".." in mirror.parts:
        raise ValueError("Invalid Windows Sandbox artifact mirror")
    deadline: float | None = None
    while True:
        try:
            if not _directory(mirror):
                return
            for child in mirror.iterdir():
                info = child.lstat()
                if stat.S_ISDIR(info.st_mode):
                    if _redirected(info):
                        child.rmdir()  # A Windows junction; remove the link itself.
                    else:
                        shutil.rmtree(child)
                else:
                    child.unlink()
        except OSError as exc:
            if sys.platform != "win32" or getattr(exc, "winerror", None) not in (32, 33):
                raise
            now = time.monotonic()
            if deadline is None:
                deadline = now + 2.0
            if now >= deadline:
                raise
            # A failed rmtree may have removed some entries. Recheck the root
            # and enumerate the remaining contents, not the original inventory.
            time.sleep(min(0.25, deadline - now))
        else:
            return


def harvest_artifacts(
    lease_root: Path,
    *,
    rebase_artifact: Callable[[Path, Path, Sequence[tuple[str, Path]], dict[str, object] | None], None] | None = None,
    suite_exports: dict[str, object] | None = None,
    diagnose_io: bool = False,
) -> None:
    """Publish recoverable artifacts after the invocation or Sandbox has stopped."""
    journal = lease_root / _JOURNAL
    if not _file(journal):
        return
    descriptor = json.loads(journal.read_text(encoding="utf-8"))
    relative = Path(descriptor["mirror"])
    host = Path(descriptor["host"])
    if relative.anchor or not relative.parts or ".." in relative.parts or not host.is_absolute():
        raise ValueError("Invalid Windows Sandbox artifact recovery descriptor")
    mirror = lease_root / relative
    _check_roots(mirror, host, diagnose_io=diagnose_io)
    path_rebases = [(guest, Path(path)) for guest, path in descriptor["path_rebases"]]
    if suite_exports is not None:
        # A retry after a partial host harvest must project exactly the same bytes.
        descriptor["suite_exports"] = suite_exports
        _write_journal(journal, descriptor)
    export_projection = descriptor.get("suite_exports")

    def copy_file(source: str, destination: str) -> None:
        if rebase_artifact is None:
            shutil.copy2(source, destination)
        else:
            rebase_artifact(Path(source), Path(destination), path_rebases, export_projection)

    for relative in (_RUNS, _SUITES):
        _publish_directories(mirror, host, relative, copy_file, diagnose_io=diagnose_io)
    with _artifact_io(diagnose_io, "journal_unlink", "publication_journal"):
        journal.unlink()
    with _artifact_io(diagnose_io, "mirror_clear", "artifact_mirror"):
        clear_artifact_mirror(mirror)


def harvest_legacy_quick_test_artifacts(lease_root: Path, *, user_root: Path) -> None:
    """Recover evidence from the original managed Quick Test layout, never a project."""
    journal = lease_root / _LEGACY_JOURNAL
    if not _file(journal):
        return
    descriptor = json.loads(journal.read_text(encoding="utf-8"))
    if descriptor["mirror"] == "case-workspace":
        return  # The former project-specific mirror is outside unified history.
    if descriptor["mirror"] != "quick-workspace" or Path(descriptor["host"]) != user_root / "quick-test":
        raise ValueError("Invalid managed Quick Test recovery identity")
    try:
        host = resolve_run_store_root(user_root)
    except ConfigurationError as exc:
        raise ValueError("Invalid managed Quick Test recovery destination") from exc
    mirror = lease_root / "quick-workspace"
    _check_roots(mirror, host)
    for relative in (_RUNS, _SUITES):
        _publish_directories(mirror, host, relative, shutil.copy2, verify_legacy_identity=True)
    journal.unlink()
