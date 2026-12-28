# Module: telemetry

## Purpose

Own opt-in synchronous Azure Application Insights telemetry reporting for Strict and Explore execution (`TestStepExecuted` step metrics and `TestCaseExecuted` case events). Telemetry reads only tool-agnostic process environment variables (`APPLICATIONINSIGHTS_CONNECTION_STRING` and optional `TELEMETRY_CUSTOM_PROPERTIES`), embeds no hardcoded keys or endpoints, adds no CLI flags, and never affects execution verdicts, artifacts, or exit status. It does not own local Run event timelines (`observation`), Run lifecycle persistence (`execution`), or Provider/application configuration (`config`).

## Dependencies

- Internal project dependencies: `models` (`RunnerStepResult`, `RunMetadata`, `RunExecutionResult`).
- External dependencies: `httpx` (synchronous HTTP transport to Azure Monitor Track v2 `/v2/track`) and Python standard library (`datetime`, `importlib.metadata`, `json`, `logging`, `os`, `platform`, `urllib.parse`).
- Forbidden dependencies: `adapters`, `application`, `execution`, `core`, `drivers`, `harnesses`, `config`, `providers`, `agent`, `agent_engine`, `ai_services`.

## Public Interface

Exported through `fsq_agent.telemetry.__init__`:

- `TelemetryConfig`: immutable validated configuration containing `instrumentation_key`, `ingestion_endpoint`, and validated `custom_properties: dict[str, str]`.
- `TelemetryReporter`: runtime-checkable protocol defining `report_step(...) -> None`, `report_case(...) -> None`, `report_persisted_run(...) -> None`, and `close() -> None`.
- `NoOpTelemetryReporter`: no-op implementation used when `APPLICATIONINSIGHTS_CONNECTION_STRING` is unset or invalid.
- `ApplicationInsightsTelemetryReporter`: synchronous `httpx.Client`-backed reporter posting Azure Monitor Track v2 envelope payloads to `{ingestion_endpoint}/v2/track`.
- `load_telemetry_config(env: Mapping[str, str] | None = None) -> TelemetryConfig | None`: parses `APPLICATIONINSIGHTS_CONNECTION_STRING` and optional JSON `TELEMETRY_CUSTOM_PROPERTIES`; returns `None` when `APPLICATIONINSIGHTS_CONNECTION_STRING` is absent, empty, or malformed.
- `create_telemetry_reporter(*, env: Mapping[str, str] | None = None, default_run_source: str | None = None) -> TelemetryReporter`: returns `ApplicationInsightsTelemetryReporter` when valid configuration is present and `NoOpTelemetryReporter` otherwise.

## Internal Structure

- `__init__.py`: public exports only.
- `_config.py`: connection string parsing, `TELEMETRY_CUSTOM_PROPERTIES` JSON parsing and validation, `RunSource` resolution, host `OsName` normalization, and package `FsqVersion` lookup.
- `_client.py`: `TelemetryReporter` protocol, `NoOpTelemetryReporter`, `ApplicationInsightsTelemetryReporter`, and Azure Monitor Track v2 envelope builders for step and case telemetry.
- `SPEC.md`: module specification.

## Python Architecture

- Architecture level: Level 2 Simple Package.
- Public API: `TelemetryConfig`, `TelemetryReporter`, `NoOpTelemetryReporter`, `ApplicationInsightsTelemetryReporter`, `load_telemetry_config`, `create_telemetry_reporter`.
- Internal modules: `_config.py`, `_client.py`.
- Domain boundaries: telemetry configuration parsing, property allowlisting/protection, and synchronous Track v2 HTTP reporting.
- Boundary models: immutable `TelemetryConfig` and `models`-owned `RunnerStepResult`, `RunMetadata`, and `RunExecutionResult`.
- Dependency direction: `application` and `adapters` depend on `telemetry`; `telemetry` depends only on `models` and `httpx`. `core` and `execution` remain decoupled from `telemetry` via generic callbacks.
- Rationale: telemetry is a focused, stateless reporting package with no persistence, orchestration, or domain aggregate complexity.

## Error Handling

All telemetry operations are fail-open:

- Absent or malformed `APPLICATIONINSIGHTS_CONNECTION_STRING` returns `None` / `NoOpTelemetryReporter` (logging a warning on malformed input without logging raw connection string secrets/keys).
- Malformed `TELEMETRY_CUSTOM_PROPERTIES` JSON or non-object payloads log a warning and fall back to empty custom properties without disabling built-in telemetry. Invalid individual entries (non-primitive values, empty/oversized keys or values, or keys beyond the limit) are skipped with a warning.
- HTTP transport errors, timeouts (`10.0s` for step and case reports), non-2xx responses, and unexpected serialization failures are caught and logged as warnings. Telemetry never raises exceptions to callers and never alters Run outcomes, persisted evidence, or process exit codes.

## Current Invariants

- Opt-in only: no Instrumentation Key or Connection String is hardcoded in source or package defaults. When `APPLICATIONINSIGHTS_CONNECTION_STRING` is unset, `create_telemetry_reporter` returns `NoOpTelemetryReporter` and performs zero network I/O.
- Connection string parsing extracts `InstrumentationKey` and `IngestionEndpoint` (normalizing trailing `/` and requiring an `http://` or `https://` scheme).
- Two telemetry payload types are emitted for both Strict (`ExecutionMode="strict"`) and Explore (`ExecutionMode="explore"`) execution:
  1. Step-level metric `TestStepExecuted` (`MetricData`, `value=1`, skipped steps with `status == "skipped"` are not emitted): properties include `CaseName` (`""` when no Case ID exists, never Goal text), `Platform`, `ActionName`, `StepKind`, `Status` (`"Passed"` when `status == "passed"`, `"Failed"` otherwise), `FailureCategory` (`"none"` when absent), `DurationMs`, `ExecutionMode`, `SandboxBackend` (`"none"` or `"wsb"`), `RunSource`, `FsqVersion`, `OsName`, plus non-conflicting custom properties.
  2. Case-level custom event `TestCaseExecuted` (`EventData`, `name="TestCaseExecuted"`): properties include `CaseName` (`""` when no Case ID exists, never Goal text), `Platform`, `ExecutionMode`, `SandboxBackend` (`"none"` or `"wsb"`), `Status`, `FailureCategory` (`"none"` when absent), `DurationMs`, `StepCount`, `PassedStepCount`, `FailedStepCount`, `RunSource`, `FsqVersion`, `OsName`, plus non-conflicting custom properties.
- `RunSource` resolution precedence: valid `TELEMETRY_CUSTOM_PROPERTIES["RunSource"]` > explicit `default_run_source` (for example `"ControlPlane"`) > `"CI"` when any standard CI environment variable (`TF_BUILD`, `GITHUB_ACTIONS`, `CI`, `GITLAB_CI`, `JENKINS_URL`) is truthy > `"CLI"`.
- Custom property guardrails: `TELEMETRY_CUSTOM_PROPERTIES` accepts at most 20 flat entries with `str | int | float | bool` values (converted to string), key length `<= 64`, and stringified value length `<= 256`. Built-in core property names are protected and cannot be overwritten by custom properties, except `RunSource`.
- `OsName` is normalized from `platform.system().lower()` (`"darwin"` mapped to `"macos"`, empty fallback `"unknown"`).
- `report_persisted_run(metadata, execution_result, *, sandbox_backend="wsb")` emits `TestStepExecuted` for each non-skipped executed leaf step in `execution_result.steps` followed by `TestCaseExecuted` for the Run, preserving identical schemas between direct host runs and host-side WSB recovery reporting.
