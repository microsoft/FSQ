# Frontend Entry: control-plane

## Purpose

Serve one production FSQ Control Plane shell for goal-based testing and recording, project Cases, persisted Runs and reports, and Provider Settings. The initial page is Create / Run. The browser does not own target validation, filesystem/Provider truth, execution, evidence classification, or report schemas.

## Dependencies

- React and React DOM provide the component runtime.
- TypeScript is the authored language and type-check boundary.
- Vite and the root Vite React plugin compile the entry within the repository multi-page build.
- Vitest, Testing Library, and a DOM test environment verify focused state and component behavior.
- `ts-ebml` and browser Canvas, `captureStream`, `MediaRecorder`, image, blob, and media APIs provide browser-side seekable WebM replay generation and playback.
- Browser built-ins provide fetch, `AbortController`, `EventSource`, image loading, and accessibility semantics.
- `/api/control-plane/*` is the only backend contract consumed by this entry.

The entry must not import Python-generated static assets, backend implementation files, or another frontend entry's private code. It does not introduce Redux, React Query, a client router, Tailwind, CSS-in-JS, or a component framework.

## Public Behavior

### Visual system

Control Plane uses a restrained light developer-tool interface: flat neutral canvas, pale navigation, white content surfaces, graphite text and fine borders. Indigo is the interaction accent; green, amber and red carry semantic status alongside text/icons. A subtle grid is limited to Screen evidence surfaces.

Typography uses the locally available `-apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif` stack, with `ui-monospace, SFMono-Regular, Consolas, monospace` for paths, source, commands, and logs. Normal interface text is 14px, secondary labels are at least 12px, section headings are 16–20px, and page headings are 24–28px. Font weights and spacing distinguish hierarchy without oversized headlines or excessive uppercase labels. Controls use 6–8px corners, ordinary panels use 10–12px corners, and depth comes primarily from surface contrast and borders; floating dialogs and the navigation drawer may use restrained shadows. Existing file-browser edge-to-edge geometry and original evidence image edges take precedence over panel rounding.

Persistent desktop navigation and the narrow drawer use shared shell spacing and visible active-page cues. Workflows share one set of controls and reserve screen area for preparation, live evidence, or terminal review. The shell does not impose feature-specific scroll state.

`DESIGN.md` in this module documents the FSQ-specific palette, type scale, component states, and layout examples under these SPEC contracts. Its visual references are the Vercel and Linear analyses in `VoltAgent/awesome-design-md`, pinned to commit `8147538b4226ae41e2487a9179e3bcc1f68e8554`; it adapts their neutral hierarchy, fine borders, compact rhythm, and restrained accent to an operational application. Visual examples and component recipes remain subordinate to this module SPEC. Runtime rendering uses bundled CSS, existing icons, and local fonts without fetching reference documents, remote styles, brand assets, or fonts.

### Typography and FSQ brand

Shared typography tokens define page titles at 24px/32px, dialog titles at 20px/28px, section titles at 18px/26px, body at 14px/21px, form controls at 13px/20px, and metadata at 12px/18px. Heading/legend margins are reset; equivalent roles share tokens across the workbench, Cases, Runs, Settings and dialogs.

The shell displays the supplied FSQ light SVG, matching `docs/assets/logo-light.svg` and the requested upstream asset, as a bundled local image in `src/assets/logo-light.svg`. It preserves the original artwork and aspect ratio, has an accessible FSQ name, fits both desktop sidebar and mobile drawer, and replaces the synthetic text mark. Runtime does not request the GitHub/raw asset or a remote font.

### Shared controls and interaction consistency

Standard buttons, inputs, native selects and complex-picker triggers use a 40px minimum control height; compact toolbar actions use 32px. Controls in one action row share a size tier and baseline. Coarse-pointer targets have at least 44px effective hit areas without overlap. Primary, secondary, quiet and destructive actions have consistent variants across features and dialogs. One action group emphasizes one principal action. Busy labels preserve control width; disabled actions expose their blocking reason nearby, not only on hover.

Fields share accessible labels, validation, readonly/disabled states and secret visibility controls. Bounded choices use native selects. Content tabs expose keyboard selection and labelled tab panels. Status chips are non-interactive and do not rely on color. Icons use the existing Lucide family; unfamiliar actions have visible labels.

Unselected and not-yet-checked conditions are neutral setup guidance, not failed checks. Actual unavailable/error/busy/terminal states retain their backend meanings. Error/retry feedback stays next to its operation, preserves appropriate drafts and never starts a run implicitly. Dialogs retain explicit initial focus, bounded Tab order, cancellation rules and return focus. Cancelled creation restores the originating page and connected initiating control.

Provider and Save Case forms/dialogs share control tiers, consistent focus rings, field and section spacing, and labelled cancel/primary actions. Dialogs use bounded narrow layouts and restore focus to the initiating control when valid.

### Unified shell and Create / Run

One `ControlPlaneShell` offers exactly four sidebar destinations in order: `Create / Run` (`QuickTestPage`), `Cases` (`QuickTestCasesPage`), `Runs` (`RunsPage`), and bottom `Settings` (`ConfigPage`). Only the current destination has `aria-current="page"`. The same destinations are available in the accessible narrow drawer. Launch without an address opens Create / Run directly, with no chooser, return-to-entry link, Home, Workspaces, or separate Test Runner. Settings is the only Provider editor and keeps its unsaved/pending/unknown outcome navigation guards.

Create / Run retains the composer beside environment checks, without a Workspace selector or separate execution-mode flow. Supported platforms are Android, iOS, Web, Windows and macOS under host restrictions. Mobile platforms expose Device selection and Web exposes Browser selection. Windows offers automatic target resolution, bundled presets, or a custom executable and a host-gated Windows Sandbox toggle. `Advanced: Spec & CLI Preview` shows the derived JSON and previews `fsq case create`; because a browser start does not publish by itself, the equivalent preview opts out of publication. Inferred target identity appears only after resolution.

