# 快速开始

用自然语言描述目标，让 FSQ 操作真实应用并验证结果，然后检查执行证据。**Coding Agent** 与 **FSQ UI** 是平等的替代入口。FSQ 是 Alpha 软件，请先阅读[支持与稳定性](support-and-stability.md)。

## 前置条件

- Python 3.11+ 和[对应平台与目标的前置条件](platform-prerequisites.md)。
- 已配置受支持的 Provider（OpenAI、DeepSeek、Google Gemini、Kimi、GitHub Copilot 或 Azure OpenAI），并明确选择模型。
- 使用 Coding Agent 时，打开一个准确的项目根目录以安装 Skill。

无需注册项目或初始化平台。可选的 `fsq.yaml` 提供非敏感目标默认值。历史保存在 `~/.fsq/quick-test/`，重放始终是另一个显式操作。

## Coding Agent

在 Coding Agent 中打开项目，用以下提示完成一次性安装：

> FSQ 的官方项目地址是 https://github.com/microsoft/FSQ。先确定准确打开的项目根目录。批量披露 Python、fsq 和 Skill 是否存在的只读检查，列出工作目录、命令、目的和影响。提出一次批准请求，只涵盖安装或升级 fsq-agent，以及在本项目运行一次 fsq init --agent skill；请求前列出准确命令及其对 Python 环境和项目文件的影响。只执行获准操作，验证 fsq，并报告 Skill 安装路径。此次设置不初始化 Workspace、不配置 Provider、不运行测试。最后让我重新加载 Coding Agent 或启动新 session，然后停止。

重新加载或开启新 session，让客户端发现 `.agents/skills/fsq/`。升级包后需重新运行 `fsq init --agent skill` 并重载，以更新复制的 Skill。

然后说：“通过已安装的 Skill，用 `fsq case create` 在 Web 和我确认的浏览器中验证下方目标。这次仅验证，不发布 Case；只询问无法确定的决定。”附上下方完整目标。

Skill 批量披露只读检查，使用 `fsq doctor` 检查宿主环境，保留准确的设备、浏览器和应用选择。你的请求授权一次匹配的执行；操作系统和沙盒审批仍独立生效。

若 Provider 尚未配置，请自行在 `fsq ui` 的 **Settings** 或交互式配置中私下输入凭据并选择模型。不要把凭据放进聊天、命令参数、目标或 Case。配置完成后 Skill 检查安全状态；就绪不等于连接测试或执行通过。

仅验证时，Skill 以 `save_case: false` 提交一次 `case create`，读取实际 JSONL 进度与终态，并保留同一进程用于取消。执行结果未知时不重提。Skill 区分 FSQ 的整体验证结论和基于证据对逐项条件的解读。

## FSQ UI

```bash
uv tool install fsq-agent
fsq ui
```

推荐使用 `uv tool install fsq-agent`（升级使用 `uv tool upgrade fsq-agent`）；备选：`python -m pip install --upgrade fsq-agent`。

1. `fsq ui` 直接打开 **Create / Run**。
2. 在 **Settings** 配置 Provider 并明确选择模型。
3. 返回 **Create / Run**，选择 Web 和浏览器、粘贴下方目标并开始测试。明确的搜索目标不必先给出网址。
4. 点击 **Open report** 检查结果和证据，或点击 **New test** 返回。准备失败不会自动重提。

## 完整首次测试

