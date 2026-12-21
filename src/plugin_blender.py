# SPDX-License-Identifier: Apache-2.0
"""Manage the per-user Blender startup bridge through the desktop plugin control."""
from contextlib import contextmanager
from hashlib import sha256
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from uuid import uuid4

from desktop_blender_scene import blender_processes


BRIDGE = 'blender_jg_bridge.py'
ENTRY = 'jg_super_agent_bridge.py'
BANNER = b'# JG Super Agent Blender bridge sha256='


def blender_version(name):
    match = re.fullmatch(r'(?:Blender )?(\d+)\.(\d+)(?:\.\d+)?', name)
    if match:
        major, minor = map(int, match.groups())
        if (major == 3 and minor == 6) or major in (4, 5):
            return major, minor
    return None


def installations(profile):
    versions = set()
    installed = profile.get('ProgramFiles')
    if installed:
        root = Path(installed) / 'Blender Foundation'
        if root.is_dir():
            for entry in root.iterdir():
                version = blender_version(entry.name)
                if version and (entry / 'blender.exe').is_file():
                    versions.add(version)
    appdata = Path(profile['APPDATA'])
    if not appdata.is_absolute() or not appdata.is_dir() or appdata.resolve() != appdata:
        raise ValueError('Blender 用户插件目录异常。')
    user_root = appdata / 'Blender Foundation' / 'Blender'
    if user_root.is_dir():
        for entry in user_root.iterdir():
            version = blender_version(entry.name)
            if version and (entry / 'scripts').is_dir():
                versions.add(version)
    return {f'{major}.{minor}': user_root / f'{major}.{minor}' / 'scripts' / 'startup' / ENTRY
            for major, minor in sorted(versions)}


def owned_bridge(data):
    header, _, contents = data.partition(b'\n')
    return header == BANNER + sha256(contents).hexdigest().encode()


def read_existing(path):
    if path.resolve() != path or path.is_symlink():
        raise ValueError('发现已重定向的插件路径，未写入。')
    if not path.exists():
        return None
    if not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError('同名 Blender 插件文件异常。')
    with path.open('rb') as stream:
        data = stream.read(1_048_577)
    if len(data) > 1_048_576 or not owned_bridge(data):
        raise ValueError('同名 Blender 插件被修改或来源未知，已保留。')
    return data


@contextmanager
def install_lock():
    import win32event

    lock = win32event.CreateMutex(None, False, 'Local\\JG-Super-Agent-Blender-Plugin')
    try:
        status = win32event.WaitForSingleObject(lock, 3000)
        if status not in (win32event.WAIT_OBJECT_0, win32event.WAIT_ABANDONED):
            raise TimeoutError('另一客户端正在安装 Blender 插件。')
        try:
            yield
        finally:
            win32event.ReleaseMutex(lock)
    finally:
        lock.Close()


def publish_bridge(path, payload, before):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, suffix='.tmp', delete=False) as stream:
        stage = Path(stream.name)
        stream.write(payload)
    try:
        if read_existing(path) != before:
            raise ValueError('Blender 插件文件已变化，请刷新后重试。')
        if before is None:
            stage.rename(path)
        else:
            backup = path.with_name(f'{ENTRY}.{uuid4().hex}.bak')
            with backup.open('xb') as stream:
                stream.write(before)
            os.replace(stage, path)
    finally:
        stage.unlink(missing_ok=True)


def manage(action=None):
    from desktop_profile import desktop_profile

    title = 'Blender'

    def report(state, detail, action='', **extra):
        return dict(kind='blender', title=title, state=state, detail=detail, action=action, **extra)

    def inspect(apps, payload):
        files = {path: read_existing(path) for path in apps.values()}
        if all(data == payload for data in files.values()):
            return files, report('installed', '桥接器已安装', 'repair')
        if any(data is not None and data != payload for data in files.values()):
            return files, report('update', '有可用的桥接器更新', 'update')
        return files, report('missing', '部分版本尚未安装桥接器', 'install')

    try:
        apps = installations(desktop_profile())
        if not apps:
            return report('unsupported', '未找到 Blender 3.6、4.x 或 5.x 的标准安装或用户脚本目录。')
        title += ' ' + ' / '.join(apps)
        contents = Path(__file__).with_name(BRIDGE).read_bytes()
        payload = BANNER + sha256(contents).hexdigest().encode() + b'\n' + contents
        if action is None:
            return inspect(apps, payload)[1]
        with install_lock():
            files, current = inspect(apps, payload)
            if action != current['action']:
                return dict(current, error=True, message='插件状态已变化，请刷新后重试。')
            if blender_processes():
                return dict(current, error=True, message='请保存工程，关闭所有 Blender 窗口后重试。')
            for path, before in files.items():
                if before != payload or action == 'repair':
                    publish_bridge(path, payload, before)
        return report('restart', '插件已就绪，请启动 Blender。', message='启动后请在「选择软件场景」刷新。')
    except ValueError as exc:
        return report('conflict', '插件文件或路径异常', error=True, message=str(exc))
    except TimeoutError as exc:
        return report('waiting', '请稍后刷新', error=True, message=str(exc))
    except (OSError, RuntimeError, KeyError):
        return report('error', '读取或操作 Blender 插件失败', error=True, message='请检查客户端安装包和用户目录权限。')