iOS shows device identity, Simulator/physical kind and selectability. Physical-device signing guidance is safe and read-only; there is no browser signing editor. Run links open the exact persisted iOS report.

Quick Test automatically selects a target in the existing Device/Browser control for Android, iOS, and Web only when a successful, valid, current authoritative context response contains exactly one eligible choice and there is neither a selected identity nor explicit clearing intent. Eligibility uses the returned `selectable` and `status === 'ready'` facts for the platform's available devices or browser channels, not full environment readiness. Zero or multiple eligible choices leave selection empty; unavailable, offline, unauthorized, shutdown, or error entries are never auto-selected and do not disqualify a sole eligible choice. An eligible empty selection can become selected on a current refresh from zero or multiple eligible choices to one; stale, invalid, or failed responses never select a target.

Discovery and refresh preserve every existing nonempty Android, iOS, or Web selected identity, including unverified, disconnected, unavailable, or missing identities. They never clear an identity to select a fallback. The Device/Browser control retains that identity with truthful current status; configuration errors and unavailable or unchecked states retain existing diagnostic and Start-blocking semantics. Deliberate user reselection or clearing and the existing platform-change reset remain available.

Quick Test feature state owns transient target selection intent across Android, iOS, and Web. Manually clearing the Device/Browser control keeps it empty through ordinary refresh, mounted Settings navigation, and `New test`, without immediate automatic refill. Automatic-selection eligibility resets only on an actual platform change that already resets selection or a fresh page mount, subject to server task recovery and locks. No persistent preference, control, or action is added. Asynchronous responses never override newer manual intent, a pending Start, an attached task, an unknown start outcome, or a frozen execution context; server-restored target identity remains authoritative.

Selection alone is not Ready: Start waits for current context facts, matched target and all applicable Provider/runtime/physical-iOS signing checks. A selection does not submit a task or trigger a retry.

The environment region uses shared PreflightStatus and prerequisite presentation with safe repair command copy, passed-check disclosure, check time and refresh. Context marks only target-dependent checks pending until identification; unrelated failures remain visible. There is no separate target-configuration form.

The prompt asks for the application or search subject, intended actions, and expected outcome; technical identifiers may be written in that same prompt. Web accepts a valid explicit URL or a clear search/discovery goal without a URL; helper text describes both rather than requiring the user to know the website address being sought. Empty input has an immediate disabled-start reason; nonempty input is evaluated semantically by the server, not a length heuristic. A short actionable prompt is valid. An application name or bare search topic without a test objective cannot silently become a generic smoke test.

Address-free Web searches use the same browser selector, goal input, start action, shared environment checks, workbench, and report view. There is no extra search mode, search-engine setting, URL form, or clarification dialogue. Invalid supplied addresses still produce address errors; an otherwise clear address-free search does not. The page displays the actual search context and backend outcome without inventing a starting or discovered website URL. A reported discovered address is a result, not browser readiness or proof of verified success.

The API client consumes shared context/preparation. Start requires valid platform/device/browser context, a nonempty goal, applicable readiness, and no active/pending task. An unresolved application does not block the operation intended to identify it. Concrete target validation remains authoritative on the server.

Quick Test consumes the shared prerequisite and command-readiness facts through the API adapter without rebuilding diagnosis or collapsing its metadata into generic Provider/Runtime badges. Environment refresh obtains current context-bound facts and retains existing loading, stale-response, and safe-error handling.

Activating an enabled `Start Quick Test` immediately replaces the composer with the existing Explore activity-and-evidence workbench in the first UI update for the locally pending start request. Entry does not wait for the start response, a `requestId`, a `runId`, or successful preparation. Preparation and execution use this same workbench without another confirmation, route, preparation page, or intermediate single-column progress view. The submitted goal remains visible in the existing source summary, and duplicate submission and execution-context edits remain locked.

The existing single task-state badge shows `Preparing` for the actual locally pending start before authoritative current server status is available, and for server status `preparing`. Authoritative current server status takes precedence over local pending state, including a direct error or terminal result without an intervening running state. The badge shows `Running` only for server status `running`; stream connectivity, a local task-attached/running flag, and the existence of a request or Run identity do not establish execution. Preparation adds no substeps, phase groups, percentages, synthetic timeline events, or completed checks; the timeline continues to show only actual server events.

Quick Test does not display or announce internal transport-state labels during normal idle, initial connection, live updates, or normal terminal closure. Connection notices appear only for abnormal/degraded connectivity or unknown task state, using existing notice styling and accessible status/error semantics. Reconnection receives readable interruption/reconnecting feedback; polling fallback states that live updates are unavailable and task status is checked periodically, including when the browser lacks EventSource support, without claiming execution stopped. The connection notice disappears when normal operation resumes, without a recovery-success notification. Unknown start outcomes, task-identity mismatches, stream errors, and `run_ended` after server restart retain their safe messages and guidance even when the transport state is `ended`; hiding transport labels never suppresses these safeguards.

Connectivity presentation never determines the Preparing, Running or terminal badge, and does not fabricate progress. The workbench reuses shared timeline, Screen/UI Tree/Logs and selected-Action evidence. Before evidence or identities exist it shows truthful pending/no-evidence states. Cancellation cannot be sent before an accepted cancellable task identity is available.

Insufficient or ambiguous prompt, zero or multiple matches within the resolved target lookup, inference failure, discovery failure, and environment failure terminate preparation with distinct safe inline errors. An insufficient prompt explains that the prompt is too simple to infer test steps and asks the user to make the application and goal explicit. This is correction guidance, not a follow-up question: no candidate list, clarification dialog, alternative application, or automatic retry exists. The input and valid environment selections remain editable for a new explicit start. A failure after actual execution retains its evidence and cannot be labeled as a test that never started.

