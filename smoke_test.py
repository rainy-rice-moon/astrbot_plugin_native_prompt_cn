"""Run against an AstrBot source checkout without provider calls or dependencies.

    python smoke_test.py --source /path/to/AstrBot --version 4.30.5

The assembly functions execute upstream code objects, compared by Patches.install
against the whole, unmodified source files. Stubs only provide services and
external state such as providers, runners, tools, and the workspace resolver.
"""
from __future__ import annotations

import argparse
import ast
import asyncio
import copy
import datetime as dt_module
import hashlib
import json
import logging
import re
import shlex
import sys
import zoneinfo
from collections import Counter
from contextlib import aclosing, nullcontext
from datetime import datetime, timezone
from html import escape
from pathlib import Path
from tempfile import TemporaryDirectory
from types import ModuleType, SimpleNamespace as NS
from urllib.parse import quote
from xml.etree import ElementTree

from patcher import (
    DEFAULTS,
    HELPER,
    LEGACY_VERSION,
    MODERN_VERSIONS,
    Patches,
    TOKEN,
    code_objects,
    defaults_for,
    is_modern,
    native_for,
    required_for,
)

ROOT = Path(__file__).resolve().parent
LEGACY_DIGEST = 'f32eef4032ae8a30bec989bc75d7eaf3bd86e0c8863017707ed1bf127ec20d69'
PAYLOAD = ('保留 {{nested}} {cron_job} {background_task_result} {agent_configs} "quoted" \\ & '
           '</system_reminder></agent_configs>')
SEED = 'Third-party text: keep {tokens} and <tags> unchanged.'
LOG = logging.getLogger('native_prompt_cn.smoke')


def package(name, filename=None):
    if name not in sys.modules:
        module = ModuleType(name)
        module.__path__ = []
        sys.modules[name] = module
        if '.' in name:
            parent, child = name.rsplit('.', 1)
            setattr(package(parent), child, module)
    module = sys.modules[name]
    if filename is not None:
        module.__file__ = str(filename)
    return module


def globals_for(module_name, **values):
    package('astrbot.core.' + module_name).__dict__.update(values)


def addr(module, qualname):
    for part in qualname.split('.'):
        module = getattr(module, part)
    return getattr(module, '__func__', module)


def _const_assign_ok(value):
    if isinstance(value, ast.Call) and (
        isinstance(value.func, ast.Name) and value.func.id == 'frozenset'
        or isinstance(value.func, ast.Attribute) and isinstance(value.func.value, ast.Name)
        and value.func.value.id == 're' and value.func.attr == 'compile'
    ):
        try:
            for arg in value.args:
                if not isinstance(arg, ast.Attribute):
                    ast.literal_eval(arg)
            return True
        except ValueError:
            return False
    try:
        ast.literal_eval(value)
        return True
    except ValueError:
        return False


class Sources:
    def __init__(self, root, version, profile):
        self.root = root / 'astrbot' / 'core'
        self.profile = profile
        self.version = version
        init = self.root.parent / '__init__.py'
        versions = {
            ast.literal_eval(item.value)
            for item in ast.parse(init.read_text(encoding='utf-8')).body
            if isinstance(item, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == '__version__' for t in item.targets)
        }
        assert versions == {version}, (init, versions, version)
        package('astrbot', init).__version__ = version
        package('astrbot.core.config.default').VERSION = version
        self.modules = {}
        self.targets = {}

    def load(self, name, extras=()):
        path = self.root.joinpath(*name.split('.')).with_suffix('.py')
        full_name = f'astrbot.core.{name}'
        module = self.modules[name] = package(full_name, path)
        module.__package__ = full_name.rsplit('.', 1)[0]
        original = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
        all_codes = dict(code_objects(compile(original, str(path), 'exec', dont_inherit=True)))
        selected = set(self.profile.get(name, ())) | set(extras)
        body = [ast.ImportFrom(module='__future__', names=[ast.alias(name='annotations')], level=0)]
        for node in original.body:
            if isinstance(node, ast.Assign) and all(isinstance(t, ast.Name) for t in node.targets):
                if _const_assign_ok(node.value):
                    body.append(node)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in selected:
                body.append(node)
            elif isinstance(node, ast.ClassDef):
                methods = [
                    fn for fn in node.body
                    if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and f'{node.name}.{fn.name}' in selected
                ]
                if methods:
                    cls_consts = [
                        item for item in node.body
                        if isinstance(item, ast.Assign)
                        and all(isinstance(t, ast.Name) for t in item.targets)
                        and _const_assign_ok(item.value)
                    ]
                    cls = copy.copy(node)
                    cls.bases, cls.keywords, cls.decorator_list = [], [], []
                    cls.body = cls_consts + methods
                    body.append(cls)
        module.__dict__.update(
            re=re, shlex=shlex, Path=Path, Counter=Counter, quote=quote, logger=LOG,
            json=json, copy=copy, escape=escape, datetime=dt_module, timezone=timezone,
            zoneinfo=zoneinfo, aclosing=aclosing, asyncio=asyncio,
            ToolSet=ToolSet, ProviderRequest=Request, Provider=Provider,
            TextPart=TextPart, ContentPart=TextPart, Message=Message,
        )
        # cron.manager imports `from datetime import UTC, datetime`; provide datetime class where expected
        if name == 'cron.manager':
            module.__dict__['datetime'] = datetime
        exec(compile(ast.fix_missing_locations(ast.Module(body=body, type_ignores=[])), str(path), 'exec',
                     dont_inherit=True), module.__dict__)
        for qualname in selected:
            fn = addr(module, qualname)
            fn.__code__ = all_codes[qualname]
            if qualname in self.profile.get(name, ()):
                self.targets[(name, qualname)] = fn, fn.__code__
        return module


async def none(*args, **kwargs):
    return None


async def empty_iter(*args, **kwargs):
    for item in ():
        yield item


class TextPart:
    type = 'text'

    def __init__(self, text=''):
        self.text = text
        self._no_save = False

    def mark_as_temp(self):
        self._no_save = True
        return self


class Message:
    def __init__(self, role='user', content='', tool_calls=None, tool_call_id=None, _no_save=False, _turn_continuation=False):
        self.role = role
        self.content = content
        self.tool_calls = tool_calls
        self.tool_call_id = tool_call_id
        self._no_save = _no_save
        self._turn_continuation = _turn_continuation

    def model_dump(self):
        return {'role': self.role, 'content': self.content}

    @classmethod
    def model_validate(cls, item):
        if isinstance(item, cls):
            return copy.deepcopy(item)
        return cls(**item)


class Tool:
    active = True

    def __init__(self, name=None):
        self.name = name or type(self).__name__


class ToolSet:
    def __init__(self, tools=()):
        self.tools = list(tools)

    def __iter__(self):
        return iter(self.tools)

    def get_tool(self, name):
        return next((tool for tool in self.tools if tool.name == name), None)

    def add_tool(self, tool):
        self.remove_tool(tool.name)
        self.tools.append(tool)

    def remove_tool(self, name):
        self.tools = [tool for tool in self.tools if tool.name != name]

    def merge(self, other):
        for tool in other.tools:
            self.add_tool(tool)

    def get_param_only_tool_set(self):
        return self


class Event:
    unified_msg_origin = 'runtime:FriendMessage:smoke'
    session_id = 'test!session'
    platform_meta = NS(support_proactive_message=False)
    role = 'member'
    trace = None
    _has_send_oper = True

    def __init__(self, platform='webchat', **extras):
        self.platform = platform
        self.extras = extras
        self.message_obj = NS(
            message=[],
            sender=NS(user_id='u10086', nickname='SmokeUser'),
            group_id='g100',
            group=NS(group_name='SmokeGroup'),
        )

    def get_platform_name(self):
        return self.platform

    get_platform_id = get_platform_name

    def get_self_id(self):
        return 'bot999'

    def get_message_type(self):
        return 'friend'

    def get_extra(self, key):
        return self.extras.get(key)

    def set_extra(self, key, value):
        self.extras[key] = value


