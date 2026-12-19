from __future__ import annotations

import asyncio

from astrbot.api.star import Context, Star

try:
    from astrbot.api.web import json_response, request
except ImportError:  # pragma: no cover - stripped offline runtime
    json_response = None
    request = None

try:
    from astrbot.core.workspace import API_KEY_USERNAME_PREFIX
except ImportError:  # pragma: no cover - older AstrBot fallback
    API_KEY_USERNAME_PREFIX = 'apikey:'

from .patcher import (
    GROUP_FOR,
    GROUPS,
    LEGACY_VERSION,
    NEW_VERSION,
    PLUGIN_VERSION,
    Patches,
    defaults_for,
    validate_template,
)

PLUGIN_NAME = 'astrbot_plugin_native_prompt_cn'
WEB_HEADERS = {'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'}
MAX_TEMPLATE_CHARS = 65536


async def _read_json_body() -> dict:
    if request is None:
        return {}
    for attr in ('get_json', 'json'):
        fn = getattr(request, attr, None)
        if callable(fn):
            try:
                data = fn()
                if asyncio.iscoroutine(data):
                    data = await data
                if isinstance(data, dict):
                    return data
            except Exception:
                pass
    return {}


def _resp(payload: dict, status_code: int = 200):
    if json_response is not None:
        return json_response(payload, status_code=status_code, headers=WEB_HEADERS)
    return payload


