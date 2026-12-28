<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/logo-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/logo-light.svg">
    <img alt="FSQ — Fully Self Quality" src="docs/assets/logo-light.svg" width="320">
  </picture>
</p>

<h3 align="center">Describe a goal. Record once with AI. Replay strictly with zero LLM in CI.</h3>

<p align="center">
  Evidence-first AI UI testing across <strong>Web, Android, iOS, Windows (with managed Sandbox), and macOS</strong>.
  Let AI operate the real app, verify the outcome, and produce reviewable <code>.fsq.yaml</code> Cases with inspectable offline evidence.
</p>

<p align="center">
  <a href="https://github.com/microsoft/FSQ/actions/workflows/ci.yml"><img src="https://github.com/microsoft/FSQ/actions/workflows/ci.yml/badge.svg" alt="CI status"></a>
  <a href="https://www.python.org/downloads/"><img src="https://img.shields.io/badge/python-3.11%2B-blue" alt="Python 3.11 or newer"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-yellow.svg" alt="MIT license"></a>
  <img src="https://img.shields.io/badge/status-alpha-orange" alt="Alpha status">
  <a href="https://github.com/FSQ-lab/benchmarks/tree/main/androidworld"><img src="https://img.shields.io/badge/AndroidWorld-95.69%25%20%28111%2F116*%29-brightgreen" alt="AndroidWorld: 95.69% (111/116*)"></a>
</p>

<p align="center">
  <a href="https://microsoft.github.io/FSQ/">Website</a> ·
  <a href="#showcase">Showcase</a> ·
  <a href="#quick-start">Quick start</a> ·
  <a href="#benchmarks">Benchmarks</a> ·
  <a href="README.zh-CN.md">中文</a> ·
  <a href="docs/getting-started.md">Guide</a> ·
  <a href="CONTRIBUTING.md">Contribute</a>
</p>

