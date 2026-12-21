# SPDX-License-Identifier: Apache-2.0
"""Connect to a single Blender document chosen by the desktop scene selector."""
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection, HTTPException
import json
from pathlib import Path
import re

from scenes import SceneSelectionError, require_same_scene, scene_row, selected_scene


PROTOCOL = 2
MAX_REPLY = 1_048_576


def blender_processes():
    from win32ts import WTSEnumerateProcesses

    return {pid for _, pid, name, _ in WTSEnumerateProcesses(None, 1, 0)
            if (name or '').casefold() == 'blender.exe'}


def registry_directory():
    from desktop_profile import desktop_profile

    return Path(desktop_profile()['LOCALAPPDATA']) / 'jg-blender-mcp' / 'instances'


def read_record(directory, pid):
    filename = directory / f'pid-{pid}.json'
    try:
        if filename.resolve() != filename or not filename.is_file():
            raise ValueError()
        with filename.open('rb') as stream:
            raw = stream.read(8193)
        record = json.loads(raw) if len(raw) <= 8192 else None
        if (not isinstance(record, dict) or record.get('protocol') != PROTOCOL
                or record.get('pid') != pid or type(record.get('port')) is not int
                or not 1 <= record['port'] <= 65535
                or not re.fullmatch('[a-f0-9]{64}', record.get('token', ''))
                or not re.fullmatch('[a-f0-9]{32}', record.get('instance', ''))):
            raise ValueError()
    except (OSError, TypeError, ValueError, RecursionError) as exc:
        raise SceneSelectionError('Blender 桥接器未就绪，请在「选择软件场景」检查插件并刷新。') from exc
    return record


def bridge_request(record, action, *, target=None, parameters=None, timeout=2, writes=False):
    connection = HTTPConnection('127.0.0.1', record['port'], timeout=timeout)
    try:
        body = json.dumps(dict(action=action, target=target, parameters=parameters or {}),
                          ensure_ascii=False, allow_nan=False).encode('utf-8')
        connection.request('POST', '/v1', body=body, headers={
            'Authorization': 'Bearer ' + record['token'],
            'Content-Type': 'application/json',
        })
        response = connection.getresponse()
        raw = response.read(MAX_REPLY + 1)
        if response.status != 200 or len(raw) > MAX_REPLY:
            raise ValueError()
        result = json.loads(raw)
        if (not isinstance(result, dict) or type(result.get('ok')) is not bool
                or result.get('instance') != record['instance']):
            raise ValueError()
    except (OSError, HTTPException, ValueError, RecursionError) as exc:
        message = ('Blender 写入结果未能确认，请检查目标场景，避免重复提交。' if writes else
                   'Blender 桥接器无法读取当前场景，请刷新连接。')
        raise SceneSelectionError(message) from exc
    finally:
        connection.close()
    return result


def scene_from_bridge(record, row):
    if not isinstance(row, dict) or row.get('pid') != record['pid']:
        raise SceneSelectionError('Blender 返回的进程与桥接记录不一致。')
    identifier = row.get('id', '')
    if not isinstance(identifier, str) or not identifier.startswith(record['instance'] + ':'):
        raise SceneSelectionError('Blender 返回的场景与桥接记录不一致。')
    return scene_row('blender', identifier, record['pid'], row.get('path'), row.get('count'),
                     row.get('version'))


def discover_blender(publish):
    directory = registry_directory()
    pids = sorted(pid for pid in blender_processes() if (directory / f'pid-{pid}.json').exists())

    def query(pid):
        record = read_record(directory, pid)
        response = bridge_request(record, 'discover')
        rows = response.get('result')
        if not response['ok'] or not isinstance(rows, list) or len(rows) > 32:
            raise SceneSelectionError('未能读取 Blender 场景列表。')
        return [scene_from_bridge(record, row) for row in rows]

    failed = len(pids) > 32
    with ThreadPoolExecutor(max_workers=32) as pool:
        pending = [pool.submit(query, pid) for pid in pids[:32]]
        for future in pending:
            try:
                for row in future.result():
                    publish(row)
            except SceneSelectionError:
                failed = True
    if failed:
        raise SceneSelectionError('部分 Blender 场景暂时无法读取。')


def selected_blender_request(action, parameters=None, *, revision=None, timeout=2):
    target = selected_scene('blender')
    pid = target['pid']
    if pid not in blender_processes():
        raise SceneSelectionError('目标 Blender 进程已关闭，请刷新后重新选择。')
    record = read_record(registry_directory(), pid)
    request_target = {key: target[key] for key in ('id', 'pid', 'path', 'version')}
    if not target['id'].startswith(record['instance'] + ':'):
        raise SceneSelectionError('目标 Blender 实例已重启，请刷新后重新选择。')
    if revision is not None:
        request_target['revision'] = revision
    require_same_scene(target, selected_scene('blender'))
    response = bridge_request(record, action, target=request_target, parameters=parameters,
                              timeout=timeout, writes=revision is not None)
    if response['ok']:
        try:
            require_same_scene(target, scene_from_bridge(record, response.get('scene')))
        except SceneSelectionError as exc:
            if revision is not None:
                raise SceneSelectionError('Blender 已返回写入结果，但场景绑定发生变化，请只读复核。') from exc
            raise
    return {key: value for key, value in response.items() if key not in ('instance', 'scene')}
