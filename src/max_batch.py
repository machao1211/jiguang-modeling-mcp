# SPDX-License-Identifier: Apache-2.0
"""Create batches of named primitives in the approved 3ds Max scene."""
from dataclasses import dataclass
import json
import re
from unicodedata import normalize

from maxmcp import server
from scene_guard import Scene, approved_scene


MAX_SCRIPT_LENGTH = 2000
MAX_OBJECTS = 12
MAX_COORDINATE = 10_000_000
MIN_SIZE = 0.001
MAX_SIZE = 1_000_000
_FIELDS = {'box': 6, 'chamferbox': 7, 'cylinder': 5, 'sphere': 4}
_CALL = re.compile(r'''(box|chamferbox|cylinder|sphere)[ \t]*\([ \t]*(['"])([^'"\\]*)\2[ \t]*,([^()]*)\)''')
_NUMBER = re.compile(r'[+-]?(?:(?:0+|[1-9][0-9]*)|[0-9]+\.[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?')


@dataclass(frozen=True)
class BatchObject:
    kind: str
    name: str
    position: tuple[float, float, float]
    sizes: tuple[float, ...]


def batch_name_key(name, prefix):
    """Validate a Max node name before interpolation and normalize it for duplicate checks."""
    if (not isinstance(name, str) or not 1 <= len(name) <= 48 or name != name.strip(' ')
            or not any(ch.isalnum() for ch in name)
            or not all((ord(ch) <= 0xffff and ch.isalnum()) or ch in ' _-.' for ch in name)):
        raise ValueError(f'{prefix}的名称须为 1–48 字符，可使用文字、数字、空格、下划线、连字符和点。')
    return normalize('NFC', name.casefold())


def validate_batch(script: str) -> list[BatchObject]:
    """Parse the whole batch before approval or execution and raise ValueError on invalid input."""
    if not isinstance(script, str) or len(script) > MAX_SCRIPT_LENGTH:
        raise ValueError(f'建模脚本须为不超过 {MAX_SCRIPT_LENGTH} 字符的文本。')
    objects = []
    names = set()
    for line_number, line in enumerate(script.replace('\r\n', '\n').split('\n'), 1):
        line = line.strip(' \t')
        if not line:
            continue
        prefix = f'第 {line_number} 行'
        if len(objects) >= MAX_OBJECTS:
            raise ValueError(f'{prefix}超出每批 {MAX_OBJECTS} 个物体的上限。')
        call = _CALL.fullmatch(line)
        if not call:
            raise ValueError(f'{prefix}须为一条 box、chamferbox、cylinder 或 sphere 调用。')
        kind, _, name, arguments = call.groups()
        key = batch_name_key(name, prefix)
        if key in names:
            raise ValueError(f'{prefix}的物体名称与同批其他物体重名。')
        fields = [field.strip(' \t') for field in arguments.split(',')]
        if len(fields) != _FIELDS[kind] or any(not _NUMBER.fullmatch(field) for field in fields):
            raise ValueError(f'{prefix}的 {kind} 需要 {_FIELDS[kind]} 个十进制坐标和尺寸参数。')
        x, y, z, *sizes = map(float, fields)
        if any(not -MAX_COORDINATE <= value <= MAX_COORDINATE for value in (x, y, z)):
            raise ValueError(f'{prefix}的坐标须在 ±{MAX_COORDINATE} 系统单位以内。')
        if any(not MIN_SIZE <= size <= MAX_SIZE for size in sizes):
            raise ValueError(f'{prefix}的尺寸须在 {MIN_SIZE} 至 {MAX_SIZE} 系统单位之间。')
        if kind == 'chamferbox' and sizes[3] >= min(sizes[:3]) / 2:
            raise ValueError(f'{prefix}的 chamferbox 圆角半径须小于宽、深、高中最小值的一半。')
        names.add(key)
        objects.append(BatchObject(kind, name, (x, y, z), tuple(sizes)))
    if not objects:
        raise ValueError('建模脚本至少需要一条物体创建指令。')
    return objects