<!-- Replace the poster link below with a standalone GitHub user-attachments MP4 URL for inline playback -->
[![Watch FSQ v0.5.5 Android strict replay demo (0:42, 26/26 steps, 0 LLM calls)](docs/media/v0.5.5-android-demo-poster.png)](https://microsoft.github.io/FSQ/media/v0.5.5-android-strict-replay-demo.mp4)

> **What you see in 0:42 (real v0.5.5 Android run):**
> - **2 real apps, bidirectional flow:** Markor (`trip-receipt.md`) → Pro Expense (`Team Lunch`, `$28.50`) → Markor (append & verify Status) → Pro Expense (assert persistence).
> - **Zero-LLM strict replay:** `fsq case test` replays **26/26** deterministic steps with **5** explicit assertions and **0 LLM calls**.
> - **Offline HTML evidence:** finishes with a standalone `fsq.report/v1` HTML report ([Watch HD MP4 on Website](https://microsoft.github.io/FSQ/media/v0.5.5-android-strict-replay-demo.mp4) · [English captions (.srt)](docs/media/v0.5.5-android-strict-replay-demo.en.srt) · [Provenance](docs/media/v0.5.5-android-demo-provenance.md)).

## Why FSQ

- **Explore and record once (`fsq case create`):** Describe a test goal in natural language, let AI operate the real app, verify the outcome, and emit a reviewable `.fsq.yaml` Case.
- **Reviewable Case contract (`fsq case format --check`):** Deterministic actions, locators, and assertions live in plain YAML under version control rather than opaque prompt runs.
- **Zero-LLM strict replay in CI (`fsq case test`):** Replay unchanged Cases step-by-step with zero model calls (unless a Case explicitly authors `assertWithAI`).
- **Offline inspectable evidence (`fsq.report/v1`):** Every Run persists screenshots, UI state, events, and standalone HTML/JSON/JUnit/bundle reports that separate execution, verification, and evidence completeness.

## Showcase

Both Cases below are checked into this repository and were replayed on real targets with `fsq case test` in strict mode (**zero LLM calls**).

### Showcase 1: Windows Managed Sandbox — Edge Toolbar Persistence

**Goal:** Launch Microsoft Edge in a clean Windows Sandbox, navigate to `edge://settings/appearance`, enable both the Home and History toolbar switches, assert both are checked via UI Automation, restart Edge completely, and assert both switches persist after relaunch.

```bash
fsq case test examples/windows/settings-toolbar-persistence.fsq.yaml --sandbox wsb
```

**Observed run (v0.5.5):** **16/16** deterministic UIA steps passed · **0 LLM calls** · **37.6s** case execution / **88.2s** total (including Windows Sandbox lifecycle).

<table>
  <tr>
    <td width="50%">

![Microsoft Edge running in Windows Sandbox with Home and History toolbar switches persisted after relaunch](docs/media/v0.5.5-edge-toolbar-persisted-in-wsb.png)

    </td>
    <td width="50%">

![FSQ v0.5.5 Strict evidence report overview for settings-toolbar-persistence](docs/media/v0.5.5-run-report-overview.png)

    </td>
  </tr>
  <tr>
    <td align="center"><sub>Real app state in Windows Sandbox (Home &amp; History persisted)</sub></td>
    <td align="center"><sub>Offline HTML Run Report (<code>fsq.report/v1</code> · 16/16 passed · 0 LLM)</sub></td>
  </tr>
</table>

<details>
<summary>Inspect key steps from <code>examples/windows/settings-toolbar-persistence.fsq.yaml</code></summary>

```yaml
schemaVersion: fsq.ai-test/v1
name: settings-toolbar-persistence
platform: windows
appId: edge
---
- launchApp: {}
- typeText:
    target: Edge address bar
    locator: { control_type: Edit, automation_id: view_1017, class_name: OmniboxViewViews }
    text: edge://settings/appearance
    textType: literal
    clear: true
- clickOn: { target: Turn on Home, locator: { title: Home, control_type: Button, parent_title: Home, parent_control_type: Group } }
- clickOn: { target: Turn on History, locator: { title: History, control_type: Button, parent_title: History, parent_control_type: Group } }
- assertState: { target: Home switch before restart, locator: { title: Home, control_type: Button, parent_title: Home, parent_control_type: Group }, checked: true }
- killApp: {}
- launchApp: {}
- assertState: { target: Home switch after restart, locator: { title: Home, control_type: Button, parent_title: Home, parent_control_type: Group }, checked: true }
- assertState: { target: History switch after restart, locator: { title: History, control_type: Button, parent_title: History, parent_control_type: Group }, checked: true }
```

Full file: [`examples/windows/settings-toolbar-persistence.fsq.yaml`](examples/windows/settings-toolbar-persistence.fsq.yaml)

</details>

### Showcase 2: Android Bidirectional Cross-App — Markor ↔ Pro Expense

**Goal:** Open `trip-receipt.md` in Markor (`net.gsantner.markor`) and verify its fields (`Team Lunch`, `28.50`, `Food`, `Q4 Sprint Sync`); switch to Pro Expense (`com.arduia.expense`) to add and verify the expense; switch back to Markor to append and verify `- Status: Logged in Pro Expense`; return to Pro Expense and assert `"Team Lunch"` remains persisted.

```bash
fsq case test examples/android/cross-app-receipt-to-expense.fsq.yaml
```

**Observed run (v0.5.5):** **26/26** steps passed (**5** explicit assertions) · **0 LLM calls** · **70.50s** on `AndroidWorldAvd` ([Watch 0:42 HD MP4 demo](https://microsoft.github.io/FSQ/media/v0.5.5-android-strict-replay-demo.mp4) · [English captions (.srt)](docs/media/v0.5.5-android-strict-replay-demo.en.srt) · [Provenance](docs/media/v0.5.5-android-demo-provenance.md) · [Markor persisted status note screenshot](docs/media/v0.5.5-android-markor-status-persisted.png)).

<table>
  <tr>
    <td width="50%">

![Pro Expense on Android showing the persisted Team Lunch 28.5 USD entry](docs/media/v0.5.5-android-pro-expense-persisted.png)

    </td>
    <td width="50%">

![FSQ v0.5.5 Strict evidence report overview for cross-app-receipt-to-expense](docs/media/v0.5.5-android-run-report-overview.png)

    </td>
  </tr>
  <tr>
    <td align="center"><sub>Real app state in Pro Expense (<code>Team Lunch</code> · 28.5 USD persisted)</sub></td>
    <td align="center"><sub>Offline HTML Run Report (<code>fsq.report/v1</code> · 26/26 passed · 0 LLM)</sub></td>
  </tr>
</table>

<details>
<summary>Inspect key steps from <code>examples/android/cross-app-receipt-to-expense.fsq.yaml</code></summary>

```yaml
schemaVersion: fsq.ai-test/v1
name: cross-app-receipt-to-expense
platform: android
appId: net.gsantner.markor
---
- launchApp: { app_id: net.gsantner.markor }
- tapOn: { target: trip-receipt.md }
- assert:
    element: { resourceId: document__fragment__edit__highlighting_editor }
    text: { equals: "# Trip Receipt\n- Item: Team Lunch\n- Amount: 28.50\n- Category: Food\n- Note: Q4 Sprint Sync\n" }
    optional: false
- launchApp: { app_id: com.arduia.expense }
- inputText: { locator: { resourceId: edt_name }, text: Team Lunch, textType: literal }
- inputText: { locator: { resourceId: edt_amount }, text: "28.50", textType: literal }
- assertVisible: { locator: { resourceId: com.arduia.expense:id/tv_name, text: Team Lunch }, optional: false }
- launchApp: { app_id: net.gsantner.markor }
- tapOn: { locator: { resourceId: action_save } }
- launchApp: { app_id: com.arduia.expense }
- assertVisible: { locator: { resourceId: com.arduia.expense:id/tv_name, text: Team Lunch }, optional: false }
```

Full file: [`examples/android/cross-app-receipt-to-expense.fsq.yaml`](examples/android/cross-app-receipt-to-expense.fsq.yaml)

</details>

## Quick start

Requires **Python 3.11+** and [platform prerequisites](docs/platform-prerequisites.md) for your target platform.

```bash
uv tool install fsq-agent
```

Upgrade with `uv tool upgrade fsq-agent`. Alternative: `python -m pip install --upgrade fsq-agent`.

### Step 1: Zero-LLM strict replay (no API key required)

Provider-free strict replay needs no API key or model configuration—only the target platform prerequisite (a Chromium-family browser for Web). Clone this repository to run the recorded 10-step TodoMVC Case in [`examples/web/example-domain.fsq.yaml`](examples/web/example-domain.fsq.yaml) (opens `https://todomvc.com/examples/react/dist/`, adds two items, completes the first, filters to Active, and asserts the remaining item):

```bash
git clone https://github.com/microsoft/FSQ.git
cd FSQ
fsq case test examples/web/example-domain.fsq.yaml
```

You can also replay the Windows Sandbox or Android showcase Cases above once their host prerequisites are ready. In FSQ UI, **Cases** browses the current project's `fsq-tests/` and **Runs** opens persisted reports; on Windows, use [managed Sandbox](docs/cli-reference.md#managed-windows-sandbox) for isolated repeated tests.

### Step 2: Record new Cases with AI

AI exploration (`fsq case create`) requires a supported configured Provider and an **explicitly selected model**. Enter API keys and credentials privately in local FSQ **Settings** (or `fsq providers configure`), never in Coding Agent chat.

Choose **FSQ UI** or **Coding Agent**—both are equal paths to running a test and inspecting evidence:

- **FSQ UI:** run `fsq ui`, configure Provider and model in **Settings**, then open **Create / Run**, select Web and a browser, paste the goal below, and start. [UI guide](docs/getting-started.md#fsq-ui).
- **Coding Agent:** run `fsq init --agent skill` ([Skill setup guide](docs/getting-started.md#coding-agent)), reload your agent, and ask it to run `fsq case create` with the goal below (without publishing a Case for the trial).

```text
Open https://github.com/microsoft/FSQ in the selected browser, follow the Website link, and verify that the page displays both "Describe a goal." and "Test the real app." Report the outcome with captured page evidence. Browse public pages only.
```

No project registration or platform initialization is needed. Inspect the generated report and evidence: failed, inconclusive, or preparation-error outcomes do not mean the checks passed.

**Supported Providers** (configured via **Settings** or `fsq providers configure <id>`):

| Provider | CLI ID | Authentication |
|---|---|---|
| OpenAI | `openai` | Official API key (Responses API) |
| Azure OpenAI | `azure_openai` | API key or Microsoft Entra ID (`--credential`) |
| GitHub Copilot | `github_copilot` | GitHub Device Flow or `gh` CLI (`--gh`) |
| Google Gemini | `google_gemini` | AI Studio API key (Interactions API) |
| DeepSeek | `deepseek` | Official API key (Responses API) |
| Kimi | `kimi` | Region-specific API key (`--region cn\|global`) |

## CI integration

`fsq case test` runs provider-free Cases with zero LLM calls, exports suite-level JUnit XML and Markdown summaries directly, and exits `0` on pass (`1` failed/inconclusive, `2` validation, `3` configuration, `4` environment/Provider unavailable, `5` infrastructure, `130` interrupted).

```yaml
name: FSQ Strict Replay

on:
  pull_request:

jobs:
  web-replay:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4

      - uses: actions/setup-python@v5
        with:
          python-version: "3.11"

      - name: Install FSQ
        run: python -m pip install --upgrade fsq-agent

      - name: Replay Web Case (zero LLM)
        run: |
          mkdir -p ci-evidence
          fsq case test examples/web/example-domain.fsq.yaml \
            --device chrome \
            --junit-xml ci-evidence/junit.xml \
            --markdown-summary ci-evidence/summary.md

      - name: Upload CI reports
        if: always()
        uses: actions/upload-artifact@v4
        with:
          name: fsq-ci-evidence
          path: ci-evidence
          if-no-files-found: warn
```

Need standalone offline HTML reports or full evidence bundles per Case in CI? Use `scripts/run-case-with-evidence.py` or `fsq runs export RUN_ID --format html|bundle`—see the [CI evidence guide](docs/ci-evidence.md).

## Platform support

Run `fsq doctor --platform <platform>` to diagnose host readiness without modifying the machine. Full details: [Platform prerequisites](docs/platform-prerequisites.md).

| Platform | Host OS | Driver / Runtime | Key Prerequisites | Scope & Boundaries |
|---|---|---|---|---|
| **Web** | Linux, macOS, Windows | Playwright | Chromium-family browser (`chromium`, Chrome/Edge stable/beta/dev/canary) | Firefox and WebKit are outside the current contract |
| **Android** | Linux, macOS, Windows | Managed Appium 3.7.0 + UiAutomator2 8.7.0 | ADB, Node.js (`^20.19.0 \|\| ^22.12.0 \|\| >=24.0.0`), JDK (`JAVA_HOME`), Android SDK (`ANDROID_HOME`/`ANDROID_SDK_ROOT`), authorized device/emulator | Target app must already be installed; FSQ does not authorize devices or install apps |
| **iOS** | macOS only | Managed Appium + XCUITest | Full Xcode, Node.js, booted Simulator or connected device | Physical devices require operator-local `~/.fsq/ios-signing.yaml`; Simulator uses installed app or `.app` path |
| **Windows** | Windows | pywinauto (+ optional `--sandbox wsb`) | Unlocked interactive desktop session, existing target app; WSB needs Windows 11 24H2+, Windows Sandbox enabled, and VC++/MFC host DLLs | Managed WSB uses one host slot; unmanaged WSB instances block attachment and are never closed |
| **macOS** | macOS | Managed Appium 3.7.0 + Mac2 | Full Xcode (Command Line Tools alone insufficient), Node.js, installed app path or bundle ID | Accessibility and Automation permissions remain operator-granted |

## Benchmarks

**95.69% (111/116*, pass@1)** on AndroidWorld · **Single Model · Strict Budget · 0 App Skills**.

<p align="center"><a href="frontend/website/public/benchmarks/androidworld-leaderboard.png"><img src="frontend/website/public/benchmarks/androidworld-leaderboard.png" width="100%" alt="AndroidWorld Benchmark Leaderboard Comparison — selected open-source and source-available projects, with a human reference baseline"></a></p>

[Full report](https://github.com/FSQ-lab/benchmarks/blob/main/androidworld/README.md) · [METHOD: frozen versions, budgets and audit limits](https://github.com/FSQ-lab/benchmarks/blob/main/androidworld/METHOD.md) · [Comparison provenance](frontend/website/public/benchmarks/leaderboard.json)

For a concrete historical **Explore benchmark** example from this campaign (not a zero-LLM strict replay), see `013-ExpenseAddMultipleFromGallery` in [`frontend/website/public/benchmarks/cases.json`](frontend/website/public/benchmarks/cases.json), where single-model AI exploration read three expenses from Simple Gallery Pro, entered them into Pro Expense, and verified the saved records.

<details>
<summary>Protocol & comparison disclosures (111/116*, mode B, leaderboard notes)</summary>

Representative open-source and public-code snapshots from the November 2026 Google Research archive and public reports,
plus a **human reference**—not the complete leaderboard including closed-source submissions or an official same-protocol ranking.
Protocols, step budgets, and score-to-code
commit bindings differ. Phone Use's license is unverified; UI-Venus/UI-TARS provide weights and inference code,
not a verified complete score-producing AndroidWorld Harness. License labels do not certify the full evaluated stack;
using a commercial model API alone does not make an Agent closed source. **Minitap's 94.0% is pass³, not pass@1.**

FSQ uses **113 original tasks + three disclosed task-contract corrections and mode B**, not unmodified-upstream
or stock-strict grading. The image rounds 95.69% to **95.7%**; `111/116*` refers to these conditions.

</details>

## Help shape FSQ

If useful, [Star FSQ](https://github.com/microsoft/FSQ) or [share your experience](https://github.com/microsoft/FSQ/issues/new/choose)—neither is required to try it. See [Contributing](CONTRIBUTING.md) to participate in development.
Include version, platform, sanitized goal, expected/actual outcome, and reviewed diagnostic excerpts only.
Remove credentials, personal data, private URLs, paths, and device identifiers from screenshots/logs; use [Security](SECURITY.md) for security issues.

> **Alpha & Privacy:** FSQ is alpha software for evaluation and contribution; interfaces may evolve before 1.0. Evidence stays local and may contain
> private app data: review before sharing, and never commit evidence or credentials. AI operations send necessary
> provider-bound inputs to your configured Provider. See [support and stability](docs/support-and-stability.md).

## Documentation

[Getting started](docs/getting-started.md) · [CLI reference](docs/cli-reference.md) · [Case format](docs/case-format.md) · [CI evidence](docs/ci-evidence.md) · [Platform prerequisites](docs/platform-prerequisites.md) · [Support and stability](docs/support-and-stability.md)

## License

[MIT](LICENSE) — Copyright (c) Microsoft Corporation.
