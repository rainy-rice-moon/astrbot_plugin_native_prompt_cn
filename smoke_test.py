"""Run against an AstrBot source checkout without provider calls or dependencies.

    python smoke_test.py --source /path/to/AstrBot --version 4.30.3

The assembly functions execute upstream code objects, compared by Patches.install
against the whole, unmodified source files. Stubs only provide services and
external state such as providers, runners, tools, and the workspace resolver.
"""
from __future__ import annotations

import argparse
import ast
import asyncio
import copy
import hashlib
import json
import logging
import re
import shlex
import sys
from collections import Counter
from contextlib import nullcontext
from datetime import datetime, timezone
from html import escape
from pathlib import Path
from tempfile import TemporaryDirectory
from types import ModuleType, SimpleNamespace as NS
from urllib.parse import quote
from xml.etree import ElementTree

from patcher import DEFAULTS, HELPER, Patches, TOKEN, code_objects, defaults_for, required_for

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
        module = self.modules[name] = package(f'astrbot.core.{name}', path)
        original = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
        all_codes = dict(code_objects(compile(original, str(path), 'exec', dont_inherit=True)))
        selected = set(self.profile.get(name, ())) | set(extras)
        body = [ast.ImportFrom(module='__future__', names=[ast.alias(name='annotations')], level=0)]
        for node in original.body:
            if isinstance(node, ast.Assign) and all(isinstance(t, ast.Name) for t in node.targets):
                value = node.value
                if isinstance(value, ast.Call) and (
                    isinstance(value.func, ast.Name) and value.func.id == 'frozenset'
                    or isinstance(value.func, ast.Attribute) and isinstance(value.func.value, ast.Name)
                    and value.func.value.id == 're' and value.func.attr == 'compile'
                ):
                    try:
                        for arg in value.args:
                            if not isinstance(arg, ast.Attribute):
                                ast.literal_eval(arg)
                    except ValueError:
                        continue
                    body.append(node)
                else:
                    try:
                        ast.literal_eval(value)
                    except ValueError:
                        continue
                    body.append(node)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in selected:
                body.append(node)
            elif isinstance(node, ast.ClassDef):
                methods = [fn for fn in node.body if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
                           and f'{node.name}.{fn.name}' in selected]
                if methods:
                    cls = copy.copy(node)
                    cls.bases, cls.keywords, cls.decorator_list, cls.body = [], [], [], methods
                    body.append(cls)
        module.__dict__.update(re=re, shlex=shlex, Path=Path, Counter=Counter, quote=quote, logger=LOG,
                               json=json, copy=copy, escape=escape, datetime=datetime, timezone=timezone,
                               ToolSet=ToolSet, ProviderRequest=Request, Provider=Provider)
        exec(compile(ast.fix_missing_locations(ast.Module(body=body, type_ignores=[])), str(path), 'exec',
                     dont_inherit=True), module.__dict__)
        # Bind the original code, including its original compiler flags. The
        # selective declarations above only create objects/defaults; they do not
        # supply replacement bodies for any tested function.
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


class Event:
    unified_msg_origin = 'runtime:FriendMessage:smoke'
    session_id = 'test!session'
    platform_meta = NS(support_proactive_message=False)
    message_obj = NS(message=[])
    role = 'member'
    trace = None
    _has_send_oper = True

    def __init__(self, platform='webchat', **extras):
        self.platform = platform
        self.extras = extras

    def get_platform_name(self):
        return self.platform

    get_platform_id = get_platform_name

    def get_message_type(self):
        return 'friend'

    def get_extra(self, key):
        return self.extras.get(key)

    def set_extra(self, key, value):
        self.extras[key] = value


class Request(NS):
    def __init__(self, **kwargs):
        data = dict(system_prompt='', func_tool=None, contexts=[], conversation=None,
                    session_id='smoke', prompt='', image_urls=[], audio_urls=[], extra_user_content_parts=[])
        super().__init__(**(data | kwargs))


class Runner:
    state = 'success'
    step_until_done = staticmethod(empty_iter)

    async def reset(self, **kwargs):
        self.request = kwargs['request']

    def get_final_llm_resp(self):
        return self.request.system_prompt


