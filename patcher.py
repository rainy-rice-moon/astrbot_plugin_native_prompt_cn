"""Versioned expression patches. Never match against assembled messages."""
from __future__ import annotations

import ast
import copy
import functools
import hashlib
import importlib
import importlib.util
import json
import platform
import re
import sys
from collections import deque
from pathlib import Path
from types import CodeType, FunctionType

ROOT = Path(__file__).parent
PLUGIN_VERSION = 'v1.0.1'
LEGACY_VERSION = '4.29.4'
MODERN_VERSIONS = ('4.30.5', '4.30.4', '4.30.3')
NEW_VERSION = MODERN_VERSIONS[0]
DEFAULTS = json.loads((ROOT / 'defaults.json').read_text(encoding='utf-8'))
NEW_DEFAULTS = DEFAULTS.pop('4.30', {})
CATALOG = json.loads((ROOT / 'native_prompts.json').read_text(encoding='utf-8'))
GROUPS_META = CATALOG['groups']
ITEM_META = CATALOG['meta']
NATIVE_CATALOG = CATALOG['native']
TOKEN = re.compile(r'\{([a-z][a-z_0-9]*)\}')
HELPER = '_native_prompt_cn_render_v1'

GROUPS = {
    'dialogue': ('safety', 'persona_heading', 'live', 'web_citation'),
    'tools_workspace': (
        'tools_full', 'tools_progressive', 'workspace',
        'workspace_extra_header', 'workspace_extra_source',
    ),
    'execution': (
        'sandbox', 'local', 'shell_posix', 'shell_pwsh', 'shell_win',
        'local_network', 'local_windows_appcontainer', 'neo_path', 'neo_skills', 'cua',
    ),
    'skill_system': ('skills', 'skill_row', 'skill_no_desc', 'skill_read_more', 'skills_no_runtime'),
    'chatui': ('chatui_persona', 'chatui_genui', 'chatui_title', 'chatui_title_query'),
    'automation': ('cron', 'background', 'subagent', 'subagent_result_prompt'),
    'agent_loop': (
        'steer_reminder', 'skills_like_requery', 'skills_like_requery_repair',
        'max_steps_reached', 'step_budget_notice', 'step_budget_80', 'step_budget_90', 'step_budget_95',
        'repeated_tool_l1', 'repeated_tool_l2', 'repeated_tool_l3', 'tool_overflow_notice',
        'compress_default_instruction', 'compress_task_continuation', 'compress_request',
    ),
    'turn_context': (
        'reminder_user', 'reminder_group', 'reminder_datetime',
        'mention_self_reminder', 'kb_results',
        'image_skipped_notice', 'image_animation_notice', 'animation_caption_notice',
    ),
}
GROUP_FOR = {key: group for group, keys in GROUPS.items() for key in keys}

REQUIRED_BASE = {
    'workspace': {'workspace'},
    'workspace_extra_source': {'path', 'text'},
    'local': {'os', 'shell'},
    'skill_row': {'name', 'description', 'path'},
    'skills': {'skills', 'example_command'},
    'background': {'background_task_result'},
    'skills_like_requery': {'tool_names'},
    'step_budget_notice': {'percent', 'used_steps', 'max_steps', 'remaining', 'guidance'},
    'repeated_tool_l1': {'tool_name', 'streak'},
    'repeated_tool_l2': {'tool_name', 'streak'},
    'repeated_tool_l3': {'tool_name', 'streak'},
    'tool_overflow_notice': {'overflow_path', 'read_tool_hint'},
    'compress_request': {'instruction', 'continuation'},
    'reminder_user': {'user_id', 'user_nickname'},
    'reminder_group': {'group_name'},
    'reminder_datetime': {'current_time', 'weekday'},
    'mention_self_reminder': {'label', 'self_id'},
    'kb_results': {'kb_result'},
    'animation_caption_notice': {'indices'},
}
REQUIRED_MODERN_EXTRA = {
    'cron': {'cron_job'},
    'subagent': {'agent_configs'},
    'chatui_title_query': {'user_prompt'},
}

FORMAT_NAMES = {
    'cron': 'PROACTIVE_AGENT_CRON_WOKE_USER_PROMPT',
    'background': 'BACKGROUND_TASK_RESULT_WOKE_USER_PROMPT',
    'animation_caption_notice': 'ANIMATION_CAPTION_NOTICE',
    'skills_like_requery': 'SKILLS_LIKE_REQUERY_INSTRUCTION_TEMPLATE',
    'repeated_tool_l1': 'REPEATED_TOOL_NOTICE_L1_TEMPLATE',
    'repeated_tool_l2': 'REPEATED_TOOL_NOTICE_L2_TEMPLATE',
    'repeated_tool_l3': 'REPEATED_TOOL_NOTICE_L3_TEMPLATE',
    'tool_overflow_notice': 'TOOL_RESULT_OVERFLOW_NOTICE_TEMPLATE',
}
JSON_ESCAPED_KEYS = {'cron', 'background'}

