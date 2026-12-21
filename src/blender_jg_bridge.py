# SPDX-License-Identifier: Apache-2.0
"""Blender startup module for the authenticated local JG Super Agent connector."""
from array import array
from contextlib import redirect_stdout
from hashlib import sha256
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
from math import isfinite, pi, radians
import ntpath
import os
from pathlib import Path
from queue import Empty, Queue
import secrets
from tempfile import NamedTemporaryFile
from threading import BoundedSemaphore, Event, Lock, Thread
import traceback

import bpy
from bpy.app.handlers import persistent
from mathutils import Euler, Matrix, Vector


VERSION = 2
MAX_INPUT = 262_144
MAX_REPLY = 1_048_576
WRITES = frozenset(('execute', 'import_asset'))
VIEWS = ('perspective', 'front', 'right', 'top', 'camera')
EXTENSIONS = ('.blend', '.fbx', '.obj', '.glb', '.gltf')
_bridge = None


class BlenderToolError(ValueError):
    pass


class LimitedOutput(io.StringIO):
    def write(self, text):
        super().write(text[:max(0, 8000 - self.tell())])
        return len(text)


class Job:
    def __init__(self, data):
        self.data = data
        self.result = None
        self.done = Event()
        self.lock = Lock()
        self.started = False
        self.cancelled = False

    def start(self):
        with self.lock:
            if self.cancelled:
                return False
            self.started = True
            return True

    def expire(self):
        with self.lock:
            self.cancelled = True
            return self.started


def fail(code, message, **details):
    return dict(ok=False, error=dict(code=code, message=message, **details))


class RequestHandler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def setup(self):
        self.request.settimeout(3)
        super().setup()

    def do_POST(self):
        bridge = self.server.bridge
        authorization = self.headers.get('Authorization', '')
        if (self.path != '/v1' or 'Origin' in self.headers
                or self.headers.get('Host') != f'127.0.0.1:{self.server.server_port}'
                or not hmac.compare_digest(authorization.encode('latin-1'), bridge.authorization)):
            self.send_error(403)
            return
        if self.headers.get_content_type() != 'application/json' or self.headers.get('Transfer-Encoding'):
            self.send_error(400)
            return
        try:
            length = int(self.headers['Content-Length'])
            if not 1 <= length <= MAX_INPUT:
                raise ValueError()
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict):
                raise ValueError()
        except (OSError, TypeError, ValueError, RecursionError):
            self.send_error(400)
            return
        if not bridge.slot.acquire(blocking=False):
            response = fail('BUSY', 'Blender 正在执行另一项操作，本次请求未提交。')
        else:
            job = Job(body)
            bridge.queue.put_nowait(job)
            timeout = 65 if body.get('action') in (*WRITES, 'capture') else 1.5
            if job.done.wait(timeout):
                response = job.result
            elif job.expire() and body.get('action') in WRITES:
                response = fail('WRITE_UNVERIFIED', 'Blender 写入已超时，先只读核对现场。')
            else:
                response = fail('TIMEOUT', 'Blender 暂未响应，刷新场景后重试。')
        try:
            reply = json.dumps(dict(response, instance=bridge.instance), ensure_ascii=False,
                               allow_nan=False).encode('utf-8')
            if len(reply) > MAX_REPLY:
                raise ValueError()
        except (ValueError, TypeError):
            reply = json.dumps(dict(fail('REPLY_INVALID', 'Blender 返回结果异常，请只读核实现场。'),
                                    instance=bridge.instance)).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(reply)))
        self.end_headers()
        try:
            self.wfile.write(reply)
        except (BrokenPipeError, ConnectionResetError):
            pass


class LocalServer(ThreadingHTTPServer):
    request_queue_size = 8

    def __init__(self, bridge):
        self.bridge = bridge
        self.thread_slots = BoundedSemaphore(8)
        super().__init__(('127.0.0.1', 0), RequestHandler)

    def process_request(self, request, client_address):
        if not self.thread_slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.thread_slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.thread_slots.release()


