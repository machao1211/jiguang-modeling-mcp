# SPDX-License-Identifier: Apache-2.0
"""Read back completed Max edits before issuing a continuation."""

import asyncio
from dataclasses import replace
import json
from time import sleep

from scene_guard import Blocked, Scene, snapshot
from scenes import SceneSelectionError


class VerificationPending(Blocked):
    """The completed edit still needs a read-only verification."""


_READ_TIMEOUT = 2.0
_READ_BACKOFF = (0, 0.08, 0.16, 0.32)
_JOURNAL_UPDATING = '读取期间场景变更记录仍在更新。'
CREATE_TOOLS = {'create_object', 'create_batch', 'create_mesh_batch', 'merge_max_asset', 'clone_objects',
                'create_floor', 'create_planting'}


def _require_same_document(before, after):
    fields = dict(revision=after.revision, dirty=after.dirty,
                  count=after.count, selection=after.selection)
    if hasattr(before, 'selection_count'):
        fields['selection_count'] = after.selection_count
    if after != replace(before, **fields):
        raise Blocked('写入后 Max 窗口、文档或时间帧已变化。')


def _journal(client, before, params):
    previous_pipe = client.expected_pipe
    client.expected_pipe = before.pipe
    try:
        raw = client.send_command(json.dumps(params), cmd_type='native:scene_delta', timeout=_READ_TIMEOUT)
        data = json.loads(raw['result'])
    except SceneSelectionError as exc:
        raise Blocked(str(exc)) from exc
    except (KeyError, TypeError, ValueError) as exc:
        raise Blocked('Max 返回的场景变更记录无效。') from exc
    finally:
        client.expected_pipe = previous_pipe
    if (not isinstance(data, dict) or data.get('journal') is not True
            or type(data.get('currentSeq')) is not int or data['currentSeq'] < before.revision):
        raise Blocked('Max 场景变更记录缺失或版本回退。')
    return data


def saved_snapshot(client, before):
    """Read a saved document without repeating the save when Max refreshes plug-in caches."""
    for delay in _READ_BACKOFF:
        if delay:
            sleep(delay)
        try:
            after = snapshot(client, timeout=_READ_TIMEOUT)
        except Blocked as exc:
            if str(exc) != _JOURNAL_UPDATING:
                raise
            continue
        if after.revision == before.revision:
            return after
        if after != replace(before, filename=after.filename, dirty=False, revision=after.revision):
            break
        # Forest 8 invalidates eight channels per node during save. Accept only
        # this complete notification set, never unrelated edits or missing events.
        data = _journal(client, before, {'unchanged_since': before.revision})
        changes = data.get('changes')
        if (data.get('since') != before.revision or data['currentSeq'] != after.revision
                or not isinstance(changes, list) or len(changes) != after.revision - before.revision
                or not changes or data.get('counts', {}).get('changed') != len(changes)):
            break
        channels = ('geometry_changed', 'topology_changed', 'mapping_changed', 'extension_channel_changed',
                    'model_changed', 'render_properties_changed', 'display_properties_changed',
                    'subobject_selection_changed')
        refreshed = {}
        for seq, event in enumerate(changes, before.revision + 1):
            handle = event.get('handle')
            if (type(handle) is not int or handle <= 0 or event.get('class') != 'ReferenceTarget'
                    or event.get('seq') != seq):
                raise Blocked('保存时检测到其他场景变更，请重新预检。')
            refreshed.setdefault(handle, []).append(event.get('type'))
        if any(tuple(events) != channels for events in refreshed.values()):
            break
        handles = ','.join(map(str, refreshed))
        query = f'(for h in #({handles}) where classOf (getAnimByHandle h) != Forest_Pro collect h) as string'
        previous_pipe = client.expected_pipe
        client.expected_pipe = before.pipe
        try:
            reply = client.send_command(query, timeout=_READ_TIMEOUT)
        finally:
            client.expected_pipe = previous_pipe
        if reply.get('success') is not True or reply.get('result') != '#()':
            break
        if snapshot(client, timeout=_READ_TIMEOUT) == after:
            return after
    raise Blocked('保存后场景仍在变化，请重新预检，未执行建模。')


