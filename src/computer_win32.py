# SPDX-License-Identifier: Apache-2.0
"""Win32 desktop driver and fail-closed policy, independently testable without a desktop."""
from base64 import b64encode
import ctypes
from ctypes import wintypes
from http.client import HTTPConnection, HTTPException
from io import BytesIO
import json
import math
import os
from pathlib import Path
import re
from secrets import token_hex
import subprocess
import sys
from threading import RLock
from time import monotonic, sleep
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
from PIL import Image, ImageDraw, ImageGrab
from scene_launch import plain_path


HOSTS = {'jg-desktop.exe', 'jg super agent.exe', 'jg super agent demo.exe', 'jg-engine.exe'}
SECURITY = {'consent.exe', 'credentialuibroker.exe', 'lockapp.exe', 'logonui.exe', 'securityhealthsystray.exe', 'taskmgr.exe'}
HELPERS = HOSTS | {'msedgewebview2.exe', 'jg-browse.exe'}
MODELING = {'sketchup.exe', '3dsmax.exe', 'blender.exe', 'acad.exe'}
SAFE_BUTTONS = {'确定', 'ok', '继续', 'continue', '关闭', 'close', '取消', 'cancel', '跳过', 'skip',
                '稍后', 'later', '知道了', 'got it', '同意', 'accept', '下一步', 'next'}
UNSAFE_DIALOG = re.compile(r'delet|remov|eras|purge|overwrit|replac|discard|save|reset|pay|login|sign in|password|删除|移除|清空|覆盖|替换|保存|重置|支付|登录|密码', re.I)
KEYS = {'ctrl': 0x11, 'alt': 0x12, 'shift': 0x10, 'win': 0x5b, 'enter': 13, 'esc': 27,
        'tab': 9, 'space': 32, 'backspace': 8, 'delete': 46, 'left': 37, 'up': 38, 'right': 39,
        'down': 40, 'home': 36, 'end': 35, 'pageup': 33, 'pagedown': 34, 'insert': 45}
KEYS.update({chr(value).lower(): value for value in range(65, 91)})
KEYS.update({str(value): 48 + value for value in range(10)})
KEYS.update({f'f{value}': 111 + value for value in range(1, 25)})


class ControlError(ValueError):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


def control_request(path, body=None, *, control_file=None, timeout=4):
    filename = control_file or os.environ.get('JG_COMPUTER_CONTROL_FILE', '')
    try:
        file = plain_path(filename)
        with file.open('rb') as source:
            raw = source.read(4097)
        if len(raw) > 4096:
            raise ValueError()
        record = json.loads(raw)
        url = urlsplit(record['url'])
        if url.scheme != 'http' or url.hostname != '127.0.0.1' or not url.port or url.path or url.query or url.fragment or url.username:
            raise ValueError()
        if not re.fullmatch(r'[A-Za-z0-9_-]{43}', record['token']):
            raise ValueError()
        connection = HTTPConnection('127.0.0.1', url.port, timeout=timeout)
        try:
            connection.request('GET' if body is None else 'POST', path,
                               body=None if body is None else json.dumps(body).encode(),
                               headers={'Authorization': 'Bearer ' + record['token'], 'Content-Type': 'application/json'})
            response = connection.getresponse()
            data = response.read(65537)
            if len(data) > 65536 or response.status != 200:
                raise ValueError()
            return json.loads(data)
        finally:
            connection.close()
    except (OSError, ValueError, KeyError, TypeError, HTTPException, RecursionError) as exc:
        raise ControlError('CONTROL_UNAVAILABLE', '无法确认助手控制状态，已拒绝操作。') from exc


def normalize_point(x, y, bounds):
    left, top, right, bottom = bounds
    if type(x) is not int or type(y) is not int or not left <= x < right or not top <= y < bottom:
        raise ControlError('BAD_COORDINATE', '坐标超出虚拟桌面。')
    return round((x - left) * 65535 / max(1, right - left - 1)), round((y - top) * 65535 / max(1, bottom - top - 1))


