"""Shared Windows project admission and read-only file access."""

import ctypes as ct
import os
import re
import stat
import struct
from contextlib import ExitStack, contextmanager
from ctypes import wintypes as wt
from dataclasses import dataclass
from itertools import islice
from pathlib import Path

SKIP_NAMES = {
    'system32', '$recycle.bin', 'node_modules', 'vendor', 'dist', 'build', 'out', 'target', 'coverage', '__pycache__',
    'venv', 'site-packages', 'bin', 'obj', 'windows', 'windowsapps', 'program files',
    'program files (x86)', 'programdata', 'appdata', 'system volume information',
    'bionictools', 'package-lock.json', 'pnpm-lock.yaml', 'yarn.lock', 'composer.lock',
    'poetry.lock', 'uv.lock', 'pipfile.lock', 'cargo.lock', 'gemfile.lock',
    'ssh', 'certs', 'certificates', 'vault', 'keyring', 'id_rsa', 'id_ed25519',
    'authorized_keys', 'known_hosts', 'kubeconfig', 'serviceaccount', 'auth.json',
    'local.settings.json', 'local.properties', 'wp-config.php',
}
SECRET_NAME = re.compile(
    r'(?:^|[_. -])(?:env|credentials?|secrets?|passwords?|passwd|tokens?|'
    r'(?:api|private|access|signing|session|cookie|encryption)[_. -]?keys?|'
    r'service[_. -]?accounts?)(?:$|[_. -])'
)
SECRET_CONTENT = re.compile(
    r'-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----|'
    r'\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|'
    r'(?:AKIA|ASIA)[A-Z0-9]{16}|xox[baprs]-[A-Za-z0-9-]{10,}|sk-[A-Za-z0-9_-]{20,}|'
    r'AIza[A-Za-z0-9_-]{30,}|eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,})|'
    r'\b(?:[\w-]*(?:password|passwd|secret|(?:access|refresh|auth|bearer|bot)[_-]?token|'
    r'(?:api|private|access|signing|secret|session|cookie|encryption)[_-]?key)|token)["\']?\s*[:=]\s*'
    r'(?:["\'][^"\'\r\n]{1,}["\']|[A-Za-z0-9_/+.-]{8,}(?=[ \t\r\n,;#]|$))|'
    r'[A-Za-z][A-Za-z0-9+.-]*://[^\s/:]+:[^\s/@]+@',
    re.IGNORECASE,
)
INVALID_NAME = re.compile(r'[<>:"/\\|?*~\x00-\x1f\x7f\ud800-\udfff]')
DEVICE_NAME = re.compile(r'^(?:con|prn|aux|nul|clock\$|conin\$|conout\$|com[0-9¹²³]|lpt[0-9¹²³])(?: *\.|$)', re.I)

PROJECT_ID_ENV = 'QDE_WORKSPACE_FILE_ID'
MAX_DEPTH = 16
MAX_DIR_ITEMS = 2000
DRIVE_FIXED = 3
ERROR_FILE_NOT_FOUND = 2
ERROR_PATH_NOT_FOUND = 3
FILE_TYPE_DISK = 1
BROAD_NAMES = {'users', 'desktop', 'documents', 'downloads', 'onedrive', 'temp', 'tmp'}
BINARY_CONTROL = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]')

FILE_SHARE_READ = 1
FILE_SHARE_WRITE = 2
FILE_READ_ATTRIBUTES = 0x80
GENERIC_READ = 0x80000000
OPEN_EXISTING = 3
FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
REPARSE_POINT = stat.FILE_ATTRIBUTE_REPARSE_POINT
DIRECTORY = stat.FILE_ATTRIBUTE_DIRECTORY
EXCLUDED_ATTRIBUTES = REPARSE_POINT | stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_SYSTEM
FILE_FULL_DIRECTORY_INFO = 14
ERROR_NO_MORE_FILES = 18
DIRECTORY_RECORD = struct.Struct('<II6qIII')
INVALID_HANDLE = ct.c_void_p(-1).value


class FileInfo(ct.Structure):
    _fields_ = [
        ('attributes', wt.DWORD), ('created', wt.FILETIME), ('accessed', wt.FILETIME),
        ('written', wt.FILETIME), ('volume', wt.DWORD), ('size_high', wt.DWORD),
        ('size_low', wt.DWORD), ('links', wt.DWORD), ('index_high', wt.DWORD),
        ('index_low', wt.DWORD),
    ]


def windows_api(name, result, *params):
    call = getattr(ct.WinDLL('kernel32', use_last_error=True), name)
    call.restype = result
    call.argtypes = params
    return call


open_handle = windows_api('CreateFileW', wt.HANDLE, wt.LPCWSTR, wt.DWORD, wt.DWORD, wt.LPVOID,
                          wt.DWORD, wt.DWORD, wt.HANDLE)