def prepare_creation(client, before):
    """Anchor the native journal cursor only when the explicit revision is zero."""
    if before.revision:
        return
    try:
        baseline = _journal(client, before, {'capture': True})
    except Blocked:
        raise
    except Exception as exc:
        raise Blocked('写入前无法建立 Max 场景变更记录。') from exc
    if (baseline.get('baseline') is not True or baseline['currentSeq'] != 0
            or type(baseline.get('objectCount')) is not int or baseline['objectCount'] != before.count):
        raise Blocked('建立 Max 场景变更基线时目标已变化。')


def _created_objects(tool, result):
    single = tool == 'create_object'
    created = [result] if single else result.get('nodes' if tool == 'clone_objects' else 'created')
    if not isinstance(created, list) or (not created and tool != 'execute_python'):
        raise Blocked('写入回执缺少已创建对象清单。')
    objects = {}
    for entry in created:
        if not isinstance(entry, dict) or not isinstance(entry.get('name'), str) or not entry['name'].strip():
            raise Blocked('写入回执缺少有效的对象名称。')
        handle = entry.get('handle')
        if not (single and 'handle' not in entry):
            if type(handle) is not int or handle <= 0 or handle in objects:
                raise Blocked('写入回执中的对象句柄无效或重复。')
        objects[handle] = entry['name']
    return objects


def _verify_creation_changes(data, before, expected):
    start, head = before.revision, data['currentSeq']
    changes, counts = data.get('changes'), data.get('counts')
    if (type(data.get('since')) is not int or data['since'] != start or data.get('unchanged') is not False
            or not isinstance(changes, list) or not changes or len(changes) != head - start
            or not isinstance(counts, dict) or type(counts.get('changed')) is not int
            or counts['changed'] != len(changes)):
        raise Blocked('Max 场景变更记录不完整，无法核对本次新增对象。')

    added = set()
    name_only = expected.get(None)
    for seq, change in enumerate(changes, start + 1):
        if not isinstance(change, dict) or type(change.get('seq')) is not int or change['seq'] != seq:
            raise Blocked('Max 场景变更记录存在序号缺口。')
        kind, handle, name = change.get('type'), change.get('handle'), change.get('name')
        if kind == 'deleted':
            raise Blocked('创建对象期间 Max 记录了删除操作。')
        if (type(handle) is not int or handle <= 0 or not isinstance(kind, str) or not kind
                or not isinstance(name, str) or name != expected.get(handle, name_only)):
            raise Blocked('Max 场景包含不属于本次新增对象的变更。')
        if kind == 'added':
            if handle in added:
                raise Blocked('Max 场景重复记录了同一对象的新增。')
            added.add(handle)

    if name_only is not None:
        if len(added) != 1 or any(change['handle'] not in added for change in changes):
            raise Blocked('Max 场景变更与回执中的对象名称不一致。')
    elif added != expected.keys():
        raise Blocked('Max 场景缺少回执对象的新增记录。')


def _verify_group(client, before, args):
    """Check the actual group head and exact member handles, even with duplicate scene names."""
    members = {name: handle for name, handle, unique in before.selection if unique}
    expected = {members[name] for name in args['names']}
    first = min(expected)
    if type(first) is not int or first <= 0:
        raise Blocked('无法核对成组对象的编号。')
    query = rf'''(
        local member = getAnimByHandle {first}
        local head = if isValidNode member and isGroupMember member then member.parent else undefined
        if not (isValidNode head and isGroupHead head) then "null" else (
            local ids = ""
            for n in head.children where isGroupMember n do (
                if ids.count > 0 do ids += ","
                ids += trimRight ((getHandleByAnim n) as string) "P"
            )
            "[\"" + (MCP_Server.escapeJsonString head.name) + "\",[" + ids + "]]"
        )
    )'''
    previous = client.expected_pipe
    client.expected_pipe = before.pipe
    try:
        raw = client.send_command(query, timeout=_READ_TIMEOUT)
        group = json.loads(raw['result']) if raw.get('success') is True else None
    finally:
        client.expected_pipe = previous
    name = args.get('name') or args.get('group')
    if not group or (name and group[0] != name) or set(group[1]) != expected:
        raise Blocked('实际组名或组成员与请求不一致，请检查层级，避免重复成组。')