The workbench displays a canonical recorded/source `Case YAML` tab and preserves distinct execution, verification, and evidence outcomes. A passing Explore Run with a valid recording exposes `Save Case`, `Replay Case`, `Open report` when a persistent Run exists, and `New test`. Save prompts for module and slug, supports non-blocking naming suggestions, validates and previews the destination, preserves input on conflict, and offers an unchecked optional `fsq.yaml` update. Replay is a separate explicit Strict execution; completed replay compares actual durations when a valid baseline exists. New test returns to the composer and rechecks context without submitting.

In Quick Test `Cases` (`QuickTestCasesPage`), selectable Cases support multi-select checkboxes and per-module select-all checkboxes. The toolbar provides `Replay Selected (N)` and `Replay Filtered` actions that reuse the page's `App Override` and Windows `Windows Sandbox (wsb)` toggle and submit `POST /api/control-plane/quick-test/replay-batch` (rejecting or blocking mixed-platform selections with an inline explanation). While a batch runs, the page polls `GET /api/control-plane/quick-test/replay-batch/{batchId}` and renders a live progress bar (`Batch <current> / <total> · Passed <n> · Failed <n>`) with a `Stop Batch` cooperative cancel action. Upon completion or cancellation, the page displays a batch summary table with each Case's status badge, duration, sanitized `diagnosisSummary`, direct link to its persisted report when a `runId` is available, and a one-click `Retry Failed` action that re-submits only the non-passing Cases from that batch.

Navigation among Create / Run, Cases, Runs, and Settings does not cancel tasks. Returning to Create / Run reattaches to the same active Explore or single-replay identity without resubmitting. Unknown outcomes require reconciliation; restart cannot resume live tasks. Idle drafts survive mounted navigation, not page reload.

Cases scans only the current project's `fsq-tests/`, groups by platform/module, previews validated YAML, and offers single Case replay and same-platform multi-select/module or filtered batch replay with progress, cancel, and Retry Failed. Finished entries with persistent Run IDs link directly to Runs. No Workspace creation or file browser is present.

### Persisted Runs

Runs consumes `/api/control-plane/history` and the shared `fsq.report/v1` projection. `/#runs` opens the unified list directly; an optional `platform` filters the list, and detail requires `platform` and `run` with optional `step`. New links carry no Workspace parameter. Historical links with `workspace=quick-test` resolve the same validated platform/Run in this store; other Workspace scopes are not recognized. Invalid identity yields a scoped error, never a fallback scope. Browser refresh/back/forward retains validated history, including iOS, and does not authorize Start. Links from live tasks carry persistent Run identity only. Existing Provider navigation guards apply to Runs, including browser history transitions.

Lists show server-provided source/platform/mode/status/time/duration and failure/evidence facts, with status/mode/Case/since filters and bounded limits (20 default, 200 maximum). Counts/truncation, empty/no-match, loading, inferred/partial, unavailable, and retry states are distinct; there is no implicit unbounded pagination.

Detail presents result/primary failure first, then action timeline and selected evidence, explicit before/after or baseline comparison, Strict/Explore/Case lineage, and downloads/inventory. Execution, verification, evidence health, and processing remain independent. Plans/helpers/attempts never inflate test counts; action failures remain visible beside capture errors. Screenshot-only and snapshot-only steps are selectable, all captures retain identity/reason, and missing/clipped/transformed facts are explicit. Comparisons and relationships follow server validation, not names/order or visual guesses. Screenshot video is captured-frame playback, not Case replay.

Resolved persisted Run detail provides `Copy safe result` as a user-triggered local clipboard convenience. Clipboard and manual fallback use the same immutable string with this exact field order and one trailing newline:

```text
FSQ Run result
Platform: <platform>
Run ID: <run id>
Mode: <strict|explore|unknown>
Gate: <passed|failed|error|incomplete|unknown>
Open report: /#runs?platform=<encoded>&run=<encoded>
```

Values come only from the validated persisted response. Unrecognized mode/gate is unknown; missing or control-bearing Run identity disables copying. The payload omits live request ID, user root/path, source and target content, Provider data, evidence and errors. Copy introduces no execution, file mutation, or endpoint.

Copy uses `navigator.clipboard.writeText` and exposes idle, pending, success, and failed states without equating copy success with test success. Success is announced politely while focus remains on the action. Missing Clipboard support, permission denial, or write rejection displays the identical safe text in a labelled readonly selectable control, moves focus to it, and reports the failure beside the action. Missing or unvalidated Run identity disables copying rather than constructing a guessed route. Keyboard, screen-reader, narrow-layout, long-identity, and no-horizontal-overflow behavior follows the shared control and responsive contracts.

JSON/JUnit/portable HTML/bundle export uses server-issued export/file IDs and one format per request; the browser accepts no output path or share-profile file and makes no public-sharing safety claim. Requests, comparisons, downloads, and artifact state bind to complete Run identity; context changes cancel/invalidate stale responses. A valid explicit step hash takes precedence over default failure selection without unexpected focus movement.

The existing operational visual system applies: result above timeline/evidence, independently scrolling desktop panes, stacked narrow layouts, wrapped controls, contained source/log content, semantic tables/links/tabs/disclosures, visible focus, color-independent status, and reduced motion. Keyboard, responsive, restart/deep-link, stale-response, partial-evidence, comparison, and export behavior require browser verification with isolated persisted fixtures and no live Provider/Driver calls.

### Config

Settings retains the existing shared active-Provider forms, authorization/model selection and connection test. It distinguishes loading, unconfigured, configured and unavailable/error without exposing a separate `Session` status panel or polling `/config/status`. Unconfigured state offers Add configuration; configured state offers Change provider, with GitHub `Change model` and (for `device_flow` only) `Sign in again / Change account` actions. No retained profiles or settings placeholder is present.

