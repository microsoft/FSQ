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
  <a href="https://fsq-lab.github.io/FSQ/">官网</a> ·
  <a href="#快速开始">快速开始</a> ·
  <a href="#基准测评">基准测评</a> ·
  <a href="README.md">English</a> ·
  <a href="docs/getting-started.zh-CN.md">指南</a> ·
  <a href="CONTRIBUTING.md">参与贡献</a>
</p>

## 看一次完整测试

https://github.com/user-attachments/assets/3acfecf4-bf48-4c76-8245-2eeef0dedb1f

[在 YouTube 观看](https://youtu.be/f1sobvVHNg0) · [英文字幕](docs/media/quick-test.en.srt) · [媒体来源与审查状态](docs/media/quick-test-demo-provenance.md)

视频展示 Android 上的一次真实 Quick Test；下方可先用 Web 试用。两者环境和执行过程不同，搜索结果与测试结果不作保证。

## 一次 AI 探索，CI 零 LLM 严格回放

- **`fsq case create`** 让 AI 按自然语言目标探索真实应用、验证结果，并产出可审查的 `.fsq.yaml` Case。
- **`fsq case test`** 在 CI 中以**零 LLM 调用**按步骤严格回放原样 Case，并保存离线可检查的证据。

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

可用仓库内置的另一份完整录制 TodoMVC 示例体验零 LLM 回放：

```bash
fsq case test examples/web/example-domain.fsq.yaml
```

## 基准测评

AndroidWorld **95.69%（111/116*，pass@1）** · **Single Model · Strict Budget · 0 App Skills**。

<p align="center"><a href="frontend/website/public/benchmarks/androidworld-leaderboard.png"><img src="frontend/website/public/benchmarks/androidworld-leaderboard.png" width="100%" alt="AndroidWorld Benchmark Leaderboard Comparison — 开源与源码公开代表项目对比，含人类参考基线"></a></p>

[完整中文报告](https://github.com/FSQ-lab/benchmarks/blob/main/androidworld/README.zh-CN.md) · [METHOD](https://github.com/FSQ-lab/benchmarks/blob/main/androidworld/METHOD.md) · [对比来源与公开范围](frontend/website/public/benchmarks/leaderboard.json) · [完整证据](https://github.com/FSQ-lab/benchmarks/releases/tag/androidworld-2026-11-19)

<details>
<summary>评测协议与对比口径说明（111/116*、Mode B、榜单说明）</summary>

本图是代表性开源与源码公开项目的公开成绩快照，含人类参考，依据 Google Research 2026 年 11 月归档榜单及后续报告；
**不是含闭源提交的完整总榜，也不是官方同协议排名**。各项目协议、步数预算及分数与代码 commit 的绑定程度不同，不能按行序宣称受控名次。
Phone Use 源码公开但许可证未核实；UI-Venus/UI-TARS 仅核实公开权重和推理代码，未核实完整受测 AndroidWorld Harness。
许可标签不认证完整评测栈，调用商业模型 API 也不决定 Agent 代码是否开源。**Minitap 的 94.0% 是 pass³，非 pass@1。**

FSQ 使用 **113 项原版任务 + 3 项披露的任务契约修正、mode B**，并非原版 stock-strict 成绩；图中 95.7% 为圆整值，`111/116*` 对应这些条件。
单一模型指跨多次推理调用使用同一配置模型，0 App Skills 指不使用应用专属 Skill。冻结版本、预算计数和审计局限以 METHOD 为准。

</details>

## 快速开始

**Coding Agent 与 FSQ UI 是平等的两个入口。**需要 Python 3.11+、已配置的受支持 Provider、明确选择的模型和 [Web / Android / Windows / macOS 平台前置条件](docs/platform-prerequisites.md)。
凭据请在本地 FSQ 设置中私下输入，不要发到 Coding Agent 聊天。无需注册项目或初始化平台，也不会自动执行 Strict Replay。

### Coding Agent

按[安装与 Skill 配置指南](docs/getting-started.zh-CN.md#coding-agent)安装 FSQ 和项目 Skill，重新加载 Coding Agent；升级后也需更新 Skill 并重载。
请它“用 `fsq case create` 在 Web 和我确认的浏览器中验证下方目标，本次不发布 Case”，并遵循已安装的 Skill。

### FSQ UI

```bash
uv tool install fsq-agent
fsq ui
```

推荐使用 `uv tool install fsq-agent`（升级使用 `uv tool upgrade fsq-agent`）；备选：`python -m pip install --upgrade fsq-agent`。

在 **Settings** 配置 Provider 并明确选择模型，返回 **Create / Run**，选择 Web 和可用浏览器，粘贴下方目标并开始测试。
通过 **Open report** 检查结果与证据；详见 [FSQ UI 指南](docs/getting-started.zh-CN.md#fsq-ui)。

### 试一次完整的用户旅程

将以下完整目标复制到任一入口，只浏览公开页面：

```text
使用已选择的浏览器打开 https://github.com/microsoft/FSQ，访问官网链接，验证目标页面同时显示 "Describe a goal." 和 "Test the real app."，并结合捕获的页面证据报告结果。只浏览公开页面。
```

运行后对照报告与页面证据；失败、无法确定或准备错误都不能当作检查通过。

## 从目标到证据

**描述旅程和检查点。**说明卡在真实目标输入截图周围添加解读，编辑说明不是产品 UI。

![任务说明卡：真实 Quick Test 输入与编辑添加的旅程说明](docs/media/quick-test-task.png)

**观察真实执行。**Android 浏览器画面与 FSQ 操作时间线对应，截图和界面状态保留过程。

![真实执行截图：FSQ 操作时间线与 Android 浏览器设备画面](docs/media/quick-test-execution.png)

**对照证据检查结果。**说明卡并列真实页面与同次 Run 报告，展示两句标题和执行、验证、证据状态；它是本次记录，不保证其他运行成功。

![结果说明卡：真实页面证据与同次 Run 的执行成功、验证成功和证据完整报告](docs/media/quick-test-result.png)

## 需要时再进阶

- **审查证据：**检查截图、界面状态、事件和报告，定位实际行为与预期的差异。
- **管理 Case：**通过 `fsq case create` 发布通过且有效的录制，或在浏览器结果页点击 **Save Case**。**Cases** 显示项目的 `fsq-tests/`；**Runs** 打开历史报告。
- **另行重放：**审查原样 Case 后，用 `fsq case test` 重放文件或目录。重放会再次操作目标，需先检查前置条件和副作用。Windows 重复测试可用[托管沙盒](docs/cli-reference.md#managed-windows-sandbox)。

## 一起完善 FSQ

如果有帮助，欢迎[点击 Star](https://github.com/microsoft/FSQ)，或试用后[反馈体验](https://github.com/microsoft/FSQ/issues/new/choose)；两者均非试用前提。
反馈请附版本、平台、脱敏目标、预期与实际结果及少量诊断信息；分享前移除凭据、个人数据、私有网址、路径和设备标识。安全问题使用 [Security](SECURITY.md) 渠道。

> [!IMPORTANT]
> FSQ 是供评估和贡献的 Alpha 软件，1.0 前公开接口可能变化。证据保存在本地，可能包含私有应用数据，分享前须审查，不要提交证据或凭据。
> AI 操作会将必要的 Provider 输入发送至你配置的 Provider。详见[支持与稳定性](docs/support-and-stability.md)。

## 文档

[CLI reference](docs/cli-reference.md) · [Case 格式](docs/case-format.md)

## 许可证

[MIT](LICENSE) — Copyright (c) Microsoft Corporation.