class NativeDesktop:
    def __init__(self):
        import win32api
        import win32gui
        import win32process
        import win32security
        self.api, self.gui, self.processes, self.security = win32api, win32gui, win32process, win32security
        self.user = ctypes.WinDLL('user32', use_last_error=True)
        self.user.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
        self.user.GetAncestor.restype = wintypes.HWND
        self.user.GetForegroundWindow.restype = wintypes.HWND
        self.user.WindowFromPoint.argtypes = (wintypes.POINT,)
        self.user.WindowFromPoint.restype = wintypes.HWND
        self.user.GetDpiForWindow.argtypes = (wintypes.HWND,)
        self.user.GetDpiForWindow.restype = wintypes.UINT
        self.user.GetAsyncKeyState.argtypes = (ctypes.c_int,)
        self.user.GetAsyncKeyState.restype = ctypes.c_short
        self.user.SetProcessDpiAwarenessContext.argtypes = (ctypes.c_void_p,)
        self.user.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
        if not self.user.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            # An embedding host may have set awareness already. Verify rather than
            # silently accepting virtualized coordinates.
            self.user.GetThreadDpiAwarenessContext.restype = ctypes.c_void_p
            self.user.GetAwarenessFromDpiAwarenessContext.argtypes = (ctypes.c_void_p,)
            if self.user.GetAwarenessFromDpiAwarenessContext(self.user.GetThreadDpiAwarenessContext()) != 2:
                if ctypes.WinDLL('shcore').SetProcessDpiAwareness(2) != 0:
                    raise ControlError('DPI_UNAVAILABLE', '无法设置物理像素 DPI 感知。')

    def process(self, pid):
        try:
            handle = self.api.OpenProcess(0x1000, False, pid)
            try:
                kernel = ctypes.WinDLL('kernel32', use_last_error=True)
                kernel.QueryFullProcessImageNameW.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD))
                kernel.GetProcessTimes.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.FILETIME), ctypes.POINTER(wintypes.FILETIME), ctypes.POINTER(wintypes.FILETIME), ctypes.POINTER(wintypes.FILETIME))
                buffer, length = ctypes.create_unicode_buffer(32768), wintypes.DWORD(32768)
                times = [wintypes.FILETIME() for _ in range(4)]
                if not kernel.QueryFullProcessImageNameW(int(handle), 0, buffer, ctypes.byref(length)) or not kernel.GetProcessTimes(int(handle), *(ctypes.byref(value) for value in times)):
                    return None
                image = buffer.value
                created = times[0].dwLowDateTime | times[0].dwHighDateTime << 32
                token = self.security.OpenProcessToken(handle, self.security.TOKEN_QUERY)
                try:
                    elevated = bool(self.security.GetTokenInformation(token, self.security.TokenElevation))
                finally:
                    token.Close()
                return dict(pid=pid, name=Path(image).name.casefold(), path=image, created=created, elevated=elevated)
            finally:
                handle.Close()
        except Exception:
            return None

    def parent_pids(self):
        # Toolhelp is available without WMI or comtypes and includes WebView owners.
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        class Entry(ctypes.Structure):
            _fields_ = [('size', wintypes.DWORD), ('usage', wintypes.DWORD), ('pid', wintypes.DWORD),
                        ('heap', ctypes.c_size_t), ('module', wintypes.DWORD), ('threads', wintypes.DWORD),
                        ('parent', wintypes.DWORD), ('priority', wintypes.LONG), ('flags', wintypes.DWORD), ('exe', wintypes.WCHAR * 260)]
        kernel.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
        kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        kernel.Process32FirstW.argtypes = (wintypes.HANDLE, ctypes.POINTER(Entry))
        kernel.Process32NextW.argtypes = (wintypes.HANDLE, ctypes.POINTER(Entry))
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        handle = kernel.CreateToolhelp32Snapshot(2, 0)
        if handle == ctypes.c_void_p(-1).value:
            raise ControlError('PROCESS_QUERY_FAILED', '无法枚举进程。')
        try:
            entry = Entry(size=ctypes.sizeof(Entry))
            result = {}
            more = kernel.Process32FirstW(handle, ctypes.byref(entry))
            while more:
                result[entry.pid] = entry.parent
                more = kernel.Process32NextW(handle, ctypes.byref(entry))
            return result
        finally:
            kernel.CloseHandle(handle)

    def window(self, hwnd):
        if type(hwnd) is not int or hwnd <= 0 or not self.gui.IsWindow(hwnd):
            raise ControlError('WINDOW_GONE', '目标窗口不存在。')
        pid = self.processes.GetWindowThreadProcessId(hwnd)[1]
        left, top, right, bottom = self.gui.GetWindowRect(hwnd)
        password = bool(self.gui.GetWindowLong(hwnd, -16) & 0x20) and self.gui.GetClassName(hwnd).casefold() == 'edit'
        return dict(hwnd=hwnd, pid=pid, title='' if password else self.gui.GetWindowText(hwnd),
                    class_name=self.gui.GetClassName(hwnd), rect=(left, top, right, bottom),
                    dpi=int(self.user.GetDpiForWindow(hwnd)), owner=int(self.gui.GetWindow(hwnd, 4) or 0),
                    root=int(self.user.GetAncestor(hwnd, 2) or hwnd), minimized=bool(self.gui.IsIconic(hwnd)),
                    visible=bool(self.gui.IsWindowVisible(hwnd)), enabled=bool(self.gui.IsWindowEnabled(hwnd)),
                    password=password, control_id=self.gui.GetDlgCtrlID(hwnd))

    def cloaked(self, hwnd):
        try:
            dwm = ctypes.WinDLL('dwmapi', use_last_error=True)
            dwm.DwmGetWindowAttribute.argtypes = (wintypes.HWND, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), wintypes.DWORD)
            dwm.DwmGetWindowAttribute.restype = wintypes.LONG
            value = wintypes.DWORD()
            return dwm.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(value), ctypes.sizeof(value)) == 0 and value.value != 0
        except (AttributeError, OSError):
            return False

    def windows(self):
        result = []
        self.gui.EnumWindows(lambda hwnd, _: result.append(int(hwnd)), None)
        rows = []
        for hwnd in result:
            if not self.gui.IsWindow(hwnd):
                continue
            row = self.window(hwnd)
            row['cloaked'] = self.cloaked(hwnd)
            rows.append(row)
        return rows

    def children(self, hwnd):
        result = []
        self.gui.EnumChildWindows(hwnd, lambda child, _: result.append(int(child)) if len(result) < 500 else None, None)
        return [self.window(child) for child in result if self.gui.IsWindow(child)]

    def foreground(self):
        return int(self.user.GetForegroundWindow() or 0)

    def hit(self, x, y):
        return int(self.user.WindowFromPoint(wintypes.POINT(x, y)) or 0)

    def escape(self):
        return bool(self.user.GetAsyncKeyState(27) & 0x8000)

    def focus(self, hwnd):
        root = int(self.user.GetAncestor(hwnd, 2) or hwnd)
        if self.gui.IsIconic(root):
            self.gui.ShowWindow(root, 9)
        self.user.SetForegroundWindow.argtypes = (wintypes.HWND,)
        self.user.SetForegroundWindow.restype = wintypes.BOOL
        self.user.SetForegroundWindow(root)
        foreground = self.foreground()
        if not foreground or int(self.user.GetAncestor(foreground, 2) or foreground) != root:
            raise ControlError('FOCUS_FAILED', '无法安全置前目标窗口。')

    def bounds(self):
        x, y, width, height = (self.api.GetSystemMetrics(index) for index in (76, 77, 78, 79))
        return x, y, x + width, y + height

    def monitors(self):
        return [rect for _, _, rect in self.api.EnumDisplayMonitors()]

    def screen(self, rect):
        return ImageGrab.grab(bbox=tuple(rect), all_screens=True).convert('RGB')

    def capture_window(self, hwnd):
        # PrintWindow can hang inside third-party code. A bounded worker sends bytes
        # over stdout only; unredacted captures are never written to disk.
        try:
            result = subprocess.run([sys.executable, '-I', '-B', str(Path(__file__).resolve()), '--capture', str(hwnd)],
                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=3,
                                    creationflags=0x08000000, check=True)
            image = Image.open(BytesIO(result.stdout)).convert('RGB')
            return image if image.getbbox() else None
        except (OSError, ValueError, subprocess.SubprocessError):
            return None

    def send(self, *, mouse=None, vk=None, unit=None, up=False):
        class Mouse(ctypes.Structure):
            _fields_ = [('dx', wintypes.LONG), ('dy', wintypes.LONG), ('data', wintypes.DWORD),
                        ('flags', wintypes.DWORD), ('time', wintypes.DWORD), ('extra', ctypes.c_size_t)]
        class Keyboard(ctypes.Structure):
            _fields_ = [('vk', wintypes.WORD), ('scan', wintypes.WORD), ('flags', wintypes.DWORD),
                        ('time', wintypes.DWORD), ('extra', ctypes.c_size_t)]
        class Union(ctypes.Union):
            _fields_ = [('mouse', Mouse), ('key', Keyboard)]
        class Input(ctypes.Structure):
            _fields_ = [('kind', wintypes.DWORD), ('value', Union)]
        if mouse:
            x, y, flags, data = mouse
            event = Input(kind=0, value=Union(mouse=Mouse(x, y, data & 0xffffffff, flags, 0, 0)))
        else:
            event = Input(kind=1, value=Union(key=Keyboard(vk or 0, unit or 0, (4 if unit is not None else 0) | (2 if up else 0), 0, 0)))
        self.user.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(Input), ctypes.c_int)
        self.user.SendInput.restype = wintypes.UINT
        if self.user.SendInput(1, ctypes.byref(event), ctypes.sizeof(event)) != 1:
            raise ControlError('INPUT_FAILED', '系统未接受输入，操作结果不确定，请先核实。')