async def verify_edit(client, before, tool, args, response) -> Scene:
    """Verify an edit using read-only operations against the original document."""
    creation = tool in CREATE_TOOLS
    result = response.get('result')
    if (creation or tool == 'execute_python') and not isinstance(result, dict):
        raise Blocked('写入回执缺少可核对的结果。')
    if tool in ('create_floor', 'create_planting') and result.get('needsDiscovery') is True:
        if result.get('created') != [] or snapshot(client, timeout=_READ_TIMEOUT) != before:
            raise Blocked('插件检索期间现场有变化，请先检查已创建对象。')
        return before
    expected = _created_objects(tool, result) if creation or tool == 'execute_python' else None
    if tool == 'clone_objects' and len(expected) != len(args['names']):
        raise Blocked('克隆回执与请求数量不一致，请核对已有实例。')
    if creation:
        expected_count = before.count + len(expected)
    elif tool == 'execute_python':
        expected_count = result.get('objectCount')
        if (type(expected_count) is not int or expected_count < len(expected)
                or type(result.get('complete')) is not bool):
            raise Blocked('Python 写入回执缺少有效的场景对象总数或完成状态。')

    previous = None
    mismatch = None
    for delay in _READ_BACKOFF:
        if delay:
            await asyncio.sleep(delay)
        reading_zero_cursor = False
        try:
            after = snapshot(client, timeout=_READ_TIMEOUT)
            _require_same_document(before, after)
            if after.revision < before.revision:
                raise Blocked('Max 场景变更版本回退。')
            if expected is None:
                if tool == 'manage_groups' and args.get('action') == 'create':
                    _verify_group(client, before, args)
                    checked = snapshot(client, timeout=_READ_TIMEOUT)
                    if checked != after:
                        # Max publishes link, group and selection events in separate ticks.
                        # Check the actual membership again once the revision settles.
                        if (checked.revision <= after.revision or
                                checked != replace(after, revision=checked.revision)):
                            raise Blocked('核对组成员时场景发生变化，请重新检查层级。')
                        continue
                if tool == 'select_objects':
                    # Reselecting an already selected node can still enqueue a
                    # selection event. Allow a true no-op only after the last read.
                    if previous != after or (after.revision == before.revision and delay != _READ_BACKOFF[-1]):
                        previous = after
                        continue
                return after
            if creation and not before.count <= after.count <= expected_count:
                raise Blocked('Max 场景对象数超出本次新增的预期范围。')
            if after.count != expected_count:
                mismatch = 'Max 场景对象总数与写入回执不符。'
                previous = None
                continue
            if creation and after.revision == before.revision:
                mismatch = 'Max 场景缺少本次新增对象的变更记录。'
                previous = None
                continue
            mismatch = None
            if after != previous:
                previous = after
                continue
            if not creation:
                return after

            # A zero revision uses a connection-local cursor. Reading it advances
            # that cursor, so failure after this point cannot be verified again.
            reading_zero_cursor = before.revision == 0
            params = {} if reading_zero_cursor else {'unchanged_since': before.revision}
            changes = _journal(client, before, params)
            _verify_creation_changes(changes, before, expected)
            if changes['currentSeq'] == after.revision:
                return after
            if reading_zero_cursor or changes['currentSeq'] < after.revision:
                raise Blocked('核对新增记录时 Max 场景版本已变化。')
            previous = None
        except Blocked as exc:
            if str(exc) != _JOURNAL_UPDATING:
                raise
            previous = None
        except SceneSelectionError as exc:
            raise Blocked(str(exc)) from exc
        except (TimeoutError, ConnectionError) as exc:
            if str(exc) == 'Max instance changed; operation cancelled.':
                raise Blocked('写入后 Max 实例已切换。') from exc
            if reading_zero_cursor:
                raise Blocked('Max 未能完整回读从零版本开始的变更记录。') from exc
            previous = None
        except Exception as exc:
            raise Blocked('写入后无法读取 Max 场景。') from exc

    if mismatch:
        raise Blocked(mismatch)
    raise VerificationPending('写入后的 Max 场景暂未稳定回读。')
