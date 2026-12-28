# Changelog

All notable changes are documented here. FSQ follows Semantic Versioning after publication; during the 0.x alpha period, minor releases may change public behavior with release-note guidance.

## [Unreleased]

## [0.5.6] - 2026-12-28

- Add opt-in synchronous Azure Application Insights telemetry (`fsq_agent/telemetry/`) configured via `APPLICATIONINSIGHTS_CONNECTION_STRING` and optional `TELEMETRY_CUSTOM_PROPERTIES` for both Strict and Explore execution (`TestStepExecuted` step metrics and `TestCaseExecuted` case events), with host-side Windows Sandbox persisted-run reporting and guest environment isolation (#131).
- Fix Windows `press_key` focus handling so `window.type_keys` passes `set_foreground=True` when the bound main window itself is foreground (`fg_hwnd == hwnd`) or `hwnd is None`, while keeping `set_foreground=False` when an authorized same-process popup/overlay is foreground (#123).
- Refresh bilingual READMEs, Android/WSB showcase assets, GitHub Pages links and social preview metadata, and pin `actions/upload-pages-artifact` to `v5.0.1` (#124, #125, #126, #127, #128, #129, #130, #132).

## [0.5.5] - 2026-12-22

- Update canonical repository URLs (`pyproject.toml` `[project.urls]`, `README.md`, `README.zh-CN.md`, `docs/getting-started.md`, `docs/getting-started.zh-CN.md`, and `.github/ISSUE_TEMPLATE/`) to `https://github.com/microsoft/FSQ`, and add PEP 740 PyPI publish provenance attestations (`astral-sh/attest-action` with `uv publish --trusted-publishing always`) to `.github/workflows/release.yml`.
- Add borderless Rich TTY live timeline rendering and OSC 7501 terminal status notifications to CLI human output while preserving plain non-TTY and `--output json|jsonl` contracts (#121).

## [0.5.4] - 2026-12-17

- Support cross-process external auth popups (`ExternalPopupSettings` with `system_auth` and `file_dialog` presets), Z-ordered bounded union-canvas screenshot compositing, pywinauto metacharacter escaping, XAML bounds-settle stabilization, runtime secrets CLI/WSB passthrough (`fsq secrets set/list/delete`, `--secret-env`, single-use `_runtime_secrets.json`), and WSB guest WebView2 EdgeUpdate registry alignment (#186).
- Raise Windows `WINDOW_READY_TIMEOUT_SECONDS` from `30.0s` to `90.0s`, add bounded `FSQ_WINDOWS_LAUNCH_TIMEOUT_SECONDS` (`1.0..300.0s`) override, and append best-effort process/window diagnostics to launch-window `TimeoutError` messages (#185).

## [0.5.3] - 2026-12-14

- Support hidden-owner companion widgets (such as Edge Desktop Search Bar), desktop-scope `pressKey` (`scope="desktop"`), and post-close companion window rebinding in the Windows driver (#183).
- Harden Windows browser and WSB reliability: add post-launch browser settle, transient `COMError` retries in `assertElementsOrder`, volatile locator sanitization (`title_re`), and bounded WSB boot retry (#181).
- Skip hung Windows Sandbox client windows and use async Win32 window positioning to prevent WSB host hangs (#179).
- Add post-recording Case quality audit and deterministic static hygiene warnings (`case.hygiene.*`) to Case DSL (#178).

## [0.5.2] - 2026-12-10

- Add keyless Microsoft Entra ID authentication (`--credential`, `auth_mode="credential"`) for `azure_openai` via lazily imported `azure-identity` `DefaultAzureCredential` with per-request async token refresh, non-inference `GET {base_url}models` verification during configuration, read-only Settings projection, and explicit host-side rejection for `--sandbox wsb`.
- Unify `ProviderType`, `ProviderAuthMode` (`api_key | credential | device_flow | gh_cli`), `ProviderSpec` / `PROVIDER_SPECS`, v3 `auth_mode` persistence (with backward-compatible v2/v3 backfill and YAML-authoritative cleanup), and the public `BaseProvider` / `ApiKeyProvider` / `get_provider()` registry across all six Providers.
- Enforce three-tier Provider verification boundaries (pure-local zero-network `status`/`doctor`, zero-inference `configure`/`update` including Azure `api_key`, and explicit non-mutating minimal-inference `Test connection`), remove legacy `session_status`/`sessionStatus` and `authenticated` fields, consolidate the four API-key Control Plane forms into `ApiKeyConfigForm`, and refine GitHub Copilot `gh_cli` presentation in Control Plane Settings.

## [0.5.1] - 2026-12-08

- Add `fsq providers configure github_copilot --gh [--model MODEL]` to reuse local `gh auth login` (`github.com`) credentials with direct-bearer persistence in `~/.fsq/auth/`, automatic host-side token-diff sync with keep-or-fallback GPT-5+ model selection, one-time reactive `401` refresh in saved-model discovery and connection testing, and Windows Sandbox host pre-snapshot sync (#171).
- Add static zero-LLM `fsq knowledge check [PATH] [--json]` validation and inject bounded `project.md` / module-matched page knowledge plus structured execution step facts into `fsq case test --suggest` analysis (#170).
- Bound `ArtifactStore` slug lengths to prevent Windows `MAX_PATH` errors during evidence persistence (#169).

## [0.5.0] - 2026-12-08

- Add cross-platform `RelativeAnchor` pointer targeting across Web (`clickOn`, `hoverOn`) and macOS, Android, and iOS (#160, #161), and bump `appium-connect-agent` to `0.1.8` (#162).
- Add zero-config `fsq-tests/knowledge` project knowledge discovery with Windows Sandbox staging, `32 KiB` knowledge file limit, and `SKILL.md` failure-triage guidance (#166).
- Expand Windows driver and WSB automation reliability: support cross-process owned popups, post-launch overlays, `#32768` Win32 system menus, visible authorized popup pointer coordinates, `parent_title_re` locator scoping, semantic URL/empty-state verification equivalence, `1600x1000` minimized WSB client windows, and visible file extensions (`HideFileExt=0`) in WSB guest bootstrap (#163, #167).
- Harden Windows `hoverOn` with bounded two-step approach moves (`2px` / `30ms`), add `50ms` hover settle before native `rightClickOn` dispatch, and exempt pre-capture `prepare` `configuration_error` aborts (without capture failure) from spurious `required_capture_missing` evidence errors across runner, evidence, and report projection (#167).

## [0.4.9] - 2026-12-06

- Add Windows `assertElementsOrder` (#144), `assertState` and `inspectElement` (#156), recordable normalized `anchor` targeting (#153), and recordable drag/automation arguments (#143).
- Harden Windows Strict Replay stability: bounded positive locator polling (`8.0s`, `150ms` interval), transient UIA/COM retry matching both `comtypes` and `_ctypes` `COMError`, owned-popup foreground handoff & single `pre_dispatch` external-process focus recovery, owned-popup screenshot compositing, `not_applicable` evidence when the target window closes, UTF-8 CLI stream reconfiguration, `60s` default `AssertionBudget` timeout, and updated `windows-harness.md` cold-start/anti-volatile-locator guidance (#142, #155, #156, #157).
- Enable default CLI visual AI eligibility (`allow_provider_upload` when an authorized provider is configured) (#153, #155).
- Improve iOS reliability and bump `appium-connect-agent` to `0.1.7`: focus unfocused `TextView` before paste with scaled `send_keys` timeout (#145, #150), bound default WDA idle wait and scale gesture timeouts (#149), and recover owned sessions after operation timeout without losing app state (#151).
- Accept verification evidence grounded by visible UI context without relaxing exact requirements, reduce repeated locator recovery and app switching during dynamic runs, and report iOS action-condition timeouts distinctly (#154).

## [0.4.8] - 2026-12-03

- Add Workspace-independent `fsq sandbox start`, `mount`, `status`, and `stop` for an interactive, FSQ-owned Windows Sandbox with reusable mappings, one-time guest setup, and an expiring idle lease. Windows `quick-test run`, `case create`, and `case test` selecting WSB can reuse a healthy owned instance; `quick-test replay` and Control Plane do not attach.
- Use `fsq case create` to record and save a passing Case without project initialization, and `fsq case test` to replay files or directories with optional JUnit and Markdown reports. Use `fsq.yaml` for target defaults and `fsq init --agent skill` to install the updated Skill.
- Remove `fsq init --platform` and Workspace registration. `fsq ui` opens directly to Create / Run, with Cases, Runs, and Settings in the same shell. Existing Provider configuration, credentials, and Quick Test Run reports remain readable without migration.
- Add `WindowsLocator.title_re` for regex matching of control titles, keep `title` strictly literal, and fail safely on Win32 property-read errors or incomplete titles (#131).
- Use bounded retries for Windows Sandbox host artifact installation on transient WinError 5/32/33 (#132) and mirror cleanup on 32/33, with safe host I/O diagnostics (#127). Report safe Windows foreground-verification diagnostics during activation and before input dispatch, without relaxing input checks (#133).

## [0.4.7] - 2026-11-30

- Windows Sandbox CLI (`--sandbox wsb`) discovers and mounts all active Python `site-packages` directories (including user `site-packages` and `sys.path` entries) into `sitecustomize.py`, `PYTHONPATH`, `PATH`, DLL search directories, and VC++/MFC/pywin32 DLL staging, with matching multi-directory `windows_sandbox_runtime` readiness checks.
- CLI `--sandbox wsb` normalizes non-contract Windows Sandbox / guest exit codes (such as NTSTATUS/HRESULT or teardown crash codes) onto the documented CLI exit-category set (`{0, 1, 2, 3, 4, 5, 130}`) while preserving raw exit codes (with hex/NTSTATUS labels) and validated safe `guest_exception_type` / `bootstrap_exception_type` diagnostics in structured `error.details` and Human stderr output without leaking tracebacks or secrets.
- CLI Human error output on stderr now includes `Code: <error.code> (exit <code>, <category>)` alongside `Error:` and `Action:` plus allowlisted diagnostic fields, while keeping JSON/JSONL stdout pure. Dynamic execution terminal events in `events.jsonl` and `fsq runs logs` (`RunLogEvent` + Human/JSON/JSONL) include `exit_code`, `exit_reason`, and sanitized `primary_failure` diagnostics for non-success outcomes.
- Align installation documentation (`README.md`, `README.zh-CN.md`, `docs/getting-started.md`, `docs/getting-started.zh-CN.md`) to recommend `uv tool install fsq-agent` (retaining `python -m pip install --upgrade fsq-agent` as an alternative), and add read-only `PATH` multi-install `fsq` shadowing warnings (`DoctorResult.warnings`, honoring Windows `PATHEXT` case-insensitively and symlink/same-file deduplication) to `fsq doctor` Human and JSON/JSONL output without altering overall status or exit code.

## [0.4.6] - 2026-11-28

- Windows Sandbox CLI (`--sandbox wsb`) execution and `windows_sandbox_prerequisites` readiness diagnostics inspect `WindowsSandbox.exe` when `wsb.exe` is missing, distinguishing pre-24H2 legacy Windows Sandbox installations lacking the `wsb.exe` CLI (`windows.sandbox_legacy_without_cli` / `legacy_windows_sandbox_without_cli`) from uninstalled or disabled Windows Sandbox optional features (`windows.sandbox_cli_missing` / `windows_sandbox_not_enabled`) with administrator `Containers-DisposableClientVM` activation, reboot, and Cloud PC / VM nested-virtualization + Windows 11 24H2+ guidance.

## [0.4.5] - 2026-11-27

- CLI `case create`, `case test`, and `quick-test run` add isolated disposable Windows Sandbox execution (`--sandbox wsb` for `--platform windows`) with non-activating background Sandbox window placement, read-only host Python/package/user-config mounting, writable Workspace mounting with automatic guest-to-host path rebasing and metadata restoration, COM MTA / `comtypes` / VC++ & MFC runtime DLL setup, and guaranteed Sandbox teardown.
- `fsq doctor [--sandbox wsb]` and `fsq quick-test context --platform windows [--sandbox wsb]` add optional read-only Windows Sandbox readiness diagnostics (`windows_sandbox_cli`, `windows_sandbox_service`, `windows_sandbox_slot`, and `windows_sandbox_runtime`) without starting a VM or mutating host state.

## [0.4.3] - 2026-11-26

- `fsq` CLI adds eager root `--version` / `-V` (supporting Human `<prog_name> <version>`, `json`/`jsonl` `fsq.machine/v1` envelopes, and an `unknown` fallback when distribution metadata is absent), enables `-h` / `--help` uniformly across all commands and groups, and provides concise help text for all public commands and options.
- Windows launch handoff prevents hijacking pre-launch visible windows during asynchronous single-instance handoff, enforces post-launch window creation for `--new-window` and `--user-data-dir`, falls back to Win32 `GetWindowThreadProcessId` when UIA reports non-positive PIDs, protects borrowed-window reuse from `killApp`/`close()`, and uses non-blocking readiness polling.

## [0.4.2] - 2026-11-26

- Quick Test resolves targets from bounded read-only host application inventories cached per `(platform, target_id)` with single-shot LLM selection, single cache-miss refresh, simplified explicit Web URL handling, and transparent diagnostic errors.
- Quick Test initializes its dedicated Workspace and platform defaults only when missing. Concurrent preparations keep their own targets and starting URLs without overwriting shared settings; existing Case Manager and Run report links continue to work.
- iOS Quick Test supports Simulator and physical-device selection in CLI and Control Plane, read-only Simulator app discovery, and local signing preflight for physical devices. When physical-device app enumeration is unavailable, supply an exact bundle ID.
- Android, iOS, and Web Quick Test deterministically auto-select the sole ready target when `target_id` is omitted, while strictly preserving explicit selections and returning structured `target_unavailable` / `target_ambiguous` diagnostics otherwise.
- Windows verifies foreground ownership with bounded activation wait and Win32 owner-PID fallback, and binds UWP `ApplicationFrameHost` windows via `CoreWindow` ownership without requiring `window_title_re`.

## [0.4.1] - 2026-11-25

- Inline HTML report screenshots use WebP compression and omit raw step facts.
- Windows verifies foreground ownership before sending input. Screenshots render only the bound window, without reading the desktop or separate top-level popups.
- Windows and macOS UI snapshots redact credentials before XML escaping, withhold protected values, and enforce their output caps. Run evidence shares cycle- and depth-safe redaction.
- Evidence distinguishes unstarted targets from capture failures and does not require a post-action frame when preparation aborted. Explore downgrades a capture failure to a warning only after an explicitly linked retry of the same operation with complete evidence; no operation retries automatically. Managed completion reports the frozen status and summary.
- Visual assertions reject blank frames before sending images to a Provider. Windows and Web use the scoped five-platform `passed` / `failed` / `inconclusive` contract and reuse the authorized prepare frame. Web reasoned full-page assertions capture below the fold. `assertWithAI` requires `assertion`, `surface`, and an image region or `full_screen_reason`; the old `prompt` form is rejected. Strict replay, including Devices, runs without a provider and records visual assertions as unverified. Windows and Web support read-only `inspectWithAI` extraction; Windows also supports bound-window `point` pointer actions (`clickOn`, `doubleClickOn`, `rightClickOn`, `hoverOn`, `scrollOn`), verified 1:1 `inspectWithAI(mode="locate")`, and local `sampleColor`, while Web coordinate lookup remains unavailable.

## [0.4.0]

- Pin `appium-connect-agent==0.1.5` from PyPI. Finder-anchored and other native-target macOS sessions use guarded SDK desktop input without dispatching through the WDA host; input delivery and document verification remain separate.
- Read macOS display geometry without querying WDA source, preserve action diagnostics when evidence capture fails, and allow explicit owner-thread cleanup of pending or uncertain sessions.
- Distinguish task categories from named variants, verify record edits and recalculated values after commit, and reuse healthy macOS sessions for multi-document work.
- See the [release notes](docs/releases/v0.4.0.md) for upgrade guidance and verification scope.

## [0.3.9] - 2026-11-23

- Pin `appium-connect-agent==0.1.4` from PyPI. Android, iOS, and macOS share SDK-backed visual capture with an explicit host Run eligibility signal and independent per-frame authorization. `sample_color` provides exact local RGB without provider upload.
- Verify transient Finder menu targets before a single dispatch; never replay unknown mutations. Reuse healthy Finder-anchored sessions for the same verified Pages installation and report attributable permission-modal or foreground mismatch on rejected native snapshots.
- See the [release notes](docs/releases/v0.3.9.md) for compatibility and verification scope.

- Dynamic execution reuses unambiguous same-view locators and checks search scope before refining queries. Planning and verification preserve explicit constraints while supporting evidence-grounded delegated choices, historical record periods, and independent deliverables. Visual AI guidance avoids unauthorized or repeated probes.
- The iOS preset settles actions for 0.2 seconds, omits non-interactive zero-size snapshot leaves without semantic content by default, and reports bounded identifiers for attributable ambiguous matches without exposing secure field values.
- Dynamic runs retain up to 30 recent outputs within 60,000-character per-output and 180,000-character total inline limits. `agent_runtime.verification_enabled: false` skips the independent verification model call while retaining local result and evidence reconciliation.
- Dynamic execution guidance distinguishes verified zero from missing coverage, reserves turns for persistent deliverables, and improves segmented searches, structured forms, record deduplication, media transcription, and route-builder attachment checks.

## [0.3.8] - 2026-11-21

- macOS automation defaults to direct Appium Mac2. Finder-anchored native fallback is limited to eligible applications on the explicit XCTest quiescence blacklist.
- Finder-anchored native AX capture prioritizes windows and the active menu, with per-reference timeouts and a shared capture budget. Native locators and absence assertions use the same pruned projection; direct Mac2 behavior is unchanged.
- Native AX capture no longer treats optional metadata `kAXErrorFailure` as missing topology. When metadata reads fail, XPath resolution only proceeds for basic tag paths and numeric positions that can be verified without the failed reads; other XPath lookups are inconclusive.
- Added a local screenshot fallback and allowed subsequent actions to recover after a clean teardown followed by a failed session recreation.
- Added rich-canvas editing guidance. The release pins `appium-connect-agent==0.1.2` and `lxml==6.1.0`; see the [release notes](docs/releases/v0.3.8.md).

## [0.3.7] - 2026-11-21

Release preparation; this entry does not establish a published package, tag, or GitHub release. See the [release notes](docs/releases/v0.3.7.md) for upgrade steps and validation limits.

### Fixed

- `AppiumConnectMacOSDriver.launch_app` short-circuits idempotently when an active session is already bound to the resolved target `bundle_id` without non-empty `arguments` (regardless of `new_session=True` or `new_session=False`), probing liveness via `Session.ensure_alive` on owned sessions and foregrounding via `Session.device.activate_app` without tearing down or recreating WebDriverAgentMac. When creating or switching a Mac2 session for an already-running macOS GUI application (`lsappinfo info -only pid <bundle_id>`) without non-empty `arguments`, the driver pre-activates the running bundle via bounded `/usr/bin/open -b` before `create_mac2_session(..., no_reset=True, skip_app_kill=...)` while preserving `skip_app_kill=True` by default across session switches and disposal.
- `macos-harness.md` and `MacOSLaunchAppParams` clarify single-initialization vs cross-bundle Mac2 rebinding vs `new_session=false` foregrounding, native document/script extension preservation (`.pages`, `.numbers`, `.key`, `.scpt`) without Finder extension stripping, standard extensionless Obsidian WikiLinks (`[[NoteName]]`), and running saved Automator `.workflow` workflows when execution output is required.

## [0.3.6] - 2026-11-20

Release preparation; this entry does not establish a published package, tag, or GitHub release. See the [release notes](docs/releases/v0.3.6.md) for upgrade steps and validation limits.

### Added

- Windows Quick Test bundles a common application catalogue (`fsq_agent/config/applications.windows.yaml`) with stable presets for `edge`, `chrome`, `edge-beta`, `edge-canary`, `notepad`, and `calculator`, resolving concrete installed executable paths and optional `window_title_re` filters through existing intent analysis while preserving explicit-path precedence.

### Fixed

- `PywinautoWindowsDriver` binds main-window resolution and cleanup to the launched `app_path` identity instead of falling back to arbitrary active desktop windows or unconstrained global title regexes. Launch snapshots pre-existing top-level window handles (including minimized/offscreen windows) and running process IDs, prefers newly opened target windows across resident multi-PID single-instance handoff (plus `ApplicationFrameHost.exe` host frames when `window_title_re` is configured), keeps observations and actions anchored across OS focus changes, and restricts `killApp` / `close()` to terminating owned processes or closing only newly opened handoff windows while surfacing cleanup errors explicitly.

## [0.3.5] - 2026-11-19

Release preparation; this entry does not establish a published package, tag, or GitHub release. See the [release notes](docs/releases/v0.3.5.md) for upgrade steps and validation limits.

### Added

- Android `assert_with_ai` / `assertWithAI` accepts a structured visual assertion with an explicit image-pixel rectangle or nonblank full-screen reason. It remains assertion-only: no element-region mapping, grounding, driving, or coordinate output. External upload permission and current non-sensitive-frame classification are resolved anew by a trusted, non-persistent host callback for each invocation; previous frame decisions and static settings do not grant access.
- Android visual evidence carries a Run-local `HostCaptureEnvelopeV1`, single-frame PNG identity, monotonic capture window, bounded image/response budgets, and safe failure reason codes. Assertions share one current capture across Runner and driver; APNG, stale captures, and escaped artifact paths are refused.
- Android harness policy accepts optional `uiautomator2_wait_for_idle_timeout_ms` for owned Session creation: `None` leaves the SDK keyword omitted, and explicit built-in integers in `0..9007199254740991` retain their exact value, including zero. Borrowed Sessions reject an initial override. Ordinary defaults and Workspace v2 YAML remain unchanged.
- Android `inspect_element` / `inspectElement` reads complete safe attributes from one uniquely resolved element without compact-snapshot clipping, preserving explicit unavailable states and protecting password text.
- Android swipes support mutually exclusive display-direction, explicit-point, and Element-direction modes. Element gestures use current bounds and a finite distance fraction with a full-span default.
- Android UI snapshots include one fresh public SDK `Device.device_time` read with device-local datetime, numeric UTC offset, and ISO weekday. Missing clock facts remain explicitly unavailable without host-time, cached-time, or UI-navigation fallbacks; tree and time are separate non-atomic observations.
- Coding Agent tools accept an optional native `write_budget_status` hook. Validated gate receipts remain top-level model-visible JSON even when normal output limits externalize or omit the business body; unsupported harnesses retain their existing contract, and hook failures do not replace the primary result.
- Android owned Sessions default to a 900-second command-idle timeout with explicit-value preservation. Reuse after 45 seconds idle performs an owner-thread public SDK liveness check; deterministic dead-session recovery remains SDK-owned and non-destructive, without FSQ business-action replay or quarantine bypass.
- Neutral Agent requests may opt into `final_turn_instructions`: the shared engine reserves the last available logical turn for tool-free structured delivery from actual retained evidence, within the original turn limit. FSQ main execution enables this across Responses/Kimi and Gemini while preserving cleanup and hard-exhaustion behavior.
- macOS desktop automation migrates to `appium-connect-agent` (`appium_connect_agent` backend) via `AppiumConnectMacOSDriver` with lazy thread-affine managed loopback Appium server and Mac2 `Session` lifecycle, deterministic `TreeObservation` compact UI snapshot synthesis, and verified `Element`/`Device` actions. Direct `Appium-Python-Client` and `selenium` runtime dependencies, `MacOSHarnessSettings.appium_server_url`, and the `FSQ_MACOS_APPIUM_SERVER_URL` override are retired; macOS Doctor and Control Plane Preflight check `appium_connect_runtime` through static zero-subprocess `Runtime.diagnose(target_driver="mac2")` inspection.
- iOS Phase-1 CLI and SDK automation (`ios` platform) integrates through `appium-connect-agent` (`AppiumConnectIOSDriver` and `IOSHarness`) with lazy thread-affine managed loopback Appium server and XCUITest `Session` lifecycle, 22 dual-named action schemas, compact `<XCUIElementType*>` UI snapshots with `SecureTextField` redaction and fresh `Device.device_time` observations, proportional logical-point replay coordinate scaling, shared mobile `assertWithAI`/`inspectWithAI` visual capabilities, `IOSDeviceService` discovery, `Runtime.diagnose(target_driver="xcuitest")` Doctor checks, and bundled `ios-harness.md` guidance while keeping Control Plane scoped to Phase-1 supported surfaces.
- Human GitHub Copilot sign-in displays valid native UTC expiration and polling interval, with allowlisted stage, timing, polling, and HTTP diagnostics on failure without credentials or raw exception output.

### Fixed

- Legitimate browsing and exploration requests use evidence-grounded flow-delivery planning and verification, including Quick Test intent analysis. Valid blank planning goals fall back to the original request's constraints; malformed output and unusable scope still fail before UI actions.
- AgentTool file outputs redact literal and JSON-escaped runtime-secret values before model presentation and artifact persistence.
- Bounded artifact search and slice recovery preserve original source references and structured continuation when output envelopes exceed inline limits, without rewriting stored evidence or Unicode offsets. Historical references use safe Run-relative paths when private parent directories cannot be disclosed, and keep evidence stored without exposing an unsafe reference when no safe path exists.
- Direct Task planning without an explicit reference preserves the full description alongside a distinct name or legacy goal label instead of dropping subgoals.
- Main summaries, Case/Quick Test results, live Explore delivery, Markdown reports, and portable HTML preserve evidence-supported answers in the requested format and units. Verification rationale, incomplete coverage, failures, and status remain separate rather than replacing an available answer with a disclaimer or claiming a pass.
- Public main-answer interpretations reuse the existing report contract, retain resolvable source artifacts, and honor sharing replacements and summary/content omission. Case and Quick Test summaries share credential, authentication, and encoded-URL redaction.
- Cross-platform CI separates real SDK host/type prerequisites from portable FSQ behavior without reducing the matrix or assertion strength. Windows visual evidence uses native Run-relative, no-reparse handle reads with unchanged containment, integrity, and budget gates; controlled SDK wire peers avoid reverse DNS and retain real lifecycle/fencing proofs. Portable checks consume structured artifact paths rather than encoded text, deadline tests use a controlled clock, save-reconciliation tests await completion signals, and formatting follows the pinned Ruff policy.
- Main execution plans complete source fields and subset arithmetic before writes, then reads back and corrects authorized saved state before closing the Harness. Only valid external write-budget receipts guide throttling/reserves; absent or failed hooks add no write limits. Guidance also avoids unchanged ambiguous focus retries, uses file-list long-press rename when needed, and samples paused video content through observed controls.
- Android numeric text entry can recover once from an explicitly received SDK replacement-command rejection by clearing the same bound target, proving its identity and focus, and sending exact digit/minus/decimal keycodes consecutively without per-character inspections. Unknown outcomes, unsupported characters, unsafe targets, and unproven focus never trigger blind key entry; partial operations are not replayed. Only completed recovery accepts the exact cleared-text placeholder suffix used by Chromium accessibility; ordinary replacement retains exact readback.
- Android bare targets prefer exact text and use exact content-description only when no text element matches; ambiguity and explicit structured-locator precedence remain intact. Short-id schema/skill guidance prefers `locator.resourceId` without rewriting valid raw XPath.
- Android media-key aliases dispatch one corresponding public key event. `assert_state` now requires an explicit nonempty element locator in validation and published schemas instead of accepting unlocated text/state requests.
- Android safe failure diagnostics retain the actual SDK `condition_timeout` and `session_invalid` codes while keeping allowlisted completion facts, canonical operation IDs, and input-stage separation without backend-message leakage.
- Main execution receives Pre-Planner notes intact, in order, and without authority to weaken the task. Planning/execution/verification guidance preserves every requested subgoal and restriction, exact filename/extensions and object identity, and protected draft/terminal states; it calls for cross-screen ledgers, early blocked-candidate pruning, bounded search, and explicit write-budget discipline.
- Android text entry treats blank and `"null"` resource-id observations as absent. Unique text-only no-id targets bind exact class/package/bounds before replacement and verify through that text-independent anchor; post-entry re-anchoring failures explicitly warn that input was sent and UI state must be inspected before re-entering.
- Android UI snapshots preserve SDK-observed ids without inventing package prefixes for WebView or nonstandard controls. Trimmed short `resourceId` locators match bare ids or each candidate node's own package-qualified id in one unique-resolution XPath, including SystemUI and other application windows; fully qualified native ids remain exact and collisions fail closed.
- Android visual uncertainty remains `inconclusive` / Runner `incomplete` through nested execution, verification, reports, and recorded drafts. Exact same-subject contradictory evidence cannot be overridden by an AI pass; independent failures and cancellation retain precedence. Owned and borrowed Session captures deliver cooperative cancellation without accepting late pixels. Interrupted visual invocations retain observed provider request/response provenance, including an unknown upload disposition. Android Strict can start without a Provider and records the unresolved assertion instead of claiming verification; Explore and other platforms keep their Provider gates.
- Horizontal Android Element swipes inset edge-adjacent starts without collapsing valid spans; full rightward swipes reach the element's right boundary when it remains a valid display pixel. Vertical Element and explicit-point gestures retain their geometry. Untargeted direction gestures use vertical 20%–80% and horizontal 18%–82% physical-display interiors.
- Android text-entry pre-inspection, stable-id binding, and post-verification each use the default 25-second read-only operation budget. Exact readback, mutation counts, cancellation, timeout failures, and the separate assertion/observation budgets are unchanged.
- Android assertions inspect only the attributes needed by the active text, state, or existence branch, preserving compound locator constraints and the 10-second inspection budget. Input-text post-verification omits the unused visibility read while retaining target-identity, enabled-state, password/readability, bounds, and exact-text checks.
- Android retains pending Session, managed-runtime, and owner-thread resources until cleanup is proven complete, blocks implicit reconstruction after session failure, and consumes the SDK's public uncertain terminal-disposal contract instead of private lease state. Terminal disposal is local/owned-resource settlement, not confirmed remote Session closure.
- Coding Agent runtime cleanup failures remain independently visible alongside execution failures and cancellation instead of being reduced to warnings or masked by a completed final answer.
- Android close returns normally after an unconfirmed remote quit is taken over by fully completed public terminal disposal and all owned resources settle. Safe diagnostics preserve the unconfirmed DELETE; pending disposal, managed scope, or worker cleanup still fails visibly.
- Main-execution turn-budget exhaustion returns a complete inconclusive task result with a validated, explicitly runtime-generated terminal summary and no additional verifier request. Configured turn limits, real execution evidence, and independent cleanup/error precedence remain unchanged.
- Artifact search reports bounded Run-local repeated-search diagnostics across interleaved artifacts, provides character-offset slice/refinement guidance, and preserves saved-text offsets across Unicode lowercase expansion without implying a fresh UI observation.
- GitHub Copilot task preparation reuses a valid cached bearer token outside its 60-second expiration safety window without authentication requests or configuration writes. Non-interactive remote refresh shares at most three additional retries for transient transport, 429, or 5xx failures; deterministic authentication, format, and storage failures remain immediate errors. Task and inference budgets are unchanged.
- Interrupted Agent runs retain allowlisted domain error codes, reasons, HTTP statuses, and operating-system errno in `run_failed` events without copying raw exception text, credentials, headers, response bodies, or complete exception context.
- The bundled Android harness skill preserves requested foreground, timer/activity, draft, and settings terminal states instead of routinely killing the application after final verification. Explicit user/lifecycle closure or restart remains supported; runtime session disposal is not a business application kill action.
- Responses streaming Agent turns retry bounded pre-commit transport, timeout, rate-limit, service, and incomplete-stream failures without multiplying SDK retries or replaying accepted tool effects. Old streams settle before retry, cancellation remains effective, and deterministic authentication/schema/refusal/output failures are not repaired by additional model requests.
- Exhausted streamed turns retain safe neutral failure categories, reasons, HTTP status, and sanitized causal diagnostics; failed runner records and `run_failed` events preserve allowlisted engine fields without changing infrastructure failures into budget-generated inconclusive results.
- Android coordinate context, display gestures, and replay scaling use the SDK's public physical `Device.display_size()` without viewport, screenshot, offset, or cached-size fallbacks; coordinate recordings preserve the physical reference actually used by the invocation. Replay-only `reference_screen_size` is omitted from online schemas and rejected before online execution, while Strict recording and replay retain it.
- Workspace-relative `read_file` paths resolve once against an explicit Workspace base, independently of read permissions, rather than searching roots or inventing a `cases/android` prefix. Artifact current-Run containment remains unchanged.
- Android End/MoveEnd and MoveHome key aliases retain text-navigation semantics; `Ctrl+End` sends one control-modified event. Text-entry verification binds a stable observed resource identity before writing and rechecks that identity after replacement without replaying input.
- Android input failures preserve safe operation stage, SDK request/completion facts, and local lifecycle state without leaking input or backend messages. Closed and pending-cleanup failures remain distinct, with quarantine and primary-versus-evidence failure precedence preserved.
- Android and shared guidance reserve `assert_with_ai` for pure visual assertions, not locating/driving or approximating exact accessible state. Slider, filename-extension, and collection-deletion guidance requires precise readback, complete object identity, and preservation of the authorized root container.
- iOS `IOSHarnessSettings` and `AppiumConnectIOSDriver` forward optional typed initial-Session WDA policies (`xcuitest_wait_for_idle_timeout_seconds`, `xcuitest_snapshot_max_depth`, `xcuitest_accessibility_deadline_seconds`; defaulting to `None`) to `create_xcuitest_session(...)` while rejecting non-`None` overrides on borrowed Sessions. `input_text` and `clear_text` require an editable, enabled, visible XCUITest control, rebind mutable text-dependent locators to a stable `name` or `type`+`rect` predicate anchor, restrict `send_macos_keys` fallback to confirmed non-acceptance (`not_sent` or `response_received`), and verify post-write readback (with `SecureTextField` withholding); element-scoped `swipe` validates logical display bounds with horizontal edge insets, non-active or pending-cleanup sessions fail fast without implicit reconstruction, progressive startup retains creation-failure resources for owner-thread `Session.dispose` settlement, and `ios-harness.md` adds form-completion and observed-sequence guidance.

### Changed

- Published the AndroidWorld benchmark presentation (`95.69%`, `111/116`, `pass@1`), public-code leaderboard comparison, methodology/evidence links, and refined README/Website hierarchy (#53, #54, #55).
- Updated `pillow` to `13.0.0`, `vite` to `8.3.4`, and `vitest` / `@vitest/mocker` (#44, #45, #46).
- Python distribution metadata is prepared for version 0.3.5. The private npm package remains independently versioned at 0.1.0; this metadata preparation adds no runtime or dependency change.

### Integration status

- Android, macOS, and iOS integration depends on the published PyPI package `appium-connect-agent==0.1.0`, retiring the direct Git URL reference and `allow-direct-references` build metadata so `fsq-agent` wheel metadata satisfies `release.yml` PyPI publication checks.

## [0.3.2] - 2026-10-21

Release preparation; this entry does not establish a published package, tag, or GitHub release. See the [release notes](docs/releases/v0.3.2.md) for upgrade steps and validation limits.

### Fixed

- Android text-entry verification tolerates geometry changes only when a unique locator remains bound to the original resource, while retaining exact readback and target-identity checks. Ambiguous, unreadable, disabled, or mismatched targets remain non-success results without implicit write retries (#39).
- Android's initial device-context read retries once for the specifically identified `ApplicationSharedMemory not initialized` backend error; it does not repeat the application action or retry unrelated failures (#39).

### Changed

- Refreshed the bilingual README, Landing Page, current Android Quick Test demonstration, captions, screenshots, and media source records. The Website retains its headline and white/green visual identity, activates inline native video only on user action, and preserves independent viewing links (#41).
- Both public entry paths now lead to Quick Test through Coding Agent or FSQ UI as equal alternatives, with one complete repository-search → About website → homepage-verification example, evidence review, separate advanced Case/replay workflows, and Star/feedback destinations. Documentation contract tests follow the current onboarding (#41).
- Removed the duplicate YouTube cover-image links from both READMEs while retaining the GitHub inline video, text links, and three explanatory images (#42).
- Python distribution metadata is prepared for version 0.3.2. The private npm package remains independently versioned at 0.1.0; this metadata preparation adds no runtime or dependency change.

## [0.3.1] - 2026-10-20

Release preparation; this entry does not establish a published package, tag, or GitHub release. See the [release notes](docs/releases/v0.3.1.md) for upgrade steps and validation limits.

### Added

- Standalone `fsq quick-test context` and `fsq quick-test run` for Android, Web, Windows, and macOS under existing host/runtime restrictions, without project Workspace setup or an HTTP service.
- Optional Web-only `--url` supplies an exact HTTP(S) starting address separately from the required goal. Existing goal-only execution and the browser Quick Test input remain supported.

### Changed

- The package-owned, host-neutral FSQ Agent Skill guides a platform-neutral AI testing workflow and defaults to standalone Quick Test with actual streamed progress, cancellation of the same process, and evidence-based results. Candidates remain Run-local without Case publication. Explicit Case creation/replay and the provider-free Web Strict troubleshooting fallback remain available; the Codex compatibility integration is unchanged.
- The bilingual README now leads with user value, supports Coding Agent or `fsq ui` entry paths, and keeps detailed onboarding in the user guides.
- Python distribution metadata is prepared for version 0.3.1. The private npm package keeps its independent version.

### Fixed

- Web goal address parsing recognizes Chinese punctuation, paired wrappers, adjacent address labels, and Markdown boundaries while preserving exact address data and rejecting malformed or ambiguous references.
- Dynamic Web navigation receives the frozen starting address as authoritative task context, including its path, query, fragment, case, and escapes.

## [0.1.6] - 2026-10-13

### Added

- Saved-session GitHub Copilot model status and model switching in the Control Plane (#7).

### Fixed

- Workspace Doctor can inspect the registry in read-only Workspaces without attempting to create a writable lock, while preserving safe diagnostic causes for genuine failures (#5).
- Android context collection no longer issues the unused foreground-activity probe, eliminating the repeated approximately 10-second probe observed on the affected device without making a universal latency guarantee (#8).

### Changed

- Updated the indirect frontend dependency `source-map-js` from 1.2.1 to 1.2.2 (#1).

## [0.1.5] - 2026-10-13

### Added

- Initial open-source release preparation.
- DeepSeek Provider configuration through the CLI and Control Plane, with official Responses API inference and forward-compatible Flash/Pro model discovery.
- Package-owned, host-neutral FSQ Agent Skill onboarding for a provider-free Web Strict self-check and exact Run handoff to the local Control Plane.

### Changed

- FSQ business runtime and settings use SDK-neutral names: `DefaultCodingAgentRuntime`, `AgentRuntimeSettings`, `AgentPromptConfig`, and `agent_runtime`. Custom Python integrations and low-level runtime YAML must use the canonical names; the old SDK-prefixed exports and configuration key are not aliases.
- New dynamic Run provenance uses `agent_runtime.runner` and `agent_runtime.verifier`, with `agent_runtime_error` for generic runtime failures. External scripts matching old output strings need to adopt the new values. The actual OpenAI SDK backend and supplier identifiers are unchanged.
- Existing local data from v0.1.0 and later retains its original formats, labels, contents, and artifact paths. This naming update requires no Workspace reinitialization, configuration edits, or reauthentication; historical queries do not rewrite authoritative data.
- Documentation now recommends Skill-first onboarding, retains the TodoMVC Case as an advanced historical example, and describes the separate Codex compatibility integration.
- Package and repository metadata identify version 0.1.5 and the canonical `FSQ-lab/FSQ` repository.

### Removed

- Removed the legacy Playground browser application, standalone HTTP server, Python APIs, and packaged frontend assets. Use `fsq ui` for the supported Control Plane browser workflows; raw YAML dynamic execution, lifecycle-hook editing, completed-Run loading, and automatic Goal Case publication are not carried forward.

## [0.1.0] - Unreleased

### Added

- Evidence-first AI exploration and deterministic Case replay across Web, Android, Windows, and macOS.
- Local Workspace configuration, readiness diagnostics, user-level Provider configuration, Run queries, redacted logs, and offline HTML reports.
- Local Control Plane for Workspace, Provider, Case, Run, and evidence workflows.
- GitHub Copilot and Azure OpenAI Provider configuration.
- Wheel and source distributions containing all supported Python platform dependencies and compiled frontend assets.

### Stability

- This is an alpha release. Public APIs and Case authoring details may evolve before 1.0.

[Unreleased]: https://github.com/microsoft/FSQ/compare/v0.5.5...HEAD
[0.5.5]: https://github.com/microsoft/FSQ/compare/v0.5.4...v0.5.5
[0.5.4]: https://github.com/FSQ-lab/FSQ/compare/v0.5.3...v0.5.4
[0.5.3]: https://github.com/FSQ-lab/FSQ/compare/v0.5.2...v0.5.3
[0.5.2]: https://github.com/FSQ-lab/FSQ/compare/v0.5.1...v0.5.2
[0.5.1]: https://github.com/FSQ-lab/FSQ/compare/v0.5.0...v0.5.1
[0.5.0]: https://github.com/FSQ-lab/FSQ/compare/v0.4.9...v0.5.0
[0.4.9]: https://github.com/FSQ-lab/FSQ/compare/v0.4.8...v0.4.9
[0.4.8]: https://github.com/FSQ-lab/FSQ/compare/v0.4.7...v0.4.8
[0.4.7]: https://github.com/FSQ-lab/FSQ/compare/v0.4.6...v0.4.7
[0.4.6]: https://github.com/FSQ-lab/FSQ/compare/v0.4.5...v0.4.6
[0.4.5]: https://github.com/FSQ-lab/FSQ/compare/v0.4.3...v0.4.5
[0.4.3]: https://github.com/FSQ-lab/FSQ/compare/v0.4.2...v0.4.3
[0.4.2]: https://github.com/FSQ-lab/FSQ/compare/v0.4.1...v0.4.2
[0.4.1]: https://github.com/FSQ-lab/FSQ/compare/v0.4.0...v0.4.1
[0.4.0]: https://github.com/FSQ-lab/FSQ/compare/v0.3.9...v0.4.0
[0.3.9]: https://github.com/FSQ-lab/FSQ/compare/v0.3.8...v0.3.9
[0.3.8]: https://github.com/FSQ-lab/FSQ/compare/v0.3.7...v0.3.8
[0.3.7]: https://github.com/FSQ-lab/FSQ/compare/v0.3.6...v0.3.7
[0.3.6]: https://github.com/FSQ-lab/FSQ/compare/v0.3.5...v0.3.6
[0.3.5]: https://github.com/FSQ-lab/FSQ/compare/v0.3.2...v0.3.5
[0.3.2]: https://github.com/FSQ-lab/FSQ/compare/v0.3.1...v0.3.2
[0.3.1]: https://github.com/FSQ-lab/FSQ/compare/v0.3.0...v0.3.1
[0.1.6]: https://github.com/FSQ-lab/FSQ/compare/v0.1.5...v0.1.6
[0.1.5]: https://github.com/FSQ-lab/FSQ/compare/v0.1.0...v0.1.5
[0.1.0]: https://github.com/FSQ-lab/FSQ/releases/tag/v0.1.0

The 0.3.7 and 0.3.6 comparison references anticipate release tags; they do not establish that a tag or publication exists.
