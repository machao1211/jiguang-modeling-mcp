# SPDX-License-Identifier: Apache-2.0
"""Resolve local CAD files and cache read-only DWG conversion results."""

from dataclasses import dataclass
from hashlib import file_digest
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory

from ezdxf.lldxf.validator import is_binary_dxf_file, is_dxf_file


MAX_SOURCE_BYTES = 512 * 1024 * 1024
MAX_DXF_BYTES = 768 * 1024 * 1024
DXF_SCRIPT = '_.FILEDIA\n0\n_.CMDDIA\n0\n_.DXFOUT\nresult.dxf\n16\n_.QUIT\n_N\n'


@dataclass(frozen=True)
class CadSource:
    original: Path
    dxf: Path
    digest: str
    directory: Path
    stamp: tuple[int, int, int, int]


def file_stamp(file: Path) -> tuple[int, int, int, int]:
    status = file.stat()
    return status.st_size, status.st_mtime_ns, status.st_ctime_ns, status.st_ino


def source_file(path: str) -> Path:
    try:
        given = Path(path)
        if not given.is_absolute() or given.suffix.casefold() not in ('.dwg', '.dxf'):
            raise ValueError('请提供 DWG 或 DXF 图纸的绝对路径。')
        file = given.resolve(strict=True)
        if not file.is_file() or file.suffix.casefold() != given.suffix.casefold():
            raise ValueError('路径必须指向可读取的 DWG 或 DXF 文件。')
        if not 0 < file.stat().st_size <= MAX_SOURCE_BYTES:
            raise ValueError('仅支持 512 MiB 以内的非空 CAD 文件。')
        return file
    except OSError as exc:
        raise ValueError('无法读取 CAD 图纸，请核对路径和访问权限。') from exc


def cache_root() -> Path:
    configured = os.environ.get('JG_CAD_CACHE')
    if configured:
        return Path(configured)
    local = Path(os.environ.get('LOCALAPPDATA') or Path.home() / 'AppData' / 'Local')
    return local / 'JiguangModeling' / 'cache' / 'cad'


def installed_converters():
    programs = {Path(os.environ[key]) for key in ('ProgramW6432', 'ProgramFiles', 'ProgramFiles(x86)')
                if os.name == 'nt' and os.environ.get(key)}
    for root in sorted(programs):
        yield from (
            ('AutoCAD', executable)
            for executable in sorted((root / 'Autodesk').glob('AutoCAD */accoreconsole.exe'), reverse=True)
        )
    configured = os.environ.get('JG_CAD_ODA')
    if configured:
        oda = Path(configured)
        if oda.is_absolute() and oda.is_file() and oda.name.casefold() in ('odafileconverter.exe', 'odafileconverter'):
            yield 'ODA', oda
    for root in sorted(programs):
        for vendor in ('ODA', 'Open Design Alliance'):
            yield from (
                ('ODA', executable)
                for executable in sorted((root / vendor).glob('*/ODAFileConverter.exe'), reverse=True)
            )
    on_path = shutil.which('ODAFileConverter')
    if on_path:
        yield 'ODA', Path(on_path)


def run_converter(kind: str, exe: Path, staged: Path, work: Path) -> Path:
    if kind == 'AutoCAD':
        script = work / 'convert.scr'
        script.write_text(DXF_SCRIPT, encoding='ascii')
        output = work / 'result.dxf'
        args = [str(exe), '/i', str(staged), '/s', str(script), '/l', 'en-US',
                '/isolate', 'JiguangCADReader', str(work / 'profile'), '/safemode']
    else:
        output = work / 'out' / 'drawing.dxf'
        output.parent.mkdir(exist_ok=True)
        args = [str(exe), str(staged.parent), str(output.parent), 'ACAD2018', 'DXF', '0', '0', 'drawing.dwg']

    # Commands and filenames in the script are fixed. The converter opens only a
    # private staging copy and writes into the cache working directory.
    subprocess.run(args, cwd=work, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, check=True, timeout=150,
                   creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if not valid_conversion(output):
        raise ValueError('转换器没有生成可读取的 DXF。')
    return output


def valid_conversion(file: Path) -> bool:
    return (file.is_file() and 0 < file.stat().st_size <= MAX_DXF_BYTES
            and (is_binary_dxf_file(file) or is_dxf_file(file)))


def convert_dwg(original: Path, directory: Path, digest: str) -> Path:
    dxf = directory / 'drawing.dxf'
    if valid_conversion(dxf):
        return dxf
    candidates = list(dict.fromkeys(installed_converters()))
    if not candidates:
        raise ValueError('未找到 AutoCAD Core Console 或 ODA File Converter。请提供 DXF，或在本机配置已安装的转换器。')
    failures = []
    for kind, executable in candidates:
        with TemporaryDirectory(prefix='convert-', dir=directory) as name:
            work = Path(name)
            staged = work / 'input' / 'drawing.dwg'
            staged.parent.mkdir()
            shutil.copyfile(original, staged)
            with staged.open('rb') as stream:
                if file_digest(stream, 'sha256').hexdigest() != digest:
                    raise ValueError('DWG 在读取时已变化，请重新读取。')
            try:
                converted = run_converter(kind, executable, staged, work)
                os.replace(converted, dxf)
                return dxf
            except subprocess.TimeoutExpired:
                failures.append(f'{kind} 转换超时')
            except subprocess.CalledProcessError as exc:
                failures.append(f'{kind} 退出码 {exc.returncode}')
            except (OSError, ValueError):
                failures.append(f'{kind} 未生成可读取的 DXF')
    raise ValueError(f'无法转换 DWG（{"，".join(failures)}）。可在制图软件中导出 DXF 后读取。')


def cad_source(original: Path, stamp: tuple[int, int, int, int], cache: Path) -> CadSource:
    with original.open('rb') as stream:
        digest = file_digest(stream, 'sha256').hexdigest()
    if file_stamp(original) != stamp:
        raise ValueError('CAD 文件在读取时已变化，请重新读取。')
    directory = cache / digest
    directory.mkdir(parents=True, exist_ok=True)
    dxf = convert_dwg(original, directory, digest) if original.suffix.casefold() == '.dwg' else original
    return CadSource(original, dxf, digest, directory, stamp)