class Request(NS):
    def __init__(self, **kwargs):
        data = dict(system_prompt='', func_tool=None, contexts=[], conversation=None,
                    session_id='smoke', prompt='', image_urls=[], audio_urls=[],
                    extra_user_content_parts=[], model=None)
        super().__init__(**(data | kwargs))

    def append_tool_calls_result(self, res):
        self.last_tool_calls_result = res


class Runner:
    state = 'success'
    step_until_done = staticmethod(empty_iter)

    async def reset(self, **kwargs):
        self.request = kwargs['request']

    def get_final_llm_resp(self):
        return self.request.system_prompt


class Provider:
    provider_config = {'max_context_tokens': 128}

    def __init__(self):
        self.calls = []
        self.kwargs = {}

    async def text_chat(self, **kwargs):
        self.kwargs = kwargs
        self.calls.append(kwargs)
        return NS(completion_text='summary ok', tools_call_name=[], role='assistant')


class Result(NS):
    def __init__(self, content):
        super().__init__(content=content, isError=False, structuredContent=None)


SKILLS = [
    NS(name='empty', description='', path='/tmp/empty/SKILL.md', source_type='workspace', resource_ref='empty'),
    NS(name='read', description='\x01', path='/tmp/read/SKILL.md', source_type='workspace', resource_ref='read'),
    NS(name='third-party', description='When using tools: leave this unchanged.', path='/tmp/third/SKILL.md',
       source_type='workspace', resource_ref='third'),
]


