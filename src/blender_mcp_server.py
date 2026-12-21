# SPDX-License-Identifier: Apache-2.0
"""Blender tools restricted to the document chosen through the desktop picker."""
from math import isfinite
from pathlib import Path
import sys
from typing import Literal

from mcp.server.fastmcp import FastMCP
from pydantic import StrictInt


ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from scenes import allow_delete_objects
from desktop_blender_scene import selected_blender_request

mcp = FastMCP('blender')
View = Literal['perspective', 'front', 'right', 'top', 'camera']
ASSET_FORMATS = ('.blend', '.fbx', '.obj', '.glb', '.gltf')


@mcp.tool()
def get_scene_info(offset: StrictInt = 0, limit: StrictInt = 60) -> dict:
    """Read the selected Blender scene, unit scale and current edit revision."""
    if not 0 <= offset <= 1_000_000 or not 1 <= limit <= 200:
        raise ValueError('请选择有效的分页位置，每页 1 到 200 个对象。')
    return selected_blender_request('scene', dict(offset=offset, limit=limit))


@mcp.tool()
def get_object_info(name: str) -> dict:
    """Read a named Blender object's position, bounds, parent, materials and visibility."""
    if not name or len(name) > 512:
        raise ValueError('请提供有效的 Blender 对象名称。')
    return selected_blender_request('object', dict(name=name))


@mcp.tool()
def get_viewport_screenshot(views: list[View] | None = None, width: StrictInt = 1200) -> dict:
    """Capture up to four Blender viewport views and return local PNG paths."""
    views = ['perspective'] if views is None else views
    if not 1 <= len(views) <= 4 or len(set(views)) != len(views) or not 320 <= width <= 2000:
        raise ValueError('请选择 1 到 4 个不同视角，宽度为 320 到 2000。')
    return selected_blender_request('capture', dict(views=views, width=width), timeout=70)


@mcp.tool()
def execute_blender_code(code: str, revision: StrictInt) -> dict:
    """Execute one bpy modeling batch using the latest revision of the selected scene.

    Use the selected scene only. Read the object diff and screenshot each meaningful stage.
    Inspect the scene before retrying when a result cannot be verified.
    """
    if not code.strip() or len(code.encode('utf-8')) > 40_000 or revision < 0:
        raise ValueError('请提供不超过 40 KB 的脚本和当前场景版本。')
    return selected_blender_request('execute', dict(code=code, allow_delete=allow_delete_objects()), revision=revision, timeout=70)


@mcp.tool()
def import_asset(path: str, position_m: list[float], revision: StrictInt,
                 rotate_z_deg: float = 0, scale: float = 1) -> dict:
    """Merge an indexed asset into the selected Blender scene by its bottom center in meters."""
    from asset_library import require_asset

    if (revision < 0 or len(position_m) != 3 or not all(isfinite(v) and abs(v) <= 1_000_000 for v in position_m)
            or not isfinite(rotate_z_deg) or abs(rotate_z_deg) > 360_000
            or not isfinite(scale) or not 0 < scale <= 1_000):
        raise ValueError('请提供有效的场景版本及素材落点、Z 轴角度和缩放。')
    source = require_asset(path, ASSET_FORMATS)
    return selected_blender_request('import_asset',
                                    dict(path=str(source), position_m=position_m,
                                         rotate_z_deg=rotate_z_deg, scale=scale),
                                    revision=revision, timeout=70)


if __name__ == '__main__':
    mcp.run(transport='stdio')
