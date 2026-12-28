# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from __future__ import annotations

import shlex
from pathlib import Path, PurePosixPath, PureWindowsPath

from fsq_agent.case_dsl._loader import FsqCaseLoader
from fsq_agent.models import ConfigurationError, FsqCase

_HOOKS_PREFIX = "@hooks/"
_SCRIPT_EXTENSIONS = (".ps1", ".sh", ".bat", ".cmd", ".py")
_INLINE_CODE_FLAGS = frozenset({"-c", "-command", "/c", "/k", "-e"})


def _resolve_project_root(case_path: Path, *, project_root: Path | None = None, cases_dir: Path | None = None) -> Path:
    if project_root is not None:
        return project_root.resolve()
    start = case_path.parent.resolve()
    for directory in (start, *start.parents):
        if (directory / "fsq.yaml").is_file():
            return directory
        if directory.name == "fsq-tests":
            return directory.parent
        if (directory / ".git").exists():
            return directory
    return (cases_dir or start).resolve()


def _is_unsafe_relative_path(raw: str) -> bool:
    if not raw or raw.startswith("~"):
        return True
    if PurePosixPath(raw).is_absolute():
        return True
    win = PureWindowsPath(raw)
    if win.is_absolute() or bool(win.drive) or raw.startswith("\\\\"):
        return True
    posix_parts = PurePosixPath(raw.replace("\\", "/")).parts
    win_parts = PureWindowsPath(raw).parts
    return ".." in posix_parts or ".." in win_parts


def _assert_contained_no_symlink_escape(root_dir: Path, candidate: Path, *, field_path: list[str], label: str) -> Path:
    resolved_root = root_dir.resolve()
    probe = candidate
    while True:
        if probe.is_symlink() or probe.exists():
            try:
                resolved_probe = probe.resolve(strict=False)
            except OSError as exc:
                raise ConfigurationError(
                    f"Unable to resolve {label} path.",
                    context={"code": "case.hook_path_escape", "field_path": field_path},
                ) from exc
            if not resolved_probe.is_relative_to(resolved_root):
                raise ConfigurationError(
                    f"{label} escapes containment root via symlink.",
                    context={"code": "case.hook_path_escape", "field_path": field_path},
                )
        if probe == resolved_root or probe.parent == probe:
            break
        probe = probe.parent
    resolved_candidate = candidate.resolve(strict=False)
    if not resolved_candidate.is_relative_to(resolved_root):
        raise ConfigurationError(
            f"{label} escapes containment root.",
            context={"code": "case.hook_path_escape", "field_path": field_path},
        )
    return resolved_candidate


def _resolve_hooks_root(project_root: Path, *, field_path: list[str]) -> Path:
    resolved_project = project_root.resolve()
    fsq_tests_dir = _assert_contained_no_symlink_escape(resolved_project, resolved_project / "fsq-tests", field_path=field_path, label="fsq-tests directory")
    return _assert_contained_no_symlink_escape(resolved_project, fsq_tests_dir / "hooks", field_path=field_path, label="fsq-tests/hooks directory")


def _extract_shell_script_tokens(command: str) -> list[str]:
    try:
        tokens = shlex.split(command, posix=True)
    except ValueError:
        tokens = command.split()
    candidates: list[str] = []
    skip_next = False
    for token in tokens:
        if skip_next:
            skip_next = False
            continue
        lower = token.casefold()
        if lower in _INLINE_CODE_FLAGS:
            skip_next = True
            continue
        if token.startswith(_HOOKS_PREFIX):
            candidates.append(token)
            continue
        if token.startswith("-") or lower.startswith(("http://", "https://")):
            continue
        if token.startswith(("./", "../", ".\\", "..\\")) or lower.endswith(_SCRIPT_EXTENSIONS):
            candidates.append(token)
    return candidates


