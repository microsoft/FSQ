# Module: adapters

## Purpose

Own external protocol adaptation for the public CLI, local Control Plane, and coding-agent runtimes. Adapters decode external inputs, invoke inward public contracts, and project safe output. They do not own Application validation, execution semantics, persistence formats, capability policy, or platform automation.

## Dependencies

Adapters may import public APIs from `application`, `execution`, `models`, `config`, `providers`, `ai_services`, `agent`, `agent_engine`, `tools`, `case_dsl`, `core`, `report`, and `telemetry`. Inward modules must not import `adapters`. Adapter subpackages must not form cycles. SDK inference objects remain private to `agent_engine` rather than adapter APIs.

## Public Interface

- `adapters.cli` owns the `fsq` Click command tree and exports `main`.
- `adapters.control_plane` owns `ControlPlaneServer`, `ControlPlaneServerOptions`, `run_control_plane`, and the documented HTTP/SSE/static API.
- `adapters.coding_agent` implements public Agent runtime protocols by assembling FSQ requests/tool bindings and consuming neutral `agent_engine` results/events. Composition roots consume its public runtime factory and the documented `DefaultCodingAgentRuntime` concrete implementation export.

The installed scripts target canonical `fsq_agent.adapters.cli:main`. Existing `fsq_agent.cli` and `fsq_agent.control_plane` packages remain compatibility entries for documented public symbols only, and each compatibility symbol references the canonical adapter object. Old private transport submodule imports are unsupported and absent.

CLI and browser entry contracts are specified in their respective module SPECs. CLI `fsq case create` and `fsq case test` are the default Explore and Strict workflows; they consume shared Application operations and optional project defaults. Control Plane exposes Explore, project Cases, strict replay, persisted history, and Provider Settings in one shell. Adapters project safe operation diagnostics and explicit Provider identity/region; model eligibility, endpoint mapping, credentials and inference remain inward-owned.

## Internal Structure

- `cli/`: CLI parsing, presentation, output modes, exit mapping, and `--sandbox wsb` process delegation. The private WSB runner negotiates attach versus disposable execution; the private host lifecycle owns managed state, instance health, sharing, and idle expiry.
- `control_plane/`: Control Plane HTTP/SSE/static transport, projections, and state.
- `control_plane/static/`: Generated Control Plane package data.
- `coding_agent/`: FSQ-to-agent_engine request/tool/output assembly, context policy, business event/result adaptation, and public runtime factory.
- Adapter-private `_*.py` files are not imported by inward modules.

## Python Architecture

- Architecture level: Level 3 Layered Application.
- Public API: transport entry points plus the Coding Agent runtime factory consumed by composition roots.
- Domain boundaries: external protocol decoding and presentation only.
- Boundary models: Click values and HTTP/JSON/SSE dictionaries remain at adapter boundaries.
- Dependency direction: adapters depend inward; Application and lower modules never import adapters.
- Rationale: the entry surfaces coordinate frameworks, state, static delivery, and inward services without requiring another domain layer.

## Error Handling

Adapters map stable inward failures into documented exit codes or safe HTTP/SSE responses. Compatibility paths preserve exception identity, state identity, redaction, and output behavior.

## Current Invariants