class DesktopControl:
    def __init__(self, backend, cache, state=None, clock=monotonic):
        self.backend, self.cache = backend, Path(cache)
        self.state = state or (lambda: control_request('/state'))
        self.clock = clock
        self.lock = RLock()
        self.shots = {}
        self.identities = {}
        self.last_capture = -math.inf

    def snapshot(self, *, input_action=False):
        try:
            state = self.state()
            if not isinstance(state, dict) or not isinstance(state.get('protectedPids'), dict) or not isinstance(state.get('scene'), dict):
                raise ValueError()
            scene = state['scene']
            if (type(scene.get('sceneOnline')) is not bool or type(scene.get('allowDelete')) is not bool or
                    scene.get('scenePid') is not None and (type(scene.get('scenePid')) is not int or scene['scenePid'] <= 0) or
                    not isinstance(scene.get('knownModelingPids'), list) or
                    any(type(pid) is not int or pid <= 0 for pid in scene['knownModelingPids'])):
                raise ValueError()
            if input_action and state.get('guiReady') is not True:
                raise ValueError()
            parents = self.backend.parent_pids()
            protected = set()
            for key, pid in state['protectedPids'].items():
                if pid is None:
                    continue
                if type(pid) is not int or pid <= 0:
                    raise ValueError()
                info = self.backend.process(pid)
                if not info:
                    raise ValueError()
                if key == 'winformsPid' and info['name'] not in {'jg super agent.exe', 'jg super agent demo.exe'}:
                    continue
                identity = (pid, info['created'], info['path'])
                if pid in self.identities and self.identities[pid] != identity:
                    raise ValueError()
                self.identities[pid] = identity
                protected.add(pid)
            changed = True
            while changed:
                changed = False
                for pid, parent in parents.items():
                    if parent not in protected or pid in protected:
                        continue
                    info = self.backend.process(pid)
                    if info and info['name'] in HELPERS:
                        protected.add(pid)
                        changed = True
            return state, protected
        except Exception as exc:
            raise ControlError('CONTROL_UNAVAILABLE', '无法确认助手窗口保护状态，已拒绝操作。') from exc

    def protected(self, hwnd, snapshot):
        _, pids = snapshot
        visited = set()
        while hwnd:
            if hwnd in visited:
                return True
            visited.add(hwnd)
            row = self.backend.window(hwnd)
            if row['owner'] and row['owner'] not in visited:
                owner = self.backend.window(row['owner'])
                if self.backend.process(owner['pid']) is None:
                    return True
            info = self.backend.process(row['pid'])
            if not info or info['elevated'] or row['pid'] in pids or info['name'] in HOSTS | SECURITY:
                return True
            if row['root'] != hwnd:
                hwnd = row['root']
            else:
                hwnd = row['owner']
        return False

    def checked(self, hwnd, snapshot):
        if not hwnd or self.protected(hwnd, snapshot):
            raise ControlError('PROTECTED_WINDOW', '禁止操作助手自身、系统安全或无法核验的窗口。')
        return self.backend.window(hwnd)

    def guard(self, action, *, hwnd=None, point=None, keys=None, button='left', clicks=1):
        if self.backend.escape():
            raise ControlError('USER_INTERRUPTED', '用户按住 Esc，已中止电脑操作。')
        snapshot = self.snapshot(input_action=True)
        foreground = self.backend.foreground()
        if not foreground:
            raise ControlError('PROTECTED_WINDOW', '无法确认当前前台窗口，已拒绝操作。')
        foreground_row = self.backend.window(foreground)
        foreground_info = self.backend.process(foreground_row['pid'])
        if not foreground_info or foreground_info['elevated'] or foreground_info['name'] in SECURITY:
            raise ControlError('PROTECTED_WINDOW', '禁止操作系统安全或无法核验的前台窗口。')
        explicit_destination = hwnd is not None or point is not None
        targets = [] if explicit_destination else [foreground]
        if hwnd is not None:
            targets.append(hwnd)
        if point is not None:
            targets.append(self.backend.hit(*point))
        rows = [self.checked(target, snapshot) for target in targets]
        policy_rows = list(rows)
        for row in rows:
            owner = row['owner'] or self.backend.window(row['root'])['owner']
            seen = set()
            while owner and owner not in seen:
                seen.add(owner)
                owner_row = self.checked(owner, snapshot)
                if owner_row not in policy_rows:
                    policy_rows.append(owner_row)
                owner = owner_row['owner']
        if hwnd is not None and point is not None:
            if self.backend.window(rows[-1]['root'])['pid'] != self.backend.window(hwnd)['pid'] or rows[-1]['root'] != self.backend.window(hwnd)['root']:
                raise ControlError('TARGET_MISMATCH', '坐标落点不属于指定窗口。')
        scene = snapshot[0]['scene']
        modal_processes = {row['pid'] for row in policy_rows
                           if row['class_name'] == '#32770' or row['owner'] or row['root'] != row['hwnd']}
        for row in policy_rows:
            info = self.backend.process(row['pid'])
            modeling = info['name'] in MODELING or row['pid'] in scene.get('knownModelingPids', [])
            if not modeling or scene.get('sceneOnline') is True and scene.get('scenePid') == row['pid'] and scene.get('allowDelete') is True:
                continue
            root = self.backend.window(row['root'])
            modal_row = row if row['class_name'] == '#32770' or row['owner'] else root
            modal = modal_row['class_name'] == '#32770' or bool(modal_row['owner']) or row['class_name'].casefold() == 'button' and row['root'] != row['hwnd']
            if row['class_name'].casefold() == 'button' and row['owner']:
                owner_row = self.backend.window(row['owner'])
                modal = modal or owner_row['class_name'] == '#32770' or bool(owner_row['owner'])
            if action == 'focus' or action == 'scroll':
                continue
            if action == 'hotkey' and keys == ['esc'] and (modal or row['pid'] in modal_processes):
                continue
            # For click, evaluate the actual control, not the foreground main frame.
            if action == 'click' and point is not None and button == 'left' and clicks == 1:
                hit = self.backend.window(self.backend.hit(*point))
                dialog = self.backend.window(hit['root'])
                label = re.sub(r'\s*[（(]&?[a-z0-9][)）]\s*$', '', hit['title'], flags=re.I).replace('&', '').strip().casefold()
                if (hit['pid'] == row['pid'] or dialog['owner'] == row['hwnd']) and (dialog['class_name'] == '#32770' or dialog['owner'] or dialog['root'] != dialog['hwnd']) and hit['class_name'].casefold() == 'button' and hit['enabled'] and label in SAFE_BUTTONS and not UNSAFE_DIALOG.search(dialog['title']):
                    continue
            raise ControlError('MODELING_GUARD', '当前禁止通用编辑。请使用结构化建模工具，或由用户核实后开启「允许删除对象」；仅放行已核实的安全模态按钮。')
        return rows[-1]

    def list_windows(self, include_minimized=False, filter_text=''):
        snapshot = self.snapshot()
        rows = []
        foreground = self.backend.foreground()
        for row in self.backend.windows():
            left, top, right, bottom = row['rect']
            if not row['visible'] or row.get('cloaked', False) or right <= left or bottom <= top or row['minimized'] and not include_minimized:
                continue
            if right-left <= 2 and bottom-top <= 2 and not row['title']:
                continue
            if row['class_name'] in ('Progman', 'WorkerW', 'Shell_TrayWnd', 'Shell_SecondaryTrayWnd'):
                continue
            blocked = self.protected(row['hwnd'], snapshot)
            title = '[受保护窗口]' if blocked else row['title']
            if filter_text.casefold() not in title.casefold():
                continue
            info = self.backend.process(row['pid'])
            rows.append(dict(hwnd=row['hwnd'], title=title, class_name=row['class_name'], pid=row['pid'],
                             process_name=info['name'] if info else '',
                             rect=dict(left=left, top=top, right=right, bottom=bottom, width=right-left, height=bottom-top),
                             dpi=row['dpi'], minimized=row['minimized'], foreground=row['hwnd'] == foreground, protected=blocked))
            if len(rows) == 80:
                break
        return dict(ok=True, result=rows)

    def inspect(self, hwnd, max_items=120):
        self.checked(hwnd, self.snapshot())
        result = []
        for row in self.backend.children(hwnd)[:max(1, min(120, max_items))]:
            if self.protected(row['hwnd'], self.snapshot()):
                continue
            left, top, right, bottom = row['rect']
            result.append(dict(hwnd=row['hwnd'], class_name=row['class_name'], text='' if row['password'] else row['title'],
                               rect=row['rect'], center=[(left+right)//2, (top+bottom)//2], enabled=row['enabled'],
                               visible=row['visible'], control_id=row['control_id'], password=row['password']))
        return dict(ok=True, result=result)

    def screenshot(self, hwnd=None, monitor=None, region=None, max_width=1280):
        if sum(value is not None for value in (hwnd, monitor, region)) > 1 or type(max_width) is not int or not 320 <= max_width <= 1600:
            raise ControlError('BAD_PARAMETER', '截图目标互斥，宽度应为 320–1600。')
        if self.clock() - self.last_capture < .25:
            raise ControlError('RATE_LIMIT', '截图过于频繁，请稍后重试。')
        snapshot = self.snapshot()
        row = self.checked(hwnd, snapshot) if hwnd is not None else None
        bounds = self.backend.bounds()
        rect = row['rect'] if row else bounds
        if monitor is not None:
            monitors = self.backend.monitors()
            if type(monitor) is not int or not 0 <= monitor < len(monitors):
                raise ControlError('BAD_PARAMETER', '显示器编号无效。')
            rect = monitors[monitor]
        if region is not None:
            if not isinstance(region, dict) or set(region) != {'left', 'top', 'width', 'height'} or any(type(v) is not int for v in region.values()):
                raise ControlError('BAD_PARAMETER', '区域必须包含整数 left/top/width/height。')
            rect = (region['left'], region['top'], region['left']+region['width'], region['top']+region['height'])
        left, top, right, bottom = rect
        if row:
            left, top = max(left, bounds[0]), max(top, bounds[1])
            right, bottom = min(right, bounds[2]), min(bottom, bounds[3])
        elif right <= left or bottom <= top or left < bounds[0] or top < bounds[1] or right > bounds[2] or bottom > bounds[3]:
            raise ControlError('BAD_PARAMETER', '截图区域超出屏幕或无效。')
        if right <= left or bottom <= top or (right-left)*(bottom-top) > 100_000_000:
            raise ControlError('BAD_PARAMETER', '截图区域超出屏幕或过大。')
        rect = (left, top, right, bottom)
        image = self.backend.capture_window(hwnd) if row else None
        if image is not None and row and image.size == (row['rect'][2]-row['rect'][0], row['rect'][3]-row['rect'][1]):
            image = image.crop((left-row['rect'][0], top-row['rect'][1], right-row['rect'][0], bottom-row['rect'][1]))
        if image is None:
            if row and (not row['visible'] or row['minimized']):
                raise ControlError('CAPTURE_FAILED', '窗口不可见，无法安全回退截图。')
            image = self.backend.screen(rect)
        if image.size != (right-left, bottom-top):
            raise ControlError('CAPTURE_FAILED', '窗口尺寸已变化，请重新截图。')
        image = image.convert('RGB')
        # Every source (including PrintWindow and its screen fallback) goes through
        # this single redaction pipeline before any bytes are encoded or saved.
        protected_count = 0
        snapshot = self.snapshot()
        for window in self.backend.windows():
            if not window['visible'] or window['minimized'] or window.get('cloaked', False):
                continue
            if self.protected(window['hwnd'], snapshot):
                x1, y1, x2, y2 = window['rect']
                x1, y1, x2, y2 = max(left, x1), max(top, y1), min(right, x2), min(bottom, y2)
                if x1 < x2 and y1 < y2:
                    ImageDraw.Draw(image).rectangle((x1-left, y1-top, x2-left-1, y2-top-1), fill=(32, 32, 32))
                    protected_count += 1
        if row and (self.backend.window(hwnd)['rect'] != row['rect'] or self.backend.window(hwnd)['dpi'] != row['dpi']):
            raise ControlError('STALE_SCREENSHOT', '截图期间窗口已移动，请重新截图。')
        factor = min(1, max_width/image.width, math.sqrt(2073600/(image.width*image.height)))
        if factor < 1:
            image = image.resize((max(1, int(image.width*factor)), max(1, int(image.height*factor))))
        while True:
            stream = BytesIO()
            image.save(stream, format='PNG')
            data = stream.getvalue()
            if len(data) <= 2097152:
                break
            image = image.resize((max(1, int(image.width*.8)), max(1, int(image.height*.8))))
        plain_path(self.cache)
        self.cache.mkdir(parents=True, exist_ok=True)
        plain_path(self.cache)
        identifier = token_hex(8)
        path = self.cache / ('jg-cu-' + identifier + '.png')
        with path.open('xb') as output:
            output.write(data)
        files = sorted((file for file in self.cache.glob('jg-cu-*.png') if re.fullmatch(r'jg-cu-[a-f0-9]{16}\.png', file.name)), key=lambda file: file.lstat().st_mtime, reverse=True)
        for old in files[30:]:
            plain_path(old)
            old.unlink()
        now = self.clock()
        self.shots = {key: shot for key, shot in self.shots.items() if now-shot['created_at'] < 120 and (self.cache / ('jg-cu-'+key+'.png')).exists()}
        self.shots[identifier] = dict(origin_x=left, origin_y=top, cap_w=right-left, cap_h=bottom-top,
                                      out_w=image.width, out_h=image.height, scale_x=(right-left)/image.width,
                                      scale_y=(bottom-top)/image.height, hwnd=hwnd, hwnd_rect=row['rect'] if row else None,
                                      dpi=row['dpi'] if row else None, created_at=now)
        self.last_capture = now
        return dict(ok=True, result=dict(screenshot_id=identifier, image_path=str(path), width=image.width,
                                         height=image.height, redacted_count=protected_count)), data

    def point(self, x, y, screenshot=None):
        if type(x) is not int or type(y) is not int:
            raise ControlError('BAD_COORDINATE', '坐标必须为整数。')
        if screenshot is not None:
            shot = self.shots.get(screenshot)
            if not shot or self.clock()-shot['created_at'] >= 120:
                raise ControlError('STALE_SCREENSHOT', '截图已过期，请重新截图。')
            if shot['hwnd']:
                row = self.backend.window(shot['hwnd'])
                if row['rect'] != shot['hwnd_rect'] or row['dpi'] != shot['dpi']:
                    raise ControlError('STALE_SCREENSHOT', '窗口位置或 DPI 已变化，请重新截图。')
            if not 0 <= x < shot['out_w'] or not 0 <= y < shot['out_h']:
                raise ControlError('BAD_COORDINATE', '坐标超出截图。')
            x, y = math.floor(shot['origin_x'] + x*shot['scale_x']), math.floor(shot['origin_y'] + y*shot['scale_y'])
        normalize_point(x, y, self.backend.bounds())
        return x, y

    def move(self, point):
        x, y = normalize_point(*point, self.backend.bounds())
        self.backend.send(mouse=(x, y, 0x8000 | 0x4000 | 1, 0))

    def focus(self, hwnd):
        self.guard('focus', hwnd=hwnd)
        root = self.backend.window(hwnd)['root']
        self.backend.focus(root)
        checked = self.guard('focus', hwnd=root)
        foreground = self.backend.window(self.backend.foreground())
        if checked['root'] != root or foreground['root'] != root:
            raise ControlError('FOCUS_FAILED', '聚焦后的窗口与目标不一致。')
        return dict(ok=True)

    def click(self, x, y, button='left', clicks=1, from_screenshot=None, hwnd=None):
        if button not in ('left', 'right', 'middle') or type(clicks) is not int or not 1 <= clicks <= 2:
            raise ControlError('BAD_PARAMETER', '鼠标参数无效。')
        point = self.point(x, y, from_screenshot)
        down, up = {'left': (2, 4), 'right': (8, 16), 'middle': (32, 64)}[button]
        for _ in range(clicks):
            self.guard('click', hwnd=hwnd, point=point, button=button, clicks=clicks)
            self.move(point)
            self.guard('click', hwnd=hwnd, point=point, button=button, clicks=clicks)
            try:
                self.backend.send(mouse=(0, 0, down, 0))
            finally:
                self.backend.send(mouse=(0, 0, up, 0))
        return dict(ok=True)

    def drag(self, start_x, start_y, end_x, end_y, button='left', duration_ms=250, from_screenshot=None):
        if button not in ('left', 'right', 'middle') or type(duration_ms) is not int or not 50 <= duration_ms <= 2000:
            raise ControlError('BAD_PARAMETER', '拖拽参数无效。')
        start, end = self.point(start_x, start_y, from_screenshot), self.point(end_x, end_y, from_screenshot)
        steps = max(2, duration_ms//20)
        points = [(round(start[0]+(end[0]-start[0])*i/steps), round(start[1]+(end[1]-start[1])*i/steps)) for i in range(steps+1)]
        for point in points:
            self.guard('drag', point=point)
        down, up = {'left': (2, 4), 'right': (8, 16), 'middle': (32, 64)}[button]
        self.move(start)
        try:
            self.guard('drag', point=start)
            self.backend.send(mouse=(0, 0, down, 0))
            for point in points[1:]:
                self.guard('drag', point=point)
                self.move(point)
                sleep(duration_ms/1000/steps)
            self.guard('drag', point=end)
        finally:
            self.backend.send(mouse=(0, 0, up, 0))
        return dict(ok=True)

    def scroll(self, x, y, delta, horizontal=False, from_screenshot=None):
        if type(delta) is not int or not -2400 <= delta <= 2400 or type(horizontal) is not bool:
            raise ControlError('BAD_PARAMETER', '滚轮参数无效。')
        point = self.point(x, y, from_screenshot)
        self.guard('scroll', point=point)
        self.move(point)
        self.guard('scroll', point=point)
        self.backend.send(mouse=(0, 0, 0x1000 if horizontal else 0x800, delta))
        return dict(ok=True)

    def type_text(self, text, hwnd=None, press_enter=False):
        if not isinstance(text, str) or not 1 <= len(text) <= 1000 or re.search(r'[\x00-\x08\x0b-\x1f\x7f]', text):
            raise ControlError('BAD_PARAMETER', '文本应为 1–1000 字符且不含控制字符。')
        hwnd = hwnd or self.backend.foreground()
        self.guard('type', hwnd=hwnd)
        if hwnd is not None and hwnd != self.backend.foreground():
            self.focus(hwnd)
        raw = text.encode('utf-16-le')
        for index in range(0, len(raw), 2):
            self.guard('type', hwnd=hwnd)
            if self.backend.window(self.backend.foreground())['root'] != self.backend.window(hwnd)['root']:
                raise ControlError('FOCUS_CHANGED', '前台窗口已变化，已停止输入。')
            unit = int.from_bytes(raw[index:index+2], 'little')
            try:
                self.backend.send(unit=unit)
            finally:
                self.backend.send(unit=unit, up=True)
        if press_enter:
            self.hotkey(['enter'], hwnd)
        return dict(ok=True)

    def hotkey(self, keys, hwnd=None):
        if not isinstance(keys, list) or not 1 <= len(keys) <= 5 or any(not isinstance(key, str) for key in keys):
            raise ControlError('BAD_PARAMETER', '快捷键参数无效。')
        keys = [{'del': 'delete', 'control': 'ctrl', 'escape': 'esc'}.get(key.casefold(), key.casefold()) for key in keys]
        if len(set(keys)) != len(keys) or any(key not in KEYS for key in keys):
            raise ControlError('BAD_PARAMETER', '快捷键含未知或重复按键。')
        pressed = set(keys)
        if any(combo <= pressed for combo in ({'ctrl', 'alt', 'delete'}, {'win', 'l'}, {'win', 'r'}, {'win', 'x'}, {'ctrl', 'shift', 'esc'})):
            raise ControlError('UNSAFE_HOTKEY', '禁止系统提权、锁定、命令启动或任务管理快捷键。')
        hwnd = hwnd or self.backend.foreground()
        self.guard('hotkey', hwnd=hwnd, keys=keys)
        if hwnd is not None and hwnd != self.backend.foreground():
            self.focus(hwnd)
        sent = []
        try:
            for key in keys:
                self.guard('hotkey', hwnd=hwnd, keys=keys)
                if self.backend.window(self.backend.foreground())['root'] != self.backend.window(hwnd)['root']:
                    raise ControlError('FOCUS_CHANGED', '前台窗口已变化，已停止快捷键。')
                sent.append(KEYS[key])
                self.backend.send(vk=KEYS[key])
        finally:
            for key in reversed(sent):
                self.backend.send(vk=key, up=True)
        return dict(ok=True)


def print_window(hwnd):
    """Bounded subprocess entry: capture to memory; the parent applies redaction."""
    import win32gui
    import win32ui
    backend = NativeDesktop()
    row = backend.window(hwnd)
    left, top, right, bottom = row['rect']
    width, height = right-left, bottom-top
    if width <= 0 or height <= 0 or width*height > 100_000_000:
        raise ValueError('capture size')
    dc = win32gui.GetWindowDC(hwnd)
    source = win32ui.CreateDCFromHandle(dc)
    memory = source.CreateCompatibleDC()
    bitmap = win32ui.CreateBitmap()
    try:
        bitmap.CreateCompatibleBitmap(source, width, height)
        memory.SelectObject(bitmap)
        backend.user.PrintWindow.argtypes = (wintypes.HWND, wintypes.HDC, wintypes.UINT)
        if not backend.user.PrintWindow(hwnd, memory.GetSafeHdc(), 2):
            raise ValueError('PrintWindow failed')
        image = Image.frombuffer('RGB', (width, height), bitmap.GetBitmapBits(True), 'raw', 'BGRX', 0, 1)
        buffer = BytesIO()
        image.save(buffer, 'PNG')
        sys.stdout.buffer.write(buffer.getvalue())
    finally:
        win32gui.DeleteObject(bitmap.GetHandle())
        memory.DeleteDC()
        source.DeleteDC()
        win32gui.ReleaseDC(hwnd, dc)


if __name__ == '__main__' and len(sys.argv) == 3 and sys.argv[1] == '--capture':
    print_window(int(sys.argv[2]))
