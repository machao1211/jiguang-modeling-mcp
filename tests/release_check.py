# SPDX-License-Identifier: Apache-2.0
"""Offline release-content checks; no network or host applications are used."""
import ast
import json
from pathlib import Path
import re
import sys


if __name__ == '__main__':
    root = Path(__file__).resolve().parents[1]
    forbidden_extensions = {'.exe', '.dll', '.pyd', '.whl', '.zip', '.rbz', '.pyc', '.pyo'}
    literals = ['jiguang' + 'api.top', 'new' + '-api', 'Quantum' + 'Nous']
    code_only_literals = ['jiguang' + 'ch.top']
    patterns = {
        'personal_path': re.compile(r'(?i)(?:[c]:[\\/]users[\\/]|[de]:[\\/])'),
        'private_address': re.compile(r'(?<![\d.])(?:10(?:\.\d{1,3}){3}|192\.168(?:\.\d{1,3}){2}|172\.(?:1[6-9]|2\d|3[01])(?:\.\d{1,3}){2})(?![\d.])'),
        'credential': re.compile('(?:s' + r'k-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|-----BEGIN [A-Z ]*PRIVATE KEY-----|' + 'desktop' + r'-[A-Za-z0-9_-]{20,})'),
    }
    findings = []
    files = sorted(
        p for p in root.rglob('*')
        if p.is_file() and '.git' not in p.relative_to(root).parts
    )
    python_count = 0
    for path in files:
        name = path.relative_to(root).as_posix()
        if path.is_symlink() or path.suffix.lower() in forbidden_extensions:
            findings.append(dict(file=name, check='forbidden_file'))
        data = path.read_bytes()
        try:
            text = data.decode('utf-8')
        except UnicodeDecodeError:
            findings.append(dict(file=name, check='non_text_content'))
            continue
        if b'\0' in data or data.startswith((b'MZ', b'PK\x03\x04')):
            findings.append(dict(file=name, check='binary_content'))
        active_literals = literals if name == 'README.md' else literals + code_only_literals
        for line_number, line in enumerate(text.splitlines(), 1):
            if any(value.casefold() in line.casefold() for value in active_literals):
                findings.append(dict(file=name, line=line_number, check='private_identifier'))
            for check, pattern in patterns.items():
                if pattern.search(line):
                    findings.append(dict(file=name, line=line_number, check=check))
        if path.suffix == '.py':
            python_count += 1
            try:
                ast.parse(text, filename=name)
            except SyntaxError as error:
                findings.append(dict(file=name, line=error.lineno, check='python_syntax'))
    report = dict(files=len(files), python_files=python_count, findings=findings,
                  binary_files=sum(p.suffix.lower() in forbidden_extensions for p in files),
                  scope='UTF-8 text, extension/magic, known private identifiers/paths, credential patterns, Python AST',
                  limitation='Known-pattern content checks do not establish copyright or absence of every possible secret.')
    (root / 'release-check.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False, indent=2))
    raise SystemExit(bool(findings))
