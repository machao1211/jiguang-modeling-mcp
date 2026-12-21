# SPDX-License-Identifier: Apache-2.0
"""Measure individual shell joints without editing the selected Max document."""
import json
import struct
from math import isclose, isfinite

from maxmcp.tool_response import ToolEnvelope
from scene_guard import Blocked, snapshot
from scenes import SceneSelectionError


AXES = ('x', 'y', 'z')
MAX_PAIRS = 32
SCOPE = '仅检查指定物体对的接缝与搭接范围。材质透光、位移、渲染设置和其余接缝须另行核对。'


def build_contact_read(scene, names):
    """Request fixed geometry properties. Serialize Max floats by bit value to keep sub-mm precision."""
    name_array = ','.join(json.dumps(name, ensure_ascii=False) for name in names)
    root = json.dumps(scene.root, ensure_ascii=False)
    path = json.dumps(scene.filename, ensure_ascii=False)
    dirty = str(scene.dirty).lower()
    return rf'''(
    fn vectorBits point = (
        "[" + ((bit.floatAsInt point.x) as string) + "," +
        ((bit.floatAsInt point.y) as string) + "," + ((bit.floatAsInt point.z) as string) + "]"
    )
    local sameDocument = ((maxFilePath + maxFileName) == {path} and
        ((getHandleByAnim rootNode) as string) == {root} and objects.count == {scene.count} and
        ((currentTime as integer) == {scene.frame}) and selection.count == {getattr(scene, 'selected_count', len(scene.selection))} and
        (getSaveRequired() == {dirty}))
    if not sameDocument then "scene_changed" else (
        local requested = #({name_array})
        local out = stringStream ""
        format "[%,[" (bit.floatAsInt (units.decodeValue "1mm")) to:out
        for i = 1 to requested.count do (
            if i > 1 do format "," to:out
            local matches = getNodeByName requested[i] exact:true ignoreCase:true all:true
            if matches.count != 1 then (
                if matches.count == 0 then format "null" to:out else format "false" to:out
            ) else (
                local node = matches[1]
                local data = try (
                    local bounds = nodeGetBoundingBox node (matrix3 1)
                    local tm = node.objectTransform
                    local isBox = (classOf node.baseObject == Box)
                    local modified = node.modifiers.count != 0
                    "[" + (vectorBits bounds[1]) + "," + (vectorBits bounds[2]) + "," +
                    (isBox as string) + "," + (modified as string) + "," + (node.isHidden as string) + "," +
                    (node.renderable as string) + ",[" + (vectorBits tm.row1) + "," +
                    (vectorBits tm.row2) + "," + (vectorBits tm.row3) + "]]"
                ) catch ("true")
                format "%" data to:out
            )
        )
        format "]]" to:out
        out as string
    )
)'''


def decode_float(bits):
    if type(bits) is not int or not -2**31 <= bits < 2**31:
        raise ValueError('无效坐标')
    value = struct.unpack('<f', struct.pack('<i', bits))[0]
    if not isfinite(value):
        raise ValueError('无效坐标')
    return value


def decode_vector(bits):
    if not isinstance(bits, list) or len(bits) != 3:
        raise ValueError('无效坐标')
    return tuple(map(decode_float, bits))


def read_bounds(data):
    if data is None:
        return None, ['not_found']
    if data is False:
        return None, ['duplicate_name']
    if data is True:
        return None, ['bounds_unavailable']
    low, high, box, modified, hidden, renderable, basis = data
    low, high = decode_vector(low), decode_vector(high)
    if not all(type(flag) is bool for flag in (box, modified, hidden, renderable)) or len(basis) != 3:
        raise ValueError('无效几何信息')
    basis = tuple(map(decode_vector, basis))
    aligned = all(sum(v != 0 for v in direction) == 1 for direction in (*basis, *zip(*basis)))
    reasons = [reason for valid, reason in (
        (box, 'not_box'), (not modified, 'modifiers'), (not hidden, 'hidden'), (renderable, 'non_renderable'),
        (aligned, 'not_axis_aligned'), (all(a < b for a, b in zip(low, high)), 'degenerate_bounds'),
    ) if not valid]
    return (low, high), reasons