WRAPPERS = {
    'safety': 'safety_instructions',
    'tools_progressive': 'tool_use_instructions',
    'live': 'live_mode_instructions',
    'chatui_persona': 'persona_instructions',
    'chatui_genui': 'genui_instructions',
    'subagent': 'subagent_instructions',
    'cron': 'system_reminder',
    'background': 'system_reminder',
    'steer_reminder': 'system_reminder',
    'mention_self_reminder': 'system_reminder',
    'image_skipped_notice': 'system_notice',
    'image_animation_notice': 'system_notice',
    'animation_caption_notice': 'system_notice',
}
DATA_WRAPPERS = {
    'subagent': ('agent_configs', 'agent_configs'),
    'chatui_title_query': ('user_query', 'user_prompt'),
}
LINE_SEPARATED_KEYS = {'subagent_result_prompt'}


def is_modern(baseline: str | None) -> bool:
    return baseline is not None and baseline != LEGACY_VERSION


def defaults_for(version: str | None) -> dict[str, list[str]]:
    if version == LEGACY_VERSION:
        return DEFAULTS
    if is_modern(version):
        return {
            **{k: v for k, v in DEFAULTS.items() if k not in {'persona_heading', 'tools_full'}},
            **NEW_DEFAULTS,
        }
    return {}


def native_for(version: str | None) -> dict[str, str]:
    if version == LEGACY_VERSION:
        return NATIVE_CATALOG.get(LEGACY_VERSION, {})
    if is_modern(version):
        return NATIVE_CATALOG.get('4.30', {})
    return {}


def required_for(version: str | None, key: str) -> set[str]:
    if is_modern(version) and key in REQUIRED_MODERN_EXTRA:
        return set(REQUIRED_MODERN_EXTRA[key])
    return set(REQUIRED_BASE.get(key, set()))


def native_version() -> str | None:
    try:
        return getattr(importlib.import_module('astrbot'), '__version__', None)
    except Exception:
        return None


def select_baseline(version: str | None, profiles: dict) -> str | None:
    if version in profiles:
        return version
    # Detect the module layout without executing either marker module. A marker
    # only selects a profile; each assembly function must still pass both checks.
    modern_baseline = next((v for v in MODERN_VERSIONS if v in profiles), None)
    candidates = []
    if modern_baseline is not None:
        candidates.append((modern_baseline, 'astrbot.core.astr_agent_runtime'))
    if LEGACY_VERSION in profiles:
        candidates.append((LEGACY_VERSION, 'astrbot.core.astr_main_agent'))
    for baseline, module in candidates:
        try:
            if sys.modules.get(module) is not None or importlib.util.find_spec(module) is not None:
                return baseline
        except (ImportError, ValueError):
            continue
    return None


def with_structure(key: str, text: str, default: str) -> str:
    """Keep native envelopes; customize the instruction text within them."""
    if key in DATA_WRAPPERS:
        tag, name = DATA_WRAPPERS[key]
        token = '{' + name + '}'
        start, end = f'<{tag}>', f'</{tag}>'
        if text.count(token) != 1:
            raise ValueError(f'必须且只能包含一次占位符 {token}')
        if start not in text and end not in text:
            text = text.replace(token, f'{start}\n{token}\n{end}')
        if (text.count(start) != 1 or text.count(end) != 1
                or not re.search(re.escape(start) + r'\s*' + re.escape(token) + r'\s*' + re.escape(end), text)):
            raise ValueError(f'数据标签 <{tag}>...</{tag}> 必须完整且仅包裹 {token}')
    if key in WRAPPERS:
        tag = WRAPPERS[key]
        start, end = f'<{tag}>', f'</{tag}>'
        if start not in text and end not in text:
            if '\n' in default.strip():
                text = f'{start}\n{text.strip()}\n{end}'
            else:
                text = f'{start}{text.strip()}{end}'
        if (text.count(start) != 1 or text.count(end) != 1
                or not text.strip().startswith(start) or not text.strip().endswith(end)):
            raise ValueError(f'包装标签 <{tag}>...</{tag}> 必须位于首尾且成对出现一次')
        # Retain the native leading/trailing whitespace when an override is wrapped.
        prefix = default[:len(default) - len(default.lstrip())]
        suffix = default[len(default.rstrip()):]
        text = prefix + text.strip() + suffix
    if key in JSON_ESCAPED_KEYS:
        token = '{' + next(iter(required_for(NEW_VERSION, key))) + '}'
        if text.count(token) != 1:
            raise ValueError(f'必须且只能包含一次占位符 {token}')
    if key in LINE_SEPARATED_KEYS:
        if not text.startswith('\n'):
            text = '\n' + text
        if not text.endswith('\n'):
            text = text + '\n'
    return text