Add/Change opens an accessible provider-choice dialog containing OpenAI, Azure OpenAI, DeepSeek, Google Gemini, Kimi, and GitHub Copilot in that order. OpenAI is the first available focus target. Selecting OpenAI, Azure, DeepSeek, Gemini, or Kimi closes the dialog and shows its configuration form in the main outlet; selecting GitHub as an initial or replacement Provider requests device authentication with no model field. `Sign in again / Change account` explicitly starts the same replacement flow and explains that the current GitHub Provider remains active until a model is selected and the replacement is saved. Ordinary `Change model` never starts device flow implicitly. The saved provider remains active until a complete candidate is activated. API-key form titles and all Provider summaries identify the concrete service, not a shared GPT-with-Azure-toggle type. Choice cards stack on narrow screens and use the shared visual/control tokens and `DialogFrame` behavior.

OpenAI, DeepSeek, Google Gemini, and Kimi share one declarative `ApiKeyConfigForm` component configured by per-Provider metadata (title, accessible field id prefix, optional Kimi region select, and optional Kimi/DeepSeek model-rule hint) while keeping supplier-specific drafts and request generations completely independent. Every API-key form contains a required API key (masked by default and explicitly revealable when populated from trusted-local Config), an explicit `Load models` command, a native Model select populated only from backend-offered eligible models, Cancel, and Save. No custom endpoint input, unrestricted model-name input, automatic page-load discovery, or default model is present. Discovery state is idle, loading, ready, empty, or error with retry. A valid empty response is an explicit unsaveable state rather than a generic error. Authentication, permissions, quota/rate-limit, timeout/network, and malformed-response failures retain safe operation-specific guidance without exposing upstream data.

A new OpenAI, DeepSeek, Gemini, or Kimi draft starts without a selected model (and without a selected region for Kimi). Editing a saved Provider shows its current model/key (and region for Kimi); loading is required before selecting another model. Reloading the same saved key (and Kimi region) may retain its saved model only if that exact id remains offered; it never selects a different default. Changing the key (or Kimi region) clears the candidate list and selection and requires another load and explicit selection. Key/region changes, Provider changes, navigation, or unmount abort outstanding discovery and invalidate its request generation so late results cannot repopulate another draft. Loading disables duplicate discovery and saving. Save requires a normalized dirty complete draft, a selection from the current list, and no pending discovery/save or blocked reconciliation; backend selection validation remains authoritative.

DeepSeek calls `/config/deepseek/models` and `/config/deepseek`, Google Gemini calls `/config/google-gemini/models` and `/config/google-gemini`, OpenAI calls `/config/openai/models` and `/config/openai`, and Kimi calls `/config/kimi/models` and `/config/kimi` with region `China` (`cn`) or `Global` (`global`). The client validates exact response shapes including `authMode="api_key"` on every API-key Provider and renders only the complete backend-provided ordered model facts without browser-side filtering. Kimi and DeepSeek keep a compact, muted rule hint beside the Model heading, visible before discovery and throughout loading, ready, empty, and error states (Kimi summarizes stable K3-or-later eligibility with prerelease, latest, and dated models excluded; DeepSeek summarizes the `deepseek-flash` alias, Flash V4.1-or-later, and Pro V4.0-or-later with extra suffixes excluded); hints wrap at narrow widths and are programmatically associated with the model select without changing its accessible name. Settings and connection results name each service explicitly; Create / Run uses the shared frozen Provider contract without supplier-specific execution modes.

The Azure form (`AzureConfigForm`) contains required Base URL, model and API key for `api_key` mode. An existing key from trusted local Config is masked by default with an accessible reveal control. Save submits the complete draft, runs backend zero-inference verification before persistence, and blocks competing actions while pending; confirmed pre-commit rejections display safe scoped errors while disconnected or ambiguous outcomes enter shared Config reconciliation. Cancel/navigation follow the shared dirty-draft guard. When the saved Azure OpenAI Provider uses `authMode="credential"`, Settings does not mount the editable API-key form or provide a browser form to configure credential mode; instead it renders a read-only active-provider panel (reusing the shared `.config-provider` / `.provider-details` presentation) displaying `Provider` (`Azure OpenAI`), `Authentication` (`Azure Credential (DefaultAzureCredential)`), normalized `Base URL`, and `Model`, along with a concise CLI-configuration notice (`fsq providers configure azure_openai --credential`), `Change provider` (allowing replacement with any Provider, including switching Azure OpenAI to API key mode and cancelling back cleanly), and `Test connection`.

One discriminated Config draft owns the active OpenAI, Azure, DeepSeek, Gemini, or Kimi edit while saved Provider truth remains separate. Dirty comparison trims surrounding whitespace; model-discovery state alone is not dirty. Cancel or confirmed discard before save submission clears candidate values, discovery state, and secret reveal state and restores the saved presentation. Replacement drafts never borrow another Provider's key or Kimi region. Discard prompts identify unsaved Provider changes rather than assuming Azure. Fields, region controls, secret controls, Cancel/primary action ordering, modal spacing, responsive behavior, and focus treatments use the shared light-neutral/indigo visual system; Settings does not introduce a grid background or competing control styles.

Provider saves expose a secret-free pending flag. While pending, conflicting inputs, submissions, dismissal, connection checks, and application-controlled navigation are locked. Reload or disconnect does not cancel server save; confirmed pre-commit failures preserve the old Provider and retryable draft.

A disconnected/aborted save, unreadable success response, or ambiguous internal failure enters an explicit unknown-outcome state, not an ordinary failed save. The candidate remains separate and is not automatically resubmitted or rolled back. While mounted, the feature performs one fresh Config read and exposes `Reload configuration` for explicit retry. Without a valid read, saved truth is unavailable and mutations/testing remain blocked. A successful read establishes the current snapshot and a reconciled state; explicit actions resume under normal dirty/replacement/test eligibility while a notice retains that the original request outcome was not confirmed. Matching candidate values are not proof of that request's success, and an old snapshot is not proof that a delayed save cannot commit later. Navigation during unresolved recovery requires a warning that leaving does not cancel the save. Re-entry and later reconciliation read current server truth; stale save callbacks cannot overwrite it. No server transaction-status, idempotency, cancellation, or concurrent-save ordering protocol is implied.