class Provider:
    provider_config = {'max_context_tokens': 128}

    async def text_chat(self, **kwargs):
        self.kwargs = kwargs
        return NS(completion_text='<None>')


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
        self.modern = src.version == '4.30.3'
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
        )
        self.tool_mgr = NS(get_builtin_tool=lambda cls: cls(), get_registered_tools=list, get_full_tool_set=ToolSet)
        self.config_data = {}
        self.ctx = NS(get_config=lambda **kw: self.config_data, get_llm_tool_manager=lambda: self.tool_mgr,
                      subagent_orchestrator=None, conversation_manager=None)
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
        extras = {'skills.skill_manager': ('_sanitize_skill_display_name', '_sanitize_prompt_description',
                  '_sanitize_prompt_path_for_prompt', '_build_skill_read_command_example',
                  '_default_sandbox_skill_path', '_is_windows_prompt_path')}
        skills_tree = ast.parse((src.root / 'skills' / 'skill_manager.py').read_text(encoding='utf-8'))
        available = {node.name for node in skills_tree.body if isinstance(node, ast.FunctionDef)}
        extras['skills.skill_manager'] = tuple(set(extras['skills.skill_manager']) & available)
        if self.modern:
            extras[self.engine + 'computer_use'] = ('_apply_local_env_tools',)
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
                                            BaseAgentRunHooks=list, Message=type('Message', (), {}))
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

        # This public SDK path imports the notice inside the method, unlike the
        # main-agent path; test insertion and deduplication in both places.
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