def _maxscript(objects: list[BatchObject], scene: Scene) -> str:
    specs = []
    for obj in objects:
        x, y, z = obj.position
        if obj.kind == 'sphere':
            z += obj.sizes[0]
        # Decimal literals avoid MAXScript's unit suffixes and float exponent parsing.
        position = ','.join(f'{value:.9f}' for value in (x, y, z))
        sizes = ','.join(f'{value:.9f}' for value in obj.sizes)
        specs.append(f'#(#{obj.kind}, "{obj.name}", [{position}], {sizes})')

    # MAXScript treats a newline between constructor keyword arguments as a statement break.
    constructor = '''local batchNode = case batchSpec[1] of (
                                        #box: (box name:batchName pos:(batchSpec[3]) width:(batchSpec[4]) length:(batchSpec[5]) height:(batchSpec[6]) lengthsegs:1 widthsegs:1 heightsegs:1)
                                        #chamferbox: (chamferBox name:batchName pos:(batchSpec[3]) width:(batchSpec[4]) length:(batchSpec[5]) height:(batchSpec[6]) fillet:(batchSpec[7]) width_segments:1 length_segments:1 height_segments:1 fillet_segments:6 smooth:true)
                                        #cylinder: (cylinder name:batchName pos:(batchSpec[3]) radius:(batchSpec[4]) height:(batchSpec[5]) heightsegs:1 capsegs:1 sides:32 smooth:true)
                                        #sphere: (sphere name:batchName pos:(batchSpec[3]) radius:(batchSpec[4]) segments:32 hemisphere:0.0)
                                    )
                                    if (isValidNode batchNode) and batchNode.name == batchName do append batchNodes batchNode'''
    return batch_maxscript(f"#({', '.join(specs)})", scene, constructor, name_index=2)


def batch_maxscript(specs, scene: Scene, constructor, *, name_index, undo_title='JG Create Batch'):
    """Check the target, run a trusted constructor, and report only verified creations."""
    same_units = 'false'
    if scene.units_per_mm is not None and 0 < scene.units_per_mm < float('inf'):
        # Compare at the same precision as the scene snapshot, which serializes as text.
        same_units = f'((((units.decodeValue "1mm") as string) as float) == {scene.units_per_mm})'
    return rf'''(
    local batchSpecs = {specs}
    local batchPath = {json.dumps(scene.filename, ensure_ascii=False)}
    local batchRoot = {json.dumps(scene.root, ensure_ascii=False)}
    local currentFile = if maxFileName == "" then "" else (maxFilePath + maxFileName)
    local batchSameScene = (currentFile == batchPath and
        ((getHandleByAnim rootNode) as string) == batchRoot and
        (currentTime as integer) == {scene.frame})
    if not (batchSameScene and {same_units} and objects.count == {scene.count} and
            selection.count == {getattr(scene, 'selected_count', len(scene.selection))} and
            getSaveRequired() == {str(scene.dirty).lower()}) then "[\"scene_changed\",0,[]]" else (
        local batchCollision = 0
        for i = 1 to batchSpecs.count while batchCollision == 0 do (
            if (getNodeByName (batchSpecs[i][{name_index}]) exact:true ignoreCase:true) != undefined do batchCollision = i
        )
        if batchCollision > 0 then ("[\"duplicate\"," + (batchCollision as string) + ",[]]") else (
            local batchNodes = #()
            local batchFailed = 0
            undo "{undo_title}" on (
                with animate off (
                    in coordsys world (
                        for i = 1 to batchSpecs.count while batchFailed == 0 do (
                            try (
                                local batchSpec = batchSpecs[i]
                                local batchName = batchSpec[{name_index}]
                                if (getNodeByName batchName exact:true ignoreCase:true) == undefined do (
                                    {constructor}
                                )
                                if batchNodes.count != i do batchFailed = i
                            ) catch (batchFailed = i)
                        )
                    )
                )
            )
            currentFile = if maxFileName == "" then "" else (maxFilePath + maxFileName)
            local batchVerified = (objects.count == ({scene.count} + batchNodes.count) and
                currentFile == batchPath and ((getHandleByAnim rootNode) as string) == batchRoot)
            local batchHandles = "["
            for i = 1 to batchSpecs.count while batchVerified do (
                local batchMatches = getNodeByName (batchSpecs[i][{name_index}]) exact:true ignoreCase:true all:true
                if i <= batchNodes.count then (
                    if batchMatches.count == 1 and batchMatches[1] == batchNodes[i] then (
                        if i > 1 do batchHandles += ","
                        -- Native scene_delta and get_object_properties use AnimHandles, not INode handles.
                        batchHandles += (trimRight ((getHandleByAnim batchNodes[i]) as string) "P")
                    ) else batchVerified = false
                ) else if batchMatches.count != 0 do batchVerified = false
            )
            if batchVerified then (
                local batchStatus = if batchFailed == 0 then "complete" else "stopped"
                "[\"" + batchStatus + "\"," + (batchFailed as string) + "," + batchHandles + "]]"
            ) else "[\"unknown\",0,[]]"
        )
    )
)'''


