# SPDX-License-Identifier: Apache-2.0
"""Index just the model directories chosen in the native desktop settings."""
import ctypes
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import stat
from time import time


TARGETS = {'max': ['max3d'], 'skp': ['sketchup'], 'blend': ['blender'],
           'fbx': ['max3d', 'blender'], 'obj': ['max3d', 'blender'],
           'glb': ['blender'], 'gltf': ['blender']}
TEXTURES = {'.jpg', '.jpeg', '.png', '.bmp', '.tga', '.tif', '.tiff', '.exr', '.hdr', '.webp', '.dds'}


def data_directory():
    return Path(os.environ['JG_ASSET_DATA']) if 'JG_ASSET_DATA' in os.environ else (
        Path(os.environ['LOCALAPPDATA']) / 'JiguangModeling' / 'data')


def local_path(path):
    value = Path(path)
    if (not value.is_absolute() or len(value.drive) != 2 or ':' in str(value)[2:] or '..' in value.parts
            or value == Path(value.anchor) or ctypes.windll.kernel32.GetDriveTypeW(value.anchor) not in (2, 3, 5, 6)):
        raise ValueError('请使用本机普通文件夹，不能使用整盘或网络路径。')
    for part in (*reversed(value.parents), value):
        if part.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError('素材库不跟随链接或目录联接。')
    return value.resolve(strict=True)


def roots():
    try:
        raw = json.loads((data_directory() / 'asset-roots.json').read_text(encoding='utf-8-sig'))
    except FileNotFoundError:
        return []
    if not isinstance(raw, list) or len(raw) > 32 or not all(isinstance(item, str) for item in raw):
        raise ValueError('请重新设置素材库目录。')
    result = []
    for item in raw:
        try:
            folder = local_path(item)
            if folder.is_dir() and folder not in result:
                result.append(folder)
        except (OSError, ValueError):
            continue
    return sorted(result, key=lambda path: len(path.parts))


def require_directory(path):
    folder = local_path(path)
    if not folder.is_dir() or not any(folder.is_relative_to(root) for root in roots()):
        raise ValueError('请在「选择软件场景 → 素材库目录」添加该素材所在的文件夹。')
    return folder


def require_asset(path, extensions):
    file = local_path(path)
    require_directory(file.parent)
    if not file.is_file() or file.suffix.lower() not in extensions:
        raise ValueError('素材文件不存在或格式不匹配。')
    return file


def texture_files(folder):
    """Inspect direct siblings and one level of maps/textures, never the whole library."""
    folder = require_directory(folder)
    for base in (folder, folder / 'maps', folder / 'textures'):
        if not base.is_dir() or base.is_junction() or base.is_symlink():
            continue
        for path in base.iterdir():
            if path.suffix.lower() in TEXTURES and path.is_file() and not path.is_symlink():
                yield path


def _db():
    folder = data_directory()
    folder.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(folder / 'assets.db', timeout=30)
    connection.row_factory = sqlite3.Row
    connection.executescript("""
        CREATE TABLE IF NOT EXISTS assets (
          asset_id TEXT UNIQUE, path TEXT, name TEXT, category TEXT, format TEXT,
          size INTEGER, modified INTEGER, preview TEXT, texture_dirs TEXT, keywords TEXT);
        CREATE VIRTUAL TABLE IF NOT EXISTS search USING fts5(keywords, tokenize='trigram');
        CREATE TRIGGER IF NOT EXISTS asset_add AFTER INSERT ON assets BEGIN
          INSERT INTO search(rowid,keywords) VALUES(new.rowid,new.keywords);
        END;
        CREATE TRIGGER IF NOT EXISTS asset_remove AFTER DELETE ON assets BEGIN
          DELETE FROM search WHERE rowid=old.rowid;
        END;
        CREATE TRIGGER IF NOT EXISTS asset_change AFTER UPDATE OF keywords ON assets
          WHEN new.keywords!=old.keywords BEGIN
          UPDATE search SET keywords=new.keywords WHERE rowid=new.rowid;
        END;
        CREATE TABLE IF NOT EXISTS scans (roots TEXT PRIMARY KEY, finished REAL);
    """)
    return connection


