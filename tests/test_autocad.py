# SPDX-License-Identifier: Apache-2.0
"""Tests for the packaged AutoCAD connector, without opening or editing user drawings."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import struct
import sys
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch
from uuid import uuid4
import xml.etree.ElementTree as ET


interior = Path(__file__).resolve().parents[1] / 'src'
sys.path.insert(0, str(interior))

import win32api
import win32file
import win32pipe
from mcp.server.fastmcp.exceptions import ToolError

import autocad_mcp_server as mcp
import desktop_autocad_scene as scene
import plugin_autocad as plugin


RECORD = {'pid': 40, 'pipe': 'jg-autocad-40-' + 'a' * 32}
TARGET = dict(kind='autocad', id='a' * 32, pid=40, path=r'C:\Projects\demo\设计\平面图.dwg',
              name='平面图.dwg', count=None, version='24.3')


class AutoCadConnector(unittest.TestCase):
    def test_selected_drawing_identity_is_required_for_each_write(self):
        other = dict(TARGET, path=r'C:\Projects\demo\设计\旧版.dwg')
        with patch.object(scene, 'selected_scene', side_effect=[TARGET, other]), \
                patch.object(scene, 'records', return_value=[RECORD]), patch.object(scene, 'request') as transport:
            with self.assertRaisesRegex(scene.SceneSelectionError, '场景已变化'):
                scene.scene_call('edit', {'revision': 18, 'op': 'export', 'pid': 10})
            transport.assert_not_called()
        with patch.object(scene, 'selected_scene', return_value=TARGET), \
                patch.object(scene, 'records', return_value=[RECORD]), \
                patch.object(scene, 'request', return_value={'revision': 19, 'verified': True}) as transport:
            self.assertTrue(scene.scene_call('edit', {'revision': 18, 'id': 'fake', 'path': 'fake'})['verified'])
            transport.assert_called_once_with(RECORD, dict(op='edit', revision=18, pid=40,
                                                            id=TARGET['id'], path=TARGET['path']))

    def test_write_transport_failure_is_not_replayed(self):
        with patch.object(scene, 'selected_scene', return_value=TARGET), \
                patch.object(scene, 'records', return_value=[RECORD]), \
                patch.object(scene, 'request', side_effect=TimeoutError) as transport:
            with self.assertRaisesRegex(scene.SceneSelectionError, '结果无法确认'):
                scene.scene_call('edit', {'revision': 18})
            transport.assert_called_once()

    def test_named_pipe_checks_server_pid_and_can_transfer_unicode(self):
        pid = win32api.GetCurrentProcessId()
        name = f'jg-autocad-{pid}-{uuid4().hex}'
        ready = Event()
        expected = '{"test":"图纸"}'.encode('utf8')
        reply = '{"ok":true,"result":{"path":"图纸.dwg"}}'.encode('utf8')

        def serve():
            pipe = win32pipe.CreateNamedPipe(r'\\.\pipe' + '\\' + name, win32pipe.PIPE_ACCESS_DUPLEX,
                                            win32pipe.PIPE_TYPE_BYTE, 1, 4096, 4096, 1000, None)
            try:
                ready.set()
                win32pipe.ConnectNamedPipe(pipe, None)
                _, data = win32file.ReadFile(pipe, len(expected) + 4)
                self.assertEqual(data, struct.pack('<I', len(expected)) + expected)
                win32file.WriteFile(pipe, struct.pack('<I', len(reply)) + reply)
                win32file.FlushFileBuffers(pipe)
            finally:
                pipe.Close()

        with ThreadPoolExecutor(1) as worker:
            future = worker.submit(serve)
            self.assertTrue(ready.wait(timeout=2))
            self.assertEqual(scene.request(dict(pid=pid, pipe=name), dict(test='图纸')), {'path': '图纸.dwg'})
            future.result(timeout=3)

    def test_registry_and_schema_can_start_without_autocad(self):
        async def exercise():
            tools = {tool.name: tool for tool in await mcp.mcp.list_tools()}
            self.assertEqual(set(tools), {
                'autocad_document_info', 'autocad_query_entities', 'autocad_viewport',
                'autocad_edit', 'autocad_undo_last', 'autocad_export_copy',
            })
            with patch.object(mcp, 'scene_call', return_value={'revision': 20}) as call:
                for invalid in (
                    {'type': 'delete', 'handle': 'all'},
                    {'type': 'line', 'start': [0, 0], 'end': [1, 2], 'unknown': True},
                    {'type': 'circle', 'center': [0, 0], 'radius': 0},
                    {'type': 'layer', 'name': 'PLAN', 'colorIndex': 256},
                ):
                    with self.subTest(invalid=invalid), self.assertRaises(ToolError):
                        await mcp.mcp.call_tool('autocad_edit', {'revision': 19, 'operations': [invalid]})
                call.assert_not_called()
                batch = {'revision': 19, 'operations': [
                    {'type': 'line', 'start': [0, 0], 'end': [1, 2]},
                    {'type': 'delete', 'handle': '3B2'},
                ]}
                with patch.object(mcp, 'allow_delete_objects', return_value=False), self.assertRaisesRegex(ToolError, '允许删除对象'):
                    await mcp.mcp.call_tool('autocad_edit', batch)
                call.assert_not_called()
                with patch.object(mcp, 'allow_delete_objects', return_value=True):
                    await mcp.mcp.call_tool('autocad_edit', batch)
                call.assert_called_once_with('edit', dict(revision=19, operations=[
                    dict(type='line', start=[0.0, 0.0], end=[1.0, 2.0]), dict(type='delete', handle='3B2'),
                ]))
        asyncio.run(exercise())

    def test_export_rejects_existing_or_nonlocal_path(self):
        with TemporaryDirectory() as scratch, patch.object(mcp, 'scene_call') as call:
            path = Path(scratch) / '项目.dwg'
            path.write_bytes(b'drawing')
            for invalid in (str(path), 'project.dxf', r'\\server\share\floor.dxf'):
                with self.subTest(path=invalid), self.assertRaises(ValueError):
                    mcp.autocad_export_copy(1, invalid)
            call.assert_not_called()
            self.assertEqual(path.read_bytes(), b'drawing')
            mcp.autocad_export_copy(1, str(path.with_suffix('.dxf')))
            call.assert_called_once_with('export', dict(revision=1, output=str(path.with_suffix('.dxf'))))



if __name__ == '__main__':
    unittest.main()
