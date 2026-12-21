# SPDX-License-Identifier: Apache-2.0
"""Inspect, install and update the shipped AutoCAD application bundle."""
from contextlib import contextmanager
from pathlib import Path
import os
import stat
from tempfile import TemporaryDirectory
from uuid import uuid4
import winreg

import msvcrt

from desktop_autocad_scene import desktop_profile, running_autocad


BUNDLE = 'JiguangCAD.bundle'
YEARS = {
    'R24.0': 2021, 'R24.1': 2022, 'R24.2': 2023, 'R24.3': 2024,
    'R25.0': 2025, 'R25.1': 2026, 'R23.1': 2020,
}
FILES = frozenset({
    'PackageContents.xml',
    *(f'Contents/{release}/JiguangCadBridge.dll' for release in ('r23.1', 'r24', 'r25.0', 'r25.1')),
})
DIRECTORIES = frozenset({'Contents', 'Contents/r23.1', 'Contents/r24', 'Contents/r25.0', 'Contents/r25.1'})


class PluginConflict(ValueError):
    pass


def installations(profile):
    found = set()
    program_files = profile.get('ProgramFiles')
    if program_files:
        for year in YEARS.values():
            path = Path(program_files) / f'Autodesk/AutoCAD {year}/acad.exe'
            if path.is_file():
                found.add(year)
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for series, year in YEARS.items():
            if year in found:
                continue
            try:
                with winreg.OpenKey(hive, rf'SOFTWARE\Autodesk\AutoCAD\{series}', 0,
                                    winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as versions:
                    count = winreg.QueryInfoKey(versions)[0]
                    for index in range(min(count, 64)):
                        key = winreg.EnumKey(versions, index)
                        if not key.startswith('ACAD-'):
                            continue
                        with winreg.OpenKey(versions, key) as config:
                            for prop in ('AcadLocation', 'InstallLocation'):
                                try:
                                    value = winreg.QueryValueEx(config, prop)[0]
                                    if isinstance(value, str) and (Path(value) / 'acad.exe').is_file():
                                        found.add(year)
                                        break
                                except OSError:
                                    continue
            except OSError:
                continue
    return sorted(found)


def _plain(path, directory):
    info = path.lstat()
    expected = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)
    return expected and not info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT


def bundle_files(root):
    if not os.path.lexists(root):
        return {}
    if not _plain(root, True):
        raise PluginConflict('AutoCAD 插件目录类型异常，已保留原状。')
    output = {}
    queue = [root]
    while queue:
        folder = queue.pop()
        for path in folder.iterdir():
            name = path.relative_to(root).as_posix()
            if name in DIRECTORIES and _plain(path, True):
                queue.append(path)
            elif name in FILES and _plain(path, False) and path.stat().st_nlink == 1:
                with path.open('rb') as stream:
                    data = stream.read(1024 * 1024 + 1)
                if len(data) > 1024 * 1024:
                    raise PluginConflict('AutoCAD 插件文件大小异常。')
                output[name] = data
            else:
                raise PluginConflict('AutoCAD 插件目录有未知文件或链接，已保留原状。')
    return output


def inspect_bundle(root, payload):
    existing = bundle_files(root)
    if existing == payload:
        return 'installed', 'repair', existing
    if not os.path.lexists(root):
        return 'missing', 'install', existing
    if not existing or all(payload.get(path) == data for path, data in existing.items()):
        return 'repair', 'repair', existing
    raise PluginConflict('已有 AutoCAD 插件内容与发行版不同，已保留原状。')


@contextmanager
def _install_lock(root):
    lock = root / '.jg-autocad-install.lock'
    if os.path.lexists(lock) and not _plain(lock, False):
        raise PluginConflict('AutoCAD 插件锁文件异常。')
    with lock.open('a+b') as stream:
        stream.seek(0)
        try:
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise TimeoutError('AutoCAD 插件正在维护。') from exc
        try:
            yield
        finally:
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)


def _publish(target, payload, existing, appdata):
    root = target.parent
    with TemporaryDirectory(prefix='.jg-autocad-stage-', dir=root) as scratch:
        stage = Path(scratch) / 'extension'
        stage.mkdir()
        for name, data in payload.items():
            destination = stage / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(data)
        if bundle_files(stage) != payload or bundle_files(target) != existing:
            raise PluginConflict('插件文件在写入前发生变化，已停止。')
        backup = None
        if os.path.lexists(target):
            backups = appdata / 'JiguangCAD-backups'
            if os.path.lexists(backups) and not _plain(backups, True):
                raise PluginConflict('AutoCAD 插件备份目录异常。')
            backups.mkdir(exist_ok=True)
            backup = backups / uuid4().hex
            target.rename(backup)
        try:
            stage.rename(target)
        except OSError:
            if backup is not None and not os.path.lexists(target):
                backup.rename(target)
            raise
    return backup


def manage(action=None):
    title = 'AutoCAD'
    def report(state, detail, button='', message=None, error=False):
        result = dict(kind='autocad', title=title, state=state, detail=detail, action=button)
        if message:
            result['message'] = message
        if error:
            result['error'] = True
        return result

    try:
        profile = desktop_profile()
        years = installations(profile)
        if not years:
            return report('unsupported', '未找到 AutoCAD 2020–2026', error=bool(action))
        title = 'AutoCAD ' + ' / '.join(map(str, years))
        source = Path(__file__).resolve().with_name(BUNDLE)
        payload = bundle_files(source)
        if payload.keys() != FILES or any(not data.startswith(b'MZ') for name, data in payload.items() if name.endswith('.dll')):
            return report('error', '随包 AutoCAD 插件不完整', message='请检查桌面安装包。', error=True)
        appdata = Path(profile['APPDATA'])
        if not appdata.is_absolute() or not _plain(appdata, True):
            raise PluginConflict('AutoCAD 用户插件路径异常。')
        parent = appdata / 'Autodesk'
        root = parent / 'ApplicationPlugins'
        for path in (parent, root):
            if os.path.lexists(path) and not _plain(path, True):
                raise PluginConflict('AutoCAD 用户插件目录异常。')
        target = root / BUNDLE
        state, expected, existing = inspect_bundle(target, payload)
        details = {'installed': '已安装连接器 v1.0.0', 'missing': '未安装连接器', 'repair': '连接器文件缺失'}
        if not action:
            return report(state, details[state], expected)
        if action != expected:
            return report(state, details[state], expected, '插件状态已变化，请刷新后重试。', True)
        root.mkdir(parents=True, exist_ok=True)
        with _install_lock(root):
            if running_autocad():
                return report(state, details[state], expected, '请保存图纸并关闭 AutoCAD 后再安装或修复。', True)
            if inspect_bundle(target, payload) != (state, expected, existing):
                return report(state, details[state], expected, '插件状态已变化，请刷新后重试。', True)
            backup = _publish(target, payload, existing, parent)
        message = '请启动 AutoCAD，再在极光中选择当前图纸。'
        if backup is not None:
            message += f' 原连接器文件已备份到 {backup}'
        return report('installed', details['installed'], 'repair', message)
    except PluginConflict as exc:
        return report('conflict', '无法安全更新 AutoCAD 连接器', message=str(exc), error=True)
    except (OSError, RuntimeError, KeyError, ValueError) as exc:
        return report('error', 'AutoCAD 连接器操作失败', message=str(exc), error=True)