def validate_template(
    key: str,
    text: str,
    *,
    baseline: str | None,
    allowed_tokens: set[str] | None = None,
) -> tuple[bool, str | None, str | None]:
    """Validate custom prompt text for placeholder and XML structure safety."""
    defaults = defaults_for(baseline)
    if key not in defaults:
        return False, f'当前基线 {baseline or "未知"} 不包含提示词项 {key}', None
    if not isinstance(text, str):
        return False, '文案内容必须为文本', None
    stripped = text.strip()
    if not stripped or stripped == '@original':
        return True, None, stripped
    required = required_for(baseline, key)
    allowed = required if allowed_tokens is None else set(allowed_tokens)
    tokens = set(TOKEN.findall(text))
    missing = sorted(required - tokens)
    if missing:
        names = '、'.join(f'{{{n}}}' for n in missing)
        return False, f'缺少必选占位符：{names}', None
    extra = sorted(tokens - allowed)
    if extra:
        names = '、'.join(f'{{{n}}}' for n in extra)
        return False, f'包含未定义的占位符：{names}', None
    default = defaults[key][1]
    if is_modern(baseline):
        try:
            normalized = with_structure(key, text, default)
        except ValueError as exc:
            return False, str(exc), None
        return True, None, normalized
    return True, None, text


def functions(tree: ast.AST) -> dict[str, ast.AST]:
    out = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out[node.name] = node
        elif isinstance(node, ast.ClassDef):
            for fn in node.body:
                if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    out[f'{node.name}.{fn.name}'] = fn
    return out


def fingerprint(node: ast.AST) -> str:
    # Python 3.13 added ast.dump(show_empty=...), defaulting to False, which drops
    # empty lists and None fields from the dump. Without pinning it to True the
    # hashes differ from the 3.12-era manifests on 3.13+ and every assembly point
    # is reported as changed. Older interpreters have no such parameter.
    try:
        text = ast.dump(node, include_attributes=False, show_empty=True)
    except TypeError:
        text = ast.dump(node, include_attributes=False)
    return hashlib.sha256(text.encode()).hexdigest()


def code_objects(code: CodeType):
    for child in code.co_consts:
        if isinstance(child, CodeType):
            yield child.co_qualname, child
            yield from code_objects(child)


def _resolve_original_function(target, expected_code: CodeType, expected_globals: dict) -> tuple[FunctionType, bool]:
    """Locate the genuine upstream FunctionType even when wrapped by another plugin.

    Only accepts a FunctionType whose __code__ matches the on-disk compiled original
    and whose __globals__ is the target module's namespace, so replaced/forked
    implementations are still rejected safely.
    """
    direct = getattr(target, '__func__', target)
    if isinstance(direct, FunctionType) and direct.__code__ == expected_code and direct.__globals__ is expected_globals:
        return direct, False

    matches: list[FunctionType] = []
    seen: set[int] = set()
    queue = deque([(direct, 0)])
    while queue:
        cur, depth = queue.popleft()
        if cur is None or id(cur) in seen or depth > 8:
            continue
        seen.add(id(cur))
        if isinstance(cur, FunctionType):
            if cur.__code__ == expected_code and cur.__globals__ is expected_globals:
                matches.append(cur)
                continue
        next_items = []
        wrapped = getattr(cur, '__wrapped__', None)
        if wrapped is not None:
            next_items.append(wrapped)
        func_attr = getattr(cur, '__func__', None)
        if func_attr is not None and func_attr is not cur:
            next_items.append(func_attr)
        if isinstance(cur, functools.partial):
            next_items.append(cur.func)
        closure = getattr(cur, '__closure__', None)
        if isinstance(closure, tuple):
            for cell in closure:
                try:
                    val = cell.cell_contents
                except ValueError:
                    continue
                if callable(val):
                    next_items.append(val)
        for item in next_items:
            if id(item) not in seen:
                queue.append((item, depth + 1))

    if len(matches) == 1:
        return matches[0], True
    raise ValueError('运行时实现与磁盘源码不一致')


def _resolve_module_or_local_const(module, fn_node: ast.AST, name: str) -> str | None:
    val = getattr(module, name, None)
    if isinstance(val, str):
        return val
    for stmt in ast.walk(fn_node):
        if isinstance(stmt, ast.ImportFrom) and stmt.module and stmt.level == 0:
            for alias in stmt.names:
                local_name = alias.asname or alias.name
                if local_name == name:
                    imported = sys.modules.get(stmt.module)
                    if imported is not None:
                        val = getattr(imported, alias.name, None)
                        if isinstance(val, str):
                            return val
    return None