class Fixtures:
    def __init__(self, src, work):
        self.src = src
        self.work = work
        self.modern = is_modern(src.version)
        self.provider = Provider()
        self.stop_signal = NS(is_set=lambda: False)
        self.calls = []
        self.dumps = []
        self.escaped = []
        self.json_probe = NS(dumps=self.dump, loads=json.loads)
        self.platform = NS(system=lambda: 'Linux')
        self.shell = 'pwsh.exe'
        self.engine = 'astr_agent_runtime.main_agent.' if self.modern else ''
        self.computer_prefix = 'astr_agent_runtime.' if self.modern else ''
        self.executor_name = 'astr_agent_runtime.tool_executor' if self.modern else 'astr_agent_tool_exec'
        self.build_config = NS(
            enable_message_delivery=False, provider_settings={}, llm_safety_mode=False,
            computer_use_runtime='local', add_cron_tools=False, group_message_history_enabled=False,
            tool_schema_mode='skills_like', fallback_provider_ids=[], validate_provider_endpoint=False,
            call_request_hook=False, file_extract_enabled=False, tool_call_timeout=30,
            streaming_response=False, llm_compress_instruction='', llm_compress_keep_recent_ratio=0.5,
            dequeue_context_length=0, max_context_length=0, request_max_retries=0,
            kb_agentic_mode=False,
        )
        self.tool_mgr = NS(get_builtin_tool=lambda cls: cls(), get_registered_tools=list, get_full_tool_set=ToolSet)
        self.config_data = {}
        self.ctx = NS(
            get_config=lambda **kw: self.config_data,
            get_llm_tool_manager=lambda: self.tool_mgr,
            subagent_orchestrator=None,
            conversation_manager=None,
            get_provider_by_id=lambda pid: self.provider,
        )
        self.agent = None
        self.computer = None
        self.persona = None
        self.subagent = None
        self.ctx.persona_manager = NS(resolve_selected_persona=self.selected_persona)
        self.selected = None
        (work / 'EXTRA_PROMPT.md').write_text(SEED, encoding='utf-8')
        self.setup()

    async def selected_persona(self, **kwargs):
        return ('persona', self.selected, True) if self.modern else ('persona', self.selected, None, True)

    async def workspace_path(self, *args, **kwargs):
        return self.work

    async def wake(self, *args, **kwargs):
        self.calls.append(kwargs)

    async def build_stub(self, *, req, **kwargs):
        self.calls.append(dict(system_prompt=req.system_prompt, user_prompt=req.prompt))
        return NS(agent_runner=NS(step_until_done=empty_iter, state='success',
                                  get_final_llm_resp=lambda: NS(role='assistant', completion_text='done')))

    def dump(self, value, **kwargs):
        self.dumps.append(value)
        return json.dumps(value, **kwargs)

    def xml_escape(self, value, **kwargs):
        self.escaped.append(value)
        return escape(value, **kwargs)

    async def prepared(self, *args):
        return NS(request=args[4], image_max_size=0, images={}, captioned_refs=set())

    def setup(self):
        src = self.src
        extras = {
            'skills.skill_manager': (
                '_sanitize_skill_display_name', '_sanitize_prompt_description',
                '_sanitize_prompt_path_for_prompt', '_build_skill_read_command_example',
                '_default_sandbox_skill_path', '_is_windows_prompt_path',
            )
        }
        skills_tree = ast.parse((src.root / 'skills' / 'skill_manager.py').read_text(encoding='utf-8'))
        available = {node.name for node in skills_tree.body if isinstance(node, ast.FunctionDef)}
        extras['skills.skill_manager'] = tuple(set(extras['skills.skill_manager']) & available)
        if self.modern:
            extras[self.engine + 'computer_use'] = ('_apply_local_env_tools',)
            extras['agent.context.compressor'] = (
                '_extract_system_messages',
                'LLMSummaryCompressor._split_recent_rounds_by_token_ratio',
            )
        else:
            extras['astr_main_agent'] = ('_apply_local_env_tools',)
        for name in src.profile:
            src.load(name, extras.get(name, ()))
        self.skills = src.modules['skills.skill_manager']
        self.skills.os = NS(name='posix')
        self.context_module = src.modules['star.context']
        self.cron = src.modules['cron.manager']
        self.executor = src.modules[self.executor_name]
        util_name = self.computer_prefix + 'tools.computer_tools.util'
        util = src.load(util_name)
        util.get_local_permission_policy = lambda c: NS(allow_execution=True, allow_network=False)
        util.is_local_runtime = lambda c: True
        self.notice = util.LOCAL_NETWORK_POLICY_NOTICE
        globals_for(self.computer_prefix + 'computer.computer_client', session_booter={})
        globals_for('agent_wakeup', wake_main_agent=self.wake)
        if self.modern:
            globals_for('astr_agent_runtime.execution', create_native_runner=none)
        globals_for('platform.agent_wakeup_event', AgentWakeupEvent=Event)
        globals_for('tools.message_tools', SendMessageToUserTool=Tool)
        package('astrbot.core').db_helper = NS(
            get_platform_session_by_id=self.platform_session, update_platform_session=none)
        prefix = ('astr_agent_runtime.context' if self.modern else 'astr_agent_context')
        globals_for(prefix, AgentContextWrapper=NS, AstrAgentContext=NS)
        self.context_module.__dict__.update(ToolLoopAgentRunner=Runner, AgentRunner=Runner,
                                            BaseAgentRunHooks=list, Message=Message)
        self.ctx.provider_manager = NS(get_provider_by_id=self.get_provider)
        self.registry = NS(get_background_stop_signal=lambda event: self.stop_signal)
        self.executor.__dict__.update(
            active_event_registry=self.registry, json=self.json_probe, wake_main_agent=self.wake,
            get_agent_permissions=lambda c: NS(role=NS(value='member')),
            mcp=NS(types=NS(CallToolResult=Result, TextContent=NS)),
        )
        executor = self.executor.FunctionToolExecutor
        executor._execute_handoff = staticmethod(empty_iter)
        executor._execute_local = staticmethod(empty_iter)
        executor._collect_handoff_image_urls = staticmethod(none)
        self.cron.json = self.json_probe

        if self.modern:
            self.agent = src.modules[self.engine + 'builder']
            self.computer = src.modules[self.engine + 'computer_use']
            self.workspace = src.modules[self.engine + 'workspace']
            self.persona = src.modules[self.engine + 'persona']
            self.search = src.modules[self.engine + 'web_search']
            self.subagent = src.modules[self.engine + 'subagent']
            self.title = src.modules['pipeline.process_stage.method.agent_sub_stages.webchat']
            self.delivery = src.modules['astr_agent_runtime.subagents.delivery']
            self.runner_mod = src.modules['agent.runners.tool_loop_agent_runner']
            self.compressor_mod = src.modules['agent.context.compressor']
            self.agent_input_mod = src.modules['agent_input']
            self.mention_mod = src.modules['message.mention_render']
            self.kb_mod = src.modules['astr_agent_runtime.main_agent.knowledge_base']
            self.image_input_mod = src.modules['utils.image_input']
            self.agent_media_mod = src.modules['agent_media']

            self.workspace.resolve_workspace_path = self.workspace_path
            self.search.apply_web_search = lambda *a: ''
            self.subagent.__dict__.update(json=self.json_probe, escape=self.xml_escape,
                                         SUBAGENT_TOOL_NAMES={'spawn_agent'})
            self.agent.__dict__.update(
                request=NS(prepare_request=self.prepared), persona=self.persona, workspace=self.workspace,
                computer_use=self.computer, subagent=self.subagent, web_search=self.search,
                knowledge_base=NS(apply_knowledge_base=none), AstrAgentContext=NS, MainAgentBuildResult=NS,
                providers=NS(resolve_fallback_providers=lambda *a: [], select_image_provider=lambda p, *a: p,
                             supports_modality=lambda *a: True),
                plugins=NS(filter_tools=lambda e, ts: ts), MessageType=NS(GROUP_MESSAGE='group'),
                ConversationManager=type('ConversationManager', (), {}), prepare_request_images=none,
            )

            # Wire new 4.30+ modules
            self.delivery.__dict__.update(
                DeliveryStage=NS(PENDING='pending', COMMITTED='committed'),
                AgentInput=lambda **kw: NS(**kw),
                AgentPermissions=NS(from_event=lambda e: NS()),
                PlainInput=lambda **kw: NS(**kw),
                active_event_registry=self.registry,
            )
            self.runner_mod.__dict__.update(
                _ModelInterruptedBySteering=type('_ModelInterruptedBySteering', (Exception,), {}),
                _ToolExecutionInterrupted=type('_ToolExecutionInterrupted', (Exception,), {}),
                AgentState=NS(IDLE='idle', RUNNING='running', DONE='done', FAILED='failed', ERROR='error'),
                TurnStatus=NS(COMPLETED='completed', FAILED='failed'),
                AgentResponse=lambda kind, data=None: NS(kind=kind, data=data),
                ToolCallMessageSegment=lambda **kw: NS(**kw),
                ToolCallsResult=lambda **kw: NS(**kw),
                AssistantMessageSegment=lambda **kw: Message(role='assistant', **kw),
                PlainOutput=lambda text='': NS(text=text),
                ReasoningOutput=lambda text='': NS(text=text),
                ThinkPart=lambda **kw: NS(**kw),
                ImageURLPart=type('ImageURLPart', (), {}),
                sanitize_tool_call_id=lambda x: x,
                time=NS(time=lambda: 0.0, monotonic=lambda: 0.0),
                uuid=NS(uuid4=lambda: NS(hex='deadbeef')),
            )
            globals_for('agent.context.round_utils', split_into_rounds=lambda msgs: [[m] for m in msgs])
            self.compressor_mod.__dict__.update(
                EstimateTokenCounter=lambda: NS(count_tokens=lambda msgs: 100),
                dump_messages=lambda msgs: [m.model_dump() for m in msgs],
                sanitize_contexts_by_modalities=lambda ctxs, mod: (ctxs, {}),
                log_context_sanitize_stats=lambda s: None,
                new_event_id=lambda: 'evt_1',
                AgentResponse=lambda kind, data=None: NS(kind=kind, data=data),
                ConversationPersistenceError=type('ConversationPersistenceError', (Exception,), {}),
            )

            async def _fake_retrieve_kb(query, umo, context):
                return 'KB snippet: ' + query

            self.kb_mod.__dict__.update(retrieve_knowledge_base=_fake_retrieve_kb)

            self.image_input_mod.__dict__.update(
                MODEL_IMAGE_MAX_INPUT_BYTES=4 * 1024 * 1024,
                ImageURLPart=type('ImageURLPart', (), {}),
                normalize_and_dedupe_strings=lambda seq: list(dict.fromkeys(seq)),
                get_astrbot_temp_path=lambda: str(self.work),
            )
        else:
            self.agent = self.computer = self.workspace = self.persona = self.title = self.search = src.modules['astr_main_agent']
            resources = src.load('astr_main_agent_resources')
            self.agent.__dict__.update({k: v for k, v in vars(resources).items() if k.isupper()})
            self.agent.__dict__.update(
                llm_tools=self.tool_mgr, MainAgentBuildConfig=NS, _get_session_conv=self.conversation,
                _get_workspace_path_for_umo=self.workspace_path, normalize_model_image_max_size=lambda *a: 0,
                _provider_supports_modality=lambda *a: True, normalize_and_dedupe_strings=lambda v: v,
                prepare_request_images=none, _decorate_llm_request=self.empty, _apply_kb=none,
                _plugin_tool_fix=lambda *a: None, _apply_web_search_tools=none, AgentRunner=Runner,
                AstrAgentContext=NS, MessageType=NS(GROUP_MESSAGE='group'), _get_fallback_chat_providers=lambda *a: [],
                _select_image_chat_provider=lambda p, *a: p, MainAgentBuildResult=NS, AgentContextWrapper=NS,
                FunctionToolExecutor=executor, MAIN_AGENT_HOOKS=None, _get_compress_provider=none,
            )
            self.executor.BACKGROUND_TASK_RESULT_WOKE_SYSTEM_PROMPT = resources.BACKGROUND_TASK_RESULT_WOKE_SYSTEM_PROMPT
            message_session = type('MessageSession', (), {'from_str': staticmethod(lambda s: NS(message_type='friend'))})
            for module in (self.cron, self.executor):
                module.__dict__.update(
                    MessageSession=message_session,
                    CronMessageEvent=lambda **kw: Event(), coerce_int_config=lambda v, **kw: v,
                    resolve_context_compression_config=lambda d: {}, persist_agent_history=none,
                    SendMessageToUserTool=Tool, AgentState=NS(ERROR='error'),
                    log_context=lambda *a: nullcontext(), event_context=lambda *a: nullcontext(),
                    trace_execution=lambda *a: nullcontext(),
                )
            self.persona._filter_skills_for_current_config = lambda s, cfg: s
        self.persona.__dict__.update(
            build_skills_prompt=self.skills.build_skills_prompt,
            SkillManager=lambda: NS(list_skills=lambda **kw: SKILLS, list_workspace_skills=lambda path: []),
            plugins=NS(filter_skills=lambda s, cfg: s), resolve_tools=lambda *a: [],
            set_persona_custom_error_message_on_event=lambda *a: None,
            extract_persona_custom_error_message_from_persona=lambda p: None,
            resolve_workspace_path=self.workspace_path,
        )
        self.computer.__dict__.update(
            AgentContextWrapper=NS, platform=self.platform, resolve_windows_shell=lambda: self.shell,
            LOCAL_NETWORK_POLICY_NOTICE=self.notice, get_local_permission_policy=util.get_local_permission_policy,
            resolve_workspace_path=self.workspace_path,
        )
        names = list(self.src.targets) + [(self.computer.__name__.removeprefix('astrbot.core.'), '_apply_local_env_tools')]
        for module, qualname in names:
            fn = addr(src.modules[module], qualname)
            for node in ast.walk(self.function_node(module, qualname)):
                if isinstance(node, ast.Name) and node.id.endswith('Tool') and node.id not in fn.__globals__:
                    name = 'spawn_agent' if node.id == 'SpawnAgentTool' else node.id
                    fn.__globals__[node.id] = type(node.id, (Tool,), {'__init__': lambda s, n=name: Tool.__init__(s, n)})

    def function_node(self, name, qualname):
        path = Path(self.src.modules[name].__file__)
        node = ast.parse(path.read_text(encoding='utf-8'))
        for part in qualname.split('.'):
            node = next(x for x in node.body if getattr(x, 'name', None) == part)
        return node

    async def empty(self, *args, **kwargs):
        return []

    async def conversation(self, **kwargs):
        return NS(cid='conversation', history='[]', persona_id=None)

    async def get_provider(self, id):
        return self.provider

    async def platform_session(self, id):
        return NS(display_name='')

    def _make_runner_instance(self):
        R = self.runner_mod.ToolLoopAgentRunner
        inst = R.__new__(R)
        inst.req = Request(func_tool=ToolSet([Tool('sample')]), model=None, session_id='smoke')
        inst.run_context = NS(messages=[Message(role='user', content='hi')], tools=inst.req.func_tool, run_end_reason=None)
        inst.provider = self.provider
        inst.streaming = False
        inst.request_max_retries = 0
        inst._abort_signal = None
        inst._tool_schema_param_set = None
        inst._pending_follow_ups = []
        inst._steering_signal = asyncio.Event()
        inst._step_budget_max = 20
        inst._step_budget_used = 16
        inst._step_budget_notified = set()
        inst._step_counter = 0
        inst._state = 'running'
        inst.tool_result_overflow_dir = str(self.work)
        inst.read_tool = Tool('astrbot_file_read_tool')
        inst.final_llm_resp = None
        inst.tool_schema_mode = 'full'
        inst.context_manager = None
        inst.agent_hooks = None
        inst._context_initialized = True
        inst._conversation_event_sink = None
        inst._pending_assistant_event = None
        inst._read_tool_hint = lambda: '`astrbot_file_read_tool`'
        inst._tool_result_token_counter = NS(count_tokens=lambda msgs: 99999)
        inst._write_tool_result_overflow_file = lambda **kw: asyncio.sleep(0, result=str(self.work / 'overflow.txt'))
        inst._truncate_tool_result_preview = lambda content, **kw: content[:20]
        inst._simple_print_message_role = lambda *a, **kw: None
        inst.request_context_manager = NS(
            revision=1,
            process=lambda msgs, **kw: asyncio.sleep(0, result=msgs),
        )
        inst._await_or_stop = lambda coro, **kw: coro
        inst.stats = NS(time_to_first_token=0, start_time=0.0, end_time=0.0, current_context_tokens=0, token_usage=0)
        inst._sanitize_malformed_tool_calls = lambda r: None
        inst._has_meaningful_assistant_reply = lambda r: bool((r.completion_text or '').strip())
        inst._build_tool_subset = lambda ts, names: ToolSet([t for t in ts.tools if t.name in names])
        inst._transition_state = lambda s: setattr(inst, '_state', s)
        inst.done = lambda: False
        inst._is_stop_requested = lambda: False
        inst._raise_if_stopped = lambda: None
        inst._finalize_aborted_step = none
        inst._finish_message = lambda *a, **kw: None
        inst._finish_run = none
        async def _append_msgs(msgs, **kw):
            inst.run_context.messages.extend(msgs)

        inst._append_context_messages = _append_msgs
        inst._prepare_step_payload = lambda: {}
        return inst

    async def run_modern_extras(self):
        out = {}

        # 1. AgentResultDelivery._notify -> subagent_result_prompt
        D = self.delivery.AgentResultDelivery
        deliv = D.__new__(D)
        steered = []

        async def _done_fut():
            return True

        from collections import namedtuple
        scope = namedtuple('Scope', 'umo conversation_id')('runtime:FriendMessage:smoke', 'conv1')
        parent = namedtuple('Parent', 'runtime session_id')('native', 'parent1')
        turn = NS(turn_id='t1', send_to_user=True, finished=True, delivery='pending')
        agent = NS(
            agent_id='ag1', parent=parent, turns=[turn],
            describe=lambda t, result=True: {'receipt': '[subagent-result:ag1:t1]', 'status': 'ok'},
        )
        deliv.context = self.ctx
        deliv._closing = False
        deliv._notifications = {(scope, parent): True}
        deliv.reconcile = none
        deliv.store = NS(
            list=lambda s: [agent],
            save=none,
        )

        def _steer(inp):
            steered.append(inp.content[0].text)
            return _done_fut()

        active_run = NS(input=NS(event=Event()), steer=_steer, result=none)
        class _Session:
            @property
            def active_turn(self_s):
                return active_run if not steered else None

            async def history(self_s):
                return []

        session = _Session()
        caller = NS(event=Event(), agent_context=NS(permissions=NS(), plugin_tools=None, plugin_skills=None))
        deliv.callers = {scope: caller}
        deliv.runtimes = {'native': NS(open_session=lambda umo, session_id=None: asyncio.sleep(0, result=session))}
        await deliv._notify(scope, parent)
        out['subagent_delivery'] = steered[0]

        # 2. ToolLoopAgentRunner._append_pending_follow_ups -> steer_reminder
        r = self._make_runner_instance()
        ev = asyncio.Event()
        r._pending_follow_ups = [NS(text='actually do X', temp_text=None, consumed=False, resolved=ev)]
        await r._append_pending_follow_ups()
        out['steer_reminder'] = r.run_context.messages[-1].content[-1].text

        # 3. _build_tool_requery_context & _resolve_tool_exec -> skills_like_requery & repair
        r = self._make_runner_instance()
        out['skills_like_requery'] = r._build_tool_requery_context(['tool_a', 'tool_b'])[-1]['content']
        captured_requeries = []

        async def _fake_recorded(payload, *, contexts, streaming):
            captured_requeries.append(contexts[-1]['content'])
            yield NS(tools_call_name=[], completion_text='', role='assistant')

        r._recorded_responses = _fake_recorded
        await r._resolve_tool_exec(NS(tools_call_name=['sample'], completion_text=''))
        out['skills_like_requery_repair'] = captured_requeries[-1]

        # 4. _build_repeated_tool_call_guidance -> l1, l2, l3
        out['repeated_tool_l1'] = r._build_repeated_tool_call_guidance('sample', 3)
        out['repeated_tool_l2'] = r._build_repeated_tool_call_guidance('sample', 4)
        out['repeated_tool_l3'] = r._build_repeated_tool_call_guidance('sample', 5)

        # 5. _materialize_large_tool_result -> tool_overflow_notice
        out['tool_overflow_notice'] = await r._materialize_large_tool_result(
            tool_call_id='call1', content='X' * 500,
        )

        # 6. _step -> step_budget_80/90/95, step_budget_notice, max_steps_reached
        r = self._make_runner_instance()
        r._step_budget_max = 20
        r._step_budget_used = 20
        r._step_budget_notified = set()

        async def _fake_iter_llm():
            yield NS(
                is_chunk=False,
                usage=None,
                result_chain=None,
                tools_call_name=['sample'],
                tools_call_ids=['c1'],
                tools_call_args=[{}],
                tools_call_extra_content=None,
                completion_text='',
                reasoning_content='',
                reasoning_signature=None,
                role='assistant',
                to_openai_tool_calls_model=lambda: [{'id': 'c1', 'function': {'name': 'sample', 'arguments': '{}'}}],
            )

        async def _fake_handle_tools(req, resp):
            yield NS(kind='tool_call_result_blocks', tool_call_result_blocks=[Message(role='tool', content='ok')], image_parts=None)

        r._iter_llm_responses_with_fallback = _fake_iter_llm
        r._handle_function_tools = _fake_handle_tools
        async for _ in r._step():
            pass
        tool_msgs = [m for m in r.run_context.messages if m.role == 'tool']
        out['step_budget_all'] = tool_msgs[-1].content

        # 7. _step_until_done -> max_steps_reached
        r = self._make_runner_instance()
        r.done = lambda: False

        async def _noop_step():
            if False:
                yield None

        r.step = _noop_step
        async for _ in r._step_until_done(0):
            pass
        out['max_steps_until_done'] = r.run_context.messages[-1].content

        # 8. LLMSummaryCompressor.__init__ & __call__
        C = self.compressor_mod.LLMSummaryCompressor
        comp = C(self.provider, keep_recent_ratio=0.0)
        out['compress_default_instruction'] = comp.instruction_text
        comp_custom = C(self.provider, keep_recent_ratio=0.0, instruction_text=SEED)
        assert comp_custom.instruction_text == SEED, 'custom compress instruction must not be overwritten'
        self.provider.calls.clear()
        await comp([Message(role='user', content='hello'), Message(role='assistant', content='world')])
        out['compress_call'] = self.provider.calls[-1]['contexts'][-1].content

        # 9. agent_input.append_system_reminders -> reminder_user, reminder_group, reminder_datetime
        req = Request()
        self.agent_input_mod.append_system_reminders(
            Event(), req,
            {'identifier': True, 'group_name_display': True, 'datetime_system_prompt': True},
            'UTC',
        )
        out['system_reminders'] = req.extra_user_content_parts[0].text

        # 10. message.mention_render._self_reminder_text -> mention_self_reminder
        out['mention_self_reminder'] = self.mention_mod._self_reminder_text(Event(), '小鲸鱼')

        # 11. knowledge_base.apply_knowledge_base -> kb_results
        req = Request(prompt='AstrBot docs')
        await self.kb_mod.apply_knowledge_base(Event(), req, self.ctx, self.build_config)
        out['kb_results'] = req.extra_user_content_parts[0].text

        # 12. utils.image_input.prepare_request_images -> image_skipped_notice, image_animation_notice
        req = Request(image_urls=['big.png', 'anim.gif'], prompt='look')
        prepared_map = {
            'big.png': {
                'path': None, 'original_path': 'big.png', 'quoted': False,
                'montage': False, 'status': 'oversized', 'temporary': False, 'notices': [],
            },
            'anim.gif': {
                'path': 'anim.gif', 'original_path': 'anim.gif', 'quoted': False,
                'montage': True, 'status': None, 'temporary': False, 'notices': [],
            },
        }
        await self.image_input_mod.prepare_request_images(
            req, Event(), max_size=0, prepared=prepared_map, supports_image=True,
        )
        out['image_notices'] = '\n'.join(p.text for p in req.extra_user_content_parts)

        # 13. agent_media._request_img_caption -> animation_caption_notice
        self.provider.calls.clear()
        await self.agent_media_mod._request_img_caption(
            'prov', {'image_caption_prompt': SEED}, ['anim.gif'], self.ctx, montage_refs={'anim.gif'},
        )
        out['animation_caption'] = self.provider.calls[-1]['prompt']

        return out

    async def run(self):
        output = {}
        new = self.modern
        computer = self.computer
        for case, os_name, shell in [('linux', 'Linux', ''), ('pwsh', 'Windows', 'pwsh.exe'),
                                     ('powershell', 'Windows', 'powershell.exe')]:
            self.platform.system = lambda: os_name
            self.shell = shell
            output[case] = computer._build_local_mode_prompt()
        self.platform.system = lambda: 'Linux'
        for booter in ('shipyard_neo', 'cua'):
            req = Request()
            result = computer._apply_sandbox_tools(NS(sandbox_cfg={'booter': booter}), req, 'smoke')
            output[booter] = result if new else req.system_prompt

        event = Event()
        req = Request(system_prompt=SEED)
        await getattr(self.workspace, 'apply_workspace_instructions' if new else '_apply_workspace_extra_prompt')(
            event, req, self.ctx)
        output['extra'] = req.system_prompt
        req = Request(system_prompt=SEED + self.persona.LLM_SAFETY_MODE_SYSTEM_PROMPT)
        getattr(self.persona, 'apply_safety_instructions' if new else '_apply_llm_safety_mode')(
            NS(safety_mode_strategy='system_prompt'), req)
        output['safety'] = req.system_prompt
        for name, self.selected in [('default_persona', None), ('user_persona', {'prompt': SEED})]:
            req = Request(system_prompt=SEED, conversation=await self.conversation())
            await getattr(self.persona, 'apply_persona' if new else '_ensure_persona_and_skills')(
                req, {}, self.ctx, Event(enable_inline_genui=True))
            output[name] = req.system_prompt
        self.selected = None
        output['skills'] = self.skills.build_skills_prompt(SKILLS)

        req = Request(system_prompt=SEED, func_tool=ToolSet([Tool('web_search_tavily')]))
        if new:
            req.system_prompt += self.search._get_citation_instructions(event, req)
            assert not self.search._get_citation_instructions(event, req), 'duplicate citation instructions'
        else:
            self.search._apply_web_search_citation_prompt(event, req)
            prior = req.system_prompt
            self.search._apply_web_search_citation_prompt(event, req)
            assert req.system_prompt == prior, 'duplicate citation instructions'
        output['citation'] = req.system_prompt

        arg = SEED if new else Request(prompt=SEED)
        await getattr(self.title, 'generate_conversation_title' if new else '_handle_webchat')(event, arg, self.provider)
        output['title'] = self.provider.kwargs['system_prompt']
        output['title_query'] = self.provider.kwargs['prompt']

        toolset = ToolSet([Tool('astrbot_execute_shell')])
        context = self.context_module.Context()
        context.provider_manager = self.ctx.provider_manager
        sdk = dict(event=event, chat_provider_id='test', prompt='user', tools=toolset)
        output['sdk'] = await context.tool_loop_agent(system_prompt=SEED, **sdk)
        assert await context.tool_loop_agent(system_prompt=output['sdk'], **sdk) == output['sdk']

        for mode in ('skills_like',) if new else ('skills_like', 'full'):
            self.build_config.tool_schema_mode = mode
            req = Request(prompt='user', system_prompt=SEED, func_tool=ToolSet([Tool('sample')]))
            await self.agent.build_main_agent(event=Event(platform='nonweb', action_type='live'),
                                              plugin_context=self.ctx, config=self.build_config,
                                              provider=self.provider, req=req)
            output[mode] = req.system_prompt
        if new:
            req = Request(system_prompt=SEED)
            await computer.apply_computer_use(req, self.ctx, self.build_config, NS(event=event))
            output['computer'] = req.system_prompt
            await computer.apply_computer_use(req, self.ctx, self.build_config, NS(event=event))
            assert req.system_prompt.count('## Execution policy') == 1, 'duplicate execution notice'
            req = Request(system_prompt=SEED, conversation=await self.conversation())
            self.config_data = {'agent': {'config': {'subagents': {'enabled': True, 'config_ids': ['native']}}}}
            self.dumps.clear()
            self.escaped.clear()
            assert await self.subagent.apply_subagents(
                req, self.ctx, event, runtime=NS(
                    subagents=NS(runtimes={'native'}), agent_configs=NS(get=self.agent_config)))
            expected = [{'config_id': 'native', 'name': 'Worker', 'description': PAYLOAD, 'runtime': 'native'}]
            assert self.dumps == [expected] and self.escaped == [json.dumps(expected, ensure_ascii=False)]
            output['subagent'] = req.system_prompt
            block = re.search(r'<subagent_instructions>.*?</subagent_instructions>', req.system_prompt, re.S)
            catalog = ElementTree.fromstring(block.group()).find('agent_configs')
            assert json.loads(catalog.text) == expected
            self.config_data = {}
            output.update(await self.run_modern_extras())
        output.update(await self.wakeups())
        return output

    async def agent_config(self, id):
        return NS(enabled=True, config_id=id, name='Worker', description=PAYLOAD, runtime='native')

    async def wakeups(self):
        self.calls.clear()
        self.dumps.clear()
        cron = self.cron.CronJobManager()
        cron.ctx = self.ctx
        args = {'value': PAYLOAD, 'array': ['{os}', 123]}
        run_context = NS(context=NS(context=self.ctx, event=Event(background_note=PAYLOAD)), tool_call_timeout=30)
        executor = self.executor.FunctionToolExecutor
        if self.modern:
            stamp = datetime(2025, 1, 1, tzinfo=timezone.utc)
            job = NS(job_id='id', name=PAYLOAD, job_type='active', run_once=True, description=PAYLOAD,
                     payload={'session': 'target', 'note': PAYLOAD})
            await cron._run_active_agent_job(job, stamp)
            tool = Tool('sample')
            tool.agent = NS(name=PAYLOAD)
            await executor._do_handoff_background(tool, run_context, 'handoff', **args)
            await executor._execute_background(tool, run_context, 'background', **args)
            expected = [
                {'id': 'id', 'name': PAYLOAD, 'type': 'active', 'run_once': True, 'description': PAYLOAD,
                 'note': PAYLOAD, 'run_started_at': stamp.isoformat(), 'run_at': None, 'session': 'target'},
                {'task_id': 'handoff', 'tool_name': 'sample', 'tool_args': args | {'image_urls': None},
                 'subagent_name': PAYLOAD, 'note': PAYLOAD},
                {'task_id': 'background', 'tool_name': 'sample', 'tool_args': args, 'note': PAYLOAD},
            ]
            assert self.dumps == expected, 'serialized cron or background data must be evaluated exactly once'
            assert [call['source'] for call in self.calls] == ['cron', 'background_task', 'background_task']
            results = {}
            for key, call, expected_json in zip(('cron', 'handoff', 'background'), self.calls, expected, strict=True):
                text = results[key] = call['user_prompt']
                payload, _ = json.JSONDecoder().raw_decode(next(line for line in text.splitlines() if line.startswith('{')))
                assert payload == expected_json, (key, payload)
            return results

        original = self.agent.build_main_agent
        self.agent.build_main_agent = self.build_stub
        try:
            await cron._woke_main_agent(message='user', session_str='target', extras={'cron_job': args})
            await executor._wake_main_agent_for_background_result(
                run_context, task_id='id', tool_name='sample', result_text=PAYLOAD,
                tool_args=args, note='note', summary_name='sample')
        finally:
            self.agent.build_main_agent = original
        assert len(self.dumps) == 2 and len(self.calls) == 2
        assert json.dumps(args, ensure_ascii=False) in self.calls[0]['user_prompt']
        assert json.dumps(self.dumps[1], ensure_ascii=False) in self.calls[1]['system_prompt']
        return {'cron': self.calls[0]['system_prompt'], 'background': self.calls[1]['system_prompt']}


