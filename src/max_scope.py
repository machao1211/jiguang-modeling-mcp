# SPDX-License-Identifier: Apache-2.0
"""Validate the selectors and structured values used by the desktop Max tools."""
import re
import stat
from math import isfinite

from scene_guard import Blocked
from scenes import allow_delete_objects


_MAX_TARGET_NAMES = 500
_MAX_DELETE_TARGETS = 100
_IDENTIFIER = re.compile(r'[A-Za-z_][A-Za-z0-9_]{0,95}')
_TEXTURE_VARIABLE = re.compile(r'jg_[A-Za-z][A-Za-z0-9_]{0,60}', re.IGNORECASE)
_NUMBER = r'[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?'
_LITERAL = re.compile(
    rf'{_NUMBER}|(?i:true|false|undefined)|#[A-Za-z_][A-Za-z0-9_]*|'
    rf'\[\s*{_NUMBER}(?:\s*,\s*{_NUMBER}){{1,3}}\s*\]|'
    rf'\(\s*(?i:color)(?:[ \t]+{_NUMBER}){{3,4}}[ \t]*\)')
_QUOTED = re.compile(r'(?:"[^"\\]*"|@"[^"]*")')
_FILE_PROPERTIES = {'file', 'filename', 'filepath', 'file_path', 'path', 'oslpath', 'tex0', 'texturefile'}
_SINGLE_OBJECT = {'set_material_property', 'set_material_properties', 'set_sub_material',
                  'set_object_property', 'remove_modifier', 'set_modifier_state', 'make_modifier_unique',
                  'boolean_operation', 'edit_vertices'}
_NATIVE_TOOLS = _SINGLE_OBJECT | {
    'assign_material', 'create_texture_map', 'set_texture_map_properties', 'create_material_from_textures',
    'delete_objects', 'manage_layers', 'manage_groups', 'select_objects', 'set_visibility',
    'set_parent', 'smart_import', 'clone_objects',
}


def _valid_name(name):
    return isinstance(name, str) and bool(name.strip()) and len(name) <= 512 and name.isprintable()


def _names(values, *, limit=_MAX_TARGET_NAMES):
    return (isinstance(values, (list, tuple)) and 1 <= len(values) <= limit
            and all(_valid_name(name) for name in values)
            and len({name.casefold() for name in values}) == len(values))


def _target_names(selected, values, *, limit=_MAX_TARGET_NAMES):
    if not _names(values, limit=limit) or not all(name in selected for name in values):
        raise Blocked('请先选择并核对本次要修改的唯一命名物体，再按名称指定目标。')


def _object_selector(selected, *, name='', handle=0):
    if not name and type(handle) is int and handle > 0 and handle in selected.values():
        return
    if (not _valid_name(name) or name not in selected
            or (handle and (type(handle) is not int or selected[name] != handle))):
        raise Blocked('目标名称或编号与选区不一致，请重新读取当前场景。')


def _texture_directory(path):
    from asset_library import require_directory

    try:
        folder = require_directory(path)
        for entry in folder.iterdir():
            attributes = getattr(entry.lstat(), 'st_file_attributes', 0)
            if entry.is_symlink() or attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise ValueError('素材目录含链接或目录联接，请指定未重定向的素材目录。')
    except (TypeError, ValueError, OSError) as exc:
        raise Blocked(str(exc)) from exc


def _property_values(properties):
    if not isinstance(properties, dict) or not 1 <= len(properties) <= 32:
        raise Blocked('请提供 1 至 32 项属性及对应值。')
    for key, value in properties.items():
        if not isinstance(key, str) or not _IDENTIFIER.fullmatch(key):
            raise Blocked('属性名称无效，请使用软件显示的属性标识。')
        if not isinstance(value, str) or not 1 <= len(value) <= 512 or not value.isprintable():
            raise Blocked('属性值须为有效的文本形式数值或字面量。')
        value = value.strip()
        if key.casefold() in _FILE_PROPERTIES and value.casefold() != 'undefined':
            if not _QUOTED.fullmatch(value):
                raise Blocked('文件属性需要用引号包裹素材库中的本机贴图路径。')
            from asset_library import TEXTURES, require_asset

            try:
                require_asset(value[2:-1] if value.startswith('@') else value[1:-1], TEXTURES)
            except (ValueError, OSError) as exc:
                raise Blocked(str(exc)) from exc
        elif not (_LITERAL.fullmatch(value) or _QUOTED.fullmatch(value) or _TEXTURE_VARIABLE.fullmatch(value)):
            raise Blocked('请使用数值、布尔值、文本、枚举、颜色、坐标或极光贴图变量。')


