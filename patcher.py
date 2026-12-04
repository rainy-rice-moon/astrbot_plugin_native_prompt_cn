"""Versioned expression patches. Never match against assembled messages."""
from __future__ import annotations

import ast
import copy
import hashlib
import importlib
import importlib.util
import json
import re
import sys
from pathlib import Path
from types import CodeType

ROOT = Path(__file__).parent
LEGACY_VERSION = '4.29.4'
NEW_VERSION = '4.30.3'
DEFAULTS = json.loads((ROOT / 'defaults.json').read_text(encoding='utf-8'))
NEW_DEFAULTS = DEFAULTS.pop(NEW_VERSION, {})
TOKEN = re.compile(r'\{([a-z][a-z_0-9]*)\}')
REQUIRED = {
    'workspace': {'workspace'}, 'workspace_extra_source': {'path', 'text'},
    'local': {'os', 'shell'}, 'skill_row': {'name', 'description', 'path'},
    'skills': {'skills', 'example_command'}, 'background': {'background_task_result'},
}
HELPER = '_native_prompt_cn_render_v1'
GROUPS = {
    'dialogue': ('safety', 'persona_heading', 'live', 'web_citation'),
    'tools_workspace': ('tools_full', 'tools_progressive', 'workspace', 'workspace_extra_header', 'workspace_extra_source'),
    'execution': ('sandbox', 'local', 'shell_posix', 'shell_pwsh', 'shell_win', 'local_network',
                  'local_windows_appcontainer', 'neo_path', 'neo_skills', 'cua'),
    'skill_system': ('skills', 'skill_row', 'skill_no_desc', 'skill_read_more', 'skills_no_runtime'),
    'chatui': ('chatui_persona', 'chatui_genui', 'chatui_title', 'chatui_title_query'),
    'automation': ('cron', 'background', 'subagent'),
}
GROUP_FOR = {key: group for group, keys in GROUPS.items() for key in keys}
FORMAT_NAMES = {
    'cron': 'PROACTIVE_AGENT_CRON_WOKE_USER_PROMPT',
    'background': 'BACKGROUND_TASK_RESULT_WOKE_USER_PROMPT',
}
WRAPPERS = {
    'safety': 'safety_instructions', 'tools_progressive': 'tool_use_instructions',
    'live': 'live_mode_instructions', 'chatui_persona': 'persona_instructions',
    'chatui_genui': 'genui_instructions', 'subagent': 'subagent_instructions',
    'cron': 'system_reminder', 'background': 'system_reminder',
}
DATA_WRAPPERS = {
    'subagent': ('agent_configs', 'agent_configs'),
    'chatui_title_query': ('user_query', 'user_prompt'),
}


def defaults_for(version):
    if version == LEGACY_VERSION:
        return DEFAULTS
    if version == NEW_VERSION:
        return {**{k: v for k, v in DEFAULTS.items() if k not in {'persona_heading', 'tools_full'}},
                **NEW_DEFAULTS}
    return {}


def required_for(version, key):
    if version == NEW_VERSION and key in {'cron', 'subagent', 'chatui_title_query'}:
        return {'cron': {'cron_job'}, 'subagent': {'agent_configs'},
                'chatui_title_query': {'user_prompt'}}[key]
    return REQUIRED.get(key, set())


def native_version():
    return getattr(importlib.import_module('astrbot'), '__version__', None)


def select_baseline(version, profiles):
    if version in profiles:
        return version
    # Detect the module layout without executing either marker module. A marker
    # only selects a profile; each assembly function must still pass both checks.
    for baseline, module in (
        (NEW_VERSION, 'astrbot.core.astr_agent_runtime'),
        (LEGACY_VERSION, 'astrbot.core.astr_main_agent'),
    ):
        if baseline not in profiles:
            continue
        try:
            if sys.modules.get(module) is not None or importlib.util.find_spec(module) is not None:
                return baseline
        except (ImportError, ValueError):
            continue
    return None


