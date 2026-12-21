# SPDX-License-Identifier: Apache-2.0
"""Inspect and explicitly manage the bundled SketchUp extension (2020-2026)."""
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory, mkdtemp

import plugin_install as installer


YEARS = range(2020, 2027)


class PluginConflict(ValueError):
    pass


def report(state, detail, action='', *, title='SketchUp 2024', message=None, error=False):
    result = dict(kind='sketchup', title=title, state=state, detail=detail, action=action)
    if message is not None:
        result['message'] = message
    if error:
        result['error'] = True
    return result


def installations(profile):
    found = {}
    default_exe = installer.executable()
    if default_exe.is_file() and installer.plain(default_exe):
        match = re.search(r'20\d{2}', default_exe.parent.name)
        year = int(match.group(0)) if match else 2024
        found[year] = default_exe
    program_files = profile.get('ProgramFiles')
    if program_files:
        base = Path(program_files) / 'SketchUp'
        for year in YEARS:
            if year in found:
                continue
            exe = base / f'SketchUp {year}' / 'SketchUp.exe'
            if exe.is_file() and installer.plain(exe):
                found[year] = exe
    return dict(sorted(found.items()))


def read_plugin(root):
    """Return only known extension file names, including incomplete layouts."""
    if not installer.plain(root) or (os.path.lexists(root) and not root.is_dir()):
        raise PluginConflict('SketchUp 插件目录异常，已保留原状。')
    entry, module = root / installer.ENTRY, root / installer.MODULE
    has_entry, has_module = os.path.lexists(entry), os.path.lexists(module)
    if has_module and (not installer.plain(module) or not module.is_dir()):
        raise PluginConflict('已有极光插件目录异常，已保留原状。')
    files = {}
    paths = [entry] if has_entry else []
    if has_module:
        paths.extend(module.iterdir())
    for path in paths:
        name = path.relative_to(root).as_posix()
        if name not in installer.FILES or not installer.plain(path) or not path.is_file():
            raise PluginConflict('已有极光插件含未知文件或链接，已保留原状。')
        if path.stat().st_nlink != 1:
            raise PluginConflict('已有极光插件含文件链接，已保留原状。')
        with path.open('rb') as stream:
            data = stream.read(1024 * 1024 + 1)
        if len(data) > 1024 * 1024:
            raise PluginConflict('已有极光插件含异常文件，已保留原状。')
        files[name] = data
    return files, has_module


def inspect_plugin(root, bundled):
    existing, has_module = read_plugin(root)
    version = f'v{installer.VERSION}'
    if existing == bundled:
        return report('installed', f'已安装插件 {version}', 'repair'), existing, has_module
    if not existing and not has_module:
        return report('missing', f'未安装 {version}', 'install'), existing, has_module
    if (installer.ENTRY in existing and has_module
            and installer.fingerprint(existing) in (installer.LEGACY, installer.PREVIOUS, *installer.V030)):
        return report('update', f'可更新至 {version}', 'update'), existing, has_module
    if existing and all(bundled.get(name) == data for name, data in existing.items()):
        return report('repair', f'文件缺失 {version}', 'repair'), existing, has_module
    raise PluginConflict('已有极光插件被修改或版本未知，已保留原状。')


def repair(root, existing, has_module, bundled):
    """Restore missing verified files while preserving all present files."""
    backup = Path(mkdtemp(prefix='JG-SU-repair-', dir=root.parent)) / 'backup'
    backup.mkdir()
    if has_module:
        (backup / installer.MODULE).mkdir()
    for name, data in existing.items():
        (backup / name).write_bytes(data)
    if read_plugin(backup) != (existing, has_module):
        raise OSError('backup verification')

    created = []
    created_module = False
    missing = sorted(bundled.keys() - existing.keys(), key=lambda name: (name == installer.ENTRY, name))
    try:
        with TemporaryDirectory(prefix='stage-', dir=backup.parent) as scratch:
            stage = Path(scratch)
            (stage / installer.MODULE).mkdir()
            for name in missing:
                (stage / name).write_bytes(bundled[name])
            if read_plugin(root) != (existing, has_module):
                raise PluginConflict('修复前插件文件已变化，未写入。')
            if installer.running():
                return report('repair', '请关闭 SketchUp 后修复', 'repair',
                              message='请保存并关闭所有 SketchUp 窗口，然后重试。', error=True)
            if not has_module:
                (root / installer.MODULE).mkdir()
                created_module = True
            for name in missing:
                source, destination = stage / name, root / name
                if not installer.plain(destination.parent) or os.path.lexists(destination):
                    raise PluginConflict('修复时文件已变化，已停止。')
                identity = source.stat()
                source.rename(destination)
                created.append((destination, identity, bundled[name]))
            if read_plugin(root)[0] != bundled:
                raise OSError('repair verification')
    except (OSError, PluginConflict) as exc:
        try:
            for path, identity, data in reversed(created):
                if os.path.lexists(path):
                    if not installer.plain(path) or not os.path.samestat(path.stat(), identity):
                        raise PluginConflict('已补写文件改变')
                    with path.open('rb') as file:
                        if file.read(len(data) + 1) != data:
                            raise PluginConflict('已补写文件改变')
                    path.unlink()
            if created_module:
                (root / installer.MODULE).rmdir()
        except (OSError, PluginConflict):
            return report('error', '修复回退未完成', message=f'请保留现场并核对备份：{backup}', error=True)
        if isinstance(exc, PluginConflict):
            return report('conflict', '文件已变化', message=f'{exc} 原文件备份：{backup}', error=True)
        return report('error', '修复失败，已回退', message=f'已回退本次修复。原文件备份：{backup}', error=True)
    return report('installed', f'已修复插件 v{installer.VERSION}', 'repair',
                  message=f'修复完成，请启动 SketchUp。原文件备份：{backup}')


