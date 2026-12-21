# SPDX-License-Identifier: Apache-2.0
"""Search the active Max session's class directory, including localized class names."""
import re
from unicodedata import normalize

from maxmcp.tool_response import ToolEnvelope
from scene_guard import Blocked, snapshot
from scenes import SceneSelectionError


# Use a fixed read. The user's query never becomes part of MAXScript.
CATALOG = '(local ss = stringStream ""; showClass "*:*" to:ss; ss as string)'
ROW = re.compile(r'^([^(:]+?)(?:\((.*)\))?\s*:\s*([^{}]+?)\s*\{([^{}]+)\}\s*$')
PAGE = 40


def lookup_key(text):
    return ''.join(c for c in normalize('NFKC', text).casefold() if c.isalnum())


def plugin_search_tool(guard):
    async def search_plugin_classes(query: str, target_pid: int, scene_revision: int,
                                    offset: int = 0) -> ToolEnvelope:
        """只读搜索当前 Max 的所有注册类。可按中文名、英文名、厂商、类名、类别或类 ID 分次检索。
        例如地板、floor、forest、scatter、proxy。返回真实类名供 inspect_plugin_class 核实参数。
        按 nextOffset 翻页。没有匹配时换关键词查已有对象、安装位置和官方文档，继续完成任务。
        """
        if (not isinstance(query, str) or len(query) > 120 or not lookup_key(query)
                or type(offset) is not int or offset < 0):
            return dict(ok=False, error=dict(code='BAD_PARAM', message='请换一个有效的插件关键词，翻页从 0 开始。'))
        if guard.lock.locked():
            return dict(ok=False, error=dict(code='BUSY', message='另一操作完成后继续检索。', retryable=True))
        async with guard.lock:
            client = guard.client
            try:
                before = snapshot(client, timeout=3)
                if (not before.pipe or client.transport != 'pipe'
                        or (before.pid, before.revision) != (target_pid, scene_revision)):
                    raise Blocked('目标或版本已变化，请重新读取 get_scene_safety 后再查。')
                client.expected_pipe = before.pipe
                try:
                    raw = client.send_command(CATALOG, timeout=6)
                finally:
                    client.expected_pipe = None
                if snapshot(client, timeout=3) != before:
                    raise Blocked('读取期间场景变化，请重新预检后查询。')
                if raw.get('success') is not True or not isinstance(raw.get('result'), str):
                    raise ValueError()
                rows = [m.groups() for line in raw['result'].splitlines() if (m := ROW.fullmatch(line.strip()))]
                if not rows:
                    raise ValueError()
            except (Blocked, SceneSelectionError) as exc:
                return dict(ok=False, error=dict(code='SCENE_GUARD', message=str(exc)))
            except Exception:
                return dict(ok=False, error=dict(code='CATALOG_UNAVAILABLE', retryable=True,
                            message='注册类目录暂不可读，改用 list_plugin_classes 和场景对象继续查找。'))
        key = lookup_key(query)
        matches = [dict(name=name, displayName=label or name, category=category, classId=identifier)
                   for name, label, category, identifier in rows
                   if any(key in lookup_key(value) for value in (name, label or '', category, identifier))]
        end = offset + PAGE
        return dict(ok=True, result=dict(classes=matches[offset:end], total=len(matches),
                    nextOffset=end if end < len(matches) else None,
                    note='仅表示当前窗口的注册信息。未匹配时换关键词、查已有对象及本机插件资料，不代表未安装。'))

    return search_plugin_classes
