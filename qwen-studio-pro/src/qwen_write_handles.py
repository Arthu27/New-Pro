"""Directory-relative Windows I/O for approved project transactions."""

import ctypes as ct
import stat
import struct
from contextlib import ExitStack, contextmanager
from ctypes import wintypes as wt
from pathlib import Path

import qwen_workspace_access as access

SYNCHRONIZE = 0x100000
DELETE = 0x10000
GENERIC_WRITE = 0x40000000
FILE_OPEN = 1
FILE_CREATE = 2
FILE_DIRECTORY_FILE = 0x1
FILE_WRITE_THROUGH = 0x2
FILE_SYNCHRONOUS_IO_NONALERT = 0x20
FILE_NON_DIRECTORY_FILE = 0x40
FILE_RENAME_INFORMATION = 10
FILE_DISPOSITION_INFO = 4
FILE_STREAM_INFO = 7
ERROR_HANDLE_EOF = 38
ERROR_ALREADY_EXISTS = 183
ERROR_FILE_EXISTS = 80
WAIT_OBJECT_0 = 0
WAIT_ABANDONED = 0x80
WAIT_TIMEOUT = 258


class UnicodeString(ct.Structure):
    _fields_ = [('length', wt.USHORT), ('capacity', wt.USHORT), ('buffer', wt.LPVOID)]


class ObjectAttributes(ct.Structure):
    _fields_ = [
        ('length', wt.ULONG), ('directory', wt.HANDLE), ('name', ct.POINTER(UnicodeString)),
        ('flags', wt.ULONG), ('security', wt.LPVOID), ('quality', wt.LPVOID),
    ]


class IOStatus(ct.Structure):
    _fields_ = [('status', wt.LPVOID), ('information', ct.c_size_t)]


class RenameInfo(ct.Structure):
    _fields_ = [
        ('replace', wt.DWORD), ('directory', wt.HANDLE), ('name_length', wt.DWORD),
        ('name', wt.WCHAR * 1),
    ]


nt = ct.WinDLL('ntdll', use_last_error=True)
nt_create = nt.NtCreateFile
nt_create.restype = ct.c_long
nt_create.argtypes = [
    ct.POINTER(wt.HANDLE), wt.DWORD, ct.POINTER(ObjectAttributes), ct.POINTER(IOStatus),
    wt.LPVOID, wt.ULONG, wt.ULONG, wt.ULONG, wt.ULONG, wt.LPVOID, wt.ULONG,
]
nt_error = nt.RtlNtStatusToDosError
nt_error.restype = wt.ULONG
nt_error.argtypes = [ct.c_long]
nt_set = nt.NtSetInformationFile
nt_set.restype = ct.c_long
nt_set.argtypes = [wt.HANDLE, ct.POINTER(IOStatus), wt.LPVOID, wt.ULONG, ct.c_int]
api = access.windows_api
security_api = ct.WinDLL('advapi32', use_last_error=True)
parse_security = security_api.ConvertStringSecurityDescriptorToSecurityDescriptorW
parse_security.restype = wt.BOOL
parse_security.argtypes = [wt.LPCWSTR, wt.DWORD, ct.POINTER(wt.LPVOID), ct.POINTER(wt.ULONG)]
get_security = security_api.GetKernelObjectSecurity
get_security.restype = wt.BOOL
get_security.argtypes = [wt.HANDLE, wt.DWORD, wt.LPVOID, wt.DWORD, ct.POINTER(wt.DWORD)]
local_free = api('LocalFree', wt.HLOCAL, wt.HLOCAL)
set_info = api('SetFileInformationByHandle', wt.BOOL, wt.HANDLE, ct.c_int, wt.LPVOID, wt.DWORD)
write_file = api('WriteFile', wt.BOOL, wt.HANDLE, wt.LPVOID, wt.DWORD, ct.POINTER(wt.DWORD), wt.LPVOID)
flush = api('FlushFileBuffers', wt.BOOL, wt.HANDLE)
get_info = api('GetFileInformationByHandleEx', wt.BOOL, wt.HANDLE, ct.c_int, wt.LPVOID, wt.DWORD)
create_mutex = api('CreateMutexW', wt.HANDLE, wt.LPVOID, wt.BOOL, wt.LPCWSTR)
wait = api('WaitForSingleObject', wt.DWORD, wt.HANDLE, wt.DWORD)
release = api('ReleaseMutex', wt.BOOL, wt.HANDLE)


