# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from __future__ import annotations

import errno
import json
import os
import tempfile
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from threading import RLock
from typing import TYPE_CHECKING, Annotated, BinaryIO, Literal
from urllib.parse import urlparse

import yaml
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, ValidationError, field_validator

from fsq_agent.config._paths import _user_config_root
from fsq_agent.config._yaml import _UniqueKeyLoader
from fsq_agent.models import ConfigurationError, ProviderAuthMode, ProviderType

if TYPE_CHECKING:
    from collections.abc import Iterator

    from fsq_agent.config._settings import Settings

USER_CONFIG_VERSION = 3
USER_CONFIG_FILENAME = "config.yaml"
AUTH_DIRECTORY = "auth"
OPENAI_AUTH_FILENAME = "openai.json"
DEEPSEEK_AUTH_FILENAME = "deepseek.json"
GEMINI_AUTH_FILENAME = "google-gemini.json"
KIMI_AUTH_FILENAME = "kimi.json"
AZURE_AUTH_FILENAME = "azure-openai.json"
GITHUB_AUTH_FILENAME = "github-copilot-token.json"
GITHUB_PROVIDER_AUTH_FILENAME = "github-copilot-provider-token.json"
_ALL_AUTH_FILENAMES = (
    OPENAI_AUTH_FILENAME,
    AZURE_AUTH_FILENAME,
    DEEPSEEK_AUTH_FILENAME,
    GEMINI_AUTH_FILENAME,
    KIMI_AUTH_FILENAME,
    GITHUB_AUTH_FILENAME,
    GITHUB_PROVIDER_AUTH_FILENAME,
)

_WRITE_LOCK = RLock()
_LOCK_FILENAME = ".config.lock"


@dataclass(frozen=True)
class _DocumentLoadMeta:
    file_exists: bool
    needs_yaml_rewrite: bool
    had_explicit_auth_mode: bool


def _is_readonly_os_error(exc: BaseException | None) -> bool:
    return isinstance(exc, PermissionError) or (isinstance(exc, OSError) and exc.errno in {errno.EACCES, errno.EPERM, errno.EROFS})


def _required_text(value: str, field_name: str) -> str:
    normalized = value.strip()
    if not normalized:
        raise ValueError(f"{field_name} is required")
    return normalized


def _normalize_azure_base_url(value: str) -> str:
    normalized = _required_text(value, "Azure OpenAI base URL")
    if "/openai/responses" in normalized:
        normalized = normalized.split("/openai/responses", 1)[0] + "/openai/v1/"
    elif "/openai/v1" in normalized:
        normalized = normalized.split("/openai/v1", 1)[0] + "/openai/v1/"
    elif normalized.rstrip("/").endswith((".openai.azure.com", ".cognitiveservices.azure.com")):
        normalized = normalized.rstrip("/") + "/openai/v1/"
    parsed = urlparse(normalized)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc or not normalized.endswith("/openai/v1/"):
        raise ValueError("Azure OpenAI base URL must use the /openai/v1/ form")
    return normalized


class _ProviderRecordBase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: ProviderType
    auth_mode: ProviderAuthMode
    model: str

    @field_validator("model")
    @classmethod
    def _validate_model(cls, value: str) -> str:
        return _required_text(value, "Model name")


class _ApiKeyProviderRecord(_ProviderRecordBase):
    auth_mode: Literal["api_key"] = "api_key"


class _OpenAIProviderRecord(_ApiKeyProviderRecord):
    type: Literal["openai"]


class _GoogleGeminiProviderRecord(_ApiKeyProviderRecord):
    type: Literal["google_gemini"]


class _DeepSeekProviderRecord(_ApiKeyProviderRecord):
    type: Literal["deepseek"]


class _KimiProviderRecord(_ApiKeyProviderRecord):
    type: Literal["kimi"]
    region: Literal["cn", "global"]

    @field_validator("region")
    @classmethod
    def _validate_region(cls, value: str) -> str:
        return _required_text(value, "Kimi configuration value")


class _AzureOpenAIProviderRecord(_ProviderRecordBase):
    type: Literal["azure_openai"]
    auth_mode: Literal["api_key", "credential"] = "api_key"
    base_url: str

    @field_validator("base_url")
    @classmethod
    def _validate_base_url(cls, value: str) -> str:
        return _normalize_azure_base_url(value)


class _GitHubCopilotProviderRecord(_ProviderRecordBase):
    type: Literal["github_copilot"]
    auth_mode: Literal["device_flow", "gh_cli"] = "device_flow"


_ProviderRecord = Annotated[
    _OpenAIProviderRecord | _AzureOpenAIProviderRecord | _DeepSeekProviderRecord | _GoogleGeminiProviderRecord | _GitHubCopilotProviderRecord | _KimiProviderRecord,
    Field(discriminator="type"),
]


