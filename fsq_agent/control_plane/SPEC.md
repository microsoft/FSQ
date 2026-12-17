# Module: control_plane compatibility entry

## Purpose

Preserve the documented server entry exports for canonical `adapters.control_plane`. Control Plane owns trusted-local HTTP/static delivery, one Explore/Strict/batch task boundary, stream recovery, safe report/evidence transport, and Provider presentation. It owns neither Workspace configuration nor execution, discovery, inference, or report semantics.

## Dependencies

- `models`: Uses shared task, result, run-event, runner-event, evidence, report, configuration-error, and capability-registry contracts.
- `application`: Shared Explore/Strict preparation and execution, host/target context, Case publication and replay, persisted Run/evidence/export operations, and user Provider operations.
- `execution`: Coordinates dynamic and deterministic runs, lifecycle ordering, cancellation/teardown, reporting inputs, and candidate Case recording.
- `config`: User Provider snapshot and settings composition through public entry points; no registered project state.
- `agent`: Runs Explore tasks through `FsqAgent` and emits existing safe `RunEvent` values.
- `case_dsl`: Discovers and validates strict Cases through canonical `FsqCaseLoader` and the active registry snapshot.
- `core`: Supplies shared Android device discovery, builds active platform harnesses through public factories, and executes canonical strict steps through the shared runner/evidence contracts.
- `providers`: Uses non-interactive provider preparation for readiness, observable GitHub device authorization/model discovery/selected-model activation for Config, and live connection testing.
- `ai_services`: Supplies public AI-assertion evaluator construction where Explore or authored `assertWithAI` requires a provider; the injected Core evaluator contract is unchanged.
- `report`: public report/comparison/export contracts consumed through Application; no transport-owned renderer, classifier, or snapshot-diff implementation.
- External dependencies: Python standard-library HTTP, threading, subprocess, path, MIME, JSON, base64, and browser-opening facilities. Optional platform backend dependencies remain lazy runtime concerns of their owning modules.

The module must not import `cli`, `capabilities`, module-private `_*.py` files from another public module, concrete private harnesses/drivers, OpenAI Agents SDK runtime types, or frontend source. Other domain/runtime modules must not import `control_plane`; `cli` may import its public server API.

## Public Interface

Current `__init__.py` exports via explicit `__all__`:

- `ControlPlaneServer`: Local HTTP/static server and shared in-memory test task state.
- `ControlPlaneServerOptions`: Host, port, open-browser flag, optional static-path and user-config-root overrides, and optional trusted in-process project root (defaults to the launch directory) and `visual_assertion_policy_resolver(context, capture_sequence)` for Strict Runs. HTTP accepts neither a project root nor a resolver. The resolver is not accepted from YAML or user Provider configuration; absent or negative frame authorization allows no image upload.
- `run_control_plane(options: ControlPlaneServerOptions) -> None`: Blocking server entry used by CLI.

The public HTTP prefix is `/api/control-plane`.

### Persisted Run history and reports

Persisted history is independent of live `/runs/{request_id}`. Application resolves only its unified Run store; callers supply no Workspace or root. All five platforms are queryable without Provider or runtime readiness. Historical v1/v2 and metadata-free facts are preserved.

- `GET /history` accepts the bounded platform/status/mode/Case/since/limit filters and returns validated summaries, warnings and counts.
- `GET /history/{platform}/{run_id}` returns the public report and supports same-platform `baselineRunId` and repeated `relatedRunId`.
- `GET /history/{platform}/{run_id}/artifacts/{artifact_id}` streams a validated source artifact by ID only.
- `POST /history/{platform}/{run_id}/exports` accepts a format and optional baseline/related IDs; returns atomic export ID/file mappings and uses only the default local profile and Run-contained output.
- `GET /history/{platform}/{run_id}/exports/{export_id}/files/{file_id}` streams validated manifest entries even after restart. No route accepts a host root or a browser-supplied path. Legacy Quick Test URL recognition is browser-only; HTTP does not accept a Workspace scope.

All history routes require loopback bind/peer and current scope validation; export additionally requires same-origin writes. Responses are no-store/nosniff with no CORS. Active formats are attachments; generated offline HTML has Report's restrictive CSP. GET reads do not create reports, execute, authenticate, or inspect UI. Explicit exports write only derived files, and errors never overwrite execution truth.

