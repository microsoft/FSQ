<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/logo-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/logo-light.svg">
    <img alt="FSQ - Fully Self Quality" src="docs/assets/logo-light.svg" width="320">
  </picture>
</p>

<h3 align="center">描述测试目标，AI 录制一次，CI 零 LLM 严格回放。</h3>

<p align="center">
  面向 <strong>Web、Android、iOS、Windows（含托管沙盒）与 macOS</strong> 的证据优先 AI UI 测试。
  让 AI 操作真实应用并验证结果，生成可审查的 <code>.fsq.yaml</code> Case 与可离线检查的执行证据。
</p>

<p align="center">
  <a href="https://github.com/microsoft/FSQ/actions/workflows/ci.yml"><img src="https://github.com/microsoft/FSQ/actions/workflows/ci.yml/badge.svg" alt="CI 状态"></a>
  <a href="https://www.python.org/downloads/"><img src="https://img.shields.io/badge/python-3.11%2B-blue" alt="Python 3.11 或更高版本"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-yellow.svg" alt="MIT 许可证"></a>
  <img src="https://img.shields.io/badge/status-alpha-orange" alt="Alpha 状态">
  <a href="https://github.com/FSQ-lab/benchmarks/tree/main/androidworld"><img src="https://img.shields.io/badge/AndroidWorld-95.69%25%20%28111%2F116*%29-brightgreen" alt="AndroidWorld：95.69%（111/116*）"></a>
</p>

<p align="center">
  <a href="https://microsoft.github.io/FSQ/">官网</a> ·
  <a href="#实机展示">实机展示</a> ·
  <a href="#快速开始">快速开始</a> ·
  <a href="#基准测评">基准测评</a> ·
  <a href="README.md">English</a> ·
  <a href="docs/getting-started.zh-CN.md">指南</a> ·
  <a href="CONTRIBUTING.md">参与贡献</a>
</p>

