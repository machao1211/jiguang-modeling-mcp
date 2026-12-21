# SPDX-License-Identifier: Apache-2.0
"""Desktop MCP. Importing or listing tools never touches windows or sends input."""
from base64 import b64encode
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

from mcp.server.fastmcp import FastMCP
from mcp.types import ImageContent, TextContent
from computer_win32 import ControlError, DesktopControl, NativeDesktop, control_request


mcp = FastMCP('computer')
_control = None


def controller():
    global _control
    if _control is None:
        cache = os.environ.get('JG_COMPUTER_CACHE')
        if not cache:
            raise ControlError('CACHE_UNAVAILABLE', '电脑控制缓存未配置。')
        _control = DesktopControl(NativeDesktop(), cache)
    return _control


def perform(action, *args, **kwargs):
    try:
        control = controller()
        with control.lock:
            return getattr(control, action)(*args, **kwargs)
    except ControlError as exc:
        return dict(ok=False, error=dict(code=exc.code, message=str(exc)))
    except Exception:
        return dict(ok=False, error=dict(code='DESKTOP_FAILED', message='电脑操作未完成，请重新查看窗口状态，避免重复输入。'))


@mcp.tool()
def desktop_launch_blank_scene(software: str, wait_seconds: int | None = None) -> dict:
    """以真实用户环境启动并自动绑定新场景；已有在线连接或目标不确定时拒绝。"""
    if software not in ('sketchup', 'max3d', 'blender', 'autocad') or wait_seconds is not None and (type(wait_seconds) is not int or not 10 <= wait_seconds <= 120):
        return dict(ok=False, error=dict(code='BAD_PARAMETER', message='软件或等待时间无效（10–120 秒）。'))
    try:
        body = dict(software=software)
        if wait_seconds is not None:
            body['waitSeconds'] = wait_seconds
        return control_request('/scene/launch-blank', body, timeout=135)
    except ControlError as exc:
        return dict(ok=False, error=dict(code=exc.code, message='启动结果未确认，请先查看窗口，切勿重复启动。'))


@mcp.tool()
def desktop_list_windows(include_minimized: bool = False, filter_text: str = '') -> dict:
    """列出最多80个顶层窗口，受保护窗口的标题脱敏。"""
    return perform('list_windows', include_minimized, filter_text[:256])


@mcp.tool()
def desktop_screenshot(hwnd: int | None = None, monitor: int | None = None, region: dict | None = None,
                       max_width: int = 1280) -> list[TextContent | ImageContent]:
    """截图先统一遮蔽助手及安全窗口，再返回短元数据与图像；坐标以 screenshot_id 换算。"""
    result = perform('screenshot', hwnd, monitor, region, max_width)
    if isinstance(result, tuple):
        metadata, data = result
        return [TextContent(type='text', text=json.dumps(metadata, ensure_ascii=False)),
                ImageContent(type='image', mimeType='image/png', data=b64encode(data).decode('ascii'))]
    return [TextContent(type='text', text=json.dumps(result, ensure_ascii=False))]


@mcp.tool()
def desktop_inspect_ui(hwnd: int, max_items: int = 120) -> dict:
    """查看Win32子控件（不读取密码）；Qt/WebView/自绘控件可能需截图观察。"""
    return perform('inspect', hwnd, max_items)


@mcp.tool()
def desktop_focus_window(hwnd: int) -> dict:
    """恢复并置前经核实的非受保护窗口；当前助手前台时拒绝抢占。"""
    return perform('focus', hwnd)


@mcp.tool()
def desktop_click(x: int, y: int, button: str = 'left', clicks: int = 1,
                  from_screenshot: str | None = None, hwnd: int | None = None) -> dict:
    """物理屏幕坐标或截图像素坐标点击；受保护/未授权建模视口拒绝。"""
    return perform('click', x, y, button, clicks, from_screenshot, hwnd)


@mcp.tool()
def desktop_drag(start_x: int, start_y: int, end_x: int, end_y: int, button: str = 'left',
                 duration_ms: int = 250, from_screenshot: str | None = None) -> dict:
    """逐段核实拖动轨迹，用户按住Esc立即中止。"""
    return perform('drag', start_x, start_y, end_x, end_y, button, duration_ms, from_screenshot)


@mcp.tool()
def desktop_scroll(x: int, y: int, delta: int, horizontal: bool = False,
                   from_screenshot: str | None = None) -> dict:
    """向经核实的落点发送有限滚轮输入。"""
    return perform('scroll', x, y, delta, horizontal, from_screenshot)


@mcp.tool()
def desktop_type_text(text: str, hwnd: int | None = None, press_enter: bool = False) -> dict:
    """Unicode输入最多1000字符，不使用剪贴板，不得用于密码或登录授权。"""
    return perform('type_text', text, hwnd, press_enter)


@mcp.tool()
def desktop_hotkey(keys: list[str], hwnd: int | None = None) -> dict:
    """白名单按键组合；禁止系统锁定、启动命令及任务管理快捷键。"""
    return perform('hotkey', keys, hwnd)


if __name__ == '__main__':
    mcp.run(transport='stdio')