def validate_native_scope(scene, tool, args) -> bool:
    """Validate desktop-only operations before saving or writing the selected document."""
    if tool not in _NATIVE_TOOLS:
        return False
    if tool == 'boolean_operation' or (tool == 'delete_objects' and args.get('dry_run') is not True):
        if not allow_delete_objects():
            raise Blocked('当前禁止删除对象或执行布尔运算，请先在输入框下方开启「允许删除对象」。')
    if args.get('params'):
        raise Blocked('不接受自由脚本参数，请逐项设置结构化属性。')
    for field in ('map_class', 'material_class'):
        value = args.get(field)
        if value and (not isinstance(value, str) or not _IDENTIFIER.fullmatch(value)):
            raise Blocked('材质或贴图类型标识无效。')
    selected = {name: handle for name, handle, unique in scene.selection if name and unique}
    action = args.get('action', '')
    names = args.get('names')

    if tool in _SINGLE_OBJECT:
        _object_selector(selected, name=args.get('name'), handle=args.get('handle', 0))
        if tool == 'boolean_operation' and args.get('operands'):
            _target_names(selected, args['operands'])
        if tool in ('set_material_property', 'set_object_property'):
            _property_values({args.get('property'): args.get('value')})
        elif tool == 'set_material_properties':
            _property_values(args.get('properties'))
        elif tool == 'set_sub_material':
            if args.get('sub_material_index', 0) < 1 or not (args.get('source_index', 0) > 0 or args.get('material_class')):
                raise Blocked('请指定目标子材质序号，以及来源序号或材质类。')
        return True

    if tool in ('assign_material', 'delete_objects'):
        limit = _MAX_DELETE_TARGETS if tool == 'delete_objects' else _MAX_TARGET_NAMES
        handles = args.get('handles')
        if bool(names) == bool(handles):
            raise Blocked('请单独传物体名称列表或编号列表。')
        if names:
            _target_names(selected, names, limit=limit)
        elif (not 1 <= len(handles) <= limit
              or any(type(handle) is not int or handle <= 0 or handle not in selected.values()
                     for handle in handles)
              or len(set(handles)) != len(handles)):
            raise Blocked('指定编号与当前唯一选区不一致，请重新读取场景。')
    elif tool == 'clone_objects':
        _target_names(selected, names)
        if args.get('mode', 'copy') not in ('copy', 'instance'):
            raise Blocked('只允许复制或实例化选中的唯一命名对象。')
        offset = args.get('offset')
        if offset is not None and (not isinstance(offset, (tuple, list)) or len(offset) != 3
                or any(type(n) not in (float, int) or abs(n) > 1e7 or not isfinite(n) for n in offset)):
            raise Blocked('偏移量须为三个有效的系统单位坐标。')
    elif tool == 'select_objects':
        pattern, class_name = args.get('pattern'), args.get('class_name')
        clear = args.get('clear')
        if 'clear' in args and type(clear) is not bool:
            raise Blocked('选择条件无效。')
        if sum(bool(value) for value in (names, pattern, class_name, args.get('all'), clear)) != 1:
            raise Blocked('请只按名称、通配、类、全选或清空中的一种方式选择。')
        if ((names and not _names(names)) or (pattern and not _valid_name(pattern))
                or (class_name and (not _valid_name(class_name) or any(ch in class_name for ch in '"\\')))):
            raise Blocked('选择条件无效。')
    elif tool == 'set_visibility':
        if args.get('pattern') or action not in ('show', 'hide', 'toggle', 'freeze', 'unfreeze'):
            raise Blocked('请按所选物体的唯一名称指定显隐或冻结操作。')
        _target_names(selected, names)
    elif tool == 'set_parent':
        _target_names(selected, args.get('children'))
        parent = args.get('parent')
        if parent:
            _target_names(selected, [parent])
            if parent in args['children']:
                raise Blocked('物体不能作为自己的父对象。')
    elif tool == 'manage_groups':
        group = args.get('group') or args.get('name')
        if action in ('create', 'attach', 'detach'):
            _target_names(selected, names)
        if action in ('ungroup', 'open', 'close', 'attach') or (action == 'detach' and group):
            _target_names(selected, [group])
        if action == 'create' and group and not _valid_name(group):
            raise Blocked('群组名称无效。')
        if action not in ('create', 'ungroup', 'open', 'close', 'attach', 'detach'):
            raise Blocked('请选择有效的群组操作。')
    elif tool == 'manage_layers':
        if action == 'add_objects':
            if args.get('pattern') or not _valid_name(args.get('layer') or args.get('name')):
                raise Blocked('请指定图层名称及所选物体的唯一名称。')
            _target_names(selected, names)
        elif action != 'list' and not _valid_name(args.get('name') or args.get('layer')):
            raise Blocked('请指定图层名称。')
    elif tool in ('create_texture_map', 'set_texture_map_properties'):
        variable = args.get('global_var') or ''
        if not isinstance(variable, str) or not _TEXTURE_VARIABLE.fullmatch(variable):
            raise Blocked('贴图变量请使用 jg_ 开头的唯一标识，例如 jg_PanelColor。')
        if tool == 'create_texture_map' and not args.get('map_class'):
            raise Blocked('请指定有效的贴图类型。')
        if args.get('properties') or tool == 'set_texture_map_properties':
            _property_values(args.get('properties'))
    elif tool == 'create_material_from_textures':
        if args.get('assign_to'):
            _target_names(selected, args['assign_to'])
        _texture_directory(args.get('texture_folder'))
    elif tool == 'smart_import':
        if args.get('recursive', True):
            raise Blocked('请指定要导入的具体素材目录，并传 recursive=false。')
        _texture_directory(args.get('folder'))
        if args.get('texture_folder'):
            _texture_directory(args['texture_folder'])
    return True