close_handle = windows_api('CloseHandle', wt.BOOL, wt.HANDLE)
handle_info = windows_api('GetFileInformationByHandle', wt.BOOL, wt.HANDLE, ct.POINTER(FileInfo))
final_path = windows_api('GetFinalPathNameByHandleW', wt.DWORD, wt.HANDLE, wt.LPWSTR, wt.DWORD, wt.DWORD)
drive_type = windows_api('GetDriveTypeW', wt.UINT, wt.LPCWSTR)
directory_info = windows_api('GetFileInformationByHandleEx', wt.BOOL, wt.HANDLE, ct.c_int,
                             wt.LPVOID, wt.DWORD)
read_file = windows_api('ReadFile', wt.BOOL, wt.HANDLE, wt.LPVOID, wt.DWORD,
                        ct.POINTER(wt.DWORD), wt.LPVOID)


file_type = windows_api('GetFileType', wt.DWORD, wt.HANDLE)


class AccessError(ValueError):
    """A safe, user-facing filesystem error."""


class _MissingPath(AccessError):
    """An eligible file or its parent no longer exists."""


def safe_name(name):
    folded = name.casefold()
    return bool(name and len(name) <= 200 and not name.startswith('.') and not name.endswith((' ', '.'))
                and not INVALID_NAME.search(name) and not DEVICE_NAME.match(name)
                and folded not in SKIP_NAMES and not SECRET_NAME.search(folded))


def parts_for(value, *, folder=False):
    if value == '' and folder:
        return ()
    if not isinstance(value, str) or len(value) > 1200:
        raise AccessError('Недопустимый путь в проекте.')
    parts = tuple(value.split('/'))
    if len(parts) > MAX_DEPTH or not all(map(safe_name, parts)):
        raise AccessError('Недопустимый путь в проекте.')
    return parts


