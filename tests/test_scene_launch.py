# SPDX-License-Identifier: Apache-2.0
"""No software is started: all launchers and installation queries are injected."""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

root = Path(__file__).resolve().parents[1] / 'src'
sys.path.insert(0, str(root))
import scene_launch as launch


class SceneLaunchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = self.enterContext(TemporaryDirectory())
        self.root = Path(self.tmp)
        self.profile = {name: str(self.root / name) for name in ('USERPROFILE', 'APPDATA', 'LOCALAPPDATA', 'ProgramFiles')}
        for path in self.profile.values():
            Path(path).mkdir()
        self.spawn = Mock(return_value=SimpleNamespace(pid=123))
        self.plugin = SimpleNamespace(manage=Mock(return_value={'state': 'installed'}), ENTRY='jg_super_agent_bridge.py')

    def file(self, relative):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'fixture')
        return path

    def run_launch(self, kind, **kwargs):
        return launch.launch_blank_scene(kind, profile=self.profile, plugin=self.plugin,
                                         registry=lambda _: [], popen=self.spawn, **kwargs)

    def test_real_environment_excludes_private_and_isolated_variables(self):
        env = launch.real_user_env(dict(self.profile, JG_COMPUTER_TOKEN='secret', JG_SCENE_TARGET='target',
                                       OPENCODE_CONFIG_CONTENT='secret', HOME='isolated', XDG_DATA_HOME='isolated',
                                       JIGUANG_OPENCODE_MODEL_SECRET='secret', PYTHONPATH='unsafe', PATH='real'))
        self.assertEqual(env['PATH'], 'real')
        self.assertEqual(env['APPDATA'], self.profile['APPDATA'])
        self.assertFalse(any(key.startswith(('JG_', 'OPENCODE_', 'JIGUANG_', 'XDG_', 'PYTHON')) for key in env))
        with self.assertRaises(ValueError):
            launch.real_user_env(dict(self.profile, USERPROFILE='relative'))

    def test_all_software_require_ready_plugin(self):
        for kind in launch.SOFTWARE:
            for state in ('unsupported', 'missing', 'repair', 'update', 'error'):
                with self.subTest(kind=kind, state=state):
                    self.plugin.manage.return_value = {'state': state}
                    self.assertEqual(self.run_launch(kind)['code'], 'PLUGIN_NOT_READY')
        self.spawn.assert_not_called()

    def test_su_copies_template_without_overwrite_and_preserves_profile(self):
        exe = self.file('SketchUp/SketchUp.exe')
        low = self.file('SketchUp/Resources/en-US/Templates/Temp01a - Simple.skp')
        high = self.file('SketchUp/Resources/zh-cn/Templates/Temp02a - Arch.skp')
        self.plugin.installations = lambda _: {2024: exe}
        first, second = self.run_launch('sketchup'), self.run_launch('sketchup')
        self.assertTrue(first['ok'])
        self.assertEqual(first['template'], str(high))
        self.assertNotEqual(first['path'], second['path'])
        self.assertEqual(Path(first['path']).read_bytes(), high.read_bytes())
        args, options = self.spawn.call_args
        self.assertEqual(args[0], [str(exe), second['path']])
        self.assertEqual(options['env']['APPDATA'], self.profile['APPDATA'])
        self.assertFalse(options['shell'])
        self.assertEqual(low.read_bytes(), b'fixture')

    def test_su_without_template_never_opens_welcome(self):
        exe = self.file('SketchUp/SketchUp.exe')
        self.plugin.installations = lambda _: {2024: exe}
        self.assertFalse(self.run_launch('sketchup')['ok'])
        self.spawn.assert_not_called()

    def test_plain_path_rejects_reparse(self):
        path = self.file('source.skp')
        original = Path.lstat
        def attributes(item, *args, **kwargs):
            if item == path:
                return SimpleNamespace(st_mode=0o100644, st_file_attributes=0x400)
            return original(item, *args, **kwargs)
        with patch.object(Path, 'lstat', attributes):
            with self.assertRaises(ValueError):
                launch.plain_path(path)

    def test_max_launches_latest_without_silent(self):
        exe = self.file('Max/3dsmax.exe')
        self.plugin.installations = lambda _: {2024: exe.parent}
        result = self.run_launch('max3d')
        self.assertTrue(result['ok'])
        self.assertEqual(self.spawn.call_args.args[0], [str(exe)])

    def test_blender_residual_user_scripts_do_not_prove_installation(self):
        self.file('APPDATA/Blender Foundation/Blender/4.5/scripts/startup/jg_super_agent_bridge.py')
        self.assertEqual(self.run_launch('blender')['code'], 'SOFTWARE_NOT_FOUND')
        exe = self.file('ProgramFiles/Blender Foundation/Blender 4.5/blender.exe')
        self.assertTrue(self.run_launch('blender')['ok'])
        self.assertEqual(self.spawn.call_args.args[0], [str(exe)])

    def test_autocad_running_is_never_retargeted(self):
        self.file('ProgramFiles/Autodesk/AutoCAD 2025/acad.exe')
        self.assertEqual(self.run_launch('autocad', running=lambda: {9})['code'], 'AUTOCAD_RUNNING')
        self.spawn.assert_not_called()
        self.assertTrue(self.run_launch('autocad', running=lambda: set())['ok'])
        self.assertEqual(self.spawn.call_args.args[0][-1], '/nologo')

    def test_registry_executable_is_used_not_assumed_standard_path(self):
        exe = self.file('custom/acad.exe')
        apps = launch.installed_executables('autocad', self.profile, self.plugin, registry=lambda _: [(2026, exe)])
        self.assertEqual(apps, [(2026, exe)])

    def test_failed_spawn_reports_error_without_retry(self):
        exe = self.file('Max/3dsmax.exe')
        self.plugin.installations = lambda _: {2024: exe.parent}
        self.spawn.side_effect = OSError('job rejected')
        self.assertEqual(self.run_launch('max3d')['code'], 'LAUNCH_FAILED')
        self.spawn.assert_called_once()


if __name__ == '__main__':
    unittest.main()
