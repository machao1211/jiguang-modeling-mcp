# SPDX-License-Identifier: Apache-2.0
"""Exercise the desktop asset library against isolated local files."""

import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

interior = Path(__file__).resolve().parents[1] / 'src'
sys.path.insert(0, str(interior))
import asset_library as assets


@unittest.skipUnless(os.name == 'nt', 'Desktop asset roots are defined for Windows.')
class AssetLibraryTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory(prefix='极光-素材库-')))
        self.data = self.folder / 'data'
        self.root = self.folder / '家具库'
        self.other = self.folder / '轮廓库'
        self.outside = self.folder / '未配置'
        for path in (self.data, self.root, self.other, self.outside):
            path.mkdir()
        self.enterContext(patch.dict(os.environ, JG_ASSET_DATA=str(self.data)))
        self.config(self.root, self.other)

    def config(self, *paths):
        (self.data / 'asset-roots.json').write_text(json.dumps([str(p) for p in paths], ensure_ascii=False),
                                                  encoding='utf-8')

    def file(self, root, filename, data=b'asset fixture'):
        path = root / filename
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(data)
        return path

    def junction(self, path, target):
        args = ['powershell.exe', '-NoProfile', '-NonInteractive', '-Command',
                'New-Item -ItemType Junction -Path $env:JG_TEST_ASSET_LINK -Target $env:JG_TEST_ASSET_TARGET | Out-Null']
        env = {**os.environ, 'JG_TEST_ASSET_LINK': str(path), 'JG_TEST_ASSET_TARGET': str(target)}
        result = subprocess.run(args, env=env, capture_output=True, timeout=15,
                                creationflags=subprocess.CREATE_NO_WINDOW)
        if result.returncode or not path.is_junction():
            self.fail(f'无法建立测试用目录联接。PowerShell 退出码 {result.returncode}')

    def test_chinese_keywords_fields_and_short_matches(self):
        curved = self.file(self.root, '客厅/意式弧形沙发/暖白组合.MAX')
        self.file(self.root, '客厅/意式弧形沙发/暖白组合.SKp')
        self.file(self.root, '卧室/边桌/暖白小桌.obj')
        self.file(self.other, '意式弧形沙发/fatigued.blend')
        items = assets.asset_search('意式弧形沙发 暖白', formats=['.MAX'])['items']
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]['name'], curved.stem)
        self.assertEqual(items[0]['category'], '家具库/客厅/意式弧形沙发')
        self.assertEqual(items[0]['format'], 'max')
        self.assertEqual(len(assets.asset_search('沙发 白')['items']), 2)
        self.assertEqual(assets.asset_search('暖白 圆桌')['items'], [])
        self.assertEqual(assets.asset_search('意式弧形沙发"')['items'], [])

    def test_refresh_updates_size_removes_missing_and_indexes_new_files(self):
        model = self.file(self.root, '沙发.max', b'abc')
        old = self.file(self.root, '次卧床.max')
        baseline = {row['name']: row for row in assets.asset_search('')['items']}
        self.assertEqual(baseline['沙发']['size'], 3)

        model.write_bytes(b'updated asset geometry')
        old.unlink()
        self.file(self.other, '吧台/金属灯.glb')
        updated = {row['name']: row for row in assets.asset_search('', refresh=True)['items']}
        self.assertEqual(set(updated), {'沙发', '金属灯'})
        self.assertEqual(updated['沙发']['asset_id'], baseline['沙发']['asset_id'])
        self.assertEqual(updated['沙发']['size'], len(b'updated asset geometry'))
        self.assertEqual(assets.asset_search('次卧床')['items'], [])
        with self.assertRaisesRegex(ValueError, '未收录'):
            assets.asset_inspect(baseline['次卧床']['asset_id'])

    def test_single_preview_is_not_assigned_to_multiple_different_assets(self):
        self.file(self.root, '餐桌.skp')
        preview = self.file(self.root, '效果图.jpg')
        self.assertEqual(assets.asset_search('餐桌')['items'][0]['preview'], str(preview))
        self.file(self.root, '餐椅.blend')
        self.assertTrue(all(not row['preview'] for row in assets.asset_search('', refresh=True)['items']))

    def test_preview_texture_scope_and_format_specific_targets(self):
        model = self.file(self.root, '客厅/深绿色沙发.skp')
        image = self.file(model.parent, '深绿色沙发.png')
        sibling = self.file(model.parent, '深绿色布纹.jpg')
        map_path = self.file(model.parent, 'maps/轮廓法线.png')
        texture = self.file(model.parent, 'textures/布纹粗糙度.webp')
        self.file(model.parent, 'maps/子目录/不扫描.png')
        self.file(model.parent, '参考/不扫描.jpg')
        self.file(model.parent, 'maps/说明.txt')
        self.file(self.other, '其他贴图.jpg')
        entry = assets.asset_search('深绿色沙发')['items'][0]
        self.assertEqual(Path(entry['preview']), image)
        result = assets.asset_inspect(entry['asset_id'])
        self.assertEqual(Path(result['path']), model)
        self.assertEqual({Path(item) for item in result['textures']}, {sibling, map_path, texture})
        self.assertEqual({Path(folder) for folder in result['texture_dirs']}, {map_path.parent, texture.parent})
        self.assertEqual(result['targets'], ['sketchup'])
        self.assertFalse(result['truncated'])

    def test_asset_and_texture_scan_exclude_junctions_outside_roots(self):
        self.file(self.outside, '不应收录.blend')
        maps_outside = self.file(self.outside, '资产外部贴图.png')
        self.junction(self.root / '迁移库', self.outside)
        model = self.file(self.root, '客厅/餐椅.max')
        self.junction(model.parent / 'maps', maps_outside.parent)
        rows = assets.asset_search('')['items']
        self.assertEqual([row['name'] for row in rows], ['餐椅'])
        receipt = assets.asset_inspect(rows[0]['asset_id'])
        self.assertEqual(receipt['textures'], [])
        self.assertEqual(receipt['texture_dirs'], [])
        with self.assertRaises(ValueError):
            assets.require_asset(str(self.root / '迁移库' / '不应收录.blend'), ('.blend',))
        with self.assertRaises(ValueError):
            assets.require_asset(str(self.outside / '不应收录.blend'), ('.blend',))

    def test_cached_preview_and_texture_directory_are_revalidated(self):
        self.enterContext(patch.object(assets, 'time', return_value=100.0))
        model = self.file(self.root, '客厅/边几.max')
        preview = self.file(model.parent, '边几.png')
        maps = model.parent / 'maps'
        maps.mkdir()
        self.file(self.outside, '外部.png')
        entry = assets.asset_search('边几')['items'][0]
        self.assertEqual(Path(entry['preview']), preview)
        self.assertEqual(assets.asset_inspect(entry['asset_id'])['texture_dirs'], [str(maps)])
        preview.unlink()
        maps.rmdir()
        self.junction(preview, self.outside)
        self.junction(maps, self.outside)
        self.assertIsNone(assets.asset_search('边几')['items'][0]['preview'])
        inspected = assets.asset_inspect(entry['asset_id'])
        self.assertIsNone(inspected['preview'])
        self.assertEqual(inspected['textures'], [])
        self.assertEqual(inspected['texture_dirs'], [])

    def test_configuration_changes_prune_scans_and_restrict_old_assets(self):
        self.file(self.root, '沙发.max')
        self.file(self.other, '灯具.blend')
        before = {item['name']: item for item in assets.asset_search('')['items']}
        self.config(self.other)
        with self.assertRaisesRegex(ValueError, '添加'):
            assets.asset_inspect(before['沙发']['asset_id'])
        self.assertEqual([item['name'] for item in assets.asset_search('')['items']], ['灯具'])
        self.config()
        empty = assets.asset_search('')
        self.assertEqual(empty['items'], [])
        self.assertIn('添加', empty['message'])

    def test_invalid_parameters_and_file_types_have_clear_failures(self):
        model = self.file(self.root, '家具.glb')
        with self.assertRaisesRegex(ValueError, '格式'):
            assets.asset_search('', formats=['exe'])
        with self.assertRaisesRegex(ValueError, '关键词'):
            assets.asset_search('a ' * 17)
        with self.assertRaisesRegex(ValueError, '100'):
            assets.asset_search('', limit=101)
        with self.assertRaisesRegex(ValueError, '格式'):
            assets.require_asset(str(model), ('.max',))
        with self.assertRaisesRegex(ValueError, '本机'):
            assets.require_asset('家具.glb', ('.glb',))
        with self.assertRaisesRegex(ValueError, '未收录'):
            assets.asset_inspect('unknown')


if __name__ == '__main__':
    unittest.main()