<!-- 后续上传 GitHub user-attachments 原位播放 MP4 直链后，可直接替换下方单行封面链接 -->
[![观看 FSQ v0.5.5 Android 跨应用零 LLM 严格回放高清演示（0:42，26/26 步骤通过）](docs/media/v0.5.5-android-demo-poster.png)](https://microsoft.github.io/FSQ/media/v0.5.5-android-strict-replay-demo.mp4)

> **42 秒演示导读（真实 v0.5.5 Android 运行）：**
> - **跨 2 个真实 App 双向闭环：** Markor（读取 `trip-receipt.md`）→ Pro Expense（录入 `Team Lunch` `$28.50`）→ Markor（写回并校验 Status）→ Pro Expense（断言持久化）。
> - **零 LLM 严格回放：** `fsq case test` 确定性回放 **26/26** 步，包含 **5** 个显式断言，**0 LLM 调用**。
> - **离线 HTML 证据报告：** 结束输出独立 `fsq.report/v1` HTML 报告（[在官网观看高清 MP4](https://microsoft.github.io/FSQ/media/v0.5.5-android-strict-replay-demo.mp4) · [英文字幕 (.srt)](docs/media/v0.5.5-android-strict-replay-demo.en.srt) · [录屏来源记录](docs/media/v0.5.5-android-demo-provenance.md)）。

## 为什么选择 FSQ

- **自然语言探索与录制（`fsq case create`）：** 用自然语言描述测试目标，让 AI 操作真实应用并验证结果，生成可审查的 `.fsq.yaml` Case。
- **可审查的 Case 契约（`fsq case format --check`）：** 确定性步骤、定位器与断言以纯文本 YAML 纳入版本控制，便于代码评审与长期维护。
- **CI 零 LLM 严格回放（`fsq case test`）：** 原样按步骤回放 Case，无需调用大模型（仅当 Case 显式编写 `assertWithAI` 时才需要 Provider）。
- **可离线检查的执行证据（`fsq.report/v1`）：** 每次运行均落盘截图、界面状态、事件时间线以及独立 HTML / JSON / JUnit / 证据包，清晰区分执行、验证与证据完整性。

## 实机展示

以下两个 Case 均保存在本仓库中，并已在真实环境中通过 `fsq case test` 严格回放模式验证通过（**零 LLM 调用**）。

### 展示 1：Windows 托管沙盒桌面端闭环（Edge 工具栏持久化）

**目标：** 在干净的 Windows Sandbox 中启动 Microsoft Edge，导航至 `edge://settings/appearance`，开启工具栏的 Home 与 History 按钮开关并通过 UI Automation 断言两者处于选中状态，彻底重启 Edge 后再次验证两个开关均已持久化生效。

```bash
fsq case test examples/windows/settings-toolbar-persistence.fsq.yaml --sandbox wsb
```

**实测结果（v0.5.5）：** **16/16** 确定性 UIA 步骤通过 · **0 LLM 调用** · 用例执行 **37.6s** / 总耗时 **88.2s**（含 Windows Sandbox 生命周期）。

<table>
  <tr>
    <td width="50%">

![Microsoft Edge 在 Windows Sandbox 中重启后 Home 与 History 工具栏开关持久化截图](docs/media/v0.5.5-edge-toolbar-persisted-in-wsb.png)

    </td>
    <td width="50%">

![FSQ v0.5.5 settings-toolbar-persistence 严格回放离线证据报告总览](docs/media/v0.5.5-run-report-overview.png)

    </td>
  </tr>
  <tr>
    <td align="center"><sub>Windows Sandbox 实机态（重启后 Home 与 History 持久化生效）</sub></td>
    <td align="center"><sub>离线 HTML 证据报告（<code>fsq.report/v1</code> · 16/16 通过 · 0 LLM）</sub></td>
  </tr>
</table>

<details>
<summary>展开查看 <code>examples/windows/settings-toolbar-persistence.fsq.yaml</code> 核心步骤</summary>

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

完整文件：[`examples/windows/settings-toolbar-persistence.fsq.yaml`](examples/windows/settings-toolbar-persistence.fsq.yaml)

</details>

### 展示 2：Android 双向跨应用闭环（Markor ↔ Pro Expense）

**目标：** 在 Markor（`net.gsantner.markor`）中打开 `trip-receipt.md` 并校验账单字段（`Team Lunch`、`28.50`、`Food`、`Q4 Sprint Sync`）；切换至 Pro Expense（`com.arduia.expense`）录入并验证该笔支出；切回 Markor 追加并校验 `- Status: Logged in Pro Expense`；最后再次切回 Pro Expense 断言 `"Team Lunch"` 仍然持久化存在。

```bash
fsq case test examples/android/cross-app-receipt-to-expense.fsq.yaml
```

**实测结果（v0.5.5）：** **26/26** 步骤通过（含 **5** 个显式断言）· **0 LLM 调用** · `AndroidWorldAvd` 实测 **70.50s**（[观看 0:42 高清 MP4 演示](https://microsoft.github.io/FSQ/media/v0.5.5-android-strict-replay-demo.mp4) · [英文字幕 (.srt)](docs/media/v0.5.5-android-strict-replay-demo.en.srt) · [录屏来源记录](docs/media/v0.5.5-android-demo-provenance.md) · [Markor 写回状态截图](docs/media/v0.5.5-android-markor-status-persisted.png)）。

<table>
  <tr>
    <td width="50%">

![Android 端 Pro Expense 显示已持久化的 Team Lunch 28.5 USD 支出记录](docs/media/v0.5.5-android-pro-expense-persisted.png)

    </td>
    <td width="50%">

![FSQ v0.5.5 cross-app-receipt-to-expense 严格回放离线证据报告总览](docs/media/v0.5.5-android-run-report-overview.png)

    </td>
  </tr>
  <tr>
    <td align="center"><sub>Pro Expense 实机态（<code>Team Lunch</code> · 28.5 USD 已持久化）</sub></td>
    <td align="center"><sub>离线 HTML 证据报告（<code>fsq.report/v1</code> · 26/26 通过 · 0 LLM）</sub></td>
  </tr>
</table>

<details>
<summary>展开查看 <code>examples/android/cross-app-receipt-to-expense.fsq.yaml</code> 核心步骤</summary>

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

完整文件：[`examples/android/cross-app-receipt-to-expense.fsq.yaml`](examples/android/cross-app-receipt-to-expense.fsq.yaml)

</details>

## 快速开始

需要 **Python 3.11+** 及目标平台的[前置条件](docs/platform-prerequisites.md)。

```bash
uv tool install fsq-agent
```

升级使用 `uv tool upgrade fsq-agent`；备选：`python -m pip install --upgrade fsq-agent`。

### 第一步：无需 API Key 的严格回放体验

不含 AI 断言的严格回放不需要配置任何 API Key 或 Provider，仅需满足目标平台前置条件（Web 需本机已安装 Chromium 系列浏览器）。克隆本仓库即可直接运行内置的 10 步 TodoMVC 录制示例 [`examples/web/example-domain.fsq.yaml`](examples/web/example-domain.fsq.yaml)（打开 `https://todomvc.com/examples/react/dist/`，添加两条待办、勾选第一条、切换至 Active 筛选并断言剩余项）：

```bash
git clone https://github.com/microsoft/FSQ.git
cd FSQ
fsq case test examples/web/example-domain.fsq.yaml
```

满足对应宿主环境前提后，也可直接回放上方 Windows 托管沙盒或 Android 跨应用 Showcase。在 FSQ UI 中，**Cases** 用于浏览当前项目的 `fsq-tests/`，**Runs** 用于查看历史报告；Windows 桌面重复测试可使用[托管沙盒](docs/cli-reference.md#managed-windows-sandbox)。

### 第二步：用 AI 探索并录制新 Case

AI 探索录制（`fsq case create`）需要已配置的受支持 Provider 与**明确选择的模型**。凭据与 API Key 请在本地 FSQ **Settings**（或 `fsq providers configure`）中私下输入，不要发到 Coding Agent 聊天。

**FSQ UI** 与 **Coding Agent** 是平等的两个入口：

- **FSQ UI：** 运行 `fsq ui`，在 **Settings** 配置 Provider 并明确选择模型，返回 **Create / Run**，选择 Web 和可用浏览器，粘贴下方目标并开始测试。详见 [FSQ UI 指南](docs/getting-started.zh-CN.md#fsq-ui)。
- **Coding Agent：** 运行 `fsq init --agent skill`（详见[安装与 Skill 配置指南](docs/getting-started.zh-CN.md#coding-agent)），重新加载 Coding Agent，然后请它用 `fsq case create` 在确认的浏览器中验证下方目标（本次不发布 Case）。

```text
使用已选择的浏览器打开 https://github.com/microsoft/FSQ，访问官网链接，验证目标页面同时显示 "Describe a goal." 和 "Test the real app."，并结合捕获的页面证据报告结果。只浏览公开页面。
```

无需注册项目或初始化平台。运行后对照报告与页面证据；失败、无法确定或准备错误都不能当作检查通过。

**受支持的 Provider**（通过 **Settings** 或 `fsq providers configure <id>` 配置）：

| Provider | CLI ID | 认证方式 |
|---|---|---|
| OpenAI | `openai` | 官方 API Key（Responses API） |
| Azure OpenAI | `azure_openai` | API Key 或 Microsoft Entra ID（`--credential`） |
| GitHub Copilot | `github_copilot` | GitHub Device Flow 或 `gh` CLI（`--gh`） |
| Google Gemini | `google_gemini` | AI Studio API Key（Interactions API） |
| DeepSeek | `deepseek` | 官方 API Key（Responses API） |
| Kimi | `kimi` | 分区 API Key（`--region cn\|global`） |

## CI 集成示例

`fsq case test` 在无 Provider 依赖的 Case 上以零 LLM 调用运行，可直接输出套件级 JUnit XML 与 Markdown 摘要，退出码语义清晰：`0` 通过、`1` 失败/无法确定、`2` 校验错误、`3` 配置错误、`4` 环境或 Provider 不可用、`5` 基础设施错误、`130` 中断。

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

若需要在 CI 中为单条 Case 导出独立离线 HTML 报告与完整证据包，可使用 `scripts/run-case-with-evidence.py` 或 `fsq runs export RUN_ID --format html|bundle`，详见 [CI 证据指南](docs/ci-evidence.md)。

## 平台支持矩阵

运行 `fsq doctor --platform <platform>` 可在不改动本机环境的前提下诊断宿主就绪状态。完整说明见[平台前置条件](docs/platform-prerequisites.md)。

| 平台 | 宿主系统 | 驱动 / 运行时 | 关键前置依赖 | 能力边界 |
|---|---|---|---|---|
| **Web** | Linux、macOS、Windows | Playwright | Chromium 系列浏览器（`chromium`、Chrome / Edge 各通道） | 不支持 Firefox 与 WebKit |
| **Android** | Linux、macOS、Windows | 托管 Appium 3.7.0 + UiAutomator2 8.7.0 | ADB、Node.js（`^20.19.0 \|\| ^22.12.0 \|\| >=24.0.0`）、JDK（`JAVA_HOME`）、Android SDK（`ANDROID_HOME`/`ANDROID_SDK_ROOT`）、已授权设备或模拟器 | 目标应用须预先安装；FSQ 不代为授权设备或安装应用 |
| **iOS** | 仅 macOS | 托管 Appium + XCUITest | 完整版 Xcode、Node.js、已启动的 Simulator 或已连接真机 | 真机须配置本机 `~/.fsq/ios-signing.yaml`；Simulator 使用已安装应用或 `.app` 路径 |
| **Windows** | Windows | pywinauto（可选 `--sandbox wsb`） | 已解锁的交互式桌面会话、已存在的目标应用；WSB 需 Windows 11 24H2+、已启用 Windows Sandbox 及 VC++/MFC 宿主 DLL | 托管 WSB 占用单一宿主槽位；未受托管的 WSB 实例会阻断挂载且不会被自动关闭 |
| **macOS** | macOS | 托管 Appium 3.7.0 + Mac2 | 完整版 Xcode（仅 Command Line Tools 不足）、Node.js、已安装应用路径或 Bundle ID | 辅助功能（Accessibility）与自动化（Automation）权限由操作者自行授予 |

## 基准测评

AndroidWorld **95.69%（111/116*，pass@1）** · **Single Model · Strict Budget · 0 App Skills**。

<p align="center"><a href="frontend/website/public/benchmarks/androidworld-leaderboard.png"><img src="frontend/website/public/benchmarks/androidworld-leaderboard.png" width="100%" alt="AndroidWorld Benchmark Leaderboard Comparison — 开源与源码公开代表项目对比，含人类参考基线"></a></p>

[完整中文报告](https://github.com/FSQ-lab/benchmarks/blob/main/androidworld/README.zh-CN.md) · [METHOD](https://github.com/FSQ-lab/benchmarks/blob/main/androidworld/METHOD.md) · [对比来源与公开范围](frontend/website/public/benchmarks/leaderboard.json) · [完整证据](https://github.com/FSQ-lab/benchmarks/releases/tag/androidworld-2026-11-19)

如需查看该次评测中的历史 **AI Explore 评测**示例（注：属于 Explore benchmark，而非零 LLM 严格回放），可参考 [`frontend/website/public/benchmarks/cases.json`](frontend/website/public/benchmarks/cases.json) 中的 `013-ExpenseAddMultipleFromGallery`：单模型 AI 探索从 Simple Gallery Pro 图片中读取三笔支出，跨应用录入 Pro Expense 并回查保存结果。

<details>
<summary>评测协议与对比口径说明（111/116*、Mode B、榜单说明）</summary>

本图是代表性开源与源码公开项目的公开成绩快照，含人类参考，依据 Google Research 2026 年 11 月归档榜单及后续报告；
**不是含闭源提交的完整总榜，也不是官方同协议排名**。各项目协议、步数预算及分数与代码 commit 的绑定程度不同，不能按行序宣称受控名次。
Phone Use 源码公开但许可证未核实；UI-Venus/UI-TARS 仅核实公开权重和推理代码，未核实完整受测 AndroidWorld Harness。
许可标签不认证完整评测栈，调用商业模型 API 也不决定 Agent 代码是否开源。**Minitap 的 94.0% 是 pass³，非 pass@1。**

FSQ 使用 **113 项原版任务 + 3 项披露的任务契约修正、mode B**，并非原版 stock-strict 成绩；图中 95.7% 为圆整值，`111/116*` 对应这些条件。
单一模型指跨多次推理调用使用同一配置模型，0 App Skills 指不使用应用专属 Skill。冻结版本、预算计数和审计局限以 METHOD 为准。

</details>

## 参与贡献与反馈

如果有帮助，欢迎[点击 Star](https://github.com/microsoft/FSQ)，或试用后[反馈体验](https://github.com/microsoft/FSQ/issues/new/choose)；两者均非试用前提。参与开发请参阅[贡献指南](CONTRIBUTING.md)。
反馈请附版本、平台、脱敏目标、预期与实际结果及少量诊断信息；分享前移除凭据、个人数据、私有网址、路径和设备标识。安全问题使用 [Security](SECURITY.md) 渠道。

> [!IMPORTANT]
> **Alpha 与隐私说明：** FSQ 是供评估和贡献的 Alpha 软件，1.0 前公开接口可能变化。证据保存在本地，可能包含私有应用数据，分享前须审查，不要提交证据或凭据。
> AI 操作会将必要的 Provider 输入发送至你配置的 Provider。详见[支持与稳定性](docs/support-and-stability.md)。

## 文档

[快速入门](docs/getting-started.zh-CN.md) · [CLI 参考](docs/cli-reference.md) · [Case 格式](docs/case-format.md) · [CI 证据](docs/ci-evidence.md) · [平台前置条件](docs/platform-prerequisites.md) · [支持与稳定性](docs/support-and-stability.md)

## 许可证

[MIT](LICENSE) — Copyright (c) Microsoft Corporation.
