# SPDX-License-Identifier: Apache-2.0
"""Launch a new modeling process using the interactive Windows user profile."""
import importlib
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
from datetime import datetime
from secrets import token_hex


SOFTWARE = {'sketchup': 'plugin_su', 'max3d': 'plugin_max', 'blender': 'plugin_blender', 'autocad': 'plugin_autocad'}


def plain_path(path):
    path = Path(path)
    if not path.is_absolute():
        raise ValueError('路径必须为绝对路径。')
    for part in (path, *path.parents):
        if part.exists() or part.is_symlink():
            info = part.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
                raise ValueError('路径包含链接或重解析点，已拒绝。')
    return path


def real_user_env(profile=None):
    if profile is None:
        import win32api
        import win32security
        import win32profile
        token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32security.TOKEN_QUERY | win32security.TOKEN_DUPLICATE)
        try:
            profile = win32profile.CreateEnvironmentBlock(token, False)
        finally:
            token.Close()
    env = {key: value for key, value in profile.items()
           if not key.upper().startswith(('JG_', 'OPENCODE_', 'JIGUANG_OPENCODE_', 'XDG_', 'RUNE_', 'PYTHON'))
           and key.upper() != 'HOME'}
    upper = {key.upper(): value for key, value in env.items()}
    for key in ('USERPROFILE', 'APPDATA', 'LOCALAPPDATA'):
        if not upper.get(key) or not plain_path(upper[key]).is_dir():
            raise ValueError('无法确认真实 Windows 用户目录：' + key)
        env[key] = upper[key]
    return env


