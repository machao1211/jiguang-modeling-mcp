# SPDX-License-Identifier: Apache-2.0
"""Import locally computed triangle meshes into the selected 3ds Max scene."""
from dataclasses import dataclass
import json
from pathlib import Path

from maxmcp import server
from max_batch import (MAX_COORDINATE, MAX_OBJECTS, batch_approval, batch_approval_error,
                       batch_maxscript, batch_name_key, submit_batch)
from scene_guard import Scene


MAX_FILE_BYTES = 512 * 1024
# Reserve room for scene checks, the JSON request envelope and protocol metadata.
MAX_MESH_DATA_BYTES = 96 * 1024
MAX_VERTICES = 6_000
MAX_FACES = 12_000
Point = tuple[float, float, float]
Triangle = tuple[int, int, int]


@dataclass(frozen=True)
class MeshSpec:
    name: str
    vertices: tuple[Point, ...]
    faces: tuple[Triangle, ...]
    uvs: tuple[Point, ...]
    color: tuple[int, int, int] | None
    curved_faces: tuple[int, ...]


def _point(value, size, prefix):
    if (not isinstance(value, list) or len(value) != size
            or any(type(component) not in (int, float)
                   or not -MAX_COORDINATE <= component <= MAX_COORDINATE for component in value)):
        raise ValueError(f'{prefix}需要 {size} 个绝对值不超过 {MAX_COORDINATE} 的有限数字。')
    return tuple(round(component, 6) for component in value)


def _mesh_data(meshes):
    def points(values):
        return '#(' + ',\n'.join(
            '[' + ','.join(f'{axis:.6f}'.rstrip('0').rstrip('.') for axis in point) + ']'
            for point in values
        ) + ')'

    specs = []
    for mesh in meshes:
        color = 'undefined' if mesh.color is None else '(color {} {} {})'.format(*mesh.color)
        curved = '#(' + ','.join(map(str, mesh.curved_faces)) + ')'
        specs.append(f'#("{mesh.name}",{points(mesh.vertices)},{points(mesh.faces)},{points(mesh.uvs)},{color},{curved})')
    return '#(' + ',\n'.join(specs) + ')'


def validate_mesh_batch(path: str) -> tuple[MeshSpec, ...]:
    """Read and validate a bounded local JSON file before the scene guard approves an edit."""
    if not isinstance(path, str) or not path or '\0' in path:
        raise ValueError('请提供本地网格 JSON 文件的绝对路径。')
    source = Path(path)
    if (not source.is_absolute() or source.drive.startswith(('/', '\\'))
            or ':' in str(source)[len(source.drive):] or source.suffix.lower() != '.json'):
        raise ValueError('请提供本地网格 JSON 文件的绝对路径。')
    try:
        source = source.resolve(strict=True)
        if (source.drive.startswith(('/', '\\')) or not source.is_file()
                or source.suffix.lower() != '.json'):
            raise ValueError('路径必须指向本地普通 JSON 文件。')
        with source.open('rb') as stream:
            raw = stream.read(MAX_FILE_BYTES + 1)
    except (OSError, RuntimeError) as exc:
        raise ValueError('无法读取网格 JSON 文件，请检查路径和访问权限。') from exc
    if len(raw) > MAX_FILE_BYTES:
        raise ValueError('网格 JSON 文件超过 512 KiB，请拆分批次。')
    try:
        batch = json.loads(raw.decode('utf-8-sig'))
    except (ValueError, RecursionError) as exc:
        raise ValueError('网格文件须为有效的 UTF-8 JSON。') from exc
    if (not isinstance(batch, dict) or batch.keys() != {'meshes'}
            or not isinstance(batch['meshes'], list) or not 1 <= len(batch['meshes']) <= MAX_OBJECTS):
        raise ValueError(f'网格文件须包含 meshes 数组，每批 1 至 {MAX_OBJECTS} 个网格。')

    meshes, names = [], set()
    vertex_count = face_count = 0
    for index, entry in enumerate(batch['meshes'], 1):
        prefix = f'第 {index} 个网格'
        if (not isinstance(entry, dict) or not {'name', 'vertices', 'faces'} <= entry.keys()
                or not entry.keys() <= {'name', 'vertices', 'faces', 'uvs', 'color', 'curved_faces'}):
            raise ValueError(f'{prefix}需要 name、vertices、faces，可选 uvs、color 和 curved_faces。')
        name = entry['name']
        key = batch_name_key(name, prefix)
        if key in names:
            raise ValueError(f'{prefix}的名称与同批其他网格重名。')
        names.add(key)
        vertices = entry['vertices']
        faces = entry['faces']
        if not isinstance(vertices, list) or len(vertices) < 3 or not isinstance(faces, list) or not faces:
            raise ValueError(f'{prefix}至少需要 3 个顶点和 1 个三角面。')
        vertex_count += len(vertices)
        face_count += len(faces)
        if vertex_count > MAX_VERTICES or face_count > MAX_FACES:
            raise ValueError(f'单批最多 {MAX_VERTICES} 个顶点和 {MAX_FACES} 个三角面，请拆分批次。')
        vertices = tuple(_point(point, 3, f'{prefix}的顶点') for point in vertices)
        # Validate the same six decimal places represented in the MaxScript literals.
        grid = tuple(tuple(round(coordinate * 1_000_000) for coordinate in point) for point in vertices)
        triangles = []
        for face in faces:
            if (not isinstance(face, list) or len(face) != 3
                    or any(type(vertex) is not int or not 1 <= vertex <= len(vertices) for vertex in face)
                    or len(set(face)) != 3):
                raise ValueError(f'{prefix}的三角面需要 3 个不同的有效顶点序号，顶点从 1 开始。')
            a, b, c = (grid[vertex - 1] for vertex in face)
            ab_x, ab_y, ab_z = (end - start for start, end in zip(a, b))
            ac_x, ac_y, ac_z = (end - start for start, end in zip(a, c))
            if not any((ab_y * ac_z - ab_z * ac_y,
                        ab_z * ac_x - ab_x * ac_z,
                        ab_x * ac_y - ab_y * ac_x)):
                raise ValueError(f'{prefix}包含零面积三角面，请排查重合或共线顶点。')
            triangles.append(tuple(face))
        uvs = ()
        if 'uvs' in entry:
            if not isinstance(entry['uvs'], list) or len(entry['uvs']) != len(vertices):
                raise ValueError(f'{prefix}的 uvs 须与顶点一一对应。')
            uvs = tuple((*_point(uv, 2, f'{prefix}的 UV 坐标'), 0) for uv in entry['uvs'])
        color = None
        if 'color' in entry:
            rgb = entry['color']
            if (not isinstance(rgb, list) or len(rgb) != 3
                    or any(type(channel) is not int or not 0 <= channel <= 255 for channel in rgb)):
                raise ValueError(f'{prefix}的显示颜色需要 3 个 0–255 的整数。')
            color = tuple(rgb)
        curved = entry.get('curved_faces', [])
        if (not isinstance(curved, list) or len(curved) > len(faces)
                or any(type(i) is not int or not 1 <= i <= len(faces) for i in curved)
                or len(set(curved)) != len(curved)):
            raise ValueError(f'{prefix}的 curved_faces 只能包含从 1 开始、不重复的有效弧面序号。')
        meshes.append(MeshSpec(name, vertices, tuple(triangles), uvs, color, tuple(curved)))

    if len(json.dumps(_mesh_data(meshes), ensure_ascii=True).encode('ascii')) > MAX_MESH_DATA_BYTES:
        raise ValueError('本批网格数据超过 96 KiB，请拆分后重新提交。')
    return tuple(meshes)