def _active_auth_filenames(provider: _ProviderRecord | None) -> tuple[str, ...]:
    if provider is None:
        return ()
    if provider.type == "openai":
        return (OPENAI_AUTH_FILENAME,)
    if provider.type == "deepseek":
        return (DEEPSEEK_AUTH_FILENAME,)
    if provider.type == "google_gemini":
        return (GEMINI_AUTH_FILENAME,)
    if provider.type == "kimi":
        return (KIMI_AUTH_FILENAME,)
    if provider.type == "azure_openai":
        return () if provider.auth_mode == "credential" else (AZURE_AUTH_FILENAME,)
    if provider.type == "github_copilot":
        return (GITHUB_AUTH_FILENAME, GITHUB_PROVIDER_AUTH_FILENAME)
    return ()


def _inactive_auth_paths(auth_dir: Path, provider: _ProviderRecord | None) -> list[Path]:
    active = set(_active_auth_filenames(provider))
    return [auth_dir / filename for filename in _ALL_AUTH_FILENAMES if filename not in active]


class UserProviderConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[3] = USER_CONFIG_VERSION
    provider: _ProviderRecord | None = None
    _api_key: str = PrivateAttr(default="")
    _github_token: dict[str, object] | None = PrivateAttr(default=None)
    _provider_token: dict[str, object] | None = PrivateAttr(default=None)

    @property
    def api_key(self) -> str:
        return self._api_key

    @property
    def github_token(self) -> dict[str, object] | None:
        return dict(self._github_token) if self._github_token is not None else None

    @property
    def provider_token(self) -> dict[str, object] | None:
        return dict(self._provider_token) if self._provider_token is not None else None


def load_user_provider_config(user_config_root: str | Path | None = None) -> UserProviderConfig:
    root = _user_config_root(user_config_root)
    with _user_config_lock(root, allow_readonly_fallback=True) as lock_state:
        if lock_state == "readonly":
            return _load_complete_user_config(root, initialize_missing=False, allow_write=False)
        return _load_complete_user_config(root)


def _openai_key(value: str) -> str:
    if not isinstance(value, str):
        raise TypeError("API key must be a string")
    normalized = _required_text(value, "OpenAI API key")
    if normalized.lower().startswith("replace-with"):
        raise ValueError("API key contains a placeholder")
    return normalized


def save_openai_provider(
    *,
    model: str,
    api_key: str,
    user_config_root: str | Path | None = None,
) -> UserProviderConfig:
    try:
        provider = _OpenAIProviderRecord(type="openai", auth_mode="api_key", model=model)
        normalized_api_key = _openai_key(api_key)
    except (ValidationError, ValueError, TypeError):
        raise ConfigurationError("Invalid OpenAI model or API key.", context={"provider": "openai", "reason": "invalid_candidate"}) from None
    root = _user_config_root(user_config_root)
    with _user_config_lock(root, provider="openai"):
        try:
            current, config_path, auth_dir, _ = _load_user_document(root)
        except ConfigurationError:
            raise ConfigurationError("Unable to read local Provider configuration.", context={"provider": "openai", "reason": "storage"}) from None
        config = current.model_copy(update={"provider": provider})
        config._api_key = normalized_api_key
        _commit_replacement(
            {
                auth_dir / OPENAI_AUTH_FILENAME: _json_bytes({"api_key": normalized_api_key}),
                config_path: _yaml_bytes(config),
            },
            _inactive_auth_paths(auth_dir, provider),
            provider="openai",
        )
        return config


def _gemini_key(value: str) -> str:
    normalized = _openai_key(value)
    if len(normalized) > 1024 or any(ord(character) < 33 or ord(character) > 126 for character in normalized):
        raise ValueError("Invalid API key")
    return normalized


def _deepseek_key(value: str) -> str:
    normalized = _openai_key(value)
    if len(normalized) > 1024 or any(ord(character) < 33 or ord(character) > 126 for character in normalized):
        raise ValueError("Invalid API key")
    return normalized


def save_deepseek_provider(*, model: str, api_key: str, user_config_root: str | Path | None = None) -> UserProviderConfig:
    try:
        provider = _DeepSeekProviderRecord(type="deepseek", auth_mode="api_key", model=model)
        normalized_api_key = _deepseek_key(api_key)
    except (ValidationError, ValueError, TypeError):
        raise ConfigurationError("Invalid DeepSeek model or API key.", context={"provider": "deepseek", "reason": "invalid_candidate"}) from None
    root = _user_config_root(user_config_root)
    with _user_config_lock(root, provider="deepseek"):
        try:
            current, config_path, auth_dir, _ = _load_user_document(root)
        except ConfigurationError:
            raise ConfigurationError("Unable to read local Provider configuration.", context={"provider": "deepseek", "reason": "storage"}) from None
        config = current.model_copy(update={"provider": provider})
        config._api_key = normalized_api_key
        _commit_replacement(
            {auth_dir / DEEPSEEK_AUTH_FILENAME: _json_bytes({"api_key": normalized_api_key}), config_path: _yaml_bytes(config)},
            _inactive_auth_paths(auth_dir, provider),
            provider="deepseek",
        )
        return config


