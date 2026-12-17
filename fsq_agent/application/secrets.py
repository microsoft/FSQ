# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from __future__ import annotations

from typing import TYPE_CHECKING

from fsq_agent.application.contracts.secrets import RuntimeSecretMutationResult, RuntimeSecretsListResult
from fsq_agent.application.contracts.shared import ApplicationError, ApplicationErrorCategory, ApplicationErrorCode
from fsq_agent.config import (
    delete_user_runtime_secret,
    list_user_runtime_secret_names,
    set_user_runtime_secret,
)
from fsq_agent.models import ConfigurationError, validate_runtime_secret_name

if TYPE_CHECKING:
    from pathlib import Path

__all__ = ["delete_runtime_secret", "list_runtime_secrets", "set_runtime_secret"]


def _secret_config_error(exc: ConfigurationError) -> ApplicationError:
    reason = str(exc.context.get("reason") or "")
    if reason in {"invalid_secret_name", "invalid_secret_value"}:
        return ApplicationError(
            code=ApplicationErrorCode.CONFIGURATION_INVALID,
            category=ApplicationErrorCategory.REQUEST_VALIDATION,
            message=str(exc),
            action="Provide a valid environment variable name (letters, digits, underscores) and a non-empty secret value.",
            details={"reason": reason},
        )
    return ApplicationError(
        code=ApplicationErrorCode.CONFIGURATION_INVALID,
        category=ApplicationErrorCategory.CONFIGURATION,
        message=str(exc),
        action="Repair or remove ~/.fsq/secrets.json and retry.",
        details={"reason": reason or "invalid_secrets_store"},
    )


def list_runtime_secrets(*, user_config_root: Path | None = None) -> RuntimeSecretsListResult:
    try:
        names = list_user_runtime_secret_names(user_config_root)
    except ConfigurationError as exc:
        raise _secret_config_error(exc) from None
    return RuntimeSecretsListResult(names=names)


def set_runtime_secret(*, name: str, value: str, user_config_root: Path | None = None) -> RuntimeSecretMutationResult:
    try:
        normalized_name = validate_runtime_secret_name(name)
    except (ValueError, TypeError) as exc:
        raise ApplicationError(
            code=ApplicationErrorCode.CONFIGURATION_INVALID,
            category=ApplicationErrorCategory.REQUEST_VALIDATION,
            message=str(exc),
            action="Provide a valid environment variable name (never KEY=VALUE).",
            details={"reason": "invalid_secret_name"},
        ) from None
    try:
        set_user_runtime_secret(normalized_name, value, user_config_root=user_config_root)
    except ConfigurationError as exc:
        raise _secret_config_error(exc) from None
    return RuntimeSecretMutationResult(name=normalized_name, status="saved")


def delete_runtime_secret(*, name: str, user_config_root: Path | None = None) -> RuntimeSecretMutationResult:
    try:
        normalized_name = validate_runtime_secret_name(name)
    except (ValueError, TypeError) as exc:
        raise ApplicationError(
            code=ApplicationErrorCode.CONFIGURATION_INVALID,
            category=ApplicationErrorCategory.REQUEST_VALIDATION,
            message=str(exc),
            action="Provide a valid environment variable name.",
            details={"reason": "invalid_secret_name"},
        ) from None
    try:
        removed = delete_user_runtime_secret(normalized_name, user_config_root=user_config_root)
    except ConfigurationError as exc:
        raise _secret_config_error(exc) from None
    if not removed:
        raise ApplicationError(
            code=ApplicationErrorCode.SECRET_NOT_FOUND,
            category=ApplicationErrorCategory.REQUEST_VALIDATION,
            message=f"Runtime secret '{normalized_name}' is not stored.",
            action="Run 'fsq secrets list' to view stored secret names.",
            details={"name": normalized_name},
        )
    return RuntimeSecretMutationResult(name=normalized_name, status="deleted")