Live task snapshots are transport progress, not authoritative history. Allocated Runs expose platform/Run identity for `Open report`. Strict rows use execution's source-to-invocation mapping and skipped status comes only from explicit outcomes. Evidence projection delegates comparison to shared authorities and preserves missing evidence facts.

### Bootstrap

`GET /api/control-plane/bootstrap` returns API version, supported platforms, busy state, and the active task summary when present. There is no registry fetch, Workspace readiness/target/case discovery, or Workspace-scoped run start.

### Provider configuration

Config JSON keys use camelCase. Every Config response uses `Cache-Control: no-store`; GitHub token values are never returned.

- `GET /api/control-plane/config`: Returns `{"configured": false, "provider": null}` or one active provider projected through typed camelCase response models. Every active provider includes `authMode` (`api_key`, `credential`, `device_flow`, or `gh_cli`): OpenAI presentation contains `type="openai"`, `authMode="api_key"`, `modelName`, and the complete local `apiKey`, without `baseUrl`. DeepSeek presentation contains `type="deepseek"`, `authMode="api_key"`, `modelName`, and the complete local `apiKey`, without `baseUrl`. Gemini presentation contains exactly `type="google_gemini"`, `authMode="api_key"`, `modelName`, and the complete local `apiKey`, without `baseUrl` or authentication tokens. Kimi presentation contains exactly `type="kimi"`, `authMode="api_key"`, region `cn` or `global`, `modelName`, and the complete local `apiKey`, without `baseUrl`. Azure presentation contains `type="azure_openai"`, `authMode` (`api_key` or `credential`), `modelName`, normalized `baseUrl`, and `apiKey` (the complete local API key in `api_key` mode, or `""` in `credential` mode without exposing any Entra ID token). GitHub presentation contains `type="github_copilot"`, `authMode` (`device_flow` or `gh_cli`), and `modelName`. Each variant is projected explicitly rather than falling through to another Provider.
- `GET /api/control-plane/config/status`: Delegates the user-level Application pure-local Provider status operation and returns safe camelCase `status` (`ready` or `unavailable`), `configured`, `provider`, `authMode`, `modelName`, `message`, and optional `action`. It performs zero network requests, zero `gh` subprocesses, and zero credential acquisition, and never starts device flow, sends inference, returns credentials, or requires a Workspace.
- `POST /api/control-plane/config/openai/models`: Accepts exactly one non-empty `apiKey` and delegates candidate-key model discovery to Application. Returns HTTP 200 with `models` containing only safe ordered `{id, name}` entries; a valid empty eligible set returns `models=[]`. It persists no credentials or Provider state, sends no inference, and accepts no custom endpoint.
- `PUT /api/control-plane/config/openai`: Accepts exactly non-empty `modelName` and `apiKey`. Application re-discovers eligible models with that key and rejects a submitted id absent from the set, including an empty set, before Config mutation. Successful complete activation removes inactive Azure/DeepSeek/Gemini/GitHub credentials through Config and returns refreshed Config truth. It creates no authentication transaction and sends no model inference.
- `POST /api/control-plane/config/deepseek/models`: Accepts exactly one non-empty `apiKey` and delegates candidate-key model discovery to Application. Returns HTTP 200 with exactly `models`, containing only safe provider-ordered `{id, name}` entries; a valid empty eligible set returns `models=[]`. It persists no credentials or Provider state, sends no inference or capability probe, and accepts no custom endpoint.
- `PUT /api/control-plane/config/deepseek`: Accepts exactly non-empty `modelName` and `apiKey`. Application re-discovers eligible models with that key and rejects a submitted id absent from the current set before Config mutation. Successful complete activation removes inactive Provider credentials through Config and returns refreshed Config truth. It sends no model inference and creates no authentication transaction.
- `POST /api/control-plane/config/google-gemini/models`: Accepts exactly one non-empty `apiKey` and delegates discovery to Application. Returns HTTP 200 with exactly `models`, containing only safe ordered `{id, name}` entries from the complete Providers-owned paginated result. A complete valid empty collection returns `models=[]`; incomplete discovery is an error, never partial success. It neither persists nor sends inference and accepts no endpoint or browser pagination parameters.
- `PUT /api/control-plane/config/google-gemini`: Accepts exactly non-empty `modelName` and `apiKey`. Application re-discovers and requires exact selected-id membership in the complete current eligible set before Config activation. Success returns refreshed Config truth; failed discovery/selection preserves the prior Provider. Config removes inactive credentials only after activation succeeds. No model inference or authorization transaction is created.
- `POST /api/control-plane/config/kimi/models`: Accepts exactly region `cn` or `global` and one non-empty `apiKey`, then delegates complete candidate discovery to Application using the matching fixed official endpoint. It returns HTTP 200 with exactly safe ordered `{id, name}` models. A complete empty eligible collection returns `models=[]`; malformed or partial discovery is an error. It persists nothing, sends no inference, follows no redirect, accepts no Base URL, and never retries the other region.
- `PUT /api/control-plane/config/kimi`: Accepts exactly region `cn` or `global`, non-empty `modelName`, and non-empty `apiKey`. Application re-discovers through the same region/key pair and requires exact selected-id membership before Config activation. Success returns refreshed Config truth; failed discovery/selection preserves the prior Provider. Config removes inactive credentials only after activation succeeds. No model inference or cross-region fallback occurs.
- `PUT /api/control-plane/config/azure`: Accepts exactly non-empty `baseUrl`, `modelName`, and `apiKey`; delegates to Application (`configure_azure_openai(..., auth_mode="api_key")`), which normalizes and validates the complete candidate, runs zero-inference `GET {base_url}models` verification, atomically persists through `config` only after verification succeeds (deleting inactive OpenAI/DeepSeek/Gemini/Kimi/GitHub credentials), and returns the refreshed Config representation.
- `POST /api/control-plane/config/github/models`: Accepts exactly an empty object and delegates saved-session model discovery to Application, then reloads the current saved configuration so any `gh_cli` account-switch model synchronization is reflected in `modelName`. It returns `modelName` and safe ordered `{id, name}` `models` without returning credentials. A reusable saved OAuth credential may silently refresh the provider token; a `gh_cli` session may silently synchronize with the current host `gh auth token`. Reauthentication-required failures return an explicit safe 401 response; timeout, rate limit, network, malformed supplier response, and internal failures remain distinct retryable or internal responses and never start device flow.
- `PUT /api/control-plane/config/github/model`: Accepts exactly one non-empty `modelName`. Application performs a fresh saved-session discovery, requires the selected id in the complete current result, and atomically updates only the saved model while preserving both GitHub credential files. Success returns refreshed Config truth. Discovery, validation, refresh, or storage failure preserves the current saved model; the endpoint never starts device flow.
- `POST /api/control-plane/config/github/device-flow`: Accepts exactly an empty object. When no other unsaved GitHub transaction is active, it requests a device code and returns `authRequestId`, `verificationUri`, `userCode`, device-code `expiresAt`, `pollIntervalSeconds`, and `status="waiting"`, then completes authorization and authenticated model discovery in a cancellable background task without writing Provider configuration.
- `GET /api/control-plane/config/github/device-flow/{authRequestId}`: Returns the current `waiting`, `loading_models`, `ready`, `model_error`, `failed`, `expired`, `cancelled`, or `success` discriminated state with concise safe details. Waiting contains device-code fields; loading contains a bounded poll interval; ready contains only ordered `{id, name}` models plus the pending-transaction expiration. Pending credentials and upstream response bodies are never returned.
- `POST /api/control-plane/config/github/device-flow/{authRequestId}/models`: Accepts exactly an empty object and restarts model discovery for a non-expired `model_error` transaction or a ready transaction whose filtered list is empty, without repeating device authorization.
- `PUT /api/control-plane/config/github/device-flow/{authRequestId}`: Accepts exactly one non-empty `modelName`, requires a non-expired ready transaction, validates the submitted id against that transaction's server-side offered-model allowlist, and atomically activates the complete GitHub candidate. Success changes the transaction to `success`; activation failure leaves the prior provider and retryable ready transaction unchanged.
- `DELETE /api/control-plane/config/github/device-flow/{authRequestId}`: Cooperatively and idempotently cancels any unsaved transaction, scrubs pending credentials/models, and does not change the active provider.
- `POST /api/control-plane/config/test-connection`: Accepts an empty JSON object with no provider fields, tests only the latest saved configuration through `providers`, and returns `success=true`, `provider` (`openai`, `azure_openai`, `deepseek`, `google_gemini`, `github_copilot`, or `kimi`), `modelName`, and `durationMs`, or the standard structured error. It does not test a browser draft or promise complete tool/schema/image compatibility.

