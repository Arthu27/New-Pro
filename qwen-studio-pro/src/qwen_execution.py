"""Execution admission and evidence evaluation. No host-process fallback."""

import hashlib
import json
from pathlib import PurePosixPath


def blocked_execution(paths):
    files = [PurePosixPath(path) for path in paths]
    suffixes = {file.suffix.lower() for file in files}
    markers = {'package.json': 'javascript', 'tsconfig.json': 'typescript', 'pyproject.toml': 'python'}
    detected = {markers[file.name.lower()] for file in files if file.name.lower() in markers}
    profiles = {
        'python': {'.py', '.pyw'}, 'javascript': {'.js', '.cjs', '.mjs', '.jsx'},
        'typescript': {'.ts', '.tsx', '.cts', '.mts'}, 'dotnet': {'.cs', '.csproj', '.sln'},
    }
    return {
        'status': 'BLOCKED', 'checks_run': 0,
        'profiles': [name for name, extensions in profiles.items() if suffixes & extensions or name in detected],
        'reason': 'Нет аттестованного локального исполнителя с изоляцией файлов и сети, лимитами и контролем потомков.',
    }


def candidate_digest(files):
    manifest = [[path, hashlib.sha256(text.encode('utf-8')).hexdigest()] for path, text in sorted(files.items())]
    return hashlib.sha256(json.dumps(manifest, ensure_ascii=True, separators=(',', ':')).encode()).hexdigest()


def evidence_scope(baseline, changes, criteria):
    before = {path: hashlib.sha256(data).hexdigest() for path, data in baseline.items()}
    after = {**before, **{path: hashlib.sha256(text.encode()).hexdigest() for path, text in changes.items()}}
    return {'baseline': candidate_digest(before), 'tree': candidate_digest(after), 'criteria': candidate_digest(criteria)}


def quality_gate(static, architecture, runtime, requirements=None, *, expected_digest=None, expected_scope=None):
    reports = {'static': static, 'architecture': architecture, 'execution': runtime, 'requirements': requirements}
    checks = {}
    for name, report in reports.items():
        status = (report or {}).get('status', 'NOT RUN')
        if status == 'PASS' and (
                expected_digest and report.get('candidate_sha256') != expected_digest
                or expected_scope and report.get('scope') != expected_scope):
            status = 'STALE'
        checks[name] = status
    status = 'INCOMPLETE'
    if any(value in ('FAIL', 'TIMEOUT') for value in checks.values()):
        status = 'FAIL'
    elif all(value == 'PASS' for value in checks.values()):
        status = 'PASS'
    return {'status': status, 'checks': checks, 'candidate_sha256': expected_digest, 'scope': expected_scope}
