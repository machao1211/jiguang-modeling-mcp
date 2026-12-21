# SPDX-License-Identifier: Apache-2.0
"""Controlled Win32 UI fallback pinned to the selected 3ds Max process."""
import ctypes
from ctypes import wintypes
import re
from unicodedata import normalize

from maxmcp.tool_response import ToolEnvelope
from scene_guard import Blocked, snapshot
from scenes import SceneSelectionError, selected_scene


_BM_CLICK = 0x00F5
_SW_RESTORE = 9
_INPUT_KEYBOARD = 1
_KEYEVENTF_KEYUP = 0x0002
_VK_CONTROL = 0x11
_VK_D = 0x44
_VK_ESCAPE = 0x1B
_MAX_DIALOGS = 20
_MAX_BUTTONS = 24
_DIALOG_CLASSES = {'#32770'}
_SAFE_BUTTONS = frozenset({
    'ok', '确定', 'continue', '继续', 'cancel', '取消',
    'close', '关闭', 'ignore', '忽略', 'got it', '知道了', 'skip', '跳过',
})
_UNSAFE_BUTTON_TERMS = (
    'delete', 'remove', 'erase', 'purge', 'discard', 'overwrite', 'replace',
    'don\'t save', 'dont save', 'do not save', 'exit', 'quit', 'terminate', 'reset',
    'yes', 'no', 'save', 'apply', 'confirm',
    '删除', '移除', '清空场景', '放弃', '覆盖', '替换', '不保存', '保存',
    '退出', '关闭程序', '终止', '重置', '确认删除', '是', '否',
)
_UNSAFE_DIALOG_TERMS = (
    'delete', 'overwrite', 'replace file', 'unsaved', 'save changes',
    '删除', '覆盖', '替换文件', '未保存', '保存更改', '确认删除',
)
_ACTIONS = ('inspect_dialogs', 'dismiss_dialog', 'clear_selection', 'escape')
_ACCEL_SUFFIX = re.compile(r'\s*[（(]&?[a-z0-9][)）]\s*$', re.IGNORECASE)


def _normalize_text(text):
    value = normalize('NFKC', text or '').strip()
    value = _ACCEL_SUFFIX.sub('', value)
    value = value.replace('&', '')
    return ' '.join(value.casefold().split())


def is_safe_button(text, dialog_title=''):
    label = _normalize_text(text)
    if not label or label not in _SAFE_BUTTONS:
        return False
    title = _normalize_text(dialog_title)
    if label in ('ok', '确定', 'continue', '继续', 'ignore', '忽略', 'skip', '跳过'):
        if any(term in title for term in _UNSAFE_DIALOG_TERMS):
            return False
    if any(term in label for term in _UNSAFE_BUTTON_TERMS if term != label):
        return False
    return True


def _button_matches(actual, expected):
    return _normalize_text(actual) == _normalize_text(expected)