def save_google_gemini_provider(*, model: str, api_key: str, user_config_root: str | Path | None = None) -> UserProviderConfig:
    try:
        provider = _GoogleGeminiProviderRecord(type="google_gemini", auth_mode="api_key", model=model)
        normalized_api_key = _gemini_key(api_key)
    except (ValidationError, ValueError, TypeError):
        raise ConfigurationError("Invalid Google Gemini model or API key.", context={"provider": "google_gemini", "reason": "invalid_candidate"}) from None
    root = _user_config_root(user_config_root)
    with _user_config_lock(root, provider="google_gemini"):
        try:
            current, config_path, auth_dir, _ = _load_user_document(root)
        except ConfigurationError:
            raise ConfigurationError("Unable to read local Provider configuration.", context={"provider": "google_gemini", "reason": "storage"}) from None
        config = current.model_copy(update={"provider": provider})
        config._api_key = normalized_api_key
        _commit_replacement(
            {auth_dir / GEMINI_AUTH_FILENAME: _json_bytes({"api_key": normalized_api_key}), config_path: _yaml_bytes(config)},
            _inactive_auth_paths(auth_dir, provider),
            provider="google_gemini",
        )
        return config


def save_kimi_provider(
    *,
    region: Literal["cn", "global"],
    model: str,
    api_key: str,
    user_config_root: str | Path | None = None,
) -> UserProviderConfig:
    try:
        provider = _KimiProviderRecord(type="kimi", auth_mode="api_key", region=region, model=model)
        normalized_api_key = _gemini_key(api_key)
    except (ValidationError, ValueError, TypeError):
        raise ConfigurationError("Invalid Kimi region, model, or API key.", context={"provider": "kimi", "reason": "invalid_candidate"}) from None
    root = _user_config_root(user_config_root)
    with _user_config_lock(root, provider="kimi"):
        try:
            current, config_path, auth_dir, _ = _load_user_document(root)
        except ConfigurationError:
            raise ConfigurationError("Unable to read local Provider configuration.", context={"provider": "kimi", "reason": "storage"}) from None
        config = current.model_copy(update={"provider": provider})
        config._api_key = normalized_api_key
        _commit_replacement(
            {
                auth_dir / KIMI_AUTH_FILENAME: _json_bytes({"api_key": normalized_api_key}),
                config_path: _yaml_bytes(config),
            },
            _inactive_auth_paths(auth_dir, provider),
            provider="kimi",
        )
        return config


def save_azure_openai_provider(
    *,
    base_url: str,
    model: str,
    api_key: str | None = None,
    auth_mode: Literal["api_key", "credential"] = "api_key",
    user_config_root: str | Path | None = None,
) -> UserProviderConfig:
    if auth_mode not in {"api_key", "credential"}:
        raise ConfigurationError(
            "Invalid Azure OpenAI authentication mode.",
            context={"provider": "azure_openai", "reason": "invalid_candidate"},
        )
    try:
        provider = _AzureOpenAIProviderRecord(type="azure_openai", auth_mode=auth_mode, model=model, base_url=base_url)
    except ValidationError as exc:
        if auth_mode == "credential":
            raise ConfigurationError(
                "Invalid Azure OpenAI Provider configuration.",
                context={"provider": "azure_openai", "auth_mode": "credential", "reason": "invalid_candidate"},
            ) from None
        raise ConfigurationError("Invalid Azure OpenAI Provider configuration.", context={"error": str(exc)}) from exc
    if auth_mode == "credential":
        if api_key is not None and (not isinstance(api_key, str) or api_key.strip()):
            raise ConfigurationError(
                "Azure OpenAI credential mode does not accept an API key.",
                context={"provider": "azure_openai", "auth_mode": "credential", "reason": "invalid_candidate"},
            )
        root = _user_config_root(user_config_root)
        with _user_config_lock(root, provider="azure_openai"):
            try:
                current, config_path, auth_dir, _ = _load_user_document(root)
            except ConfigurationError:
                raise ConfigurationError(
                    "Unable to read local Provider configuration.",
                    context={"provider": "azure_openai", "auth_mode": "credential", "reason": "storage"},
                ) from None
            config = current.model_copy(update={"provider": provider})
            _commit_replacement(
                {config_path: _yaml_bytes(config)},
                _inactive_auth_paths(auth_dir, provider),
                provider="azure_openai",
            )
            return _load_complete_user_config(root)
    if not isinstance(api_key, str):
        raise ConfigurationError("Azure OpenAI API key is required.")
    try:
        normalized_api_key = _required_text(api_key, "Azure OpenAI API key")
    except ValueError as exc:
        raise ConfigurationError(str(exc)) from exc
    if normalized_api_key.lower().startswith("replace-with"):
        raise ConfigurationError("Azure OpenAI API key still contains a placeholder value.")
    root = _user_config_root(user_config_root)
    with _user_config_lock(root, provider="azure_openai"):
        try:
            current, config_path, auth_dir, _ = _load_user_document(root)
        except ConfigurationError:
            raise ConfigurationError(
                "Unable to read local Provider configuration.",
                context={"provider": "azure_openai", "auth_mode": "api_key", "reason": "storage"},
            ) from None
        config = current.model_copy(update={"provider": provider})
        _commit_replacement(
            {
                auth_dir / AZURE_AUTH_FILENAME: _json_bytes({"api_key": normalized_api_key}),
                config_path: _yaml_bytes(config),
            },
            _inactive_auth_paths(auth_dir, provider),
            provider="azure_openai",
        )
        return _load_complete_user_config(root)


