# SPDX-License-Identifier: Apache-2.0
"""Desktop-only SketchUp operations. All live calls use the selected document bridge."""
import ctypes
import math
from pathlib import Path
import stat
from typing import Any

from pydantic import StrictInt
from assistant import Guard, prepare, vector
from scenes import allow_delete_objects


class DesktopGuard(Guard):
    async def apply(self, ctx, session, revision, action, **args):
        if self.lock.locked():
            raise RuntimeError('SketchUp 正在执行上一批操作，请等待结果。')
        async with self.lock:
            if action == 'delete_entities' or (action == 'exec_ruby' and args.get('replace_key')):
                if not allow_delete_objects():
                    raise ValueError('当前禁止删除对象或替换旧批次，请先在输入框下方开启「允许删除对象」。')
            before = await self.bridge.call(session, 'scene')
            if before['revision'] != revision or before['session'] != session:
                raise ValueError('文档或版本已变化，请重新读取场景。')
            if action in ('exec_ruby', 'import_asset', 'transform_entities', 'delete_entities'):
                if not before.get('batch_modeling'):
                    raise ValueError('请在选择软件场景中更新极光 SU 插件并重启 SketchUp。')
                issues = []
                if before['editing']:
                    issues.append('退出当前群组/组件编辑（按 Esc）')
                if not before['idle']:
                    issues.append('切换到选择工具（按空格）')
                if before['active_tag'] != 'Untagged':
                    issues.append(f"将活动标签切回 Untagged（当前：{before['active_tag']}）")
                if issues:
                    raise ValueError('请先' + '，并'.join(issues) + '。')
                payload = args
            else:
                payload, _ = prepare(before, action, args)
            if before != await self.bridge.call(session, 'scene'):
                raise RuntimeError('场景或选区已变化，未写入。')
            result = await self.bridge.call(session, action, revision=revision, args=payload)
            if not isinstance(result, dict) or result.get('committed') is not True:
                raise RuntimeError('未能核实提交结果，请先检查场景，禁止重发。')
            return result