def _index(db, folders, force):
    config = json.dumps([str(path) for path in folders])
    db.execute('BEGIN IMMEDIATE')
    recent = db.execute('SELECT finished FROM scans WHERE roots=?', (config,)).fetchone()
    if not force and recent and 0 <= time() - recent[0] < 30:
        db.commit()
        return
    db.execute('CREATE TEMP TABLE seen (id TEXT PRIMARY KEY)')
    for root in folders:
        if any(root != other and root.is_relative_to(other) for other in folders):
            continue
        for folder, dirs, files in root.walk():
            dirs[:] = [d for d in dirs if not (folder / d).is_junction() and not (folder / d).is_symlink()]
            previews = {f.lower(): f for f in files if Path(f).suffix.lower() in ('.jpg', '.png', '.jpeg')}
            single_preview = next(iter(previews.values())) if len(previews) == 1 else None
            if single_preview and (Path(single_preview).stem not in ('效果图', '预览图', '缩略图', '封面')
                                   or sum(Path(f).suffix[1:].lower() in TARGETS for f in files) != 1):
                single_preview = None
            maps = [str(folder / d) for d in dirs if d.lower() in ('maps', 'textures')]
            for filename in files:
                path = folder / filename
                fmt = path.suffix[1:].lower()
                if fmt not in TARGETS:
                    continue
                try:
                    info = path.lstat()
                except OSError:
                    continue
                if info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT or not stat.S_ISREG(info.st_mode):
                    continue
                asset_id = sha256(str(path).casefold().encode()).hexdigest()[:32]
                db.execute('INSERT OR IGNORE INTO seen VALUES(?)', (asset_id,))
                candidates = (stem + ext for stem in (path.stem.lower(), filename.lower(), 'preview', 'cover')
                              for ext in ('.jpg', '.png', '.jpeg'))
                thumb = next((previews[k] for k in candidates if k in previews), single_preview)
                preview = str(folder / thumb) if thumb and not (folder / thumb).is_symlink() else None
                category = folder.relative_to(root.parent).as_posix()
                db.execute("""INSERT INTO assets VALUES(?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(asset_id) DO UPDATE SET size=excluded.size, modified=excluded.modified,
                      preview=excluded.preview, texture_dirs=excluded.texture_dirs, category=excluded.category,
                      path=excluded.path, name=excluded.name, keywords=excluded.keywords
                    WHERE assets.modified!=excluded.modified OR assets.size!=excluded.size OR
                      assets.preview IS NOT excluded.preview OR assets.texture_dirs!=excluded.texture_dirs OR
                      assets.path!=excluded.path OR assets.category!=excluded.category""",
                    (asset_id, str(path), path.stem, category, fmt, info.st_size, info.st_mtime_ns,
                     preview, json.dumps(maps), (category + '/' + path.stem).casefold()))
    db.execute('DELETE FROM assets WHERE asset_id NOT IN (SELECT id FROM seen)')
    db.execute('DELETE FROM scans')
    db.execute('INSERT INTO scans VALUES(?,?)', (config, time()))
    db.commit()


def _preview(row, folder):
    if row['preview']:
        try:
            path = local_path(row['preview'])
            if path.parent == folder and path.is_file() and path.suffix.lower() in ('.png', '.jpg', '.jpeg'):
                return str(path)
        except (OSError, ValueError):
            pass


def asset_search(query: str, formats: list[str] | None = None, limit: int = 20, refresh: bool = False) -> dict:
    """按目录和名称搜索本机素材。空查询列出素材，refresh=true 立即增量更新索引。"""
    if not 1 <= limit <= 100 or len(query) > 256 or len(query.split()) > 16:
        raise ValueError('查询最多 256 字、16 个关键词，返回数为 1 至 100。')
    allowed = sorted({fmt.lower().lstrip('.') for fmt in formats} if formats else TARGETS)
    if not set(allowed) <= TARGETS.keys():
        raise ValueError('不支持该素材格式。')
    folders = roots()
    db = _db()
    try:
        _index(db, folders, refresh)
        if not folders:
            return dict(items=[], message='请先在「选择软件场景 → 素材库目录」添加可用的本地目录。')
        terms = query.casefold().split()
        clauses = ['format IN (' + ','.join('?' for _ in allowed) + ')']
        params = list(allowed)
        for term in terms:
            if len(term) >= 3:
                clauses.append('rowid IN (SELECT rowid FROM search WHERE search MATCH ?)')
                params.append('"' + term.replace('"', '""') + '"')
            else:
                clauses.append('instr(keywords, ?) > 0')
                params.append(term)
        rows = db.execute('SELECT asset_id,name,category,format,size,preview,path FROM assets WHERE '
                          + ' AND '.join(clauses) + ' ORDER BY name,asset_id LIMIT ?', [*params, limit])
        items = []
        for row in rows:
            try:
                path = local_path(row['path'])
            except (OSError, ValueError):
                continue
            if not any(path.is_relative_to(root) for root in folders):
                continue
            item = dict(row)
            del item['path']
            item['preview'] = _preview(row, path.parent)
            items.append(item)
        return dict(items=items)
    finally:
        db.close()


def asset_inspect(asset_id: str) -> dict:
    """核对素材绝对路径、同目录贴图清单与可用的建模软件。"""
    db = _db()
    try:
        row = db.execute('SELECT * FROM assets WHERE asset_id=?', (asset_id,)).fetchone()
    finally:
        db.close()
    if not row:
        raise ValueError('素材未收录，请刷新素材搜索。')
    path = require_asset(row['path'], ('.' + row['format'],))
    textures = []
    for texture in texture_files(path.parent):
        if str(texture) != row['preview']:
            textures.append(str(texture))
            if len(textures) > 500:
                break
    return dict(asset_id=asset_id, path=str(path), name=row['name'], format=row['format'],
                size=path.stat().st_size, preview=_preview(row, path.parent), category=row['category'],
                texture_dirs=[str(d) for d in path.parent.iterdir() if d.name.lower() in ('maps', 'textures')
                              and not d.is_symlink() and not d.is_junction() and d.is_dir()], textures=textures[:500],
                truncated=len(textures) > 500, targets=TARGETS[row['format']])


if __name__ == '__main__':
    from mcp.server.fastmcp import FastMCP
    mcp = FastMCP('asset-library')
    mcp.add_tool(asset_search)
    mcp.add_tool(asset_inspect)
    mcp.run()
