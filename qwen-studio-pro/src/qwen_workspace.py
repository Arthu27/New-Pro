"""Explorer views over the shared Windows read-only project."""

import re
import time
from pathlib import Path

from qwen_workspace_access import AccessError as BrowseError, MAX_DIR_ITEMS

MAX_BYTES = 256 * 1024
MAX_LINES = 4000
MAX_LINE_LENGTH = 4000
PAGE_SIZE = 200
FILE_LIMIT = 240
RESULT_LIMIT = 80

LANGUAGES = {
    '.py': 'python', '.pyi': 'python', '.js': 'javascript', '.jsx': 'javascript',
    '.mjs': 'javascript', '.cjs': 'javascript', '.ts': 'typescript', '.tsx': 'typescript',
    '.mts': 'typescript', '.cts': 'typescript', '.json': 'json', '.jsonc': 'json',
    '.html': 'markup', '.htm': 'markup', '.xml': 'markup', '.vue': 'markup',
    '.svelte': 'markup', '.css': 'css', '.scss': 'css', '.less': 'css',
    '.md': 'markdown', '.rst': 'text', '.txt': 'text', '.yml': 'yaml', '.yaml': 'yaml',
    '.toml': 'toml', '.ps1': 'powershell', '.psm1': 'powershell', '.sh': 'shell',
    '.bat': 'shell', '.cmd': 'shell', '.c': 'c', '.h': 'c', '.cpp': 'cpp',
    '.hpp': 'cpp', '.cs': 'csharp', '.java': 'java', '.kt': 'kotlin', '.go': 'go',
    '.rs': 'rust', '.rb': 'ruby', '.php': 'php', '.sql': 'sql', '.swift': 'swift',
}
SPECIAL_NAMES = {'dockerfile': 'shell', 'makefile': 'shell', 'license': 'text', 'readme': 'markdown'}
def language(name):
    folded = name.casefold()
    return SPECIAL_NAMES.get(folded) or LANGUAGES.get(Path(folded).suffix)


def list_entries(project, relative):
    result = project.list_folder(relative, allow_file=language, max_file_bytes=MAX_BYTES)
    entries = [{'name': row.name, 'kind': 'directory' if row.directory else 'file', 'path': row.path}
               for row in result.entries]
    return entries, result.truncated


def read_source(project, relative):
    source = project.read(relative, allow_file=language, max_bytes=MAX_BYTES)
    text = source.text.replace('\r\n', '\n').replace('\r', '\n')
    lines = text.split('\n')
    if len(lines) > MAX_LINES or any(len(line) > MAX_LINE_LENGTH for line in lines):
        raise BrowseError('Размер файла выходит за пределы просмотра.')
    return {'path': relative, 'language': language(relative.rsplit('/', 1)[-1]), 'text': text}


def search(project, query, mode):
    query = query.strip().casefold()
    if not 1 <= len(query) <= 120 or any(ord(char) < 32 for char in query) or mode not in ('name', 'text'):
        raise BrowseError('Введите запрос длиной до 120 символов.')
    results, pending = [], ['']
    scanned = directories = 0
    truncated = False
    deadline = time.monotonic() + 3
    while pending:
        if directories >= 100 or time.monotonic() >= deadline:
            truncated = True
            break
        relative = pending.pop()
        directories += 1
        try:
            entries, limited = list_entries(project, relative)
        except (BrowseError, OSError):
            if not relative:
                raise
            continue
        truncated |= limited
        for entry in entries:
            path = entry['path']
            if entry['kind'] == 'directory':
                pending.append(path)
                continue
            if scanned >= FILE_LIMIT or time.monotonic() >= deadline:
                return {'results': results, 'truncated': True}
            scanned += 1
            if mode == 'name':
                if query in path.casefold():
                    results.append({'path': path})
            else:
                try:
                    source = read_source(project, path)
                except (BrowseError, OSError):
                    continue
                for number, line in enumerate(source['text'].split('\n'), 1):
                    start = line.casefold().find(query)
                    if start >= 0:
                        preview = line[max(0, start - 50):start + 150].strip()
                        results.append({'path': path, 'line': number, 'preview': preview})
                        if len(results) >= RESULT_LIMIT:
                            break
            if len(results) >= RESULT_LIMIT:
                return {'results': results, 'truncated': True}
    return {'results': results, 'truncated': truncated}


def browse(project, route, args):
    if route == 'search':
        return search(project, args.get('q', ''), args.get('mode', 'name'))
    relative = args.get('path', '')
    if route == 'file':
        return read_source(project, relative)
    offset = args.get('offset', '0')
    if not re.fullmatch(r'[0-9]{1,4}', offset) or int(offset) >= MAX_DIR_ITEMS:
        raise BrowseError('Недопустимая страница папки.')
    start = int(offset)
    entries, truncated = list_entries(project, relative)
    end = start + PAGE_SIZE
    return {'entries': entries[start:end], 'next': end if end < len(entries) else None,
            'truncated': truncated}
