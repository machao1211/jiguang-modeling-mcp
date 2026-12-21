# SPDX-License-Identifier: Apache-2.0
"""Read and pin Max scenes to a verified process and its local named pipe."""
from collections import Counter
from contextvars import ContextVar
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
import re
from threading import Thread

from maxmcp.max_client import DEFAULT_PIPE_NAME, MaxClient, _kernel32
from scenes import SceneSelectionError, require_same_scene, scene_row, selected_scene


PIPE_PREFIX = r'\\.\pipe' + '\\'
SCENE_INFO = r'''(
    local esc = MCP_Server.escapeJsonString
    local file = if maxFileName == "" then "" else (maxFilePath + maxFileName)
    local year = (1998 + ((maxVersion())[1] / 1000)) as integer
    "[\"" + (esc file) + "\"," + (objects.count as string) + ",\"" + (year as string) + "\",\"" + ((getHandleByAnim rootNode) as string) + "\"]"
)'''

_pipe_process = _kernel32.GetNamedPipeServerProcessId
_pipe_process.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.ULONG)]
_pipe_process.restype = wintypes.BOOL
_tool_target = ContextVar('max_tool_target', default=None)
_pipe_target = ContextVar('max_pipe_target', default=None)
_saved_path = ContextVar('approved_first_save_path', default=None)


def instances(root):
    for record in (root / 'instances').glob('*.json'):
        try:
            with record.open('rb') as source:
                raw = source.read(16385)
            if len(raw) > 16384:
                continue
            data = json.loads(raw.decode('utf-8-sig'))
            pid, key, pipe = (data.get(field) for field in ('pid', 'instance_id', 'pipe'))
        except (AttributeError, OSError, ValueError, RecursionError):
            continue
        if (type(pid) is int and 0 < pid <= 0xffffffff and isinstance(key, str) and 0 < len(key) <= 256
                and isinstance(pipe, str) and pipe.casefold().startswith(PIPE_PREFIX)
                and pipe.casefold() != DEFAULT_PIPE_NAME.casefold()):
            name = pipe[len(PIPE_PREFIX):]
            if 0 < len(name) <= 256 and all(c >= ' ' and c not in '\\/\x7f' for c in name):
                yield {'pid': pid, 'instance_id': key, 'pipe': pipe}


def max_scene(record, response):
    path, count, version, root = json.loads(response['result'])
    if not isinstance(root, str) or not re.fullmatch(r'[0-9]{1,20}P?', root):
        raise SceneSelectionError('Max 未返回有效的文档标识。')
    return scene_row('max3d', f"{record['instance_id']}:{root}", record['pid'], path, count, version)


class PinnedMaxClient(MaxClient):
    def _resolve_pipe_name(self):
        return _pipe_target.get()['pipe']

    def _ensure_pipe_handle(self, deadline, pipe_name):
        handle = super()._ensure_pipe_handle(deadline, pipe_name)
        pid = wintypes.ULONG()
        if not _pipe_process(handle, ctypes.byref(pid)) or pid.value != _pipe_target.get()['pid']:
            self._close_pipe_handle()
            raise SceneSelectionError('Max 桥接器进程与场景不符，请重新选择。')
        return handle


class SelectedMaxClient(PinnedMaxClient):
    # A confirmed first save gives a previously untitled document its filename.
    # Permit only the planned destination during the guard's post-save readback.
    def snapshot_saved_file(self, snapshot, path):
        if self._target()['path']:
            raise SceneSelectionError('当前文档已有保存路径，已停止。')
        token = _saved_path.set(str(path))
        try:
            return snapshot(self)
        finally:
            _saved_path.reset(token)

    def confirm_saved_file(self, path):
        target = self._target()
        if target['path']:
            raise SceneSelectionError('当前文档已变化，已停止。')
        updated = dict(target, path=str(path), name=path.name)
        filename = Path(os.environ['JG_SCENE_TARGET'])
        with NamedTemporaryFile(dir=filename.parent, mode='w', encoding='utf-8', delete=False) as stage:
            json.dump(updated, stage, ensure_ascii=False)
        try:
            if target != self._target():
                raise SceneSelectionError('首次保存期间场景绑定或权限已变化，请重新选择。')
            os.replace(stage.name, filename)
            _tool_target.set(updated)
        finally:
            Path(stage.name).unlink(missing_ok=True)

    def _target(self):
        captured = _tool_target.get()
        if isinstance(captured, SceneSelectionError):
            raise captured
        target = selected_scene('max3d')
        if captured is not None:
            require_same_scene(captured, target)
        return target

    def _instance(self, scene):
        instance, _, _ = scene['id'].rpartition(':')
        matches = [record for record in instances(self._config_dir())
                   if record['pid'] == scene['pid'] and record['instance_id'] == instance]
        if len(matches) != 1:
            raise SceneSelectionError('已选择的 Max 实例已关闭或无法唯一确认，请重新选择。')
        return matches[0]

    def _live_instances(self):
        return [self._instance(self._target())]

    def _resolve_pipe_name(self):
        bound = _pipe_target.get()
        return bound['pipe'] if bound is not None else self._instance(self._target())['pipe']

    def send_command(self, command, cmd_type='maxscript', timeout=None):
        target = self._target()
        record = self._instance(target)
        token = _pipe_target.set(record)
        try:
            data = super().send_command(SCENE_INFO, timeout=2)
            expected = dict(target, path=_saved_path.get()) if _saved_path.get() else target
            require_same_scene(expected, max_scene(record, data))
            require_same_scene(target, self._target())
            try:
                return super().send_command(command, cmd_type, timeout)
            except RuntimeError as exc:
                # Legacy tools retry RuntimeError through a second write transport.
                if cmd_type.startswith('native:'):
                    raise ConnectionError('Max 未返回可核实的原生回执，请只读核对，不要重发。') from exc
                raise
        finally:
            _pipe_target.reset(token)


async def in_selected_max_scene(operation):
    try:
        captured = selected_scene('max3d')
    except SceneSelectionError as exc:
        captured = exc
    token = _tool_target.set(captured)
    try:
        return await operation
    finally:
        _tool_target.reset(token)


def discover_max(publish):
    from desktop_profile import desktop_profile
    from win32ts import WTSEnumerateProcesses

    pids = {pid for _, pid, name, _ in WTSEnumerateProcesses(None, 1, 0)
            if (name or '').casefold() == '3dsmax.exe'}
    if not pids:
        return
    probe_client = MaxClient(transport='pipe')
    directory = Path(desktop_profile()['LOCALAPPDATA']) / '3dsmax-mcp'
    records = [record for record in instances(directory)
               if record['pid'] in pids and probe_client._probe_pipe_available(record['pipe'])]
    errors = []

    def probe(record):
        client = PinnedMaxClient(transport='pipe')
        _pipe_target.set(record)
        try:
            publish(max_scene(record, client.send_command(SCENE_INFO, timeout=1.5)))
        except Exception as exc:
            errors.append(exc)
        finally:
            client._close_pipe_handle()

    counts = Counter((record['pid'], record['instance_id']) for record in records)
    workers = [Thread(target=probe, args=(record,), daemon=True) for record in records[:32]
               if counts[record['pid'], record['instance_id']] == 1]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()
    if errors or len(records) > len(workers):
        raise SceneSelectionError('部分 Max 场景暂时无法读取。')
