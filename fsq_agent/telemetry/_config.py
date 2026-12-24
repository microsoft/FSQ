# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from __future__ import annotations

import importlib.metadata
import json
import logging
import os
import platform
from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import urlparse

if TYPE_CHECKING:
    from collections.abc import Mapping

logger = logging.getLogger(__name__)

CONNECTION_STRING_ENV_VAR = "APPLICATIONINSIGHTS_CONNECTION_STRING"
CUSTOM_PROPERTIES_ENV_VAR = "TELEMETRY_CUSTOM_PROPERTIES"

MAX_CUSTOM_PROPERTIES = 20
MAX_CUSTOM_KEY_LENGTH = 64
MAX_CUSTOM_VALUE_LENGTH = 256

_CI_ENV_VARS: tuple[str, ...] = (
    "TF_BUILD",
    "GITHUB_ACTIONS",
    "CI",
    "GITLAB_CI",
    "JENKINS_URL",
)


@dataclass(frozen=True)
class TelemetryConfig:
    instrumentation_key: str
    ingestion_endpoint: str
    custom_properties: dict[str, str]


def parse_connection_string(raw: str) -> tuple[str, str] | None:
    """Parse InstrumentationKey and IngestionEndpoint from an Application Insights connection string."""
    parts: dict[str, str] = {}
    for segment in raw.split(";"):
        stripped = segment.strip()
        if not stripped:
            continue
        key, sep, value = stripped.partition("=")
        if not sep:
            continue
        normalized_key = key.strip().lower()
        normalized_value = value.strip()
        if normalized_key and normalized_value:
            parts[normalized_key] = normalized_value

    ikey = parts.get("instrumentationkey", "")
    endpoint = parts.get("ingestionendpoint", "").rstrip("/")
    if not ikey or not endpoint:
        return None
    parsed = urlparse(endpoint)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return None
    return ikey, endpoint


def parse_custom_properties(raw: str | None) -> dict[str, str]:
    """Parse and validate TELEMETRY_CUSTOM_PROPERTIES JSON object into flat string pairs."""
    if raw is None or not raw.strip():
        return {}
    try:
        decoded = json.loads(raw)
    except Exception:  # noqa: BLE001 - malformed telemetry env must never fail callers.
        logger.warning("Ignoring invalid %s JSON payload.", CUSTOM_PROPERTIES_ENV_VAR)
        return {}
    if not isinstance(decoded, dict):
        logger.warning("Ignoring %s because it must be a JSON object.", CUSTOM_PROPERTIES_ENV_VAR)
        return {}

    validated: dict[str, str] = {}
    for key, value in decoded.items():
        if len(validated) >= MAX_CUSTOM_PROPERTIES:
            logger.warning("Truncating %s to %d entries.", CUSTOM_PROPERTIES_ENV_VAR, MAX_CUSTOM_PROPERTIES)
            break
        if not isinstance(key, str) or not key.strip() or len(key) > MAX_CUSTOM_KEY_LENGTH:
            logger.warning("Skipping invalid key in %s.", CUSTOM_PROPERTIES_ENV_VAR)
            continue
        if isinstance(value, bool):
            text = "true" if value else "false"
        elif isinstance(value, (str, int, float)):
            text = str(value)
        else:
            logger.warning("Skipping non-primitive value for key %r in %s.", key, CUSTOM_PROPERTIES_ENV_VAR)
            continue
        if len(text) > MAX_CUSTOM_VALUE_LENGTH:
            logger.warning("Skipping oversized value for key %r in %s.", key, CUSTOM_PROPERTIES_ENV_VAR)
            continue
        validated[key.strip()] = text
    return validated


def load_telemetry_config(env: Mapping[str, str] | None = None) -> TelemetryConfig | None:
    """Load opt-in telemetry configuration from environment variables."""
    source_env: Mapping[str, str] = os.environ if env is None else env
    raw_connection = source_env.get(CONNECTION_STRING_ENV_VAR, "").strip()
    if not raw_connection:
        return None
    parsed = parse_connection_string(raw_connection)
    if parsed is None:
        logger.warning(
            "Ignoring malformed %s; expected InstrumentationKey and http(s) IngestionEndpoint.",
            CONNECTION_STRING_ENV_VAR,
        )
        return None
    ikey, endpoint = parsed
    custom_properties = parse_custom_properties(source_env.get(CUSTOM_PROPERTIES_ENV_VAR))
    return TelemetryConfig(
        instrumentation_key=ikey,
        ingestion_endpoint=endpoint,
        custom_properties=custom_properties,
    )


def resolve_run_source(
    *,
    custom_properties: Mapping[str, str],
    default_run_source: str | None = None,
    env: Mapping[str, str] | None = None,
) -> str:
    """Resolve RunSource with precedence: custom RunSource > explicit default > CI detection > CLI."""
    custom_source = custom_properties.get("RunSource", "").strip()
    if custom_source:
        return custom_source
    if default_run_source and default_run_source.strip():
        return default_run_source.strip()
    source_env: Mapping[str, str] = os.environ if env is None else env
    for var in _CI_ENV_VARS:
        value = source_env.get(var, "").strip().lower()
        if value and value not in {"0", "false", "no"}:
            return "CI"
    return "CLI"


def resolve_host_os_name() -> str:
    """Return normalized host OS name without hostname or user details."""
    raw = platform.system().strip().lower()
    if raw == "darwin":
        return "macos"
    return raw or "unknown"


def resolve_fsq_version() -> str:
    """Return installed fsq-agent package version or 'unknown'."""
    try:
        return importlib.metadata.version("fsq-agent")
    except importlib.metadata.PackageNotFoundError:
        return "unknown"
