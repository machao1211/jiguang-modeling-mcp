# SPDX-License-Identifier: Apache-2.0
"""Manage the per-user 3ds Max application bundle. Never write to an Autodesk program directory."""
from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
from tempfile import mkdtemp
import winreg
from zipfile import ZipFile

import plugin_install as installer
import win32ts


VERSION = '1.7.6'
YEARS = range(2023, 2028)
WHEEL = '3dsmax_mcp-1.7.6-py3-none-any.whl'
DIGEST = '5760248a66f9da1fb18641f375196243e1fadbf477248c055c3001bbc3b079e3'
PACKAGE = 'Autodesk/ApplicationPlugins/3dsmax-mcp'
XML = 'PackageContents.xml'
SCRIPT = 'Contents/scripts/mcp_server.ms'
# Recognize the unmodified upstream 1.7.5 bundle only. Its script matches 1.7.6.
PREVIOUS = {
    XML: '989039a6ee7f691ebb1ee43b84ec00b18f4fa1902f1328a9c53b1cf49d4af74c',
    'Contents/bin/mcp_bridge_2023.gup': '68b29c323b62324cf738845232370e1a252ae22e21e4061363d25dc266c0fb60',
    'Contents/bin/mcp_bridge_2024.gup': 'de6e11016ae0efa7cd0ed832829c695cdbf516ce2346aa2689f494b3a5ff7eb6',
    'Contents/bin/mcp_bridge_2025.gup': '446e6aeaadf3b057bf5b5b8e4be9700498eef557ee9c1ee607bf42ff588601d1',
    'Contents/bin/mcp_bridge_2026.gup': '0c8bc98d287e7512e3df08cab304ea23288aec9f0d08b5824c6d948c55f88570',
    'Contents/bin/mcp_bridge_2027.gup': '2d5304d47b78fd79517155811d068bd7efdac1f52efeb7efcff4d7fffed891d7',
}


def payload():
    raw = Path(__file__).with_name(WHEEL).read_bytes()
    if sha256(raw).hexdigest() != DIGEST:
        raise ValueError('安装包校验失败')
    with ZipFile(BytesIO(raw)) as wheel:
        return {
            XML: wheel.read('maxmcp/bundle/PackageContents.xml.in').replace(b'__APP_VERSION__', VERSION.encode()),
            SCRIPT: wheel.read('maxmcp/maxscript/mcp_server.ms'),
            **{f'Contents/bin/mcp_bridge_{year}.gup': wheel.read(f'maxmcp/native/bin/mcp_bridge_{year}.gup')
               for year in YEARS},
        }


def installations(profile):
    found = {}
    for year in YEARS:
        paths = [Path(profile['ProgramFiles']) / 'Autodesk' / f'3ds Max {year}']
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, rf'SOFTWARE\Autodesk\3dsMax\{year - 1998}.0') as key:
                paths.append(Path(winreg.QueryValueEx(key, 'InstallDir')[0]))
        except FileNotFoundError:
            pass
        for path in paths:
            if path.is_absolute() and (path / '3dsmax.exe').is_file():
                found[year] = path
                break
    return found


def running():
    return any((name or '').casefold() == '3dsmax.exe'
               for _, _, name, _ in win32ts.WTSEnumerateProcesses(None, 1, 0))


class Conflict(ValueError):
    pass


def snapshot(root):
    if not installer.plain(root):
        raise Conflict('插件目录已重定向')
    if not os.path.lexists(root):
        return None
    if not root.is_dir():
        raise Conflict('插件目录异常')
    files = {}
    for folder, dirs, names in root.walk(on_error=raise_io_error):
        for entry in dirs + names:
            path = folder / entry
            name = path.relative_to(root).as_posix()
            if not installer.plain(path):
                raise Conflict('插件包含链接')
            if entry in dirs:
                if name not in ('Contents', 'Contents/bin', 'Contents/scripts'):
                    raise Conflict('插件包含其他目录')
                continue
            if name not in PREVIOUS and name != SCRIPT:
                raise Conflict('插件包含其他文件')
            if not path.is_file() or path.stat().st_nlink != 1 or path.stat().st_size > 4 * 1024 * 1024:
                raise Conflict('插件文件异常')
            files[name] = sha256(path.read_bytes()).hexdigest()
    return files