GitHub device flow is used for initial configuration and explicit `Sign in again / Change account`, not ordinary model changes. A configured GitHub Provider remains active until a complete replacement authorization is saved. Saved-session model discovery and model-only update never expose or replace account credentials. HTTP 401 reauthentication-required responses authorize the UI to offer device flow; temporary discovery failures offer retry without login.

GitHub model save follows the same unknown-outcome reconciliation contract as other Provider saves. While a model save is pending, duplicate save, cancel/discard, Provider replacement, connection testing, and application-controlled navigation are blocked. A disconnected or aborted request, unreadable success response, or ambiguous internal failure is not presented as confirmed failure or success and is not automatically resubmitted. The browser performs one fresh Config read, blocks further mutations until authoritative truth is available, and retains a visible reconciled notice when the original request outcome was not confirmed.

OpenAI, Azure OpenAI, DeepSeek, Gemini, Kimi, and GitHub Copilot discovery/save errors cross the public Application boundary with their exact allowlisted Provider identity and `reason` facts; Kimi may also carry safe region. The Config adapter handles them before its generic exception fallback and returns the existing `code`, `message`, `action`, and optional safe `details` envelope. The mapping is:

- `invalid_candidate`: 400 `invalid_provider_config`; `model_not_offered`: 400 `provider_model_not_offered`; `endpoint_not_found`: 404 `provider_endpoint_not_found`.
- A complete result with no eligible models is unsaveable and returns 400 `provider_no_eligible_models`.
- `authentication`: 401 `provider_authorization_failed` (401 `provider_sign_in_required` for `github_copilot`); `access_denied`: 403 `provider_access_denied`.
- `rate_limited`: 429 `provider_rate_limited`; `timeout`: 504 `provider_timeout`.
- `network` / `dependency_unavailable`: 503 `provider_unavailable`; `malformed_response`: 502 `provider_response_invalid`.
- `storage`: 503 `provider_storage_unavailable`, only for confirmed no-activation/rollback failure; internal or unrecognized failures: 500 `config_internal_error`.