def _infer_github_auth_mode(
    github_payload: Mapping[str, object] | None,
    provider_payload: Mapping[str, object] | None,
) -> Literal["device_flow", "gh_cli"]:
    if (isinstance(provider_payload, Mapping) and provider_payload.get("auth_source") == "gh_cli") or (isinstance(github_payload, Mapping) and github_payload.get("auth_source") == "gh_cli"):
        return "gh_cli"
    return "device_flow"


def activate_github_copilot_provider(
    *,
    model: str,
    github_token: Mapping[str, object],
    provider_token: Mapping[str, object],
    auth_mode: Literal["device_flow", "gh_cli"] | None = None,
    user_config_root: str | Path | None = None,
) -> UserProviderConfig:
    try:
        github_payload = dict(github_token)
        provider_payload = dict(provider_token)
        resolved_auth_mode = auth_mode if auth_mode is not None else _infer_github_auth_mode(github_payload, provider_payload)
        provider = _GitHubCopilotProviderRecord(type="github_copilot", auth_mode=resolved_auth_mode, model=model)
        _credential_text(github_payload, "access_token", "GitHub OAuth access token")
        _credential_text(provider_payload, "token", "GitHub Copilot provider token")
        _credential_text(provider_payload, "plan", "GitHub Copilot plan")
    except (ConfigurationError, ValidationError, ValueError) as exc:
        raise ConfigurationError("Invalid GitHub Copilot Provider configuration.", context={"error": str(exc)}) from exc
    root = _user_config_root(user_config_root)
    with _user_config_lock(root):
        current, config_path, auth_dir, _ = _load_user_document(root)
        config = current.model_copy(update={"provider": provider})
        _commit_replacement(
            {
                auth_dir / GITHUB_AUTH_FILENAME: _json_bytes(github_payload),
                auth_dir / GITHUB_PROVIDER_AUTH_FILENAME: _json_bytes(provider_payload),
                config_path: _yaml_bytes(config),
            },
            _inactive_auth_paths(auth_dir, provider),
        )
        return _load_complete_user_config(root)


def update_github_copilot_model(
    *,
    model: str,
    user_config_root: str | Path | None = None,
) -> UserProviderConfig:
    try:
        _required_text(model, "Model name")
    except ValueError as exc:
        raise ConfigurationError(
            "Invalid GitHub Copilot Provider configuration.",
            context={"provider": "github_copilot", "reason": "invalid_candidate"},
        ) from exc
    root = _user_config_root(user_config_root)
    with _user_config_lock(root, provider="github_copilot"):
        complete = _load_complete_user_config(root)
        if complete.provider is None or complete.provider.type != "github_copilot":
            raise ConfigurationError(
                "GitHub Copilot is not the active Provider.",
                context={"provider": "github_copilot", "reason": "authentication"},
            )
        try:
            provider = _GitHubCopilotProviderRecord(
                type="github_copilot",
                auth_mode=complete.provider.auth_mode,
                model=model,
            )
        except ValidationError as exc:
            raise ConfigurationError(
                "Invalid GitHub Copilot Provider configuration.",
                context={"provider": "github_copilot", "reason": "invalid_candidate"},
            ) from exc
        current, config_path, _, _ = _load_user_document(root)
        updated = current.model_copy(update={"provider": provider})
        _commit_replacement(
            {config_path: _yaml_bytes(updated)},
            [],
            provider="github_copilot",
        )
        return _load_complete_user_config(root)


