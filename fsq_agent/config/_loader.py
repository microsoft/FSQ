# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from fsq_agent.config._paths import _user_config_root, resolve_runtime_paths
from fsq_agent.config._settings import Settings
from fsq_agent.config._user_provider import refresh_provider_settings
from fsq_agent.config._user_secrets import load_user_runtime_secrets
from fsq_agent.models import PROVIDER_SPECS, ConfigurationError, RuntimeSecretSettings, resolve_provider_auth_mode, web_executable_matches_channel

DEFAULT_CONFIG_PATHS = (Path("config.yaml"), Path("config.yml"))
_PLATFORM_CONFIG_FILENAMES = {
    "android": "config.android.yaml",
    "web": "config.web.yaml",
    "windows": "config.windows.yaml",
    "macos": "config.macos.yaml",
    "ios": "config.ios.yaml",
}

WEB_CHANNEL_EXECUTABLE_NAMES = {
    "chromium": {"chromium", "chromium.exe", "chromium-browser"},
    "chrome": {"chrome", "chrome.exe", "google chrome", "google-chrome", "google-chrome-stable"},
    "chrome-beta": {"chrome", "chrome.exe", "google chrome beta", "google-chrome-beta"},
    "chrome-dev": {"chrome", "chrome.exe", "google chrome dev", "google-chrome-unstable"},
    "chrome-canary": {"chrome", "chrome.exe", "google chrome canary"},
    "msedge": {"msedge", "msedge.exe", "microsoft edge"},
    "msedge-beta": {"msedge", "msedge.exe", "microsoft edge beta"},
    "msedge-dev": {"msedge", "msedge.exe", "microsoft edge dev"},
    "msedge-canary": {"msedge", "msedge.exe", "microsoft edge canary"},
}


def _is_macos_app_bundle_or_executable(path: Path) -> bool:
    return (path.is_dir() and path.suffix.casefold() == ".app") or (path.is_file() and (os.name == "nt" or os.access(path, os.X_OK)))


def _is_ios_app_bundle_or_ipa(path: Path) -> bool:
    expanded = path.expanduser()
    if not expanded.is_absolute() or "." in expanded.parts or ".." in expanded.parts:
        return False
    suffix = expanded.suffix.casefold()
    if suffix not in {".app", ".ipa"}:
        return False
    current = Path(expanded.anchor)
    try:
        if current.is_symlink():
            return False
        for part in expanded.parts[1:]:
            current /= part
            if current.is_symlink():
                return False
        if suffix == ".app":
            plist = expanded / "Info.plist"
            return expanded.is_dir() and not plist.is_symlink() and plist.is_file() and os.access(plist, os.R_OK)
        return expanded.is_file() and os.access(expanded, os.R_OK)
    except OSError:
        return False


def _package_config_root() -> Path:
    return Path(__file__).resolve().parent


def _package_skill_root() -> Path:
    return (Path(__file__).resolve().parents[1] / "resources" / "skills").resolve()


def _is_package_platform_config(path: Path) -> bool:
    resolved_path = path.expanduser().resolve()
    return any(resolved_path == preset_path.expanduser().resolve() for preset_path in PLATFORM_CONFIG_PATHS.values())


def _bind_package_skill_resources(settings: Settings) -> None:
    settings.agent_context.knowledge.skills.dir = _package_skill_root()


PLATFORM_CONFIG_PATHS = {platform: _package_config_root() / filename for platform, filename in _PLATFORM_CONFIG_FILENAMES.items()}
SUPPORTED_LLM_PROVIDERS = ("github_copilot", "azure_openai", "openai", "deepseek", "google_gemini", "kimi")


def _read_yaml(path: Path) -> dict[str, Any]:
    try:
        with path.open("r", encoding="utf-8") as config_file:
            data = yaml.safe_load(config_file) or {}
    except OSError as exc:
        raise ConfigurationError("Unable to read configuration file.", context={"path": str(path)}) from exc
    if not isinstance(data, dict):
        raise ConfigurationError("Configuration file must contain a YAML mapping.", context={"path": str(path)})
    return data


def _find_default_config() -> Path | None:
    for path in DEFAULT_CONFIG_PATHS:
        if path.exists():
            return path
    return None


def populate_runtime_secrets_from_env(
    runtime_secrets: RuntimeSecretSettings,
    *,
    env: Mapping[str, str] | None = None,
    user_config_root: str | Path | None = None,
    include_user_secrets: bool = True,
) -> None:
    """Populate allowlisted runtime-secret values with precedence env (default os.environ) > ~/.fsq/secrets.json."""
    allowed = runtime_secrets.allowed_names
    if not allowed:
        runtime_secrets.populate_values({})
        return
    source_env: Mapping[str, str] = os.environ if env is None else env
    resolved: dict[str, str] = {}
    missing: list[str] = []
    for name in allowed:
        value = source_env.get(name)
        if isinstance(value, str) and value != "":
            resolved[name] = value
        else:
            missing.append(name)
    if missing and include_user_secrets:
        stored = load_user_runtime_secrets(user_config_root)
        for name in missing:
            value = stored.get(name)
            if isinstance(value, str) and value != "":
                resolved[name] = value
    runtime_secrets.populate_values(resolved)


