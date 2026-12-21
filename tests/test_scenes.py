# SPDX-License-Identifier: Apache-2.0
"""Standalone target-file and explicit deletion-permission contracts."""
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import scenes


class SceneProtocolTests(unittest.TestCase):
    def test_empty_selection_cannot_authorize_delete_or_choose_a_document(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(scenes.read_scene())
            self.assertFalse(scenes.allow_delete_objects())
            with self.assertRaises(scenes.SceneSelectionError):
                scenes.selected_scene('blender')

    def test_only_explicit_boolean_true_authorizes_delete(self):
        for value in (False, 1, 'true', None):
            with self.subTest(value=value):
                self.assertFalse(scenes.allow_delete_objects({'allowDelete': value}))
        self.assertTrue(scenes.allow_delete_objects({'allowDelete': True}))

    def test_valid_selection_round_trips_and_wrong_software_is_rejected(self):
        target = scenes.scene_row('blender', 'chosen-document', 123, 'C:/Projects/demo/room.blend', 0, '5.0')
        with TemporaryDirectory() as scratch:
            file = Path(scratch) / 'selection.json'
            file.write_text(json.dumps(target), encoding='utf-8')
            with patch.dict(os.environ, JG_SCENE_TARGET=str(file)):
                self.assertEqual(scenes.selected_scene('blender'), target)
                with self.assertRaises(scenes.SceneSelectionError):
                    scenes.selected_scene('autocad')
                file.write_bytes(b' ' * 32769)
                with self.assertRaises(scenes.SceneSelectionError):
                    scenes.read_scene()

    def test_changed_document_identity_is_rejected_but_count_is_not_identity(self):
        target = scenes.scene_row('blender', 'chosen-document', 123, 'C:/Projects/demo/room.blend', 0, '5.0')
        scenes.require_same_scene(target, dict(target, count=3))
        for update in ({'pid': 124}, {'id': 'other'}, {'version': '6.0'}, {'path': 'C:/Projects/demo/other.blend'}):
            with self.subTest(update=update), self.assertRaises(scenes.SceneSelectionError):
                scenes.require_same_scene(target, dict(target, **update))


if __name__ == '__main__':
    unittest.main()
