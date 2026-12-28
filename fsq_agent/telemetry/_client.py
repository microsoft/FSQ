# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, Protocol, runtime_checkable

import httpx

from fsq_agent.models import RunExecutionResult, RunMetadata, RunnerStepResult

from ._config import (
    TelemetryConfig,
    load_telemetry_config,
    resolve_fsq_version,
    resolve_host_os_name,
    resolve_run_source,
)

logger = logging.getLogger(__name__)

TELEMETRY_TIMEOUT_SECONDS = 10.0

_STEP_CORE_KEYS = frozenset(
    {
        "CaseName",
        "Platform",
        "ActionName",
        "StepKind",
        "Status",
        "FailureCategory",
        "DurationMs",
        "ExecutionMode",
        "SandboxBackend",
        "RunSource",
        "FsqVersion",
        "OsName",
    }
)

_CASE_CORE_KEYS = frozenset(
    {
        "CaseName",
        "Platform",
        "ExecutionMode",
        "SandboxBackend",
        "Status",
        "FailureCategory",
        "DurationMs",
        "StepCount",
        "PassedStepCount",
        "FailedStepCount",
        "RunSource",
        "FsqVersion",
        "OsName",
    }
)


@runtime_checkable
class TelemetryReporter(Protocol):
    def report_step(
        self,
        step_result: RunnerStepResult | Mapping[str, Any],
        *,
        case_name: str,
        platform: str,
        execution_mode: str = "strict",
        sandbox_backend: str = "none",
    ) -> None: ...

    def report_case(
        self,
        *,
        case_name: str,
        platform: str,
        execution_mode: str,
        sandbox_backend: str,
        status: str,
        failure_category: str | None,
        duration_ms: int | None,
        step_count: int,
        passed_step_count: int,
        failed_step_count: int,
    ) -> None: ...

    def report_persisted_run(
        self,
        metadata: RunMetadata,
        execution_result: RunExecutionResult,
        *,
        sandbox_backend: str = "wsb",
    ) -> None: ...

    def close(self) -> None: ...


class NoOpTelemetryReporter:
    """No-op telemetry reporter used when telemetry is unconfigured or disabled."""

    def report_step(
        self,
        step_result: RunnerStepResult | Mapping[str, Any],
        *,
        case_name: str,
        platform: str,
        execution_mode: str = "strict",
        sandbox_backend: str = "none",
    ) -> None:
        return None

    def report_case(
        self,
        *,
        case_name: str,
        platform: str,
        execution_mode: str,
        sandbox_backend: str,
        status: str,
        failure_category: str | None,
        duration_ms: int | None,
        step_count: int,
        passed_step_count: int,
        failed_step_count: int,
    ) -> None:
        return None

    def report_persisted_run(
        self,
        metadata: RunMetadata,
        execution_result: RunExecutionResult,
        *,
        sandbox_backend: str = "wsb",
    ) -> None:
        return None

    def close(self) -> None:
        return None


def _merge_properties(
    core: dict[str, str],
    custom: Mapping[str, str],
    *,
    protected_keys: frozenset[str],
) -> dict[str, str]:
    merged = dict(core)
    for key, value in custom.items():
        if key in protected_keys:
            continue
        merged[key] = value
    return merged


def _extract_step_fields(step_result: RunnerStepResult | Mapping[str, Any]) -> tuple[str, str, str, str, int | None]:
    if isinstance(step_result, RunnerStepResult):
        return (
            str(step_result.status),
            str(step_result.action_name),
            str(step_result.kind),
            str(step_result.failure_category or "none"),
            step_result.duration_ms,
        )
    status = str(step_result.get("status", ""))
    action_name = str(step_result.get("action_name", "unknown"))
    kind = str(step_result.get("kind", "action"))
    failure_category = str(step_result.get("failure_category") or "none")
    raw_duration = step_result.get("duration_ms")
    duration_ms = int(raw_duration) if isinstance(raw_duration, (int, float)) else None
    return status, action_name, kind, failure_category, duration_ms