class Missing(access.AccessError):
    pass


class Exists(access.AccessError):
    pass


def _check_component(name):
    if not name or name in ('.', '..') or len(name) > 200 or access.INVALID_NAME.search(name):
        raise access.AccessError('Недопустимый компонент пути.')


def _error(code, message):
    if code in (access.ERROR_FILE_NOT_FOUND, access.ERROR_PATH_NOT_FOUND):
        return Missing(message)
    if code in (ERROR_ALREADY_EXISTS, ERROR_FILE_EXISTS):
        return Exists(message)
    return access.AccessError(f'{message} (Windows {code})')


@contextmanager
def open_at(parent, name, *, directory=False, create=False, mutate=False, security=None):
    _check_component(name)
    value = ct.create_unicode_buffer(name)
    length = len(name.encode('utf-16-le'))
    filename = UnicodeString(length, length + 2, ct.cast(value, wt.LPVOID))
    # Case insensitive lookup, with reparse processing disabled.
    attributes = ObjectAttributes(ct.sizeof(ObjectAttributes), parent, ct.pointer(filename),
                                  0x40 | 0x1000, security, None)
    handle, io = wt.HANDLE(), IOStatus()
    desired = access.GENERIC_READ | SYNCHRONIZE
    sharing = access.FILE_SHARE_READ | access.FILE_SHARE_WRITE
    if not directory:
        sharing = 0 if mutate else access.FILE_SHARE_READ
        if mutate:
            desired |= DELETE
        if create:
            desired |= GENERIC_WRITE
    options = (FILE_DIRECTORY_FILE if directory else FILE_NON_DIRECTORY_FILE)
    options |= FILE_SYNCHRONOUS_IO_NONALERT | access.FILE_FLAG_OPEN_REPARSE_POINT
    if create and not directory:
        options |= FILE_WRITE_THROUGH
    result = nt_create(ct.byref(handle), desired, ct.byref(attributes), ct.byref(io), None,
                       0, sharing, FILE_CREATE if create else FILE_OPEN, options, None, 0)
    if result < 0:
        raise _error(nt_error(result), 'Не удалось открыть объект транзакции.')
    try:
        info = access.FileInfo()
        if (access.file_type(handle) != access.FILE_TYPE_DISK
                or not access.handle_info(handle, ct.byref(info))
                or info.attributes & access.EXCLUDED_ATTRIBUTES
                or bool(info.attributes & access.DIRECTORY) != directory
                or not directory and info.links != 1):
            raise access.AccessError('Недопустимый файл или каталог транзакции.')
        yield handle, info
    finally:
        access.close_handle(handle)


@contextmanager
def parent_at(root: Path, identity, parts, *, create=False):
    with access._directory(root, (), expected=identity, list_items=True) as (_, handle, _), ExitStack() as stack:
        for part in parts:
            try:
                handle, _ = stack.enter_context(open_at(handle, part, directory=True))
            except Missing:
                if not create:
                    raise
                try:
                    handle, _ = stack.enter_context(open_at(handle, part, directory=True, create=True))
                except Exists:
                    handle, _ = stack.enter_context(open_at(handle, part, directory=True))
        yield handle


def read_bytes(handle, info, limit):
    size = access._size(info)
    if size > limit:
        raise access.AccessError('Файл транзакции превышает разрешённый размер.')
    data = ct.create_string_buffer(size + 1)
    read = wt.DWORD()
    if not access.read_file(handle, data, len(data), ct.byref(read), None) or read.value != size:
        raise access.AccessError('Не удалось прочитать файл транзакции целиком.')
    return data.raw[:read.value]