def _maxscript(meshes: tuple[MeshSpec, ...], scene: Scene) -> str:
    constructor = """local node = mesh name:batchName vertices:(batchSpec[2]) faces:(batchSpec[3])
                                    if (isValidNode node) and node.name == batchName do (
                                        for j = 1 to batchSpec[3].count do setFaceSmoothGroup node j 0
                                        for j in batchSpec[6] do setFaceSmoothGroup node j 1
                                        local meshUVs = batchSpec[4]
                                        if meshUVs.count > 0 do (
                                            setNumTVerts node meshUVs.count
                                            buildTVFaces node
                                            for j = 1 to meshUVs.count do setTVert node j meshUVs[j]
                                            for j = 1 to batchSpec[3].count do setTVFace node j batchSpec[3][j]
                                        )
                                        if batchSpec[5] != undefined do node.wirecolor = batchSpec[5]
                                        update node
                                        if node.numverts == batchSpec[2].count and node.numfaces == batchSpec[3].count do (
                                            append batchNodes node
                                        )
                                    )"""
    return batch_maxscript(_mesh_data(meshes), scene, constructor, name_index=1, undo_title='JG Create Mesh Batch')


def create_mesh_batch(path: str) -> str:
    """从本地 Python 生成的 UTF-8 网格 JSON 绝对路径批量创建 Max 三角网格。

    文件格式为 {"meshes":[{"name":"曲面","vertices":[[0,0,0],[1,0,0],[0,1,0]],
    "faces":[[1,2,3]],"uvs":[[0,0],[1,0],[0,1]],"color":[180,180,180]}]}。
    顶点坐标使用 Max 系统单位，三角面序号从 1 开始。uvs 和显示 color 均可省略。
    默认不平滑。只有真实连续弧面可用 curved_faces 指定三角面序号，端盖、折边和平面不选。
    每批最多 12 个网格。检查 complete、created、remaining 和场景复核结果。
    """
    client = server.client
    approval = batch_approval('create_mesh_batch', client)
    if not approval or len(approval) != 3:
        return batch_approval_error([])
    # The guard already validated the file and bound its data to this scene edit.
    _, scene, meshes = approval
    return submit_batch(client, _maxscript(meshes, scene), [mesh.name for mesh in meshes])
