# SPDX-License-Identifier: Apache-2.0
"""Prepare model units in a selected, untouched Max document."""
from dataclasses import replace
from math import isclose
import re
from typing import Literal

from maxmcp.tool_response import ToolEnvelope
from scene_guard import Blocked, snapshot
from scenes import SceneSelectionError


ProjectType = Literal['interior', 'architecture', 'aerial']
PROJECT_UNITS = {
    'interior': ('millimeters', 'mm', 1.0),
    'architecture': ('centimeters', 'cm', 0.1),
    'aerial': ('meters', 'm', 0.001),
}


def build_units_command(before, project_type):
    """Recheck scene identity and apply one fixed unit preset on Max's main thread."""
    unit, _, _ = PROJECT_UNITS[project_type]
    if not re.fullmatch(r'[0-9]{1,20}P?', before.root):
        raise Blocked('Max 场景标识无效，无法设置单位。')
    scale = before.units_per_mm
    if type(scale) not in (float, int) or not 0 < scale < float('inf'):
        raise Blocked('无法核实 Max 系统单位。')
    tolerance = scale * 0.00001
    return f'''(
        local rootHandle = (getHandleByAnim rootNode) as string
        local oldFactor = units.decodeValue "1mm"
        if (maxFilePath + maxFileName != "" or rootHandle != "{before.root}" or
            (currentTime as integer) != 0 or (getSaveRequired()) or objects.count != 0 or
            rootNode.children.count != 0 or selection.count != 0 or
            (abs (oldFactor - {scale:.17g})) > {tolerance:.17g}) then "scene_changed" else (
            local oldSystemType = units.SystemType
            local oldSystemScale = units.SystemScale
            local oldDisplayType = units.DisplayType
            local oldMetricType = units.MetricType
            local changed = oldSystemType != #{unit} or oldSystemScale != 1.0 or
                oldDisplayType != #metric or oldMetricType != #{unit}
            if not changed then "unchanged" else (
                local applied = false
                try (
                    units.SystemType = #{unit}
                    units.SystemScale = 1.0
                    units.DisplayType = #metric
                    units.MetricType = #{unit}
                    applied = units.SystemType == #{unit} and units.SystemScale == 1.0 and
                        units.DisplayType == #metric and units.MetricType == #{unit}
                ) catch ()
                if applied then "applied" else (
                    try (units.SystemType = oldSystemType) catch ()
                    try (units.SystemScale = oldSystemScale) catch ()
                    try (units.DisplayType = oldDisplayType) catch ()
                    try (units.MetricType = oldMetricType) catch ()
                    "unknown"
                )
            )
        )
    )'''


def units_tool(guard):
    async def prepare_project_units(project_type: ProjectType, target_pid: int, scene_revision: int) -> ToolEnvelope:
        """在已选的新建空白 Max 场景设置系统及显示单位。interior 用毫米，architecture 用厘米，aerial 用米。
        target_pid 和 scene_revision 来自 get_scene_safety。后续使用返回的 revision 和 unitsPerMM。
        未能确认结果时先只读核对，禁止重复写入。已有场景保留当前单位。
        """
        def failure(code, message):
            return dict(ok=False, error=dict(code=code, message=message, retryable=False))

        if not isinstance(project_type, str) or project_type not in PROJECT_UNITS:
            return failure('BAD_PARAM', '项目类型只支持 interior、architecture 和 aerial。')
        if guard.lock.locked():
            return failure('SCENE_GUARD', '已有 Max 操作正在进行，请等待完成。')
        async with guard.lock:
            client = guard.client
            try:
                if not guard.review or client.transport != 'pipe':
                    raise Blocked('请在桌面端选择目标 Max 场景。')
                before = snapshot(client, timeout=2.0)
                if (type(target_pid) is not int or type(scene_revision) is not int
                        or (before.pid, before.revision) != (target_pid, scene_revision)):
                    raise Blocked('目标 Max 窗口或版本已变化，请重新预检。')
                if (not before.pipe or before.filename or before.dirty or before.count
                        or before.selection or getattr(before, 'selected_count', 0) or before.frame != 0):
                    raise Blocked('只允许对未命名、无改动且位于起始帧的空白场景设置单位。')
                if type(before.safe_mode) is not bool:
                    raise Blocked('无法核实 Max 桥接器安全模式。')
                command = build_units_command(before, project_type)
                if snapshot(client, timeout=2.0) != before:
                    raise Blocked('Max 场景已变化，请重新预检。')
            except (Blocked, SceneSelectionError) as exc:
                return failure('SCENE_GUARD', str(exc))
            except Exception:
                return failure('SCENE_GUARD', '无法核实 Max 空白场景，未执行设置。')

            guard.continuation = None
            guard.review.pending = None
            client.expected_pipe = before.pipe
            try:
                raw = client.send_command(command, timeout=5.0)
            except Exception:
                raw = None
            finally:
                client.expected_pipe = None

            if isinstance(raw, dict) and raw.get('success') is True:
                result = raw.get('result')
                if result == 'scene_changed':
                    return failure('SCENE_GUARD', 'Max 场景已变化，未执行设置。')
                if result in ('applied', 'unchanged'):
                    _, unit, expected = PROJECT_UNITS[project_type]
                    try:
                        after = snapshot(client, timeout=2.0)
                        if (after == replace(before, dirty=after.dirty, revision=after.revision,
                                             units_per_mm=after.units_per_mm)
                                and after.revision >= before.revision
                                and isclose(after.units_per_mm, expected, rel_tol=1e-5)):
                            return dict(ok=True, verifiedRevision=after.revision,
                                        result=dict(projectType=project_type, systemUnit=unit, displayUnit=unit,
                                                    unitsPerMM=after.units_per_mm, revision=after.revision,
                                                    changed=result == 'applied'))
                    except (Blocked, SceneSelectionError, OSError, TypeError, ValueError, RuntimeError):
                        pass
            return failure('UNITS_UNVERIFIED', '无法确认单位设置结果，请调用 get_scene_safety 只读核对，禁止重发。')

    return prepare_project_units
