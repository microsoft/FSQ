# CLI Reference

FSQ installs `fsq` and the compatibility alias `fsq-agent`. Both invoke the same CLI. Run `fsq COMMAND --help` for the authoritative options of the installed version.

## Global options

| Option | Meaning |
|---|---|
| `--version`, `-V` | Show the installed FSQ version and exit (`fsq.machine/v1` envelope in `json`/`jsonl` mode). |
| `--output human\|json\|jsonl` | Select human or machine-readable output. |
| `--non-interactive` | Reject flows requiring terminal interaction. |
| `-h`, `--help` | Show help for `fsq` or any subcommand and exit. |

## Public commands

| Command | Purpose |
|---|---|
| `fsq init --agent skill` | Install the project-local Coding Agent Skill. |
| `fsq doctor [--platform PLATFORM] [--sandbox wsb]` | Diagnose host and Provider prerequisites. |
| `fsq providers configure/status` | Configure or inspect the user-level Provider. |
| `fsq secrets set/list/delete` | Manage user-level named runtime test secrets (`~/.fsq/secrets.json`). |
| `fsq case create` | Explore one goal and save a validated passing recording. |
| `fsq case test CASE_PATHS...` | Strictly replay Case files or directories; optionally export CI reports. |
| `fsq case format PATH` | Check, diff, or format Case YAML without executing it. |
| `fsq sandbox start/mount/status/stop` | Manage an interactive Windows Sandbox for repeated CLI tests. |
| `fsq runs list/show/logs/export` | Inspect or export persisted Runs from any directory. |
| `fsq ui` | Open Create / Run, Cases, Runs, and Settings in one local browser app. |

