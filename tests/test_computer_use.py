# SPDX-License-Identifier: Apache-2.0
"""Synthetic images and fake Win32 calls only; never instantiate NativeDesktop."""
from io import BytesIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

root = Path(__file__).resolve().parents[1] / 'src'
sys.path.insert(0, str(root))
from PIL import Image
import computer_win32 as cu
import computer_use_mcp as mcp


class FakeDesktop:
    def __init__(self):
        self.info = {pid: dict(pid=pid, name=name, path='C:/Apps/'+name, created=pid, elevated=False)
                     for pid, name in ((1, 'node.exe'), (2, 'jg-engine.exe'), (3, 'jg-desktop.exe'),
                                       (4, 'msedgewebview2.exe'), (5, 'sketchup.exe'), (6, 'notepad.exe'), (7, 'helper.exe'))}
        self.parents = {1: 100, 2: 1, 3: 1, 4: 3, 5: 1, 6: 100, 7: 100}
        self.rows = {10: self.row(10, 3, (20, 20, 40, 40)), 20: self.row(20, 6, (-100, 0, 20, 100)),
                     30: self.row(30, 5, (40, 0, 100, 100)), 40: self.row(40, 7, (50, 50, 60, 60), owner=10)}
        self.fg, self.target, self.interrupt = 20, 20, False
        self.events = []
        self.capture = None
        self.screen_rect = None

    @staticmethod
    def row(hwnd, pid, rect, **kwargs):
        return dict(hwnd=hwnd, pid=pid, rect=rect, title='Fixture', class_name=kwargs.get('class_name', 'Main'),
                    dpi=96, owner=kwargs.get('owner', 0), root=kwargs.get('root', hwnd), visible=True,
                    minimized=False, enabled=True, control_id=hwnd, password=False)

    def process(self, pid): return self.info.get(pid)
    def parent_pids(self): return self.parents
    def window(self, hwnd):
        if hwnd not in self.rows: raise cu.ControlError('WINDOW_GONE', 'gone')
        return dict(self.rows[hwnd])
    def windows(self): return [dict(cloaked=False, **row) for row in self.rows.values()]
    def children(self, hwnd): return [row for row in self.rows.values() if row['root'] == hwnd and row['hwnd'] != hwnd]
    def foreground(self): return self.fg
    def hit(self, x, y): return self.target
    def escape(self): return self.interrupt
    def focus(self, hwnd): self.fg = self.window(hwnd)['root']
    def bounds(self): return (-100, 0, 100, 100)
    def monitors(self): return [self.bounds()]
    def screen(self, rect):
        self.screen_rect = tuple(rect)
        return Image.new('RGB', (rect[2]-rect[0], rect[3]-rect[1]), 'white')
    def capture_window(self, hwnd): return self.capture
    def send(self, **event): self.events.append(event)


class ComputerUseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = self.enterContext(TemporaryDirectory())
        self.backend = FakeDesktop()
        self.now = 1000
        self.state = dict(guiReady=True, protectedPids=dict(hostPid=1, enginePid=2, guiPid=3),
                          scene=dict(sceneOnline=False, scenePid=None, allowDelete=False, knownModelingPids=[5]))
        self.control = cu.DesktopControl(self.backend, self.tmp, lambda: self.state, clock=lambda: self.now)

    def error(self, code, fn, *args, **kwargs):
        with self.assertRaises(cu.ControlError) as caught:
            fn(*args, **kwargs)
        self.assertEqual(caught.exception.code, code)

    def test_precise_host_helpers_and_owned_windows_but_not_launched_software(self):
        snapshot = self.control.snapshot()
        self.assertEqual(snapshot[1], {1, 2, 3, 4})
        self.assertTrue(self.control.protected(10, snapshot))
        self.assertTrue(self.control.protected(40, snapshot))
        self.assertFalse(self.control.protected(20, snapshot))
        self.assertFalse(self.control.protected(30, snapshot))

    def test_missing_gui_and_unreachable_state_fail_closed(self):
        self.state['guiReady'] = False
        self.error('CONTROL_UNAVAILABLE', self.control.click, 0, 10)
        self.control.state = lambda: (_ for _ in ()).throw(OSError())
        self.error('CONTROL_UNAVAILABLE', self.control.type_text, 'text')
        self.assertEqual(self.backend.events, [])

    def test_unknown_elevated_and_reused_host_processes_rejected(self):
        self.backend.info[6]['elevated'] = True
        self.error('PROTECTED_WINDOW', self.control.click, 0, 10)
        self.backend.info[6]['elevated'] = False
        self.control.snapshot()
        self.backend.info[1]['created'] += 1
        self.error('CONTROL_UNAVAILABLE', self.control.click, 0, 10)

    def test_foreground_and_hit_and_explicit_target_all_checked(self):
        self.backend.target = 10
        self.error('PROTECTED_WINDOW', self.control.click, 0, 10)
        self.backend.target, self.backend.fg = 20, 10
        self.control.click(0, 10)
        self.backend.fg = 20
        self.error('TARGET_MISMATCH', self.control.click, 0, 10, hwnd=30)

    def test_jg_foreground_allows_explicit_other_target_but_never_blind_input(self):
        self.backend.fg = 10
        self.backend.target = 20
        self.control.click(0, 10, hwnd=20)
        self.control.focus(20)
        self.assertEqual(self.backend.fg, 20)
        self.backend.fg = 10
        self.control.type_text('hello', hwnd=20)
        self.backend.fg = 10
        self.control.hotkey(['ctrl', 'a'], hwnd=20)
        self.assertTrue(self.backend.events)
        self.backend.fg = 10
        self.error('PROTECTED_WINDOW', self.control.type_text, 'blind')
        self.error('PROTECTED_WINDOW', self.control.hotkey, ['a'])

    def test_security_elevated_or_unqueryable_foreground_still_blocks_explicit_target(self):
        self.backend.info[8] = dict(pid=8, name='consent.exe', path='C:/Windows/consent.exe', created=8, elevated=False)
        self.backend.rows[80] = self.backend.row(80, 8, (0, 0, 20, 20))
        self.backend.fg = 80
        self.error('PROTECTED_WINDOW', self.control.click, 0, 10, hwnd=20)
        self.backend.fg = 20
        self.backend.info[6]['elevated'] = True
        self.error('PROTECTED_WINDOW', self.control.click, 0, 10, hwnd=20)
        self.backend.info[6]['elevated'] = False
        self.backend.info.pop(6, None)
        self.error('PROTECTED_WINDOW', self.control.click, 0, 10, hwnd=20)

    def test_maximized_window_capture_clips_printwindow_and_screen_fallback(self):
        self.backend.bounds = lambda: (0, 0, 3840, 1080)
        self.backend.rows[60] = self.backend.row(60, 6, (-8, -8, 1928, 1048))
        full = Image.new('RGB', (1936, 1056), 'blue')
        for y in range(990, 1020):
            for x in range(990, 1020):
                full.putpixel((x+8, y+8), (255, 0, 0))
        self.backend.capture = full
        metadata, png = self.control.screenshot(hwnd=60, max_width=1600)
        self.assertLessEqual(metadata['result']['width'], 1600)
        image = Image.open(BytesIO(png))
        scale_x = 1928 / image.width
        red = (round(1000/scale_x), round(1000/(1048/image.height)))
        self.assertEqual(image.getpixel(red), (255, 0, 0))
        identifier = metadata['result']['screenshot_id']
        self.assertEqual(self.control.point(0, 0, identifier), (0, 0))
        self.assertEqual(self.control.point(image.width-1, image.height-1, identifier), (1926, 1046))
        self.now += 1
        self.backend.capture = None
        fallback, _ = self.control.screenshot(hwnd=60, max_width=1600)
        self.assertEqual(self.backend.screen_rect, (0, 0, 1928, 1048))
        self.assertEqual(self.control.point(0, 0, fallback['result']['screenshot_id']), (0, 0))

    def test_window_listing_skips_cloaked_and_tiny_untitled_helpers_before_limit(self):
        junk = [dict(self.backend.row(100+i, 6, (0, 0, 1, 1)), title='', cloaked=False) for i in range(70)]
        hidden = [dict(self.backend.row(200+i, 6, (0, 0, 800, 600)), title='Hidden', cloaked=True) for i in range(20)]
        valid = [self.backend.row(300+i, 6, (10, 10, 400, 300)) for i in range(82)]
        self.backend.rows.update({row['hwnd']: row for row in junk + hidden + valid})
        self.backend.windows = lambda: junk + hidden + [dict(cloaked=False, **row) for row in valid]
        listed = self.control.list_windows()['result']
        self.assertEqual(len(listed), 80)
        ids = [row['hwnd'] for row in listed]
        self.assertIn(379, ids)
        self.assertNotIn(100, ids)
        self.assertNotIn(200, ids)

    def test_all_screenshot_sources_redact_before_encoding(self):
        for kwargs in ({}, {'monitor': 0}, {'region': dict(left=0, top=0, width=80, height=80)}, {'hwnd': 20}):
            with self.subTest(source=kwargs):
                self.now += 1
                metadata, data = self.control.screenshot(**kwargs)
                image = Image.open(BytesIO(data))
                self.assertNotIn('data', metadata['result'])
                if not kwargs.get('hwnd'):
                    origin = -100 if 'region' not in kwargs else 0
                    self.assertEqual(image.getpixel((25-origin, 25)), (32, 32, 32))
                    self.assertEqual(image.getpixel((1-origin, 1)), (255, 255, 255))
        self.now += 1
        self.error('PROTECTED_WINDOW', self.control.screenshot, hwnd=10)

    def test_screenshot_enumeration_failure_saves_nothing(self):
        with patch.object(self.backend, 'windows', side_effect=OSError('enumeration')):
            with self.assertRaises(OSError): self.control.screenshot()
        self.assertEqual(list(Path(self.tmp).iterdir()), [])

    def test_screenshot_content_is_multimodal_not_base64_json(self):
        with patch.object(mcp, '_control', self.control):
            result = mcp.desktop_screenshot()
        self.assertEqual([item.type for item in result], ['text', 'image'])
        self.assertEqual(result[1].mimeType, 'image/png')
        self.assertNotIn(result[1].data, result[0].text)

    def test_coordinate_normalization_negative_monitors(self):
        self.assertEqual(cu.normalize_point(-100, 0, (-100, 0, 100, 100)), (0, 0))
        self.assertEqual(cu.normalize_point(99, 99, (-100, 0, 100, 100)), (65535, 65535))
        self.error('BAD_COORDINATE', cu.normalize_point, 100, 10, (-100, 0, 100, 100))

    def test_screenshot_coordinate_mapping_expiry_move_and_dpi(self):
        metadata, _ = self.control.screenshot(hwnd=20)
        identifier = metadata['result']['screenshot_id']
        self.assertEqual(self.control.point(0, 0, identifier), (-100, 0))
        self.backend.rows[20]['dpi'] = 144
        self.error('STALE_SCREENSHOT', self.control.point, 0, 0, identifier)
        self.backend.rows[20]['dpi'] = 96
        self.backend.rows[20]['rect'] = (-99, 0, 21, 100)
        self.error('STALE_SCREENSHOT', self.control.point, 0, 0, identifier)
        self.now += 121
        self.error('STALE_SCREENSHOT', self.control.point, 0, 0, identifier)

    def test_lru_only_deletes_owned_png(self):
        keep = Path(self.tmp) / 'user.png'
        keep.write_bytes(b'user')
        for _ in range(32):
            self.now += 1
            self.control.screenshot()
        self.assertEqual(len(list(Path(self.tmp).glob('jg-cu-*.png'))), 30)
        self.assertEqual(keep.read_bytes(), b'user')

    def test_screenshot_area_and_byte_limits(self):
        self.backend.bounds = lambda: (-2000, 0, 2000, 4000)
        self.backend.windows = lambda: []
        metadata, data = self.control.screenshot(max_width=1600)
        image = Image.open(BytesIO(data))
        self.assertLessEqual(image.width*image.height, 2073600)
        self.assertLessEqual(len(data), 2097152)

    def test_window_titles_and_password_controls_are_redacted(self):
        listed = self.control.list_windows()['result']
        self.assertEqual(next(row for row in listed if row['hwnd'] == 10)['title'], '[受保护窗口]')
        self.error('PROTECTED_WINDOW', self.control.inspect, 10)
        self.backend.rows[21] = self.backend.row(21, 6, (0, 0, 10, 10), root=20, class_name='Edit')
        self.backend.rows[21].update(password=True, title='secret')
        self.assertEqual(self.control.inspect(20)['result'][0]['text'], '')

    def test_modeling_main_window_edits_denied_until_current_binding_allows(self):
        self.backend.fg = self.backend.target = 30
        for fn, args in ((self.control.click, (50, 10)), (self.control.drag, (50, 10, 60, 10)),
                         (self.control.type_text, ('erase',)), (self.control.hotkey, (['delete'],))):
            with self.subTest(action=fn.__name__): self.error('MODELING_GUARD', fn, *args)
        self.assertEqual(self.backend.events, [])
        self.state['scene'].update(sceneOnline=True, scenePid=5, allowDelete=True)
        self.control.click(50, 10)
        self.control.type_text('中文😀')
        self.assertTrue(self.backend.events)

    def test_verified_safe_modal_button_and_escape_only(self):
        self.backend.rows[31] = self.backend.row(31, 5, (40, 0, 90, 90), owner=30, class_name='#32770')
        self.backend.rows[31]['root'] = 31
        self.backend.rows[31]['title'] = 'Notice'
        self.backend.rows[32] = self.backend.row(32, 5, (50, 20, 70, 40), root=31, class_name='Button')
        self.backend.rows[32]['owner'] = 31
        self.backend.rows[32]['title'] = '&OK'
        self.backend.fg, self.backend.target = 32, 32
        self.control.click(55, 25)
        self.control.hotkey(['esc'])
        self.error('MODELING_GUARD', self.control.click, 55, 25, button='right')
        self.error('MODELING_GUARD', self.control.click, 55, 25, clicks=2)
        self.error('MODELING_GUARD', self.control.hotkey, ['enter'])
        self.backend.rows[31]['title'] = 'Confirm Delete'
        self.error('MODELING_GUARD', self.control.click, 55, 25)

    def test_dangerous_hotkeys_aliases_and_escape_interrupt(self):
        for keys in (['ctrl', 'alt', 'del'], ['win', 'r'], ['win', 'l'], ['win', 'x'], ['ctrl', 'shift', 'esc']):
            self.error('UNSAFE_HOTKEY', self.control.hotkey, keys)
        self.backend.interrupt = True
        self.error('USER_INTERRUPTED', self.control.click, 0, 10)
        self.assertEqual(self.backend.events, [])

    def test_keyboard_release_after_partial_send_and_control_character_rejection(self):
        original = self.backend.send
        def send(**event):
            original(**event)
            if not event.get('up'): raise cu.ControlError('INPUT_FAILED', 'partial')
        with patch.object(self.backend, 'send', side_effect=send):
            self.error('INPUT_FAILED', self.control.hotkey, ['ctrl', 'a'])
        self.assertEqual(self.backend.events[-1], dict(vk=17, up=True))
        self.error('BAD_PARAMETER', self.control.type_text, 'hello\x00')

    def test_drag_checks_entire_trajectory_before_press(self):
        self.backend.hit = lambda x, y: 10 if x == 0 else 20
        self.error('PROTECTED_WINDOW', self.control.drag, -50, 10, 50, 10, duration_ms=200)
        self.assertEqual(self.backend.events, [])

    def test_helper_owned_by_modeling_window_cannot_bypass_edit_guard(self):
        self.backend.rows[50] = self.backend.row(50, 7, (40, 0, 90, 90), owner=30)
        self.backend.fg = self.backend.target = 50
        self.error('MODELING_GUARD', self.control.type_text, 'erase')
        self.error('MODELING_GUARD', self.control.click, 50, 10)

    def test_user_foreground_change_stops_text_and_releases_key(self):
        self.backend.target = 20
        original = self.backend.send
        def changed(**event):
            original(**event)
            if event.get('unit') and not event.get('up'):
                self.backend.fg = 30
        with patch.object(self.backend, 'send', side_effect=changed):
            self.error('FOCUS_CHANGED', self.control.type_text, 'ab')
        self.assertTrue(self.backend.events[-1]['up'])


if __name__ == '__main__':
    unittest.main()
