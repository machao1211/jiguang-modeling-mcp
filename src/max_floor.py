# SPDX-License-Identifier: Apache-2.0
"""Create a level floor and its backing plane in the selected Max scene."""
import json
from math import ceil

from max_batch import batch_approval, batch_approval_error, batch_maxscript, batch_name_key, submit_batch
from maxmcp import server
from scene_guard import Blocked, Scene


THICKNESS_MM = 50
GROUT_MM = 0.5
SEAL_OFFSET_MM = 0.1
MAX_COORDINATE_MM = 1_000_000
MAX_DIMENSION_MM = 100_000
MAX_BOARDS = 4096
_CLASSES = '(for cls in Modifier.classes where (cls as string) == "FloorGenerator" collect cls)'
_PLUGIN_PROBE = f'(({_CLASSES}.count) as string)'


def validate_floor(name: str, x_mm: float, y_mm: float, top_mm: float, width_mm: float, depth_mm: float,
                   board_length_mm: float = 1200, board_width_mm: float = 600, allow_plain: bool = False) -> None:
    """Validate the footprint, names and board limit before any scene work."""
    batch_name_key(name, '地板')
    batch_name_key(name + '_封缝', '封缝片')
    if type(allow_plain) is not bool:
        raise ValueError('allow_plain 应为布尔值。')
    positions = x_mm, y_mm, top_mm
    dimensions = width_mm, depth_mm, board_length_mm, board_width_mm
    if any(type(n) not in (int, float) or not -MAX_COORDINATE_MM <= n <= MAX_COORDINATE_MM for n in positions):
        raise ValueError(f'地板坐标和顶标高须在 ±{MAX_COORDINATE_MM} 毫米之间。')
    if any(type(n) not in (int, float) or not 1 <= n <= MAX_DIMENSION_MM for n in dimensions):
        raise ValueError(f'地面和板材的尺寸须在 1 至 {MAX_DIMENSION_MM} 毫米之间。')
    if (abs(x_mm) + width_mm / 2 > MAX_COORDINATE_MM or abs(y_mm) + depth_mm / 2 > MAX_COORDINATE_MM
            or top_mm - THICKNESS_MM - SEAL_OFFSET_MM < -MAX_COORDINATE_MM):
        raise ValueError('地板或封缝片超出允许的坐标范围。')
    # Account for cut and staggered boards at the edges and either axis orientation.
    board_count = max((ceil(width_mm / a) + 2) * (ceil(depth_mm / b) + 2) for a, b in (
        (board_length_mm, board_width_mm), (board_width_mm, board_length_mm)))
    if board_count > MAX_BOARDS:
        raise ValueError(f'铺贴估计超过 {MAX_BOARDS} 块板，请加大板材或缩小铺贴范围。')