def update_github_copilot_provider_token_cache(
    *,
    provider_token: Mapping[str, object],
    user_config_root: str | Path | None = None,
) -> None:
    """Atomically refresh only the short-lived GitHub Copilot bearer token cache without touching config.yaml."""
    provider_payload = dict(provider_token)
    _credential_text(provider_payload, "token", "GitHub Copilot provider token")
    _credential_text(provider_payload, "plan", "GitHub Copilot plan")
    root = _user_config_root(user_config_root)
    with _user_config_lock(root, allow_readonly_fallback=True) as lock_state:
        if lock_state != "locked":
            return
        try:
            current, _, auth_dir, _ = _load_user_document(root, initialize_missing=False)
        except ConfigurationError:
            return
        if current.provider is None or current.provider.type != "github_copilot" or current.provider.auth_mode != "device_flow":
            return
        _try_commit_upgrade({auth_dir / GITHUB_PROVIDER_AUTH_FILENAME: _json_bytes(provider_payload)}, [])


def _read_user_provider_config(root: Path) -> UserProviderConfig:
    with _user_config_lock(root, initialize_missing=False, allow_readonly_fallback=True) as lock_state:
        if lock_state == "missing":
            return UserProviderConfig()
        if lock_state == "readonly":
            return _load_complete_user_config(root, initialize_missing=False, allow_write=False)
        config, needs_upgrade = _load_complete_user_config_with_status(root, initialize_missing=False, allow_write=False)
    if not needs_upgrade:
        return config
    with _user_config_lock(root, initialize_missing=True, allow_readonly_fallback=True) as upgrade_state:
        if upgrade_state != "locked":
            return config
        return _load_complete_user_config(root, initialize_missing=False, allow_write=True)


def refresh_provider_settings(
    settings: Settings,
    user_config_root: str | Path | None = None,
    *,
    initialize_missing: bool = True,
) -> Settings:
    """Apply the selected Provider without changing the preset or other runtime inputs."""
    root = _user_config_root(user_config_root)
    config = load_user_provider_config(root) if initialize_missing else _read_user_provider_config(root)
    refreshed = settings.model_copy(deep=True)
    provider_settings = refreshed.agent_runtime
    provider_settings.provider = config.provider.type if config.provider is not None else None
    provider_settings.model = config.provider.model if config.provider is not None else ""
    provider_settings.provider_region = config.provider.region if isinstance(config.provider, _KimiProviderRecord) else None
    provider_settings.auth_mode = config.provider.auth_mode if config.provider is not None else None
    if isinstance(config.provider, _AzureOpenAIProviderRecord):
        provider_settings.base_url = config.provider.base_url
    elif isinstance(config.provider, _DeepSeekProviderRecord):
        provider_settings.base_url = "https://api.deepseek.com/"
    elif isinstance(config.provider, _GoogleGeminiProviderRecord):
        provider_settings.base_url = "https://generativelanguage.googleapis.com/v1beta/"
    elif isinstance(config.provider, _OpenAIProviderRecord):
        provider_settings.base_url = "https://api.openai.com/v1/"
    else:
        provider_settings.base_url = ""
    provider_settings.api_key = config.api_key
    provider_settings.github_token = config.github_token
    provider_settings.provider_token = config.provider_token
    provider_settings.user_config_root = root
    return refreshed


def _has_persisted_user_data(root: Path) -> bool:
    for name in (USER_CONFIG_FILENAME, "secrets.json"):
        try:
            (root / name).stat()
        except FileNotFoundError:
            continue
        else:
            return True
    return False


def _open_provider_lock(root: Path, *, initialize_missing: bool, allow_readonly_fallback: bool = False) -> tuple[Literal["locked", "missing", "readonly"], BinaryIO | None]:
    lock_path = root / _LOCK_FILENAME
    if initialize_missing:
        try:
            root.mkdir(parents=True, exist_ok=True)
            return "locked", lock_path.open("a+b")
        except OSError as exc:
            if allow_readonly_fallback and _is_readonly_os_error(exc) and _has_persisted_user_data(root):
                return "readonly", None
            raise
    try:
        return "locked", lock_path.open("rb")
    except FileNotFoundError:
        # A writer creates the lock before publishing any Provider or secrets document.
        # If none exists, this probe is complete and must not read further.
        if not _has_persisted_user_data(root):
            return "missing", None
    # Existing installations or pre-provisioned files may not yet have a lock file.
    try:
        return "locked", lock_path.open("a+b")
    except OSError as exc:
        if allow_readonly_fallback and _is_readonly_os_error(exc):
            return "readonly", None
        raise


