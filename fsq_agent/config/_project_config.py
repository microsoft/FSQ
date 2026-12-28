# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from __future__ import annotations

from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from collections.abc import Sequence

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from fsq_agent.config._yaml import _UniqueKeyLoader
from fsq_agent.models import (
    CaseLifecycleSettings,
    ConfigurationError,
    ExternalPopupSettings,
    FsqIsolationMode,
    validate_runtime_secret_name,
)

ProjectPlatformName = Literal["windows", "macos", "android", "ios", "web"]


def _reject_control_chars(value: str, *, field_name: str) -> str:
    stripped = value.strip()
    if not stripped:
        raise ValueError(f"{field_name} must not be blank.")
    if any(ord(char) < 32 or ord(char) == 127 for char in stripped):
        raise ValueError(f"{field_name} must not contain control characters.")
    return stripped


def _is_absolute_or_tilde(raw: str) -> bool:
    if raw.startswith("~"):
        return True
    if PurePosixPath(raw).is_absolute():
        return True
    win = PureWindowsPath(raw)
    return win.is_absolute() or bool(win.drive) or raw.startswith("\\\\")


def _has_parent_traversal(raw: str) -> bool:
    posix_parts = PurePosixPath(raw.replace("\\", "/")).parts
    win_parts = PureWindowsPath(raw).parts
    return ".." in posix_parts or ".." in win_parts


def _looks_like_path(raw: str) -> bool:
    lower = raw.casefold()
    return "/" in raw or "\\" in raw or raw.startswith(".") or lower.endswith((".exe", ".app", ".ipa", ".apk", ".bat", ".cmd", ".msi"))


def _validate_contained_relative_path(root_dir: Path, raw: str) -> Path:
    if _is_absolute_or_tilde(raw):
        raise ConfigurationError(
            "Project fsq.yaml must not contain absolute or home-relative paths.",
            context={"field": "app", "reason": "absolute_path_forbidden"},
        )
    if _has_parent_traversal(raw):
        raise ConfigurationError(
            "Project fsq.yaml relative path must not escape the project root.",
            context={"field": "app", "reason": "path_traversal"},
        )
    resolved_root = root_dir.resolve()
    normalized_rel = raw.replace("\\", "/")
    candidate = resolved_root / normalized_rel
    # Check existing components and final target for symlink escape.
    probe = candidate
    while True:
        if probe.is_symlink() or probe.exists():
            try:
                resolved_probe = probe.resolve(strict=False)
            except OSError as exc:
                raise ConfigurationError(
                    "Unable to resolve relative path in fsq.yaml.",
                    context={"field": "app", "reason": "path_resolution_failed"},
                ) from exc
            if not resolved_probe.is_relative_to(resolved_root):
                raise ConfigurationError(
                    "Project fsq.yaml path escapes the project root via symlink.",
                    context={"field": "app", "reason": "symlink_escape"},
                )
        if probe == resolved_root or probe.parent == probe:
            break
        probe = probe.parent
    resolved_candidate = candidate.resolve(strict=False)
    if not resolved_candidate.is_relative_to(resolved_root):
        raise ConfigurationError(
            "Project fsq.yaml relative path must remain inside the project root.",
            context={"field": "app", "reason": "path_escape"},
        )
    return resolved_candidate


def merge_launch_args(
    platform_args: Sequence[str] | None = None,
    hook_args: Sequence[str] | None = None,
    step_args: Sequence[str] | None = None,
) -> list[str]:
    """Merge launch arguments across platform, hook, and step layers.

    Rules:
    - ``--flag`` arguments are deduplicated across layers in ``platform -> hook -> step``
      order; for ``--key=value`` forms, a more specific layer overrides the earlier value
      for the same ``--key`` in place.
    - Non-``--`` positional startup arguments (such as startup URLs) are overridden by
      specificity: ``step > hook > platform``.
    """
    flag_order: list[str] = []
    flag_values: dict[str, str] = {}
    winning_positionals: list[str] = []

    for layer in (platform_args, hook_args, step_args):
        if not layer:
            continue
        layer_positionals: list[str] = []
        for raw in layer:
            arg = raw.strip()
            if not arg:
                continue
            if arg.startswith("--"):
                key = arg.split("=", 1)[0] if "=" in arg else arg
                if key not in flag_values:
                    flag_order.append(key)
                flag_values[key] = arg
            elif arg not in layer_positionals:
                layer_positionals.append(arg)
        if layer_positionals:
            winning_positionals = layer_positionals

    return [*(flag_values[key] for key in flag_order), *winning_positionals]


class ProjectPlatformConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, populate_by_name=True)

    app: str | None = None
    sandbox: Literal["wsb"] | None = None
    url: str | None = None
    target_id: str | None = None
    external_popups: ExternalPopupSettings | None = None
    isolation: FsqIsolationMode | None = None
    launch_args: list[str] = Field(default_factory=list, alias="launchArgs", max_length=64)
    case_lifecycle: CaseLifecycleSettings | None = Field(default=None, alias="caseLifecycle")

    @field_validator("app", "url", "target_id")
    @classmethod
    def validate_nonblank_text(cls, value: str | None, info) -> str | None:
        if value is None:
            return None
        return _reject_control_chars(value, field_name=info.field_name)

    @field_validator("launch_args")
    @classmethod
    def validate_launch_args(cls, value: list[str]) -> list[str]:
        return [_reject_control_chars(item, field_name="launch_args") for item in value]