No command requires Workspace registration. `fsq ui` opens **Create / Run** directly; starting the server does not run a test. CLI Case operations do not start HTTP. See [the browser workflow](getting-started.md#open-the-control-plane).

## Create and test Cases

```bash
fsq doctor --platform web
fsq case create --platform web --target-id chrome --url https://example.com/ --goal "Verify the Example Domain heading" --save onboarding/example-domain
fsq case format fsq-tests/web --check
fsq case test fsq-tests/web --device chrome --junit-xml junit.xml --markdown-summary summary.md
```

Both execution commands accept `--spec FILE` (JSON or YAML) or `--spec -` (stdin). Explicit flags and spec values take priority over an optional `fsq.yaml`; conflicting explicit values are invalid. FSQ searches upward from the current directory and stops at the nearest `.git` boundary or filesystem root. No file is required. Put shareable defaults here, not credentials:

```yaml
secret_env:
  - MSA_EMAIL
  - MSA_PASSWORD
web:
  target_id: chrome
  url: https://example.com/
windows:
  app: out/Default/msedge.exe
  sandbox: wsb
  external_popups:
    presets:
      - system_auth
```

`secret_env` declares only allowlisted environment variable names (never plaintext values). Pass repeatable `--secret-env NAME` on `case create`, `case test`, `quick-test run`, or `quick-test replay` (or declare `secret_env` in `fsq.yaml` / `--spec`) to authorize those variables for a Run; values resolve with precedence `os.environ` > `~/.fsq/secrets.json` (and are injected single-use into Windows Sandbox when `--sandbox wsb` is active). On Windows, `windows.external_popups` (defaulting to `presets: [system_auth]`) controls cross-process system popup claiming (`system_auth`, `file_dialog`, or `custom_rules`).

`case create` uses goal inference or built-in defaults when inputs leave the target unresolved. Pass `--app` for an exact native app or `--url` for a known complete HTTP(S) starting address. Omit the URL for explicitly requested Web discovery. Select a mobile device or Web channel via `--target-id`; omission uses only the sole usable choice. Passing, valid recordings are published by default under `fsq-tests/<platform>/<module>/<slug>.fsq.yaml`. Explicit `--save MODULE/SLUG` or a project-contained relative `.fsq.yaml` path skips model naming. For verification only, use `--save=false` or `save_case: false` in a spec. Publication never overwrites different bytes; a save failure can produce exit `1` with an independently passing Run and retained candidate.

`case test` reads explicit files and recursively scans directories, deduplicates paths, then runs the matching Cases serially without target inference or source edits. Select `--platform` for mixed-platform inputs. Repeat `--tag` to match any supplied tag, use `--filter` for Case name/path, or `--fail-fast` to skip remaining Cases after the first non-pass. Empty selections fail before execution. Use `--app`, `--device`, or `--url` for runtime overrides; absent explicit or project inputs, native Cases use `appId`. A native Case without any app identity fails before actions. Single-file `--suggest` performs separate read-only AI analysis after the single replay; it can only add Run-local suggestions and candidate YAML.

`case.create` and `case.test` emit `fsq.machine/v1` results with `--output json`; `--output jsonl` streams actual progress followed by one terminal result/error when writable. Strict emits one suite result even for a single file, plus optional JUnit and Markdown. Exit categories: `0` success, `1` failed/inconclusive or requested save failed, `2` validation, `3` configuration, `4` Provider/environment unavailable, `5` infrastructure, `130` interruption. Cancellation targets the same Run; missing terminal facts do not authorize a retry.

## Run history and export

CLI and browser history read `~/.fsq/quick-test/.fsq/runs/`. Lookup uses the exact Run ID and optional platform, not the current directory or a workspace name. Existing offline reports and history remain in place. `fsq runs show RUN_ID --open` opens the local offline report; export requires neither a browser nor a Provider:

```bash
fsq --output json --non-interactive runs export RUN_ID --format html --output report.html
fsq runs export RUN_ID --format bundle --baseline BASELINE_RUN_ID --related-run EXPLORE_RUN_ID
```

Choose `json`, `junit`, `html`, or `bundle`. Without a destination, export writes a unique directory in the Run. Explicit destinations must be absent. Comparisons require compatible identity and lineage; `--share-profile PATH` transforms copies without publishing. A successful export exits zero even for a failed Run. See [CI evidence](ci-evidence.md).

## Coding Agent Skill

`fsq init --agent skill` installs `.agents/skills/fsq/SKILL.md`, its progressive `references/*.md` guides, and the explicit provider-free Web troubleshooting Case `assets/getting-started.web.fsq.yaml` in the current workspace directory. The Skill uses `doctor`, `case create`, `case format`, `case test`, `knowledge check`, `providers`, and `sandbox` when authorized. Provider keys remain local to user-operated Settings or interactive configuration, never Coding Agent chat. The Skill submits one authorized request, consumes actual evidence, and never retries a lost or uncertain outcome. Replay needs separate confirmation after disclosure of the exact source, target, and repeated effects.

Review the installed instructions and use the compatible host's discovery/reload
flow. Because installation copies package resources, upgrading the package or
reloading the host alone does not update an existing project copy. After a
package upgrade, run `fsq init --agent skill` from the user project directory,
review its backup/update result at `.agents/skills/fsq/`, then reload discovery
or start a new session. `--no-overwrite` deliberately
preserves an older existing copy.

Compatible GitHub Copilot and Codex clients discover the same
`.agents/skills/fsq/` installation; there is no separate Codex Skill
distribution. `--no-overwrite` skips each existing managed destination independently. `init` installs only the Skill, not a platform runtime, prerequisite, or Provider.

## Managed Windows Sandbox

```text
fsq sandbox start [--backend wsb] [--app PRESET_OR_EXE] [--mount HOST:GUEST[:ro|rw]]... [--setup COMMAND]... [--ttl DURATION] [--reset]
fsq sandbox mount --backend wsb HOST GUEST [--rw]
fsq sandbox status [--backend wsb] [--json]
fsq sandbox stop [--backend wsb] [--json]
```

`start` requires `--backend wsb` or `windows.sandbox: wsb` in the nearest `fsq.yaml`. An explicit `--app` overrides `windows.app`; project-relative paths resolve from the project file's directory. The app can be a bundled Windows preset or an existing `.exe`. With no explicit mounts, a local executable's parent is mapped read-only to `C:\fsq_app`.

Repeat `--mount` to specify directories; quote paths with spaces (for example `--mount "D:\build output:C:\test_app:ro"`). Guest directories must be absolute, and omitted permissions default to read-only. `mount` adds one mapping to a live managed instance, is idempotent for identical mappings, and requires `--rw` to grant guest writes. Reserved, overlapping, and incompatible mappings are rejected. To replace active mappings, deliberately rebuild the verified managed instance with `start --reset`.

Repeat `--setup` to run startup commands in order, once per instance. Starting again with compatible mounts and unchanged setup reuses and renews the instance; changed setup or `--reset` rebuilds it. The idle TTL defaults to `1h`; use a positive duration such as `30s`, `15m`, or `2h`, or `0` to disable expiry. Successful starts and mounts and completed attached invocations renew the lease. Expiry does not interrupt an active invocation.

Windows `case create` and `case test` with `--sandbox wsb` automatically reuse a healthy FSQ-managed instance. Compatible mappings are reused or added without rerunning setup. An empty slot uses a disposable VM; an occupied unmanaged slot blocks execution without attachment or teardown. A batch uses one instance. Browser tests continue to use a disposable VM.

A Case header's `appId` is resolved inside the guest, not used to mount host files. For an executable built on the host, pass `--app`, set `windows.app` in `fsq.yaml`, or supply an explicit mapping and a guest-resolvable app path.

For a local Windows build, record once, then replay the reviewed Case after rebuilding:

```powershell
fsq sandbox start --backend wsb --app 'out\Default\msedge.exe'
fsq case create --platform windows --sandbox wsb --app 'out\Default\msedge.exe' --goal 'Verify Settings opens' --save settings/open
ninja -C out/Default msedge
fsq case test fsq-tests/windows/settings/open.fsq.yaml --sandbox wsb --app 'out\Default\msedge.exe'
fsq sandbox stop
```

Finishing a test releases the application processes owned by that invocation without closing a healthy managed VM. The two tests write separate Run directories; `run.json` records `provenance.sandbox_reused`.

`status` reports `running`, `stopped`, `stale`, or `unmanaged_wsb_running` and includes the managed WSB ID, mounts, remaining idle TTL (`null` when disabled), and ExistingLogin health when applicable. `stop` is idempotent and only tears down a verified FSQ-managed instance; it never stops unmanaged VMs.

Lifecycle commands support global `--output human|json|jsonl`. `status --json` and `stop --json` select a terminal JSON envelope even if another output mode was inherited; the operation names are `sandbox.status` and `sandbox.stop` (`sandbox.start` and `sandbox.mount` for the other commands). Exit `2` means invalid input; exit `4` means host unavailable, unmanaged slot occupied, active mount incompatible, or lifecycle operation failed. See [Windows prerequisites](platform-prerequisites.md#windows).

## Provider configuration

```bash
fsq providers configure openai [--model MODEL] [--api-key KEY]
fsq providers configure azure_openai [--credential] [--base-url URL] [--model DEPLOYMENT] [--api-key KEY]
fsq providers configure deepseek [--model MODEL] [--api-key KEY]
fsq providers configure google_gemini [--model MODEL] [--api-key KEY]
fsq providers configure kimi [--region cn|global] [--model MODEL] [--api-key KEY]
fsq providers configure github_copilot [--gh] [--model MODEL]
fsq providers status
```

OpenAI uses the official API only and rejects `--base-url`. Human interactive mode hides omitted API-key input and requires explicit selection from authenticated, filtered GPT-5-or-later general models. An explicit `--model` must also be offered to that key. Saving re-fetches model metadata before activation and never sends inference. An empty eligible list cannot be saved.

OpenAI non-interactive/JSON/JSONL modes require both `--model` and `--api-key`. Avoid putting real keys in shared command history; use the hidden interactive prompt for local setup. Missing/inapplicable options exit 2; rejected candidates/models or confirmed local storage failures exit 3; supplier unavailability exits 4; unexpected/unconfirmed failures exit 5. No output includes the key. GitHub retains its Human-only device authorization flow unless `--gh` is passed; Azure supports endpoint/deployment/API-key configuration by default (verifying access with a non-inference `GET {base_url}models` request before saving `auth_mode: api_key`) or Microsoft Entra ID credential authentication with `--credential`.

With `--credential`, `fsq providers configure azure_openai --credential [--base-url URL] [--model DEPLOYMENT]` authenticates via non-interactive `DefaultAzureCredential` (`https://cognitiveservices.azure.com/.default`, for example after `az login` or with managed identity / service principal environment variables) and verifies access with a non-inference `GET {base_url}models` request before saving `auth_mode: credential` in `~/.fsq/config.yaml` with no local API key file under `~/.fsq/auth/`. `--credential` applies only to `azure_openai`, cannot be combined with `--api-key`, works across Human, `--output json`, `--output jsonl`, and `--non-interactive` modes, and prompts only for omitted `--base-url` and `--model` in Human mode. Because host Entra ID credentials do not cross the VM boundary, `--sandbox wsb` is rejected on the host for both Explore (`case create`) and Strict (`case test`) runs when `azure_openai` is active in `credential` mode.

With `--gh`, `fsq providers configure github_copilot --gh [--model MODEL]` reuses an existing `gh auth login` (`github.com`) OAuth credential non-interactively across Human, `--output json`, `--output jsonl`, and `--non-interactive` modes and saves `auth_mode: gh_cli` in `~/.fsq/config.yaml`. Omitting `--model` automatically selects the deterministic default eligible GPT-5+ model; subsequent sessions automatically synchronize local `gh` re-authentication or account switches (preserving the saved model when still offered or falling back to the account's default eligible GPT model). Classic PATs (`ghp_`) are not supported.

`fsq providers status` performs pure local configuration validation with zero network requests, zero `gh` subprocesses, and zero credential acquisition. It reports `status` (`ready` or `unavailable`), `configured`, `provider`, `auth_mode` (`api_key`, `credential`, `device_flow`, `gh_cli`, or `null` when unconfigured), optional Kimi `region`, `model`, `message`, and optional `action` (Human output prints `Auth mode: <auth_mode>` for every configured Provider). Use Control Plane Settings `Test connection` to send a minimal live inference check.

GitHub Copilot Human sign-in shows the verification URL and user code, plus the native expiration in UTC and polling interval when valid. Failures report safe diagnostic fields on stderr, including the authorization stage, error code, and available HTTP status, elapsed/remaining time, poll count, and last OAuth code. Local expiration is distinct from GitHub-reported expiration; unknown supplier error text is not printed. These diagnostics do not enable machine-mode login, change saved-session cache/refresh retries, or authorize automatic re-submission after an uncertain activation outcome.

DeepSeek follows the same hidden-key prompt, explicit discovered-model selection, machine-mode requirements, save-time revalidation, and exit categories as OpenAI. It rejects `--base-url` and uses only `https://api.deepseek.com/`. Eligible ids are `deepseek-flash`, exact versioned Flash ids from 4.1 onward, and exact versioned Pro ids from 4.0 onward; matching later versions have no upper bound. Keys are stored only in `~/.fsq/auth/deepseek.json`.

Google Gemini uses the same hidden-key prompt, explicit model selection, machine-mode requirements, and exit categories as OpenAI. It rejects `--base-url`. The complete paginated list is filtered to stable Gemini 3-or-later general-purpose Flash/Pro; a selected model must be offered to the candidate key. Vertex AI and Preview/specialized models are unsupported. Keys are stored only in `~/.fsq/auth/google-gemini.json`.

Kimi requires an explicit region: `cn` uses `https://api.moonshot.cn/v1`, while `global` uses `https://api.moonshot.ai/v1`. Keys are region-specific and are never retried against the other endpoint. Human mode prompts for region with no default, hides the key, loads stable K3-or-later models, and requires explicit selection even when only one model is returned. JSON, JSONL, and `--non-interactive` require `--region`, `--model`, and `--api-key`. Kimi rejects `--base-url`, uses Responses only, and never falls back to Chat Completions, Messages, another model, or another region. The selected region/model are stored in version-3 user configuration and the key in `~/.fsq/auth/kimi.json`.

All Provider commands are user-level and share the one active configuration under `~/.fsq` with Settings. Status does not discover models or send inference. Use Settings **Test connection** for an explicit saved-model request. A disconnected save is not a guaranteed cancellation and is never automatically retried. See the [setup guide](getting-started.md#configure-ai-exploration).

## Runtime test secrets

```bash
fsq secrets set MSA_PASSWORD          # interactive hidden prompt
echo "$MSA_PASSWORD" | fsq secrets set MSA_PASSWORD --value-stdin
fsq secrets list                      # names only; never prints values
fsq secrets delete MSA_PASSWORD
```

`fsq secrets` stores named local test secrets (intended for dedicated test accounts rather than personal production credentials; non-empty NUL-free values up to `8,192` characters) in `~/.fsq/secrets.json` (outside `~/.fsq/auth/`, never copied into WSB Provider snapshots or touched by Provider switching). Secret names must match `^[A-Za-z_][A-Za-z0-9_]*$` (`KEY=VALUE` and `--value` CLI arguments are rejected). Runs never implicitly expose stored secrets: declare the allowed variable names per Run via `--secret-env NAME`, `QuickTestSpec.secret_env`, or top-level `secret_env` in `fsq.yaml`. For each allowlisted name, FSQ resolves the value with precedence `os.environ` > `~/.fsq/secrets.json` and redacts it from snapshots, events, reports, and recorded Cases.

## Static Case formatting

```bash
fsq case format PATH [--check | --diff | --write] [--json]
```

`format` defaults to `--check` and shares generation's validator and serializer. `--diff` previews changes; `--write` validates before writing. Modes are exclusive. JSON diagnostics distinguish invalid input from formatting differences. See [Case format](case-format.md#canonical-formatting-and-static-checks).