def with_structure(key, text, default):
    """Keep native envelopes; customize the instruction text within them."""
    if key in DATA_WRAPPERS:
        tag, name = DATA_WRAPPERS[key]
        token = '{' + name + '}'
        start, end = f'<{tag}>', f'</{tag}>'
        if text.count(token) != 1:
            raise ValueError(tag)
        if start not in text and end not in text:
            text = text.replace(token, f'{start}\n{token}\n{end}')
        if (text.count(start) != 1 or text.count(end) != 1
                or not re.search(re.escape(start) + r'\s*' + re.escape(token) + r'\s*' + re.escape(end), text)):
            raise ValueError(tag)
    if key in WRAPPERS:
        tag = WRAPPERS[key]
        start, end = f'<{tag}>', f'</{tag}>'
        if start not in text and end not in text:
            text = f'{start}\n{text.strip()}\n{end}'
        if (text.count(start) != 1 or text.count(end) != 1
                or not text.strip().startswith(start) or not text.strip().endswith(end)):
            raise ValueError(tag)
        # Retain the native leading/trailing whitespace when an old override is auto-wrapped.
        prefix = default[:len(default) - len(default.lstrip())]
        suffix = default[len(default.rstrip()):]
        text = prefix + text.strip() + suffix
    if key in FORMAT_NAMES and text.count('{' + next(iter(required_for(NEW_VERSION, key))) + '}') != 1:
        raise ValueError(key)
    return text

# file module, function (including class if applicable), source locations and arguments.
def functions(tree):
    out = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out[node.name] = node
        elif isinstance(node, ast.ClassDef):
            for fn in node.body:
                if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    out[f'{node.name}.{fn.name}'] = fn
    return out


def fingerprint(node):
    # Python 3.13 added ast.dump(show_empty=...), defaulting to False, which drops
    # empty lists and None fields from the dump. Without pinning it to True the
    # hashes differ from the 3.12-era manifests on 3.13+ and every assembly point
    # is reported as changed. Older interpreters have no such parameter.
    try:
        text = ast.dump(node, include_attributes=False, show_empty=True)
    except TypeError:
        text = ast.dump(node, include_attributes=False)
    return hashlib.sha256(text.encode()).hexdigest()


