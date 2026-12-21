# SPDX-License-Identifier: Apache-2.0
"""AutoCAD MCP tools for the active drawing selected in the desktop scene picker."""
from pathlib import Path
import sys
from typing import Annotated, Literal

from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel, ConfigDict, Field, StrictInt

sys.path.insert(0, str(Path(__file__).resolve().parent))
from scenes import allow_delete_objects
from desktop_autocad_scene import scene_call


mcp = FastMCP("极光 AutoCAD")
Number = Annotated[float, Field(ge=-1e12, le=1e12, allow_inf_nan=False)]
Positive = Annotated[float, Field(gt=0, le=1e12, allow_inf_nan=False)]
Point = Annotated[list[Number], Field(min_length=2, max_length=3)]
Handle = Annotated[str, Field(pattern=r'^[0-9A-Fa-f]{1,16}$')]
Name = Annotated[str, Field(min_length=1, max_length=255)]
Text = Annotated[str, Field(max_length=4096)]
Revision = Annotated[StrictInt, Field(gt=0)]


class Operation(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)


class Styled(Operation):
    layer: Name | None = None
    colorIndex: Annotated[StrictInt, Field(ge=0, le=256)] | None = None


class Line(Styled):
    type: Literal['line']
    start: Point
    end: Point


class Circle(Styled):
    type: Literal['circle']
    center: Point
    radius: Positive


class Arc(Styled):
    type: Literal['arc']
    center: Point
    radius: Positive
    startDeg: Number
    endDeg: Number


class Polyline(Styled):
    type: Literal['polyline']
    vertices: Annotated[list[Point], Field(min_length=2, max_length=4096)]
    closed: bool = False


class Label(Styled):
    type: Literal['text']
    position: Point
    text: Text
    height: Positive
    rotateDeg: Number = 0


class Dimension(Styled):
    type: Literal['dimension']
    start: Point
    end: Point
    dimensionLine: Point
    text: Text = ''


class Block(Styled):
    type: Literal['block']
    name: Name
    position: Point
    rotateDeg: Number = 0
    scale: Positive = 1


class Hatch(Styled):
    type: Literal['hatch']
    boundaries: Annotated[list[Handle], Field(min_length=1, max_length=64)]
    pattern: Name = 'SOLID'
    scale: Positive = 1


class Layer(Operation):
    type: Literal['layer']
    name: Name
    rename: Name | None = None
    colorIndex: Annotated[StrictInt, Field(ge=1, le=255)] | None = None
    off: bool | None = None
    frozen: bool | None = None
    locked: bool | None = None


class Move(Operation):
    type: Literal['move']
    handle: Handle
    delta: Point


class Modify(Styled):
    type: Literal['modify']
    handle: Handle
    delta: Point | None = None
    text: Text | None = None


class Delete(Operation):
    type: Literal['delete']
    handle: Handle


Edit = Annotated[
    Line | Circle | Arc | Polyline | Label | Dimension | Block | Hatch | Layer | Move | Modify | Delete,
    Field(discriminator='type'),
]


@mcp.tool()
def autocad_document_info() -> dict[str, object]:
    """读已选 AutoCAD 图纸的文件、单位、布局、图层、所选句柄和 revision。"""
    return scene_call('info')


@mcp.tool()
def autocad_query_entities(
    bbox: Annotated[list[Number], Field(min_length=4, max_length=4)] | None = None,
    handles: Annotated[list[Handle], Field(max_length=250)] | None = None,
    layers: Annotated[list[Name], Field(max_length=64)] | None = None,
    offset: Annotated[StrictInt, Field(ge=0, le=1_000_000)] = 0,
    limit: Annotated[StrictInt, Field(ge=1, le=200)] = 80,
) -> dict[str, object]:
    """分页查询当前空间的图元。bbox=[minX,minY,maxX,maxY]，可用句柄精确查对象。"""
    if bbox is not None and (bbox[0] > bbox[2] or bbox[1] > bbox[3]):
        raise ValueError('查询范围的最小坐标须小于或等于最大坐标。')
    return scene_call('query', dict(bbox=bbox or [], handles=handles or [], layers=layers or [], offset=offset, limit=limit))


@mcp.tool()
def autocad_viewport(
    width: Annotated[StrictInt, Field(ge=128, le=2048)] = 1440,
    height: Annotated[StrictInt, Field(ge=128, le=1536)] = 900,
) -> dict[str, object]:
    """截取已选 AutoCAD 图纸的当前视口，返回本地 PNG 路径。"""
    return scene_call('capture', dict(width=width, height=height))


@mcp.tool()
def autocad_edit(
    revision: Revision,
    operations: Annotated[list[Edit], Field(min_length=1, max_length=100)],
) -> dict[str, object]:
    """用当前 revision 提交一批可撤销操作。支持基础图元、文字、标注、已定义的块、填充、图层和按句柄删改。"""
    if any(op.type == 'delete' for op in operations) and not allow_delete_objects():
        raise ValueError('当前禁止删除对象，整批未执行。请先在输入框下方开启「允许删除对象」。')
    return scene_call('edit', dict(revision=revision, operations=[op.model_dump(exclude_none=True) for op in operations]))


@mcp.tool()
def autocad_undo_last(revision: Revision) -> dict[str, object]:
    """撤销最近且未被后续操作改变的极光 AutoCAD 批次。"""
    return scene_call('undo', dict(revision=revision))


@mcp.tool()
def autocad_export_copy(revision: Revision, output: Text) -> dict[str, object]:
    """将当前图纸副本写到指定的本地 DWG 或 DXF 文件，保留原图纸和窗口。"""
    path = Path(output)
    if (not path.is_absolute() or path.drive.startswith(('\\', '/')) or ':' in str(path)[len(path.drive):]
            or path.suffix.lower() not in ('.dwg', '.dxf') or path.exists() or path.is_symlink()):
        raise ValueError('请指定未使用的本地 DWG 或 DXF 绝对路径。')
    destination = path.parent.resolve(strict=True) / path.name
    if not destination.parent.is_dir() or destination.drive.startswith(('\\', '/')) or destination.exists():
        raise ValueError('输出目录或文件名无效。')
    return scene_call('export', dict(revision=revision, output=str(destination)))


if __name__ == '__main__':
    mcp.run()