def snapshot(scene):
    result = {}
    meshes = {}
    budget = 4_000_000
    for obj in scene.objects:
        key = getattr(obj, 'session_uid', None) or obj.as_pointer()
        mesh = obj.data
        summary = dict(name=obj.name, type=obj.type, location=list(obj.location),
                       dimensions=list(obj.dimensions), hidden=bool(obj.hide_viewport))
        parent = obj.parent.name if obj.parent else None
        materials = tuple(slot.material.name if slot.material else None for slot in obj.material_slots)
        geometry = None
        if obj.type == 'MESH' and mesh:
            pointer = mesh.as_pointer()
            if pointer not in meshes:
                fields = ((mesh.vertices, 'co', 'f', len(mesh.vertices) * 3),
                          (mesh.edges, 'vertices', 'i', len(mesh.edges) * 2),
                          (mesh.loops, 'vertex_index', 'i', len(mesh.loops)),
                          (mesh.polygons, 'loop_total', 'i', len(mesh.polygons)),
                          (mesh.polygons, 'material_index', 'i', len(mesh.polygons)))
                length = sum(field[3] for field in fields)
                digest = sha256() if length <= budget else None
                if digest is not None:
                    budget -= length
                    for collection, field, typecode, count in fields:
                        data = array(typecode, [0]) * count
                        if count:
                            collection.foreach_get(field, data)
                        digest.update(data)
                meshes[pointer] = (tuple(field[3] for field in fields), digest.hexdigest() if digest else None)
            geometry = meshes[pointer]
        counts, digest = geometry if geometry else (None, None)
        signature = (tuple(tuple(row) for row in obj.matrix_world), parent,
                     getattr(mesh, 'name_full', None), counts, materials, bool(obj.hide_render),
                     tuple(c.name for c in obj.users_collection),
                     tuple((m.name, m.type, bool(m.show_viewport)) for m in obj.modifiers))
        data_ids = {item.as_pointer() for item in (obj, mesh, *(slot.material for slot in obj.material_slots))
                    if item is not None}
        result[key] = summary, signature, data_ids, digest
    return result


def changes(before, after, touched):
    added = [item[0] for key, item in after.items() if key not in before]
    removed = [item[0] for key, item in before.items() if key not in after]
    modified, possibly_modified = [], []
    for key, item in after.items():
        previous = before.get(key)
        if not previous:
            continue
        if item[:2] != previous[:2] or (item[3] and previous[3] and item[3] != previous[3]):
            modified.append(item[0])
        elif item[2] & touched:
            possibly_modified.append(item[0]['name'])
    return dict(created=added[:200], modified=modified[:200], deleted=removed[:200],
                created_count=len(added), modified_count=len(modified), deleted_count=len(removed),
                dependency_updates=possibly_modified[:200],
                truncated=max(len(added), len(removed), len(modified)) > 200)


