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
  <a href="https://fsq-lab.github.io/FSQ/">Website</a> ·
  <a href="#quick-start">Quick start</a> ·
  <a href="#benchmarks">Benchmarks</a> ·
  <a href="README.zh-CN.md">中文</a> ·
  <a href="docs/getting-started.md">Guide</a> ·
  <a href="CONTRIBUTING.md">Contribute</a>
</p>

## See a complete test

https://github.com/user-attachments/assets/3acfecf4-bf48-4c76-8245-2eeef0dedb1f

[YouTube](https://youtu.be/f1sobvVHNg0) · [English captions](docs/media/quick-test.en.srt) · [Media provenance](docs/media/quick-test-demo-provenance.md)

A real Android Quick Test, from goal to evidence. Try Web below; setup and execution differ across platforms,
and search results and outcomes can vary. This recording is an observation, not a success guarantee.

## Explore once, replay strictly with zero LLM

- **`fsq case create`** lets AI explore the real app from a natural-language goal, verify the outcome, and emit a reviewable `.fsq.yaml` Case.
- **`fsq case test`** replays that unchanged Case strictly step-by-step in CI with **zero LLM calls** and captures offline evidence.

```yaml
schemaVersion: fsq.ai-test/v1
name: TodoMVC smoke test
platform: web
---
- startBrowser
- navigateTo:
    url: https://todomvc.com/examples/react/dist/
- assertVisible:
    target: TodoMVC heading
    locator:
      role: heading
      name: todos
    optional: false
- closeBrowser
```

Try zero-LLM replay on the separate full recorded TodoMVC fixture included in this repo:

```bash
fsq case test examples/web/example-domain.fsq.yaml
```

## Benchmarks

**95.69% (111/116*, pass@1)** on AndroidWorld · **Single Model · Strict Budget · 0 App Skills**.

<p align="center"><a href="frontend/website/public/benchmarks/androidworld-leaderboard.png"><img src="frontend/website/public/benchmarks/androidworld-leaderboard.png" width="100%" alt="AndroidWorld Benchmark Leaderboard Comparison — selected open-source and source-available projects, with a human reference baseline"></a></p>

[Full report](https://github.com/FSQ-lab/benchmarks/blob/main/androidworld/README.md) · [METHOD: frozen versions, budgets and audit limits](https://github.com/FSQ-lab/benchmarks/blob/main/androidworld/METHOD.md) · [Comparison provenance](frontend/website/public/benchmarks/leaderboard.json)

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

## Quick start

Choose **Coding Agent** or **FSQ UI**—equal paths to one test and evidence review. You need **Python 3.11+**,
a supported configured Provider, an **explicitly selected model**, and [platform prerequisites](docs/platform-prerequisites.md) for Web, Android, Windows, or macOS.
Enter credentials privately in local FSQ **Settings**, never in Coding Agent chat.

```bash
uv tool install fsq-agent
fsq ui
```

Recommended: `uv tool install fsq-agent` (upgrade with `uv tool upgrade fsq-agent`). Alternative: `python -m pip install --upgrade fsq-agent`.

- **Coding Agent:** follow the [Skill setup guide](docs/getting-started.md#coding-agent), then reload your agent.
  Ask it to verify the goal below with `fsq case create` using Web and your selected browser, without publishing a Case for the trial.
- **FSQ UI:** install and launch above, configure Provider/model in **Settings**, then return to **Create / Run**,
  select Web and a browser, paste the goal, and start. [UI guide](docs/getting-started.md#fsq-ui).

```text
Open https://github.com/microsoft/FSQ in the selected browser, follow the Website link, and verify that the page displays both "Describe a goal." and "Test the real app." Report the outcome with captured page evidence. Browse public pages only.
```

No project registration or platform initialization is needed. Open the report and inspect captured evidence:
failed, inconclusive, or preparation-error outcomes do not mean the checks passed.

## From goal to evidence

**Describe the journey and checks.** This editorial task card explains the recorded goal; its annotations are not product UI.

![Editorial task card explaining the recorded Quick Test goal](docs/media/quick-test-task.png)

**Watch the real app.** The Android browser and FSQ action timeline connect actions with screenshots and interface state.

![Real FSQ execution capture with action timeline and Android browser](docs/media/quick-test-execution.png)

**Inspect the result.** Real page and same-Run report captures separate execution, verification, and evidence completeness; surrounding explanations are editorial, not product UI.

![Editorial result card pairing real page evidence and the same Run report](docs/media/quick-test-result.png)

## Go further when you need to

- **Inspect:** compare screenshots, interface state, events, and reports with your expectations.
- **Manage Cases:** publish with `fsq case create` or choose **Save Case** after a passing browser run with a valid recording. **Cases** opens the current project's `fsq-tests/`; **Runs** opens persisted reports.
- **Replay separately:** review the unchanged Case before running `fsq case test` on a file or directory. It operates the target again; check prerequisites and repeated effects first. On Windows, use [managed Sandbox](docs/cli-reference.md#managed-windows-sandbox) for repeated tests.

## Help shape FSQ

If useful, [Star FSQ](https://github.com/microsoft/FSQ) or [share your experience](https://github.com/microsoft/FSQ/issues/new/choose)—neither is required to try it.
Include version, platform, sanitized goal, expected/actual outcome, and reviewed diagnostic excerpts only.
Remove credentials, personal data, private URLs, paths, and device identifiers from screenshots/logs; use [Security](SECURITY.md) for security issues.

> **Alpha:** for evaluation and contribution; interfaces may evolve before 1.0. Evidence stays local and may contain
> private app data: review before sharing, and never commit evidence or credentials. AI operations send necessary
> provider-bound inputs to your configured Provider. See [support and stability](docs/support-and-stability.md).

## Documentation

[CLI reference](docs/cli-reference.md) · [Case format](docs/case-format.md)

## License

[MIT](LICENSE) — Copyright (c) Microsoft Corporation.