def _validate_shell_token(token: str, *, project_root: Path, field_path: list[str]) -> None:
    if token.startswith(_HOOKS_PREFIX):
        rel = token[len(_HOOKS_PREFIX) :]
        if _is_unsafe_relative_path(rel):
            raise ConfigurationError(
                f"Shell hook path escapes fsq-tests/hooks/: {token}",
                context={"code": "case.hook_path_escape", "field_path": field_path},
            )
        hooks_root = _resolve_hooks_root(project_root, field_path=field_path)
        candidate = _assert_contained_no_symlink_escape(hooks_root, hooks_root / rel.replace("\\", "/"), field_path=field_path, label="Shell hook script")
        if not candidate.is_file():
            raise ConfigurationError(
                f"Referenced shell hook script not found: {token}",
                context={"code": "case.hook_not_found", "field_path": field_path},
            )
        return

    if _is_unsafe_relative_path(token):
        raise ConfigurationError(
            f"Shell hook script path must remain contained within project root: {token}",
            context={"code": "case.hook_path_escape", "field_path": field_path},
        )
    resolved_project = project_root.resolve()
    candidate = _assert_contained_no_symlink_escape(resolved_project, resolved_project / token.replace("\\", "/"), field_path=field_path, label="Shell hook script")
    if not candidate.is_file():
        raise ConfigurationError(
            f"Referenced shell hook script not found: {token}",
            context={"code": "case.hook_not_found", "field_path": field_path},
        )


def validate_case_lifecycle_references(
    case: FsqCase,
    *,
    project_root: Path | None = None,
    cases_dir: Path | None = None,
) -> None:
    """Statically validate @hooks/ references, runShell script paths, containment, and runCase cycles."""
    resolved_project = _resolve_project_root(case.path, project_root=project_root, cases_dir=cases_dir)
    containment_root = (cases_dir or resolved_project).resolve()
    loader = FsqCaseLoader()

    def _walk(current_case: FsqCase, stack: tuple[Path, ...]) -> None:
        current_resolved = current_case.path.resolve()
        if current_resolved in stack:
            raise ConfigurationError(
                "Recursive lifecycle hook runCase detected.",
                context={"code": "case.hook_cycle", "field_path": ["onCaseStart"], "chain": [str(p) for p in (*stack, current_resolved)]},
            )
        next_stack = (*stack, current_resolved)
        for phase_name, hooks in (("onCaseStart", current_case.config.on_case_start), ("onCaseComplete", current_case.config.on_case_complete)):
            for hook_index, hook in enumerate(hooks):
                for action in hook.actions:
                    field_path = [phase_name, str(hook_index), action.action_name]
                    if action.action_name == "runShell":
                        for token in _extract_shell_script_tokens(action.value):
                            _validate_shell_token(token, project_root=resolved_project, field_path=field_path)
                        continue

                    raw_target = action.value.strip()
                    if raw_target.startswith(_HOOKS_PREFIX):
                        rel = raw_target[len(_HOOKS_PREFIX) :]
                        if _is_unsafe_relative_path(rel):
                            raise ConfigurationError(
                                f"Lifecycle hook path escapes fsq-tests/hooks/: {raw_target}",
                                context={"code": "case.hook_path_escape", "field_path": field_path},
                            )
                        hooks_root = _resolve_hooks_root(resolved_project, field_path=field_path)
                        candidate = _assert_contained_no_symlink_escape(hooks_root, hooks_root / rel.replace("\\", "/"), field_path=field_path, label="Lifecycle hook Case")
                        if not candidate.is_file():
                            raise ConfigurationError(
                                f"Referenced lifecycle hook Case not found: {raw_target}",
                                context={"code": "case.hook_not_found", "field_path": field_path},
                            )
                        if candidate in next_stack:
                            raise ConfigurationError(
                                "Recursive lifecycle hook runCase detected.",
                                context={"code": "case.hook_cycle", "field_path": field_path, "chain": [str(p) for p in (*next_stack, candidate)]},
                            )
                        _walk(loader.load_case(candidate), next_stack)
                    else:
                        if _is_unsafe_relative_path(raw_target):
                            raise ConfigurationError(
                                f"Lifecycle hook path escapes containment root: {raw_target}",
                                context={"code": "case.hook_path_escape", "field_path": field_path},
                            )
                        rel_normalized = raw_target.replace("\\", "/")
                        search_roots = [current_case.path.parent.resolve()]
                        if containment_root not in search_roots:
                            search_roots.append(containment_root)
                        resolved_target: Path | None = None
                        for base in search_roots:
                            candidate = base / rel_normalized
                            if candidate.is_symlink() or candidate.exists():
                                resolved_target = _assert_contained_no_symlink_escape(containment_root, candidate, field_path=field_path, label="Lifecycle hook Case")
                                break
                        if resolved_target is not None and resolved_target.is_file():
                            if resolved_target in next_stack:
                                raise ConfigurationError(
                                    "Recursive lifecycle hook runCase detected.",
                                    context={"code": "case.hook_cycle", "field_path": field_path, "chain": [str(p) for p in (*next_stack, resolved_target)]},
                                )
                            _walk(loader.load_case(resolved_target), next_stack)

    _walk(case, ())