def load_settings(
    path: str | Path | None = None,
    workspace: str | Path | None = None,
    user_config_root: str | Path | None = None,
) -> Settings:
    settings = _load_runtime_settings(path, workspace)
    refreshed = refresh_provider_settings(settings, user_config_root)
    if refreshed.runtime_secrets.allowed_env_names:
        populate_runtime_secrets_from_env(refreshed.runtime_secrets, user_config_root=user_config_root)
    return refreshed


def _load_runtime_settings(path: str | Path | None, workspace: str | Path | None) -> Settings:
    config_path = Path(path) if path is not None else _find_default_config()
    data = _read_yaml(config_path) if config_path else {}
    package_preset = config_path is not None and _is_package_platform_config(config_path)
    if package_preset:
        _reject_preset_runtime_paths(data)
    _reject_obsolete_settings(data)
    try:
        settings = Settings.model_validate(data)
    except ValidationError as exc:
        raise ConfigurationError(
            "Invalid configuration.",
            context={"errors": exc.errors(include_input=False, include_context=False, include_url=False)},
        ) from exc
    if workspace is not None:
        settings.workspace.root_dir = Path(workspace)
    base_dir = config_path.parent if config_path is not None else Path.cwd()
    resolve_runtime_paths(settings, base_dir)
    if package_preset:
        _bind_package_skill_resources(settings)
    return settings


def resolve_platform_config_path(platform: str) -> Path:
    platform_id = platform.strip().lower()
    config_path = PLATFORM_CONFIG_PATHS.get(platform_id)
    if config_path is None:
        raise ConfigurationError(
            "Unsupported harness platform.",
            context={"platform": platform, "supported": sorted(PLATFORM_CONFIG_PATHS)},
        )
    if not config_path.is_file():
        raise ConfigurationError(
            "Platform configuration file is missing.",
            context={"platform": platform_id, "path": str(config_path)},
        )
    return config_path


def load_platform_settings(
    platform: str,
    workspace: str | Path | None = None,
    user_config_root: str | Path | None = None,
    *,
    load_provider: bool = True,
    initialize_missing: bool = True,
) -> Settings:
    """Compose a package preset with optional, independently controlled Provider loading."""
    platform_id = platform.strip().lower()
    preset_path = resolve_platform_config_path(platform_id)
    settings = _load_runtime_settings(preset_path, workspace)
    if settings.harness.platform != platform_id:
        raise ConfigurationError(
            "Platform configuration does not match requested platform.",
            context={"platform": platform_id, "configured_platform": settings.harness.platform},
        )
    if load_provider:
        return refresh_provider_settings(settings, user_config_root, initialize_missing=initialize_missing)
    settings.agent_runtime.user_config_root = _user_config_root(user_config_root)
    return settings


def _reject_preset_runtime_paths(data: dict[str, Any]) -> None:
    for key in ("workspace", "cases", "output", "runtime_secrets"):
        if key in data:
            raise ConfigurationError(
                "Platform preset contains run-specific configuration.",
                context={"config_key": key},
            )


def _reject_obsolete_settings(data: dict[str, Any]) -> None:
    if "verification" in data:
        raise ConfigurationError(
            "Obsolete verification configuration is no longer supported.",
            context={"config_key": "verification", "removed_key": "verification.mode"},
        )
    harness = data.get("harness")
    if isinstance(harness, dict) and "strict_core" in harness:
        raise ConfigurationError(
            "Obsolete strict-core step interval configuration is no longer supported; use execution.post_action_delay_seconds instead.",
            context={"config_key": "harness.strict_core", "replacement_key": "execution.post_action_delay_seconds"},
        )
    agent_runtime = data.get("agent_runtime")
    if not isinstance(agent_runtime, dict):
        return
    if "provider" in agent_runtime:
        raise ConfigurationError(
            "Invalid configuration.",
            context={"config_key": "agent_runtime.provider", "provider_source": "user_config"},
        )
    prompt = agent_runtime.get("prompt")
    if not isinstance(prompt, dict):
        return
    for key in ("custom_instructions", "custom_instructions_path"):
        if key in prompt:
            raise ConfigurationError(
                "Obsolete custom instruction configuration is no longer supported; move guidance into knowledge/project.md or configured skills.",
                context={"config_key": f"agent_runtime.prompt.{key}"},
            )


def validate_provider_settings(settings: Settings) -> None:
    _validate_model_provider_settings(settings)


