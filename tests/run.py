# SPDX-License-Identifier: Apache-2.0
"""Run independent tests in separate interpreters and keep evidence path-free."""
import importlib.metadata
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter


if __name__ == '__main__':
    root = Path(__file__).resolve().parents[1]
    started = perf_counter()
    results = []
    runtime = root / '.runtime'
    runtime.mkdir(exist_ok=True)
    try:
        with TemporaryDirectory(dir=runtime) as scratch:
            env = {**os.environ, 'TEMP': scratch, 'TMP': scratch, 'PYTHONDONTWRITEBYTECODE': '1'}
            for test in sorted((root / 'tests').glob('test_*.py')):
                tick = perf_counter()
                result = subprocess.run([sys.executable, '-I', '-B', '-X', 'utf8', str(test)], cwd=root,
                                        env=env, text=True, encoding='utf-8', errors='replace',
                                        capture_output=True, timeout=180)
                output = result.stdout + result.stderr
                count = re.search(r'Ran (\d+) tests?', output)
                skipped = re.search(r'skipped=(\d+)', output)
                row = dict(file=test.name, tests=int(count.group(1)) if count else 0,
                           skipped=int(skipped.group(1)) if skipped else 0,
                           ok=result.returncode == 0 and count is not None,
                           seconds=round(perf_counter() - tick, 3))
                results.append(row)
                print(json.dumps(row), flush=True)
                if not row['ok']:
                    print(output, flush=True)
    finally:
        runtime.rmdir()
    report = dict(python=sys.version.split()[0], platform=sys.platform,
                  dependencies={p: importlib.metadata.version(p)
                                for p in ('mcp', 'Pillow', 'pywin32', 'ezdxf', 'pydantic')},
                  results=results, seconds=round(perf_counter() - started, 3),
                  tests=sum(r['tests'] for r in results), skipped=sum(r['skipped'] for r in results),
                  passed=sum(r['tests'] - r['skipped'] for r in results if r['ok']),
                  failed_files=sum(not r['ok'] for r in results))
    (root / 'validation.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({k: report[k] for k in ('tests', 'passed', 'skipped', 'failed_files', 'seconds')}))
    raise SystemExit(bool(report['failed_files']))