- Public compatibility packages do not duplicate transport implementations, package data, or mutable state.
- CLI and Control Plane business operations continue through Application.
- Control Plane HTML, JavaScript, CSS, `entry-assets.json`, and all referenced generated assets are runtime package data included in both wheel and source distribution. Installed `fsq ui` resolves these resources from the installed package without a frontend source tree, Node.js, or runtime asset download.
- CLI and Control Plane use the same public Execution services. The CLI adapter owns the external Sandbox process lifecycle but does not implement Run lifecycle or recording policy.
- CLI and Control Plane composition roots inject the same Coding Agent runtime implementation into SDK-neutral Agent orchestration. Application and inward packages never import `adapters.coding_agent`.
- Assertion evaluator construction consumes `ai_services`; configured supplier access consumes `providers`. Neither transport nor runtime adapters invoke OpenAI, Agents, or Google GenAI SDK inference directly.
- CLI keeps this composition in a private helper rather than in command handlers. The helper may construct `FsqAgent` with the public Coding Agent runtime factory and return the SDK-neutral collaborator expected by Application, but it does not validate requests or own execution policy.
- Windows Sandbox delegates guest execution in disposable and attached modes with isolated Provider snapshots, non-activating guest desktop connection, contained output recovery, host path rebasing, and host-side Case promotion. During guest desktop connection, the adapter sizes the host Sandbox client window to a deterministic `1600×1000` target (clamped to the host primary work area, bottom-ordered without stealing focus) so the guest RDP session stabilizes at a consistent desktop resolution, and minimizes the host client window to the taskbar (`SW_SHOWMINNOACTIVE`) once `ExistingLogin` becomes ready so test execution does not occlude the host desktop. During `System`-level `_setup.cmd` initialization in both disposable and warm-attached sandboxes, the adapter idempotently aligns `HKLM\SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}\pv` and `ClientState\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}` (`pv` and `EBWebView`) to the highest valid `2..4`-segment semantic-version directory under `C:\Program Files (x86)\Microsoft\EdgeWebView\Application` containing `msedgewebview2.exe` (skipping cleanly with exit `0` when absent); the warm-runtime signature uses `"unified-run-store-v2"`. Before launching the guest CLI command, the guest bootstrap enables visible file extensions in the guest Windows Explorer settings (`HKCU\Software\Microsoft\Windows\CurrentVersion\Explorer\Advanced\HideFileExt = 0`, best-effort without failing execution if unavailable) so native Windows file dialogs and Explorer views display deterministic full filenames. Both disposable and attached paths stage resolved `launch_args`, `window_title_re`, and `external_popups` into `_guest_spec.json`. For explicitly allowlisted `secret_env` names, both disposable and attached paths pass `--secret-env <NAME>` to the guest CLI, write only resolved non-empty `{name: value}` pairs (`os.environ` > `~/.fsq/secrets.json`) into a run-scoped transient `_runtime_secrets.json` immediately before launching `_user_run.cmd` (after VM boot and any `sandbox.setup` commands complete, never copying `~/.fsq/secrets.json` wholesale and never writing secret values into `_user_run.cmd`, `command.json`, or `wsb-sandbox.json`), read and immediately unlink `_runtime_secrets.json` with bounded `OSError` retry inside `_wsb_guest.py` before passing a case-insensitively deduplicated `lpEnvironment` mapping into `win32process.CreateProcess`, and perform `OSError`-safe best-effort removal of `_runtime_secrets.json` in host `finally` cleanup after guest process termination (marking attached slots `healthy=False` if removal fails so `slot.finish` always runs). The guest and host use no registry or persisted Workspace identity. Control Plane continues to use disposable guest execution.
- Disposable Windows Sandbox execution retries the initial VM boot/attach/setup phase (`start`, `share`, `connect`, `existing_login`, and `_setup.cmd` `exec`) once (at most 2 total attempts, with best-effort cleanup of the failed client process and VM plus a `2.0s` delay) when it fails with a retryable `unavailable` error and has not been cancelled. Pre-boot failures (missing `wsb.exe`, another running Sandbox) and failures after guest execution (`_user_run.cmd`) has started are never retried.
- Windows Sandbox host delegation does not forward `APPLICATIONINSIGHTS_CONNECTION_STRING` or `TELEMETRY_CUSTOM_PROPERTIES` into the guest environment. After recovering the guest's persisted Run artifacts (`run.json` and `execution-result.json`) for Strict or Explore commands (`case_test`, `quick_test_replay`, `case_create`, `quick_test_run`), the host invokes `telemetry.create_telemetry_reporter().report_persisted_run(..., sandbox_backend="wsb")` so Step-level and Case-level telemetry are emitted synchronously on the host without affecting Run outcomes or exit status.

- When `<project-root>/fsq-tests/hooks/` or `<project-root>/fsq-tests/scripts/` exists on the host, Windows Sandbox staging copies those trees into the guest workspace (`fsq-tests/hooks/` and `fsq-tests/scripts/`) preserving relative paths while enforcing strict containment and anti-symlink-escape validation, so `@hooks/...` and `runShell` scripts work out of the box inside the guest. Host `fsq.yaml` Windows `launchArgs` merge into `_guest_spec.json` via `merge_launch_args`.
- The managed slot's single host lease record is `<user-config-root>/quick-test/wsb-sandbox.json`. It records the `wsb_id`, `staging_dir`, normalized mounts, `setup_fingerprint`, `ttl_seconds`, `expires_at`, `last_run_id`, and optional taint circuit-breaker state (`tainted`, `taint_reason`) when available. It is updated atomically; raw setup commands and Provider credentials are not persisted in the lease record. Guest-writable shares cannot modify authoritative host ownership state. Missing or invalid ownership data never authorizes attachment, stop, or arbitrary path cleanup. Only verified FSQ staging is removed by lifecycle operations.
- In reused-slot (attached) Windows Sandbox mode, if an `isolation: clean` Case experiences an `onCaseComplete` failure or timeout, a profile cleanup failure, or an environment pollution signal, the host records a clear diagnostic warning in the returned result and marks the managed slot lease `tainted=True` with `taint_reason`. On the next scheduling (`acquire` or `start`), a tainted slot is automatically recycled/reset via verified stop instead of reusing dirty guest state.
- Managed staging is partitioned into `runs/<run_seq>/` per invocation; the Adapter passes only a trusted boolean WSB reuse fact into Run provenance, not a VM ID, setup contents, credential, or host path.
- Case, CLI Quick Test, and Control Plane workflows share Application semantics; machine operation names and request/Run identity remain distinct at the transport boundary.