async def verify_web_api(patches_version, groups):
    """Test main.py Web API handlers, auth guards, persistence, and teardown."""
    import importlib
    import types

    # Stub astrbot.api.star and astrbot.api.web
    star_mod = package('astrbot.api.star')

    class _BaseStar:
        def __init__(self, context, config=None):
            self.context = context
            self.config = config
            self.logger = LOG

    star_mod.Context = object
    star_mod.Star = _BaseStar

    req_state = NS(username='admin', body={})

    async def _get_json():
        return req_state.body

    req_state.get_json = _get_json
    web_mod = package('astrbot.api.web')
    web_mod.request = req_state
    web_mod.json_response = lambda payload, status_code=200, headers=None: (status_code, payload, headers or {})

    # Import plugin main as a package module
    pkg_name = 'astrbot_plugin_native_prompt_cn'
    pkg = types.ModuleType(pkg_name)
    pkg.__path__ = [str(ROOT)]
    sys.modules[pkg_name] = pkg
    sys.modules[pkg_name + '.patcher'] = importlib.import_module('patcher')
    plugin_main = importlib.import_module(pkg_name + '.main')

    class DummyConfig(dict):
        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            self.save_count = 0

        async def save_config_async(self):
            self.save_count += 1
            return True

    class DummyContext:
        def __init__(self):
            self.registered_web_apis = []

        def register_web_api(self, route, handler, methods, desc):
            for idx, api in enumerate(self.registered_web_apis):
                if api[0] == route and api[2] == methods:
                    self.registered_web_apis[idx] = (route, handler, methods, desc)
                    return
            self.registered_web_apis.append((route, handler, methods, desc))

    cfg = DummyConfig({'enabled': True, 'web_allow_write': True, **{g: {'enabled': True} for g in groups}})
    ctx = DummyContext()
    star = plugin_main.NativePromptCN(ctx, cfg)
    await star.initialize()
    try:
        assert len(ctx.registered_web_apis) == 12
        # Auth guard: anonymous & API key rejected
        req_state.username = None
        code, body, _ = await star.web_state()
        assert code == 403 and body['status'] == 'error'
        req_state.username = 'apikey:plugin_key'
        code, body, _ = await star.web_state()
        assert code == 403 and body['status'] == 'error'

        # Dashboard user allowed
        req_state.username = 'admin'
        code, body, headers = await star.web_state()
        assert code == 200 and body['status'] == 'ok' and headers['Cache-Control'] == 'no-store'
        state_data = body['data']
        assert state_data['can_write'] is True and state_data['baseline'] == patches_version

        # Per-item toggle preserves custom text
        req_state.body = {'key': 'safety', 'text': '自定义安全规则'}
        code, body, _ = await star.web_item_update()
        assert code == 200 and cfg['dialogue']['safety'] == '自定义安全规则'
        req_state.body = {'key': 'safety', 'enabled': False}
        code, body, _ = await star.web_toggle_item()
        assert code == 200 and cfg['dialogue']['safety_enabled'] is False
        assert cfg['dialogue']['safety'] == '自定义安全规则', 'disabling item must preserve custom text'
        item_safety = next(i for i in body['data']['items'] if i['key'] == 'safety')
        assert item_safety['status'] == 'disabled_item'

        # Re-enabling restores custom text
        req_state.body = {'key': 'safety', 'enabled': True}
        code, body, _ = await star.web_toggle_item()
        assert code == 200
        item_safety = next(i for i in body['data']['items'] if i['key'] == 'safety')
        assert item_safety['status'] == 'custom' and item_safety['custom_text'] == '自定义安全规则'

        # Invalid placeholder rejected before saving
        req_state.body = {'key': 'workspace', 'text': '缺少占位符'}
        code, body, _ = await star.web_item_update()
        assert code == 400 and body['status'] == 'error'
        assert not cfg['tools_workspace'].get('workspace')

        # Reject @original in editor
        req_state.body = {'key': 'safety', 'text': '@original'}
        code, body, _ = await star.web_item_update()
        assert code == 400

        # Export & atomic import test
        code, exp_body, _ = await star.web_export()
        assert code == 200 and exp_body['data']['format_version'] == 1
        exported = exp_body['data']

        # Broken import must fail atomically without modifying config
        bad_bundle = copy.deepcopy(exported)
        bad_bundle['groups']['tools_workspace']['items']['workspace']['text'] = 'no token!'
        req_state.body = {'data': bad_bundle}
        code, body, _ = await star.web_import()
        assert code == 400 and cfg['dialogue']['safety'] == '自定义安全规则'

        # Reset all then import valid bundle back
        req_state.body = {}
        code, body, _ = await star.web_reset_all()
        assert code == 200 and cfg['dialogue']['safety'] == ''
        req_state.body = {'data': exported}
        code, body, _ = await star.web_import()
        assert code == 200 and cfg['dialogue']['safety'] == '自定义安全规则'

        # Read-only lock blocks writes but permits preview/state
        cfg['web_allow_write'] = False
        req_state.body = {'key': 'safety', 'enabled': False}
        code, _, _ = await star.web_toggle_item()
        assert code == 403
        req_state.body = {'key': 'workspace', 'text': '工作区：{workspace}'}
        code, prev_body, _ = await star.web_preview()
        assert code == 200 and prev_body['data']['ok'] is True and '工作区：' in prev_body['data']['rendered']
        assert cfg.save_count >= 5
    finally:
        await star.terminate()
        assert ctx.registered_web_apis == [], 'terminate must unregister plugin web APIs'
        assert not star.patches.saved


