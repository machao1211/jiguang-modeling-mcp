# SPDX-License-Identifier: Apache-2.0
"""Render a CAD crop and export clean, clipped reference geometry."""

from __future__ import annotations

from collections import Counter
from math import ceil, floor, isfinite
from pathlib import Path

import ezdxf
from ezdxf.addons.drawing import Frontend, RenderContext
from ezdxf.addons.drawing.backend import Backend
from ezdxf.addons.drawing.config import (
    BackgroundPolicy, ColorPolicy, Configuration, HatchPolicy, ImagePolicy, ProxyGraphicPolicy,
)
from ezdxf.disassemble import recursive_decompose
from ezdxf.path import make_path
from PIL import Image, ImageChops, ImageDraw


class PillowDrawing(Backend):
    def __init__(self, width: int, bounds: list[float]):
        super().__init__()
        xmin, ymin, xmax, ymax = bounds
        self.left, self.top = xmin, ymax
        # Fit with a small border. Very tall drawings keep their aspect ratio.
        pad = 18
        span_x, span_y = xmax - xmin, ymax - ymin
        self.scale = min((width - 2 * pad) / span_x, (2400 - 2 * pad) / span_y)
        height = max(2 * pad + 1, min(2400, round(span_y * self.scale) + 2 * pad))
        self.offset_x, self.offset_y = (width - span_x * self.scale) / 2, (height - span_y * self.scale) / 2
        self.image = Image.new('RGB', (width, height), 'white')
        self.draw = ImageDraw.Draw(self.image)

    def pixel(self, point):
        x = (point.x - self.left) * self.scale + self.offset_x
        y = (self.top - point.y) * self.scale + self.offset_y
        # Pillow coordinates are C integers. Clamp entities well outside a crop.
        return max(-10_000_000, min(10_000_000, x)), max(-10_000_000, min(10_000_000, y))

    def set_background(self, color):
        self.clear()

    def clear(self):
        self.image.paste('white', (0, 0, *self.image.size))

    def finalize(self):
        pass

    def draw_point(self, pos, properties):
        self.draw.point(self.pixel(pos), 'black')

    def draw_line(self, start, end, properties):
        self.draw.line((self.pixel(start), self.pixel(end)), fill='black')

    def draw_path(self, path, properties):
        points = [self.pixel(vertex) for vertex in path.flattening(self.config.max_flattening_distance)]
        if len(points) > 1:
            self.draw.line(points, fill='black')

    def draw_filled_paths(self, paths, properties):
        polygons = [
            [self.pixel(vertex) for vertex in part.flattening(self.config.max_flattening_distance)]
            for path in paths for part in path.sub_paths()
        ]
        polygons = [points for points in polygons if len(points) >= 3]
        if len(polygons) == 1:
            self.draw.polygon(polygons[0], fill='black')
        elif polygons:
            # Even-odd filling keeps the counters in characters such as 0 and A.
            left = max(0, floor(min(x for polygon in polygons for x, _ in polygon)))
            top = max(0, floor(min(y for polygon in polygons for _, y in polygon)))
            right = min(self.image.width, ceil(max(x for polygon in polygons for x, _ in polygon)) + 1)
            bottom = min(self.image.height, ceil(max(y for polygon in polygons for _, y in polygon)) + 1)
            if left >= right or top >= bottom:
                return
            size = (right - left, bottom - top)
            mask = Image.new('1', size)
            part = Image.new('1', size)
            draw = ImageDraw.Draw(part)
            for polygon in polygons:
                part.paste(0, (0, 0, *part.size))
                draw.polygon([(x - left, y - top) for x, y in polygon], fill=1)
                mask = ImageChops.logical_xor(mask, part)
            self.image.paste('black', (left, top, right, bottom), mask)

    def draw_filled_polygon(self, points, properties):
        polygon = [self.pixel(point) for point in points.vertices()]
        if len(polygon) >= 3:
            self.draw.polygon(polygon, fill='black')

    def draw_image(self, image_data, properties):
        pass