@contextmanager
def _user_config_lock(
    root: Path,
    *,
    provider: str | None = None,
    initialize_missing: bool = True,
    allow_readonly_fallback: bool = False,
) -> Iterator[Literal["locked", "missing", "readonly"]]:
    with _WRITE_LOCK:
        try:
            state, lock_file = _open_provider_lock(root, initialize_missing=initialize_missing, allow_readonly_fallback=allow_readonly_fallback)
        except OSError as exc:
            raise ConfigurationError(
                "Unable to lock user Provider configuration.",
                context={"provider": provider, "reason": "storage"} if provider else {"path": str(root)},
            ) from exc
        if lock_file is None:
            yield state
            return
        with lock_file:
            try:
                _acquire_process_lock(lock_file, shared=not initialize_missing)
            except OSError as exc:
                raise ConfigurationError(
                    "Unable to lock user Provider configuration.",
                    context={"provider": provider, "reason": "storage"} if provider else {"path": str(root)},
                ) from exc
            try:
                yield "locked"
            finally:
                _release_process_lock(lock_file)


def _acquire_process_lock(lock_file: BinaryIO, *, shared: bool = False) -> None:
    if os.name == "nt":
        import msvcrt

        # Windows byte-range locks may extend beyond EOF; do not write before locking.
        lock_file.seek(0)
        while True:
            try:
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_RLCK if shared else msvcrt.LK_LOCK, 1)
            except OSError as error:
                # LK_LOCK waits internally, but gives up after ten contention attempts.
                if error.errno != errno.EDEADLK:
                    raise
            else:
                return
    import fcntl

    fcntl.flock(lock_file.fileno(), fcntl.LOCK_SH if shared else fcntl.LOCK_EX)


def _release_process_lock(lock_file: BinaryIO) -> None:
    if os.name == "nt":
        import msvcrt

        lock_file.seek(0)
        msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
        return
    import fcntl

    fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def _ensure_layout(root: Path) -> tuple[Path, Path]:
    config_path = root / USER_CONFIG_FILENAME
    auth_dir = root / AUTH_DIRECTORY
    try:
        root.mkdir(parents=True, exist_ok=True)
        auth_dir.mkdir(parents=True, exist_ok=True)
        if not config_path.exists():
            _atomic_write(config_path, _yaml_bytes(UserProviderConfig()))
    except OSError as exc:
        raise ConfigurationError("Unable to initialize user Provider configuration.", context={"path": str(root)}) from exc
    return config_path, auth_dir


class _ProviderDocumentLoader(_UniqueKeyLoader):
    def __init__(self, stream: str) -> None:
        super().__init__(stream)
        self.dropped_workspaces = False

    def get_single_data(self):
        # Ignore legacy registry values before the safe loader constructs them.
        node = self.get_single_node()
        if isinstance(node, yaml.MappingNode):
            filtered = []
            for key, value in node.value:
                if isinstance(key, yaml.ScalarNode) and key.tag == "tag:yaml.org,2002:str" and key.value == "workspaces":
                    self.dropped_workspaces = True
                    continue
                filtered.append((key, value))
            node.value[:] = filtered
        return self.construct_document(node) if node is not None else None


def _load_user_document(root: Path, *, initialize_missing: bool = True) -> tuple[UserProviderConfig, Path, Path, _DocumentLoadMeta]:
    config_path, auth_dir = _ensure_layout(root) if initialize_missing else (root / USER_CONFIG_FILENAME, root / AUTH_DIRECTORY)
    try:
        raw_text = config_path.read_text(encoding="utf-8")
        loader = _ProviderDocumentLoader(raw_text)
        try:
            data = loader.get_single_data()
        finally:
            loader.dispose()
    except FileNotFoundError as exc:
        if not initialize_missing:
            return UserProviderConfig(), config_path, auth_dir, _DocumentLoadMeta(False, False, False)
        raise ConfigurationError("Unable to read user Provider configuration.", context={"path": str(config_path)}) from exc
    except (OSError, UnicodeError, yaml.YAMLError, ConfigurationError) as exc:
        raise ConfigurationError("Unable to read user Provider configuration.", context={"path": str(config_path)}) from exc
    if not isinstance(data, dict):
        raise ConfigurationError("User Provider configuration must contain a YAML mapping.", context={"path": str(config_path)})
    had_legacy_version = type(data.get("version")) is int and data["version"] == 2
    if had_legacy_version:
        data["version"] = USER_CONFIG_VERSION
    raw_provider = data.get("provider")
    had_explicit_auth_mode = isinstance(raw_provider, dict) and "auth_mode" in raw_provider
    needs_yaml_rewrite = had_legacy_version or loader.dropped_workspaces or (isinstance(raw_provider, dict) and not had_explicit_auth_mode)
    try:
        config = UserProviderConfig.model_validate(data)
    except ValidationError as exc:
        raise ConfigurationError(
            "Invalid user Provider configuration.",
            context={"path": str(config_path), "errors": exc.errors(include_input=False)},
        ) from exc
    return config, config_path, auth_dir, _DocumentLoadMeta(True, needs_yaml_rewrite, had_explicit_auth_mode)