class NativePromptCN(Star):
    def __init__(self, context: Context, config: dict | None = None):
        super().__init__(context, config)
        self.cfg = config if config is not None else {}
        self.patches = Patches(self.cfg, self.logger)
        self._write_lock = asyncio.Lock()
        self._web_handlers: set = set()

    def _web_allow_write(self) -> bool:
        return bool(self.cfg.get('web_allow_write', True))

    def _web_guard(self, *, require_write: bool = False):
        username = getattr(request, 'username', None) if request is not None else None
        if not username or (isinstance(username, str) and username.startswith(API_KEY_USERNAME_PREFIX)):
            return _resp({'status': 'error', 'message': '需要后台登录'}, status_code=403)
        if require_write and not self._web_allow_write():
            return _resp({'status': 'error', 'message': '插件配置未开启 WebUI 写操作'}, status_code=403)
        return None

    def _register_web_apis(self) -> None:
        register = getattr(self.context, 'register_web_api', None)
        if not callable(register):
            return
        routes = [
            (f'/{PLUGIN_NAME}/state', self.web_state, ['GET'], '获取原生提示词全量状态与原文'),
            (f'/{PLUGIN_NAME}/export', self.web_export, ['GET'], '导出原生提示词配置 JSON'),
            (f'/{PLUGIN_NAME}/preview', self.web_preview, ['POST'], '校验并预览提示词模板渲染效果'),
            (f'/{PLUGIN_NAME}/toggle-global', self.web_toggle_global, ['POST'], '切换全局总开关'),
            (f'/{PLUGIN_NAME}/toggle-group', self.web_toggle_group, ['POST'], '切换分组开关'),
            (f'/{PLUGIN_NAME}/toggle-item', self.web_toggle_item, ['POST'], '切换单块独立开关'),
            (f'/{PLUGIN_NAME}/item/update', self.web_item_update, ['POST'], '保存单块自定义提示词'),
            (f'/{PLUGIN_NAME}/item/reset', self.web_item_reset, ['POST'], '恢复单块为内置直译中文'),
            (f'/{PLUGIN_NAME}/group/reset', self.web_group_reset, ['POST'], '恢复整组为内置直译中文'),
            (f'/{PLUGIN_NAME}/reset-all', self.web_reset_all, ['POST'], '重置全部提示词与开关'),
            (f'/{PLUGIN_NAME}/import', self.web_import, ['POST'], '导入原生提示词配置 JSON'),
            (f'/{PLUGIN_NAME}/recheck', self.web_recheck, ['POST'], '重新检测并挂载原生组装点'),
        ]
        self._web_handlers.clear()
        for route, handler, methods, desc in routes:
            register(route, handler, methods, desc)
            self._web_handlers.add(handler)

    def _unregister_web_apis(self) -> None:
        apis = getattr(self.context, 'registered_web_apis', None)
        if isinstance(apis, list) and self._web_handlers:
            apis[:] = [api for api in apis if api[1] not in self._web_handlers]
        self._web_handlers.clear()

    async def _persist_config(self) -> None:
        save_async = getattr(self.cfg, 'save_config_async', None)
        if callable(save_async):
            await save_async()
            return
        save_sync = getattr(self.cfg, 'save_config', None)
        if callable(save_sync):
            save_sync()

    def _ensure_group(self, group_id: str) -> dict:
        group = self.cfg.get(group_id)
        if not isinstance(group, dict):
            group = {'enabled': True}
            self.cfg[group_id] = group
        elif 'enabled' not in group:
            group['enabled'] = True
        return group

    def _baseline_for_key(self, key: str) -> str:
        eff = self.patches.baseline or NEW_VERSION
        if key in defaults_for(eff):
            return eff
        if key in defaults_for(LEGACY_VERSION):
            return LEGACY_VERSION
        return NEW_VERSION

    def _state_payload(self) -> dict:
        data = self.patches.describe_state()
        data['can_write'] = self._web_allow_write()
        return data

    async def initialize(self):
        self._register_web_apis()
        try:
            self.patches.install()
        except Exception as exc:
            self.logger.warning('原生提示词定制未启用，保留 AstrBot 原文：%s', exc)
            return
        if self.patches.saved:
            self.logger.info(
                '原生提示词定制 %s 已挂载（AstrBot %s，指纹基线 %s）：%d/%d 个组装函数，%d 项文案',
                PLUGIN_VERSION,
                self.patches.version,
                self.patches.baseline,
                len(self.patches.saved),
                self.patches.total_functions,
                len(self.patches.active_keys),
            )
        else:
            self.logger.warning(
                '原生提示词定制未找到 AstrBot %s 的兼容组装点，全部保留原文',
                self.patches.version or '未知版本',
            )
        for name, reason in self.patches.skipped.items():
            self.logger.warning('原生提示词定制跳过 %s：%s（保留原文）', name, reason)

    async def terminate(self):
        self._unregister_web_apis()
        self.patches.uninstall()

    # ── Web API Handlers ────────────────────────────────────────────────────

    async def web_state(self):
        denied = self._web_guard()
        if denied:
            return denied
        return _resp({'status': 'ok', 'data': self._state_payload()})

    async def web_preview(self):
        denied = self._web_guard()
        if denied:
            return denied
        body = await _read_json_body()
        key = body.get('key')
        if not isinstance(key, str) or key not in GROUP_FOR:
            return _resp({'status': 'error', 'message': '无效的提示词块标识'}, status_code=400)
        text = body.get('text')
        if text is not None and not isinstance(text, str):
            return _resp({'status': 'error', 'message': '文案必须为文本'}, status_code=400)
        if isinstance(text, str) and len(text) > MAX_TEMPLATE_CHARS:
            return _resp({'status': 'error', 'message': '文案长度超出限制'}, status_code=400)
        result = self.patches.preview_template(key, text, baseline=self._baseline_for_key(key))
        return _resp({'status': 'ok', 'data': result})

    async def web_toggle_global(self):
        denied = self._web_guard(require_write=True)
        if denied:
            return denied
        body = await _read_json_body()
        enabled = body.get('enabled')
        if type(enabled) is not bool:
            return _resp({'status': 'error', 'message': 'enabled 必须为布尔值'}, status_code=400)
        async with self._write_lock:
            self.cfg['enabled'] = enabled
            await self._persist_config()
        return _resp({'status': 'ok', 'data': self._state_payload()})

    async def web_toggle_group(self):
        denied = self._web_guard(require_write=True)
        if denied:
            return denied
        body = await _read_json_body()
        group_id = body.get('group')
        enabled = body.get('enabled')
        if not isinstance(group_id, str) or group_id not in GROUPS:
            return _resp({'status': 'error', 'message': '无效的分组标识'}, status_code=400)
        if type(enabled) is not bool:
            return _resp({'status': 'error', 'message': 'enabled 必须为布尔值'}, status_code=400)
        async with self._write_lock:
            grp = self._ensure_group(group_id)
            grp['enabled'] = enabled
            await self._persist_config()
        return _resp({'status': 'ok', 'data': self._state_payload()})

    async def web_toggle_item(self):
        denied = self._web_guard(require_write=True)
        if denied:
            return denied
        body = await _read_json_body()
        key = body.get('key')
        enabled = body.get('enabled')
        if not isinstance(key, str) or key not in GROUP_FOR:
            return _resp({'status': 'error', 'message': '无效的提示词块标识'}, status_code=400)
        if type(enabled) is not bool:
            return _resp({'status': 'error', 'message': 'enabled 必须为布尔值'}, status_code=400)
        async with self._write_lock:
            grp = self._ensure_group(GROUP_FOR[key])
            grp[f'{key}_enabled'] = enabled
            if enabled:
                # Clear legacy @original sentinel so toggling ON takes effect immediately.
                if isinstance(grp.get(key), str) and grp[key].strip() == '@original':
                    grp[key] = ''
                if isinstance(self.cfg.get(key), str) and self.cfg[key].strip() == '@original':
                    self.cfg[key] = ''
            self.patches.warned.discard(key)
            await self._persist_config()
        return _resp({'status': 'ok', 'data': self._state_payload()})

    async def web_item_update(self):
        denied = self._web_guard(require_write=True)
        if denied:
            return denied
        body = await _read_json_body()
        key = body.get('key')
        text = body.get('text')
        enabled = body.get('enabled')
        if not isinstance(key, str) or key not in GROUP_FOR:
            return _resp({'status': 'error', 'message': '无效的提示词块标识'}, status_code=400)
        if not isinstance(text, str):
            return _resp({'status': 'error', 'message': '文案必须为文本'}, status_code=400)
        if len(text) > MAX_TEMPLATE_CHARS:
            return _resp({'status': 'error', 'message': '文案长度超出 64KB 限制'}, status_code=400)
        if enabled is not None and type(enabled) is not bool:
            return _resp({'status': 'error', 'message': 'enabled 必须为布尔值'}, status_code=400)
        if text.strip() == '@original':
            return _resp(
                {'status': 'error', 'message': '请直接关闭本块开关以保留原文，无需填写 @original'},
                status_code=400,
            )

        cleaned = text if text.strip() else ''
        if cleaned:
            ok, err, _ = validate_template(key, cleaned, baseline=self._baseline_for_key(key))
            if not ok:
                return _resp({'status': 'error', 'message': err or '模板校验未通过'}, status_code=400)

        async with self._write_lock:
            grp = self._ensure_group(GROUP_FOR[key])
            grp[key] = cleaned
            if key in self.cfg and isinstance(self.cfg[key], str):
                # Prevent stale v0.2.0 flat value from resurfacing when clearing custom text.
                self.cfg[key] = ''
            if enabled is not None:
                grp[f'{key}_enabled'] = enabled
            self.patches.warned.discard(key)
            await self._persist_config()
        return _resp({'status': 'ok', 'data': self._state_payload()})

    async def web_item_reset(self):
        denied = self._web_guard(require_write=True)
        if denied:
            return denied
        body = await _read_json_body()
        key = body.get('key')
        if not isinstance(key, str) or key not in GROUP_FOR:
            return _resp({'status': 'error', 'message': '无效的提示词块标识'}, status_code=400)
        async with self._write_lock:
            grp = self._ensure_group(GROUP_FOR[key])
            grp[key] = ''
            grp[f'{key}_enabled'] = True
            if key in self.cfg and isinstance(self.cfg[key], str):
                self.cfg[key] = ''
            self.patches.warned.discard(key)
            await self._persist_config()
        return _resp({'status': 'ok', 'data': self._state_payload()})

    async def web_group_reset(self):
        denied = self._web_guard(require_write=True)
        if denied:
            return denied
        body = await _read_json_body()
        group_id = body.get('group')
        if not isinstance(group_id, str) or group_id not in GROUPS:
            return _resp({'status': 'error', 'message': '无效的分组标识'}, status_code=400)
        async with self._write_lock:
            grp = self._ensure_group(group_id)
            grp['enabled'] = True
            for key in GROUPS[group_id]:
                grp[f'{key}_enabled'] = True
                grp[key] = ''
                if key in self.cfg and isinstance(self.cfg[key], str):
                    self.cfg[key] = ''
                self.patches.warned.discard(key)
            await self._persist_config()
        return _resp({'status': 'ok', 'data': self._state_payload()})

    async def web_reset_all(self):
        denied = self._web_guard(require_write=True)
        if denied:
            return denied
        async with self._write_lock:
            self.cfg['enabled'] = True
            for group_id, keys in GROUPS.items():
                grp = self._ensure_group(group_id)
                grp['enabled'] = True
                for key in keys:
                    grp[f'{key}_enabled'] = True
                    grp[key] = ''
                    if key in self.cfg and isinstance(self.cfg[key], str):
                        self.cfg[key] = ''
            self.patches.warned.clear()
            await self._persist_config()
        return _resp({'status': 'ok', 'data': self._state_payload()})

    async def web_export(self):
        denied = self._web_guard()
        if denied:
            return denied
        state = self.patches.describe_state()
        by_key = {item['key']: item for item in state['items']}
        groups_out = {}
        for g in state['groups']:
            gid = g['id']
            groups_out[gid] = {
                'enabled': g['enabled'],
                'items': {
                    key: {
                        'enabled': by_key[key]['item_enabled'],
                        'text': by_key[key]['custom_text'],
                    }
                    for key in GROUPS[gid]
                },
            }
        payload = {
            'format': 'astrbot_plugin_native_prompt_cn',
            'format_version': 1,
            'plugin_version': PLUGIN_VERSION,
            'astrbot_version': state['astrbot_version'],
            'baseline': state['baseline'],
            'enabled': state['global_enabled'],
            'groups': groups_out,
        }
        return _resp({'status': 'ok', 'data': payload})

    async def web_import(self):
        denied = self._web_guard(require_write=True)
        if denied:
            return denied
        body = await _read_json_body()
        bundle = body.get('data') if isinstance(body.get('data'), dict) else body
        if not isinstance(bundle, dict) or not isinstance(bundle.get('groups'), dict):
            return _resp({'status': 'error', 'message': '导入文件缺少 groups 字段'}, status_code=400)
        if 'enabled' in bundle and type(bundle['enabled']) is not bool:
            return _resp({'status': 'error', 'message': '顶层 enabled 必须为布尔值'}, status_code=400)

        staged_groups: dict[str, tuple[bool | None, dict[str, tuple[bool | None, str | None]]]] = {}
        errors: list[str] = []
        for gid, gval in bundle['groups'].items():
            if gid not in GROUPS:
                continue
            if not isinstance(gval, dict):
                errors.append(f'分组 {gid} 格式无效')
                continue
            g_enabled = gval.get('enabled')
            if g_enabled is not None and type(g_enabled) is not bool:
                errors.append(f'分组 {gid}.enabled 必须为布尔值')
                continue
            items_raw = gval.get('items', {})
            if not isinstance(items_raw, dict):
                errors.append(f'分组 {gid}.items 必须为对象')
                continue
            staged_items: dict[str, tuple[bool | None, str | None]] = {}
            for key, ival in items_raw.items():
                if key not in GROUP_FOR or GROUP_FOR[key] != gid:
                    continue
                if not isinstance(ival, dict):
                    errors.append(f'{key} 格式无效')
                    continue
                i_enabled = ival.get('enabled')
                if i_enabled is not None and type(i_enabled) is not bool:
                    errors.append(f'{key}.enabled 必须为布尔值')
                    continue
                i_text = ival.get('text')
                if i_text is not None:
                    if not isinstance(i_text, str) or len(i_text) > MAX_TEMPLATE_CHARS:
                        errors.append(f'{key}.text 必须为有效文本')
                        continue
                    cleaned = i_text if i_text.strip() else ''
                    if cleaned == '@original':
                        i_enabled = False
                        cleaned = ''
                    elif cleaned:
                        ok, err, _ = validate_template(key, cleaned, baseline=self._baseline_for_key(key))
                        if not ok:
                            errors.append(f'{key}: {err}')
                            continue
                    i_text = cleaned
                staged_items[key] = (i_enabled, i_text)
            staged_groups[gid] = (g_enabled, staged_items)

        if errors:
            return _resp({'status': 'error', 'message': '导入校验失败：' + '；'.join(errors[:5])}, status_code=400)

        async with self._write_lock:
            if 'enabled' in bundle:
                self.cfg['enabled'] = bundle['enabled']
            for gid, (g_enabled, staged_items) in staged_groups.items():
                grp = self._ensure_group(gid)
                if g_enabled is not None:
                    grp['enabled'] = g_enabled
                for key, (i_enabled, i_text) in staged_items.items():
                    if i_enabled is not None:
                        grp[f'{key}_enabled'] = i_enabled
                    if i_text is not None:
                        grp[key] = i_text
                        if key in self.cfg and isinstance(self.cfg[key], str):
                            self.cfg[key] = ''
                    self.patches.warned.discard(key)
            await self._persist_config()
        return _resp({'status': 'ok', 'data': self._state_payload()})

    async def web_recheck(self):
        denied = self._web_guard(require_write=True)
        if denied:
            return denied
        async with self._write_lock:
            self.patches.uninstall()
            try:
                self.patches.install()
            except Exception as exc:
                return _resp({'status': 'error', 'message': f'重新检测失败：{exc}'}, status_code=500)
        return _resp({'status': 'ok', 'data': self._state_payload()})
