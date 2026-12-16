# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from __future__ import annotations

import json
import os
from contextlib import suppress
from typing import TYPE_CHECKING

from fsq_agent.config._paths import _user_config_root
from fsq_agent.config._user_provider import _atomic_write, _user_config_lock
from fsq_agent.models import ConfigurationError, validate_runtime_secret_name

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

USER_SECRETS_FILENAME = "secrets.json"
USER_SECRETS_VERSION = 1
MAX_RUNTIME_SECRET_VALUE_LENGTH = 8192


def _secrets_file_path(root: Path) -> Path:
    return root / USER_SECRETS_FILENAME


def _validate_secret_value(value: object, *, name: str, reason: str = "invalid_secret_value") -> str:
    if not isinstance(value, str):
        raise ConfigurationError(
            "Runtime secret value must be a non-empty string.",
            context={"name": name, "reason": reason},
        )
    if value == "" or value.strip() == "":
        raise ConfigurationError(
            "Runtime secret value must not be empty or blank.",
            context={"name": name, "reason": reason},
        )
    if "\x00" in value:
        raise ConfigurationError(
            "Runtime secret value must not contain NUL bytes.",
            context={"name": name, "reason": reason},
        )
    if len(value) > MAX_RUNTIME_SECRET_VALUE_LENGTH:
        raise ConfigurationError(
            f"Runtime secret value exceeds maximum allowed length ({MAX_RUNTIME_SECRET_VALUE_LENGTH} characters).",
            context={"name": name, "reason": reason},
        )
    return value


def _validate_name(name: object) -> str:
    try:
        return validate_runtime_secret_name(name)
    except (ValueError, TypeError) as exc:
        raise ConfigurationError(
            str(exc),
            context={"reason": "invalid_secret_name"},
        ) from exc


def _read_secrets_unlocked(path: Path) -> dict[str, str]:
    if not path.exists() and not path.is_symlink():
        return {}
    if path.is_symlink() or not path.is_file():
        raise ConfigurationError(
            "User runtime secrets file must be a regular file.",
            context={"path": str(path), "reason": "invalid_secrets_store"},
        )
    try:
        raw_text = path.read_text(encoding="utf-8")
        payload = json.loads(raw_text)
    except (OSError, UnicodeError, ValueError) as exc:
        raise ConfigurationError(
            "User runtime secrets file is unreadable or malformed.",
            context={"path": str(path), "reason": "invalid_secrets_store"},
        ) from exc
    if not isinstance(payload, dict):
        raise ConfigurationError(
            "User runtime secrets file must contain a JSON object.",
            context={"path": str(path), "reason": "invalid_secrets_store"},
        )
    version = payload.get("version")
    if version != USER_SECRETS_VERSION or isinstance(version, bool):
        raise ConfigurationError(
            "Unsupported user runtime secrets file version.",
            context={"path": str(path), "reason": "invalid_secrets_store"},
        )
    raw_secrets = payload.get("secrets")
    if not isinstance(raw_secrets, dict):
        raise ConfigurationError(
            "User runtime secrets file must contain a 'secrets' mapping.",
            context={"path": str(path), "reason": "invalid_secrets_store"},
        )
    parsed: dict[str, str] = {}
    for raw_name, raw_value in raw_secrets.items():
        if not isinstance(raw_name, str):
            raise ConfigurationError(
                "User runtime secrets file contains a non-string secret name.",
                context={"path": str(path), "reason": "invalid_secrets_store"},
            )
        normalized_name = _validate_name(raw_name)
        if not isinstance(raw_value, str) or raw_value == "" or "\x00" in raw_value or len(raw_value) > MAX_RUNTIME_SECRET_VALUE_LENGTH:
            raise ConfigurationError(
                "User runtime secrets file contains an invalid secret value.",
                context={"path": str(path), "name": normalized_name, "reason": "invalid_secrets_store"},
            )
        parsed[normalized_name] = raw_value
    return parsed


def _write_secrets_unlocked(path: Path, secrets: Mapping[str, str]) -> None:
    payload = {
        "version": USER_SECRETS_VERSION,
        "secrets": {name: secrets[name] for name in sorted(secrets)},
    }
    encoded = (json.dumps(payload, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    try:
        _atomic_write(path, encoded)
        if os.name != "nt":
            with suppress(OSError):
                path.chmod(0o600)
    except OSError as exc:
        raise ConfigurationError(
            "Unable to write user runtime secrets store.",
            context={"path": str(path), "reason": "storage"},
        ) from exc


def load_user_runtime_secrets(user_config_root: str | Path | None = None) -> dict[str, str]:
    """Read-only load of local user runtime secrets from <user-config-root>/secrets.json."""
    root = _user_config_root(user_config_root)
    path = _secrets_file_path(root)
    if not root.exists():
        return {}
    with _user_config_lock(root, initialize_missing=False, allow_readonly_fallback=True):
        return _read_secrets_unlocked(path)


def list_user_runtime_secret_names(user_config_root: str | Path | None = None) -> tuple[str, ...]:
    """Return sorted secret names stored in <user-config-root>/secrets.json without exposing values."""
    return tuple(sorted(load_user_runtime_secrets(user_config_root)))


def set_user_runtime_secret(name: str, value: str, *, user_config_root: str | Path | None = None) -> tuple[str, ...]:
    """Atomically store or update one named runtime secret in <user-config-root>/secrets.json."""
    normalized_name = _validate_name(name)
    validated_value = _validate_secret_value(value, name=normalized_name)
    root = _user_config_root(user_config_root)
    path = _secrets_file_path(root)
    with _user_config_lock(root, initialize_missing=True):
        secrets = _read_secrets_unlocked(path)
        secrets[normalized_name] = validated_value
        _write_secrets_unlocked(path, secrets)
        return tuple(sorted(secrets))


def delete_user_runtime_secret(name: str, *, user_config_root: str | Path | None = None) -> bool:
    """Atomically remove one named runtime secret from <user-config-root>/secrets.json. Returns True if removed."""
    normalized_name = _validate_name(name)
    root = _user_config_root(user_config_root)
    path = _secrets_file_path(root)
    if not root.exists() or (not path.exists() and not path.is_symlink()):
        return False
    with _user_config_lock(root, initialize_missing=True):
        secrets = _read_secrets_unlocked(path)
        if normalized_name not in secrets:
            return False
        del secrets[normalized_name]
        _write_secrets_unlocked(path, secrets)
        return True