Malformed bodies receive `invalid_request`; local and cross-origin failures retain structured 403 codes. Expected Supplier errors follow the mappings above without raw exception disclosure. API keys stay inside trusted-local Config and do not enter context, evidence, errors, or test results.

Save submission is not a cancellable transaction protocol. A disconnected HTTP request can still commit, and a later Config read returns a current snapshot rather than proof of that request's completion. Control Plane performs no automatic rollback or resubmission when a response is lost and does not expose save-status, idempotency, or cancellation endpoints. Configuration changes affect only subsequently constructed complete tasks; an active run keeps its frozen Provider state.

GitHub transaction state is independent of run state. One model run and one provider transaction may coexist because configuration changes affect only subsequently constructed complete tasks. The server permits one unsaved GitHub transaction across authorization, discovery, ready, and model-error states. A completed authorization expires ten minutes later; expiration, cancellation, success, and shutdown scrub all pending credentials and offered models. Terminal authentication records are bounded and contain presentation-safe fields only.

Provider Config requires an exclusively loopback bind and loopback peer. Cross-origin writes are rejected, CORS is disabled, and responses are no-store.

### Quick Test Transport

One browser shell serves Create / Run, Cases, Runs, and Settings. Opening it does not allocate or execute a task. Project Case browsing, publication, and replay resolve within the server's trusted launch directory under `fsq-tests/`; optional `fsq.yaml` follows shared project discovery rules. Run storage does not depend on that directory.