def _scrub_github_device_flow_metadata(
    github_token: dict[str, object],
    provider_token: dict[str, object],
) -> tuple[dict[str, object], dict[str, object], bool, bool]:
    github_cleaned = dict(github_token)
    provider_cleaned = dict(provider_token)
    github_changed = False
    provider_changed = False
    if github_cleaned.get("auth_source") == "gh_cli":
        github_cleaned.pop("auth_source", None)
        github_changed = True
    if provider_cleaned.get("auth_source") == "gh_cli":
        provider_cleaned.pop("auth_source", None)
        provider_changed = True
    if provider_cleaned.get("auth_mode") == "direct_bearer":
        provider_cleaned.pop("auth_mode", None)
        provider_changed = True
    if "sandbox_snapshot" in provider_cleaned:
        provider_cleaned.pop("sandbox_snapshot", None)
        provider_changed = True
    return github_cleaned, provider_cleaned, github_changed, provider_changed


def _load_complete_user_config(root: Path, *, initialize_missing: bool = True, allow_write: bool = True) -> UserProviderConfig:
    config, _ = _load_complete_user_config_with_status(root, initialize_missing=initialize_missing, allow_write=allow_write)
    return config


def _load_complete_user_config_with_status(
    root: Path,
    *,
    initialize_missing: bool = True,
    allow_write: bool = True,
) -> tuple[UserProviderConfig, bool]:
    config, config_path, auth_dir, doc_meta = _load_user_document(root, initialize_missing=initialize_missing)
    auth_payloads: dict[Path, bytes] = {}
    if config.provider is None:
        stale_removals = [path for path in _inactive_auth_paths(auth_dir, None) if path.exists()] if doc_meta.file_exists else []
        needs_write = doc_meta.file_exists and (doc_meta.needs_yaml_rewrite or bool(stale_removals))
        if needs_write and allow_write:
            payloads = {config_path: _yaml_bytes(config)} if doc_meta.needs_yaml_rewrite else {}
            _try_commit_upgrade(payloads, stale_removals)
        return config, needs_write

    if config.provider.type == "google_gemini":
        try:
            credentials = _read_json_object(auth_dir / GEMINI_AUTH_FILENAME, "Google Gemini credentials")
            config._api_key = _gemini_key(_credential_text(credentials, "api_key", "Google Gemini API key"))
        except (ConfigurationError, ValueError, TypeError):
            raise ConfigurationError("Unable to load valid Google Gemini credentials.", context={"provider": "google_gemini", "reason": "invalid_candidate"}) from None
    elif config.provider.type == "deepseek":
        try:
            credentials = _read_json_object(auth_dir / DEEPSEEK_AUTH_FILENAME, "DeepSeek credentials")
            config._api_key = _deepseek_key(_credential_text(credentials, "api_key", "DeepSeek API key"))
        except (ConfigurationError, ValueError, TypeError):
            raise ConfigurationError("Unable to load valid DeepSeek credentials.", context={"provider": "deepseek", "reason": "invalid_candidate"}) from None
    elif config.provider.type == "openai":
        try:
            credentials = _read_json_object(auth_dir / OPENAI_AUTH_FILENAME, "OpenAI credentials")
            config._api_key = _openai_key(_credential_text(credentials, "api_key", "OpenAI API key"))
        except (ConfigurationError, ValueError, TypeError):
            raise ConfigurationError("Unable to load valid OpenAI credentials.", context={"provider": "openai", "reason": "invalid_candidate"}) from None
    elif config.provider.type == "kimi":
        try:
            credentials = _read_json_object(auth_dir / KIMI_AUTH_FILENAME, "Kimi credentials")
            config._api_key = _gemini_key(_credential_text(credentials, "api_key", "Kimi API key"))
        except (ConfigurationError, ValueError, TypeError):
            raise ConfigurationError("Unable to load valid Kimi credentials.", context={"provider": "kimi", "reason": "invalid_candidate"}) from None
    elif config.provider.type == "azure_openai":
        try:
            if config.provider.auth_mode == "credential":
                config._api_key = ""
            else:
                credentials = _read_json_object(auth_dir / AZURE_AUTH_FILENAME, "Azure OpenAI credentials")
                config._api_key = _credential_text(credentials, "api_key", "Azure OpenAI API key")
        except ConfigurationError:
            raise ConfigurationError("Unable to load valid Azure OpenAI credentials.", context={"provider": "azure_openai", "reason": "invalid_candidate"}) from None
    elif config.provider.type == "github_copilot":
        try:
            github_token = _read_json_object(auth_dir / GITHUB_AUTH_FILENAME, "GitHub OAuth credentials")
            provider_token = _read_json_object(auth_dir / GITHUB_PROVIDER_AUTH_FILENAME, "GitHub Copilot provider credentials")
            _credential_text(github_token, "access_token", "GitHub OAuth access token")
            _credential_text(provider_token, "token", "GitHub Copilot provider token")
            _credential_text(provider_token, "plan", "GitHub Copilot plan")
        except ConfigurationError:
            raise ConfigurationError("Unable to load valid GitHub Copilot credentials.", context={"provider": "github_copilot", "reason": "invalid_candidate"}) from None
        if not doc_meta.had_explicit_auth_mode:
            inferred_mode = _infer_github_auth_mode(github_token, provider_token)
            if inferred_mode != config.provider.auth_mode:
                config = config.model_copy(update={"provider": _GitHubCopilotProviderRecord(type="github_copilot", auth_mode=inferred_mode, model=config.provider.model)})
        elif config.provider.auth_mode == "device_flow":
            github_token, provider_token, gh_changed, prov_changed = _scrub_github_device_flow_metadata(github_token, provider_token)
            if gh_changed:
                auth_payloads[auth_dir / GITHUB_AUTH_FILENAME] = _json_bytes(github_token)
            if prov_changed:
                auth_payloads[auth_dir / GITHUB_PROVIDER_AUTH_FILENAME] = _json_bytes(provider_token)
        config._github_token = github_token
        config._provider_token = provider_token
    else:
        raise ConfigurationError("Unsupported user Provider configuration.", context={"provider": config.provider.type})

    stale_removals = [path for path in _inactive_auth_paths(auth_dir, config.provider) if path.exists()] if doc_meta.file_exists else []
    needs_write = doc_meta.file_exists and (doc_meta.needs_yaml_rewrite or bool(auth_payloads) or bool(stale_removals))
    if needs_write and allow_write:
        payloads = dict(auth_payloads)
        if doc_meta.needs_yaml_rewrite:
            payloads[config_path] = _yaml_bytes(config)
        _try_commit_upgrade(payloads, stale_removals)
    return config, needs_write


