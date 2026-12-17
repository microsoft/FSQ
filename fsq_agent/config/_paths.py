# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from pathlib import Path

from fsq_agent.config._settings import Settings
from fsq_agent.models import ConfigurationError


def _resolve_path(path: Path, base_dir: Path) -> Path:
    expanded = path.expanduser()
    if expanded.is_absolute():
        return expanded.resolve()
    return (base_dir / expanded).resolve()


def _user_config_root(value: str | Path | None) -> Path:
    return Path(value).expanduser() if value is not None else Path.home() / ".fsq"


def resolve_run_store_root(user_config_root: str | Path | None = None) -> Path:
    """Return the dedicated user Run store without initializing any directories."""
    try:
        base = _user_config_root(user_config_root).absolute()
        root = base / "quick-test"
        fsq = root / ".fsq"
        runs = fsq / "runs"
        paths = (root, fsq, runs, fsq / "suites", *(runs / name for name in ("android", "web", "windows", "macos", "ios")))
        unsafe = (
            not base.is_absolute()
            or ".." in base.parts
            or any(path.is_symlink() or path.resolve() != path or (path.exists() and not path.is_dir()) for path in (*reversed(base.parents), base, *paths))
        )
    except (OSError, RuntimeError) as exc:
        raise ConfigurationError("Run storage is unavailable.") from exc
    if unsafe:
        raise ConfigurationError("Run storage must use contained regular directories.")
    return root


def _ensure_inside(path: Path, root: Path, message: str) -> None:
    if root not in (path, *path.parents):
        raise ConfigurationError(message, context={"path": str(path), "root": str(root)})


def resolve_runtime_paths(settings: Settings, base_dir: Path | None = None) -> None:
    config_base = (base_dir or Path.cwd()).expanduser().resolve()
    root = settings.workspace.root_dir
    workspace_root = (config_base / ".fsq-agent-workspace").resolve() if root is None else _resolve_path(root, config_base)
    if workspace_root.exists() and not workspace_root.is_dir():
        raise ConfigurationError("Workspace root must be a directory.", context={"workspace": str(workspace_root)})
    settings.workspace.root_dir = workspace_root

    output_root = _resolve_path(settings.output.root_dir, workspace_root)
    _ensure_inside(output_root, workspace_root, "Output root must be inside the fsq-agent workspace.")
    settings.output.root_dir = output_root

    runs_dir = settings.output.runs_dir
    settings.output.runs_dir = (output_root / runs_dir).resolve() if not runs_dir.is_absolute() else runs_dir.expanduser().resolve()
    _ensure_inside(settings.output.runs_dir, output_root, "Output runs directory must be inside output root.")

    settings.cases.dir = _resolve_path(settings.cases.dir, workspace_root)
    knowledge = settings.agent_context.knowledge
    knowledge.root_dir = _resolve_path(knowledge.root_dir, config_base)
    knowledge.skills.dir = _resolve_path(knowledge.skills.dir, knowledge.root_dir)
    if knowledge.pre_plan.dir is not None:
        knowledge.pre_plan.dir = _resolve_path(knowledge.pre_plan.dir, knowledge.root_dir)

    prompt = settings.agent_runtime.prompt
    if prompt.agent_template_path is not None:
        prompt.agent_template_path = _resolve_path(prompt.agent_template_path, config_base)
    if prompt.task_template_path is not None:
        prompt.task_template_path = _resolve_path(prompt.task_template_path, config_base)