GitHub Copilot renders a read-only active-provider panel matching the Azure Credential panel structure: `Provider` (`GitHub Copilot GPT`), `Authentication` (`GitHub CLI (gh)` when `authMode === "gh_cli"`, `GitHub OAuth (Device Flow)` when `authMode === "device_flow"`), and `Model`, without `Configuration` or `Session` rows. Opening Settings reads only `GET /api/control-plane/config` and performs no `gh` or status probe. For `device_flow`, Settings exposes `Change model`, `Sign in again / Change account`, `Change provider`, and `Test connection`. For `gh_cli`, Settings hides `Sign in again / Change account`, keeps `Change model`, `Change provider`, and `Test connection`, and displays a `.field-help` terminal guidance note instructing the user to run `gh auth login` or `gh auth switch` to sign in or change accounts.

`Change model` requests models through `POST /api/control-plane/config/github/models` only when explicitly clicked. Loading identifies that the saved account is being used. If a `gh_cli` discovery synchronized the active model to match a switched `gh` account, Settings quietly reloads the persisted config snapshot so the active model stays truthful. Success presents a required native Model select containing only backend-offered general-purpose GPT 5-or-later models in service order; the saved model is selected when still offered, but Save is enabled only after an explicit different selection. If the saved model is absent, no replacement is selected automatically. Empty and retryable discovery failures preserve the current Provider/model and offer Retry models without login. On an explicit 401 reauthentication-required response (`provider_sign_in_required`): `device_flow` offers `Sign in with GitHub` to start replacement device flow while keeping the current Provider active; `gh_cli` hides `Sign in with GitHub` and shows the safe backend terminal guidance alongside `Retry models`.

GitHub waiting state for initial configuration or explicit reauthentication displays the verification URI as a new-tab link, user code with a copy control, expiration, status, and Cancel setup. The feature polls waiting and post-authorization model-loading states at bounded server-provided intervals. Authorization success leads to authenticated model discovery rather than immediate persistence. Discovery success presents the same required native Model select but starts with no selected value because it represents a replacement candidate. Save submits the selected model for the same pending authorization and displays the returned persisted Config truth only after activation succeeds.

Device-code failure, denial, and expiration retain a safe Retry that starts a new authorization. Model-discovery failure retains the pending authorization and offers Retry models; an empty eligible list is explicit, retryable, and cannot be saved. Known save failure preserves the selected model and previous provider for retry while the transaction remains valid. An unknown GitHub save outcome enters the shared Config reconciliation state, performs no automatic resubmission, and blocks conflicting actions until fresh Config truth is available. Close, cancellation, navigation, unmount, pending-transaction expiration, or backend shutdown clears only unsaved, non-saving GitHub state and preserves the previous provider. Polling, timers, and stale requests are cleared on every terminal or abandoned transition.

After a provider is persisted, the bottom action area contains `Test connection`. It tests only the latest saved configuration and is enabled only with a valid saved snapshot, no unsaved OpenAI/Azure/DeepSeek/Gemini edits or replacement draft, and no discovery, save, device-flow transition, test, or blocked reconciliation pending. Success and failure use a result dialog; success shows the explicit Provider identity, model, and elapsed duration, while failure shows the backend message/action without changing saved configuration. A successful minimal connection test is not proof that every model feature or Case works. The feature captures the initiating element before it becomes disabled, supplies `DialogFrame.returnFocus`, and restores focus to that connected control on dismissal. Async dialog content changes retain modal focus and Tab containment.

Config API unavailable state explains that editable configuration requires a loopback-bound and loopback-accessed Control Plane and does not expose editable values. Long endpoints, models, codes, and errors wrap without horizontal overflow.

### Active and terminal runs

Starting a run replaces the composer with:

- Source summary.
- One task-state badge in the run bar.
- For Explore, a safe live timeline derived from server events.
- For Strict Replay, the loaded YAML command step list from the selected case source with execution results derived from strict step result projection.
- Cancel while cancellation remains available.

The source summary displays only source identity and source text. For Explore, source text is the natural-language goal. For Strict Replay, source text is the selected YAML script content returned in the run snapshot, with the case path used only as fallback when source text is unavailable. It does not duplicate the run status badge already shown in the run bar. Long source text defaults to a single-line ellipsis view with an arrow disclosure for expanding and collapsing the complete source without breaking the source card layout. The disclosure appears on the source content line at the far right of the source text, not on the Run source title line and not vertically centered in the whole card.

On desktop, the run workspace is bounded to the viewport below the title bar. The operation column is narrower than the evidence column so Live evidence receives more horizontal space, while preserving responsive fallback without horizontal overflow. The operation and evidence cards keep their headers and outer status/action regions visible while timeline history and the active evidence surface scroll independently. Appended run events do not increase document height.

Explore timeline preserves every server event in sequence order as one flat list of event cards. It does not add phase group containers, phase headers, group summaries, or group-level disclosure controls. Timeline cards preserve their own label and safe message without replacing or fabricating events, and they do not show timestamps. Timeline cards show a status badge only when the server event includes a status; events without status do not display a fallback status badge. Selectable terminal Action cards preserve label, safe message, and server-provided status.

Strict Replay renders authored commands in source order with explicit invocation/attempt mapping, canonical identity, kind, normalized status, measured duration, and safe message. Skipped/cancelled/incomplete outcomes come from the backend rather than absence of a final result. Internal step/phase/call/artifact progress stays in Logs, not additional command cards or outcome authority.

Safe event messages default to one visual line with ellipsis. A message that overflows that line exposes one icon-only down-arrow control at the right edge; activation expands the complete message and changes the control to an up arrow, and a second activation collapses it. The control is a native button with an accessible Expand/Collapse message name and explicit expanded state.