def draw_region(doc, layout, accepted, bounds: list[float], width: int, destination: Path) -> tuple[int, int]:
    backend = PillowDrawing(width, bounds)
    config = Configuration(
        color_policy=ColorPolicy.BLACK,
        background_policy=BackgroundPolicy.WHITE,
        hatch_policy=HatchPolicy.SHOW_OUTLINE,
        # DXF may contain paths to external rasters. Reading previews needs only
        # the CAD document and local system fonts.
        image_policy=ImagePolicy.IGNORE,
        proxy_graphic_policy=ProxyGraphicPolicy.IGNORE,
        max_flattening_distance=0.25 / backend.scale,
    )
    frontend = Frontend(RenderContext(doc), backend, config)
    frontend.draw_layout(layout, filter_func=accepted)
    backend.image.save(destination, format='PNG', optimize=True)
    return backend.image.size


GEOMETRY = frozenset({
    'LINE', 'LWPOLYLINE', 'POLYLINE', 'CIRCLE', 'ARC', 'ELLIPSE', 'SPLINE',
    'SOLID', 'TRACE', '3DFACE',
})


def clip_segment(first: tuple[float, float], second: tuple[float, float], bounds: list[float]):
    """Return the piece of a segment inside the crop rectangle."""
    x, y = first
    dx, dy = second[0] - x, second[1] - y
    start, end = 0.0, 1.0
    for p, q in ((-dx, x - bounds[0]), (dx, bounds[2] - x), (-dy, y - bounds[1]), (dy, bounds[3] - y)):
        if p == 0:
            if q < 0:
                return None
            continue
        ratio = q / p
        if p < 0:
            start = max(start, ratio)
        else:
            end = min(end, ratio)
        if start >= end:
            return None
    return (x + start * dx, y + start * dy), (x + end * dx, y + end * dy)


def export_geometry(entities, bounds: list[float], factor: float, destination: Path,
                    layers: set[str] | None = None) -> tuple[int, dict[str, int]]:
    output = ezdxf.new('R2018', units=4)
    model = output.modelspace()
    omitted = Counter()
    tolerance = 0.5 / factor
    for parent in entities:
        # Dimensions can reference generated blocks. Keep annotations out of the
        # clean underlay, including dimension lines and their arrowheads.
        if parent.dxftype() not in GEOMETRY and parent.dxftype() != 'INSERT':
            omitted[parent.dxftype()] += 1
            continue
        for entity in recursive_decompose((parent,)):
            typ = entity.dxftype()
            if typ not in GEOMETRY:
                omitted[typ] += 1
                continue
            layer = entity.dxf.get('layer', '0')
            if layer == '0':
                layer = parent.dxf.get('layer', '0')
            if layers is not None and layer.casefold() not in layers and parent.dxf.get('layer', '0').casefold() not in layers:
                continue
            try:
                path = make_path(entity)
                points = [(v.x, v.y) for v in path.flattening(tolerance)]
            except (ValueError, TypeError, ezdxf.DXFError):
                omitted[typ] += 1
                continue
            if len(points) < 2 or any(not (isfinite(x) and isfinite(y)) for x, y in points):
                omitted[typ] += 1
                continue
            # Preserve complete closed outlines and join adjacent clipped edges.
            components = []
            for a, b in zip(points, points[1:]):
                if a == b:
                    continue
                clipped = clip_segment(a, b, bounds)
                if clipped is None:
                    continue
                start, end = clipped
                if (components and abs(components[-1][-1][0] - start[0]) <= tolerance * 1e-5
                        and abs(components[-1][-1][1] - start[1]) <= tolerance * 1e-5):
                    components[-1].append(end)
                else:
                    components.append([start, end])
            if layer not in output.layers:
                try:
                    output.layers.new(layer)
                except ezdxf.DXFError:
                    layer = '0'
            for component in components:
                coords = [(round((x - bounds[0]) * factor, 6), round((y - bounds[1]) * factor, 6))
                          for x, y in component]
                closed = len(coords) > 2 and coords[0] == coords[-1]
                model.add_lwpolyline(coords[:-1] if closed else coords, close=closed, dxfattribs={'layer': layer})
    output.saveas(destination)
    return len(model), dict(omitted)