def put_bytes(handle, data):
    buffer = ct.create_string_buffer(data)
    written = wt.DWORD()
    if (not write_file(handle, buffer, len(data), ct.byref(written), None)
            or written.value != len(data) or not flush(handle)):
        raise access.AccessError('Не удалось сохранить данные транзакции.')


def check_supported_metadata(handle, info):
    if info.attributes & stat.FILE_ATTRIBUTE_READONLY:
        raise access.AccessError('Исходник помечен как доступный только для чтения.')
    if info.attributes & 0x4000:  # FILE_ATTRIBUTE_ENCRYPTED
        raise access.AccessError('Исходник защищён Windows EFS.')
    buffer = ct.create_string_buffer(64 * 1024)
    if not get_info(handle, FILE_STREAM_INFO, buffer, len(buffer)):
        error = ct.get_last_error()
        if error == ERROR_HANDLE_EOF:
            return
        raise _error(error, 'Не удалось проверить потоки данных исходника.')
    offset = 0
    while True:
        following, length = struct.unpack_from('<II', buffer, offset)
        start = offset + 24
        name = buffer[start:start + length].decode('utf-16-le', errors='surrogatepass')
        if name != '::$DATA':
            raise access.AccessError('Исходник содержит дополнительные потоки данных Windows.')
        if not following:
            return
        offset += following


def security_descriptor(handle):
    buffer = ct.create_string_buffer(64 * 1024)
    used = wt.DWORD()
    # Compare the owner, group, and discretionary ACL without altering the source.
    if not get_security(handle, 0x7, buffer, len(buffer), ct.byref(used)):
        raise access.AccessError('Не удалось проверить разрешения исходника.')
    return buffer.raw[:used.value]


@contextmanager
def private_backups():
    descriptor = wt.LPVOID()
    if not parse_security('D:P(A;OICI;FA;;;OW)(A;OICI;FA;;;SY)', 1, ct.byref(descriptor), None):
        raise access.AccessError('Не удалось подготовить защищённый каталог резервных копий.')
    try:
        yield descriptor
    finally:
        local_free(descriptor)


def rename(handle, parent, name, *, replace=False):
    _check_component(name)
    data = name.encode('utf-16-le')
    offset = RenameInfo.name.offset
    buffer = ct.create_string_buffer(max(ct.sizeof(RenameInfo), offset + len(data) + 2))
    request = RenameInfo.from_buffer(buffer)
    request.replace = int(replace)
    request.directory = parent
    request.name_length = len(data)
    ct.memmove(ct.addressof(buffer) + offset, data, len(data))
    io = IOStatus()
    result = nt_set(handle, ct.byref(io), buffer, len(buffer), FILE_RENAME_INFORMATION)
    if result < 0:
        raise _error(nt_error(result), 'Не удалось переместить файл транзакции.')


def remove(handle):
    delete = ct.c_ubyte(1)
    if not set_info(handle, FILE_DISPOSITION_INFO, ct.byref(delete), ct.sizeof(delete)):
        raise _error(ct.get_last_error(), 'Не удалось удалить временный файл транзакции.')


@contextmanager
def project_lock(identity):
    handle = create_mutex(None, False, 'Local\\QDE-Workspace-Transaction-' + identity)
    if not handle:
        raise access.AccessError('Не удалось открыть блокировку проекта.')
    try:
        status = wait(handle, 0)
        if status == WAIT_TIMEOUT:
            raise access.AccessError('Изменения уже выполняются в другом процессе Studio.')
        if status not in (WAIT_OBJECT_0, WAIT_ABANDONED):
            raise access.AccessError('Не удалось занять блокировку проекта.')
        try:
            yield
        finally:
            release(handle)
    finally:
        access.close_handle(handle)
