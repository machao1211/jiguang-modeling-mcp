# SPDX-License-Identifier: Apache-2.0
"""Run one Python program inside the selected 3ds Max process."""
import ast
import json
import re
import unicodedata
from uuid import uuid4

from maxmcp.max_client import MaxBridgeError
from scene_guard import Blocked, approved_scene
from scenes import allow_delete_objects


PYTHON_SAFE_MODE_MESSAGE = (
    'Max 插件安全模式阻止了本批 Python，场景未写入。'
    '在本地用 Python 生成网格 JSON 后调用 create_mesh_batch(path=...)，基础体可用 create_batch。'
)


def validate_python(script):
    if not allow_delete_objects():
        raise Blocked('禁删时不能运行完整 Python，请改用受控结构化工具或先在输入框下方开启「允许删除对象」。')
    if not script.strip() or len(script) > 12000:
        raise Blocked('每批 Python 脚本须为 1 至 12000 字符，请按阶段拆分。')
    if any(c not in '\n\t' and unicodedata.category(c) in ('Cc', 'Cf', 'Cs', 'Zl', 'Zp') for c in script):
        raise Blocked('脚本含不可见控制符，请使用普通文本和 LF 换行。')
    try:
        ast.parse(script, filename='JG-Max', feature_version=(3, 10))
    except SyntaxError as exc:
        raise Blocked(f'Python 第 {exc.lineno} 行语法错误，未执行。{exc.msg}') from exc


# This runs in Max's own Python, with an isolated namespace for each batch.
# Return actual scene differences even if the program raises after creating nodes.
DRIVER = '''
import json, traceback
from pymxs import runtime as rt
before = {int(n.handle) for n in rt.objects}
scope = {'rt': rt, '__name__': '__main__'}
failure = None
try:
    exec(compile(source, 'JG-Max', 'exec'), scope)
except BaseException as exc:
    lines = [f.lineno for f in traceback.extract_tb(exc.__traceback__) if f.filename == 'JG-Max']
    failure = dict(line=lines[-1] if lines else getattr(exc, 'lineno', None),
                   type=type(exc).__name__, message=str(exc)[:500])
after = {int(n.handle): n for n in rt.objects}
added = sorted(after.keys() - before)
receipt = dict(complete=failure is None, failed=failure, objectCount=len(after),
               createdCount=len(added), removedCount=len(before - after.keys()),
               created=[dict(name=str(after[h].name), handle=h) for h in added[:256]],
               truncated=len(added) > 256, summary=str(scope.get('jg_result', ''))[:1200])
setattr(rt, output, json.dumps(receipt, ensure_ascii=False))
'''


def execute_python(script: str) -> str:
    """在选定 Max 内执行一批完整 Python，已提供 pymxs.runtime 别名 rt。
    每批独立命名空间，可设 jg_result 为简短进度。检查 complete、failed 和 created，
    发生异常时只修剩余部分，禁止重放整批。脚本可访问本机文件，不得操作无关资源。
    """
    from maxmcp import server

    approval = approved_scene.get()
    if (not approval or approval[0] != 'execute_python' or not approval[1].pipe
            or server.client.transport != 'pipe' or server.client.expected_pipe != approval[1].pipe):
        raise Blocked('本批 Python 未绑定所选场景。')
    scene = approval[1]
    if not re.fullmatch(r'[0-9]+P?', scene.root):
        raise Blocked('场景根节点无法核实。')
    output = 'jgReceipt_' + uuid4().hex
    driver = f'exec({DRIVER!r}, {{"source": {ascii(script)}, "output": {output!r}}})'
    # Compare the actual document again inside the same main-thread Max command.
    command = f'''(
        local sameDoc = ((maxFilePath + maxFileName) == {json.dumps(scene.filename, ensure_ascii=False)} and
            ((getHandleByAnim rootNode) as string) == "{scene.root}" and
            (currentTime as integer) == {scene.frame} and objects.count == {scene.count} and
            selection.count == {getattr(scene, 'selected_count', len(scene.selection))} and (getSaveRequired()) == {str(scene.dirty).lower()})
        if not sameDoc then "changed" else (
            global {output}
            local receipt = undefined
            try (
                python.Execute {json.dumps(driver)}
                receipt = {output}
            ) catch ()
            globalVars.remove #{output}
            receipt
        )
    )'''
    try:
        raw = server.client.send_command(command)['result']
        if raw == 'changed':
            return json.dumps(dict(error='场景发生变化，本批未执行。', retryable=False))
        receipt = json.loads(raw)
        if (isinstance(receipt, dict) and type(receipt.get('complete')) is bool
                and type(receipt.get('objectCount')) is int and isinstance(receipt.get('created'), list)):
            return raw
        reason = '回执字段不完整'
    except MaxBridgeError as exc:
        error = exc.bridge_response.get('error', exc.bridge_message)
        if isinstance(error, str):
            try:
                error = json.loads(error)
            except ValueError:
                pass
        if ((isinstance(error, dict) and error.get('code') == 'SAFE_MODE')
                or (isinstance(error, str) and (error.startswith('Blocked by safe mode.')
                                                or error == 'Python execution blocked by safe mode'))):
            return json.dumps(dict(error=PYTHON_SAFE_MODE_MESSAGE, code='SAFE_MODE', retryable=False),
                              ensure_ascii=False)
        reason = type(exc).__name__
    except Exception as exc:
        reason = type(exc).__name__
    return json.dumps(dict(error=f'Python 执行结果无法确认（{reason}），请只读核对场景，禁止重发脚本。', retryable=False))