@contextmanager
def _handle(path, *, directory=False, read_data=False):
    access = GENERIC_READ if read_data else FILE_READ_ATTRIBUTES
    sharing = FILE_SHARE_READ if not directory and read_data else FILE_SHARE_READ | FILE_SHARE_WRITE
    native_path = '\\\\?\\' + str(path)
    handle = open_handle(native_path, access, sharing, None, OPEN_EXISTING,
                         FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT, None)
    if handle == INVALID_HANDLE:
        if ct.get_last_error() in (ERROR_FILE_NOT_FOUND, ERROR_PATH_NOT_FOUND):
            raise _MissingPath('Файл или папка не найдены.')
        raise AccessError('Не удалось открыть файл или папку.')
    try:
        info = FileInfo()
        actual = ct.create_unicode_buffer(len(native_path.encode('utf-16-le')) // 2 + 4)
        length = final_path(handle, actual, len(actual), 0)
        if (not length or length >= len(actual)
                or os.path.normcase(actual.value) != os.path.normcase(native_path)
                or file_type(handle) != FILE_TYPE_DISK
                or not handle_info(handle, ct.byref(info)) or info.attributes & REPARSE_POINT
                or bool(info.attributes & DIRECTORY) != directory
                or not directory and (info.links != 1 or info.attributes & EXCLUDED_ATTRIBUTES)):
            raise AccessError('Файл или папка недоступны по правилам проекта.')
        yield handle, info
    finally:
        close_handle(handle)


def _identity(info):
    return f'{info.volume:08x}{info.index_high:08x}{info.index_low:08x}'


@contextmanager
def _directory(root, parts, *, expected=None, list_items=False):
    # Keep ancestors open without share-delete and enumerate the verified handle.
    with ExitStack() as stack:
        current = Path(root.anchor)
        try:
            stack.enter_context(_handle(current, directory=True))
        except _MissingPath:
            raise AccessError('Диск проекта недоступен.') from None
        components = (*root.parts[1:], *parts)
        root_depth = len(root.parts) - 1
        identity = None
        for depth, part in enumerate(components, 1):
            current /= part
            try:
                handle, info = stack.enter_context(_handle(
                    current, directory=True, read_data=list_items and depth == len(components)))
            except _MissingPath:
                if depth <= root_depth:
                    raise AccessError('Папка проекта недоступна.') from None
                raise
            if depth >= root_depth and info.attributes & EXCLUDED_ATTRIBUTES:
                raise AccessError('Папка недоступна по правилам проекта.')
            if depth == root_depth:
                identity = _identity(info)
                if expected is not None and identity != expected:
                    raise AccessError('Папка проекта изменилась. Откройте её заново.')
        yield current, handle, identity


def directory_records(handle):
    # Enumerate the verified directory handle instead of reopening its pathname.
    buffer = ct.create_string_buffer(64 * 1024)
    while directory_info(handle, FILE_FULL_DIRECTORY_INFO, buffer, len(buffer)):
        offset = 0
        while True:
            next_offset, _, _, _, _, _, size, _, attrs, name_bytes, _ = DIRECTORY_RECORD.unpack_from(buffer, offset)
            start = offset + DIRECTORY_RECORD.size
            name = buffer[start:start + name_bytes].decode('utf-16-le', errors='surrogatepass')
            yield name, size, attrs
            if not next_offset:
                break
            offset += next_offset
    if ct.get_last_error() != ERROR_NO_MORE_FILES:
        raise AccessError('Не удалось прочитать папку.')


@dataclass(frozen=True)
class Entry:
    name: str
    path: str
    directory: bool


@dataclass(frozen=True)
class Folder:
    entries: tuple[Entry, ...]
    truncated: bool
    scanned: int


@dataclass(frozen=True)
class Source:
    data: bytes
    text: str
    identity: str


@dataclass(frozen=True)
class Project:
    root: Path
    identity: str

    @contextmanager
    def verified_root(self):
        with _directory(self.root, (), expected=self.identity):
            yield self.root

    def check(self):
        with self.verified_root():
            pass

    def list_folder(self, relative, *, allow_file, max_file_bytes=None, scan_limit=MAX_DIR_ITEMS):
        parts = parts_for(relative, folder=True)
        entries = []
        truncated = False
        scanned = 0
        with _directory(self.root, parts, expected=self.identity, list_items=True) as (folder, handle, _):
            for name, size, attrs in islice(directory_records(handle), scan_limit + 1):
                if scanned == scan_limit:
                    truncated = True
                    break
                scanned += 1
                if not safe_name(name) or attrs & EXCLUDED_ATTRIBUTES:
                    continue
                directory = bool(attrs & DIRECTORY)
                if len(parts) >= MAX_DEPTH or (directory and len(parts) == MAX_DEPTH - 1):
                    truncated = True
                    continue
                if not directory:
                    if not allow_file(name) or max_file_bytes is not None and size > max_file_bytes:
                        continue
                    try:
                        with _handle(folder / name) as (_, info):
                            if max_file_bytes is not None and _size(info) > max_file_bytes:
                                continue
                    except AccessError:
                        continue
                entries.append(Entry(name, '/'.join((*parts, name)), directory))
        entries.sort(key=lambda item: (not item.directory, item.name.casefold(), item.name))
        return Folder(tuple(entries), truncated, scanned)

    def read(self, relative, *, allow_file, max_bytes, allow_missing=False):
        parts = parts_for(relative)
        if not allow_file(parts[-1]):
            raise AccessError('Этот тип файла недоступен для чтения.')
        # A missing eligible file can be a valid target for creating a new file.
        # A missing project or a changed project identity is always an error.
        try:
            payload, identity = self._read(parts, max_bytes)
        except _MissingPath:
            if allow_missing:
                return None
            raise
        try:
            text = payload.decode('utf-8-sig')
        except UnicodeError:
            raise AccessError('Для чтения доступен текст в UTF-8.') from None
        if BINARY_CONTROL.search(text):
            raise AccessError('Файл содержит двоичные данные.')
        if SECRET_CONTENT.search(text):
            raise AccessError('Файл скрыт фильтром секретов.')
        return Source(payload, text, identity)

    def _read(self, parts, max_bytes):
        with _directory(self.root, parts[:-1], expected=self.identity) as (folder, _, _), \
                _handle(folder / parts[-1], read_data=True) as (handle, info):
            size = _size(info)
            if size > max_bytes:
                raise AccessError(f'Файл превышает лимит {max_bytes} байт.')
            data = ct.create_string_buffer(size + 1)
            read = wt.DWORD()
            if not read_file(handle, data, len(data), ct.byref(read), None):
                raise AccessError('Не удалось прочитать файл.')
            if read.value != size:
                raise AccessError('Файл изменился при чтении.')
            return data.raw[:read.value], _identity(info)


def _size(info):
    return (info.size_high << 32) | info.size_low


def _contains(parent, child):
    return child == parent or parent in child.parents


def admit(value, installation, *, companion=None, expected=None):
    if not isinstance(value, (str, os.PathLike)) or not str(value).strip():
        raise AccessError('Укажите папку проекта.')
    try:
        requested = Path(value).expanduser()
    except (OSError, RuntimeError, ValueError):
        raise AccessError('Не удалось определить папку проекта.') from None
    if requested.anchor and not requested.is_absolute():
        raise AccessError('Укажите полный путь к папке проекта.')
    root = Path(os.path.abspath(requested))
    if (not re.fullmatch(r'[A-Za-z]:\\', root.anchor) or len(root.parts) < 2
            or drive_type(root.anchor) != DRIVE_FIXED
            or not all(map(safe_name, root.parts[1:]))
            or root == Path.home() or root.name.casefold() in BROAD_NAMES
            or (root.parts[1].casefold() in ('users', 'documents and settings') and len(root.parts) < 4)):
        raise AccessError('Выберите отдельную папку проекта на локальном диске.')
    protected = (installation, companion or installation.parent / 'QwenDevStudio-v04')
    if any(_contains(path, root) or _contains(root, path) for path in protected):
        raise AccessError('Проект должен находиться отдельно от установки Studio.')
    with _directory(root, (), expected=expected) as (_, _, identity):
        return Project(root, identity)