class _Win32Backend:
    def __init__(self):
        self._user32 = ctypes.windll.user32
        self._enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        class _KeyboardInput(ctypes.Structure):
            _fields_ = [
                ('wVk', wintypes.WORD),
                ('wScan', wintypes.WORD),
                ('dwFlags', wintypes.DWORD),
                ('time', wintypes.DWORD),
                ('dwExtraInfo', ctypes.POINTER(wintypes.ULONG)),
            ]

        class _MouseInput(ctypes.Structure):
            _fields_ = [
                ('dx', wintypes.LONG),
                ('dy', wintypes.LONG),
                ('mouseData', wintypes.DWORD),
                ('dwFlags', wintypes.DWORD),
                ('time', wintypes.DWORD),
                ('dwExtraInfo', ctypes.POINTER(wintypes.ULONG)),
            ]

        class _InputUnion(ctypes.Union):
            _fields_ = [('mi', _MouseInput), ('ki', _KeyboardInput)]

        class _Input(ctypes.Structure):
            _fields_ = [('type', wintypes.DWORD), ('u', _InputUnion)]

        self._keyboard_input = _KeyboardInput
        self._input_union = _InputUnion
        self._input = _Input

    def window_pid(self, hwnd):
        pid = wintypes.ULONG()
        self._user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
        return int(pid.value)

    def window_text(self, hwnd):
        length = self._user32.GetWindowTextLengthW(wintypes.HWND(hwnd))
        if length <= 0:
            return ''
        buffer = ctypes.create_unicode_buffer(min(length, 512) + 1)
        self._user32.GetWindowTextW(wintypes.HWND(hwnd), buffer, len(buffer))
        return buffer.value

    def window_class(self, hwnd):
        buffer = ctypes.create_unicode_buffer(128)
        self._user32.GetClassNameW(wintypes.HWND(hwnd), buffer, len(buffer))
        return buffer.value

    def is_visible_enabled(self, hwnd):
        return bool(self._user32.IsWindowVisible(wintypes.HWND(hwnd))
                    and self._user32.IsWindowEnabled(wintypes.HWND(hwnd)))

    def foreground_window(self):
        return int(self._user32.GetForegroundWindow())

    def focus_window(self, hwnd):
        if self._user32.IsIconic(wintypes.HWND(hwnd)):
            self._user32.ShowWindow(wintypes.HWND(hwnd), _SW_RESTORE)
        self._user32.SetForegroundWindow(wintypes.HWND(hwnd))
        return int(self._user32.GetForegroundWindow())

    def _list_buttons(self, hwnd, title):
        buttons = []

        def visit(child, _lparam):
            if len(buttons) >= _MAX_BUTTONS:
                return False
            if self.is_visible_enabled(child) and self.window_class(child).casefold() == 'button':
                text = self.window_text(child)
                if text.strip():
                    buttons.append(dict(hwnd=int(child), text=text.strip(),
                                        safe=is_safe_button(text, title)))
            return True

        self._user32.EnumChildWindows(wintypes.HWND(hwnd), self._enum_proc(visit), 0)
        return buttons

    def list_dialogs(self, target_pid):
        dialogs = []

        def visit(hwnd, _lparam):
            if len(dialogs) >= _MAX_DIALOGS:
                return False
            if self.window_pid(hwnd) != target_pid or not self.is_visible_enabled(hwnd):
                return True
            class_name = self.window_class(hwnd)
            if class_name in _DIALOG_CLASSES:
                title = self.window_text(hwnd)
                dialogs.append(dict(hwnd=int(hwnd), title=title, className=class_name,
                                    buttons=self._list_buttons(hwnd, title)))
            return True

        self._user32.EnumWindows(self._enum_proc(visit), 0)
        return dialogs

    def find_main_window(self, target_pid):
        candidates = []

        def visit(hwnd, _lparam):
            if self.window_pid(hwnd) != target_pid or not self.is_visible_enabled(hwnd):
                return True
            class_name = self.window_class(hwnd)
            if class_name in _DIALOG_CLASSES:
                return True
            title = self.window_text(hwnd)
            if title:
                candidates.append((hwnd, title))
            return True

        self._user32.EnumWindows(self._enum_proc(visit), 0)
        for hwnd, title in candidates:
            if '3ds max' in title.casefold():
                return int(hwnd)
        return int(candidates[0][0]) if candidates else 0

    def click_button(self, hwnd):
        return bool(self._user32.PostMessageW(wintypes.HWND(hwnd), _BM_CLICK, 0, 0))

    def send_keys(self, vks):
        events = []
        for vk in vks:
            events.append(self._input(
                type=_INPUT_KEYBOARD,
                u=self._input_union(ki=self._keyboard_input(wVk=vk, dwFlags=0))))
        for vk in reversed(vks):
            events.append(self._input(
                type=_INPUT_KEYBOARD,
                u=self._input_union(ki=self._keyboard_input(wVk=vk, dwFlags=_KEYEVENTF_KEYUP))))
        array_type = self._input * len(events)
        sent = self._user32.SendInput(len(events), array_type(*events), ctypes.sizeof(self._input))
        return sent == len(events)


def _public_dialogs(dialogs):
    return [dict(hwnd=d['hwnd'], title=d['title'], className=d['className'],
                 buttons=[dict(text=b['text'], safe=b['safe']) for b in d['buttons']])
            for d in dialogs]


def _fail(code, message, **extra):
    payload = dict(code=code, message=message)
    payload.update(extra)
    return dict(ok=False, error=payload)