def validate_runtime_settings(settings: Settings) -> None:
    validate_provider_settings(settings)
    _validate_harness_settings(settings)


def validate_strict_core_settings(settings: Settings, requires_ai_assertion: bool = False) -> None:
    _ = requires_ai_assertion
    _validate_harness_settings(settings)


def _validate_model_provider_settings(settings: Settings) -> None:
    provider = settings.agent_runtime.provider
    if provider is None:
        raise ConfigurationError("Model Provider is not configured. Add a Provider in Control Plane Config.")
    if provider not in PROVIDER_SPECS:
        raise ConfigurationError(
            "Model provider is unsupported.",
            context={"provider": provider, "supported": list(SUPPORTED_LLM_PROVIDERS)},
        )
    try:
        auth_mode = resolve_provider_auth_mode(provider, settings.agent_runtime.auth_mode)
    except ValueError:
        raise ConfigurationError(
            "Model provider authentication mode is invalid.",
            context={"provider": provider, "reason": "invalid_candidate"},
        ) from None
    if not settings.agent_runtime.model.strip():
        raise ConfigurationError(
            "Model deployment name is required.",
            context={"provider": provider},
        )
    if provider == "azure_openai" and not settings.agent_runtime.base_url.endswith("/openai/v1/"):
        raise ConfigurationError(
            "Azure OpenAI base URL must use the /openai/v1/ form.",
            context={"base_url": settings.agent_runtime.base_url},
        )
    api_key = settings.agent_runtime.api_key
    if provider == "deepseek":
        from ._user_provider import _deepseek_key

        if settings.agent_runtime.base_url != "https://api.deepseek.com/":
            raise ConfigurationError("DeepSeek requires the official endpoint.", context={"provider": "deepseek", "reason": "invalid_candidate"})
        try:
            _deepseek_key(api_key)
        except (ValueError, TypeError):
            raise ConfigurationError("DeepSeek endpoint or API key is invalid.", context={"provider": "deepseek", "reason": "invalid_candidate"}) from None
    if provider == "google_gemini":
        from ._user_provider import _gemini_key

        if settings.agent_runtime.base_url != "https://generativelanguage.googleapis.com/v1beta/":
            raise ConfigurationError("Google Gemini requires the official endpoint.", context={"provider": "google_gemini", "reason": "invalid_candidate"})
        try:
            _gemini_key(api_key)
        except (ValueError, TypeError):
            raise ConfigurationError("Google Gemini endpoint or API key is invalid.", context={"provider": "google_gemini", "reason": "invalid_candidate"}) from None
    if provider == "openai":
        if settings.agent_runtime.base_url != "https://api.openai.com/v1/":
            raise ConfigurationError("OpenAI requires the official API endpoint.", context={"provider": "openai", "reason": "invalid_candidate"})
        if not api_key.strip() or api_key.strip().lower().startswith("replace-with"):
            raise ConfigurationError("OpenAI API key is missing or contains a placeholder.", context={"provider": "openai", "reason": "invalid_candidate"})
    if provider == "kimi":
        from ._user_provider import _gemini_key

        if settings.agent_runtime.provider_region not in {"cn", "global"}:
            raise ConfigurationError("Kimi region is invalid.", context={"provider": "kimi", "reason": "invalid_candidate"})
        if settings.agent_runtime.base_url:
            raise ConfigurationError("Kimi uses a fixed official regional endpoint.", context={"provider": "kimi", "reason": "invalid_candidate"})
        try:
            _gemini_key(api_key)
        except (ValueError, TypeError):
            raise ConfigurationError("Kimi API key is invalid.", context={"provider": "kimi", "reason": "invalid_candidate"}) from None
    if provider == "azure_openai":
        if auth_mode == "api_key":
            if not api_key:
                raise ConfigurationError("Azure OpenAI API key is not configured.")
            if api_key.lower().startswith("replace-with"):
                raise ConfigurationError("Azure OpenAI API key still contains a placeholder value.")


def _validate_harness_settings(settings: Settings) -> None:
    if settings.harness.platform == "android":
        _validate_android_harness_settings(settings)
        return
    if settings.harness.platform == "web":
        _validate_web_harness_settings(settings)
        return
    if settings.harness.platform == "windows":
        _validate_windows_harness_settings(settings)
        return
    if settings.harness.platform == "macos":
        _validate_macos_harness_settings(settings)
        return
    if settings.harness.platform == "ios":
        _validate_ios_harness_settings(settings)
        return
    raise ConfigurationError(
        "Unsupported harness platform.",
        context={"platform": settings.harness.platform, "supported": ["android", "web", "windows", "macos", "ios"]},
    )


def _validate_android_harness_settings(settings: Settings) -> None:
    if settings.harness.android.backend != "appium_connect_agent":
        raise ConfigurationError(
            "Unsupported Android harness backend.",
            context={"backend": settings.harness.android.backend, "supported": ["appium_connect_agent"]},
        )