def code_objects(code):
    for child in code.co_consts:
        if isinstance(child, CodeType):
            yield child.co_qualname, child
            yield from code_objects(child)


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
            or (kind in {'joined', 'heading', 'header', 'fstring'} and isinstance(node, ast.JoinedStr))
            or (kind in {'background', 'format'} and isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == 'format' and isinstance(node.func.value, ast.Name)
                and node.func.value.id == ('BACKGROUND_TASK_RESULT_WOKE_SYSTEM_PROMPT'
                                           if kind == 'background' else FORMAT_NAMES.get(key)))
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

        if kind in {'format', 'background'}:
            # Evaluate the bound method, then keyword expressions in native order.
            # The lambda shares their results with .format() and with the translation.
            keywords = [kw.arg for kw in node.keywords]
            mapping = args if kind == 'format' else {k: k for k in args}
            if (node.args or None in keywords or len(set(keywords)) != len(keywords)
                    or set(keywords) != set(mapping.values())):
                raise ValueError('format 实参与组装定义不一致')
            original.func = capture(node.func)
            by_name = {}
            for native, rewritten in zip(node.keywords, original.keywords, strict=True):
                by_name[native.arg] = rewritten.value = capture(native.value)
            values = {key: by_name[name] for key, name in mapping.items()}
        elif kind == 'fstring':
            indices = {i for i, part in enumerate(node.values) if isinstance(part, ast.FormattedValue)}
            if indices != set(args.values()):
                raise ValueError('f-string 插值与组装定义不一致')
            by_index = {}
            for index in sorted(indices):
                # Capture the formatted text, including any upstream conversion/spec.
                value = by_index[index] = capture(ast.JoinedStr(values=[node.values[index]]))
                original.values[index] = ast.FormattedValue(value=value, conversion=-1)
            values = {key: by_index[index] for key, index in args.items()}
        else:
            values = {k: ast.Name(id=v, ctx=ast.Load()) for k, v in args.items()}
            if kind in {'header', 'heading'}:
                index = 1 if kind == 'header' else 0
                original = copy.deepcopy(node.values[index])
                if not isinstance(original, ast.Constant) or not isinstance(original.value, str):
                    raise ValueError('组装标题不是静态文本')
        rendered = ast.Call(func=ast.Name(id=HELPER, ctx=ast.Load()), args=[ast.Constant(key), original],
                            keywords=[ast.keyword(arg=k, value=v) for k, v in values.items()])
        if bindings:
            rendered = ast.Call(
                func=ast.Lambda(args=ast.arguments(posonlyargs=[], args=[ast.arg(arg=name) for name, _ in bindings],
                                                  kwonlyargs=[], kw_defaults=[], defaults=[]), body=rendered),
                args=[expr for _, expr in bindings], keywords=[],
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
        self.defaults = defaults_for(self.baseline)
        self.saved = []
        self.namespaces = []
        self.warned = set()
        self.active_keys = set()
        self.skipped = {}

    def render(self, key, original, **values):
        if not self.config.get('enabled', True):
            return original
        if key not in self.defaults:
            return original
        group = self.config.get(GROUP_FOR[key])
        override = None
        if isinstance(group, dict):
            if not group.get('enabled', True):
                return original
            override = group.get(key)
        if not isinstance(override, str) or not override.strip():
            override = self.config.get(key)
            # v0.2.0 populated every flat key with its 4.29.4 template, even
            # before customization. Don't let that generated value mask new defaults.
            legacy = DEFAULTS.get(key)
            if self.baseline == NEW_VERSION and legacy and override == legacy[1]:
                override = None
        if isinstance(override, str) and override.strip() == '@original':
            return original
        default = self.defaults[key][1]
        text = override if isinstance(override, str) and override.strip() else default
        tokens = set(TOKEN.findall(text))
        try:
            if required_for(self.baseline, key) - tokens or tokens - values.keys():
                raise ValueError('占位符不匹配')
            if self.baseline == NEW_VERSION:
                text = with_structure(key, text, default)
        except ValueError:
            if key not in self.warned:
                self.warned.add(key)
                self.logger.warning('原生提示词 %s 的占位符或结构有误，保留原文', key)
            return original
        if self.baseline == NEW_VERSION and key in FORMAT_NAMES:
            # Escape XML delimiters inside JSON strings without changing their decoded
            # values. Do not modify the upstream message when returning original.
            name, = required_for(self.baseline, key)
            values[name] = (values[name].replace('&', r'\u0026').replace('<', r'\u003c')
                            .replace('>', r'\u003e').replace('\ufffe', r'\ufffe').replace('\uffff', r'\uffff'))
        return TOKEN.sub(lambda match: str(values[match[1]]), text)

    def install(self):
        if self.saved:
            return
        profiles = json.loads((ROOT / 'fingerprints.json').read_text(encoding='utf-8'))
        self.skipped.clear()
        self.active_keys.clear()
        self.baseline = select_baseline(self.version, profiles)
        self.defaults = defaults_for(self.baseline)
        if self.baseline is None:
            return
        manifest = profiles[self.baseline]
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
                for name in matches:
                    self.skipped[f'{module_name}.{name}'] = f'模块不可用 ({type(exc).__name__})'
                continue
            changed = []
            for qualname, spec in matches.items():
                try:
                    node = nodes.get(qualname)
                    if node is None or fingerprint(node) != spec['sha256']:
                        raise ValueError('组装函数已变更或不存在')
                    target = module
                    for part in qualname.split('.'):
                        target = getattr(target, part)
                    fn = getattr(target, '__func__', target)
                    old = fn.__code__
                    if old != originals[qualname]:
                        raise ValueError('运行时实现与磁盘源码不一致')
                    # The structural hash pins the AST walk order. Moving the function
                    # or adding blank lines/comments does not change its site indices.
                    candidate = copy.deepcopy(node)
                    walk = list(ast.walk(candidate))
                    rules = {id(walk[int(index)]): rule for index, rule in spec['sites'].items()}
                    rewrite = Rewrite(rules)
                    rewrite.visit(candidate)
                    if sorted(rewrite.hits) != sorted(rules):
                        raise ValueError('组装点缺失或重复')
                    node.body = candidate.body
                    changed.append((qualname, fn, old, spec))
                except (AttributeError, KeyError, TypeError, IndexError, ValueError) as exc:
                    self.skipped[f'{module_name}.{qualname}'] = str(exc)
            if not changed:
                continue
            try:
                codes = dict(code_objects(compile(ast.fix_missing_locations(tree), filename, 'exec', dont_inherit=True)))
            except (TypeError, ValueError, SyntaxError) as exc:
                for qualname, *_ in changed:
                    self.skipped[f'{module_name}.{qualname}'] = f'补丁编译失败 ({type(exc).__name__})'
                continue
            module_pending = []
            for qualname, fn, old, spec in changed:
                new = codes.get(qualname)
                if new is None or old.co_freevars != new.co_freevars:
                    self.skipped[f'{module_name}.{qualname}'] = '补丁实现不兼容'
                    continue
                module_pending.append((fn, old, new))
                self.active_keys.update(rule[0] for rule in spec['sites'].values())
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


def _original(key, original, **values):
    return original

_original._native_prompt_cn_identity = True
