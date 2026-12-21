# SPDX-License-Identifier: Apache-2.0
"""Desktop scene selection contract and bounded, read-only discovery."""
import json
import os
from pathlib import Path, PureWindowsPath
from queue import Empty, Queue
from threading import Thread
from time import monotonic

SOFTWARE = {'max3d': '3ds Max', 'sketchup': 'SketchUp', 'blender': 'Blender', 'autocad': 'AutoCAD'}


class SceneSelectionError(ValueError):
    pass


def read_scene():
    target = os.environ.get('JG_SCENE_TARGET')
    if target is None:
        return None
    filename = Path(target)
    if not filename.is_absolute():
        raise SceneSelectionError('场景选择路径无效，请点击顶栏的「选择软件场景」重新连接。')
    try:
        with filename.open('rb') as source:
            data = source.read(32769)
        if len(data) > 32768:
            raise ValueError()
        scene = json.loads(data.decode('utf-8'))
        if scene != {} and not valid_scene(scene):
            raise ValueError()
    except (OSError, ValueError, RecursionError) as exc:
        raise SceneSelectionError('无法读取有效的场景选择，请点击顶栏的「选择软件场景」重新连接。') from exc
    return scene or None


def allow_delete_objects(scene=None) -> bool:
    target = read_scene() if scene is None else scene
    return isinstance(target, dict) and target.get('allowDelete') is True


def selected_scene(kind):
    scene = read_scene()
    if not scene:
        raise SceneSelectionError('请先点击顶栏的「选择软件场景」。')
    if scene['kind'] != kind:
        raise SceneSelectionError('当前选定的是另一款建模软件的场景，请点击顶栏的「选择软件场景」重新连接。')
    return scene


def valid_scene(scene):
    return (isinstance(scene, dict) and isinstance(scene.get('kind'), str) and scene['kind'] in SOFTWARE
            and type(scene.get('pid')) is int and 0 < scene['pid'] <= 0xffffffff
            and isinstance(scene.get('id'), str) and 0 < len(scene['id']) <= 512
            and isinstance(scene.get('path'), str) and len(scene['path']) <= 8192
            and isinstance(scene.get('name'), str) and 0 < len(scene['name']) <= 512
            and isinstance(scene.get('version'), str) and 0 < len(scene['version']) <= 128
            and 'count' in scene and (scene['count'] is None or type(scene['count']) is int and scene['count'] >= 0))


def scene_row(kind, identifier, pid, path, count, version):
    if not isinstance(path, str):
        raise SceneSelectionError('桥接器未返回有效的场景路径。')
    row = dict(kind=kind, id=identifier, pid=pid, name=PureWindowsPath(path).name or '未命名',
               path=path, count=count, version=version)
    if not valid_scene(row):
        raise SceneSelectionError('桥接器未返回完整的场景信息。')
    return row


def same_scene(first, second):
    return (all(first[key] == second[key] for key in ('kind', 'id', 'pid', 'version'))
            and PureWindowsPath(first['path']) == PureWindowsPath(second['path']))


def require_same_scene(first, second):
    if not same_scene(first, second):
        raise SceneSelectionError('目标场景已变化，请点击顶栏的「选择软件场景」重新连接。')


def discover(probes, timeout=3):
    results = Queue()
    scenes, warnings = [], []

    def run(kind, probe):
        try:
            probe(lambda scene: results.put((kind, 'scene', scene)))
        except Exception:
            results.put((kind, 'warning', f'{kind} 场景发现不完整。'))
        finally:
            results.put((kind, 'done', None))

    pending = set(probes)
    for kind, probe in probes.items():
        Thread(target=run, args=(kind, probe), daemon=True).start()
    deadline = monotonic() + timeout
    while pending:
        try:
            kind, event, data = results.get(timeout=max(0, deadline - monotonic()))
        except Empty:
            break
        if event == 'scene':
            scenes.append(data)
        elif event == 'warning':
            warnings.append(data)
        else:
            pending.remove(kind)
    warnings.extend(f'{kind} 场景发现超时。' for kind in sorted(pending))
    scenes.sort(key=lambda scene: (scene['kind'], scene['name'].casefold(), scene['id']))
    return {'scenes': scenes, **({'warnings': sorted(warnings)} if warnings else {})}


if __name__ == '__main__':
    import sys
    root = Path(__file__).resolve().parent
    sys.path[:0] = [str(root), str(root / 'max-mcp/vendor/runtime'), str(root / 'su-mcp')]

    def plugin(kind, action=None):
        try:
            if kind == 'max3d':
                from plugin_max import manage
            elif kind == 'blender':
                from plugin_blender import manage
            elif kind == 'autocad':
                from plugin_autocad import manage
            else:
                from plugin_su import manage
            return manage(action)
        except Exception:
            return dict(kind=kind, title=SOFTWARE[kind], state='error',
                        action='', detail='插件状态不可用', message='请检查客户端安装包是否完整。', error=True)

    if len(sys.argv) > 1:
        if len(sys.argv) == 3 and sys.argv[1] == '--launch' and sys.argv[2] in SOFTWARE:
            from scene_launch import launch_blank_scene
            print(json.dumps(launch_blank_scene(sys.argv[2]), ensure_ascii=False))
            raise SystemExit(0)
        if (len(sys.argv) != 4 or sys.argv[1] != '--plugin' or sys.argv[2] not in SOFTWARE
                or sys.argv[3] not in ('install', 'repair', 'update')):
            raise SystemExit('不支持的插件请求。')
        print(json.dumps(plugin(sys.argv[2], sys.argv[3]), ensure_ascii=False))
        raise SystemExit(0)

    def max_scenes(publish):
        from desktop_max_scene import discover_max
        discover_max(publish)

    def su_scenes(publish):
        from desktop_su_scene import discover_su
        discover_su(publish)

    def blender_scenes(publish):
        from desktop_blender_scene import discover_blender
        discover_blender(publish)

    def cad_scenes(publish):
        from desktop_autocad_scene import discover_autocad
        discover_autocad(publish)

    report = discover({'max3d': max_scenes, 'sketchup': su_scenes, 'blender': blender_scenes, 'autocad': cad_scenes})
    report['plugins'] = [plugin(kind) for kind in SOFTWARE]
    print(json.dumps(report, ensure_ascii=False, allow_nan=False))