- `GET /quick-test/context` accepts platform and an optional selected target. It returns shared safe readiness/selection facts for all five platforms subject to host support, with no inference, launch or installation. Physical iOS signing can be diagnosed without exposing values. Unidentified target checks stay pending rather than masquerading as readiness.
- `POST /quick-test/runs` accepts platform, nonempty goal, applicable `targetId`, optional native `app`, and optional Windows-only `sandbox: "wsb"`. The server binds an exact device/channel or delegates sole-ready selection to Application. It rejects Workspace identity, credentials, signing, environment, mode, URL and Case path fields.
- Accepted starts reserve the one service-local task slot before preparation and return `202` with a request ID. Preparation selects and freezes the validated target/settings before external actions. It delegates to the same Explore kernel as CLI, or to the disposable Sandbox runner. A start acknowledgement is neither readiness nor execution success.
- `POST /api/control-plane/quick-test/name-suggestion` accepts `runId` (or `requestId` resolving a completed passing Quick Test run with a valid recording) and invokes `QuickTestCaseNamingAnalyzer` over `Model.complete` with host-side segment validation, returning `{ module, slug, path }` where `path` is `fsq-tests/<platform>/<module>/<slug>.fsq.yaml`. Provider unavailability, timeout, or invalid model output degrades non-blockingly (`suggested: false` with a safe reason and empty/fallback fields) so the browser form remains immediately editable for manual `module`/`slug` entry without failing or discarding the Run.
- `POST /api/control-plane/quick-test/save-case` accepts `runId` (or `requestId`), `module`, `slug`, and optional `updateProjectConfig: boolean` (default `false`). It requires a completed passing Quick Test Run with a valid recorded candidate, validates `module` (`^[a-z0-9][a-z0-9-]{0,47}$`) and `slug` (`^[a-z0-9][a-z0-9-]{0,63}$`) strictly against path separators, traversal, dot segments, reserved names, and symlinks, serializes canonically through `FsqCaseLoader` + `FsqCaseSerializer`, and atomically writes `<projectRoot>/fsq-tests/<platform>/<module>/<slug>.fsq.yaml`. Identical existing bytes return `200` with `status: "unchanged"`; differing existing bytes return `409` (`case.publication_conflict`) without overwriting; new saves return `200` with `status: "created"` and relative `path`. When `updateProjectConfig` is `true`, it atomically creates or updates only the minimal 2–3 line platform entry (`app` and optional `sandbox`) in `<projectRoot>/fsq.yaml` without writing absolute host paths, secrets, or unrelated platform entries.
- `GET /api/control-plane/quick-test/cases` performs a read-only scan of `<projectRoot>/fsq-tests/**/*.fsq.yaml` (strictly contained under `<projectRoot>/fsq-tests`, rejecting symlinks, non-regular files, and traversal; bounded file count and byte size). An absent `fsq-tests/` directory returns `200` with an empty list without creating directories. Each returned item includes relative `path`, `platform`, `module`, `slug`, `name`, `description`, `appId`, `tags`, `commandCount`, `requiresAiAssertion`, validation status/diagnostics, and validated YAML preview text, grouped/ordered deterministically by `platform` and `module`.
- `POST /api/control-plane/quick-test/replay` accepts contained `casePath` (relative `fsq-tests/<platform>/.../*.fsq.yaml` under `<projectRoot>`), optional `app`, optional `device` (`targetId`), optional `sandbox` (`"wsb"` on Windows only), and optional `baselineRunId` / `baselineDurationMs` metadata for UI comparison. It validates containment, rejects symlinks/traversal, reserves the single-active-task state with `workflow: "quick-test"` and `mode: "strict"`, returns `202` with `requestId`, and runs Application's zero-Workspace strict replay core (`replay_quick_test`) over the shared Control Plane SSE/snapshot pipeline without creating a Workspace or invoking an LLM for target resolution. Terminal snapshots preserve measured `durationMs` and source `caseYaml` for comparison and inspection.
- `POST /api/control-plane/quick-test/replay-batch` accepts non-empty `casePaths: list[str]` (contained relative `fsq-tests/<platform>/.../*.fsq.yaml` paths under `<projectRoot>`), optional `app`, optional `device` (`targetId`), optional `sandbox` (`"wsb"` on Windows only), and optional `failFast: boolean` (default `false`). It validates containment, rejects symlinks/traversal, verifies all selected Cases belong to a single platform (returning `400` on mixed platforms), reserves the single-active-task boundary (`409` if another task or batch is active), returns `202` with `batchId` and initial batch snapshot, and executes `replay_quick_test_suite` serially in a background thread (or via shared single-WSB batch execution when `sandbox="wsb"` on Windows).
- `GET /api/control-plane/quick-test/replay-batch/{batch_id}` returns the current batch replay snapshot (`batchId`, `status`, `platform`, `total`, `completed`, `passed`, `failed`, `inconclusive`, `error`, `skipped`, `currentCasePath`, `currentIndex`, `durationMs`, `suiteId`, `suiteResultPath`, `cases[]` with per-case `casePath`, `caseName`, `status`, `durationMs`, `runId`, `reportPath`, `diagnosisSummary`, `errorMessage`, and `warnings`).
- `POST /api/control-plane/quick-test/replay-batch/{batch_id}/cancel` requests cooperative cancellation of the active batch replay, stopping further Cases, marking unstarted Cases `skipped`, and idempotently returning the current batch snapshot.