def register(mcp, guard, live):
    bridge = guard.bridge

    async def su_scene_info(session: str, offset: StrictInt = 0, keyword: str = '') -> dict[str, Any]:
        """读取已选文档的版本、选区、相机、顶层实体、材质和标签，可分页或按名称筛选。"""
        if not 0 <= offset <= 100000 or len(keyword) > 128:
            raise ValueError('分页或关键词过长。')
        return await bridge.call(session, 'scene_info', offset=offset, keyword=keyword)

    async def su_exec_ruby(session: str, revision: StrictInt, name: str, code: str,
                           replace_key: str = '') -> dict[str, Any]:
        """在独立群组内用受限 Ruby 批量建模，通过 entities 创建几何，长度写 100.mm。
        读 sketchup-modeling 技能了解语法。每次使用当前 revision。只在修正刚完成的同批时传
        上次 result.replace_key，提交前出错则整批回滚。结果不明时只读核对，禁止重发。
        """
        if not name.strip() or len(name) > 80 or not name.isprintable():
            raise ValueError('批次名称须为 1 至 80 个可见字符。')
        if not code.strip() or len(code.encode()) > 180000:
            raise ValueError('请提供建模代码，每批最多 180000 字节。')
        if len(replace_key) > 64:
            raise ValueError('无效的批次标识。')
        return await guard.apply(None, session, revision, 'exec_ruby', code=code, name=name,
                                 replace_key=replace_key)

    async def su_capture_viewport(session: str, eye_mm: list[float] | None = None,
                                  target_mm: list[float] | None = None, up: list[float] | None = None,
                                  entity_ids: list[StrictInt] | None = None) -> dict[str, Any]:
        """按当前镜头、指定眼位和目标点（毫米）或顶层实体 id 聚焦截图，恢复相机和选区。读取返回的 PNG 文件检查。"""
        if entity_ids is not None and (len(entity_ids) > 50 or any(i <= 0 for i in entity_ids)):
            raise ValueError('最多聚焦 50 个有效顶层实体。')
        opts = {k: vector(v, -1e8, 1e8) for k, v in
                (('eye_mm', eye_mm), ('target_mm', target_mm), ('up', up)) if v is not None}
        return await bridge.call(session, 'capture', viewport=True, entity_ids=entity_ids or [], **opts)

    async def su_import_asset(session: str, revision: StrictInt, path: str, position_mm: list[float],
                              scale: float = 1.0, yaw_deg: float = 0.0) -> dict[str, Any]:
        """将指定的本地 SKP 插入为新组件，按缩放旋转后的底面中心定位，位置单位毫米，绕 Z 轴旋转。"""
        source = Path(path)
        if (not source.is_absolute() or len(source.drive) != 2 or source.suffix.lower() != '.skp'
                or '..' in source.parts or ':' in path[2:]
                or ctypes.windll.kernel32.GetDriveTypeW(source.anchor) not in (2, 3, 5, 6)):
            raise ValueError('请提供本机 SKP 素材的绝对路径。')
        for part in (*reversed(source.parents), source):
            if part.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise ValueError('请选择本地素材原文件，不能使用链接。')
        from asset_library import require_asset
        source = require_asset(source, ('.skp',))
        if not math.isfinite(scale) or not 0 < scale <= 1000 or not -360 <= yaw_deg <= 360:
            raise ValueError('缩放须大于 0 且不超过 1000，角度范围为 ±360 度。')
        return await guard.apply(None, session, revision, 'import_asset', path=str(source),
                                 position_mm=vector(position_mm, -1e8, 1e8), scale=scale, yaw_deg=yaw_deg)

    async def su_transform_entities(
        session: str,
        revision: StrictInt,
        entity_ids: list[StrictInt],
        translate_mm: list[float] | None = None,
        rotate_z_deg: float = 0.0,
        scale: float = 1.0,
        hidden: bool | None = None,
    ) -> dict[str, Any]:
        """按顶层群组/组件 id 平移（毫米）、绕底面中心 Z 轴旋转、统一缩放或切换显隐。"""
        if not entity_ids or len(entity_ids) > 50 or len(set(entity_ids)) != len(entity_ids) or any(i <= 0 for i in entity_ids):
            raise ValueError('请提供 1 至 50 个不重复的有效顶层实体 id。')
        if not math.isfinite(scale) or not 0 < scale <= 1000 or not math.isfinite(rotate_z_deg) or not -360 <= rotate_z_deg <= 360:
            raise ValueError('缩放须大于 0 且不超过 1000，角度范围为 ±360 度。')
        if hidden is not None and not isinstance(hidden, bool):
            raise ValueError('hidden 须为布尔值。')
        args: dict[str, Any] = dict(entity_ids=entity_ids, rotate_z_deg=rotate_z_deg, scale=scale)
        if translate_mm is not None:
            args['translate_mm'] = vector(translate_mm, -1e8, 1e8)
        if hidden is not None:
            args['hidden'] = hidden
        return await guard.apply(None, session, revision, 'transform_entities', **args)

    async def su_delete_entities(session: str, revision: StrictInt, entity_ids: list[StrictInt]) -> dict[str, Any]:
        """按顶层群组/组件 id 精确删除指定实体（单次可撤销事务）。"""
        if not entity_ids or len(entity_ids) > 50 or len(set(entity_ids)) != len(entity_ids) or any(i <= 0 for i in entity_ids):
            raise ValueError('请提供 1 至 50 个不重复的有效顶层实体 id。')
        return await guard.apply(None, session, revision, 'delete_entities', entity_ids=entity_ids)

    for fn in (su_scene_info, su_exec_ruby, su_capture_viewport, su_import_asset, su_transform_entities, su_delete_entities):
        live.add(fn.__name__)
        mcp.add_tool(fn)
