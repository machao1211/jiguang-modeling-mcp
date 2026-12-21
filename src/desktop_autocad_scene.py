# SPDX-License-Identifier: Apache-2.0
"""Read and bind one active AutoCAD drawing over a same-user named pipe."""
from concurrent.futures import ThreadPoolExecutor
import ctypes
from ctypes import wintypes
import json
from pathlib import Path
import re
import struct
from time import monotonic

import pywintypes
import win32api
import win32event
import win32file
import win32pipe
import win32profile
import win32security
from win32ts import WTSEnumerateProcesses

from scenes import require_same_scene, scene_row, selected_scene, SceneSelectionError


_PIPE_NAME = re.compile(r'jg-autocad-([1-9][0-9]{0,9})-[a-f0-9]{32}\Z')
_SERVER_PID = ctypes.WinDLL('kernel32', use_last_error=True).GetNamedPipeServerProcessId
_SERVER_PID.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.ULONG))
_SERVER_PID.restype = wintypes.BOOL
_MAX_FRAME = 1024 * 1024
_IO_PENDING = 997


def desktop_profile():
    token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32security.TOKEN_QUERY | win32security.TOKEN_DUPLICATE)
    try:
        return win32profile.CreateEnvironmentBlock(token, False)
    finally:
        token.Close()


def running_autocad():
    return {pid for _, pid, name, _ in WTSEnumerateProcesses(None, 1, 0) if (name or '').casefold() == 'acad.exe'}


def records():
    folder = Path(desktop_profile()['LOCALAPPDATA']) / 'jg-autocad-mcp' / 'instances'
    actual = running_autocad()
    if not actual:
        return
    for file in folder.glob('jg-autocad-*.json'):
        match = _PIPE_NAME.fullmatch(file.stem)
        if not match or int(match[1]) not in actual:
            continue
        if file.is_symlink() or not file.is_file():
            continue
        try:
            with file.open('rb') as source:
                data = source.read(513)
            if len(data) > 512:
                continue
            record = json.loads(data.decode('utf-8-sig'))
            if record == {'pid': int(match[1]), 'pipe': file.stem}:
                yield record
        except (OSError, ValueError, RecursionError):
            continue


class AutoCadBridgeError(SceneSelectionError):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


def _transfer(pipe, deadline, *, data=None, length=None):
    event = win32event.CreateEvent(None, True, False, None)
    try:
        overlapped = pywintypes.OVERLAPPED()
        overlapped.hEvent = event
        buffer = win32file.AllocateReadBuffer(length) if data is None else data
        if data is None:
            status, _ = win32file.ReadFile(pipe, buffer, overlapped)
        else:
            status, _ = win32file.WriteFile(pipe, data, overlapped)
        if status not in (0, _IO_PENDING):
            raise OSError('AutoCAD pipe operation failed', status)
        remaining = max(1, int((deadline - monotonic()) * 1000))
        if win32event.WaitForSingleObject(event, remaining) != win32event.WAIT_OBJECT_0:
            win32file.CancelIo(pipe)
            try:
                win32file.GetOverlappedResult(pipe, overlapped, True)
            except pywintypes.error:
                pass
            raise TimeoutError('AutoCAD pipe response timed out')
        done = win32file.GetOverlappedResult(pipe, overlapped, False)
        if not done:
            raise ConnectionError('AutoCAD pipe closed')
        return bytes(buffer[:done]) if data is None else done
    finally:
        event.Close()


def _receive(pipe, size, deadline):
    result = bytearray()
    while len(result) < size:
        if monotonic() >= deadline:
            raise TimeoutError('AutoCAD pipe response timed out')
        result.extend(_transfer(pipe, deadline, length=size - len(result)))
    return bytes(result)