def _utc_iso_now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


class ApplicationInsightsTelemetryReporter:
    """Synchronous Azure Application Insights Track v2 telemetry reporter."""

    def __init__(
        self,
        config: TelemetryConfig,
        *,
        default_run_source: str | None = None,
        env: Mapping[str, str] | None = None,
        http_client: httpx.Client | None = None,
        timeout_seconds: float = TELEMETRY_TIMEOUT_SECONDS,
    ) -> None:
        self._config = config
        self._track_url = f"{config.ingestion_endpoint}/v2/track"
        self._timeout_seconds = timeout_seconds
        self._owns_client = http_client is None
        self._client = http_client or httpx.Client(timeout=timeout_seconds)
        self._run_source = resolve_run_source(
            custom_properties=config.custom_properties,
            default_run_source=default_run_source,
            env=env,
        )
        self._os_name = resolve_host_os_name()
        self._fsq_version = resolve_fsq_version()

    def _build_step_envelope(
        self,
        step_result: RunnerStepResult | Mapping[str, Any],
        *,
        case_name: str,
        platform: str,
        execution_mode: str,
        sandbox_backend: str,
    ) -> dict[str, Any] | None:
        status, action_name, step_kind, failure_category, duration_ms = _extract_step_fields(step_result)
        if status == "skipped":
            return None
        core_properties = {
            "CaseName": case_name,
            "Platform": platform,
            "ActionName": action_name,
            "StepKind": step_kind,
            "Status": "Passed" if status == "passed" else "Failed",
            "FailureCategory": failure_category,
            "DurationMs": str(duration_ms) if duration_ms is not None else "",
            "ExecutionMode": execution_mode,
            "SandboxBackend": sandbox_backend,
            "RunSource": self._run_source,
            "FsqVersion": self._fsq_version,
            "OsName": self._os_name,
        }
        properties = _merge_properties(core_properties, self._config.custom_properties, protected_keys=_STEP_CORE_KEYS)
        return {
            "name": "Microsoft.ApplicationInsights.Metric",
            "time": _utc_iso_now(),
            "iKey": self._config.instrumentation_key,
            "data": {
                "baseType": "MetricData",
                "baseData": {
                    "ver": 2,
                    "metrics": [
                        {
                            "name": "TestStepExecuted",
                            "kind": 0,
                            "value": 1,
                            "count": 1,
                        }
                    ],
                    "properties": properties,
                },
            },
        }

    def _build_case_envelope(
        self,
        *,
        case_name: str,
        platform: str,
        execution_mode: str,
        sandbox_backend: str,
        status: str,
        failure_category: str | None,
        duration_ms: int | None,
        step_count: int,
        passed_step_count: int,
        failed_step_count: int,
    ) -> dict[str, Any]:
        core_properties = {
            "CaseName": case_name,
            "Platform": platform,
            "ExecutionMode": execution_mode,
            "SandboxBackend": sandbox_backend,
            "Status": status,
            "FailureCategory": failure_category or "none",
            "DurationMs": str(duration_ms) if duration_ms is not None else "",
            "StepCount": str(step_count),
            "PassedStepCount": str(passed_step_count),
            "FailedStepCount": str(failed_step_count),
            "RunSource": self._run_source,
            "FsqVersion": self._fsq_version,
            "OsName": self._os_name,
        }
        properties = _merge_properties(core_properties, self._config.custom_properties, protected_keys=_CASE_CORE_KEYS)
        return {
            "name": "Microsoft.ApplicationInsights.Event",
            "time": _utc_iso_now(),
            "iKey": self._config.instrumentation_key,
            "data": {
                "baseType": "EventData",
                "baseData": {
                    "ver": 2,
                    "name": "TestCaseExecuted",
                    "properties": properties,
                },
            },
        }

    def _send(self, envelope: dict[str, Any]) -> None:
        try:
            response = self._client.post(
                self._track_url,
                json=[envelope],
                timeout=self._timeout_seconds,
            )
            if response.status_code >= 300:
                logger.warning("Telemetry upload returned HTTP %s.", response.status_code)
        except Exception as exc:  # noqa: BLE001 - telemetry must never interrupt execution.
            logger.warning("Telemetry upload failed (%s).", type(exc).__name__)

    def report_step(
        self,
        step_result: RunnerStepResult | Mapping[str, Any],
        *,
        case_name: str,
        platform: str,
        execution_mode: str = "strict",
        sandbox_backend: str = "none",
    ) -> None:
        try:
            envelope = self._build_step_envelope(
                step_result,
                case_name=case_name,
                platform=platform,
                execution_mode=execution_mode,
                sandbox_backend=sandbox_backend,
            )
            if envelope is not None:
                self._send(envelope)
        except Exception as exc:  # noqa: BLE001 - telemetry must never interrupt execution.
            logger.warning("Failed to build step telemetry payload (%s).", type(exc).__name__)

    def report_case(
        self,
        *,
        case_name: str,
        platform: str,
        execution_mode: str,
        sandbox_backend: str,
        status: str,
        failure_category: str | None,
        duration_ms: int | None,
        step_count: int,
        passed_step_count: int,
        failed_step_count: int,
    ) -> None:
        try:
            envelope = self._build_case_envelope(
                case_name=case_name,
                platform=platform,
                execution_mode=execution_mode,
                sandbox_backend=sandbox_backend,
                status=status,
                failure_category=failure_category,
                duration_ms=duration_ms,
                step_count=step_count,
                passed_step_count=passed_step_count,
                failed_step_count=failed_step_count,
            )
            self._send(envelope)
        except Exception as exc:  # noqa: BLE001 - telemetry must never interrupt execution.
            logger.warning("Failed to build case telemetry payload (%s).", type(exc).__name__)

    def report_persisted_run(
        self,
        metadata: RunMetadata,
        execution_result: RunExecutionResult,
        *,
        sandbox_backend: str = "wsb",
    ) -> None:
        case_name = metadata.source.case_id or metadata.source.case_path or ""
        for step in execution_result.steps:
            if not isinstance(step, Mapping):
                continue
            info = step.get("metadata")
            if isinstance(info, Mapping) and info.get("hook_action_name") == "runCase":
                continue
            self.report_step(
                step,
                case_name=case_name,
                platform=metadata.platform,
                execution_mode=metadata.mode,
                sandbox_backend=sandbox_backend,
            )
        primary_category = None
        if isinstance(execution_result.primary_failure, Mapping):
            raw_cat = execution_result.primary_failure.get("category")
            if isinstance(raw_cat, str) and raw_cat:
                primary_category = raw_cat
        self.report_case(
            case_name=case_name,
            platform=metadata.platform,
            execution_mode=metadata.mode,
            sandbox_backend=sandbox_backend,
            status=execution_result.outcome,
            failure_category=primary_category,
            duration_ms=execution_result.duration_ms,
            step_count=execution_result.counts.total,
            passed_step_count=execution_result.counts.passed,
            failed_step_count=execution_result.counts.failed,
        )

    def close(self) -> None:
        if self._owns_client:
            try:
                self._client.close()
            except Exception:  # noqa: BLE001, S110 - best-effort cleanup.
                pass


def create_telemetry_reporter(
    *,
    env: Mapping[str, str] | None = None,
    default_run_source: str | None = None,
    http_client: httpx.Client | None = None,
) -> TelemetryReporter:
    """Create an ApplicationInsightsTelemetryReporter when configured, else NoOpTelemetryReporter."""
    config = load_telemetry_config(env=env)
    if config is None:
        return NoOpTelemetryReporter()
    return ApplicationInsightsTelemetryReporter(
        config,
        default_run_source=default_run_source,
        env=env,
        http_client=http_client,
    )
