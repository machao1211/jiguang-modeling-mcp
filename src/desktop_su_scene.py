# SPDX-License-Identifier: Apache-2.0
"""Read and pin SketchUp documents to their plugin session token."""
import asyncio
from contextvars import ContextVar
import os

from assistant import Bridge
from scenes import SceneSelectionError, require_same_scene, scene_row, selected_scene


_tool_target = ContextVar('sketchup_tool_target', default=None)


def su_scene(session, data):
    if data['session'] != session or str(data['pid']) != session.partition('-')[0]:
        raise SceneSelectionError('SketchUp 文档响应与目标会话不符。')
    version = data['version']
    if isinstance(version, str):
        major = version.partition('.')[0]
        if len(major) == 2 and major.isascii() and major.isdecimal():
            version = f'20{major} ({version})'
    return scene_row('sketchup', session, data['pid'], data['file'], data['count'], version)


class SelectedSketchUpBridge(Bridge):
    def _target(self):
        target = selected_scene('sketchup')
        captured = _tool_target.get()
        if captured is not None:
            require_same_scene(captured, target)
        return target

    def sessions(self):
        try:
            session = self._target()['id']
        except SceneSelectionError:
            return []
        return [session] if session in super().sessions() else []

    async def call(self, session, action, **data):
        if os.environ.get('JG_SU_OFFLINE_CHECK') == '1':
            raise SceneSelectionError('离线自检中，无法读取真实 SketchUp 文档。')
        target = self._target()
        if session != target['id']:
            raise SceneSelectionError('工具指定的 SketchUp 文档与浮窗选择不符。')
        if action == 'ping':
            return await super().call(session, action, **data)
        current = await super().call(session, 'scene')
        require_same_scene(target, su_scene(session, current))
        require_same_scene(target, self._target())
        if action == 'scene':
            return current
        if (action == 'scene_info' or data.get('viewport')) and not current.get('batch_modeling'):
            raise SceneSelectionError('请在选择软件场景中更新极光 SU 插件并重启 SketchUp。')
        return await super().call(session, action, **data)


async def in_selected_su_scene(target, operation):
    token = _tool_target.set(target)
    try:
        return await operation()
    finally:
        _tool_target.reset(token)


def discover_su(publish):
    async def scan():
        bridge = Bridge()

        async def query(session):
            data = await asyncio.wait_for(bridge.call(session, 'scene'), timeout=2)
            publish(su_scene(session, data))

        sessions = bridge.sessions()
        results = await asyncio.gather(*(query(session) for session in sessions[:32]), return_exceptions=True)
        if any(isinstance(result, Exception) for result in results) or len(sessions) > 32:
            raise SceneSelectionError('部分 SketchUp 场景暂时无法读取。')

    asyncio.run(scan())
