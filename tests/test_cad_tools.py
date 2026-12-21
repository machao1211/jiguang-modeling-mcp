# SPDX-License-Identifier: Apache-2.0
"""CAD reader tests using generated drawings and a converter stub."""

from hashlib import sha256
import os
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

interior = Path(__file__).resolve().parents[1] / 'src'
sys.path.insert(0, str(interior))

import ezdxf
from PIL import Image

import cad_conversion
import cad_tools as cad


class CadToolsTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory(prefix='极光-CAD-')))
        self.enterContext(patch.dict(os.environ, JG_CAD_CACHE=str(self.root / 'cache')))
        self.addCleanup(cad.drawing.cache_clear)
        self.addCleanup(cad.dxf_document.cache_clear)
        self.dxf = self.root / '原始图纸.dxf'
        doc = ezdxf.new('R2018', units=ezdxf.units.CM)
        doc.layers.new('A-墙体')
        doc.layers.new('图框')
        doc.layers.new('说明')
        doc.layers.new('门窗')
        door = doc.blocks.new('DOOR_SINGLE')
        door.add_arc((0, 0), 10, 0, 90)
        msp = doc.modelspace()
        self.frame = msp.add_lwpolyline([(0, 0), (200, 0), (200, 120), (0, 120)], close=True,
                                        dxfattribs={'layer': '图框'})
        msp.add_lwpolyline([(20, 20), (100, 20), (100, 80), (20, 80)], close=True,
                           dxfattribs={'layer': 'A-墙体'})
        msp.add_line((-100, 40), (300, 40), dxfattribs={'layer': 'A-墙体'})
        msp.add_text('EL=+0.350', dxfattribs={'insert': (40, 45), 'height': 4, 'layer': '说明'})
        msp.add_mtext('Living Room', dxfattribs={'insert': (55, 63), 'char_height': 4, 'layer': '说明'})
        msp.add_blockref('DOOR_SINGLE', (20, 24), dxfattribs={'layer': '门窗'})
        dimension = msp.add_linear_dim(base=(20, 17), p1=(20, 20), p2=(100, 20), text='800 实测')
        dimension.render()
        layout = doc.layouts.new('呈现页')
        layout.add_line((5, 4), (22, 11))
        doc.saveas(self.dxf)
        self.original = sha256(self.dxf.read_bytes()).hexdigest()

    def test_dxf_info_filters_annotations_and_returns_measured_length(self):
        info = cad.cad_info(str(self.dxf))
        self.assertEqual(info['content_sha256'], self.original)
        self.assertEqual(info['units']['mm_per_unit'], 10)
        self.assertTrue(any(item['layout'] == '呈现页' for item in info['frames']))
        self.assertTrue(any(item['name'] == 'DOOR_SINGLE' for item in info['blocks']))
        sheet = next(item for item in info['frames'] if item['source'] == 'named_frame')
        self.assertEqual(sheet['bbox'], [0.0, 0.0, 200.0, 120.0])
        annotations = cad.cad_query(str(self.dxf), frame_id=sheet['frame_id'],
                                    kinds=['elevation', 'door_window', 'DIMENSION'], limit=2)
        self.assertEqual((annotations['total'], annotations['next_offset']), (3, 2))
        page = cad.cad_query(str(self.dxf), frame_id=sheet['frame_id'],
                             kinds=['elevation', 'door_window', 'DIMENSION'], offset=2, limit=2)
        dims = [item for item in [*annotations['entities'], *page['entities']] if item['type'] == 'DIMENSION']
        self.assertEqual(len(dims), 1)
        self.assertAlmostEqual(dims[0]['measurement'], 80)
        self.assertEqual(dims[0]['text_override'], '800 实测')
        wall = cad.cad_query(str(self.dxf), kinds=['wall_outline'], layers=['A-墙体'])['entities'][0]
        self.assertTrue(wall['closed'])
        self.assertEqual(wall['vertices'][0]['point'][:2], [20, 20])

    def test_cached_index_uses_content_and_drawing_changes_invalidate(self):
        first = cad.cad_info(str(self.dxf))
        copied = self.root / '副本.dxf'
        shutil.copyfile(self.dxf, copied)
        with patch.object(cad, 'build_index', side_effect=AssertionError('unchanged content rebuilt')):
            self.assertEqual(cad.cad_info(str(copied))['content_sha256'], first['content_sha256'])
        edited = ezdxf.readfile(copied)
        edited.modelspace().add_line((100, 100), (110, 110))
        edited.saveas(copied)
        self.assertNotEqual(cad.cad_info(str(copied))['content_sha256'], first['content_sha256'])

    def test_local_preview_generates_an_image_and_reuses_identical_crop(self):
        options = dict(bbox=[5.0, 5.0, 145.0, 100.0], width=600)
        preview = cad.render_region(str(self.dxf), **options)
        with Image.open(preview['file']) as graphic:
            self.assertEqual(graphic.format, 'PNG')
            self.assertEqual(graphic.width, 600)
            self.assertEqual(graphic.convert('L').getextrema(), (0, 255))
        with patch.object(cad, 'draw_region', side_effect=AssertionError('cached image was redrawn')):
            self.assertEqual(cad.render_region(str(self.dxf), **options), preview)
        explicit = cad.render_region(str(self.dxf), bbox=[0, 0, 26, 13], layout='呈现页', width=256)
        self.assertEqual(explicit['layout'], '呈现页')

    def test_bare_model_space_only_query_does_not_follow_active_paper_layout(self):
        doc = ezdxf.readfile(self.dxf)
        doc.layouts.set_active_layout('呈现页')
        doc.saveas(self.dxf)
        self.assertEqual(cad.cad_query(str(self.dxf))['layout'], 'Model')

    def test_reads_nested_annotations_in_world_coordinates(self):
        doc = ezdxf.readfile(self.dxf)
        outer = doc.blocks.new('ROOM_ID')
        tag = doc.blocks.new('ROOM_TEXT')
        tag.add_text('Nested level', dxfattribs={'insert': (2, 3)})
        outer.add_blockref('ROOM_TEXT', (5, 7))
        insert = doc.modelspace().add_blockref('ROOM_ID', (20, 40), dxfattribs={'layer': '说明'})
        doc.saveas(self.dxf)
        rows = cad.cad_query(str(self.dxf), bbox=[26, 48, 65, 70], layers=['说明'], kinds=['TEXT'])
        label = next(row for row in rows['entities'] if row['text'] == 'Nested level')
        self.assertEqual(label['insert_handle'], insert.dxf.handle)
        self.assertEqual(label['position'][:2], [27, 50])

    def test_underlay_clips_crossing_lines_and_converts_units_without_overwriting(self):
        destination = self.root / '底图.dxf'
        receipt = cad.cad_export_underlay(str(self.dxf), str(destination), bbox=[10., 10., 130., 90.],
                                          layers=['A-墙体'])
        exported = ezdxf.readfile(destination)
        self.assertEqual(receipt['source_mm_per_unit'], 10)
        self.assertEqual(exported.units, ezdxf.units.MM)
        self.assertEqual(receipt['entities'], 2)
        line = next(entity for entity in exported.modelspace() if not entity.closed)
        self.assertEqual(list(line.get_points('xy')), [(0.0, 300.0), (1200.0, 300.0)])
        self.assertEqual(sha256(self.dxf.read_bytes()).hexdigest(), self.original)
        with self.assertRaisesRegex(ValueError, '已存在'):
            cad.cad_export_underlay(str(self.dxf), str(destination))

    def test_unitless_export_requires_explicit_scale(self):
        no_units = ezdxf.readfile(self.dxf)
        no_units.units = 0
        no_units.saveas(self.dxf)
        out = self.root / 'units.dxf'
        with self.assertRaisesRegex(ValueError, '单位不明'):
            cad.cad_export_underlay(str(self.dxf), str(out))
        self.assertEqual(cad.cad_export_underlay(str(self.dxf), str(out), source_unit='m')['source_mm_per_unit'], 1000)

    def test_dwg_auto_cad_then_oda_and_cache_keeping_original_untouched(self):
        dwg = self.root / '输入.dwg'
        dwg.write_bytes(b'AC1032 fixture')
        original = dwg.read_bytes()

        def fake(kind, exe, staged, work):
            self.assertEqual(staged.read_bytes(), original)
            self.assertNotEqual(staged.parent, dwg.parent)
            if kind == 'AutoCAD':
                raise ValueError('cannot export')
            output = work / 'result.dxf'
            shutil.copyfile(self.dxf, output)
            return output

        converters = [('AutoCAD', self.root / 'accoreconsole.exe'), ('ODA', self.root / 'ODAFileConverter.exe')]
        with patch.object(cad_conversion, 'installed_converters', return_value=converters), \
                patch.object(cad_conversion, 'run_converter', side_effect=fake) as run:
            first = cad.cad_info(str(dwg))
            self.assertEqual(first['units']['mm_per_unit'], 10)
            cad.drawing.cache_clear()
            self.assertEqual(cad.cad_info(str(dwg)), first)
        self.assertEqual([call.args[0] for call in run.call_args_list], ['AutoCAD', 'ODA'])
        self.assertEqual(dwg.read_bytes(), original)

    def test_dwg_without_converter_offers_dxf_fallback(self):
        dwg = self.root / '输入.dwg'
        dwg.write_bytes(b'AC1032 fixture')
        with patch.object(cad_conversion, 'installed_converters', return_value=()):
            with self.assertRaisesRegex(ValueError, '请提供 DXF'):
                cad.cad_info(str(dwg))


if __name__ == '__main__':
    unittest.main()