def manage(action=None):
    title = 'SketchUp 2024'
    try:
        profile = installer.desktop_profile()
        apps = installations(profile)
        if not apps:
            return report('unsupported', '未找到标准 SketchUp 2020–2026', title=title,
                          message='请确认 SketchUp 2020–2026 已安装在标准位置。' if action else None,
                          error=bool(action))
        title = 'SketchUp ' + ' / '.join(map(str, apps))
        appdata = Path(profile['APPDATA'])
        if not appdata.is_absolute() or not appdata.is_dir() or not installer.plain(appdata):
            raise PluginConflict('SketchUp 用户插件目录异常，未写入。')
        try:
            bundled = installer.payload()
        except (OSError, ValueError):
            return report('error', '随包插件校验失败', title=title, message='请使用完整的极光安装包。', error=True)
        roots = [(year, appdata / f'SketchUp/SketchUp {year}/SketchUp/Plugins') for year in apps]
        if len(roots) == 1:
            _, root = roots[0]
            state, _, _ = inspect_plugin(root, bundled)
            state['title'] = title
            if action is None:
                return state
            with installer.install_lock(root):
                state, existing, has_module = inspect_plugin(root, bundled)
                state['title'] = title
                if not state['action'] or action != state['action']:
                    return dict(state, message='插件状态已变化，请刷新后重试。', error=True)
                if action in ('repair', 'update') and installer.running():
                    return dict(state, message='请保存并关闭所有 SketchUp 窗口，然后重试。', error=True)
                if action == 'repair' and existing != bundled:
                    res = repair(root, existing, has_module, bundled)
                    res['title'] = title
                    return res
                result = installer.publish(root, existing, bundled)
            version = f'v{installer.VERSION}'
            if result['state'] == 'restart_required':
                return report('restart', '请重启 SketchUp', title=title, message='安装完成，请保存工程后重启 SketchUp。')
            if result['state'] == 'installed':
                return report('installed', f'已安装插件 {version}', 'repair', title=title, message='安装完成，请启动 SketchUp。')
            if result['state'] == 'updated':
                backup = result['message'].partition('：')[2]
                if action == 'repair':
                    return report('installed', f'已修复插件 {version}', 'repair', title=title,
                                  message=f'修复完成，请启动 SketchUp。原文件备份：{backup}')
                return report('installed', f'已更新插件 {version}', 'repair', title=title,
                              message=f'更新完成，请启动 SketchUp。旧版备份：{backup}')
            if result['state'] == 'update_pending':
                return dict(state, message='请保存并关闭所有 SketchUp 窗口，然后重试。', error=True)
            if result['state'] == 'conflict':
                return report('conflict', '文件已变化', title=title, message=result['message'], error=True)
            return report('error', '插件操作失败', title=title, message=result['message'], error=True)

        inspected = [(year, root, *inspect_plugin(root, bundled)) for year, root in roots]
        states = [item[2] for item in inspected]
        version = f'v{installer.VERSION}'
        if all(s['state'] == 'installed' for s in states):
            summary = report('installed', f'已安装插件 {version}', 'repair', title=title)
        elif any(s['state'] == 'update' for s in states):
            summary = report('update', f'可更新至 {version}', 'update', title=title)
        elif any(s['state'] == 'repair' for s in states):
            summary = report('repair', f'文件缺失 {version}', 'repair', title=title)
        else:
            summary = report('missing', f'未安装 {version}', 'install', title=title)
        if action is None:
            return summary
        if action != summary['action']:
            return dict(summary, message='插件状态已变化，请刷新后重试。', error=True)
        if action in ('repair', 'update') and installer.running():
            return dict(summary, message='请保存并关闭所有 SketchUp 窗口，然后重试。', error=True)
        restart_needed = False
        for _, root, state, existing, has_module in inspected:
            if action == 'install' and state['state'] == 'installed':
                continue
            with installer.install_lock(root):
                cur_state, cur_existing, cur_has_module = inspect_plugin(root, bundled)
                if action == 'repair' and cur_existing != bundled:
                    res = repair(root, cur_existing, cur_has_module, bundled)
                    if res.get('error'):
                        res['title'] = title
                        return res
                    continue
                result = installer.publish(root, cur_existing, bundled)
                if result['state'] == 'restart_required':
                    restart_needed = True
                elif result['state'] not in ('installed', 'updated'):
                    return report(result['state'], '插件操作失败', title=title, message=result['message'], error=True)
        if restart_needed:
            return report('restart', '请重启 SketchUp', title=title, message='安装完成，请保存工程后重启 SketchUp。')
        verb = {'install': '安装', 'repair': '修复', 'update': '更新'}[action]
        return report('installed', f'已{verb}插件 {version}', 'repair', title=title, message=f'{verb}完成，请启动 SketchUp。')
    except PluginConflict as exc:
        return report('conflict', '已有插件或目录异常', title=title, message=str(exc), error=True)
    except TimeoutError:
        return report('waiting', '其他进程正在操作插件', title=title, message='请稍后刷新插件状态。', error=True)
    except PermissionError:
        return report('error', '插件目录无法访问', title=title, message='请检查插件目录权限，或关闭占用文件的程序。', error=True)
    except (OSError, RuntimeError, KeyError, ValueError):
        return report('error', '读取或操作插件失败', title=title, message='请检查 SketchUp 安装和当前 Windows 用户目录。', error=True)