Timeline history auto-follows appended events only while an active run remains near the bottom. During `preparing`, `running`, or `finalizing`, user scrolling upward pauses following, preserves the reading position, counts appended unseen events, and exposes Jump to latest. Activating Jump to latest synchronously sets the corresponding scroll region to its actual maximum scroll position, verifies bottom-follow state from the resulting geometry, clears the unseen count, removes the control, and transfers keyboard focus to that scroll region rather than leaving focus on a removed element. Returning to the bottom through ordinary scrolling also resumes following. Terminal runs never display Jump to latest regardless of preserved scroll position or focus. Run connection/update state is not rendered as a separate row beneath the source summary; timeline rows keep a small stable gap below the source summary. The timeline scroll region shows its vertical scrollbar from initial render without horizontal scrolling, so timeline cards remain visually centered and do not shift when scrolling becomes necessary.

The frontend does not fabricate waiting/completed timeline steps. Live updates do not steal focus.

Terminal actions stay outside bounded timeline scroll. Available actions depend on completed Explore or Strict facts; publication is only through the explicit Save Case flow described above. Terminal transitions do not force timeline or Logs scroll.

After an Explore run becomes terminal, timeline events that identify an execution step and have viewable selected-Action evidence are selectable Action cards. Selectable terminal cards remain visually distinct through an accent affordance, hover/focus treatment, and button semantics; non-selectable cards retain ordinary row presentation without receiving button semantics or an actionable cursor. Selecting one step highlights every timeline row representing that step and makes the right-side Screen and UI Tree tabs inspect that step without changing the active evidence tab. Selecting the same step again or activating Show run replay clears the selection. Action selection is unavailable while execution or finalization is active, when evidence is unavailable for the row, and for events without a step id.

After a strict run becomes terminal, authored action rows that have a `stepId` and viewable selected-Action evidence are selectable Action rows even when the backend emitted multiple lower-level events for that step. Selectable terminal rows remain visually distinct through an accent affordance, hover/focus treatment, and button semantics; non-selectable rows retain ordinary row presentation without receiving button semantics or an actionable cursor. Selecting one authored action row selects its `stepId`, highlights the matching action row, and makes the right-side Screen and UI Tree tabs inspect that step. Rows without viewable evidence stay non-selectable after terminal completion. The server-event stream remains available as the Logs event source instead of rendering as separate cards beneath the strict action rows.

Switching between terminal Action selections keeps the evidence surface stable. If the newly selected Action evidence is already available or a previous selected-Action Screen/UI Tree rendering can remain visible while the next Action artifacts load, the frontend does not replace the surface with a full-card loading state and does not show the `Loading Action evidence`/`Reading persisted Before and After artifacts` copy. Pending selected-Action artifact reads are indicated without clearing the currently rendered screenshot comparison or UI Tree diff; once the new artifacts resolve, the surface swaps directly to that Action's evidence, empty state, or scoped error state. Stale artifact responses from a previously selected Action do not replace the currently selected Action.

While a run is active, current action highlighting applies to every row that can be identified as current. Rows whose `stepId` matches `activeStep.stepId` use the active highlight first. When no rendered row can be matched by `activeStep.stepId`, the latest `running` timeline row is highlighted; if no row is explicitly running, the latest timeline row is highlighted. Terminal runs do not show active highlighting; they show only selected-Action highlighting when a user selects an Action.

### Live evidence

The right panel exposes semantic Screen, UI Tree, Logs, and (when recorded or source Case YAML is present) Case YAML tabs:

- Screen shows the latest real screenshot while a run is active. After completion with no selected Action, it automatically resolves or generates the persisted run replay and displays the stored seekable WebM with native playback controls. With an Action selected, it displays that step's available Before and After screenshots as a centered side-by-side comparison in capture order; one-sided evidence is shown without an empty fabricated counterpart. Selected Action screenshots are displayed as the original captured image content without additional image rounding, surrounding device-frame styling, or altered screenshot pixels. Selected Action screenshot media uses nearly the same visible sizing envelope as the run replay video: it should grow to use the available evidence-surface height and width, especially for Android portrait captures, while preserving comparison order, `object-fit: contain`, and internal scrolling instead of page-level clipping. Wide selected-Action screenshots are constrained by the visible evidence-surface width so a two-image Before/After comparison does not force page-level or evidence-surface horizontal scrolling; when two wide screenshots cannot fit side by side within the visible surface, the comparison stacks in capture order instead of stretching the images past the surface. Each selected Action screenshot keeps a compact white header directly attached above the image with dark Before/After text, matching the rendered screenshot image width rather than stretching across the grid column, so the label stays visually attached to the image.
- Screen evidence surfaces use a subtle grid workbench background behind screenshot, selected-Action screenshot, replay-video, and replay-generation states. Screenshot and replay-video media use the same visual sizing envelope and are constrained to the visible evidence surface with `object-fit: contain` behavior so desktop and narrow viewports can inspect the whole media without page-level clipping; overflow stays inside the evidence surface when the available viewport is smaller than the media.
- UI Tree loads the latest snapshot while active. Terminal Before/After formatting and line/inline diff come from Application/Report, including structured XML or raw fallback, without a frontend normalization algorithm. One-sided evidence remains readable; display limits, redaction, incomplete capture, and truncation are explicit.
- Logs render structured time, level, phase, tool, status, and safe message rows rather than raw JSON. The message column is width-bounded and defaults to a single-line ellipsis view that cannot widen the table; activating the message disclosure shows the complete message. The message column starts narrower than before and can be resized horizontally through a drag handle in the Logs header, with the width stored only in component state. Each log row exposes a native disclosure control that expands a complete pretty-printed safe JSON view of the event fields returned by the backend, including optional fields such as `sequence`, `stepId`, `label`, `durationMs`, `payload`, `toolCallId`, `toolArguments`, and `toolOutputPreview` when present. The Details JSON region never widens the table; it has its own horizontal scroll for long fields. The table header remains sticky in the bounded Logs scroll region. Logs do not expose Jump to latest; users inspect history through the Logs scroll region.
- Case YAML (in Quick Test workbench when recorded or source `.fsq.yaml` is available) renders the canonical YAML in monospace with clean vertical/horizontal containment and explicit empty/unavailable state when no valid recording exists.