class Bridge:
    def __init__(self, root):
        self.root = root
        self.pid = os.getpid()
        self.instance = secrets.token_hex(16)
        self.token = secrets.token_hex(32)
        self.authorization = ('Bearer ' + self.token).encode()
        self.document = 0
        self.revision = 0
        self.touched = None
        self.record = root / 'instances' / f'pid-{self.pid}.json'
        self.queue = Queue(maxsize=1)
        self.slot = Lock()
        self.timer = self.drain
        self.thread = None
        self.server = LocalServer(self)

    def start(self):
        self.record.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(mode='w', encoding='utf-8', dir=self.record.parent, delete=False) as stream:
            temp = Path(stream.name)
            json.dump(dict(protocol=VERSION, pid=self.pid, port=self.server.server_port,
                           token=self.token, instance=self.instance), stream)
        try:
            os.replace(temp, self.record)
        finally:
            temp.unlink(missing_ok=True)
        bpy.app.timers.register(self.timer, first_interval=.05, persistent=True)
        thread = Thread(target=self.server.serve_forever, kwargs=dict(poll_interval=.25), daemon=True)
        thread.start()
        self.thread = thread

    def close(self):
        if bpy.app.timers.is_registered(self.timer):
            bpy.app.timers.unregister(self.timer)
        if self.thread is not None:
            self.server.shutdown()
            self.thread.join()
        self.server.server_close()
        try:
            record = json.loads(self.record.read_text(encoding='utf-8'))
            if record.get('instance') == self.instance:
                self.record.unlink(missing_ok=True)
        except (ValueError, OSError):
            pass

    def drain(self):
        try:
            job = self.queue.get_nowait()
        except Empty:
            return .05
        try:
            if job.start():
                job.result = self.dispatch(job.data)
        except Exception as exc:
            job.result = fail('BRIDGE_ERROR', str(exc)[:1000])
        finally:
            self.slot.release()
            job.done.set()
        return .05

    def row(self, window):
        scene = window.scene
        return dict(pid=self.pid, id=f'{self.instance}:{self.document}:{scene.name}',
                    scene_name=scene.name, path=bpy.data.filepath, count=len(scene.objects),
                    version=bpy.app.version_string)

    def windows(self):
        windows = {}
        for entry in bpy.context.window_manager.windows:
            if entry.scene:
                windows.setdefault(entry.scene.name, entry)
        return windows

    def matches(self, window, target):
        row = self.row(window)
        return (row['pid'] == target.get('pid') and row['id'] == target.get('id')
                and row['version'] == target.get('version')
                and ntpath.normcase(ntpath.normpath(row['path'])) ==
                ntpath.normcase(ntpath.normpath(target.get('path', '')))
                and bool(row['path']) == bool(target.get('path')))

    def dispatch(self, data):
        action, target, parameters = data.get('action'), data.get('target'), data.get('parameters')
        if not isinstance(action, str) or not isinstance(parameters, dict):
            return fail('BAD_REQUEST', 'Blender 请求不完整。')
        windows = self.windows()
        if action == 'discover':
            return dict(ok=True, result=[self.row(window) for window in list(windows.values())[:32]])
        if (not isinstance(target, dict) or not isinstance(target.get('id'), str)
                or not isinstance(target.get('path'), str)):
            return fail('SCENE_CHANGED', 'Blender 目标场景不完整。')
        window = windows.get(target['id'].split(':', 2)[-1])
        if not window or not self.matches(window, target):
            return fail('SCENE_CHANGED', 'Blender 文档已变化，请重新选择后继续。')
        if action in WRITES and (type(target.get('revision')) is not int or target['revision'] != self.revision):
            return fail('SCENE_CHANGED', 'Blender 场景已变化，本次未写入，请重新读取场景。')
        with bpy.context.temp_override(window=window):
            if action in WRITES:
                return self.write(window, target, action, parameters)
            if action == 'scene':
                result = self.scene_info(window.scene, parameters)
            elif action == 'object':
                result = self.object_info(window.scene, parameters)
            elif action == 'capture':
                result = self.capture(window, parameters)
            else:
                return fail('UNKNOWN_TOOL', '不支持的 Blender 操作。')
            return dict(ok=True, scene=self.row(window), result=result)

    def scene_info(self, scene, parameters):
        offset, limit = parameters['offset'], parameters['limit']
        objects = list(scene.objects)
        selected = {obj.name for obj in bpy.context.selected_objects}
        return dict(revision=self.revision, scene=scene.name, path=bpy.data.filepath,
                    object_count=len(objects), file_dirty=bool(bpy.data.is_dirty),
                    unit_system=scene.unit_settings.system, unit_scale=scene.unit_settings.scale_length,
                    objects=[dict(name=obj.name, type=obj.type, selected=obj.name in selected)
                             for obj in objects[offset:offset + limit]],
                    next_offset=offset + limit if offset + limit < len(objects) else None,
                    undo_enabled=bool(bpy.context.preferences.edit.use_global_undo))

    def object_info(self, scene, parameters):
        obj = scene.objects.get(parameters['name'])
        if obj is None:
            raise BlenderToolError('目标 Blender 场景里没有该名称的对象。')
        return dict(name=obj.name, type=obj.type, location=list(obj.location),
                    dimensions=list(obj.dimensions), rotation_euler=list(obj.rotation_euler),
                    scale=list(obj.scale), hidden=bool(obj.hide_get()),
                    materials=[slot.material.name if slot.material else None for slot in obj.material_slots],
                    collections=[collection.name for collection in obj.users_collection],
                    parent=obj.parent.name if obj.parent else None)

    def write(self, window, target, action, parameters):
        if (bpy.context.mode != 'OBJECT' or not bpy.context.preferences.edit.use_global_undo
                or not bpy.ops.ed.undo_push.poll()):
            return fail('UNDO_UNAVAILABLE', '请在 Blender 切换到物体模式并启用全局撤销。')
        source = None
        if action == 'execute':
            if type(parameters.get('allow_delete')) is not bool:
                return fail('BAD_REQUEST', '缺少有效的删除权限，请更新连接器。')
            try:
                source = compile(parameters['code'], '<JG-Blender>', 'exec')
            except (ValueError, SyntaxError) as exc:
                return fail('PYTHON_SYNTAX', str(exc), line=getattr(exc, 'lineno', None))
        before = snapshot(window.scene)
        stdout = LimitedOutput()
        try:
            if bpy.ops.ed.undo_push(message='极光建模前') != {'FINISHED'}:
                return fail('UNDO_UNAVAILABLE', 'Blender 未能记录操作前的撤销状态，本次未写入。')
        except RuntimeError:
            return fail('UNDO_UNAVAILABLE', 'Blender 未能记录操作前的撤销状态，本次未写入。')
        self.touched = set()
        result = None
        try:
            with redirect_stdout(stdout):
                if source is not None:
                    scope = {'bpy': bpy, '__name__': '__jg_blender__'}
                    exec(source, scope)
                else:
                    result = import_asset(window.scene, parameters)
                if not self.matches(window, target):
                    raise BlenderToolError('脚本切换了 Blender 文档或场景。')
                bpy.context.view_layer.update()
            after = snapshot(window.scene)
            if not parameters.get('allow_delete', False) and before.keys() - after.keys():
                raise BlenderToolError('当前禁止删除既有对象。请先在输入框下方开启「允许删除对象」。')
            if bpy.ops.ed.undo_push(message='极光建模') != {'FINISHED'}:
                raise BlenderToolError('Blender 未能写入撤销记录。')
        except Exception as exc:
            line = next((entry.lineno for entry in reversed(traceback.extract_tb(exc.__traceback__))
                         if entry.filename == '<JG-Blender>'), None)
            rolled_back = False
            try:
                current = self.windows().get(target['id'].split(':', 2)[-1])
                if (current and self.matches(current, target) and bpy.ops.ed.undo.poll()
                        and bpy.ops.ed.undo_push(message='极光建模失败') == {'FINISHED'}
                        and bpy.ops.ed.undo() == {'FINISHED'}):
                    restored = self.windows().get(target['id'].split(':', 2)[-1])
                    if restored and self.matches(restored, target):
                        expected = {item[0]['name']: (*item[:2], item[3]) for item in before.values()}
                        actual = {item[0]['name']: (*item[:2], item[3]) for item in snapshot(restored.scene).values()}
                        rolled_back = expected == actual
            except Exception:
                pass
            self.revision += 1
            return fail('ROLLED_BACK' if rolled_back else 'WRITE_UNVERIFIED', str(exc)[:1000],
                        line=line, scene_rollback_verified=rolled_back, stdout=stdout.getvalue(),
                        traceback=''.join(traceback.format_exception(type(exc), exc, exc.__traceback__))[-4000:])
        finally:
            touched, self.touched = self.touched, None
        self.revision += 1
        receipt = changes(before, after, touched)
        receipt.update(revision=self.revision, stdout=stdout.getvalue())
        if result is not None:
            receipt['import'] = result
        return dict(ok=True, scene=self.row(window), result=receipt)

    def capture(self, window, parameters):
        area = next((area for area in window.screen.areas if area.type == 'VIEW_3D'), None)
        region = next((region for region in area.regions if region.type == 'WINDOW'), None) if area else None
        if not region:
            raise BlenderToolError('当前 Blender 工作区没有可截图的三维视口。')
        width, views = parameters['width'], parameters['views']
        out = self.root / 'captures'
        out.mkdir(parents=True, exist_ok=True)
        results = []
        view3d = area.spaces.active.region_3d
        previous = view3d.view_rotation.copy(), view3d.view_perspective
        orthographic_angles = dict(front=(pi / 2, 0, 0), right=(pi / 2, 0, pi / 2), top=(0, 0, 0))
        scene = window.scene
        render = scene.render
        settings = (render.resolution_x, render.resolution_y, render.resolution_percentage,
                    render.filepath, render.image_settings.file_format)
        with bpy.context.temp_override(window=window, area=area, region=region):
            try:
                for view in views:
                    file = out / f'{self.pid}-{secrets.token_hex(8)}-{view}.png'
                    if view in orthographic_angles:
                        view3d.view_rotation = Euler(orthographic_angles[view], 'XYZ').to_quaternion()
                        view3d.view_perspective = 'ORTHO'
                    elif view == 'camera':
                        if not scene.camera:
                            raise BlenderToolError('当前场景没有相机。')
                        view3d.view_perspective = 'CAMERA'
                    else:
                        view3d.view_rotation = previous[0]
                        view3d.view_perspective = 'PERSP'
                    render.resolution_x = width
                    render.resolution_y = max(64, min(2160, round(width * region.height / max(1, region.width))))
                    render.resolution_percentage = 100
                    render.filepath = str(file)
                    render.image_settings.file_format = 'PNG'
                    if bpy.ops.render.opengl(write_still=True, view_context=True) != {'FINISHED'} or not file.is_file():
                        raise BlenderToolError('Blender 没有生成视口截图。')
                    results.append(dict(path=str(file), view=view, width=render.resolution_x, height=render.resolution_y))
            finally:
                view3d.view_rotation, view3d.view_perspective = previous
                (render.resolution_x, render.resolution_y, render.resolution_percentage,
                 render.filepath, render.image_settings.file_format) = settings
        return dict(images=results)