def _try_commit_upgrade(payloads: Mapping[Path, bytes], removals: list[Path]) -> None:
    try:
        _commit_replacement(payloads, removals)
    except ConfigurationError as exc:
        if _is_readonly_os_error(exc.__cause__):
            return
        raise


def _read_json_object(path: Path, description: str) -> dict[str, object]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        raise ConfigurationError(f"Unable to read {description}.", context={"path": str(path)}) from None
    if not isinstance(data, dict):
        raise ConfigurationError(f"{description} must contain a JSON object.", context={"path": str(path)})
    return data


def _credential_text(data: Mapping[str, object], key: str, description: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ConfigurationError(f"{description} is required.")
    return value


def _yaml_bytes(config: UserProviderConfig) -> bytes:
    return yaml.safe_dump(config.model_dump(mode="json"), sort_keys=False).encode("utf-8")


def _json_bytes(data: Mapping[str, object]) -> bytes:
    return json.dumps(dict(data), separators=(",", ":")).encode("utf-8")


def _commit_replacement(payloads: Mapping[Path, bytes], removals: list[Path], *, provider: str | None = None) -> None:
    affected = list(dict.fromkeys([*payloads, *removals]))
    snapshots: dict[Path, bytes | None] = {}
    staged: dict[Path, Path] = {}
    try:
        for path in affected:
            snapshots[path] = path.read_bytes() if path.exists() else None
        for path, payload in payloads.items():
            staged[path] = _stage_write(path, payload)
        for path, temporary_path in staged.items():
            temporary_path.replace(path)
        for path in removals:
            path.unlink(missing_ok=True)
    except OSError as exc:
        restored = _restore_snapshots(snapshots)
        context = {"provider": provider, "reason": "storage" if restored else "internal"} if provider else None
        raise ConfigurationError("Unable to persist user Provider configuration.", context=context) from exc
    finally:
        for temporary_path in staged.values():
            temporary_path.unlink(missing_ok=True)


def _restore_snapshots(snapshots: Mapping[Path, bytes | None]) -> bool:
    restored = True
    for path, payload in snapshots.items():
        try:
            if payload is None:
                path.unlink(missing_ok=True)
            else:
                _atomic_write(path, payload)
        except OSError:
            restored = False
    return restored


def _atomic_write(path: Path, payload: bytes) -> None:
    temporary_path = _stage_write(path, payload)
    try:
        temporary_path.replace(path)
    finally:
        temporary_path.unlink(missing_ok=True)


def _stage_write(path: Path, payload: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temporary_path = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as temporary_file:
            temporary_file.write(payload)
            temporary_file.flush()
            os.fsync(temporary_file.fileno())
    except OSError:
        temporary_path.unlink(missing_ok=True)
        raise
    return temporary_path