def _perform_ui_action(guard, backend, action, target_pid, button_text='', dialog_title=''):
    if action not in _ACTIONS:
        return _fail('BAD_ACTION', f'不支持的界面动作：{action}')
    try:
        target = selected_scene('max3d')
    except SceneSelectionError as exc:
        return _fail('SCENE_GUARD', str(exc))
    if type(target_pid) is not int or target_pid <= 0 or target_pid != target['pid']:
        return _fail('PID_MISMATCH', '目标 3ds Max 进程与当前选定场景不一致，已拒绝界面操作。')

    dialogs = backend.list_dialogs(target_pid)
    if action == 'inspect_dialogs':
        return dict(ok=True, result=dict(targetPid=target_pid, dialogs=_public_dialogs(dialogs)))

    if action == 'dismiss_dialog':
        if not button_text or not button_text.strip():
            return _fail('BAD_PARAM', '请指定要点击的安全按钮名称。')
        candidates = dialogs
        if dialog_title and dialog_title.strip():
            want = _normalize_text(dialog_title)
            candidates = [d for d in dialogs if want in _normalize_text(d['title'])]
        if not candidates:
            return _fail('NO_DIALOG', '当前 3ds Max 进程没有匹配的弹窗。',
                         dialogs=_public_dialogs(dialogs))
        if len(candidates) > 1:
            return _fail('AMBIGUOUS_DIALOG', '检测到多个弹窗，请指定 dialog_title 后重试。',
                         dialogs=_public_dialogs(candidates))
        dialog = candidates[0]
        if backend.window_pid(dialog['hwnd']) != target_pid:
            return _fail('PID_MISMATCH', '弹窗进程校验未通过，已停止点击。')
        matches = [b for b in dialog['buttons'] if _button_matches(b['text'], button_text)]
        if len(matches) != 1:
            return _fail('BUTTON_NOT_FOUND', '弹窗中未找到唯一匹配的按钮。',
                         dialog=_public_dialogs([dialog])[0])
        button = matches[0]
        if not button['safe'] or not is_safe_button(button['text'], dialog['title']):
            return _fail('UNSAFE_BUTTON', f'出于安全限制，不允许自动点击按钮「{button["text"]}」。')
        if backend.window_pid(button['hwnd']) != target_pid:
            return _fail('PID_MISMATCH', '按钮进程校验未通过，已停止点击。')
        if not backend.click_button(button['hwnd']):
            return _fail('CLICK_FAILED', '未能向目标按钮发送点击消息。')
        return dict(ok=True, result=dict(targetPid=target_pid, dialog=dialog['title'],
                                         clicked=button['text']))

    if dialogs:
        return _fail('DIALOG_OPEN', '检测到目标 3ds Max 存在未关闭弹窗，请先 inspect_dialogs / dismiss_dialog。',
                     dialogs=_public_dialogs(dialogs))
    hwnd = backend.find_main_window(target_pid)
    if not hwnd or backend.window_pid(hwnd) != target_pid:
        return _fail('NO_WINDOW', '未找到属于当前选定 3ds Max 进程的主窗口。')
    foreground = backend.focus_window(hwnd)
    if not foreground or backend.window_pid(foreground) != target_pid:
        return _fail('FOCUS_FAILED', '目标 3ds Max 窗口未能取得前台焦点，未发送按键。')
    keys = (_VK_CONTROL, _VK_D) if action == 'clear_selection' else (_VK_ESCAPE,)
    if not backend.send_keys(keys):
        return _fail('KEY_FAILED', '系统未能发送目标按键。')
    result = dict(targetPid=target_pid, action=action,
                  keys='Ctrl+D' if action == 'clear_selection' else 'Esc')
    if action == 'clear_selection':
        try:
            after = snapshot(guard.client, timeout=1.5)
            result['selectionCount'] = after.selected_count
        except Exception:
            pass
    return dict(ok=True, result=result)


def ui_control_tool(guard, backend=None):
    async def control_max_ui(action: str, target_pid: int, button_text: str = '',
                             dialog_title: str = '') -> ToolEnvelope:
        """受控 3ds Max 界面兜底工具（仅限当前选定进程 PID，绝不盲点坐标或发送删除/保存键）。
        支持：inspect_dialogs（查看弹窗与安全按钮）、dismiss_dialog（仅点击安全白名单按钮）、
        clear_selection（发送 Ctrl+D 取消选择）、escape（发送 Esc 退出当前工具状态）。
        """
        active = backend if backend is not None else _Win32Backend()
        if action in ('clear_selection', 'escape') and guard.lock.locked():
            return _fail('BUSY', '另一操作正在进行，请完成后再试。')
        if action in ('clear_selection', 'escape'):
            async with guard.lock:
                return _perform_ui_action(guard, active, action, target_pid, button_text, dialog_title)
        return _perform_ui_action(guard, active, action, target_pid, button_text, dialog_title)

    return control_max_ui