def import_asset(scene, parameters):
    path = Path(parameters['path'])
    if not path.is_absolute() or path.suffix.lower() not in EXTENSIONS or not path.is_file() or path.resolve() != path:
        raise BlenderToolError('素材路径或格式已变化，请重新检索素材。')
    if not 0 < parameters['scale'] <= 1_000:
        raise BlenderToolError('缩放比例无效。')
    if not all(isfinite(v) for v in (*parameters['position_m'], parameters['rotate_z_deg'])):
        raise BlenderToolError('素材摆放坐标或角度无效。')
    suffix = path.suffix.lower()
    old_objects = {obj.as_pointer() for obj in scene.objects}
    old_images = {image.as_pointer() for image in bpy.data.images}
    if suffix == '.blend':
        with bpy.data.libraries.load(str(path), link=False) as (available, target):
            target.objects = available.objects
        collection = bpy.data.collections.new(path.stem)
        scene.collection.children.link(collection)
        for obj in target.objects:
            if obj is not None:
                collection.objects.link(obj)
    else:
        if suffix == '.obj':
            status = bpy.ops.wm.obj_import(filepath=str(path))
        elif suffix == '.fbx':
            if 'fbx_import' in dir(bpy.ops.wm):
                status = bpy.ops.wm.fbx_import(filepath=str(path))
            else:
                status = bpy.ops.import_scene.fbx(filepath=str(path), use_image_search=False)
        else:
            status = bpy.ops.import_scene.gltf(filepath=str(path))
        if status != {'FINISHED'}:
            raise BlenderToolError('Blender 素材导入未完成。')
    bpy.context.view_layer.update()
    imported = [obj for obj in scene.objects if obj.as_pointer() not in old_objects]
    if not imported:
        raise BlenderToolError('素材不包含可合并的 Blender 对象。')
    points = [obj.matrix_world @ Vector(corner) for obj in imported
              if obj.type in {'MESH', 'CURVE', 'SURFACE', 'FONT', 'META', 'VOLUME'}
              for corner in obj.bound_box]
    if not points:
        points = [obj.matrix_world.translation for obj in imported]
    lowest = Vector(((min(v.x for v in points) + max(v.x for v in points)) / 2,
                     (min(v.y for v in points) + max(v.y for v in points)) / 2,
                     min(v.z for v in points)))
    scale = scene.unit_settings.scale_length
    target = Vector(parameters['position_m']) / (scale if scale > 0 else 1)
    matrix = (Matrix.Translation(target) @ Matrix.Rotation(radians(parameters['rotate_z_deg']), 4, 'Z')
              @ Matrix.Scale(parameters['scale'], 4) @ Matrix.Translation(-lowest))
    new_objects = {obj.as_pointer() for obj in imported}
    for obj in imported:
        if obj.parent is None or obj.parent.as_pointer() not in new_objects:
            obj.matrix_world = matrix @ obj.matrix_world
    relinked = []
    root = path.parent
    for image in bpy.data.images:
        if image.as_pointer() in old_images or image.packed_file or image.source != 'FILE' or not image.filepath:
            continue
        name = ntpath.basename(image.filepath)
        for directory in (root, root / 'maps', root / 'textures'):
            source = directory / name
            if source.is_file() and source.resolve().is_relative_to(root):
                image.filepath = str(source)
                relinked.append(name)
                break
    return dict(asset=path.name, object_count=len(imported), textures_relinked=relinked[:200])


@persistent
def on_load(*_):
    if _bridge:
        _bridge.document += 1
        _bridge.revision += 1


@persistent
def on_update(scene, depsgraph):
    if _bridge:
        _bridge.revision += 1
        if _bridge.touched is not None:
            _bridge.touched.update(entry.id.original.as_pointer() for entry in depsgraph.updates)


def register():
    global _bridge
    if _bridge or bpy.app.background:
        return
    root = os.environ.get('LOCALAPPDATA')
    if not root:
        raise RuntimeError('Blender 无法定位当前 Windows 用户目录。')
    bridge = Bridge(Path(root) / 'jg-blender-mcp')
    try:
        bridge.start()
    except Exception:
        bridge.close()
        raise
    _bridge = bridge
    bpy.app.handlers.load_post.append(on_load)
    bpy.app.handlers.depsgraph_update_post.append(on_update)


def unregister():
    global _bridge
    if _bridge:
        bpy.app.handlers.load_post.remove(on_load)
        bpy.app.handlers.depsgraph_update_post.remove(on_update)
        _bridge.close()
        _bridge = None
