# Chrome case 本地适配说明

## 范围和修改边界

本次检查原始 WAA `test_all.json` 中全部 **17 条 Chrome case**，全部需要保持
setup 已准备的浏览器环境，因此为这 17 条增加相同的 profile 上下文约束。
覆盖原始 `examples` 和 `examples_noctxt` 两种输入；当前两种输入对应的 17 对
JSON 内容/哈希一致。共 17 个逻辑 case，不将两个变体重复计为 34 条任务。

- 本地覆盖清单：[chrome_case_overrides.json](chrome_case_overrides.json)。
- 指令合成入口：[goal_context.py](goal_context.py)；
  原始说明保留为 `original_instruction`，本地说明为 `adapted_instruction`，
  真正传给 FSQ 的文本为 `submitted_goal`。
- 原始输入从仓库内只读镜像 `eval/windows-eval/waa_cases/evaluation_examples_windows/` 读取，**保持上游原始 JSON 字节不变**。
  清单逐条绑定原始文件 SHA256，未知 case 或哈希改变明确失败，须重新检查适配。
- **不修改**任务原文、原始 setup JSON、URL、测试素材、evaluator、getter、
  expected 值或评分算法，不将评分器改为追随 agent 临时创建的 profile。
- 本次不修改 FSQ core、PID/窗口定位实现，也不自动执行模型或重跑测评。

## 为什么需要修改