Web 便于开始；[当前 v0.5.5 视频](https://microsoft.github.io/FSQ/media/v0.5.5-android-strict-replay-demo.mp4) 展示 Android 严格回放。两者设置和执行不同，搜索结果和测试结果可能变化。

```text
使用已选择的浏览器搜索 FSQ-lab/FSQ GitHub 仓库。打开该仓库，访问 About 区域中的官网链接，验证目标页面同时显示 “Describe a goal.” 和 “Test the real app.”，并结合捕获的页面证据报告结果。只浏览公开页面，不登录、不修改仓库内容、不提交表单。如果无法识别仓库或 About 官网链接，停止并报告阻碍。
```

## 检查结果，再选择进阶操作

先检查真实状态、页面证据、Run ID 和报告。准备失败可能没有 Run；缺失证据仍是未知。

需要可复用 Case 时，请求允许发布的 `fsq case create`，或在浏览器中对通过且录制有效的 Run 点击 **Save Case**；保存不会再次执行。**Cases** 显示当前项目的 `fsq-tests/` 并支持单条或批量回放。**Runs** 显示各平台的持久报告，包括原有 Quick Test 历史。

重放前先原样审查准确返回的 Case，再单独授权 `fsq case test`。Skill 使用 `fsq case format --check` 校验格式，披露 Case、目标和重复执行的副作用。探索通过不等于重放通过。

## 无需 Provider 的 Web 故障排查后备流程

这个内置 Strict Case 只用于明确选择的故障排查，不是主要体验，也不是用户
Goal 的前置步骤。只有在你有意检查一个不使用 Provider 的已配置 Web 目标时，
才让已安装的 Skill 使用 `assets/getting-started.web.fsq.yaml`。它会先检查
Doctor 和 canonical 格式，取得明确执行确认，最多执行一次，并且只使用准确
返回的 Run ID。它不会配置 Provider、启用 suggestion、重试或启动 Control Plane。

## 高级/历史 TodoMVC 示例

现有 [`examples/web/example-domain.fsq.yaml`](../examples/web/example-domain.fsq.yaml)
虽然保留历史文件名，实际是已记录的 TodoMVC 示例；它不再是推荐的首次运行。
完成上述设置后可这样运行：

```bash
mkdir -p cases/web
curl --fail --location --output cases/web/example-domain.fsq.yaml \
  https://raw.githubusercontent.com/microsoft/FSQ/main/examples/web/example-domain.fsq.yaml
fsq case test --platform web cases/web/example-domain.fsq.yaml
fsq runs list --platform web
```

这个 Case 会打开 TodoMVC、添加两个任务、完成其中一个、验证未完成任务筛选，然后关闭浏览器。证据保存在 `~/.fsq/quick-test/.fsq/runs/web/<run-id>/`。

## 配置 AI 探索

```bash
fsq providers configure github_copilot        # 浏览器 Device Flow 登录
fsq providers configure github_copilot --gh   # 复用本地 `gh auth login` 凭据
fsq providers status
```

也可以运行 `fsq providers configure openai` 连接 OpenAI 官方 API，运行 `fsq providers configure deepseek` 连接 DeepSeek 官方 Responses API，运行 `fsq providers configure kimi` 连接中国区或国际区 Kimi 官方 API，或运行 `fsq providers configure azure_openai` 连接 Azure 部署。配置保存在用户级 `~/.fsq` 下，由 CLI 和 Control Plane 共享。API Key Provider 会隐藏 Key 输入并提供可选模型；即使只有一个模型也需要显式选择。

浏览器配置流程：运行 `fsq ui`，打开 **Settings**。

1. 点击 **Add configuration** 或 **Change provider**，选择 **OpenAI**、**DeepSeek**、**Google Gemini** 或 **Kimi**。
2. 使用 Kimi 时先显式选择 **China** 或 **Global**。输入 API Key，点击 **Load models**，选择模型，再点击 **Save changes**。
3. 点击 **Test connection**，使用已保存配置发送最小请求。
4. 返回 **Create / Run**，选择平台与目标，显式开始探索。

OpenAI 固定使用 `https://api.openai.com/v1/` 和 Responses API，不支持自定义端点。模型列表仅展示 GPT 主版本 5 或更高的通用模型，排除 mini、nano、Codex、embedding、audio、realtime、image、search、transcription、TTS 等变体。空列表不能保存；修改 Key 后必须重新加载并选择模型。Azure 则需要资源端点、**deployment name（部署名，不一定是 OpenAI model id）** 和 API Key。

DeepSeek 固定使用 `https://api.deepseek.com/` 和 Responses API。模型列表接受 `deepseek-flash`、4.1 及以上的精确版本化 Flash ID，以及 4.0 及以上的精确版本化 Pro ID，不设置最高版本；其他模型族和额外后缀会被排除。发现过程不探测能力或图片支持；输入不兼容时正常失败，不自动重试、替换模型或回退 Provider。

Gemini 的 API Key 从 [Google AI Studio](https://aistudio.google.com/apikey) 获取。可使用上述页面流程，或运行 `fsq providers configure google_gemini`，在隐藏提示中输入 Key 后显式选模型。列表读完所有有界分页，只提供支持内容生成的稳定 Gemini 3 或更高版本通用 Flash/Pro；排除 Preview、Latest、Experimental、Lite、图像/音频/Embedding 等专用变体。分页不完整会报错，不会提供部分候选列表。固定 Developer API 使用原生 Interactions、`store=false` 和本地会话历史，不支持 Vertex AI、ADC/服务账号或自定义端点。

Gemini 元数据保存在 version 3 用户配置中，明文 Key 位于 `~/.fsq/auth/google-gemini.json`。预规划、主执行、最终验证、AI 视觉断言、Case 建议和连接测试均使用同一已保存 Provider。**Test connection** 只验证最小推理请求，不保证所有工具/Schema 或 Case 都可执行。显式启动 Explore 后按正常流程检查证据并保存 Case；Strict Replay 只在 Case 需要 AI 断言时使用 Gemini。

Kimi API Key 可在[中国区平台](https://platform.kimi.com/console/api-keys)或[国际区平台](https://platform.kimi.ai/console/api-keys)创建。中国区 Key 只发送到 `https://api.moonshot.cn/v1`，国际区 Key 只发送到 `https://api.moonshot.ai/v1`，两区不会自动重试。模型列表接受稳定的 `kimi-k3` 或更高版本，并排除 preview、beta、alpha、experimental、release candidate、latest 和日期快照；它不维护固定正向白名单。未来模型即使通过筛选也只提供尽力兼容，不代表能力保证。FSQ 只使用 Responses API，并把中立推理强度映射为 Kimi 的 `low`、`high`、`max`，不会回退到 Chat Completions、Messages、其他模型或其他区域。

图片能力不作为 Kimi 模型筛选条件。若所选模型拒绝图片、Schema、工具或 Responses 请求，FSQ 会返回普通安全模型/AI assertion 错误。动态执行可在后续轮次自行选择其他可用工具；已编写的静态 AI assertion 仍是带证据的失败步骤。Kimi 元数据保存在 version 3 用户配置中，明文 Key 位于 `~/.fsq/auth/kimi.json`。

保存只复核模型可见性，不发送推理请求；status/readiness 也不等于连接测试。API Key 以明文保存在本地，Settings 默认掩码显示，但受 loopback 限制的 Config API 会完整返回。只有一个活动 Provider，替换成功后清理其他 Provider 凭据；不从环境变量或其他 Provider 回退。

保存响应丢失时，页面会提示结果未知并重新读取配置。可以用 **Reload configuration** 重试恢复。关闭页面不等于取消服务端保存，读到当前配置也不能证明旧请求已经完成。FSQ 不会自动重提或回滚；恢复后应核对当前 Provider 和剩余草稿再继续。

## 探索与检查

```bash
fsq --output jsonl --non-interactive case create --platform web --target-id chrome --url https://example.com/ --goal "Verify the Example Domain heading is visible."
fsq case format "<exact-returned-case-path>" --check --json
# 仅在另行明确确认后：
fsq --output json --non-interactive case test --platform web "<exact-returned-case-path>"
fsq --output json --non-interactive runs show "<exact-returned-run-id>" --platform web
fsq --output json --non-interactive runs logs "<exact-returned-run-id>" --platform web --limit 50
```

只使用已提交操作准确返回的 Case 路径和持久化 Run ID；不要自行构造这些值，
也不要推断“最新”Run。静态检查是只读的，并且只有在上述另行确认后才原样
重放 Case。

## 分析确定性 Run

```bash
fsq case test --platform web --suggest cases/web/example-domain.fsq.yaml
```

Case 只执行一次。随后 AI 分析只消费源 Case、报告和已保存证据。建议和任何候选 Case 都只保留在对应 Run 内。

## 打开 Control Plane

```bash
fsq ui
```

安装后的前端默认在本地 `127.0.0.1:8879` 提供服务。

**Create / Run** 在目标和运行环境检查通过后开始探索。选择平台及设备或浏览器，再描述应用或搜索主题、操作和预期结果。浏览器可以把 Web 起始网址写在目标里；CLI 支持通过 `--url` 单独传入准确地址。

无网址的 Web 搜索复用现有空白页启动和 Agent 导航，不增加搜索引擎设置，也不沿用上一次测试的网站。Agent 按目标搜索并查看页面；用户提供的畸形或不支持的导航地址仍会报错，不会转成搜索来绕过校验。此类搜索必须有实际浏览器操作及可用的 HTTP(S) 页面观察证据，才能判定成功；仅凭模型回答或只启动空白浏览器不够。页面或链接证据仍需支持请求的结果，包括“所发现网址是官网”的判断。

每个 Run 冻结自己的目标；目标不可用或有歧义时不会换用其他目标，也不创建 Workspace。准备失败后请修改目标或修复环境，再显式提交。

**Save Case** 将通过且有效的录制保存到 `fsq-tests/`；**Replay Case** 显式重放原样 Case。**Cases** 支持单条和批量回放；**Runs** 查看持久报告、步骤证据及导出，无需选择 Workspace；**Settings** 管理活动 Provider。离开或刷新不会取消服务端任务，返回时可恢复查看；重启服务不会续跑。

## 下一步

- 阅读[平台前置条件](platform-prerequisites.md)。
- 学习 [Case 格式](case-format.md)。
- 查看 [CLI reference](cli-reference.md)。
- 实现级架构与行为契约请查阅根目录及各模块的 `SPEC.md` 文件。