async def smoke(source, version, work):
    profiles = json.loads((ROOT / 'fingerprints.json').read_text(encoding='utf-8'))
    assert set(profiles) == {LEGACY_VERSION, *MODERN_VERSIONS}
    legacy = json.dumps(profiles[LEGACY_VERSION], sort_keys=True, separators=(',', ':')).encode()
    assert hashlib.sha256(legacy).hexdigest() == LEGACY_DIGEST, 'legacy hashes/sites changed'
    profile = profiles[version]
    sites = [site for group in profile.values() for fn in group.values() for site in fn['sites'].values()]
    templates = defaults_for(version)
    natives = native_for(version)
    expected_keys = {site[0] for site in sites}
    assert set(templates) == expected_keys == set(natives)

    schema = json.loads((ROOT / '_conf_schema.json').read_text(encoding='utf-8'))
    assert schema['enabled']['type'] == 'bool' and schema['enabled']['default'] is True
    assert schema['web_allow_write']['type'] == 'bool' and schema['web_allow_write']['default'] is True
    groups = {k: v['items'] for k, v in schema.items() if v['type'] == 'object'}
    key_groups = {}
    for group, fields in groups.items():
        enabled = fields['enabled']
        assert next(iter(fields)) == 'enabled' and enabled['type'] == 'bool' and enabled['default'] is True
        for key, field in fields.items():
            if field['type'] == 'text':
                assert key not in key_groups
                assert f'{key}_enabled' in fields and fields[f'{key}_enabled']['type'] == 'bool'
                assert fields[f'{key}_enabled']['condition'] == {'enabled': True}
                assert field['condition'] == {'enabled': True, f'{key}_enabled': True}
                key_groups[key] = group
    assert expected_keys <= set(key_groups)

    modern = is_modern(version)
    sources = Sources(source, version, profile)
    fixtures = Fixtures(sources, work)
    original = await fixtures.run()
    config = {group: {'enabled': True} for group in groups}
    patches = Patches(config, LOG)
    assert patches.version == version
    patches.install()
    assert patches.baseline == version and patches.baseline_exact is True
    try:
        expected_functions = {(mod, fn) for mod, group in profile.items() for fn in group}
        assert not patches.skipped, patches.skipped
        assert len(patches.saved) == len(expected_functions) == len(sources.targets)
        assert patches.active_keys == expected_keys
        for target in expected_functions:
            fn, code = sources.targets[target]
            assert addr(sources.modules[target[0]], target[1]) is fn and fn.__code__ is not code

        # Live extracted native strings must match verified catalog byte-for-byte
        for key in expected_keys:
            assert patches.live_native.get(key) == natives[key], f'live native mismatch for {key}'

        for key, (_, template) in templates.items():
            variables = required_for(version, key)
            assert set(TOKEN.findall(template)) == variables, key
            values = {token: f'VALUE_{token}_{{literal}}' for token in variables}
            rendered = patches.render(key, SEED, **values)
            assert rendered != SEED and all(value in rendered for value in values.values()), key

        seen = {}

        def render(key, orig, **values):
            frame = sys._getframe(1)
            location = (frame.f_code.co_filename, frame.f_code.co_qualname,
                        frame.f_code.co_firstlineno, frame.f_lasti)
            seen.setdefault(key, set()).add(location)
            return patches.render(key, orig, **values)

        saved_hooks = [(module, getattr(module, HELPER)) for name, module in sources.modules.items() if name in profile]
        try:
            for module, _ in saved_hooks:
                setattr(module, HELPER, render)
            translated = await fixtures.run()
        finally:
            for module, renderer in saved_hooks:
                setattr(module, HELPER, renderer)
        site_counts = Counter(site[0] for site in sites)
        site_hits = Counter({key: len(locations) for key, locations in seen.items()})
        assert site_hits == site_counts, {'missing': site_counts - site_hits, 'unexpected': site_hits - site_counts}
        assert all(original[k] != text for k, text in translated.items()
                   if k != 'title_query' or modern)

        for name in ('extra', 'default_persona', 'user_persona', 'safety', 'title_query'):
            assert SEED in translated[name]
        assert SKILLS[2].description in translated['skills'] and SKILLS[2].path in translated['skills']
        assert (str(work) in translated['skills_like'] and
                str(work / 'EXTRA_PROMPT.md') in translated['extra'])
        assert fixtures.persona.LLM_SAFETY_MODE_SYSTEM_PROMPT in translated['safety'], 'unowned text unchanged'
        if modern:
            for case, tags in {
                'safety': ('safety_instructions',),
                'skills_like': ('tool_use_instructions', 'live_mode_instructions'),
                'default_persona': ('persona_instructions', 'genui_instructions'),
                'user_persona': ('persona_instructions',),
                'subagent': ('subagent_instructions', 'agent_configs'),
                'title_query': ('user_query',),
                'steer_reminder': ('system_reminder',),
                'mention_self_reminder': ('system_reminder',),
                'image_notices': ('system_notice',),
                'animation_caption': ('system_notice',),
            }.items():
                for tag in tags:
                    assert f'<{tag}>' in translated[case] and f'</{tag}>' in translated[case], (case, tag)
            assert f'<persona_instructions>\n{SEED}\n</persona_instructions>' in translated['user_persona']
            assert 'AppContainer' in translated['pwsh'] and 'AppContainer' in translated['powershell']
            assert 'AppContainer' not in translated['linux']
            assert '[subagent-result:ag1:t1]\n' in translated['subagent_delivery']
            assert '\n[{"receipt": "[subagent-result:ag1:t1]"' in translated['subagent_delivery']
            assert SEED in translated['animation_caption']
            for key in ('cron', 'background', 'handoff'):
                assert translated[key].count('</system_reminder>') == 1 and '\\u003c' in translated[key]
                assert 'Task complete' in translated[key]
                assert ElementTree.fromstring(translated[key]).tag == 'system_reminder'
        else:
            for key, tag in [('safety', 'safety_instructions'), ('skills_like', 'tool_use_instructions'),
                             ('user_persona', 'persona_instructions'), ('cron', 'system_reminder')]:
                assert f'<{tag}>' not in translated[key]

        # Global switch OFF -> exact upstream output
        config['enabled'] = False
        assert await fixtures.run() == original
        config['enabled'] = True

        # Group switches & per-item switches isolation
        for group in groups:
            keys = [k for k in expected_keys if key_groups[k] == group]
            if not keys:
                continue
            config[group]['enabled'] = False
            disabled = await fixtures.run()
            assert disabled != translated, group
            for key in keys:
                variables = {v: f'VALUE_{v}' for v in required_for(version, key)}
                overrides = 'SMOKE_' + key + ' ' + ' '.join('{' + v + '}' for v in variables)
                config[key] = config[group][key] = overrides
                assert patches.render(key, SEED, **variables) == SEED
                config[group].pop(key)
                config.pop(key)
            config[group]['enabled'] = True

            # Test fine-grained per-item switch: disabling one item keeps siblings translated
            for key in keys:
                variables = {v: f'VALUE_{v}' for v in required_for(version, key)}
                config[group][f'{key}_enabled'] = False
                assert patches.render(key, SEED, **variables) == SEED
                config[group][f'{key}_enabled'] = True
                assert patches.render(key, SEED, **variables) != SEED
        assert await fixtures.run() == translated

        # v0.2.0 flat defaults must not mask 4.30 built-ins
        config.update({key: item[1] for key, item in DEFAULTS.items()})
        assert await fixtures.run() == translated
        for key in DEFAULTS:
            config.pop(key)

        cfg = config[key_groups['local']]
        config['local'] = 'flat:{os}:{shell}'
        cfg['local'] = ''
        assert fixtures.computer._build_local_mode_prompt().startswith('flat:Linux:')
        cfg['local'] = 'nested:{os}:{shell}'
        assert fixtures.computer._build_local_mode_prompt().startswith('nested:Linux:')
        cfg['local'] = ' @original '
        assert fixtures.computer._build_local_mode_prompt().startswith('Local computer tools')
        cfg.pop('local')
        config.pop('local')

        automation = config[key_groups['cron']]
        automation['cron'] = 'legacy cron without a token'
        custom = await fixtures.wakeups()
        if modern:
            assert custom['cron'] == original['cron']
            assert required_for(version, 'cron') == {'cron_job'}
            automation.update(cron='自定义定时\n{cron_job}', background='Task complete\n{background_task_result}')
            custom = await fixtures.wakeups()
            assert '自定义定时' in custom['cron'] and custom['cron'].count('</system_reminder>') == 1
            assert custom['background'].count('</system_reminder>') == 1
            automation['background'] = 'missing placeholder'
            assert (await fixtures.wakeups())['background'] == original['background']
            automation['subagent'] = '<agent_configs>{agent_configs}</agent_configs>\n{agent_configs}'
            assert (await fixtures.run())['subagent'] == original['subagent']
            automation['subagent'] = 'custom base\n{agent_configs}'
            assert 'custom base' in (await fixtures.run())['subagent']
            # Line separation safety for subagent_result_prompt
            automation['subagent_result_prompt'] = '自定义结果指令'
            assert '\n自定义结果指令\n' in (await fixtures.run_modern_extras())['subagent_delivery']
            automation.pop('subagent_result_prompt')
            automation.pop('subagent')
            automation.pop('background')
            automation.pop('cron')
        else:
            assert custom['cron'] == automation['cron'] and not required_for(version, 'cron')
            automation['cron'] = 'legacy must reject {cron_job}'
            assert (await fixtures.wakeups())['cron'] == original['cron']
        assert 'cron' in patches.warned

        # Verify describe_state snapshot
        snap = patches.describe_state()
        assert snap['mounted_functions'] == len(expected_functions)
        assert snap['active_keys_count'] == len(expected_keys)
        assert not snap['skipped']
    finally:
        patches.uninstall()
    for target, (fn, code) in sources.targets.items():
        assert fn.__code__ is code and addr(sources.modules[target[0]], target[1]) is fn, target
    assert await fixtures.run() == original
    assert not patches.saved and not patches.active_keys

    # Simulated unlisted patch release: should match via latest baseline + verified modern variants
    next_version = '4.30.9' if modern else '4.29.5'
    again = Patches({}, LOG, version=next_version)
    again.install()
    try:
        expected_base = MODERN_VERSIONS[0] if modern else LEGACY_VERSION
        assert again.version == next_version and again.baseline == expected_base and again.baseline_exact is False
        assert len(again.saved) == len(sources.targets) and not again.skipped, again.skipped
        assert await fixtures.run() == translated
    finally:
        again.uninstall()

    # Change one runtime implementation and one on-disk AST; remaining functions stay mounted
    cron_method = next(iter(profile['cron.manager']))
    cron_fn, cron_code = sources.targets['cron.manager', cron_method]
    skills_fn, skills_code = sources.targets['skills.skill_manager', 'build_skills_prompt']
    cron_module = sources.modules['cron.manager']
    cron_file = cron_module.__file__
    modified_file = work / 'modified_cron.py'
    tree = ast.parse(Path(cron_file).read_text(encoding='utf-8'))
    cron_class = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'CronJobManager')
    cron_node = next(node for node in cron_class.body if getattr(node, 'name', None) == cron_method.split('.')[1])
    cron_node.body.append(ast.Pass())
    modified_file.write_text(ast.unparse(tree), encoding='utf-8')
    cron_module.__file__ = str(modified_file)
    skills_fn.__code__ = skills_code.replace(co_consts=(*skills_code.co_consts, 'changed runtime code'))
    try:
        again.install()
        assert len(again.saved) == len(sources.targets) - 2
        assert again.skipped == {
            'cron.manager.' + cron_method: '组装函数已变更或不存在',
            'skills.skill_manager.build_skills_prompt': '运行时实现与磁盘源码不一致',
        }
        assert cron_fn.__code__ is cron_code
        assert skills_fn.__code__.co_consts[-1] == 'changed runtime code'
    finally:
        again.uninstall()
        skills_fn.__code__ = skills_code
        cron_module.__file__ = cron_file
    assert await fixtures.run() == original

    # Verify safe wrapper-unwrapping coexistence (AstrNa-style closure wrapper + functools.wraps)
    if modern:
        import functools

        R = fixtures.runner_mod.ToolLoopAgentRunner
        orig_append = R._append_pending_follow_ups
        orig_requery = R._build_tool_requery_context
        outer_hits = []

        async def closure_wrapped_append(self_r):
            outer_hits.append('append')
            return await orig_append(self_r)

        @functools.wraps(orig_requery)
        def wraps_requery(self_r, *a, **kw):
            outer_hits.append('requery')
            return orig_requery(self_r, *a, **kw)

        R._append_pending_follow_ups = closure_wrapped_append
        R._build_tool_requery_context = wraps_requery
        coexist = Patches({}, LOG, version=version)
        try:
            coexist.install()
            assert not coexist.skipped, coexist.skipped
            assert len(coexist.saved) == len(sources.targets)
            assert R._append_pending_follow_ups is closure_wrapped_append
            assert R._build_tool_requery_context is wraps_requery
            assert any(s.get('wrapped') for s in coexist.key_sources['steer_reminder'])
            assert any(s.get('wrapped') for s in coexist.key_sources['skills_like_requery'])
            out_wrapped = await fixtures.run_modern_extras()
            assert 'append' in outer_hits and 'requery' in outer_hits
            assert '这是当前轮次的插话引导' in out_wrapped['steer_reminder']
            assert '你已决定调用以下工具' in out_wrapped['skills_like_requery']
        finally:
            coexist.uninstall()
            assert R._append_pending_follow_ups is closure_wrapped_append
            assert R._build_tool_requery_context is wraps_requery
            R._append_pending_follow_ups = orig_append
            R._build_tool_requery_context = orig_requery
        assert await fixtures.run() == original

    # Web API end-to-end tests
    await verify_web_api(version, groups)

    print(f'PASS AstrBot {next_version} (simulated): baseline {expected_base}; variant fallback & mismatch isolated.')
    print(f'PASS AstrBot {version}: {len(sources.targets)} assembly functions, {len(sites)} AST sites, '
          f'{len(expected_keys)} templates, {len(groups)} groups, per-item switches & Web API verified.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', required=True, type=Path, help='AstrBot source checkout root')
    parser.add_argument('--version', required=True, choices=(LEGACY_VERSION, *MODERN_VERSIONS))
    args = parser.parse_args()
    with TemporaryDirectory(prefix='native-prompt-cn-smoke-') as work:
        asyncio.run(smoke(args.source.resolve(), args.version, Path(work)))


if __name__ == '__main__':
    main()