def request(record, payload, timeout=15):
    pid, pipe_name = record.get('pid'), record.get('pipe')
    match = _PIPE_NAME.fullmatch(pipe_name) if isinstance(pipe_name, str) else None
    if not match or type(pid) is not int or pid != int(match[1]):
        raise SceneSelectionError('AutoCAD 桥接记录有误，请重新扫描。')
    name = '\\\\.\\pipe\\' + pipe_name
    deadline = monotonic() + timeout
    body = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode('utf-8')
    if len(body) > _MAX_FRAME:
        raise SceneSelectionError('AutoCAD 请求过大，请拆分批次。')
    win32pipe.WaitNamedPipe(name, max(1, min(500, int(timeout * 1000))))
    pipe = win32file.CreateFile(name, 0xC0000000, 0, None, 3, 0x40000000, None)
    try:
        peer_pid = wintypes.ULONG()
        if not _SERVER_PID(int(pipe), ctypes.byref(peer_pid)) or peer_pid.value != pid:
            raise SceneSelectionError('AutoCAD 桥接进程与场景不符，请重新选择。')
        frame = struct.pack('<I', len(body)) + body
        sent = 0
        while sent < len(frame):
            sent += _transfer(pipe, deadline, data=frame[sent:])
        size = struct.unpack('<I', _receive(pipe, 4, deadline))[0]
        if not 1 < size <= _MAX_FRAME:
            raise ConnectionError('Invalid AutoCAD response size')
        result = json.loads(_receive(pipe, size, deadline).decode('utf-8'))
    finally:
        pipe.Close()
    if isinstance(result, dict):
        if result.get('ok') is True and isinstance(result.get('result'), dict):
            return result['result']
        if result.get('ok') is False and isinstance(result.get('message'), str):
            raise AutoCadBridgeError(result.get('code', 'AUTOCAD'), result['message'])
    raise ConnectionError('Invalid AutoCAD response envelope')


def _row(record, response):
    if response.get('pid') != record['pid'] or not re.fullmatch(r'[a-f0-9]{32}', response.get('id', '')):
        raise SceneSelectionError('AutoCAD 文档身份不完整。')
    return scene_row('autocad', response['id'], record['pid'], response['path'], response['count'], response['version'])


def discover_autocad(publish):
    found = []
    def inspect(record):
        try:
            return _row(record, request(record, {'op': 'discover'}, timeout=1.5))
        except (OSError, SceneSelectionError, KeyError, TypeError, pywintypes.error, ValueError):
            return None

    with ThreadPoolExecutor(max_workers=16) as workers:
        found = list(workers.map(inspect, list(records())[:16]))
    for row in found:
        if row is not None:
            publish(row)
    if any(row is None for row in found):
        raise SceneSelectionError('部分 AutoCAD 窗口暂时无法读取。')


def scene_call(op, params=None):
    target = selected_scene('autocad')
    matches = [record for record in records() if record['pid'] == target['pid']]
    if len(matches) != 1:
        # A stale record from a previous process can share a reused PID. Resolve with a
        # PID-checked ping rather than treating the first record as the active bridge.
        alive = []
        for record in matches[:8]:
            try:
                if request(record, {'op': 'ping'}, timeout=.4) == {'pid': target['pid']}:
                    alive.append(record)
            except (OSError, ValueError, pywintypes.error):
                continue
        if len(alive) != 1:
            raise SceneSelectionError('AutoCAD 进程已关闭或桥接器未启动，请重新连接场景。')
        matches = alive
    require_same_scene(target, selected_scene('autocad'))
    payload = {**(params or {}), 'op': op, 'pid': target['pid'], 'id': target['id'], 'path': target['path']}
    try:
        result = request(matches[0], payload)
    except (TimeoutError, ConnectionError, pywintypes.error) as exc:
        if op in ('edit', 'undo', 'export'):
            raise SceneSelectionError('AutoCAD 操作结果无法确认，请先核对图纸或导出文件，避免重发。') from exc
        raise SceneSelectionError('AutoCAD 连接暂时不可用，请检查当前图纸和连接器。') from exc
    if op == 'info':
        require_same_scene(target, _row(matches[0], result))
    return result
