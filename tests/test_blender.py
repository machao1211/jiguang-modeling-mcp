# SPDX-License-Identifier: Apache-2.0
"""Offline tests for Blender discovery, binding, bridge requests and installation."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from http.client import HTTPConnection
import importlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


bundle = Path(__file__).resolve().parents[1] / 'src'
sys.path.insert(0, str(bundle))
import desktop_blender_scene as desktop
import plugin_blender as installer
import blender_mcp_server as mcp


with patch.dict(sys.modules, {
    'bpy': Mock(), 'bpy.app': Mock(), 'bpy.app.handlers': SimpleNamespace(persistent=lambda fn: fn),
    'mathutils': SimpleNamespace(Euler=Mock(), Matrix=Mock(), Vector=Mock()),
}):
    bridge_module = importlib.import_module('blender_jg_bridge')


class BlenderTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))

    def test_installer_checks_legacy_supported_versions_and_local_edits(self):
        user = self.root / 'AppData'
        user.mkdir()
        programs = self.root / 'Programs'
        for version in ('3.6', '4.5', '5.0', '3.5', '6.0'):
            root = programs / 'Blender Foundation' / f'Blender {version}'
            root.mkdir(parents=True)
            (root / 'blender.exe').touch()
        profile = {'APPDATA': str(user), 'ProgramFiles': str(programs)}
        apps = installer.installations(profile)
        self.assertEqual(list(apps), ['3.6', '4.5', '5.0'])
        with patch('desktop_profile.desktop_profile', return_value=profile), \
                patch.object(installer, 'install_lock', return_value=nullcontext()), \
                patch.object(installer, 'blender_processes', return_value=set()):
            self.assertEqual(installer.manage()['action'], 'install')
            self.assertEqual(installer.manage('install')['state'], 'restart')
            self.assertEqual(installer.manage()['state'], 'installed')
            self.assertTrue(all(installer.owned_bridge(file.read_bytes()) for file in apps.values()))
            path = apps['4.5']
            path.write_bytes(path.read_bytes() + b'\n# user edit\n')
            self.assertEqual(installer.manage('repair')['state'], 'conflict')
            self.assertTrue(path.read_bytes().endswith(b'# user edit\n'))

    def test_registration_discovers_two_independent_processes(self):
        records = [{'pid': pid, 'instance': f'{pid:032x}', 'token': f'{pid:064x}',
                    'port': port, 'protocol': 2} for pid, port in [(23, 11210), (42, 12211)]]
        for record in records:
            (self.root / f'pid-{record["pid"]}.json').write_text(json.dumps(record), encoding='utf-8')

        (self.root / 'pid-88.json').write_text(json.dumps(dict(records[0], pid=88, protocol=1)), encoding='utf-8')
        with self.assertRaises(desktop.SceneSelectionError):
            desktop.read_record(self.root, 88)
        (self.root / 'pid-88.json').unlink()

        def query(record, action):
            self.assertEqual(action, 'discover')
            row = dict(pid=record['pid'], id=record['instance'] + ':0:Scene',
                       count=2, path='C:/Projects/demo/业主/客厅.blend', version='4.5.0')
            return dict(ok=True, result=[row])

        found = []
        with patch.object(desktop, 'registry_directory', return_value=self.root), \
                patch.object(desktop, 'blender_processes', return_value={23, 42, 88}), \
                patch.object(desktop, 'bridge_request', side_effect=query) as request:
            desktop.discover_blender(found.append)
        self.assertEqual({row['pid'] for row in found}, {23, 42})
        self.assertEqual({call.args[0]['port'] for call in request.call_args_list}, {11210, 12211})

    def test_mcp_forwards_only_the_selected_document_and_latest_revision(self):
        instance = '1' * 32
        target = desktop.scene_row('blender', instance + ':2:Room', 12, 'C:/Projects/demo/模型/厅.blend', 0, '5.0.0')
        record = dict(instance=instance, pid=12, port=9999)
        response = dict(ok=True, scene=dict(target), result=dict(revision=19))
        with patch.object(desktop, 'selected_scene', return_value=target), \
                patch.object(desktop, 'blender_processes', return_value={12}), \
                patch.object(desktop, 'registry_directory', return_value=self.root), \
                patch.object(desktop, 'read_record', return_value=record), \
                patch.object(desktop, 'bridge_request', return_value=response) as request:
            self.assertEqual(mcp.execute_blender_code('print("ok")', 18)['result']['revision'], 19)
            arguments = request.call_args.kwargs
            self.assertEqual(arguments['target']['revision'], 18)
            self.assertEqual(arguments['target']['id'], target['id'])
            self.assertTrue(arguments['writes'])
            self.assertIs(arguments['parameters']['allow_delete'], False)
            with patch.object(mcp, 'allow_delete_objects', return_value=True):
                mcp.execute_blender_code('pass', 18)
            self.assertIs(request.call_args.kwargs['parameters']['allow_delete'], True)
            response['scene']['path'] = 'C:/Projects/demo/模型/别的.blend'
            with self.assertRaisesRegex(desktop.SceneSelectionError, '只读复核'):
                mcp.execute_blender_code('print("ok")', 19)

    def test_http_rejects_origin_and_bad_token_and_executes_only_via_timer(self):
        bridge = bridge_module.Bridge(self.root)
        server = bridge.server
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            connection = HTTPConnection('127.0.0.1', server.server_port, timeout=3)
            for headers in ({'Origin': 'https://example.com', 'Authorization': bridge.authorization.decode()},
                            {'Authorization': 'Bearer no-access'}):
                connection.request('POST', '/v1', '{}', dict(headers, **{'Content-Type': 'application/json'}))
                response = connection.getresponse()
                self.assertEqual(response.status, 403)
                response.read()
            self.assertTrue(bridge.queue.empty())
            connection.close()

            queued = Event()
            push = bridge.queue.put_nowait

            def enqueue(job):
                push(job)
                queued.set()

            record = dict(port=server.server_port, token=bridge.token, instance=bridge.instance)
            bridge.windows = Mock(return_value={})
            with patch.object(bridge.queue, 'put_nowait', side_effect=enqueue), ThreadPoolExecutor() as pool:
                response = pool.submit(desktop.bridge_request, record, 'discover')
                self.assertTrue(queued.wait(2))
                self.assertFalse(response.done())
                bridge.windows.assert_not_called()
                bridge.drain()
                self.assertTrue(response.result()['ok'])
                bridge.windows.assert_called_once()
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_expired_queue_item_is_never_executed(self):
        bridge = bridge_module.Bridge(self.root)
        self.addCleanup(bridge.server.server_close)
        bridge.dispatch = Mock()
        job = bridge_module.Job(dict(action='execute'))
        self.assertFalse(job.expire())
        bridge.slot.acquire()
        bridge.queue.put_nowait(job)
        bridge.drain()
        self.assertTrue(job.done.is_set())
        bridge.dispatch.assert_not_called()

    def test_wrong_revision_or_document_stops_before_executing(self):
        bridge = bridge_module.Bridge(self.root)
        self.addCleanup(bridge.server.server_close)
        window = SimpleNamespace(scene=SimpleNamespace(name='Room', objects=[]))
        bridge.windows = lambda: {'Room': window}
        bridge.revision = 10
        try:
            bridge_module.bpy.data.filepath = 'C:/Projects/demo/正确.blend'
            bridge_module.bpy.app.version_string = '5.0.0'
            target = dict(bridge.row(window), revision=9)
            for old in (target, dict(target, revision=10, path='C:/Projects/demo/错误.blend')):
                response = bridge.dispatch(dict(action='execute', target=old, parameters={'code': 'pass'}))
                self.assertFalse(response['ok'])
                self.assertEqual(response['error']['code'], 'SCENE_CHANGED')
            bridge_module.bpy.context.temp_override.assert_not_called()
        finally:
            bridge_module.bpy.reset_mock()

    def test_delete_policy_and_verified_rollback(self):
        bridge = bridge_module.Bridge(self.root)
        self.addCleanup(bridge.server.server_close)
        window = SimpleNamespace(scene=object())
        bridge.matches = Mock(return_value=True)
        bridge.windows = lambda: {'Room': window}
        target = {'id': 'instance:1:Room'}
        before = {4: ({'name': '原有'}, ('old',), set(), 'a')}
        with patch.object(bridge_module, 'bpy') as bpy:
            bpy.context.mode = 'OBJECT'
            bpy.ops.ed.undo_push.return_value = {'FINISHED'}
            bpy.ops.ed.undo.return_value = {'FINISHED'}
            for value in (None, 1, 'true'):
                result = bridge.write(window, target, 'execute', dict(code='pass', allow_delete=value))
                self.assertEqual(result['error']['code'], 'BAD_REQUEST')
            bpy.ops.ed.undo_push.assert_not_called()
            for restored, code in [(before, 'ROLLED_BACK'), ({}, 'WRITE_UNVERIFIED')]:
                with patch.object(bridge_module, 'snapshot', side_effect=[before, {}, restored]):
                    result = bridge.write(window, target, 'execute', dict(code='pass', allow_delete=False))
                self.assertEqual(result['error']['code'], code)
            self.assertEqual(bpy.ops.ed.undo.call_count, 2)
            with patch.object(bridge_module, 'snapshot', side_effect=[before, {}]), patch.object(bridge, 'row', return_value={}):
                result = bridge.write(window, target, 'execute', dict(code='pass', allow_delete=True))
            self.assertEqual(result['result']['deleted_count'], 1)
            self.assertEqual(bpy.ops.ed.undo.call_count, 2)

    def test_before_and_after_objects_distinguish_modified_and_removed(self):
        first = {11: ({'name': '原有物体'}, ('old',), {110}, 'a'),
                 12: ({'name': '删掉'}, ('old',), {120}, None),
                 13: ({'name': '不变'}, ('old',), {130}, 'b')}
        last = {11: ({'name': '原有物体'}, ('old',), {110}, 'c'),
                13: first[13], 14: ({'name': '新建'}, ('new',), {140}, 'd')}
        result = bridge_module.changes(first, last, {110, 130})
        self.assertEqual(result['created'], [{'name': '新建'}])
        self.assertEqual(result['modified'], [{'name': '原有物体'}])
        self.assertEqual(result['deleted'], [{'name': '删掉'}])
        self.assertEqual(result['dependency_updates'], ['不变'])

    def test_import_request_routes_all_supported_formats_and_rejects_bad_scale(self):
        checker = Mock(side_effect=lambda path, extensions: Path(path))
        with patch.dict(sys.modules, {'asset_library': SimpleNamespace(require_asset=checker)}), \
                patch.object(mcp, 'selected_blender_request', return_value={'ok': True}) as request:
            for suffix in ('.blend', '.fbx', '.obj', '.glb'):
                path = str(self.root / ('mesh' + suffix))
                self.assertTrue(mcp.import_asset(path, [1, 2, 3], 5, 90, 0.8)['ok'])
                self.assertEqual(request.call_args.args[0], 'import_asset')
                self.assertEqual(request.call_args.args[1]['path'], path)
                self.assertEqual(request.call_args.args[1]['position_m'], [1, 2, 3])
                self.assertEqual(request.call_args.kwargs['revision'], 5)
            with self.assertRaises(ValueError):
                mcp.import_asset(str(self.root / 'mesh.obj'), [1, 2, 3], 5, scale=float('nan'))
            self.assertEqual(request.call_count, 4)

    def test_capture_restores_settings_when_a_requested_view_fails(self):
        bridge = bridge_module.Bridge(self.root)
        self.addCleanup(bridge.server.server_close)
        rotation = Mock()
        rotation.copy.return_value = rotation
        view = SimpleNamespace(view_rotation=rotation, view_perspective='ORTHO')
        render = SimpleNamespace(resolution_x=640, resolution_y=480, resolution_percentage=80,
                                 filepath='before.jpg', image_settings=SimpleNamespace(file_format='JPEG'))
        region = SimpleNamespace(type='WINDOW', width=800, height=600)
        area = SimpleNamespace(type='VIEW_3D', regions=[region],
                               spaces=SimpleNamespace(active=SimpleNamespace(region_3d=view)))
        window = SimpleNamespace(screen=SimpleNamespace(areas=[area]),
                                 scene=SimpleNamespace(render=render, camera=None))

        def render_png(**kwargs):
            self.assertEqual(kwargs, {'write_still': True, 'view_context': True})
            self.assertEqual((render.resolution_x, render.resolution_y, render.image_settings.file_format),
                             (800, 600, 'PNG'))
            Path(render.filepath).write_bytes(b'test image')
            return {'FINISHED'}

        with patch.object(bridge_module.bpy.context, 'temp_override', return_value=nullcontext()), \
                patch.object(bridge_module.bpy.ops.render, 'opengl', side_effect=render_png):
            result = bridge.capture(window, dict(views=['top', 'front'], width=800))
            self.assertEqual([image['view'] for image in result['images']], ['top', 'front'])
            with self.assertRaisesRegex(bridge_module.BlenderToolError, '没有相机'):
                bridge.capture(window, dict(views=['top', 'camera'], width=800))
        self.assertEqual((render.resolution_x, render.resolution_y, render.resolution_percentage,
                          render.filepath, render.image_settings.file_format),
                         (640, 480, 80, 'before.jpg', 'JPEG'))
        self.assertEqual(view.view_perspective, 'ORTHO')

    def test_packaged_mcp_connects_and_lists_modeled_operations(self):
        async def connect():
            params = StdioServerParameters(command=sys.executable,
                                           args=['-I', '-B', '-X', 'utf8', str(bundle / 'blender_mcp_server.py')])
            async with stdio_client(params) as (reader, writer), ClientSession(reader, writer) as session:
                await session.initialize()
                result = await session.list_tools()
                return {tool.name for tool in result.tools}

        self.assertEqual(asyncio.run(connect()), {'get_scene_info', 'get_object_info', 'get_viewport_screenshot',
                                                 'execute_blender_code', 'import_asset'})


if __name__ == '__main__':
    unittest.main()