The optional explicit-URL field supported by standalone CLI/Application does not change the browser Quick Test start request: `POST /api/control-plane/quick-test/runs` does not require or accept a `url` field. Its goal-only Web preparation (using single-call model URL extraction or address-free search), search evidence requirement, task recovery, progress, cancellation, and report contracts remain unchanged.

Explore and single replay reuse `/runs/{request_id}` snapshots, SSE, cooperative cancellation, and live evidence. Run snapshots expose the validated platform, actual Run ID once allocated, and safe progress; unresolved target/result facts remain absent. No Workspace name or platform revision is part of task identity. History links work independently of the in-memory service task, including iOS.

Browser navigation, disconnect, refresh, and closure do not cancel preparation or execution. Bootstrap and snapshot recovery reattach to an existing active Quick Test task without reissuing start or inference. Unknown start outcomes require state reconciliation before another start; cancellation is explicit and follows the existing task lifecycle. Service shutdown follows existing cancellation/cleanup behavior; service restart does not resume a task or turn unknown execution into success. Persisted reports remain readable through history independently of live task state.

The routes enforce loopback bind/peer, same-origin writes, bounded inputs, no-store, no-CORS and safe errors. Shared preparation diagnostics distinguish input, target, inference, discovery, prerequisite, and storage failures without exposing private settings or offering automatic retry/substitution.

Application resolves native targets against host-collected candidate inventories (or explicit goal references) and validates them before preflight. The transport projects the resolved application and actual preparation facts without claiming independent confirmation of the model's semantic interpretation. Web retains explicit/extracted HTTP(S) URL validation and runtime preflight while also accepting clear address-free search goals through Application.

The Quick Test start request shape and Explore mode are unchanged for Web search. The adapter forwards Application's frozen base URL and `requires_web_search_evidence` requirement into the existing dynamic Execution request without choosing a search engine, launching a browser during preparation, or performing independent verification. The requirement is not accepted from browser input. Final task snapshots and report links reflect Execution's evidence-checked result, not a provisional model success message or a post-hoc transport rewrite.

### Live Task Transport

Tasks can be started only through the documented Quick Test Explore and Strict endpoints. One reservation covers preparation, execution and finalization; concurrent starts receive `409`.
- `POST /api/control-plane/runs/{request_id}/cancel`: Requests cooperative cancellation and idempotently returns the current run snapshot.
- `GET /api/control-plane/runs/{request_id}`: Returns one complete safe task snapshot for initial load, reconnect, or polling fallback.
- `GET /api/control-plane/runs/{request_id}/stream?afterSequence=<n>`: Streams SSE snapshots containing status, new normalized timeline/log events, active step, run/result summary, and latest screenshot/UI-snapshot revisions. It resumes after the supplied sequence and closes after a terminal state.
- `GET /api/control-plane/runs/{request_id}/screen`: Returns the latest contained screenshot bytes with MIME type, ETag/revision, timestamp, and safe step/platform metadata, or an explicit unavailable response.
- `GET /api/control-plane/runs/{request_id}/ui-snapshot`: Returns the latest contained normalized `ui_snapshot` text with revision, MIME/format, timestamp, and safe step metadata. It enforces a 512 KiB text-size limit and reports oversized/unreadable evidence without changing task status.
- `GET /api/control-plane/runs/{request_id}/step-artifacts/{step_id}`: For a terminal run, resolves the exact non-empty server-issued step id against contained persisted evidence and returns safe ordered screenshot and normalized `ui_snapshot` artifacts for that step. Each item includes kind, capture phase, timestamp, MIME/format, and either bounded base64 image content or bounded UTF-8 text/error metadata. Browser-supplied paths and numeric evidence indices are not accepted.
- `GET /api/control-plane/runs/{request_id}/replay`: For a terminal run, returns contained persisted screenshot frames in chronological capture order with index, timestamp, MIME type, and bounded base64 image content. Duplicate paths are returned once. A known run with no readable frames returns `200` with `available=false`; frame read failures are reported per frame without exposing paths.
- `GET /api/control-plane/runs/{request_id}/replay-video`: Returns metadata and the request-scoped stored-video URL when a contained run-local Control Plane replay WebM exists.
- `POST /api/control-plane/runs/{request_id}/replay-video`: Accepts one bounded `video/webm` or `video/webm;codecs=...` base64 payload only after the run is terminal, atomically stores it as `control-plane-replay/replay.webm` below the frozen run directory, and returns the stored-video URL. A second valid upload replaces the same Control Plane replay file rather than creating arbitrary files.
- `GET /api/control-plane/runs/{request_id}/replay-video/file`: Returns stored WebM bytes and honors one valid HTTP byte range with `206`, `Content-Range`, and `Accept-Ranges: bytes` so native playback can seek.