class _ProjectConfigYaml(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    secret_env: list[str] = Field(default_factory=list, max_length=64)
    windows: ProjectPlatformConfig | None = None
    macos: ProjectPlatformConfig | None = None
    android: ProjectPlatformConfig | None = None
    ios: ProjectPlatformConfig | None = None
    web: ProjectPlatformConfig | None = None

    @field_validator("secret_env")
    @classmethod
    def validate_secret_env(cls, value: list[str]) -> list[str]:
        return list(dict.fromkeys(validate_runtime_secret_name(item) for item in value))

    @model_validator(mode="after")
    def validate_platform_fields(self) -> _ProjectConfigYaml:
        if self.windows is not None:
            if self.windows.url is not None:
                raise ValueError("windows.url is not supported in fsq.yaml.")
            if self.windows.target_id is not None:
                raise ValueError("windows.target_id is not supported in fsq.yaml.")
        if self.macos is not None:
            if self.macos.sandbox is not None:
                raise ValueError("macos.sandbox is not supported in fsq.yaml.")
            if self.macos.url is not None:
                raise ValueError("macos.url is not supported in fsq.yaml.")
            if self.macos.target_id is not None:
                raise ValueError("macos.target_id is not supported in fsq.yaml.")
            if self.macos.external_popups is not None:
                raise ValueError("macos.external_popups is not supported in fsq.yaml.")
        if self.android is not None:
            if self.android.sandbox is not None:
                raise ValueError("android.sandbox is not supported in fsq.yaml.")
            if self.android.url is not None:
                raise ValueError("android.url is not supported in fsq.yaml.")
            if self.android.external_popups is not None:
                raise ValueError("android.external_popups is not supported in fsq.yaml.")
        if self.ios is not None:
            if self.ios.sandbox is not None:
                raise ValueError("ios.sandbox is not supported in fsq.yaml.")
            if self.ios.url is not None:
                raise ValueError("ios.url is not supported in fsq.yaml.")
            if self.ios.external_popups is not None:
                raise ValueError("ios.external_popups is not supported in fsq.yaml.")
        if self.web is not None:
            if self.web.app is not None:
                raise ValueError("web.app is not supported in fsq.yaml.")
            if self.web.sandbox is not None:
                raise ValueError("web.sandbox is not supported in fsq.yaml.")
            if self.web.external_popups is not None:
                raise ValueError("web.external_popups is not supported in fsq.yaml.")
        return self


class ProjectConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    root_dir: Path
    config_path: Path
    secret_env: list[str] = Field(default_factory=list)
    windows: ProjectPlatformConfig | None = None
    macos: ProjectPlatformConfig | None = None
    android: ProjectPlatformConfig | None = None
    ios: ProjectPlatformConfig | None = None
    web: ProjectPlatformConfig | None = None

    def platform_config(self, platform: ProjectPlatformName) -> ProjectPlatformConfig | None:
        return getattr(self, platform)

    def resolve_app_path(self, raw: str) -> Path:
        return _validate_contained_relative_path(self.root_dir, raw)


def _discover_project_config_path(start_dir: Path) -> Path | None:
    current = start_dir.resolve()
    if current.is_file():
        current = current.parent
    for directory in (current, *current.parents):
        candidate = directory / "fsq.yaml"
        if candidate.is_symlink() or candidate.exists():
            return candidate
        if (directory / ".git").exists():
            break
    return None


def load_project_config(start_dir: str | Path | None = None) -> ProjectConfig | None:
    """Discover and validate optional project-root fsq.yaml walking upward to .git or filesystem root."""
    base = Path.cwd() if start_dir is None else Path(start_dir)
    config_path = _discover_project_config_path(base)
    if config_path is None:
        return None
    root_dir = config_path.parent.resolve()
    if config_path.is_symlink():
        resolved_config = config_path.resolve(strict=False)
        if not resolved_config.is_relative_to(root_dir):
            raise ConfigurationError(
                "Project fsq.yaml symlink must remain inside the project root.",
                context={"path": str(config_path), "reason": "symlink_escape"},
            )
    if not config_path.is_file():
        raise ConfigurationError(
            "Project fsq.yaml must be a regular file.",
            context={"path": str(config_path), "reason": "not_a_file"},
        )
    try:
        raw_text = config_path.read_text(encoding="utf-8")
        raw_data = yaml.load(raw_text, Loader=_UniqueKeyLoader)  # noqa: S506 -- SafeLoader subclass rejects duplicate keys.
    except (OSError, UnicodeError, yaml.YAMLError, ConfigurationError) as exc:
        raise ConfigurationError(
            f"Invalid project configuration in {config_path.name}.",
            context={"path": str(config_path)},
        ) from exc
    if raw_data is None:
        raw_data = {}
    if not isinstance(raw_data, dict):
        raise ConfigurationError(
            "Project fsq.yaml root must be a YAML mapping.",
            context={"path": str(config_path)},
        )
    try:
        parsed = _ProjectConfigYaml.model_validate(raw_data)
    except ValidationError as exc:
        raise ConfigurationError(
            f"Invalid project configuration in {config_path.name}.",
            context={"path": str(config_path), "errors": exc.errors(include_input=False, include_context=False, include_url=False)},
        ) from exc

    for platform_name in ("windows", "macos", "android", "ios"):
        entry = getattr(parsed, platform_name)
        if entry is None or entry.app is None:
            continue
        if _is_absolute_or_tilde(entry.app) or _has_parent_traversal(entry.app) or _looks_like_path(entry.app) or (root_dir / entry.app).is_symlink():
            _validate_contained_relative_path(root_dir, entry.app)

    return ProjectConfig(
        root_dir=root_dir,
        config_path=config_path.resolve(),
        secret_env=list(parsed.secret_env),
        windows=parsed.windows,
        macos=parsed.macos,
        android=parsed.android,
        ios=parsed.ios,
        web=parsed.web,
    )
