# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from fsq_agent.application.contracts import (
    ApplicationError,
    ApplicationErrorCategory,
    ApplicationErrorCode,
)
from fsq_agent.models import ConfigurationError, FsqAgentError


def sanitize_configuration_error_details(context: dict[str, object] | None) -> dict[str, object]:
    if not isinstance(context, dict):
        return {}
    sanitized: dict[str, object] = {}
    for key, value in context.items():
        if key == "errors" and isinstance(value, list):
            sanitized[key] = [{err_key: err_val for err_key, err_val in item.items() if err_key not in {"input", "ctx", "url"}} if isinstance(item, dict) else item for item in value]
        else:
            sanitized[key] = value
    return sanitized


def normalize_application_error(error: Exception) -> ApplicationError:
    if isinstance(error, ApplicationError):
        return error
    if isinstance(error, ConfigurationError):
        return ApplicationError(
            code=ApplicationErrorCode.CONFIGURATION_INVALID,
            category=ApplicationErrorCategory.CONFIGURATION,
            message=str(error),
            action="Review the FSQ runtime and Provider configuration.",
            details=sanitize_configuration_error_details(error.context),
        )
    if isinstance(error, FsqAgentError):
        return ApplicationError(
            code=ApplicationErrorCode.INTERNAL_ERROR,
            category=ApplicationErrorCategory.INTERNAL,
            message=str(error),
            action="Inspect the Run artifacts and retry.",
            details=error.context,
        )
    if isinstance(error, (ConnectionError, TimeoutError)):
        return ApplicationError(
            code=ApplicationErrorCode.PROVIDER_UNAVAILABLE,
            category=ApplicationErrorCategory.UNAVAILABLE,
            message=str(error) or "Provider or environment is unavailable.",
            action="Check provider credentials, network access, and environment readiness.",
        )
    return ApplicationError(
        code=ApplicationErrorCode.INTERNAL_ERROR,
        category=ApplicationErrorCategory.INTERNAL,
        message="FSQ encountered an internal error.",
        action="Inspect diagnostics and retry.",
        details={"exception_type": error.__class__.__name__},
    )