def raise_io_error(error):
    raise error


def classify(files, expected):
    if files is None:
        return 'missing', '未安装', 'install'
    if files == expected:
        return 'installed', '已安装 v' + VERSION, 'repair'
    if files == {**PREVIOUS, SCRIPT: expected[SCRIPT]}:
        return 'update', 'v1.7.5 可更新至 v' + VERSION, 'update'
    if files and files.items() < expected.items():
        return 'repair', '插件文件缺失', 'repair'
    raise Conflict('未知版本或本地修改，已保留')


def publish(root, before, bundle, expected):
    root.parent.mkdir(parents=True, exist_ok=True)
    if not installer.plain(root.parent):
        raise Conflict('插件目录已变化')
    # Keep staging and backups outside ApplicationPlugins so Max cannot load them.
    stage = Path(mkdtemp(prefix='JG-Max-', dir=root.parent.parent))
    fresh, backup = stage / 'new', stage / 'backup'
    moved = False
    try:
        for name, data in bundle.items():
            dest = fresh / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
        if snapshot(fresh) != expected or snapshot(root) != before:
            raise Conflict('安装期间文件已变化')
        if before is not None:
            if running():
                raise Conflict('请保存并退出全部 3ds Max 窗口')
            root.rename(backup)
            if snapshot(backup) != before:
                raise Conflict('备份核对失败')
        fresh.rename(root)
        moved = True
        if snapshot(root) != expected:
            raise Conflict('安装后校验失败')
    except (OSError, Conflict):
        try:
            if moved:
                root.rename(stage / 'unverified')
            if backup.exists():
                backup.rename(root)
        except OSError as exc:
            raise Conflict('恢复未完成，请保留并检查 ' + str(stage)) from exc
        raise
    if not backup.exists():
        stage.rmdir()


def manage(action=None):
    title = '3ds Max'
    try:
        profile = installer.desktop_profile()
        apps = installations(profile)
        if not apps:
            return dict(kind='max3d', title=title, state='unsupported', detail='未检测到 2023–2027 版', action='')
        title += ' ' + ' / '.join(map(str, apps))
        root = Path(profile['APPDATA']) / PACKAGE
        if not root.is_absolute() or not Path(profile['APPDATA']).is_dir():
            raise Conflict('用户插件目录异常')
        if os.path.lexists(Path(profile['ProgramData']) / PACKAGE) or any(
                os.path.lexists(path / item) for path in apps.values()
                for item in ('plugins/mcp_bridge.gup', 'scripts/mcp/mcp_server.ms')):
            raise Conflict('检测到其他安装位置，已保留')
        bundle = payload()
        expected = {name: sha256(data).hexdigest() for name, data in bundle.items()}
        files = snapshot(root)
        state, detail, button = classify(files, expected)
        row = dict(kind='max3d', title=title, state=state, detail=detail, action=button)
        if action is None:
            return row
        if action != button:
            return dict(row, message='插件状态已变化，请刷新后重试。', error=True)
        if files is not None and running():
            return dict(row, message='请先保存并退出所有 3ds Max 窗口，再重新操作。', error=True)
        with installer.install_lock(root):
            publish(root, files, bundle, expected)
        restart = running()
        message = '请保存工程后重启 3ds Max。' if restart else '请启动 3ds Max。'
        return dict(row, state='restart' if restart else 'waiting', action='', detail='已安装 v' + VERSION,
                    message={'install': '安装', 'repair': '修复', 'update': '更新'}[action] + '完成，' + message)
    except Conflict as exc:
        return dict(kind='max3d', title=title, state='conflict', detail='未改动已有插件', action='',
                    message=str(exc), error=True)
    except (OSError, ValueError, KeyError, TimeoutError):
        return dict(kind='max3d', title=title, state='error', detail='插件检查或安装失败', action='',
                    message='请检查插件包完整性和用户目录权限后刷新。', error=True)