Explore persists eligible recordings only in the Run until explicit `/quick-test/save-case` promotion. Strict delegates deterministic lifecycle and step behavior to Application/Execution. Control Plane does not infer rules from capability names. Platform, target, settings and source are frozen for the task; later page selections cannot change them.

Task status is `preparing`, `running`, `finalizing`, `success`, `failed`, `inconclusive`, `cancelled`, or `error`. Cancellation is distinct from infrastructure error. Terminal snapshots include a safe summary, run id when allocated, and evidence/report availability.

### Evidence and event projection

Control Plane projects existing execution facts into:

- Timeline rows with sequence, time, phase, stable step id when normalized execution metadata supplies one, step/tool label, duration, and safe message. The `status` field is included only when the source event carries an explicit result/progress status; Control Plane does not fabricate `running` for generic RunEvent updates that have no explicit status. Safe event details may include bounded/redacted `payload`, `toolCallId`, `toolArguments`, and `toolOutputPreview` fields when present on the source event.
- Strict source rows retain authored index/name, canonical action, kind, source identity, and invocation path linked by Execution inventory to attempts/results. Normalized logical outcomes supply status, duration, primary failure, and message; progress/artifact events do not override them. Only explicit unexecuted outcomes with reasons become skipped; unfinished or ambiguous facts remain incomplete/unknown.
- Safe logs with level, phase, tool, status, and message.
- The newest screenshot artifact reference and monotonically changing revision.
- The newest normalized `ui_snapshot` artifact reference and monotonically changing revision.
- A contained ordered per-step evidence index sourced from persisted event artifact references and `evidence-manifest.json`.
- A contained chronological screenshot-frame sequence used only by the explicit replay endpoint.

SSE payloads do not embed screenshot bytes, large UI snapshots, replay frames/video, hidden reasoning, secret values, or unrestricted backend objects. Artifact paths are resolved only below the frozen run directory. Evidence absence or read failure is explicit and does not imply run success or failure. Control Plane stores generated replay video only under its run-local `control-plane-replay` directory and ignores unrelated Run files.

All API errors use `code`, `message`, `action`, and optional safe `details`.

## Internal Structure

- `__init__.py`: Public exports only.
- `_server.py`: HTTP routing, SSE, static serving/fallback, request decoding, response encoding, and server lifecycle.
- `_state.py`: One-task state, cancellation, sequence/revision coordination and reconnect snapshots.
- `_quick_test.py`: Explore/Strict route handling, safe projections and Application integration.
- `_config.py`: Explicit Config response projection, loopback/cross-origin checks, Application-backed OpenAI/DeepSeek/Gemini discovery/save, Azure save and connection-test orchestration, and safe Config/Application error mapping.
- `_provider_auth.py`: One-active pending GitHub transaction, background authorization/model-discovery polling, offered-model allowlisting, ten-minute expiration, selected-model activation, cancellation, bounded safe terminal retention, and shutdown cleanup.
- Shared preflight presentation projects only Application diagnostics; project case browsing/promotion uses the contained current-project root, not registry lookup or directory chooser logic.
- `_execution.py`: Transport task-state, cancellation, event, projection, and collaborator adaptation around public dynamic, deterministic, lifecycle, and recording Execution services.
- `_evidence.py`: Safe event normalization, latest contained evidence projection, persisted per-step artifact lookup, and replay-frame discovery.
- `_replay.py`: Bounded Control Plane replay-video validation, atomic run-local persistence, metadata lookup, and HTTP byte-range reads.
- `adapters/control_plane/static/`: Untracked Vite-generated Control Plane assets included in the wheel beside their canonical server owner.
- `SPEC.md`: Module contract.

## Python Architecture

- Architecture level: Level 3 Layered Application.
- Public API: `ControlPlaneServer`, `ControlPlaneServerOptions`, `run_control_plane`, and the documented local HTTP endpoints.
- Internal modules: all `_*.py` files and generated `static` content are private implementation details.
- Domain boundaries: Control Plane owns request decoding, safe projections, trusted-local transport, stream/cancellation, device-flow transactions and replay media; Application owns execution, target/readiness, Case, history and Provider use cases. Config owns settings and Provider persistence.
- Boundary models: HTTP request/response dictionaries and private immutable discovery/projection records sit at the transport boundary; shared runtime facts use `models` contracts.
- Dependency direction: CLI may import Control Plane public APIs; Control Plane imports Application, Execution, and other owning-module public APIs only; owning modules do not import Control Plane.
- Rationale: Local HTTP integrates independently stateful Provider and test lifecycles, long-lived event streams, evidence endpoints and static delivery. A second persistence or business layer is not required.

