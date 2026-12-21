# SPDX-License-Identifier: Apache-2.0
"""Read-only CAD drawing tools exposed over MCP stdio."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
from itertools import islice
import json
import math
import os
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile

sys.path.insert(0, str(Path(__file__).resolve().parent))

import ezdxf
from ezdxf import bbox as dxf_bbox, units
from mcp.server.fastmcp import FastMCP
from mcp.types import ImageContent, TextContent

from cad_conversion import CadSource, cache_root, cad_source, file_stamp, source_file
from cad_render import draw_region, export_geometry


INDEX_REVISION = 3
FRAME_NAME = re.compile(r'图[框幅签]|(?:^|[^a-z])(?:frame|title[\s_-]*block|border|A[0-4])(?:$|[^a-z0-9])', re.I)
ELEVATION = re.compile(r'(?:标高|EL(?:EV)?\.?\s*[=:]|[±+]\s*\d+\.\d{3}\s*(?:m|米)?\s*$|^-\d+\.\d{3}\s*(?:m|米)?$)', re.I)
OPENING = re.compile(r'(门|窗|(?:^|[^a-z])(?:door|window)(?:$|[^a-z])|^[dwmc]\d{2,5}$)', re.I)
WALL = re.compile(r'墙|wall', re.I)
CAD_SCALES = (1, 2, 5, 10, 20, 25, 30, 40, 50, 60, 75, 80, 100, 125, 150, 200, 250, 300, 500)
BLOCK_ANNOTATIONS = frozenset({'TEXT', 'MTEXT', 'ATTRIB', 'DIMENSION', 'POLYLINE', 'LWPOLYLINE'})
MAX_BLOCK_ANNOTATIONS = 100_000
MAX_BLOCK_INSTANCES = 5_000


@dataclass(frozen=True)
class Drawing:
    source: CadSource
    report: dict
    rows: dict[str, list[dict]]


def coordinates(value):
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return value if math.isfinite(value) else None
    point = list(value)
    return point if all(isinstance(v, (int, float)) and math.isfinite(v) for v in point) else None


def cad_units(code: int) -> dict:
    try:
        millimeters = units.conversion_factor(code, units.MM)
    except (ValueError, TypeError, IndexError, ZeroDivisionError):
        millimeters = None
    try:
        label = units.unit_name(code)
    except (ValueError, TypeError, IndexError):
        label = 'unknown'
    return {'code': code, 'name': label, 'mm_per_unit': millimeters}


def entity_row(entity, bbox_cache) -> dict:
    typ = entity.dxftype()
    layer = entity.dxf.get('layer', '0')
    row = {'handle': entity.dxf.handle, 'type': typ, 'layer': layer}
    try:
        box = dxf_bbox.extents((entity,), fast=False, cache=bbox_cache)
    except (TypeError, ValueError, ezdxf.DXFError, RecursionError):
        box = None
    if box is not None and box.has_data and coordinates(box.extmin) and coordinates(box.extmax):
        row['bbox'] = [box.extmin.x, box.extmin.y, box.extmax.x, box.extmax.y]

    if typ in ('TEXT', 'MTEXT', 'ATTRIB', 'ATTDEF'):
        row['text'] = entity.plain_text()[:4000]
        row['position'] = coordinates(entity.dxf.insert)
        if ELEVATION.search(row['text']) or re.search('标高|elev', layer, re.I):
            row['kind'] = 'elevation'
    elif typ == 'DIMENSION':
        row['position'] = coordinates(entity.dxf.defpoint)
        row['text_override'] = entity.dxf.get('text', '')[:4000]
        try:
            row['measurement'] = coordinates(entity.get_measurement())
        except (TypeError, ValueError, ezdxf.DXFError):
            row['measurement'] = None
        row['measurement_kind'] = {2: 'angle_degrees', 5: 'angle_degrees', 6: 'ordinate'}.get(entity.dimtype, 'length')
    elif typ == 'INSERT':
        row['block'] = entity.dxf.name
        row['position'] = coordinates(entity.dxf.insert)
        row['rotation'] = float(entity.dxf.get('rotation', 0.0))
        row['attributes'] = {attr.dxf.tag: attr.plain_text()[:1000] for attr in entity.attribs[:32]}
        if OPENING.search(f'{entity.dxf.name} {layer} {" ".join(row["attributes"].values())}'):
            row['kind'] = 'door_window'
        if ELEVATION.search(' '.join(row['attributes'].values())) or re.search('标高|elev', layer, re.I):
            row['kind'] = 'elevation'
    elif typ in ('POLYLINE', 'LWPOLYLINE'):
        row['closed'] = bool(entity.closed if typ == 'LWPOLYLINE' else entity.is_closed)
        row['vertex_count'] = len(entity) if typ == 'LWPOLYLINE' else len(entity.vertices)
        if row['vertex_count'] <= 512 and (typ == 'LWPOLYLINE' or entity.is_2d_polyline):
            if typ == 'LWPOLYLINE':
                points = entity.vertices_in_wcs()
                bulges = (point[0] for point in entity.get_points('b'))
            else:
                points = entity.points_in_wcs()
                bulges = (vertex.dxf.get('bulge', 0.0) for vertex in entity.vertices)
            row['vertices'] = [dict(point=coordinates(point), bulge=bulge) for point, bulge in zip(points, bulges)]
        else:
            row['vertices_omitted'] = True
        if row['closed'] and WALL.search(layer):
            row['kind'] = 'wall_outline'
    elif typ == 'LINE':
        row['start'] = coordinates(entity.dxf.start)
        row['end'] = coordinates(entity.dxf.end)
    return row


def insertion_annotations(insert, ancestors=(), layer=None):
    name = insert.dxf.name.casefold()
    if name in ancestors or len(ancestors) >= 16 or insert.is_xref():
        return
    used_layer = insert.dxf.get('layer', '0')
    used_layer = layer if used_layer == '0' and layer else used_layer
    instances = islice(insert.multi_insert(), MAX_BLOCK_INSTANCES) if insert.mcount > 1 else (insert,)
    for instance in instances:
        for attribute in instance.attribs:
            yield attribute, used_layer
        try:
            for entity in instance.virtual_entities():
                kind = entity.dxftype()
                if kind == 'INSERT':
                    if OPENING.search(f'{entity.dxf.name} {entity.dxf.get("layer", used_layer)}'):
                        yield entity, used_layer
                    yield from insertion_annotations(entity, (*ancestors, name), used_layer)
                elif kind in BLOCK_ANNOTATIONS:
                    yield entity, used_layer
        except (ValueError, ezdxf.DXFError, RecursionError):
            continue


def union(boxes):
    result = None
    for xmin, ymin, xmax, ymax in boxes:
        if result is None:
            result = [xmin, ymin, xmax, ymax]
        else:
            result = [min(result[0], xmin), min(result[1], ymin), max(result[2], xmax), max(result[3], ymax)]
    return result


def iso_frame(bounds, mm_per_unit):
    if not mm_per_unit:
        return False
    short, long = sorted(((bounds[2] - bounds[0]) * mm_per_unit, (bounds[3] - bounds[1]) * mm_per_unit))
    paper = ((210, 297), (297, 420), (420, 594), (594, 841), (841, 1189))
    return any(abs(short / scale - height) <= height * 0.025 and abs(long / scale - width) <= width * 0.025
               for height, width in paper for scale in CAD_SCALES)


def frame_candidates(layout, rows, extent, mm_per_unit):
    frames = []
    for row in rows:
        box = row.get('bbox')
        if not box or box[0] >= box[2] or box[1] >= box[3]:
            continue
        named = FRAME_NAME.search(f'{row["layer"]} {row.get("block", "")}')
        rectangle = row.get('closed') and row.get('vertex_count') in (4, 5)
        if (row['type'] != 'INSERT' or not named) and not (rectangle and (named or iso_frame(box, mm_per_unit))):
            continue
        if any(prior['bbox'] == box for prior in frames):
            continue
        title = next((v for k, v in row.get('attributes', {}).items()
                      if re.search('title|drawing.?name|图名|图纸名称', k, re.I) and v), None)
        frames.append({'frame_id': f'{layout}:{row["handle"]}', 'layout': layout,
                       'name': title or row.get('block') or f'{layout} 图框 {len(frames) + 1}',
                       'bbox': box, 'source': 'named_frame' if named else 'inferred_paper_size'})
        if len(frames) >= 250:
            break
    if extent and (not frames or layout.casefold() != 'model'):
        frames.insert(0, {'frame_id': f'{layout}:extent', 'layout': layout, 'name': f'{layout} 全图',
                          'bbox': extent, 'source': 'layout_extent'})
    return frames


def read_drawing(path: Path):
    try:
        return ezdxf.readfile(path)
    except (OSError, ezdxf.DXFError, UnicodeError, ValueError) as exc:
        raise ValueError('图纸无法解析，请从制图软件重新导出有效的 DXF。') from exc


def build_index(source: CadSource) -> Drawing:
    doc = read_drawing(source.dxf)
    state = cad_units(doc.units)
    rows = {}
    layouts = []
    frames = []
    layers = Counter()
    artifact_blocks = Counter()
    bounds_cache = dxf_bbox.Cache()
    for layout in doc.layouts:
        entries = []
        for entity in layout:
            if not isinstance(entity, ezdxf.entities.DXFGraphic):
                continue
            row = entity_row(entity, bounds_cache)
            entries.append(row)
            layers[row['layer']] += 1
            if row['type'] == 'INSERT':
                artifact_blocks[row['block']] += 1
        extent = union(row['bbox'] for row in entries if 'bbox' in row)
        layout_info = {
            'name': layout.name,
            'type': 'modelspace' if layout.is_modelspace else 'paperspace',
            'entity_count': len(entries),
            'bbox': extent,
        }
        layouts.append(layout_info)
        rows[layout.name] = entries
        # Paper-space units are independent of model-space drawing units.
        frames.extend(frame_candidates(layout.name, entries, extent, state['mm_per_unit'] if layout.is_modelspace else None))
    blocks = [
        dict(name=block.name, entity_count=len(block), top_level_references=artifact_blocks[block.name])
        for block in doc.blocks if not block.name.casefold().startswith(('*model_space', '*paper_space'))
    ]
    annotations_truncated = False
    for layout in doc.layouts:
        entries = rows[layout.name]
        count = 0
        for parent in layout:
            if parent.dxftype() != 'INSERT':
                continue
            for number, (entity, inherited_layer) in enumerate(insertion_annotations(parent), 1):
                if count >= MAX_BLOCK_ANNOTATIONS:
                    annotations_truncated = True
                    break
                row = entity_row(entity, None)
                handle = parent.dxf.handle
                row['handle'] = f'{handle}/{number}'
                row['insert_handle'] = handle
                if row['layer'] == '0':
                    row['layer'] = inherited_layer
                    if row.get('closed') and WALL.search(inherited_layer):
                        row['kind'] = 'wall_outline'
                entries.append(row)
                count += 1
            if count >= MAX_BLOCK_ANNOTATIONS:
                break
    report = {
        'dxf_version': doc.dxfversion, 'units': state, 'layouts': layouts, 'frames': frames,
        'layers': [{'name': layer.dxf.name, 'entity_count': layers[layer.dxf.name],
                    'off': layer.is_off(), 'frozen': layer.is_frozen()} for layer in doc.layers],
        'blocks': blocks, 'block_annotation_limit_reached': annotations_truncated,
    }
    return Drawing(source, report, rows)


@lru_cache(maxsize=3)
def drawing(path: Path, stamp: tuple[int, int, int, int], cache: Path) -> Drawing:
    source = cad_source(path, stamp, cache)
    index = source.directory / f'index-{INDEX_REVISION}{path.suffix.casefold()}.json'
    try:
        value = json.loads(index.read_text(encoding='utf-8'))
        if set(value) == {'report', 'rows'} and isinstance(value['rows'], dict) and isinstance(value['report'], dict):
            return Drawing(source, value['report'], value['rows'])
    except (OSError, ValueError, TypeError):
        pass
    indexed = build_index(source)
    if file_stamp(path) != stamp:
        raise ValueError('CAD 文件在读取时已变化，请重新读取。')
    with NamedTemporaryFile(dir=index.parent, prefix='index-', suffix='.tmp', delete=False) as stream:
        staged = Path(stream.name)
    try:
        staged.write_text(json.dumps(dict(report=indexed.report, rows=indexed.rows), ensure_ascii=True,
                                     separators=(',', ':')), encoding='utf-8')
        os.replace(staged, index)
    finally:
        staged.unlink(missing_ok=True)
    return indexed


def read(path: str) -> Drawing:
    original = source_file(path)
    return drawing(original, file_stamp(original), cache_root())


def intersect(a, b):
    if a is None:
        return b
    if b is None:
        return a
    result = [max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])]
    return result if result[0] <= result[2] and result[1] <= result[3] else []


def region(indexed: Drawing, frame_id, bounds, layout_name):
    if bounds is not None and (len(bounds) != 4 or not all(math.isfinite(n) for n in bounds)
                               or bounds[0] >= bounds[2] or bounds[1] >= bounds[3]):
        raise ValueError('bbox 必须是以图纸单位表示的 [左, 下, 右, 上]，并且右上大于左下。')
    frame = None
    if frame_id:
        frame = next((frame for frame in indexed.report['frames'] if frame['frame_id'] == frame_id), None)
        if not frame:
            raise ValueError('未找到图幅，请先用 cad_info 查询 frame_id。')
        if layout_name and layout_name != frame['layout']:
            raise ValueError('指定图幅与布局不一致。')
    layout = layout_name or (frame['layout'] if frame else next(
        item['name'] for item in indexed.report['layouts'] if item['type'] == 'modelspace'))
    if layout not in indexed.rows:
        raise ValueError('未找到布局，请先用 cad_info 查询可用布局。')
    crop = intersect(frame['bbox'] if frame else None, bounds)
    if crop == []:
        raise ValueError('指定范围与图幅没有交集。')
    return layout, crop


def matched(rows, crop, layers, kinds=None):
    allowed_layers = {layer.casefold() for layer in layers} if layers else None
    allowed_kinds = {kind.casefold() for kind in kinds} if kinds else None
    for row in rows:
        if allowed_layers is not None and row['layer'].casefold() not in allowed_layers:
            continue
        if allowed_kinds is not None and not ({row['type'].casefold(), row.get('kind', '')} & allowed_kinds):
            continue
        if crop is not None and ('bbox' not in row or not intersect(row['bbox'], crop)):
            continue
        yield row


def preview_bounds(rows, crop):
    bounds = crop or union(row['bbox'] for row in rows if 'bbox' in row)
    if not bounds:
        raise ValueError('范围内没有可以绘制的 CAD 几何。')
    xspan, yspan = bounds[2] - bounds[0], bounds[3] - bounds[1]
    if xspan <= 0 or yspan <= 0:
        pad = max(xspan, yspan, 1) * 0.01
        return [bounds[0] - pad, bounds[1] - pad, bounds[2] + pad, bounds[3] + pad]
    return bounds


@lru_cache(maxsize=2)
def dxf_document(file: Path, stamp):
    return read_drawing(file)


def dxf_for(indexed: Drawing):
    source = indexed.source
    if file_stamp(source.original) != source.stamp:
        raise ValueError('CAD 文件在读取时已变化，请重新读取。')
    document = dxf_document(source.dxf, file_stamp(source.dxf))
    if file_stamp(source.original) != source.stamp:
        raise ValueError('CAD 文件在读取时已变化，请重新读取。')
    return document


mcp = FastMCP('cad-reader')


@mcp.tool()
def cad_info(path: str) -> dict:
    """读取本地 DWG/DXF 的单位、模型空间、布局、图幅、图层和块定义。"""
    indexed = read(path)
    return {'path': str(indexed.source.original), 'content_sha256': indexed.source.digest, **indexed.report}


@mcp.tool()
def cad_query(path: str, frame_id: str | None = None, bbox: list[float] | None = None,
              layers: list[str] | None = None, kinds: list[str] | None = None,
              layout: str | None = None, offset: int = 0, limit: int = 150) -> dict:
    """按图幅、坐标范围、图层、实体类型分页查询。kinds 也接受 elevation、door_window、wall_outline。"""
    if offset < 0 or not 1 <= limit <= 500:
        raise ValueError('offset 须为非负整数，limit 须在 1–500 内。')
    indexed = read(path)
    layout_name, crop = region(indexed, frame_id, bbox, layout)
    found = []
    total = 0
    for row in matched(indexed.rows[layout_name], crop, layers, kinds):
        if offset <= total < offset + limit:
            found.append(row)
        total += 1
    return {'layout': layout_name, 'bbox': crop, 'entities': found, 'total': total,
            'units': indexed.report['units'] if layout_name.casefold() == 'model' else None,
            'next_offset': offset + limit if offset + limit < total else None}


def render_region(path: str, frame_id=None, bbox=None, layers=None, width=1600, layout=None):
    if not 256 <= width <= 2400:
        raise ValueError('预览宽度须在 256–2400 像素内。')
    indexed = read(path)
    layout_name, crop = region(indexed, frame_id, bbox, layout)
    selected = list(matched(indexed.rows[layout_name], crop, layers))
    bounds = preview_bounds(selected, crop)
    handles = {row.get('insert_handle', row['handle']) for row in selected}
    signature = json.dumps([INDEX_REVISION, layout_name, bounds, sorted(handles), width], separators=(',', ':'))
    image = indexed.source.directory / f'preview-{sha256(signature.encode()).hexdigest()}.png'
    if not image.is_file():
        doc = dxf_for(indexed)
        sheet = doc.layouts.get(layout_name)
        with NamedTemporaryFile(dir=image.parent, prefix='preview-', suffix='.tmp', delete=False) as stream:
            staged = Path(stream.name)
        try:
            draw_region(doc, sheet, lambda entity: entity.dxf.handle in handles, bounds, width, staged)
            os.replace(staged, image)
        finally:
            staged.unlink(missing_ok=True)
    return {'file': str(image), 'layout': layout_name, 'bbox': bounds, 'width': width,
            'omissions': '不读取外部参照或光栅图片。'}


@mcp.tool()
def cad_render_region(path: str, frame_id: str | None = None, bbox: list[float] | None = None,
                      layers: list[str] | None = None, width: int = 1600,
                      layout: str | None = None) -> list[TextContent | ImageContent]:
    """生成高对比度局部 PNG 预览并返回图像，可配合 cad_query 查精确尺寸。"""
    from base64 import b64encode

    record = render_region(path, frame_id, bbox, layers, width, layout)
    data = Path(record['file']).read_bytes()
    return [TextContent(type='text', text=json.dumps(record, ensure_ascii=False)),
            ImageContent(type='image', mimeType='image/png', data=b64encode(data).decode('ascii'))]


@mcp.tool()
def cad_export_underlay(path: str, output_dxf: str, frame_id: str | None = None,
                        bbox: list[float] | None = None, layers: list[str] | None = None,
                        layout: str | None = None, source_unit: str | None = None) -> dict:
    """裁切选定范围的二维几何并输出以毫米为单位、左下角对齐原点的独立 DXF。只创建新文件。"""
    output = Path(output_dxf)
    if not output.is_absolute() or output.suffix.casefold() != '.dxf':
        raise ValueError('请提供底图 DXF 的绝对路径。')
    if os.path.lexists(output):
        raise ValueError('底图目标已存在，请指定新文件名。')
    if not output.parent.is_dir():
        raise ValueError('底图保存目录不存在。')
    indexed = read(path)
    layout_name, crop = region(indexed, frame_id, bbox, layout)
    selected = list(matched(indexed.rows[layout_name], crop, layers))
    bounds = preview_bounds(selected, crop)
    if source_unit is not None:
        factor = {'mm': 1.0, 'cm': 10.0, 'm': 1000.0, 'in': 25.4, 'ft': 304.8}.get(source_unit.casefold())
    else:
        factor = indexed.report['units']['mm_per_unit'] if layout_name.casefold() == 'model' else None
    if factor is None:
        raise ValueError('源图单位不明，请明确指定 source_unit（mm、cm、m、in 或 ft）。')
    handles = {row.get('insert_handle', row['handle']) for row in selected}
    doc = dxf_for(indexed)
    sheet = doc.layouts.get(layout_name)
    with NamedTemporaryFile(dir=output.parent, prefix='jg-underlay-', suffix='.dxf', delete=False) as stream:
        staged = Path(stream.name)
    try:
        count, omitted = export_geometry(
            (entity for entity in sheet if entity.dxf.handle in handles), bounds, factor, staged,
            {name.casefold() for name in layers} if layers else None,
        )
        if not count:
            raise ValueError('范围内没有可导出的二维几何。')
        # Windows rename refuses an existing destination, including if it
        # was created between the preflight and the end of the export.
        if os.name == 'nt':
            staged.rename(output)
        else:
            os.link(staged, output)
    except FileExistsError as exc:
        raise ValueError('底图目标已存在，请指定新文件名。') from exc
    finally:
        staged.unlink(missing_ok=True)
    return {'file': str(output), 'layout': layout_name, 'source_bbox': bounds, 'source_mm_per_unit': factor,
            'output_unit': 'mm', 'entities': count, 'omitted': omitted}


if __name__ == '__main__':
    mcp.run()