def _extract_site_native(module, qualname: str, fn_node: ast.AST, target: ast.AST, rule: list) -> str | None:
    """Best-effort live extraction of native AstrBot text from matched AST/module."""
    key, kind, args = rule
    try:
        if kind == 'constant' and isinstance(target, ast.Constant) and isinstance(target.value, str):
            return target.value
        if kind == 'name' and isinstance(target, ast.Name):
            return _resolve_module_or_local_const(module, fn_node, target.id)
        if kind == 'attr' and isinstance(target, ast.Attribute) and '.' in qualname:
            cls = getattr(module, qualname.split('.')[0], None)
            val = getattr(cls, target.attr, None) if cls is not None else None
            return val if isinstance(val, str) else None
        if kind in {'format', 'background'} and isinstance(target, ast.Call):
            if isinstance(target.func, ast.Attribute) and isinstance(target.func.value, ast.Name):
                return _resolve_module_or_local_const(module, fn_node, target.func.value.id)
        if kind == 'attr_format' and isinstance(target, ast.Call) and '.' in qualname:
            if isinstance(target.func, ast.Attribute) and isinstance(target.func.value, ast.Attribute):
                cls = getattr(module, qualname.split('.')[0], None)
                val = getattr(cls, target.func.value.attr, None) if cls is not None else None
                return val if isinstance(val, str) else None
        if kind in {'header', 'heading'} and isinstance(target, ast.JoinedStr):
            index = 1 if kind == 'header' else 0
            part = target.values[index]
            return part.value if isinstance(part, ast.Constant) and isinstance(part.value, str) else None
        if kind == 'fstring' and isinstance(target, ast.JoinedStr):
            inv = {idx: name for name, idx in args.items()}
            out = []
            for idx, part in enumerate(target.values):
                if isinstance(part, ast.Constant) and isinstance(part.value, str):
                    out.append(part.value)
                elif isinstance(part, ast.FormattedValue) and idx in inv:
                    out.append('{' + inv[idx] + '}')
                else:
                    return None
            return ''.join(out)
        if kind == 'joined' and isinstance(target, ast.JoinedStr):
            inv = {var: name for name, var in args.items()}
            out = []
            for part in target.values:
                if isinstance(part, ast.Constant) and isinstance(part.value, str):
                    out.append(part.value)
                elif isinstance(part, ast.FormattedValue) and isinstance(part.value, ast.Name) and part.value.id in inv:
                    out.append('{' + inv[part.value.id] + '}')
                else:
                    return None
            return ''.join(out)
    except Exception:
        return None
    return None


class Rewrite(ast.NodeTransformer):
    def __init__(self, specs):
        self.specs = specs
        self.hits = []

    def visit(self, node):
        if not isinstance(node, ast.expr):
            return super().visit(node)
        spec = self.specs.get(id(node))
        if not spec:
            return super().visit(node)
        key, kind, args = spec
        match = (
            (kind == 'constant' and isinstance(node, ast.Constant) and isinstance(node.value, str))
            or (kind == 'name' and isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id.isupper())
            or (kind == 'attr' and isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load)
                and isinstance(node.value, ast.Name) and node.value.id == 'self'
                and node.attr.isupper() and (not args.get('attr') or node.attr == args['attr']))
            or (kind in {'joined', 'heading', 'header', 'fstring'} and isinstance(node, ast.JoinedStr))
            or (kind in {'background', 'format'} and isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == 'format' and isinstance(node.func.value, ast.Name)
                and node.func.value.id == ('BACKGROUND_TASK_RESULT_WOKE_SYSTEM_PROMPT'
                                           if kind == 'background' else FORMAT_NAMES.get(key)))
            or (kind == 'attr_format' and isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == 'format' and isinstance(node.func.value, ast.Attribute)
                and isinstance(node.func.value.value, ast.Name) and node.func.value.value.id == 'self'
                and node.func.value.attr == FORMAT_NAMES.get(key))
        )
        if not match:
            return super().visit(node)
        self.hits.append(id(node))
        node = self.generic_visit(node)
        original = copy.deepcopy(node)
        bindings = []

        def capture(expr):
            name = f'_native_prompt_arg_{len(bindings)}'
            bindings.append((name, expr))
            return ast.Name(id=name, ctx=ast.Load())

        if kind in {'format', 'attr_format', 'background'}:
            # Evaluate the bound method, then keyword expressions in native order.
            # The lambda shares their results with .format() and with the translation.
            keywords = [kw.arg for kw in node.keywords]
            mapping = args if kind in {'format', 'attr_format'} else {k: k for k in args}
            if (node.args or None in keywords or len(set(keywords)) != len(keywords)
                    or set(keywords) != set(mapping.values())):
                raise ValueError('format 实参与组装定义不一致')
            original.func = capture(node.func)
            by_name = {}
            for native_kw, rewritten_kw in zip(node.keywords, original.keywords, strict=True):
                by_name[native_kw.arg] = rewritten_kw.value = capture(native_kw.value)
            values = {k: by_name[name] for k, name in mapping.items()}
        elif kind == 'fstring':
            indices = {i for i, part in enumerate(node.values) if isinstance(part, ast.FormattedValue)}
            if indices != set(args.values()):
                raise ValueError('f-string 插值与组装定义不一致')
            by_index = {}
            for index in sorted(indices):
                # Capture the formatted text, including any upstream conversion/spec.
                value = by_index[index] = capture(ast.JoinedStr(values=[node.values[index]]))
                original.values[index] = ast.FormattedValue(value=value, conversion=-1)
            values = {k: by_index[index] for k, index in args.items()}
        elif kind == 'attr':
            values = {}
        else:
            values = {k: ast.Name(id=v, ctx=ast.Load()) for k, v in args.items()}
            if kind in {'header', 'heading'}:
                index = 1 if kind == 'header' else 0
                original = copy.deepcopy(node.values[index])
                if not isinstance(original, ast.Constant) or not isinstance(original.value, str):
                    raise ValueError('组装标题不是静态文本')
        rendered = ast.Call(
            func=ast.Name(id=HELPER, ctx=ast.Load()),
            args=[ast.Constant(key), original],
            keywords=[ast.keyword(arg=k, value=v) for k, v in values.items()],
        )
        if bindings:
            rendered = ast.Call(
                func=ast.Lambda(
                    args=ast.arguments(
                        posonlyargs=[],
                        args=[ast.arg(arg=name) for name, _ in bindings],
                        kwonlyargs=[],
                        kw_defaults=[],
                        defaults=[],
                    ),
                    body=rendered,
                ),
                args=[expr for _, expr in bindings],
                keywords=[],
            )
        if kind in {'header', 'heading'}:
            node.values[index] = ast.copy_location(ast.FormattedValue(value=rendered, conversion=-1), node.values[index])
            return node
        return ast.copy_location(rendered, node)