## Error Handling

Malformed input, missing targets/readiness, invalid or escaped Case paths and unavailable artifacts remain explicit safe failures. Busy starts return `409`. Artifact/video operations use bounded payloads and terminal-state authorization where required. Failure to read or render evidence does not change task status.

Config errors distinguish unconfigured state, missing/invalid fields, file IO/validation failure, non-loopback access, cross-origin writes, an active GitHub transaction, device-code request/poll failure, denial, device-code or pending-transaction expiration, cancellation, Copilot plan/token exchange failure, model-discovery authorization/HTTP/timeout/malformed-response failure, empty eligible models, unavailable or unoffered model, provider activation failure, rate limiting, malformed provider response, and timeout. Failed Azure saves and every unsaved GitHub state preserve the previous provider. Config errors and responses never expose GitHub tokens, authorization headers, upstream response bodies, tracebacks, or hidden reasoning.


Shared Environments ADB discovery, including its Core compatibility export, is bounded and cannot start a server. Control Plane projects missing executable/server, invalid endpoint, timeout, protocol/query failure, selection-required, missing selected device, offline and unauthorized states safely. Failed package lookup remains a query failure, not an app-not-installed claim. Provider/auth failures identify safe configuration actions and never return tokens, keys, runtime-secret values, or hidden model reasoning. Unexpected boundary exceptions are normalized without tracebacks.

SSE disconnection does not change execution status. Clients resume by sequence or use snapshots. Service restart cannot restore an active task; persisted history is independent.

Static serving rejects path traversal and cross-entry fallback. Missing generated assets fail before binding with the repository frontend build instruction.

## Verification Scope

- Verification covers shared context and execution, exact target binding and preflight, serial batch replay and cancellation, source preservation, safe publication and discovery, reconnect without duplicate starts, isolated task and Provider state, safe evidence and export transport, path containment, and old Workspace route rejection.
- Run history verification covers existing Quick Test Runs and reports without migration or provider readiness, including platform-qualified iOS and report links. Provider and browser checks use isolated state; fixture-backed verification does not establish live inference or device execution.

## Current Invariants

- Control Plane composes its browser transport directly over public Application and Execution boundaries and does not delegate to another browser adapter.
- Control Plane composes shared execution authority; it never implements a second agent loop, strict runner, parser, lifecycle engine, capability table, evidence schema, recorder, or report generator.
- Control Plane does not own Provider persistence, auth protocols, model calls, or report/Case formats.
- Config and test/history APIs preserve their loopback/same-origin constraints, no-store and no CORS. Keys are returned only through the documented trusted-local Config endpoint; GitHub tokens are never returned.
- `save-case` writes only a validated passing Run candidate under the server's project `fsq-tests/`, and updates only the minimal project default when requested. Differing files are never overwritten.
- Exactly one unsaved GitHub provider transaction may exist at a time. Its state is independent of the one-active-run state, its credentials remain only in memory, and only explicit save of one server-offered model changes Provider configuration.
- Each task consumes one frozen resolved platform, target and source, without a Workspace name or config revision.
- Exactly one task may be active across preparation, execution, and finalization.
- Run-start validation is authoritative even when discovery/readiness data was previously returned to a client.
- Provider readiness blocks Explore on every platform, while Strict cases containing `assertWithAI` across all five platforms remain runnable without Provider readiness and record recognized incomplete `provider_unavailable` steps; provider-free Strict cases never require Provider readiness.
- Automatic live evidence uses `screenshot` (with normalized `ui_snapshot` projected when explicitly captured); UI labels do not change artifact semantics.
- Per-step comparison and replay use persisted artifact metadata without changing automatic capture policy or inventing evidence.
- Control Plane stores browser-generated replay videos but does not generate or transcode media in Python.
- Browser-visible events and errors are safe projections, not raw internal objects.
- The server starts in any project directory. It does not expose Workspace management, registry-bound execution, or arbitrary history roots.
- Generated frontend assets are build artifacts, not source files.
