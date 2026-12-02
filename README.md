<div align="center">

# AstrBot 原生提示词定制

**`astrbot_plugin_native_prompt_cn`** · 在原生组装点安全定制 AstrBot 系统提示词，默认同义中文，零侵入其他插件内容

[![Version](https://img.shields.io/badge/Version-v0.2.0-5B8FF9?style=flat-square)](https://github.com/rainy-rice-moon/astrbot_plugin_native_prompt_cn)
[![Baseline](https://img.shields.io/badge/Baseline-AstrBot%204.29.4-7C5CFC?style=flat-square)](#工作原理与兼容性)
[![Python](https://img.shields.io/badge/Python-3.12%20%7C%203.13%2B-2E8B57?style=flat-square)](#python-版本兼容说明)
[![Coverage](https://img.shields.io/badge/Coverage-12%20Functions%20%C2%B7%2028%20Prompts-E67E22?style=flat-square)](#可定制文案清单)

[安装与配置](#安装与配置) · [工作原理](#工作原理与兼容性) · [覆盖范围](#覆盖范围与边界) · [文案清单](#可定制文案清单) · [Python 兼容](#python-版本兼容说明) · [开发与自检](#开发与自检)

</div>

> [!TIP]
> ### ✨ 友情推荐 · 欢迎使用千代的 NovelAI 小站
> 站点地址：**[https://api.chiyotobi.party](https://api.chiyotobi.party)**

---

本插件以已审阅的 **AstrBot `4.29.4`** 源码为基线，在原生系统提示词的**函数组装点**进行替换与中文化，而不对最终拼装后的消息做字符串查找替换。全量内置 **28 项同义中文模板**，每项均可独立定制或回退原文，停用插件后无损恢复原生实现。

> [!IMPORTANT]
> **机制声明**
> 本插件采用按组装函数校验的进程内补丁机制，并非 AstrBot 官方稳定扩展 API。插件不硬性限制 AstrBot 版本号；升级 AstrBot 后，未变化的组装点会继续生效，实现有变更的函数会自动跳过并记入日志。为新版本新增兼容实现前，须重新审阅对应组装逻辑，切勿仅重算指纹。

---

## 安装与配置

### 1. 安装插件
在 AstrBot WebUI 上传并安装插件 ZIP 包，启动后查看日志，确认出现以下提示即挂载成功：

```text
原生提示词定制已挂载：12 个组装函数，28 项文案
```

> [!WARNING]
> **旧插件冲突提示**
> 建议先停用旧版「出厂提示词覆盖」类插件，否则旧插件基于英文片段匹配或追加提示词的逻辑可能与本插件产生冲突或表现异常。

### 2. 配置规则
在 WebUI 插件配置页中，除了总开关 `enabled`（关闭即全部保留 AstrBot 原文），其余 28 项提示词均可独立编辑：

| 填写方式 | 实际效果 |
| :--- | :--- |
| **留空（或仅空白字符）** | 自动使用内置**同义中文默认值**。 |
| **`@original`** | 该项**保留 AstrBot 原文**，不影响其他项。 |
| **自定义文本** | 使用你填写的文案；若该项含必选占位符，须按提示完整保留，**漏填、拼错或出现未定义占位符时自动记录警告并回退原文**。 |

修改配置后请**重载插件**并检查启动日志，确认挂载结果与是否存在占位符告警。

---

## 工作原理与兼容性

```mermaid
flowchart LR
    A["读取 AstrBot 目标模块源码"] --> B["解析 AST 并校验函数指纹<br/>sha256 + 运行时代码对象比对"]
    B -- "完全匹配" --> C["仅重写已审阅的组装点<br/>挂载运行时渲染函数"]
    B -- "实现已变更" --> D["安全跳过该函数<br/>保留原文并输出警告日志"]
    C -. "停用 / 卸载插件" .-> E["无损恢复原生 __code__<br/>挂起协程平滑回退原文"]
```

- **结构级匹配，抗微小改动**：校验基于函数级 AST 结构指纹与运行时 `__code__` 比对。AstrBot 源码中函数挪行、增删空行或修改注释**不影响识别**。
- **逐函数降级，不拖垮启动**：在其他 AstrBot 版本上，每个组装函数独立校验——通过的继续替换，不匹配的跳过并打印日志；即使没有任何匹配点，也仅记录告警并全部保留原文。
- **无损卸载**：插件停用（`terminate`）时按逆序恢复所有函数的原生 `__code__`，并为尚未结束的挂起协程保留透传回退。

---

## 覆盖范围与边界

### ✅ 覆盖范围
- **主聊天核心组装点**：完整／渐进工具调用说明、工作区路径与 `EXTRA_PROMPT.md` 附加文件包装、人设标题、技能目录及规则、沙盒与本地执行环境（含 POSIX / PowerShell 7 / Windows PowerShell 5.1 差异提示）、Shipyard Neo 路径与技能生命周期、CUA 桌面控制、安全模式、本地网络限制、网页搜索引用、实时对话、ChatUI HTML GenUI 预览与 ChatUI 内置默认人设。
- **其他原生入口**：ChatUI 会话标题生成、定时任务唤醒、后台任务完成唤醒，以及 SDK 工具循环中由 AstrBot 自行追加的本地网络提示。

### 🚫 明确不触碰的内容
- 仅在 AstrBot **原本就会生成某段文字**时替换文案；**不更改**工具定义、执行权限或触发条件。
- **不改写**用户自定义人设正文、路由文案、工作区附加文件正文、其他插件注入内容及历史聊天记录。
- **不处理**位于 `user` 消息中的时间与群名提醒，也不覆盖独立子系统或第三方提供商自身的专用请求模板。

---

## 可定制文案清单

全量 28 项提示词配置键均可在 WebUI 中单独调整（带占位符的 **6 项**已标出必选变量）：

| 分类 | 配置键 | 对应说明 | 必选占位符 |
| :--- | :--- | :--- | :--- |
| **全局开关** | `enabled` | 启用原生提示词定制（默认 `true`） | — |
| **对话与安全** | `safety` | 安全模式系统规则 | — |
| | `persona_heading` | 人设说明标题 | — |
| | `live` | 实时对话风格提示 | — |
| | `web_citation` | 网页搜索引用标注规则 | — |
| **工具与工作区** | `tools_full` | 工具调用说明（完整模式） | — |
| | `tools_progressive` | 工具调用说明（渐进模式） | — |
| | `workspace` | 当前工作区路径说明 | `{workspace}` |
| | `workspace_extra_header` | 工作区附加提示词标题 | — |
| | `workspace_extra_source` | 工作区附加提示词来源包装 | `{path}`、`{text}` |
| **沙盒与本地执行** | `sandbox` | 沙盒环境总述 | — |
| | `local` | 本地执行环境与受管理会话说明 | `{os}`、`{shell}` |
| | `shell_posix` | 本地 Shell 提示（类 Unix） | — |
| | `shell_pwsh` | 本地 Shell 提示（PowerShell 7） | — |
| | `shell_win` | 本地 Shell 提示（Windows PowerShell 5.1） | — |
| | `local_network` | 本地网络访问限制策略 | — |
| | `neo_path` | Shipyard Neo 文件路径规则 | — |
| | `neo_skills` | Shipyard Neo 技能生命周期流程 | — |
| | `cua` | CUA 桌面控制操作指南 | — |
| **技能系统** | `skills` | 技能目录与使用规则 | `{skills}`、`{example_command}` |
| | `skill_row` | 单条技能清单格式 | `{name}`、`{description}`、`{path}` |
| | `skill_no_desc` | 技能缺省描述文本 | — |
| | `skill_read_more` | 技能详情阅读提示 | — |
| | `skills_no_runtime` | 未开启计算机使用时的提示 | — |
| **ChatUI 与主动唤醒** | `chatui_persona` | ChatUI 内置默认人设 | — |
| | `chatui_genui` | ChatUI HTML 预览规范 | — |
| | `chatui_title` | ChatUI 会话标题生成提示 | — |
| | `cron` | 定时任务主动唤醒提示 | — |
| | `background` | 后台任务完成唤醒提示 | `{background_task_result}` |

---

## Python 版本兼容说明

> [!NOTE]
> **Python 3.12 与 3.13+ 统一指纹**
> 指纹按 `ast.dump` 结果计算。Python 3.13 起 `ast.dump` 新增了 `show_empty` 参数且默认值为 `False`（会省略空字段），曾导致同一份源码在 3.13+ 上算出与 3.12 不同的哈希，使所有组装点被误判为「已变更」。
> 插件现已显式传入 `show_empty=True`（在旧版 Python 解释器不支持该参数时自动回退），确保 **Python 3.12 与 3.13+ 共用同一套指纹**。

---

## 开发与自检

在 AstrBot 所在的 Python 环境中运行冒烟测试（不发起真实模型请求，自动验证 12 个组装函数挂载、28 项模板渲染、`@original` 回退、开关控制与卸载还原）：

```bash
python smoke_test.py
```

| 文件路径 | 职责说明 |
| :--- | :--- |
| `main.py` | AstrBot 插件入口与生命周期钩子（`initialize` / `terminate`） |
| `patcher.py` | AST 指纹校验、表达式级重写、运行时渲染与无损卸载实现 |
| `fingerprints.json` | 基于 AstrBot 4.29.4 审阅生成的组装函数指纹与替换位点清单 |
| `defaults.json` | 28 项内置同义中文提示词默认模板 |
| `_conf_schema.json` | AstrBot WebUI 配置表单定义与占位符提示 |
| `smoke_test.py` | 离线运行时挂载、回退与还原自检脚本 |