class Patches:
    def __init__(self, config, logger, *, version=None):
        self.config = config
        self.logger = logger
        self.version = native_version() if version is None else version
        self.baseline = self.version
        self.baseline_exact = False
        self.defaults = defaults_for(self.baseline)
        self.saved = []
        self.namespaces = []
        self.warned = set()
        self.active_keys = set()
        self.skipped = {}
        self.total_functions = 0
        self.live_native: dict[str, str] = {}
        self.key_sources: dict[str, list[dict]] = {}
        self.key_skip_reasons: dict[str, list[str]] = {}

    def _resolve_item_override(self, key: str) -> tuple[bool, bool, str, bool]:
        """Return (group_enabled, item_enabled, custom_text, legacy_original_sentinel)."""
        group_name = GROUP_FOR[key]
        group = self.config.get(group_name)
        group_enabled = True
        item_enabled = True
        override = None
        if isinstance(group, dict):
            group_enabled = bool(group.get('enabled', True))
            enabled_field = f'{key}_enabled'
            if enabled_field in group:
                item_enabled = bool(group.get(enabled_field, True))
            override = group.get(key)
        if not isinstance(override, str) or not override.strip():
            flat = self.config.get(key)
            # v0.2.0 populated every flat key with its 4.29.4 template, even
            # before customization. Don't let that generated value mask new defaults.
            legacy = DEFAULTS.get(key)
            if is_modern(self.baseline) and legacy and flat == legacy[1]:
                flat = None
            override = flat if isinstance(flat, str) and flat.strip() else ''
        is_sentinel = isinstance(override, str) and override.strip() == '@original'
        custom_text = '' if is_sentinel else (override if isinstance(override, str) and override.strip() else '')
        return group_enabled, item_enabled, custom_text, is_sentinel

    def render(self, key, original, **values):
        if not self.config.get('enabled', True):
            return original
        if key not in self.defaults:
            return original
        group_enabled, item_enabled, custom_text, is_sentinel = self._resolve_item_override(key)
        if not group_enabled or not item_enabled or is_sentinel:
            return original
        default = self.defaults[key][1]
        text = custom_text if custom_text else default
        ok, _, normalized = validate_template(
            key, text, baseline=self.baseline, allowed_tokens=set(values.keys()),
        )
        if not ok or normalized is None:
            if key not in self.warned:
                self.warned.add(key)
                self.logger.warning('原生提示词 %s 的占位符或结构有误，保留原文', key)
            return original
        text = normalized
        if is_modern(self.baseline) and key in JSON_ESCAPED_KEYS:
            # Escape XML delimiters inside JSON strings without changing their decoded
            # values. Do not modify the upstream message when returning original.
            name, = required_for(self.baseline, key)
            values[name] = (
                values[name]
                .replace('&', r'\u0026')
                .replace('<', r'\u003c')
                .replace('>', r'\u003e')
                .replace('\ufffe', r'\ufffe')
                .replace('\uffff', r'\uffff')
            )
        return TOKEN.sub(lambda match: str(values[match[1]]), text)

    def _candidate_specs(self, profiles: dict, module_name: str, qualname: str, primary: dict) -> list[dict]:
        """Return verified AST specs to test for one function.

        On an exact listed AstrBot version, only that version's audited spec is allowed.
        On an unlisted patch release of the 4.30 family (e.g. 4.30.6), also allow
        other verified 4.30.x specs if a function stayed unchanged from an earlier 4.30.x.
        """
        specs = [primary]
        if self.baseline_exact or not is_modern(self.baseline):
            return specs
        seen = {primary['sha256']}
        for ver in MODERN_VERSIONS:
            if ver == self.baseline or ver not in profiles:
                continue
            alt = profiles[ver].get(module_name, {}).get(qualname)
            if alt and alt['sha256'] not in seen:
                seen.add(alt['sha256'])
                specs.append(alt)
        return specs

    def install(self):
        if self.saved:
            return
        profiles = json.loads((ROOT / 'fingerprints.json').read_text(encoding='utf-8'))
        self.skipped.clear()
        self.active_keys.clear()
        self.live_native.clear()
        self.key_sources.clear()
        self.key_skip_reasons.clear()
        self.warned.clear()
        self.baseline = select_baseline(self.version, profiles)
        self.baseline_exact = bool(self.version and self.version in profiles)
        self.defaults = defaults_for(self.baseline)
        self.total_functions = 0
        if self.baseline is None:
            return
        manifest = profiles[self.baseline]
        self.total_functions = sum(len(matches) for matches in manifest.values())
        pending = []
        namespaces = []
        for module_name, matches in manifest.items():
            try:
                module = importlib.import_module('astrbot.core.' + module_name)
                namespace = vars(module)
                if HELPER in namespace and not getattr(namespace[HELPER], '_native_prompt_cn_identity', False):
                    raise RuntimeError('已有同名运行时钩子')
                filename = module.__file__
                tree = ast.parse(Path(filename).read_text(encoding='utf-8'), filename=filename)
                nodes = functions(tree)
                originals = dict(code_objects(compile(tree, filename, 'exec', dont_inherit=True)))
            except Exception as exc:
                reason = f'模块不可用 ({type(exc).__name__})'
                for name, spec in matches.items():
                    self.skipped[f'{module_name}.{name}'] = reason
                    for rule in spec['sites'].values():
                        self.key_skip_reasons.setdefault(rule[0], []).append(f'{module_name}.{name}: {reason}')
                continue
            changed = []
            for qualname, primary_spec in matches.items():
                try:
                    node = nodes.get(qualname)
                    if node is None:
                        raise ValueError('组装函数已变更或不存在')
                    node_fp = fingerprint(node)
                    matched_spec = next(
                        (s for s in self._candidate_specs(profiles, module_name, qualname, primary_spec)
                         if s['sha256'] == node_fp),
                        None,
                    )
                    if matched_spec is None:
                        raise ValueError('组装函数已变更或不存在')
                    target = module
                    for part in qualname.split('.'):
                        target = getattr(target, part)
                    fn, via_wrapper = _resolve_original_function(target, originals[qualname], namespace)
                    old = fn.__code__
                    # The structural hash pins the AST walk order. Moving the function
                    # or adding blank lines/comments does not change its site indices.
                    candidate = copy.deepcopy(node)
                    walk = list(ast.walk(candidate))
                    rules = {id(walk[int(index)]): rule for index, rule in matched_spec['sites'].items()}
                    extracted = {}
                    for index, rule in matched_spec['sites'].items():
                        val = _extract_site_native(module, qualname, candidate, walk[int(index)], rule)
                        if val is not None:
                            extracted[rule[0]] = val
                    rewrite = Rewrite(rules)
                    rewrite.visit(candidate)
                    if sorted(rewrite.hits) != sorted(rules):
                        raise ValueError('组装点缺失或重复')
                    node.body = candidate.body
                    changed.append((qualname, fn, old, matched_spec, extracted, via_wrapper))
                except (AttributeError, KeyError, TypeError, IndexError, ValueError) as exc:
                    reason = str(exc)
                    self.skipped[f'{module_name}.{qualname}'] = reason
                    for rule in primary_spec['sites'].values():
                        self.key_skip_reasons.setdefault(rule[0], []).append(f'{module_name}.{qualname}: {reason}')
            if not changed:
                continue
            try:
                codes = dict(code_objects(compile(ast.fix_missing_locations(tree), filename, 'exec', dont_inherit=True)))
            except (TypeError, ValueError, SyntaxError) as exc:
                reason = f'补丁编译失败 ({type(exc).__name__})'
                for qualname, _fn, _old, spec, _ext, _wrapped in changed:
                    self.skipped[f'{module_name}.{qualname}'] = reason
                    for rule in spec['sites'].values():
                        self.key_skip_reasons.setdefault(rule[0], []).append(f'{module_name}.{qualname}: {reason}')
                continue
            module_pending = []
            for qualname, fn, old, spec, extracted, via_wrapper in changed:
                new = codes.get(qualname)
                if new is None or old.co_freevars != new.co_freevars:
                    reason = '补丁实现不兼容'
                    self.skipped[f'{module_name}.{qualname}'] = reason
                    for rule in spec['sites'].values():
                        self.key_skip_reasons.setdefault(rule[0], []).append(f'{module_name}.{qualname}: {reason}')
                    continue
                module_pending.append((fn, old, new))
                for rule in spec['sites'].values():
                    key = rule[0]
                    self.active_keys.add(key)
                    self.key_sources.setdefault(key, []).append({
                        'module': 'astrbot.core.' + module_name,
                        'qualname': qualname,
                        'kind': rule[1],
                        'wrapped': via_wrapper,
                    })
                for key, val in extracted.items():
                    self.live_native.setdefault(key, val)
            if module_pending:
                pending.extend(module_pending)
                namespaces.append(namespace)
        renderer = self.render
        try:
            for namespace in namespaces:
                namespace[HELPER] = renderer
                self.namespaces.append((namespace, renderer))
            for fn, old, new in pending:
                fn.__code__ = new
                self.saved.append((fn, old, new))
        except BaseException:
            self.uninstall()
            raise

    def uninstall(self):
        for fn, old, new in reversed(self.saved):
            if fn.__code__ is new:
                fn.__code__ = old
        self.saved.clear()
        self.active_keys.clear()
        # Suspended coroutine frames still run the old code they started with.
        # Leave an identity fallback for them; the next install can adopt it.
        for namespace, renderer in self.namespaces:
            if namespace.get(HELPER) is renderer:
                namespace[HELPER] = _original
        self.namespaces.clear()

    def preview_template(self, key: str, text: str | None = None, *, baseline: str | None = None) -> dict:
        """Validate and render a preview of a prompt template using sample values."""
        eff_baseline = baseline if baseline is not None else (self.baseline or NEW_VERSION)
        defaults = defaults_for(eff_baseline)
        natives = native_for(eff_baseline)
        meta = ITEM_META.get(key, {})
        samples = dict(meta.get('sample_values') or {})
        req = required_for(eff_baseline, key)
        for name in req:
            samples.setdefault(name, f'<{name}>')

        native_tpl = self.live_native.get(key) or natives.get(key, '')
        native_rendered = TOKEN.sub(lambda m: str(samples.get(m[1], m[0])), native_tpl) if native_tpl else ''

        if key not in defaults:
            return {
                'ok': False,
                'error': f'当前基线 {eff_baseline} 不包含此提示词块',
                'normalized': '',
                'rendered': native_rendered,
                'native_rendered': native_rendered,
            }

        raw = defaults[key][1] if text is None or not text.strip() else text
        if raw.strip() == '@original':
            return {
                'ok': True,
                'error': None,
                'normalized': '@original',
                'rendered': native_rendered,
                'native_rendered': native_rendered,
            }

        ok, err, normalized = validate_template(key, raw, baseline=eff_baseline)
        if not ok or normalized is None:
            return {
                'ok': False,
                'error': err,
                'normalized': raw,
                'rendered': '',
                'native_rendered': native_rendered,
            }
        render_values = dict(samples)
        if is_modern(eff_baseline) and key in JSON_ESCAPED_KEYS:
            name, = req
            render_values[name] = (
                render_values[name]
                .replace('&', r'\u0026')
                .replace('<', r'\u003c')
                .replace('>', r'\u003e')
                .replace('\ufffe', r'\ufffe')
                .replace('\uffff', r'\uffff')
            )
        rendered = TOKEN.sub(lambda m: str(render_values[m[1]]), normalized)
        return {
            'ok': True,
            'error': None,
            'normalized': normalized,
            'rendered': rendered,
            'native_rendered': native_rendered,
        }

    def describe_state(self) -> dict:
        """Build complete read-model snapshot for the interactive WebUI."""
        eff_baseline = self.baseline or NEW_VERSION
        defaults = defaults_for(eff_baseline)
        natives = native_for(eff_baseline)
        legacy_natives = native_for(LEGACY_VERSION)
        modern_natives = native_for(NEW_VERSION)
        global_enabled = bool(self.config.get('enabled', True))

        items = []
        group_counts = {g['id']: {'total': 0, 'supported': 0, 'mounted': 0, 'active': 0, 'customized': 0}
                        for g in GROUPS_META}

        for group_info in GROUPS_META:
            gid = group_info['id']
            for key in GROUPS[gid]:
                meta = ITEM_META.get(key, {})
                supported = key in defaults
                mounted = key in self.active_keys
                group_enabled, item_enabled, custom_text, is_sentinel = self._resolve_item_override(key)
                effective_item_enabled = False if is_sentinel else item_enabled
                default_entry = defaults.get(key) or DEFAULTS.get(key) or NEW_DEFAULTS.get(key)
                label = default_entry[0] if default_entry else key
                default_cn = default_entry[1] if default_entry else ''

                if key in self.live_native:
                    native_text = self.live_native[key]
                    native_source = 'live'
                elif key in natives:
                    native_text = natives[key]
                    native_source = 'baseline'
                elif key in modern_natives:
                    native_text = modern_natives[key]
                    native_source = 'modern_ref'
                else:
                    native_text = legacy_natives.get(key, '')
                    native_source = 'legacy_ref'

                validation_error = None
                if supported and custom_text:
                    ok, err, _ = validate_template(key, custom_text, baseline=eff_baseline)
                    if not ok:
                        validation_error = err

                if not supported:
                    status = 'unsupported'
                elif not mounted and self.baseline is not None:
                    status = 'unmounted'
                elif not global_enabled:
                    status = 'disabled_global'
                elif not group_enabled:
                    status = 'disabled_group'
                elif not effective_item_enabled:
                    status = 'disabled_item'
                elif validation_error:
                    status = 'invalid_fallback'
                elif custom_text:
                    status = 'custom'
                else:
                    status = 'default_cn'

                preview = self.preview_template(
                    key,
                    '@original' if status.startswith('disabled') or status == 'invalid_fallback' else (custom_text or default_cn),
                    baseline=eff_baseline if supported else (LEGACY_VERSION if key in DEFAULTS else NEW_VERSION),
                )
                req = sorted(required_for(eff_baseline if supported else (LEGACY_VERSION if key in DEFAULTS else NEW_VERSION), key))
                wrapper_tag = WRAPPERS.get(key) if is_modern(eff_baseline) and supported else None
                data_wrapper = (
                    {'tag': DATA_WRAPPERS[key][0], 'token': DATA_WRAPPERS[key][1]}
                    if is_modern(eff_baseline) and supported and key in DATA_WRAPPERS
                    else None
                )
                version_note = (
                    '仅 AstrBot 4.29.4' if key in {'persona_heading', 'tools_full'}
                    else ('AstrBot 4.30+' if key not in DEFAULTS else '全版本')
                )

                counts = group_counts[gid]
                counts['total'] += 1
                if supported:
                    counts['supported'] += 1
                if mounted:
                    counts['mounted'] += 1
                if status in {'default_cn', 'custom'}:
                    counts['active'] += 1
                if status == 'custom':
                    counts['customized'] += 1

                items.append({
                    'key': key,
                    'group': gid,
                    'label': label,
                    'summary': meta.get('summary', ''),
                    'target': meta.get('target', 'system_prompt'),
                    'version_note': version_note,
                    'supported': supported,
                    'mounted': mounted,
                    'sources': self.key_sources.get(key, []),
                    'skip_reasons': self.key_skip_reasons.get(key, []),
                    'group_enabled': group_enabled,
                    'item_enabled': effective_item_enabled,
                    'legacy_original_sentinel': is_sentinel,
                    'status': status,
                    'native_text': native_text,
                    'native_source': native_source,
                    'default_cn': default_cn,
                    'custom_text': custom_text,
                    'validation_error': validation_error,
                    'required_placeholders': req,
                    'wrapper_tag': wrapper_tag,
                    'data_wrapper': data_wrapper,
                    'line_separated': key in LINE_SEPARATED_KEYS,
                    'json_escaped': is_modern(eff_baseline) and key in JSON_ESCAPED_KEYS,
                    'sample_values': meta.get('sample_values', {}),
                    'effective_preview': preview['rendered'],
                    'native_preview': preview['native_rendered'],
                    'warned': key in self.warned,
                })

        groups = []
        for group_info in GROUPS_META:
            gid = group_info['id']
            gcfg = self.config.get(gid)
            groups.append({
                **group_info,
                'enabled': bool(gcfg.get('enabled', True)) if isinstance(gcfg, dict) else True,
                **group_counts[gid],
            })

        return {
            'plugin_version': PLUGIN_VERSION,
            'astrbot_version': self.version,
            'baseline': self.baseline,
            'baseline_exact': self.baseline_exact,
            'python_version': platform.python_version(),
            'global_enabled': global_enabled,
            'mounted_functions': len(self.saved),
            'total_functions': self.total_functions,
            'active_keys_count': len(self.active_keys),
            'skipped': dict(self.skipped),
            'warned': sorted(self.warned),
            'groups': groups,
            'items': items,
        }


def _original(key, original, **values):
    return original


_original._native_prompt_cn_identity = True