async def smoke(source, version, work):
    profiles = json.loads((ROOT / 'fingerprints.json').read_text(encoding='utf-8'))
    assert set(profiles) == {'4.29.4', '4.30.3'}
    legacy = json.dumps(profiles['4.29.4'], sort_keys=True, separators=(',', ':')).encode()
    assert hashlib.sha256(legacy).hexdigest() == LEGACY_DIGEST, 'legacy hashes/sites changed'
    profile = profiles[version]
    sites = [site for group in profile.values() for fn in group.values() for site in fn['sites'].values()]
    templates = defaults_for(version)
    expected_keys = {site[0] for site in sites}
    assert set(templates) == expected_keys
    schema = json.loads((ROOT / '_conf_schema.json').read_text(encoding='utf-8'))
    assert schema['enabled']['type'] == 'bool' and schema['enabled']['default'] is True
    groups = {k: v['items'] for k, v in schema.items() if v['type'] == 'object'}
    key_groups = {}
    for group, fields in groups.items():
        enabled = fields['enabled']
        assert next(iter(fields)) == 'enabled' and enabled['type'] == 'bool' and enabled['default'] is True
        for key, field in fields.items():
            if field['type'] == 'text':
                assert key not in key_groups and field['condition'] == {'enabled': True}
                key_groups[key] = group
    assert expected_keys <= set(key_groups)

    modern = version == '4.30.3'
    sources = Sources(source, version, profile)
    fixtures = Fixtures(sources, work)
    original = await fixtures.run()
    config = {group: {'enabled': True} for group in groups}
    patches = Patches(config, LOG)
    assert patches.version == version
    patches.install()
    assert patches.baseline == version
    try:
        expected_functions = {(mod, fn) for mod, group in profile.items() for fn in group}
        assert not patches.skipped, patches.skipped
        assert len(patches.saved) == len(expected_functions) == len(sources.targets)
        assert patches.active_keys == expected_keys
        for target in expected_functions:
            fn, code = sources.targets[target]
            assert addr(sources.modules[target[0]], target[1]) is fn and fn.__code__ is not code

        for key, (_, template) in templates.items():
            variables = required_for(version, key)
            assert set(TOKEN.findall(template)) == variables, key
            values = {token: f'VALUE_{token}_{{literal}}' for token in variables}
            rendered = patches.render(key, SEED, **values)
            assert rendered != SEED and all(value in rendered for value in values.values()), key

        # Include the bytecode call offset so duplicate-guard and insertion
        # sites using the same key are each required to execute at least once.
        seen = {}

        def render(key, original, **values):
            frame = sys._getframe(1)
            location = (frame.f_code.co_filename, frame.f_code.co_qualname,
                        frame.f_code.co_firstlineno, frame.f_lasti)
            seen.setdefault(key, set()).add(location)
            return patches.render(key, original, **values)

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
                'safety': ('safety_instructions',), 'skills_like': ('tool_use_instructions', 'live_mode_instructions'),
                'default_persona': ('persona_instructions', 'genui_instructions'),
                'user_persona': ('persona_instructions',), 'subagent': ('subagent_instructions', 'agent_configs'),
                'title_query': ('user_query',),
            }.items():
                for tag in tags:
                    assert f'<{tag}>' in translated[case] and f'</{tag}>' in translated[case], (case, tag)
            assert f'<persona_instructions>\n{SEED}\n</persona_instructions>' in translated['user_persona']
            assert 'AppContainer' in translated['pwsh'] and 'AppContainer' in translated['powershell']
            assert 'AppContainer' not in translated['linux']
            for key in ('cron', 'background', 'handoff'):
                assert translated[key].count('</system_reminder>') == 1 and '\\u003c' in translated[key]
                assert 'Task complete' in translated[key]
                assert ElementTree.fromstring(translated[key]).tag == 'system_reminder'
        else:
            for key, tag in [('safety', 'safety_instructions'), ('skills_like', 'tool_use_instructions'),
                             ('user_persona', 'persona_instructions'), ('cron', 'system_reminder')]:
                assert f'<{tag}>' not in translated[key]

        # Each module's disabled state must return byte-for-byte upstream output
        # even if both nested and old flat overrides are populated.
        config['enabled'] = False
        assert await fixtures.run() == original
        config['enabled'] = True
        for group in groups:
            keys = [k for k in expected_keys if key_groups[k] == group]
            assert keys
            config[group]['enabled'] = False
            disabled = await fixtures.run()
            assert disabled != translated, group
            for key in keys:
                default = templates[key][1]
                variables = {v: f'VALUE_{v}' for v in required_for(version, key)}
                overrides = 'SMOKE_' + key + ' ' + ' '.join('{' + v + '}' for v in variables)
                config[key] = config[group][key] = overrides
                assert patches.render(key, SEED, **variables) == SEED
                config[group].pop(key)
                config.pop(key)
                assert default
            removed = config.pop(group)
            for key in keys:
                config[key] = '@original'
            assert await fixtures.run() == disabled, group
            for key in keys:
                config.pop(key)
            config[group] = removed
            config[group]['enabled'] = True
        assert await fixtures.run() == translated
        # AstrBot persisted the old schema defaults under flat keys. They must
        # not override newer built-ins, notably the old tokenless cron default.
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
        else:
            assert custom['cron'] == automation['cron'] and not required_for(version, 'cron')
            automation['cron'] = 'legacy must reject {cron_job}'
            assert (await fixtures.wakeups())['cron'] == original['cron']
        assert 'cron' in patches.warned
    finally:
        patches.uninstall()
    for target, (fn, code) in sources.targets.items():
        assert fn.__code__ is code and addr(sources.modules[target[0]], target[1]) is fn, target
    assert await fixtures.run() == original
    assert not patches.saved and not patches.active_keys
    # The same sources under an unlisted patch version should use the same
    # fingerprints and rendering contract, not just report a successful install.
    next_version = '4.30.4' if modern else '4.29.5'
    again = Patches({}, LOG, version=next_version)
    again.install()
    try:
        assert again.version == next_version and again.baseline == version
        assert len(again.saved) == len(sources.targets) and not again.skipped
        assert await fixtures.run() == translated
    finally:
        again.uninstall()

    # Change one runtime implementation and one on-disk AST. The remaining
    # functions should still mount, even in the unlisted patch version.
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
        assert again.baseline == version and len(again.saved) == len(sources.targets) - 2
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
    print(f'PASS AstrBot {next_version} (simulated): baseline {version}; AST and runtime mismatch isolated.')
    print(f'PASS AstrBot {version}: {len(sources.targets)} assembly functions, {len(sites)} AST sites, '
          f'{len(expected_keys)} templates, {len(groups)} module switches; payloads and uninstall verified.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', required=True, type=Path, help='AstrBot source checkout root')
    parser.add_argument('--version', required=True, choices=('4.29.4', '4.30.3'))
    args = parser.parse_args()
    with TemporaryDirectory(prefix='native-prompt-cn-smoke-') as work:
        asyncio.run(smoke(args.source.resolve(), args.version, Path(work)))


if __name__ == '__main__':
    main()