def measure_contact(lower, upper, axis, bounds, units_per_mm):
    """Compare the requested faces and the projections on the two remaining axes."""
    low_side, low_notes = bounds[lower]
    high_side, high_notes = bounds[upper]
    reasons = [dict(object=name, reason=reason)
               for name, notes in ((lower, low_notes), (upper, high_notes)) for reason in notes]
    result = dict(lower=lower, upper=upper, axis=axis, status='needs_review',
                  gap_mm=None, overlap_mm=None, reasons=reasons)
    if low_side is None or high_side is None:
        return result

    low_min, low_max = low_side
    high_min, high_max = high_side
    i = AXES.index(axis)
    overlap = {name: (min(low_max[j], high_max[j]) - max(low_min[j], high_min[j])) / units_per_mm
               for j, name in enumerate(AXES) if i != j}
    gap = (high_min[i] - low_max[i]) / units_per_mm
    result.update(gap_mm=gap, overlap_mm=overlap)
    if low_min[i] > high_min[i]:
        reasons.append(dict(reason='reversed_order'))
    if not reasons:
        if any(value <= 0 for value in overlap.values()):
            result['status'] = 'no_face_overlap'
        elif gap > 0:
            result['status'] = 'gap'
        else:
            result['status'] = 'contact' if gap == 0 else 'overlap'
    return result


def contact_tool(guard):
    async def check_shell_contacts(pairs: list[list[str]], target_pid: int, scene_revision: int) -> ToolEnvelope:
        """只读检查指定 Max 物体对的接缝。每组为 [小坐标侧物体名, 大坐标侧物体名, x/y/z]，最多 32 组。
        返回轴向间隙和其他两轴的搭接长度（毫米）。负间隙表示沿指定轴交叠。
        未修改的轴对齐 Box 可确认几何接触。其他物体的包围盒只能用于定位复核点。
        target_pid 和 scene_revision 来自 get_scene_safety。
        """
        def failure(code, message):
            return dict(ok=False, error=dict(code=code, message=message, retryable=False))

        if not isinstance(pairs, list) or not 1 <= len(pairs) <= MAX_PAIRS:
            return failure('BAD_PARAM', f'请提供 1 至 {MAX_PAIRS} 组接缝。')
        names = {}
        for pair in pairs:
            if (not isinstance(pair, list) or len(pair) != 3
                    or any(not isinstance(name, str) or not name.strip() or len(name) > 128
                           or not name.isprintable() or '"' in name or '\\' in name for name in pair[:2])
                    or pair[0].casefold() == pair[1].casefold() or pair[2] not in AXES):
                return failure('BAD_PARAM', '每组填写两个不同的有效物体名和 x、y、z 中的一轴。')
            names.update((name, None) for name in pair[:2])
        if type(target_pid) is not int or target_pid <= 0 or type(scene_revision) is not int or scene_revision < 0:
            return failure('BAD_PARAM', '窗口编号或场景版本无效，请重新预检。')
        if guard.lock.locked():
            return failure('SCENE_GUARD', '已有 Max 操作正在进行，请等待完成。')
        async with guard.lock:
            client = guard.client
            try:
                if client.transport != 'pipe':
                    raise Blocked('请在桌面端选择目标 Max 场景。')
                before = snapshot(client, timeout=2.0)
                if not before.pipe or (before.pid, before.revision) != (target_pid, scene_revision):
                    raise Blocked('目标 Max 窗口或版本已变化，请重新预检。')
                client.expected_pipe = before.pipe
                try:
                    reply = client.send_command(build_contact_read(before, names), timeout=8.0)
                finally:
                    client.expected_pipe = None
                if reply.get('result') == 'scene_changed' or snapshot(client, timeout=2.0) != before:
                    raise Blocked('读取期间 Max 场景已变化，请重新预检。')
            except (Blocked, SceneSelectionError) as exc:
                return failure('SCENE_GUARD', str(exc))
            except Exception:
                return failure('CONTACT_READ_FAILED', '无法核实当前 Max 场景的接缝。')

        try:
            if reply.get('success') is not True:
                raise ValueError('Max 未返回有效数据')
            factor_bits, rows = json.loads(reply['result'])
            factor = decode_float(factor_bits)
            if not isclose(factor, before.units_per_mm, rel_tol=1e-5) or len(rows) != len(names):
                raise ValueError('单位或对象数不一致')
            bounds = {name: read_bounds(row) for name, row in zip(names, rows)}
            contacts = [measure_contact(*pair, bounds, factor) for pair in pairs]
        except (KeyError, TypeError, ValueError, OverflowError):
            return failure('CONTACT_READ_FAILED', 'Max 接缝数据不完整，无法确认结果。')
        return dict(ok=True, result=dict(pid=before.pid, revision=before.revision, contacts=contacts, scope=SCOPE))

    return check_shell_contacts