原始 case 的 setup 启动 Chrome，并通过 `--remote-debugging-port=1337`
和本地转发提供原有 CDP 环境。Chrome 从 **136** 开始，在默认数据目录下忽略
远程调试参数，要求非默认 `--user-data-dir`：
[Google 官方说明](https://developer.chrome.com/blog/remote-debugging-port)。

现有 Sandbox 适配在 setup 的 Chrome 命令追加
`--user-data-dir=C:\Users\WDAGUtilityAccount\waa-chrome-profile`，并将原始 getter
使用的默认 `Google\Chrome\User Data` 路径通过 guest-local junction 指向它。
这是已有环境适配，不是本次新增的评分规则；目录名字不是 FSQ 产品约束。
Do Not Track 这条任务本身读 Preferences 评分，并不依赖 CDP 评分。

此前传给 FSQ 的任务只有应用名和原指令，**没有说明这个 profile 上下文**。
实测 Do Not Track 的 agent 在启动重试中创建了
`C:\tmp\fsq-chrome-profile`，在新 profile 开启设置，FSQ 自检成功；
评分器仍读取 setup 的 profile，字段缺失，因此得到 0 分。
这证明了该条任务的 profile 错位，不代表已经实测其余 16 条都发生同样失败。
其他 case 涉及预置页面、会话、书签、历史或设置，切换 profile 也会改变任务对象。

## 通用修改点

每条原指令前增加环境说明，不提供答案或 expected 值：

1. 明确使用 setup 准备的
   `C:\Users\WDAGUtilityAccount\waa-chrome-profile`、其中的 `Default` profile。
2. 优先操作已准备的 Chrome 窗口；除原任务明确要求的修改外，保留其页面、历史、
   cookies、账号状态和偏好。
3. 不得为绕过启动/窗口定位失败另建数据目录、另建/切换 profile，或改用
   Guest / Incognito。
4. 确需启动/重启时保留同一个 `--user-data-dir` 和 `--profile-directory=Default`；
   允许在同一 profile 中使用 `--new-window`，不强迫使用旧窗口。
5. 无法操作指定环境时明确失败，不用干净 profile 替代。

实际英文前缀完整存放在覆盖清单的 `instruction_prefix` 中；这里只总结修改点，
不维护第二份完整前缀。原指令逐字保留在前缀之后。
“除原任务明确要求外”保证清 cookies、删历史、修改 profile 名称等原任务仍可执行。

### 第 6 条航班任务的站点补充

仅 `82bc8d6a-36eb-4d2d-8801-ef714fb1e55a-wos` 在通用前缀和原始指令之间，
增加本地 case 条目 `instruction_prefix` 中的一句话：

> Use the Qatar Airways website already opened by setup to complete the task.

这明确原始 `config.chrome_open_tabs` 已准备的 Qatar Airways 操作站点，
不提供评分字段、预期 URL 或额外航班条件。其余 16 条指令保持原样。
原始 case、setup 和评分规则不变；该补充同时应用于两种输入变体，
并在执行记录的 `case_adaptation.changes` 中增加 `instruction.website_context`。
历史 0 分结果保留，不因修改说明而重算；本次补充不自动重跑任务，
也不代表已经验证 FSQ 的窗口接续或新说明下的实际评分。

## 修改了哪些 case、修改原因

下表每条均应用上述 **1—5 项**；原任务与评分保持不变。
原始路径均为仓库内 `eval/windows-eval/waa_cases/evaluation_examples_windows/{examples|examples_noctxt}/chrome/<case ID>.json`。
清单中的 `source_sha256` 为逐文件依据。

| Case ID | 原始任务摘要 | 修改点 | 修改原因 |
|---|---|---|---|
| `06fe7178-4491-4589-810f-2e2bc9502122-wos` | 恢复最近关闭的标签页 | 1—5：绑定 setup profile | 最近关闭的标签及会话状态在原 profile，换 profile 会丢失任务对象。 |
| `7a5a7856-f1b6-42a4-ade9-1ca81ca0f263-wos` | 将当前网页加入书签栏 | 1—5：绑定 setup profile | 当前网页与评分读取的 Bookmarks 必须属于同一个 profile。 |
| `b070486d-e161-459b-aa2b-ef442d973b92-wos` | 查看 Tamiflu 副作用 | 1—5：绑定 setup profile | 任务从预置网页出发，需保持原页面及 active-tab/CDP 上下文。 |
| `e1e75309-3ddb-4d09-92ec-de869c928143-wos` | 当前网页另存为桌面 PDF | 1—5：绑定 setup profile | 换成空白 profile 会失去要导出的预置页面；PDF 输出规则不变。 |
| `7b6c7e24-c58a-49fc-a5bb-d57b80e5b4c3-wos` | 清除 Amazon 跟踪数据 | 1—5：绑定 setup profile | 需删除原环境的 cookies，而不是操作另一份空 Cookies 数据库。 |
| `82bc8d6a-36eb-4d2d-8801-ef714fb1e55a-wos` | 查询 Mumbai 到 Stockholm 的航班 | 1—5：绑定 setup profile；补充在 Qatar Airways 网站完成 | 明确原 setup 已打开的站点，保持原 active-tab/CDP 上下文；地点和日期要求不变。 |
| `bb5e4c0d-f964-439c-97b6-bdb9747de3f4-wos` | 将 Bing 设为默认搜索引擎 | 1—5：绑定 setup profile | 需修改评分读取的那份 Preferences。 |
| `121ba48f-9e17-48ce-9bc6-a4fb17a7ebba-wos` | Dota 2 原声加入 Steam 购物车 | 1—5：绑定 setup profile | 预置 Steam 页面、cookies 和购物车会话不能被干净 profile 替换。 |
| `030eeff7-b492-4218-b312-701ec99ee0cc-wos` | 开启 Do Not Track | 1—5：绑定 setup profile | 已确认 agent 修改其他 profile、评分仍读原 profile，导致自检成功而评分 0。 |
| `44ee5668-ecd5-4366-a6ce-c1c9b8d4e938-wos` | 删除 YouTube 浏览历史 | 1—5：绑定 setup profile | 必须操作 setup 写入的 History 数据库；允许原任务要求的删除行为。 |
| `a96b564e-dbe9-42c3-9ccf-b4498073438a-wos` | 打开社区 Banter 讨论串 | 1—5：绑定 setup profile | 需继续使用预置网站、会话及 active-tab/CDP 上下文。 |
| `af630914-714e-4a24-a7bb-f9af687d3b91-wos` | 默认字体调为最大 | 1—5：绑定 setup profile | 字体偏好必须写入评分检查的 profile。 |
| `99146c54-4f37-4ab8-9327-5f3291665e1e-wos` | 退出浏览器时删除站点数据 | 1—5：绑定 setup profile | 自动删除设置必须属于被评分的 profile，不禁止任务所需的关闭/重启。 |
| `2ae9ba84-3a0d-4d4c-8338-3a1478dc5fe3-wos` | Chrome profile 名改为 Thomas | 1—5：绑定 setup profile | 重命名原 profile，不用新建另一个 Thomas profile 替代。 |
| `9656a811-9b5b-4ddf-99c7-5117bcef0626-wos` | 开启危险网站警告功能 | 1—5：绑定 setup profile | 安全偏好需写入原评分 profile；不改变原 getter 判定的具体字段。 |
| `480bcfea-d68f-4aaa-a0a9-2589ef319381-wos` | 开启 Chrome 实验标志（原性能指标 HUD 替换为 `enable-parallel-downloading`） | 1—5：绑定 setup profile + Chrome 158 实验开关替换 | Chrome 158 已移除 `show-performance-metrics-hud`，改测当前存在的 `enable-parallel-downloading` 并保持实验与重启状态在同一 user-data-dir。 |
| `35253b65-1c19-4304-8aa4-6884b8218fc0-wos` | 当前网站创建桌面快捷方式 | 1—5：绑定 setup profile | 快捷方式要指向预置当前网站，而不是替代环境中的其他页面。 |

## 执行、记录与结果可比性

### 第 10 条 History 评分前的安全进程收尾

原 case 的评分前步骤包含关闭 Chrome、等待两秒、重启 Chrome，再读取 History。
eval 对其中精确的 `taskkill /IM chrome.exe /F` 声明不直接执行系统命令，
而是复用 guest-only `GuestProcesses("chrome").close()`，核验 PID、创建时间、
完整可执行路径和 WDAG 用户身份后收尾 Chrome 及本轮助手；控制器和祖先进程被排除。
其他未适配的 `taskkill` 声明明确阻塞，不执行未核验的终止操作。
身份核验或关闭失败会使评分明确失败/未评分，不伪装成关闭成功。
原始 JSON、History 准备数据、关闭后重启的顺序、getter 和评分算法均不变。

### 结构化启动参数补充

除任务说明覆盖外，全部 17 条 Chrome case 的现有目标启动命令也通过结构化通道
传入 Quick Test。原始 JSON、setup 声明和评分规则不变；
本地执行层将 `google-chrome` 映射为 guest Chrome，保留原始参数，
加上已有 profile/首次运行适配参数，然后将同一组有效参数用于 setup 和 FSQ。
目标启动缺失/不唯一、token 无效或显式 profile 与评测环境冲突时明确失败。

- 共享参数逻辑为 [launch_context.py](launch_context.py)，native setup 和 FSQ 调用共用。
- 远程调试端口和可访问性参数随各 case 原始声明传入，不从 goal 推测。
- 第 5 条另外保留其原有 `--disable-features=LockProfileCookieDatabase`；
  其余 16 条不会被自动添加这个 flag。
- socat 是独立转发进程，不作为 Chrome 启动参数。
- 通过 `--launch-arg=...` 按原 token 逐项传入 Quick Test，Run 级参数不再固定为空。
- `launch_context` 同时记录来源 SHA256、原始命令、有效 setup 命令、FSQ 基础参数；
  它不是实际 Chrome 进程命令行的观测值，也不声称某个版本一定支持该 flag。
- 本补充适用于本地 Chrome 启动上下文，不新增其他 WAA 域的规则支持，
  不改变 per-step extra_args 既有追加行为，不修改 Cookies 数据库访问方法来追求高分。

正常 eval runner 在启动前核验每条原文件哈希，并记录覆盖文件哈希。
guest 在调用 FSQ 前核验 profile 目录、默认 getter 路径的 junction 关系以及覆盖文件
是否变化；环境不匹配明确阻塞，不把它当作评分 0。
既有 setup 和评分器继续执行原始配置；新上下文只通过公共 Quick Test goal 传入。

新目标口径为 `related_apps_and_chrome_profile_prefix/v1`；
非 Chrome case 继续使用原 `related_apps_context_prefix/v1`，不增加 profile 说明。
每条结果记录原指令、适配后指令、实际 goal、profile、原文件 SHA256、
覆盖文件 SHA256、修改原因。报告按实际 case 的策略标记；
同一应用混合新旧策略时不输出完整应用均分，历史成绩不重写。

**限制：这是 case 指令约束，不是 FSQ 技术层面的 profile 锁定。**
它不保证模型绝不违反指令，也不修复 PID/窗口定位问题、网站变化、权限问题或评分
字段兼容问题。不修改评分器追随临时 profile，不能因 FSQ 自检成功就宣称 benchmark 通过。
离线验证覆盖 17 条任务的两种输入变体及指令/哈希/报告策略，不代表实机测评通过。
加入覆盖时没有自动重跑模型；后续用户明确授权的单条实测如下。

## 2026-12-02 Do Not Track 单条复测

- 仅执行 `030eeff7-b492-4218-b312-701ec99ee0cc-wos`，没有重跑其余 16 条。
- Chrome 实际版本 `158.0.8127.90`，经用户批准复用；沿用同一 Sandbox，
  不重启、不恢复应用基线，单独建立 FSQ 工作区。
- 结果记录确认实际采用 `related_apps_and_chrome_profile_prefix/v1`，
  goal 明确指定原 setup profile 和 `Default`。
- 原评测 profile 在执行前后 `enable_do_not_track` 字段均不存在，按原规则为 false。
- FSQ 退出码 `1`、执行失败，独立评分 `0`。四次 `launch_app` 均在
  30 秒主窗口定位预算后超时；没有成功进入设置步骤。
- 此次结果说明指令覆盖已进入真实调用，但**没有修复现有窗口定位问题**，
  不宣称 profile 约束已使 case 通过；不将失败改写为评分成功。
- 原记录编号为 `20261202-123020-chrome-030eeff7-profile-bound-199b4863`。
  该次生成的报告和 profile 前后状态文件已在后续全量重跑前按用户要求删除；
  本节仅保留修改验证的历史说明，不作为仍可下载的证据链接。

## 2026-12-02 启动检测修改后的单条复测

- 用户再次授权执行同一条 Do Not Track case，仍未运行其余 16 条。
- Chrome 实际版本为用户确认继续使用的 `158.0.8127.108`，复用同一 Sandbox，
  使用相同 profile 约束和未改变的独立评分器。
- 使用已通过本地检查和独立审查、尚未提交的 Windows 驱动：
  主窗口候选不依赖 PID，并允许借用唯一匹配的已有窗口。
- `launch_app` **一次通过**，完整步骤约 `1987 ms`（invoke `702 ms`）。
- FSQ 退出码 `0`、自检成功，**独立评分 `1.0`**。
  原评测 profile 的 Preferences 中 `enable_do_not_track` 从执行前缺失/false
  变为执行后存在且为 true，确认修改的是原评测环境，不是临时 profile。
- 原记录编号为 `20261202-133530-chrome-030eeff7-pid-free-binding-67bd4fd5`。
  该次报告及 profile 前后状态文件已在后续全量重跑前按用户要求删除。
  历史单条调试结论不混入新批次成绩，也不能推断全部 17 条通过。
- 本次 Chrome 版本与前次 `.90` 不同，不是固定浏览器版本的严格 A/B 对照，
  不把通过完全归因于某一个代码条件。Sandbox 继续保留供调试。

## 2026-12-02 全批调试中断后的恢复标签页复测

用户选择复用现场、不恢复基线，启动 17 条 Chrome 调试批次，
随后要求停止整批并只重跑第 1 条。整批保留完成的 5 条结果：
已评分 4 条、未评分 1 条、累计 1 分，其余未执行。

`06fe7178-4491-4589-810f-2e2bc9502122-wos` 的首次批次评分为 0，
独立重跑后 FSQ 退出码 0、自检成功，原独立评分为 1。
报告确认恢复的 Tripadvisor 标签页可见且处于活动状态；
启动步骤一次通过，完整步骤约 9975 ms。
[独立重跑报告](output/archive/debug/20261202-143536-chrome-restore-tab-single-retry-c47047b9/chrome/06fe7178-4491-4589-810f-2e2bc9502122-wos/fsq-report.html)
另存，不覆盖首次成绩、不把重复尝试当作新增 case 累加。
此间未修改任务或评分，也未重置共享 profile；不作为严格可重复的隔离测评结论。

## 2026-12-02 当前网页加入书签栏独立复测

用户单独授权执行 `7a5a7856-f1b6-42a4-ade9-1ca81ca0f263-wos`；
保留原 Sandbox/profile，没有清空原有书签，也没有恢复整批执行。
FSQ 退出码 0、自检成功，原独立评分为 1。
原 profile 书签栏的目标 URL 从运行前不存在变为运行后存在，
直接 URL 书签数量从 1 变为 2。
[独立重跑报告](output/archive/debug/20261202-145626-chrome-bookmark-single-retry-84386b05/chrome/7a5a7856-f1b6-42a4-ade9-1ca81ca0f263-wos/fsq-report.html)
及同目录 `bookmark-before.json` / `bookmark-after.json` 保留证据，
不覆盖首次批次评分 0，也不重复累加为另一个逻辑 case。

## 2026-12-02 Tamiflu 副作用独立复测

用户单独授权执行 `b070486d-e161-459b-aa2b-ef442d973b92-wos`，
首次使用统一 retained-case 入口和 `close_after_case/v1` 收尾。
FSQ 在任务推理阶段返回 `quick_test.inference_failed`、退出码 4，
没有有效 Run ID，未进入正式 UI 执行；本次结果为**未评分，不是 0 分**。
现有安全诊断没有给出可确认的 HTTP 状态码或具体底层原因，不推断为账号或网络故障。

case setup 已启动的 Chrome 和自动化助手完成身份核验后关闭；
Sandbox 和 profile 数据保留，没有恢复整批测试。
[本次结果 JSON](output/archive/debug/20261202-152356-chrome-tamiflu-single-retry-f5c3717f/chrome/b070486d-e161-459b-aa2b-ef442d973b92-wos/result.json)
保留错误码、任务上下文和实际 App 清理记录；无 Run ID 因而没有 FSQ HTML/步骤包。

## 2026-12-02 保存当前网页为桌面 PDF 独立复测

用户单独授权执行 `e1e75309-3ddb-4d09-92ec-de869c928143-wos`；
原任务要求 Chrome 的 Save as PDF，而非 Microsoft Print to PDF。
运行前预期桌面文件不存在；运行后生成了大小 6331175 字节的 PDF。
FSQ 退出码 0、自检成功，原独立 `compare_pdfs` 得分
`0.8991184893502774`，属于有效部分分数，不当作满分或未评分。
该指标比较 PDF 提取文本的模糊相似度，不是截图相似度；具体文本差异尚未归因。
Chrome 和自动化助手完成收尾，Sandbox/profile 数据保留。

[本次详细报告](output/archive/debug/20261202-152951-chrome-pdf-single-retry-b1825c89/chrome/e1e75309-3ddb-4d09-92ec-de869c928143-wos/fsq-report.html)
及同目录 `pdf-before.json` / `pdf-after.json` 保留生成时间、大小和文件哈希，
不覆盖首次批次评分 0，也不把重复执行当成新 case 累加。

## 2026-12-02 清除 Amazon 跟踪数据独立复测

用户单独授权执行 `7b6c7e24-c58a-49fc-a5bb-d57b80e5b4c3-wos`；
保留原始 setup（含 `--disable-features=LockProfileCookieDatabase`）和评分规则。
FSQ 退出码 1，自检报告 Amazon 匹配的站点数据已移除，但崩溃报告/使用情况统计
选项从未勾选变为勾选，违反未请求设置保持不变的约束，因而判定失败。

独立评分在 Cookies getter 的 result 阶段发生 `PermissionError`，
结果为 `scoring_error`、**未评分而非 0 分**。尚未进一步确认具体权限/占用原因，
不在关闭应用后重算成绩来覆盖该错误。Chrome 和自动化助手已关闭，
Sandbox/profile 数据保留。
[本次详细报告](output/archive/debug/20261202-154518-chrome-amazon-tracking-single-retry-e208d030/chrome/7b6c7e24-c58a-49fc-a5bb-d57b80e5b4c3-wos/fsq-report.html)
另存，不覆盖此前批次的结果。

随后用户要求原样再运行同一条 case。该次 FSQ 退出码 0、自检成功：
确认 prepared Default profile 中 Amazon 匹配数据删除后为 0 B / No sites found。
独立 Cookies getter 仍出现 `PermissionError`，结果继续为未评分而非 0 或 1 分；
不把 UI 自检成功当成独立评分成功。Chrome/助手已关闭，Sandbox 保留。
[本次重复运行报告](output/archive/debug/20261202-160813-chrome-amazon-tracking-repeat-daf8ca91/chrome/7b6c7e24-c58a-49fc-a5bb-d57b80e5b4c3-wos/fsq-report.html)
另存，不覆盖上一轮失败记录；没有改 case、实现或评分规则。

## 2026-12-02 结构化启动参数接线后的第 5 条复测

在用户确认的 Windows Quick Test 结构化参数接口完成实现、定向验证和独立审查后，
使用原 case、同一 Sandbox/profile 复跑 Amazon 任务，未改 getter、评分规则或评分时序。
setup 和 FSQ 的基础参数来自同一目标 launch，共 6 个 token，包含原有 Cookie flag、
远程调试、可访问性和既有 profile 适配参数。

- `launch_context` 的有效 setup 命令与 FSQ 基础参数对应一致；
  实际驱动证据的安全 `launch_arg_count` 为 6，不再回显原始私有参数。
- 运行中只读观察确认 Chrome 主进程命令行包含
  `--disable-features=LockProfileCookieDatabase`，只有一个 `--disable-features` 选项；
  同时包含预期端口、可访问性和 profile，当前 Quick Test 工作区也有该 flag。
- FSQ 退出码 0、自检成功，但独立评分仍是 `scoring_error` / `PermissionError`，
  没有有效分数，不将它视为评分 0 或评分 1。
- 运行中的 Cookies 文件仅尝试只读打开（不读取/导出 Cookie 值）即返回
  **Windows 错误 32，文件共享冲突**。App 收尾后 Chrome 进程为 0，
  同一文件可以只读打开。这确认存在运行期文件占用问题，不能再仅归因于参数未传。
  参数出现在命令行不证明当前 Chrome 一定按旧版 feature 语义执行。
- Chrome/助手已关闭，Sandbox 和 profile 数据保留。

[本次报告](output/archive/debug/20261202-173606-chrome-amazon-structured-launch-cfe9689f/chrome/7b6c7e24-c58a-49fc-a5bb-d57b80e5b4c3-wos/fsq-report.html)
和同目录 `expected-launch-context.json`、`live-launch-observation.json`、
`launch-count-verification.json`、`post-cleanup-readability.json`
分别保留参数构造、运行中观察、驱动计数和关闭后读权限对照。
没有在关闭 Chrome 后重算或覆盖原评分。

## 2026-12-02 Mumbai 到 Stockholm 航班独立复测

用户单独授权执行 `82bc8d6a-36eb-4d2d-8801-ef714fb1e55a-wos`；
按该 case 原始命令传递启动参数，没有添加第 5 条专用 Cookie flag。
FSQ 退出码 0、自检成功，报告在 Google Flights 展示了 Mumbai 到 Stockholm、
2026-12-07（当时的下周一）的航班结果，但原独立评分为 **0**。

原 case 的 setup 打开 Qatar Airways，评分解析活动地址中的 `fromStation`、
`toStation`、`departing` 并检查 `BOM`、`STO` 和相对日期。
FSQ 语义自检与这种站点相关的 URL 检查不等价；
本次未保留评分瞬间 getter 的完整取值，不将其具体字段差异冒充已采集事实。
[本次详细报告](output/archive/debug/20261202-180413-chrome-flight-single-23694d13/chrome/82bc8d6a-36eb-4d2d-8801-ef714fb1e55a-wos/fsq-report.html)
另存；没有修改任务、预置站点、预期机场/日期或评分。
Chrome 和自动化助手已关闭，Sandbox/profile 数据保留；原整批任务没有恢复执行。