def _validate_web_harness_settings(settings: Settings) -> None:
    if settings.harness.web.backend != "playwright":
        raise ConfigurationError(
            "Unsupported Web harness backend.",
            context={"backend": settings.harness.web.backend, "supported": ["playwright"]},
        )
    _validate_web_browser_executable_path(settings)


def _validate_web_browser_executable_path(settings: Settings) -> None:
    browser_path = settings.harness.web.browser_executable_path
    if browser_path is None:
        raise ConfigurationError(
            "Web browser executable path is not configured.",
            context={"config_key": "target.browser_executable_path", "channel": settings.harness.web.channel},
        )
    if not browser_path.exists():
        raise ConfigurationError(
            "Configured Web browser executable path does not exist.",
            context={"config_key": "target.browser_executable_path", "path": str(browser_path)},
        )
    if not browser_path.is_file():
        raise ConfigurationError(
            "Configured Web browser executable path must point to the browser executable file.",
            context={"config_key": "target.browser_executable_path", "path": str(browser_path)},
        )
    expected_names = WEB_CHANNEL_EXECUTABLE_NAMES[settings.harness.web.channel]
    if not web_executable_matches_channel(settings.harness.web.channel, browser_path):
        raise ConfigurationError(
            "Configured Web browser executable path does not match harness.web.channel.",
            context={
                "config_key": "target.browser_executable_path",
                "path": str(browser_path),
                "channel": settings.harness.web.channel,
                "expected_file_names": sorted(expected_names),
            },
        )
    if os.name != "nt" and not os.access(browser_path, os.X_OK):
        raise ConfigurationError(
            "Configured Web browser executable path is not executable.",
            context={"config_key": "target.browser_executable_path", "path": str(browser_path)},
        )


def _validate_windows_harness_settings(settings: Settings) -> None:
    if settings.harness.windows.backend != "pywinauto":
        raise ConfigurationError(
            "Unsupported Windows harness backend.",
            context={"backend": settings.harness.windows.backend, "supported": ["pywinauto"]},
        )
    app_path = settings.harness.windows.app_path
    if app_path is None:
        raise ConfigurationError(
            "Windows app path is not configured.",
            context={"config_key": "target.app_path"},
        )
    if not app_path.exists():
        raise ConfigurationError(
            "Configured Windows app path does not exist.",
            context={"config_key": "target.app_path", "path": str(app_path)},
        )
    if not app_path.is_file():
        raise ConfigurationError(
            "Configured Windows app path must point to the application executable file.",
            context={"config_key": "target.app_path", "path": str(app_path)},
        )


def _validate_macos_harness_settings(settings: Settings) -> None:
    if settings.harness.macos.backend != "appium_connect_agent":
        raise ConfigurationError(
            "Unsupported macOS harness backend.",
            context={"backend": settings.harness.macos.backend, "supported": ["appium_connect_agent"]},
        )
    app_path = settings.harness.macos.app_path
    bundle_id = settings.harness.macos.bundle_id
    if app_path is None and bundle_id is None:
        raise ConfigurationError(
            "macOS app identity is not configured.",
            context={"config_keys": ["target.bundle_id", "target.app_path"]},
        )
    if app_path is None:
        return
    if not app_path.exists():
        raise ConfigurationError(
            "Configured macOS app path does not exist.",
            context={"config_key": "target.app_path", "path": str(app_path)},
        )
    if not _is_macos_app_bundle_or_executable(app_path):
        raise ConfigurationError(
            "Configured macOS app path must point to an application bundle or executable.",
            context={"config_key": "target.app_path", "path": str(app_path)},
        )


def _validate_ios_harness_settings(settings: Settings) -> None:
    if settings.harness.ios.backend != "appium_connect_agent":
        raise ConfigurationError(
            "Unsupported iOS harness backend.",
            context={"backend": settings.harness.ios.backend, "supported": ["appium_connect_agent"]},
        )
    app_path = settings.harness.ios.app_path
    bundle_id = settings.harness.ios.bundle_id
    if app_path is None and bundle_id is None:
        raise ConfigurationError(
            "iOS app identity is not configured.",
            context={"config_keys": ["target.bundle_id", "target.app_path"]},
        )
    if app_path is None:
        return
    if not app_path.expanduser().exists():
        raise ConfigurationError(
            "Configured iOS app path does not exist.",
            context={"config_key": "target.app_path", "path": str(app_path)},
        )
    if not _is_ios_app_bundle_or_ipa(app_path):
        raise ConfigurationError(
            "Configured iOS app path must point to an absolute non-symlink .app bundle (with Info.plist) or .ipa archive.",
            context={"config_key": "target.app_path", "path": str(app_path)},
        )