def registry_executables(kind):
    """Only enumerate installed application paths; never execute registry commands."""
    import winreg
    found = []
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        if kind == 'autocad':
            from plugin_autocad import YEARS
            for series, year in YEARS.items():
                try:
                    with winreg.OpenKey(hive, 'SOFTWARE\\Autodesk\\AutoCAD\\' + series, 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as root:
                        for index in range(min(winreg.QueryInfoKey(root)[0], 64)):
                            name = winreg.EnumKey(root, index)
                            if not name.startswith('ACAD-'):
                                continue
                            with winreg.OpenKey(root, name) as entry:
                                for prop in ('AcadLocation', 'InstallLocation'):
                                    try:
                                        found.append((year, Path(winreg.QueryValueEx(entry, prop)[0]) / 'acad.exe'))
                                    except OSError:
                                        pass
                except OSError:
                    pass
        else:
            for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
                for key in ('SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Uninstall',
                            'SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\App Paths\\blender.exe'):
                    try:
                        with winreg.OpenKey(hive, key, 0, winreg.KEY_READ | view) as root:
                            if key.endswith('blender.exe'):
                                found.append((None, Path(winreg.QueryValueEx(root, '')[0])))
                                continue
                            for index in range(min(winreg.QueryInfoKey(root)[0], 4096)):
                                try:
                                    with winreg.OpenKey(root, winreg.EnumKey(root, index)) as entry:
                                        name = winreg.QueryValueEx(entry, 'DisplayName')[0]
                                        if not str(name).startswith('Blender'):
                                            continue
                                        version = winreg.QueryValueEx(entry, 'DisplayVersion')[0]
                                        location = winreg.QueryValueEx(entry, 'InstallLocation')[0]
                                        found.append((version, Path(location) / 'blender.exe'))
                                except OSError:
                                    pass
                    except OSError:
                        pass
    return found


def installed_executables(kind, profile, plugin, registry=registry_executables):
    if kind == 'sketchup':
        return [(year, path) for year, path in plugin.installations(profile).items()]
    if kind == 'max3d':
        return [(year, path / '3dsmax.exe') for year, path in plugin.installations(profile).items()]
    program_files = next((value for key, value in profile.items() if key.upper() == 'PROGRAMFILES'), '')
    found = []
    if program_files:
        if kind == 'autocad':
            found.extend((year, Path(program_files) / f'Autodesk/AutoCAD {year}/acad.exe') for year in range(2020, 2027))
        else:
            root = Path(program_files) / 'Blender Foundation'
            if root.is_dir():
                found.extend((entry.name.removeprefix('Blender '), entry / 'blender.exe') for entry in root.iterdir())
    found.extend(registry(kind))
    result = []
    for version, path in found:
        path = plain_path(path)
        if not path.is_file() or path.stat().st_size == 0:
            continue
        if kind == 'blender':
            match = re.search(r'(\d+)\.(\d+)', str(version or path.parent.name))
            if not match:
                try:
                    import win32api
                    version_ms = win32api.GetFileVersionInfo(str(path), '\\')['FileVersionMS']
                    version = (version_ms >> 16, version_ms & 0xffff)
                    match = re.match(r'(\d+)\.(\d+)', f'{version[0]}.{version[1]}')
                except (OSError, ValueError, KeyError):
                    pass
            if not match:
                continue
            major, minor = map(int, match.groups())
            if not (major == 3 and minor == 6 or major in (4, 5)):
                continue
            bridge = Path(profile['APPDATA']) / f'Blender Foundation/Blender/{major}.{minor}/scripts/startup/{plugin.ENTRY}'
            if not plain_path(bridge).is_file():
                continue
            version = (major, minor)
        result.append((version, path))
    return result


def choose_template(executable):
    resources = plain_path(executable.parent / 'Resources')
    if not resources.is_dir():
        raise ValueError('未找到 SketchUp 毫米模板，不会打开欢迎页。')
    locales = sorted(resources.iterdir(), key=lambda path: ({'zh-cn': 0, 'en-us': 1}.get(path.name.casefold(), 2), path.name))
    for locale in locales:
        folder = plain_path(locale / 'Templates')
        if not folder.is_dir():
            continue
        candidates = []
        for path in folder.iterdir():
            if path.suffix.casefold() != '.skp':
                continue
            plain_path(path)
            if not path.is_file() or not path.stat().st_size:
                continue
            name = path.name.casefold()
            if name in ('temp02a - arch.skp', 'temp01a - simple.skp'):
                rank = 0 if name.startswith('temp02a') else 1
            elif any(term in name for term in ('millimeter', '毫米', 'mm')):
                rank = 2
            elif any(term in name for term in ('arch', 'simple')):
                rank = 3
            else:
                continue
            candidates.append((rank, name, path))
        if candidates:
            return min(candidates)[2]
    raise ValueError('未找到可用的 SketchUp 模板，请检查软件安装。')


def launch_blank_scene(kind, *, profile=None, plugin=None, registry=registry_executables,
                       running=None, popen=subprocess.Popen):
    if kind not in SOFTWARE:
        return dict(ok=False, code='BAD_SOFTWARE', message='不支持的软件。')
    try:
        env = real_user_env(profile)
        if plugin is None:
            plugin = importlib.import_module(SOFTWARE[kind])
        status = plugin.manage(None)
        if status.get('state') != 'installed':
            return dict(ok=False, code='PLUGIN_NOT_READY', message=(
                '未检测到支持的软件安装。' if status.get('state') in ('unsupported', 'not_found') else
                '插件未就绪，请在顶栏「选择软件场景」安装或修复插件。'), plugin=status)
        if kind == 'autocad':
            if running is None:
                from desktop_autocad_scene import running_autocad
                running = running_autocad
            if running():
                return dict(ok=False, code='AUTOCAD_RUNNING', message='已有 AutoCAD 运行，请在软件中新建空白图后由用户在顶栏「选择软件场景」选择目标，避免误绑原图纸。')
        apps = installed_executables(kind, env, plugin, registry)
        if not apps:
            return dict(ok=False, code='SOFTWARE_NOT_FOUND', message='未检测到已安装且桥接就绪的软件可执行文件。')
        exe = plain_path(max(apps, key=lambda item: item[0])[1])
        if not exe.is_file() or not exe.stat().st_size:
            raise ValueError('软件可执行文件不存在。')
        documents = plain_path(Path(env['USERPROFILE']) / 'Documents')
        documents.mkdir(exist_ok=True)
        args, created, template = [str(exe)], '', None
        if kind == 'sketchup':
            template = choose_template(exe)
            folder = plain_path(documents / 'JG-SketchUp-Scenes')
            folder.mkdir(exist_ok=True)
            destination = folder / ('JG_' + datetime.now().strftime('%Y%m%d_%H%M%S') + '_' + token_hex(4) + '.skp')
            with template.open('rb') as source, destination.open('xb') as output:
                shutil.copyfileobj(source, output)
            created = str(destination)
            args.append(created)
        elif kind == 'autocad':
            args.append('/nologo')
        child = popen(args, env=env, cwd=str(documents), shell=False, close_fds=True,
                      stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                      creationflags=0x00000008 | 0x00000200)
        return dict(ok=True, kind=kind, pid=child.pid, path=created, exe=str(exe),
                    **({'template': str(template)} if template else {}))
    except (OSError, ValueError, RuntimeError, KeyError) as exc:
        return dict(ok=False, code='LAUNCH_FAILED', message=str(exc))