def batch_approval(tool, client):
    approval = approved_scene.get()
    if (approval and approval[0] == tool and approval[1].pipe
            and client.expected_pipe == approval[1].pipe and client.transport == 'pipe'):
        return approval


def batch_approval_error(names):
    message = '本批建模未绑定所选 Max 场景。'
    receipt = dict(status='blocked', complete=False, created=[], remaining=names,
                   failed=dict(reason='approval_required', message=message))
    return json.dumps(dict(receipt, error=message, retryable=False, details=receipt), ensure_ascii=False)


def submit_batch(client, command, names):
    """Send a single scene write and distinguish partial work from unknown outcomes."""
    receipt = dict(status='blocked', created=[], complete=False, failed=None, remaining=names)
    try:
        response = client.send_command(command)
        status, index, handles = json.loads(response['result'])
        if (response.get('success') is not True or type(index) is not int or not isinstance(handles, list)
                or any(type(handle) is not int or handle <= 0 for handle in handles)
                or len(set(handles)) != len(handles)):
            raise ValueError('批量建模回执格式错误。')
        created = [dict(name=name, handle=handle) for name, handle in zip(names, handles)]
        if status == 'complete' and index == 0 and len(handles) == len(names):
            return json.dumps(dict(status='complete', created=created, complete=True, failed=None, remaining=[]),
                              ensure_ascii=False)
        if status == 'stopped' and 1 <= index <= len(names) and len(handles) == index - 1:
            message = 'Max 已停止创建。请根据现场复核结果检查失败项。'
            receipt['failed'] = dict(name=names[index - 1], reason='creation_stopped', message=message)
            if created:
                receipt.update(status='partial', created=created, remaining=names[index - 1:])
                return json.dumps(receipt, ensure_ascii=False)
        elif status == 'duplicate' and 1 <= index <= len(names) and not handles:
            message = 'Max 场景已有同名物体，本批未创建。'
            receipt['failed'] = dict(name=names[index - 1], reason='duplicate_name', message=message)
        elif status == 'scene_changed' and index == 0 and not handles:
            message = 'Max 场景在写入前发生变化，本批未创建。'
            receipt['failed'] = dict(reason='scene_changed', message=message)
        else:
            raise ValueError('批量建模回执与请求不一致。')
    except Exception:
        # Any transport or receipt failure may follow a scene write.
        message = '无法核实 Max 建模结果。请检查所选场景，避免重发整批。'
        receipt.update(status='unknown', remaining=[], unverified=names,
                       failed=dict(reason='unverified', message=message))
    return json.dumps(dict(receipt, error=message, retryable=False, details=receipt), ensure_ascii=False)


def create_batch(script: str) -> str:
    """按底面中心创建最多 12 个物体，每行一个。支持 box("名称",x,y,z,宽,深,高)、
    chamferbox("名称",x,y,z,宽,深,高,圆角半径)、cylinder("名称",x,y,z,半径,高) 和
    sphere("名称",x,y,z,半径)。圆角半径须小于宽、深、高中最小值的一半。检查 complete 和 remaining。"""
    objects = validate_batch(script)
    names = [obj.name for obj in objects]
    client = server.client
    approval = batch_approval('create_batch', client)
    if not approval:
        return batch_approval_error(names)
    return submit_batch(client, _maxscript(objects, approval[1]), names)
