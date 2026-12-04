<div align="center">

# AstrBot 原生提示词定制

**`astrbot_plugin_native_prompt_cn`** · 在原生组装点定制 AstrBot 提示词，默认同义中文，不改写其他插件的内容

[![Version](https://img.shields.io/badge/Version-v0.3.0-5B8FF9?style=flat-square)](https://github.com/rainy-rice-moon/astrbot_plugin_native_prompt_cn)
[![AstrBot](https://img.shields.io/badge/AstrBot-4.29.4%20%7C%204.30.3-7C5CFC?style=flat-square)](#工作原理与兼容性)
[![Python](https://img.shields.io/badge/Python-3.12%20%7C%203.13%2B-2E8B57?style=flat-square)](#python-版本兼容说明)

[安装与配置](#安装与配置) · [工作原理](#工作原理与兼容性) · [文案清单](#可定制文案清单) · [开发与自检](#开发与自检)

</div>

> [!TIP]
> ### ✨ 友情推荐 · 欢迎使用千代的 NovelAI 小站
> 站点地址：**[https://api.chiyotobi.party](https://api.chiyotobi.party)**

---

本插件支持已审阅的 **AstrBot 4.29.4 和 4.30.3**。它在原生函数组装提示词时替换文案，不对最终消息做字符串查找替换。每项可单独定制或保留原文，停用或卸载时恢复原生实现。

## 安装与配置

在 AstrBot WebUI 安装插件 ZIP 包。启用后，在日志中查看已挂载的组装函数和文案数量。建议先停用旧版「出厂提示词覆盖」类插件，避免其匹配或追加的文案与本插件冲突。

- **总开关 `enabled`**：默认开启；关闭时保留全部 AstrBot 原文。
- **各组首项「定制本组提示词」**：默认开启。关闭时隐藏本组编辑项并保留本组原文；已保存的文本不删除。总开关优先于分组开关。
- 包含占位符的自定义文案须按该 **AstrBot 版本**的说明填写，不要重命名变量。占位符错误或无法保持原生包装时，插件会记录警告并保留原文。

| 填写方式 | 实际效果 |
| :--- | :--- |
| 留空或仅填空白 | 默认使用匹配版本的内置中文；从旧版升级时，可回读同名旧配置（见下文）。 |
| `@original` | 该项保留 AstrBot 原文，不影响其他项。 |
| 自定义文本 | 使用填写的文案。若该版本使用特定标签包裹文案或输入数据，插件保留所需包装。 |

保存配置后，WebUI 会尝试重载插件。若重载失败，可手动重载并检查日志中的挂载结果和占位符告警。

### 从 v0.2.0 升级

旧版的 28 个顶层文本键保留在配置文件中，但不再显示在 WebUI。分组字段留空时，插件回读同名旧值（含 `@original`）；分组字段填写非空值后，以分组值为准。例如，旧 `safety` 对应 `dialogue.safety`。在 AstrBot 4.30.3 下，若旧顶层值与 v0.2.0 的默认文案完全相同，则视为未修改，使用 4.30.3 的内置文案；如果确实想继续使用那段旧文案，可将其填入分组字段。新装用户无需操作。

若要放弃某项旧值并使用新内置文案，请将旧顶层键的值清空，或把匹配版本的内置文案复制到新的分组字段。若同时从 AstrBot 4.29.4 升级到 4.30.3，旧 `cron` 文案仍保留在配置文件中，但自定义定时唤醒文案此时必须包含 `{cron_job}`，否则回退到 4.30.3 原文。

## 工作原理与兼容性

插件以 AstrBot 4.29.4 和 4.30.3 为指纹基线。版本号精确命中时直接使用对应基线；否则按运行时模块布局选择基线，优先识别新版 `astr_agent_runtime`，其次识别旧版 `astr_main_agent`。每个函数仍须同时通过 AST 指纹和运行时代码对象校验：未变化的组装点继续生效，变更的函数单独跳过并记录日志，无法识别模块布局时保留全部原文。停用时按逆序恢复原生函数，为尚未结束的挂起协程保留原文回退。这不是 AstrBot 官方稳定扩展 API；为新版本补兼容时，应重新审阅实际组装逻辑，而非仅重算指纹。

| AstrBot | 后端与 WebUI 配置 | 该版本的提示词差异 |
| :--- | :--- | :--- |
| **4.29.4** | 后端递归加载 `object` / `items`；插件 WebUI 的条件相对于当前组，能根据同组 `enabled` 隐藏字段。 | 保留原有 28 项。定时任务唤醒无占位符。 |
| **4.30.3** | 相同的递归结构与组内条件；该版本的插件配置页还支持折叠分组。 | 新增 Windows AppContainer、主智能体委派子智能体说明、ChatUI 标题查询包装；不再覆盖旧版「完整工具调用说明」和「人设标题」组装点。定时与后台唤醒使用原生 `user` 消息提醒结构。 |

分组显示与运行时开关彼此独立：WebUI 的 `condition` 负责显示，插件根据配置决定是否替换。4.30.3 的定时与后台唤醒自定义文案应保留原生行为：通过 `send_message_to_user` 发送用户可见消息，结束时只返回 `Task complete`。后台结果变量名仍为 `{background_task_result}`，但内置文案已按该版本行为调整。

### 覆盖边界

- 仅在 AstrBot 本来会生成相关文字时替换，不更改工具定义、执行权限、消息角色或触发条件。
- 不改写用户自定义人设正文、路由文案、工作区 `EXTRA_PROMPT.md` 正文、其他插件注入内容和历史消息。
- 不改动纯结构标题、时间或群名提示、子智能体结果投递回执，也不覆盖独立子系统或第三方提供商的专用请求模板。

## 可定制文案清单

以下为分组配置路径。`—` 表示不需要占位符；仅特定版本生效的文案已标注。

| 分组 | 配置路径 | 对应说明 | 必选占位符 |
| :--- | :--- | :--- | :--- |
| 对话与安全 | `dialogue.safety` | 安全模式系统规则 | — |
| | `dialogue.persona_heading` | 人设说明标题（4.29.4） | — |
| | `dialogue.live` | 实时对话风格提示 | — |
| | `dialogue.web_citation` | 网页搜索引用标注规则 | — |
| 工具与工作区 | `tools_workspace.tools_full` | 工具调用说明 · 完整模式（4.29.4） | — |
| | `tools_workspace.tools_progressive` | 工具调用说明 · 渐进模式 | — |
| | `tools_workspace.workspace` | 当前工作区路径说明 | `{workspace}` |
| | `tools_workspace.workspace_extra_header` | 工作区附加提示词标题 | — |
| | `tools_workspace.workspace_extra_source` | 工作区附加提示词来源包装 | `{path}`、`{text}` |
| 沙盒与本地执行 | `execution.sandbox` | 沙盒环境总述 | — |
| | `execution.local` | 本地执行环境与受管理会话说明 | `{os}`、`{shell}` |
| | `execution.shell_posix` | 本地 Shell 提示 · 类 Unix | — |
| | `execution.shell_pwsh` | 本地 Shell 提示 · PowerShell 7 | — |
| | `execution.shell_win` | 本地 Shell 提示 · Windows PowerShell 5.1 | — |
| | `execution.local_network` | 本地网络访问限制策略 | — |
| | `execution.local_windows_appcontainer` | Windows AppContainer 受限执行（4.30.3） | — |
| | `execution.neo_path` | Shipyard Neo 文件路径规则 | — |
| | `execution.neo_skills` | Shipyard Neo 技能生命周期流程 | — |
| | `execution.cua` | CUA 桌面控制操作指南 | — |
| 技能系统 | `skill_system.skills` | 技能目录与使用规则 | `{skills}`、`{example_command}` |
| | `skill_system.skill_row` | 单条技能清单格式 | `{name}`、`{description}`、`{path}` |
| | `skill_system.skill_no_desc` | 技能缺省描述文本 | — |
| | `skill_system.skill_read_more` | 技能详情阅读提示 | — |
| | `skill_system.skills_no_runtime` | 未开启计算机使用时的提示 | — |
| ChatUI | `chatui.chatui_persona` | ChatUI 内置默认人设 | — |
| | `chatui.chatui_genui` | ChatUI HTML 预览规范 | — |
| | `chatui.chatui_title` | ChatUI 会话标题生成规范 | — |
| | `chatui.chatui_title_query` | ChatUI 标题生成的用户输入包装（4.30.3） | `{user_prompt}` |
| 主动唤醒与子智能体 | `automation.cron` | 定时任务唤醒 | 4.29.4：—；4.30.3：`{cron_job}` |
| | `automation.background` | 后台任务完成唤醒 | 两版均为 `{background_task_result}` |
| | `automation.subagent` | 主智能体的任务委派说明（4.30.3） | `{agent_configs}` |

## Python 版本兼容说明

指纹基于 `ast.dump`。Python 3.13 新增 `show_empty` 参数且默认省略空字段；插件在支持该参数时传入 `show_empty=True`，使 Python 3.12 和 3.13+ 使用相同的指纹格式。

## 开发与自检

在插件仓库根目录运行离线冒烟测试，并传入对应版本的 AstrBot 源码根目录。测试不发起真实模型请求。

```bash
python smoke_test.py --source /path/to/AstrBot-4.29.4 --version 4.29.4
python smoke_test.py --source /path/to/AstrBot-4.30.3 --version 4.30.3
```

| 文件 | 职责 |
| :--- | :--- |
| [`main.py`](main.py) | AstrBot 插件生命周期入口。 |
| [`patcher.py`](patcher.py) | AST 指纹校验、组装点重写、配置解析、文案渲染和卸载回退。 |
| [`fingerprints.json`](fingerprints.json) | 按 AstrBot 版本区分的组装函数与替换位点。 |
| [`defaults.json`](defaults.json) | 内置中文提示词模板。 |
| [`_conf_schema.json`](_conf_schema.json) | WebUI 分组、放行条件和占位符提示。 |
| [`smoke_test.py`](smoke_test.py) | 离线自检脚本。 |
