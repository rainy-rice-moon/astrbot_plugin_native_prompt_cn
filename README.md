<div align="center">

# AstrBot 原生提示词定制

**`astrbot_plugin_native_prompt_cn`** · 在原生组装点可视化定制 AstrBot 提示词，支持逐块开关、原文对照与自定义编辑，默认直译中文

[![Version](https://img.shields.io/badge/Version-v1.0.1-5B8FF9?style=flat-square)](https://github.com/rainy-rice-moon/astrbot_plugin_native_prompt_cn)
[![AstrBot](https://img.shields.io/badge/AstrBot-4.29.4%20%7C%204.30.3%20--%204.30.5-7C5CFC?style=flat-square)](#工作原理与兼容性)
[![Python](https://img.shields.io/badge/Python-3.12%20%7C%203.13%2B-2E8B57?style=flat-square)](#python-版本兼容说明)

[WebUI 工作台](#webui-原生提示词工作台) · [安装与配置](#安装与配置) · [工作原理](#工作原理与兼容性) · [文案清单](#可定制文案清单) · [开发与自检](#开发与自检)

</div>

> [!TIP]
> ### ✨ 友情推荐 · 欢迎使用千代的 NovelAI 小站
> 站点地址：**[https://api.chiyotobi.party](https://api.chiyotobi.party)**

---

本插件已完整审阅并适配 **AstrBot 4.29.4、4.30.3、4.30.4 与 4.30.5**（其中 4.30.x 覆盖 **32 个原生组装函数、59 个 AST 组装位点、53 项原生提示词**）。它在原生函数组装提示词时精准替换文案，不对最终消息做字符串查找替换；每块均可独立开关、查看 AstrBot 英文原文、使用内置直译中文或编写自定义文案，停用或卸载时完整恢复原生实现。

## WebUI 原生提示词工作台

v1.0.0 内置了原生 AstrBot 插件页面 **`原生提示词工作台`**（位于 AstrBot 管理后台 → 插件管理 → 本插件的页面入口），开箱即用，无需额外开放端口：

- **三级实时开关**：支持**全局总开关 → 分组开关 → 单块独立开关**，关闭单块时仅该块保留 AstrBot 原文，且**不删除**已填写的自定义文案；所有改动保存后**实时生效**并持久化到插件配置文件，无需重载插件。
- **原文与默认中文对照**：每一块都直接展示 **AstrBot 英文原文**（运行中优先从已挂载 AST / 模块实时提取，同时附带已审阅基线原文）以及**内置直译中文参考**，支持左右对比 / 上下分栏切换。
- **可视化编辑与防错校验**：
  - 高亮显示必选占位符（如 `{workspace}`、`{cron_job}`）与自动保护的 XML 标签（如 `<safety_instructions>`、`<system_reminder>`），点击占位符标签即可插入到光标处；
  - 支持一键「载入默认中文」或「载入原文」到编辑器中微调，`Ctrl+S` 快捷保存；
  - 前后端双重校验占位符与标签结构，并内置**实际生效输出预览**（带示例变量渲染，所见即所得）。
- **挂载诊断与导入导出**：顶部状态栏一键打开诊断弹窗，查看 AstrBot 版本、指纹基线、32 个组装函数挂载结果及跳过原因；支持 JSON 整包导出与原子校验导入，方便备份或分享提示词方案。
- **主题与权限**：自动同步 AstrBot 后台浅色/深色主题（也可手动切换）；接口仅允许已登录 AstrBot 后台会话访问，拒绝 OpenAPI 插件作用域密钥，并可通过 `web_allow_write` 设为只读模式。

## 安装与配置

在 AstrBot WebUI 安装插件 ZIP 包或通过仓库地址安装。启用后在日志中可查看已挂载的组装函数与文案数量，随后即可在插件页面打开 **「原生提示词工作台」** 进行可视化操作。建议先停用旧版「出厂提示词覆盖」类插件，避免冲突。

### 配置层级与生效规则

插件同时支持 **WebUI 工作台** 与 **AstrBot 原生插件配置页**（两者读写同一份插件配置）：

| 层级 / 填写方式 | 实际效果 |
| :--- | :--- |
| 总开关 `enabled = false` | 保留全部 AstrBot 原文。 |
| 分组开关 `<group>.enabled = false` | 保留该组全部 AstrBot 原文，不删除组内单块开关与自定义文案。 |
| 单块开关 `<group>.<key>_enabled = false` | 仅该块保留 AstrBot 原文，不影响同组其他块，不删除已写自定义文案。 |
| 自定义文案留空或仅空白 | 使用匹配版本的**内置直译中文**。 |
| 自定义文案填写内容 | 校验占位符与结构后生效；具备外层 XML 包装标签的块可只写正文，插件自动补全所需包装。 |
| 兼容旧版 `@original` | 仍兼容识别为保留原文；在 WebUI 中可直接通过单块开关控制。 |

### 从 v0.2.0 / v0.3.0 升级

- **v0.3.0 → v1.0.0**：原有分组配置无缝继承，新增单块开关 `<key>_enabled` 默认为 `true`，原有分组自定义文案全部保留；此前写入的 `@original` 继续生效，在 WebUI 打开对应单块开关时会自动清理旧哨兵值。
- **v0.2.0 → v1.0.0**：旧版 28 个顶层平铺键保留为隐藏兼容项，分组字段留空时仍回读自定义旧值（若与 v0.2.0 的 4.29.4 默认文案完全一致，在 4.30+ 下视为未修改而采用新版内置中文）。

## 工作原理与兼容性

插件内置 **AstrBot 4.29.4、4.30.3、4.30.4、4.30.5** 四套精确审阅的 AST 指纹基线：

1. **精确匹配**：运行中的 AstrBot 版本命中已审阅列表时，严格按对应版本基线校验每个组装函数的 AST 结构指纹与运行时代码对象。
2. **未来补丁版兼容**：遇到尚未收录的同系列补丁版本（例如 `4.30.6`），按运行时模块布局自动选择最新基线（`astr_agent_runtime` → `4.30.5`，`astr_main_agent` → `4.29.4`），并在 4.30.x 已审阅变体间做严格哈希匹配；未变化的函数照常挂载，变更的函数单独跳过并在日志与 WebUI 诊断面板中明示原因，绝不盲目替换。
3. **无残留卸载**：停用或卸载时按逆序恢复原生函数 `__code__`，为挂起协程保留原文回退，并自动清理本插件注册的 Web API 路由。

| AstrBot 版本 | 适配基线 | 覆盖范围 |
| :--- | :--- | :--- |
| **4.29.4** | `4.29.4` | 12 个组装函数 · 32 个 AST 位点 · 28 项文案（含旧版 `persona_heading`、`tools_full`） |
| **4.30.3** | `4.30.3` | 32 个组装函数 · 59 个 AST 位点 · 53 项文案（含 4.30 全新运行期、循环与媒体提醒） |
| **4.30.4** | `4.30.4` | 32 个组装函数 · 59 个 AST 位点 · 53 项文案（适配 4.30.4 的 runner 与 compressor 变更） |
| **4.30.5** | `4.30.5` | 32 个组装函数 · 59 个 AST 位点 · 53 项文案（适配 4.30.5 的 `_execute_background`、runner 与 compressor 变更） |

### 覆盖边界

- 仅在 AstrBot 本身会生成对应文案时替换，不更改工具定义、执行权限、消息角色或触发条件。
- 不改写用户自定义人设正文、工作区 `EXTRA_PROMPT.md` 正文、其他插件注入内容、用户自定义压缩提示词（`llm_compress_instruction`）及历史聊天记录。
- 子智能体结果投递仅替换说明语，不改动 `[subagent-result:...]` 回执标识与 JSON 结构；定时与后台唤醒自动转义 JSON 载荷中的 XML 界定符。

## 可定制文案清单

共分为 **8 个分组、55 项提示词块**（其中 4.30.x 生效 53 项，4.29.4 生效 28 项）。`—` 表示不需要占位符。

| 分组 | 配置键 | 说明 | 必选占位符 | 适用版本 |
| :--- | :--- | :--- | :--- | :--- |
| **对话与安全** `dialogue` | `safety` | 安全模式系统规则 | — | 全版本 |
| | `persona_heading` | 人设说明标题 | — | 仅 4.29.4 |
| | `live` | 实时对话风格提示 | — | 全版本 |
| | `web_citation` | 网页搜索引用标注规则 | — | 全版本 |
| **工具与工作区** `tools_workspace` | `tools_full` | 工具调用 · 完整模式 | — | 仅 4.29.4 |
| | `tools_progressive` | 工具调用 · 渐进模式（`skills_like`） | — | 全版本 |
| | `workspace` | 当前工作区路径说明 | `{workspace}` | 全版本 |
| | `workspace_extra_header` | 工作区附加提示词标题 | — | 全版本 |
| | `workspace_extra_source` | 工作区附加提示词来源包装 | `{path}`、`{text}` | 全版本 |
| **沙盒与本地执行** `execution` | `sandbox` | 沙盒环境总述 | — | 全版本 |
| | `local` | 本地执行环境与受管理会话说明 | `{os}`、`{shell}` | 全版本 |
| | `shell_posix` | 本地 Shell 提示 · 类 Unix | — | 全版本 |
| | `shell_pwsh` | 本地 Shell 提示 · PowerShell 7 | — | 全版本 |
| | `shell_win` | 本地 Shell 提示 · Windows PowerShell 5.1 | — | 全版本 |
| | `local_network` | 本地网络访问限制策略 | — | 全版本 |
| | `local_windows_appcontainer` | Windows AppContainer 受限执行说明 | — | 4.30+ |
| | `neo_path` | Shipyard Neo 文件路径规则 | — | 全版本 |
| | `neo_skills` | Shipyard Neo 技能生命周期流程 | — | 全版本 |
| | `cua` | CUA 桌面控制操作指南 | — | 全版本 |
| **技能系统** `skill_system` | `skills` | 技能目录与使用规则 | `{skills}`、`{example_command}` | 全版本 |
| | `skill_row` | 单条技能清单格式 | `{name}`、`{description}`、`{path}` | 全版本 |
| | `skill_no_desc` | 技能缺省描述文本 | — | 全版本 |
| | `skill_read_more` | 技能详情阅读提示 | — | 全版本 |
| | `skills_no_runtime` | 未开启计算机使用时的提示 | — | 全版本 |
| **ChatUI** `chatui` | `chatui_persona` | ChatUI 内置默认人设 | — | 全版本 |
| | `chatui_genui` | ChatUI HTML 预览规范 | — | 全版本 |
| | `chatui_title` | ChatUI 会话标题系统提示 | — | 全版本 |
| | `chatui_title_query` | ChatUI 标题生成的用户输入包装 | `{user_prompt}` | 4.30+ |
| **主动唤醒与子智能体** `automation` | `cron` | 定时任务唤醒 | 4.29.4：—；4.30+：`{cron_job}` | 全版本 |
| | `background` | 后台任务完成唤醒 | `{background_task_result}` | 全版本 |
| | `subagent` | 主智能体任务委派说明与目录包装 | `{agent_configs}` | 4.30+ |
| | `subagent_result_prompt` | 子智能体结果投递引导语 | — | 4.30+ |
| **智能体循环与压缩** `agent_loop` | `steer_reminder` | 对话途中插话（steer）引导提醒 | — | 4.30+ |
| | `skills_like_requery` | 渐进式工具二阶段调用提示 | `{tool_names}` | 4.30+ |
| | `skills_like_requery_repair` | 渐进式工具二阶段修复重试提示 | — | 4.30+ |
| | `max_steps_reached` | 步数预算耗尽强制总结提示 | — | 4.30+ |
| | `step_budget_notice` | 步数预算预警模板（80% / 90% / 95%） | `{percent}`、`{used_steps}`、`{max_steps}`、`{remaining}`、`{guidance}` | 4.30+ |
| | `step_budget_80` | 步数预算 80% 建议 | — | 4.30+ |
| | `step_budget_90` | 步数预算 90% 建议 | — | 4.30+ |
| | `step_budget_95` | 步数预算 95% 建议 | — | 4.30+ |
| | `repeated_tool_l1` | 连续重复调用同一工具提醒（轻度） | `{tool_name}`、`{streak}` | 4.30+ |
| | `repeated_tool_l2` | 连续重复调用同一工具提醒（中度） | `{tool_name}`、`{streak}` | 4.30+ |
| | `repeated_tool_l3` | 连续重复调用同一工具提醒（强烈） | `{tool_name}`、`{streak}` | 4.30+ |
| | `tool_overflow_notice` | 工具输出超长截断落盘提醒 | `{overflow_path}`、`{read_tool_hint}` | 4.30+ |
| | `compress_default_instruction` | 上下文总结压缩内置默认指令 | — | 4.30+ |
| | `compress_task_continuation` | 上下文总结压缩续接提示 | — | 4.30+ |
| | `compress_request` | 上下文总结压缩请求包装 | `{instruction}`、`{continuation}` | 4.30+ |
| **每轮上下文与媒体提醒** `turn_context` | `reminder_user` | 发送者 ID 与昵称提醒 | `{user_id}`、`{user_nickname}` | 4.30+ |
| | `reminder_group` | 群名称提醒 | `{group_name}` | 4.30+ |
| | `reminder_datetime` | 当前日期时间与星期提醒 | `{current_time}`、`{weekday}` | 4.30+ |
| | `mention_self_reminder` | 群聊 @ 自身身份提醒 | `{label}`、`{self_id}` | 4.30+ |
| | `kb_results` | 知识库检索结果前缀包装 | `{kb_result}` | 4.30+ |
| | `image_skipped_notice` | 超大图片跳过提醒 | — | 4.30+ |
| | `image_animation_notice` | 动图拼帧理解提醒 | — | 4.30+ |
| | `animation_caption_notice` | 动图识图补充说明 | `{indices}` | 4.30+ |

## Python 版本兼容说明

指纹基于 `ast.dump`。Python 3.13 新增 `show_empty` 参数且默认省略空字段；插件在支持该参数时显式传入 `show_empty=True`，确保 Python 3.12 与 3.13+ 产出一致的 AST 指纹。

## 开发与自检

在插件仓库根目录运行离线冒烟测试，并传入对应版本的 AstrBot 源码根目录。测试不发起真实模型请求，完整验证 AST 挂载、所有位点执行、三级开关隔离、卸载恢复与全部 Web API 端点：

```bash
python smoke_test.py --source /path/to/AstrBot-4.29.4 --version 4.29.4
python smoke_test.py --source /path/to/AstrBot-4.30.3 --version 4.30.3
python smoke_test.py --source /path/to/AstrBot-4.30.4 --version 4.30.4
python smoke_test.py --source /path/to/AstrBot-4.30.5 --version 4.30.5
```

| 文件 | 职责 |
| :--- | :--- |
| [`main.py`](main.py) | AstrBot 插件生命周期入口、后台鉴权 Web API 与实时配置持久化。 |
| [`patcher.py`](patcher.py) | 多版本 AST 指纹校验、组装点重写、三级开关解析、实时原文提取、校验预览与卸载回退。 |
| [`fingerprints.json`](fingerprints.json) | AstrBot 4.29.4 / 4.30.3 / 4.30.4 / 4.30.5 的精确组装函数指纹与替换位点。 |
| [`defaults.json`](defaults.json) | 内置直译中文提示词模板。 |
| [`native_prompts.json`](native_prompts.json) | 经源码核验的 AstrBot 原生英文提示词、分组说明与预览示例变量。 |
| [`views/prompts/index.html`](views/prompts/index.html) | 原生提示词工作台 WebUI（独立单页，自动适配 AstrBot 亮/暗主题）。 |
| [`_conf_schema.json`](_conf_schema.json) | 总开关、8 组分组开关与 55 项单块独立开关/文案配置定义。 |
| [`metadata.yaml`](metadata.yaml) | 插件元数据与 `prompts` WebUI 视图声明。 |
| [`smoke_test.py`](smoke_test.py) | 多版本全量离线自检脚本（含 Web API 与权限测试）。 |
