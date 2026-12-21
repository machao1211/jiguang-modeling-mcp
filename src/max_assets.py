# SPDX-License-Identifier: Apache-2.0
"""Merge a single approved library file, keeping scene coordinates in Max units."""
import json
from math import isfinite
from pathlib import Path

from asset_library import require_asset, texture_files
from max_batch import batch_name_key
from maxmcp import server
from scene_guard import Blocked, approved_scene


EXTENSIONS = ('.max', '.fbx', '.obj')


def prepare_asset(path, position_mm, rotate_z_deg=0, scale=1.0, layer=None):
    if (not isinstance(position_mm, list) or len(position_mm) != 3
            or any(not -1e8 <= c <= 1e8 for c in position_mm) or not -360 <= rotate_z_deg <= 360
            or not 0.0001 <= scale <= 1000):
        raise ValueError('素材需要三个毫米坐标、±360 度以内的旋转角度和 0.0001 至 1000 的缩放倍率。')
    if layer is not None:
        batch_name_key(layer, '素材图层')
    asset = require_asset(path, EXTENSIONS)
    textures = {}
    for image in texture_files(asset.parent):
        key = image.name.casefold()
        # Resolve only unambiguous names, never choose between two different maps.
        textures[key] = None if key in textures else str(image)
        if len(textures) > 512:
            raise ValueError('素材目录贴图过多，请将单件素材及其贴图放在独立子目录。')
    paths = [path for path in textures.values() if path]
    if len(json.dumps(paths)) > 64000:
        raise ValueError('贴图路径清单过长，请整理该素材的贴图子目录。')
    return asset, asset.stat(), paths


def merge_command(scene, asset, paths, position_mm, rotate_z_deg, scale, layer):
    if not scene.units_per_mm or not isfinite(scene.units_per_mm):
        raise Blocked('无法确认 Max 单位。')
    def quoted(value):
        return json.dumps(str(value), ensure_ascii=False)
    command = (f'mergeMAXFile {quoted(asset)} #autoRenameDups #renameMtlDups #alwaysReparent quiet:true'
               if asset.suffix.lower() == '.max' else f'importFile {quoted(asset)} #noPrompt')
    position = ','.join(f'{coordinate * scene.units_per_mm:.10f}' for coordinate in position_mm)
    return rf'''(
    local oldNodes = objects as array
    local newNodes = #()
    local textures = #({','.join(map(quoted, paths))})
    local dest = [{position}]
    local targetLayer = {quoted(layer or '')}
    local fixedMaps = 0
    local success = false
    local beforePath = maxFilePath + maxFileName
    local beforeRoot = (getHandleByAnim rootNode) as string
    if (beforePath != {quoted(scene.filename)} or beforeRoot != {quoted(scene.root)} or
        objects.count != {scene.count} or (currentTime as integer) != {scene.frame} or
        selection.count != {getattr(scene, 'selected_count', len(scene.selection))} or getSaveRequired() != {str(scene.dirty).lower()}) then "changed" else (
        undo "JG Merge Asset" on (
            with animate off (
                local previousMaps = getClassInstances Bitmaptexture target:rootNode
                local imported = {command}
                newNodes = for n in objects where findItem oldNodes n == 0 collect n
                if imported == true and newNodes.count > 0 do (
                    local roots = for n in newNodes where n.parent == undefined or (findItem newNodes n.parent == 0) collect n
                    local turn = (scaleMatrix [{scale:.9f},{scale:.9f},{scale:.9f}]) * (rotateZMatrix {rotate_z_deg:.8f})
                    local destLayer = undefined
                    if targetLayer != "" do (
                        destLayer = LayerManager.getLayerFromName targetLayer
                        if destLayer == undefined do destLayer = LayerManager.newLayerFromName targetLayer
                    )
                    for n in roots do n.transform = n.transform * turn
                    local lo = newNodes[1].min
                    local hi = newNodes[1].max
                    for n in newNodes do (
                        lo = [amin lo.x n.min.x, amin lo.y n.min.y, amin lo.z n.min.z]
                        hi = [amax hi.x n.max.x, amax hi.y n.max.y, amax hi.z n.max.z]
                        if destLayer != undefined do destLayer.addNode n
                        for tex in (getClassInstances Bitmaptexture target:n) where findItem previousMaps tex == 0 do (
                            local filenameOnly = filenameFromPath tex.filename
                            for candidate in textures where (filenameFromPath candidate) == filenameOnly and tex.filename != candidate do (
                                tex.filename = candidate
                                fixedMaps += 1
                            )
                        )
                    )
                    local delta = dest - [(lo.x+hi.x)/2,(lo.y+hi.y)/2,lo.z]
                    in coordsys world (for n in roots do move n delta)
                    success = roots.count > 0 and (targetLayer == "" or destLayer != undefined)
                )
            )
        )
        if not success or objects.count != oldNodes.count + newNodes.count or (maxFilePath + maxFileName) != beforePath or
            ((getHandleByAnim rootNode) as string) != beforeRoot then "unknown" else (
            local result = "[" + (fixedMaps as string) + ",["
            for i = 1 to newNodes.count do (
                if i > 1 do result += ","
                local n = newNodes[i]
                result += "[\"" + (MCP_Server.escapeJsonString n.name) + "\"," + (trimRight ((getHandleByAnim n) as string) "P") + "]"
            )
            result + "]]"
        )
    )
)'''


def merge_max_asset(path: str, position_mm: list[float], rotate_z_deg: float = 0,
                    scale: float = 1.0, layer: str | None = None) -> str:
    """从已配置素材目录合并单个 .max/.fbx/.obj。按包围盒底面中心落位，坐标直接传毫米。"""
    approval = approved_scene.get()
    client = server.client
    if (not approval or len(approval) != 3 or approval[0] != 'merge_max_asset'
            or client.transport != 'pipe' or not approval[1].pipe or client.expected_pipe != approval[1].pipe):
        raise Blocked('素材未绑定所选场景。')
    _, scene, prepared = approval
    asset, info, paths = prepared
    current = require_asset(path, EXTENSIONS)
    stat = current.stat()
    if (current != asset or info.st_ino != stat.st_ino or info.st_dev != stat.st_dev or
            info.st_size != stat.st_size or info.st_mtime_ns != stat.st_mtime_ns or
            any(require_asset(p, (Path(p).suffix.lower(),)) != Path(p) for p in paths)):
        raise Blocked('素材或贴图已经变化，请重新检查。')
    command = merge_command(scene, asset, paths, position_mm, rotate_z_deg, scale, layer)
    try:
        response = client.send_command(command, timeout=75)
        if response.get('result') == 'changed':
            return json.dumps(dict(error='当前场景已变化，未导入。', retryable=False))
        fixed, nodes = json.loads(response['result'])
        if (response.get('success') is not True or not nodes or type(fixed) is not int or fixed < 0
                or any(not isinstance(name, str) or not name or type(h) is not int or h <= 0 for name, h in nodes)
                or len({h for _, h in nodes}) != len(nodes)):
            raise ValueError()
        return json.dumps(dict(complete=True, created=[dict(name=name, handle=h) for name, h in nodes],
                               reconnectedMaps=fixed), ensure_ascii=False)
    except Exception:
        return json.dumps(dict(error='未能核实导入结果，请只读核对场景，不要重复合并。', retryable=False))