def floor_maxscript(scene: Scene, name: str, x_mm: float, y_mm: float, top_mm: float, width_mm: float,
                    depth_mm: float, board_length_mm: float = 1200, board_width_mm: float = 600,
                    *, use_plugin: bool = True) -> str:
    """Build a single guarded write. Verify the actual built elevations before acknowledging it."""
    validate_floor(name, x_mm, y_mm, top_mm, width_mm, depth_mm, board_length_mm, board_width_mm)
    main, seal = (json.dumps(n, ensure_ascii=False) for n in (name, name + '_封缝'))
    specs = f'#(#({main}, false), #({seal}, true))'
    surface = f'''
        local floorClass = floorClasses[1]
        local floorMod = floorClass()
        floorMod.Length = {board_length_mm:.9f} * floorMM
        floorMod.Length_R = {board_length_mm:.9f} * floorMM
        floorMod.Width = {board_width_mm:.9f} * floorMM
        floorMod.Width_R = {board_width_mm:.9f} * floorMM
        floorMod.GroutLength = {GROUT_MM} * floorMM
        floorMod.GroutWidth = {GROUT_MM} * floorMM
        floorMod.DoExtrude = true
        -- The plugin's default bevel may add height beyond Extrude.
        local bevelRise = if floorMod.DoBevel then floorMod.Bevel else 0.0
        local bodyHeight = floorThickness - bevelRise
        if (bodyHeight > 0 and
            (abs (floorMod.Length/floorMM - {board_length_mm:.9f})) < 0.01 and
            (abs (floorMod.Length_R/floorMM - {board_length_mm:.9f})) < 0.01 and
            (abs (floorMod.Width/floorMM - {board_width_mm:.9f})) < 0.01 and
            (abs (floorMod.Width_R/floorMM - {board_width_mm:.9f})) < 0.01 and
            (abs (floorMod.GroutLength/floorMM - {GROUT_MM})) < 0.01 and
            (abs (floorMod.GroutWidth/floorMM - {GROUT_MM})) < 0.01) do (
            floorMod.Extrude = bodyHeight
            if floorMod.DoExtrude and (abs (floorMod.Extrude - bodyHeight)) < (0.01 * floorMM) do (
                floorNode = plane name:batchName pos:[floorX,floorY,floorBase] width:floorWidth length:floorDepth widthsegs:1 lengthsegs:1
                addModifier floorNode floorMod
                local beforeMove = nodeGetBoundingBox floorNode (matrix3 1)
                -- Some versions count the bevel inside the extrusion. Correct only extrusion.
                local correction = floorThickness - (beforeMove[2].z - beforeMove[1].z)
                if (abs correction > (0.01 * floorMM) and bodyHeight + correction > 0) do (
                    floorMod.Extrude = bodyHeight + correction
                    beforeMove = nodeGetBoundingBox floorNode (matrix3 1)
                )
                floorNode.pos.z += (floorTop - beforeMove[2].z)
            )
        )''' if use_plugin else '''
        floorNode = box name:batchName pos:[floorX,floorY,floorBase] width:floorWidth length:floorDepth height:floorThickness widthsegs:1 lengthsegs:1 heightsegs:1'''
    constructor = f'''
    local floorMM = units.decodeValue "1mm"
    local floorX = {x_mm:.9f} * floorMM
    local floorY = {y_mm:.9f} * floorMM
    local floorTop = {top_mm:.9f} * floorMM
    local floorCenter = [floorX,floorY,floorTop]
    local floorWidth = {width_mm:.9f} * floorMM
    local floorDepth = {depth_mm:.9f} * floorMM
    local floorThickness = {THICKNESS_MM}.0 * floorMM
    local floorBase = floorTop - floorThickness
    local sealZ = floorBase - {SEAL_OFFSET_MM} * floorMM
    local floorNode = undefined
    if batchSpec[2] then (
        floorNode = plane name:batchName pos:[floorX,floorY,sealZ] width:floorWidth length:floorDepth widthsegs:1 lengthsegs:1
    ) else ({surface}
    )
    if (isValidNode floorNode) and floorNode.name == batchName do (
        local isSeal = batchSpec[2]
        -- Change the floor pivot without translating its geometry.
        if not isSeal do floorNode.pivot = floorCenter
        local bounds = nodeGetBoundingBox floorNode (matrix3 1)
        local topZ = if isSeal then sealZ else floorTop
        local bottomZ = if isSeal then sealZ else floorBase
        local tolerance = 0.15 * floorMM
        local aligned = if isSeal then (
            (abs (bounds[1].x - (floorX - floorWidth/2))) <= tolerance and
            (abs (bounds[2].x - (floorX + floorWidth/2))) <= tolerance and
            (abs (bounds[1].y - (floorY - floorDepth/2))) <= tolerance and
            (abs (bounds[2].y - (floorY + floorDepth/2))) <= tolerance)
        else ((distance floorNode.pivot floorCenter) <= tolerance)
        if (aligned and (abs (bounds[1].z - bottomZ)) <= tolerance and
            (abs (bounds[2].z - topZ)) <= tolerance and
            (abs ((bounds[2].z - bounds[1].z) - (topZ - bottomZ))) <= tolerance) do append batchNodes floorNode
    )'''
    batch = batch_maxscript(specs, scene, constructor, name_index=1, undo_title='JG Create Floor')
    return rf'''(
    local floorClasses = {_CLASSES}
    if floorClasses.count != {int(use_plugin)} then "[\"scene_changed\",0,[]]" else {batch}
)'''


def create_floor(name: str, width_mm: float, depth_mm: float, *, x_mm: float = 0, y_mm: float = 0, top_mm: float = 0,
                 board_length_mm: float = 1200, board_width_mm: float = 600, allow_plain: bool = False) -> str:
    """按平面中心 (x_mm, y_mm) 和完成面顶标高 top_mm 铺地，坐标默认均为 0，尺寸和坐标均为毫米。

    地板轴心在完成面中心，板体从完成面向下 50 mm，底部另加封缝片。
    优先用 FloorGenerator，板材默认 1200 × 600 mm，接缝 0.5 mm。未匹配时自主检索插件。
    只有确认没有可用插件时才传 allow_plain=true 允许创建等厚普通地面。
    查看 method、complete 和 created。回执不明时先只读检查场景。
    """
    params = name, x_mm, y_mm, top_mm, width_mm, depth_mm, board_length_mm, board_width_mm
    validate_floor(*params, allow_plain=allow_plain)
    names = [name, name + '_封缝']
    client = server.client
    approval = batch_approval('create_floor', client)
    if not approval or len(approval) != 2:
        return batch_approval_error(names)
    try:
        probe = client.send_command(_PLUGIN_PROBE)
        if probe.get('success') is not True or probe.get('result') not in ('0', '1'):
            raise ValueError()
    except Exception as exc:
        raise Blocked('无法核实所选 Max 的 FloorGenerator 状态，未创建地板。') from exc
    use_plugin = probe['result'] == '1'
    if not use_plugin and not allow_plain:
        return json.dumps(dict(status='lookup', complete=False, created=[], needsDiscovery=True,
            nextAction='未创建地板。请用 search_plugin_classes 搜索地板、floor、parquet 等别名，核对现有模型和本机插件资料后继续。确无匹配时可传 allow_plain=true。'), ensure_ascii=False)
    command = floor_maxscript(approval[1], *params, use_plugin=use_plugin)
    payload = json.loads(submit_batch(client, command, names))
    if payload['created']:
        payload['method'] = 'FloorGenerator' if use_plugin else 'Box'
    return json.dumps(payload, ensure_ascii=False)