Replay generation is automatic after terminal completion. The browser requests persisted screenshot frames in chronological order, uses their timestamps to derive bounded display durations, renders them through Canvas and `MediaRecorder`, converts the result to a seekable WebM through `ts-ebml`, uploads it to the frozen run, and then plays only the stored range-capable video URL. An existing stored video is reused. Runs with no readable frames show an unavailable state; unsupported browser media APIs, frame failures, generation failures, upload failures, and playback failures stay local to Screen and never change the truthful run result. Object URLs, media streams, timers, and in-flight generation are cleaned up when the run, selection, or component changes.

Each tab distinguishes loading, not-yet-captured, unavailable, oversized, failed, and available states. Evidence-tab failures do not replace the run result.

Screenshot-only and snapshot-only executions both qualify for terminal selection. All captures retain artifact/attempt identity and capture reason; repeated/failure captures are not collapsed by phase. Generated video is derived frame playback rather than deterministic Case execution or proof of uncaptured intermediate states.

The run stream resumes from the last accepted sequence. On stream failure, the client reconnects with bounded backoff and then falls back to run snapshots. A browser reload uses bootstrap to discover and resubscribe to a live in-memory request.

## Component And State Architecture

`src/assets/logo-light.svg` owns the bundled supplied FSQ light logo, preserving the repository/upstream artwork. Shared typography/control primitives remain owned by `src/styles/tokens.css`; feature styles own layout and local density.


Shared presentation ownership:

- `src/shared/ContentTabs.tsx`: typed content-tab rendering, roving keyboard focus and selection, shared across feature presentation tabs without owning feature state or transport.

Current application/shell ownership:

- `src/main.tsx`: React root for the shared browser entry.
- `src/app/`: One shell composition, guarded four-page navigation and supported Run hash resolution.
- `src/app/shell/ControlPlaneShell.tsx`: sidebar/title-bar/page-outlet geometry and narrow shell behavior.
- `src/app/shell/ControlPlaneSidebar.tsx`: reusable navigation presentation.
- `src/app/shell/navigation.ts`: typed centralized navigation metadata.
- `src/app/shell/shell.css`: shared shell/sidebar layout, responsive, and focus styles.

Quick Test state ownership:

- `src/features/quick-test/QuickTestPage.tsx` and `quick-test.css`: Quick Test composer (including Windows preset/custom `.exe` selector, Windows Sandbox toggle, and collapsible `Advanced: Spec & CLI Preview`), `Save Case` modal dialog, `Explore → Strict Replay` comparison bar, and composition of shared PreflightStatus, prerequisite, timeline, and evidence views.
- `src/features/quick-test/QuickTestCasesPage.tsx`: zero-Workspace `Cases` browser reading `/api/control-plane/quick-test/cases`, grouping by `platform`/`module`, showing validated YAML preview, and launching strict replay with optional target/sandbox overrides.
- `src/features/quick-test/useQuickTest.ts`: context binding, explicit start/replay/save/name-suggestion orchestration, reconciliation, server workflow identity, comparison metadata, browser-local convenience persistence for last-used Windows Sandbox toggle and custom `.exe` path hint (never written to repo), and mounted prompt/selection state.
- Focused frontend tests cover transport validation, navigation and report-link integration, target context, preparation, Case save/browse/replay, and live task recovery.
- `src/test/quickTestFixtures.ts`: shared typed context-diagnostics fixtures for transport, presentation, and lifecycle tests.
- Create / Run owns prompt, selection/clearing intent, Windows target/sandbox, readiness generation, Save Case state, comparison metadata and current test request. Shared evidence/stream components render normalized server facts and do not duplicate orchestration. Neither page calls Providers, filesystem or discovery tools directly.

Shared workbench ownership includes PreflightStatus and PrerequisiteList, the sequence-aware run stream, timeline/Case rows, normalized step evidence, replay-video, and Screen/UI Tree/Logs/Case YAML panels. These components do not own navigation, Case source or backend execution policy.

Current Config ownership:

Persisted Runs ownership resides in `src/features/runs/` for validated route/filter state, list/report requests, timeline/evidence/comparison/lineage presentation, and export commands; it consumes the common API adapter and report schema. This is independent of Config's Provider state.

- `src/features/config/ConfigPage.tsx`: Settings feature composition, loaded/empty/configured presentation, one discriminated OpenAI/Azure/DeepSeek/Gemini/Kimi draft, read-only Azure Credential and GitHub Copilot (`device_flow` / `gh_cli`) panels, and safe dirty/busy/recovery navigation coordination.
- `src/features/config/components/`: Provider choice (`ProviderDialog`), consolidated `ApiKeyConfigForm` for OpenAI/DeepSeek/Google Gemini/Kimi, `AzureConfigForm`, and shared `DialogFrame` / `ConnectionResultDialog`.
- `src/features/config/hooks/useProviderConfig.ts`: Config loading, OpenAI/DeepSeek/Gemini/Kimi discovery/save/reconciliation, complete Azure save with reconciliation, GitHub authorization/model-discovery polling, discovery retry, selected-model save, cancellation, saved-provider test, and stale-request cleanup (no `/config/status` polling).
- `src/styles/config.css`: Config feature layout and responsive presentation without overriding shell structure.

Shared transport ownership:

- `src/api/controlPlaneClient.ts`: Validated fetch/EventSource, errors and cancellation for Provider (`config` with uniform `authMode` validation across all six Providers), project Cases, live tasks, and persisted Runs.
- `src/api/types.ts`: Transport contract types including unified `ProviderAuthMode`, not filesystem or Provider business models.

Shell composition owns active page, guarded navigation and mounted page state; feature pages own server-backed requests and drafts. Scoped request cleanup prevents stale context, Run and evidence responses from winning after navigation or selection changes. Config alone stores editable Provider data; shell receives only safe dirty/pending/recovery facts. Browser state does not establish backend readiness.

## Frontend Architecture

- Architecture level: Level 3 Layered Frontend Application.
- Runtime boundary: React/TypeScript in the browser, consuming only `/api/control-plane/*`.
- State boundary: shell owns navigation and cross-page guards; Create / Run owns target and task context; Cases owns selection and batch status; Runs owns route-bound report/evidence requests; Settings owns the saved snapshot and private edit/auth state.
- Integration boundary: `src/api/controlPlaneClient.ts` owns fetch/EventSource details and runtime response validation; `src/api/types.ts` owns transport types.
- Dependency direction: feature components depend on shell props and API adapters; shell and API adapters do not import feature internals; frontend never imports Python implementation.
- Current framework and language: React 19 with TypeScript/TSX and CSS in the existing Vite entry.
- Rationale: four coordinated workflows, a shared live task and evidence surface, and guarded navigation need explicit shell, feature and transport boundaries, not a second store or framework.

## Build And Delivery

- Authored source lives under `frontend/control-plane`.
- `frontend/control-plane/index.html` is the Control Plane input in the root Vite MPA configuration.
- Development requests under `/api/control-plane` proxy to the local Control Plane Python server and preserve unbuffered SSE.
- Production output is generated under `fsq_agent/adapters/control_plane/static`, remains untracked, and is included in the Python wheel beside the canonical Control Plane adapter.
- Installed-wheel use serves the generated entry and API from one Python process and requires no Node.js/network access.
- Static route fallback is limited to the Control Plane entry.
- The root package manifest and lock file own all frontend dependencies. No nested package project or second lock file exists.

## Error Handling

The API client recognizes structured `code`, `message`, `action`, and optional safe `details`. User-visible errors say what happened and what action is available. They do not display tracebacks, hidden reasoning, raw internal JSON, secret values, or unnecessary local paths.

Selections, navigation and request generations scope async results. Stale context, report or evidence requests cannot replace new selections. Stream degradation, individual evidence failures, missing Runs and unavailable Provider state remain truthful local errors; they never manufacture execution truth. Reconciliation never implies resubmission.

## Accessibility And Responsive Behavior

- The visual system uses the shared light neutral canvas, white content surfaces, fine borders, restrained indigo interaction accent, persistent product navigation, and fixed context bar. Normal text meets WCAG AA contrast; interactive boundaries and focus indicators remain distinguishable against their surrounding surfaces.
- Desktop uses one persistent sidebar, wide composer beside checks, and viewport-bounded timeline/evidence panes. At narrow widths the shell drawer contains the same four destinations, focus is restored after dismissal, pages stack, and controls and evidence stay reachable without horizontal clipping.
- Native controls and semantic headings precede ARIA recreation. Navigation, dialog, evidence and run controls are keyboard-operable with visible focus and accurate current/expanded state.
- Status is communicated by text/icon as well as color. A restrained live region announces connection, start, cancellation, and terminal results.
- Tab behavior uses standard selected/tab-panel relationships. Icon-only controls have accessible names.
- Live updates preserve focus. Drawer/result/new-run focus transitions are explicit.
- Config choice/auth/result dialogs have labelled dialog/disclosure semantics, contained Tab order where modal, Escape cancellation where allowed, logical initial focus, and focus restoration. GitHub device authorization focuses its first useful waiting-state action, and model readiness focuses the labelled native select. Copy-code and every secret-visibility icon control have accessible names and tooltips.
- Message disclosure, Action selection, Show run replay, and Jump to latest use native keyboard-operable buttons with visible focus, accessible names, `aria-expanded`/`aria-pressed`/`aria-controls` where applicable, and unseen-event text that does not rely on color. Immediate Jump removal transfers focus to the labelled scroll region.
- Motion respects `prefers-reduced-motion`; functionality does not depend on animation.
- Screenshot alternative text identifies platform/target and evidence state.

## Verification Scope

Verification covers direct entry; exactly four accessible destinations; no Workspace affordances/requests; current target readiness and task recovery; Cases grouping, replay and batch state; historical list/filter/detail, direct and legacy Quick Test links, report steps and export; and Settings' saved/dirty/pending/recovery states. Validate locked install, typecheck, focused frontend tests and Vite production build. Real `fsq ui` browser verification uses isolated user and project data at desktop and narrow widths, exercising all destinations, navigation guards, historical detail and containment without implying live Provider/device execution. The packaged static entry requires no Node at runtime.

## Current Invariants

- The application has one shell and one history store. Historical report routing neither selects a filesystem scope nor confers execution readiness. Settings is the only Provider workflow.
- Config stores no provider profile list and never treats an OpenAI/Azure/DeepSeek/Gemini/Kimi draft as saved provider truth. Test connection is disabled while a draft differs from the loaded provider, a replacement is active, or saved truth is unavailable during reconciliation.
- GitHub token values never enter frontend state. API keys appear only in authorized Settings data and never in logs, reports or browser persistence. Saved GitHub model changes reuse authorized saved-session discovery and need no device-flow restart unless reauthentication is explicitly required.
- State stores minimum ground truth and derives display values.
- Context and report requests bind to the exact selected identity; stale responses cannot change it.
- Terminal selected-Action evidence loading is non-destructive: changing Action selection does not clear the current selected-Action Screen/UI Tree presentation before the next Action's artifacts resolve, and stale artifact reads cannot replace the current selection.
- No large evidence bytes are carried in SSE.
