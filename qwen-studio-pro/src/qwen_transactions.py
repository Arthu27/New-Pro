"""Bounded, recoverable source changes for the active Windows workspace."""

import hashlib
import json
import os
import re
import secrets
import time
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, replace

import qwen_workspace_access as access
import qwen_write_handles as disk

TX_NAME = re.compile(r'tx-[0-9]{1,20}(?:-[0-9a-f]{16})?')
CHECKSUM = re.compile(r'[0-9a-f]{64}')
PROJECT_ID = re.compile(r'[0-9a-f]{24}')
PENDING = {'prepared', 'partial', 'undoing'}
STATUSES = PENDING | {'applied', 'undone', 'rolled_back'}
MAX_MANIFEST = 65536
MAX_DIRECTORIES = 6000
MANIFEST = 'manifest.json'


class TransactionError(access.AccessError):
    pass


def digest(value):
    return None if value is None else hashlib.sha256(value).hexdigest()


@dataclass(frozen=True)
class Entry:
    relative: str
    before: str | None
    after: str
    backup: str | None
    after_id: str | None = None
    before_id: str | None = None
    before_security: str | None = None


@dataclass(frozen=True)
class Record:
    name: str
    status: str
    entries: tuple[Entry, ...]
    identity: str | None
    legacy: bool = False
    operation_id: str | None = None


@dataclass(frozen=True)
class Observation:
    checksum: str
    identity: str


class Transactions:
    def __init__(self, project, state, *, allow_file, max_bytes, max_files, report=print):
        self.project = project
        self.state = state
        self.allow_file = allow_file
        self.max_bytes = max_bytes
        self.max_files = max_files
        self.report = report
        with access._directory(state, ()) as (_, _, identity):
            self.state_id = identity

    @contextmanager
    def _operation(self):
        with disk.project_lock(self.project.identity), self.project.verified_root(), \
                disk.parent_at(self.state, self.state_id, ()) as state:
            yield state

    def _parts(self, relative):
        parts = access.parts_for(relative)
        if not self.allow_file(parts[-1]):
            raise TransactionError('Тип изменяемого файла недоступен.')
        return parts

    def _validate_payload(self, value):
        if not isinstance(value, bytes) or len(value) > self.max_bytes:
            raise TransactionError('Файл превышает разрешённый размер.')
        try:
            text = value.decode('utf-8-sig')
        except UnicodeError:
            raise TransactionError('Изменяемый исходник должен быть в UTF-8.') from None
        if access.BINARY_CONTROL.search(text) or access.SECRET_CONTENT.search(text):
            raise TransactionError('Файл содержит двоичные данные или возможный секрет.')

    def _decode(self, tx_name, raw):
        try:
            obj = json.loads(raw.decode('utf-8'))
        except (ValueError, UnicodeError, RecursionError):
            raise TransactionError('Недействительный журнал транзакции.') from None
        if (not isinstance(obj, dict) or obj.get('version', 1) != 1
                or not isinstance(obj.get('status'), str) or obj['status'] not in STATUSES
                or not isinstance(obj.get('workspace'), str)
                or os.path.normcase(obj['workspace']) != os.path.normcase(str(self.project.root))
                or not isinstance(obj.get('entries'), list) or not 1 <= len(obj['entries']) <= self.max_files
                or ('version' in obj and (type(obj['version']) is not int or obj.get('project_identity') is None))):
            raise TransactionError('Журнал повреждён или принадлежит другому проекту.')
        identity = obj.get('project_identity')
        operation_id = obj.get('operation_id')
        if operation_id is not None and (not isinstance(operation_id, str)
                                         or not re.fullmatch(r'[0-9a-f]{32}', operation_id)):
            raise TransactionError('Недействительный идентификатор операции в журнале.')
        if identity is not None and (not isinstance(identity, str) or not PROJECT_ID.fullmatch(identity)):
            raise TransactionError('Недействительный идентификатор проекта в журнале.')
        legacy = obj.get('legacy', 'version' not in obj)
        if type(legacy) is not bool:
            raise TransactionError('Недействительный журнал транзакции.')
        entries, paths, backups = [], set(), set()
        for value in obj['entries']:
            if not isinstance(value, dict) or not {'path', 'before_sha', 'after_sha', 'backup'} <= value.keys():
                raise TransactionError('Журнал создан несовместимой версией или повреждён.')
            path, before, after, backup = (value[k] for k in ('path', 'before_sha', 'after_sha', 'backup'))
            after_id = value.get('after_id')
            before_id = value.get('before_id')
            before_security = value.get('before_security')
            self._parts(path)
            key = path.casefold()
            if (key in paths or not isinstance(after, str) or not CHECKSUM.fullmatch(after)
                    or (before is not None and (not isinstance(before, str) or not CHECKSUM.fullmatch(before)))
                    or (backup is None) != (before is None)
                    or (after_id is not None and (not isinstance(after_id, str) or not PROJECT_ID.fullmatch(after_id)))
                    or (before_id is not None and (not isinstance(before_id, str) or not PROJECT_ID.fullmatch(before_id)))
                    or (not legacy and (before_id is None) != (before is None))
                    or (before_security is not None and (not isinstance(before_security, str)
                        or not CHECKSUM.fullmatch(before_security)))
                    or (not legacy and (before_security is None) != (before is None))
                    or (not legacy and obj['status'] in ('applied', 'undoing') and after_id is None)
                    or (backup is not None and (not isinstance(backup, str)
                        or not re.fullmatch(r'[0-9]{1,6}\.bak', backup) or backup in backups))):
                raise TransactionError('Недействительная запись в журнале транзакции.')
            paths.add(key)
            if backup is not None:
                backups.add(backup)
            entries.append(Entry(path, before, after, backup, after_id, before_id, before_security))
        if any(parent in paths for key in paths for parent in _parents(key)):
            raise TransactionError('Один исходник выбран как родительская папка другого.')
        return Record(tx_name, obj['status'], tuple(entries), identity, legacy, operation_id)

    def _records(self, state):
        names = []
        for count, (name, _, attrs) in enumerate(access.directory_records(state), 1):
            if count > MAX_DIRECTORIES:
                raise TransactionError('Слишком много элементов в каталоге транзакций.')
            if TX_NAME.fullmatch(name):
                if not attrs & access.DIRECTORY or attrs & access.EXCLUDED_ATTRIBUTES:
                    raise TransactionError('Недоступный объект в каталоге транзакций.')
                names.append(name)
        names.sort(key=lambda name: (int(name.split('-')[1]), name), reverse=True)
        for name in names:
            with disk.open_at(state, name, directory=True) as (folder, _):
                try:
                    with disk.open_at(folder, MANIFEST) as (handle, info):
                        raw = disk.read_bytes(handle, info, MAX_MANIFEST)
                except disk.Missing:
                    # A preparation interrupted before the first durable journal did not touch files.
                    continue
                yield self._decode(name, raw)

    def _save(self, folder, record, status, *, initial=False):
        active = replace(record, status=status, identity=self.project.identity)
        payload = json.dumps({
            'version': 1, 'workspace': str(self.project.root), 'project_identity': active.identity,
            'status': status, 'legacy': record.legacy, 'operation_id': record.operation_id,
            'entries': [{'path': e.relative, 'before_sha': e.before, 'after_sha': e.after,
                         'backup': e.backup, 'after_id': e.after_id, 'before_id': e.before_id,
                         'before_security': e.before_security}
                        for e in active.entries],
        }, ensure_ascii=False).encode()
        name = '.manifest-' + secrets.token_hex(12)
        with disk.open_at(folder, name, create=True, mutate=True) as (handle, _):
            try:
                disk.put_bytes(handle, payload)
                disk.rename(handle, folder, MANIFEST, replace=not initial)
            except Exception:
                disk.remove(handle)
                raise
        return active

    def _backups(self, folder, record):
        if record.identity is not None and record.identity != self.project.identity:
            raise TransactionError('Этот журнал относится к прежней папке проекта.')
        originals = []
        for entry in record.entries:
            old = None
            if entry.backup is not None:
                with disk.open_at(folder, entry.backup) as (handle, info):
                    old = disk.read_bytes(handle, info, self.max_bytes)
                if digest(old) != entry.before:
                    raise TransactionError('Резервная копия не совпадает с журналом.')
                self._validate_payload(old)
            originals.append(old)
        return originals

    def _observe(self, relative):
        value = self.project.read(relative, allow_file=self.allow_file,
                                  max_bytes=self.max_bytes, allow_missing=True)
        return None if value is None else Observation(digest(value.data), value.identity)

    def _preflight_metadata(self, relative, current):
        if current is None:
            return
        parts = self._parts(relative)
        with disk.parent_at(self.project.root, self.project.identity, parts[:-1]) as parent:
            with disk.open_at(parent, parts[-1]) as (handle, info):
                if access._identity(info) != current.identity:
                    raise TransactionError('Исходник изменился перед подготовкой: ' + relative)
                disk.check_supported_metadata(handle, info)
                return digest(disk.security_descriptor(handle))

    def _slot_matches(self, parent, name, checksum, identity):
        if checksum is None or identity is None:
            return False
        try:
            with disk.open_at(parent, name) as (handle, info):
                return (access._identity(info) == identity
                        and digest(disk.read_bytes(handle, info, self.max_bytes)) == checksum)
        except disk.Missing:
            return False

    def _restore_plan(self, record, *, undo):
        observed = []
        for index, entry in enumerate(record.entries):
            current = self._observe(entry.relative)
            checksum = None if current is None else current.checksum
            applied = (current is not None and checksum == entry.after
                       and (current.identity == entry.after_id or record.legacy and entry.after_id is None))
            if undo:
                allowed = applied
            else:
                allowed = checksum == entry.before or applied
                if not allowed and current is None:
                    slots = _slots(record, index)
                    # A missing old file can be explained by our interrupted rename only.
                    parts = self._parts(entry.relative)
                    try:
                        with disk.parent_at(self.project.root, self.project.identity, parts[:-1]) as parent:
                            allowed = (self._slot_matches(parent, slots[0], entry.before, entry.before_id)
                                       or self._slot_matches(parent, slots[2], entry.after, entry.after_id))
                    except disk.Missing:
                        pass
            if not allowed:
                raise TransactionError('Исходник изменился вне транзакции: ' + entry.relative)
            observed.append(current)
        return observed

    @contextmanager
    def _candidate(self, parent, slot, content, *, original=None, security=None):
        state = {'placed': False}
        if original is not None:
            saved_name, saved_identity = original
            with ExitStack() as saved:
                try:
                    handle, info = saved.enter_context(disk.open_at(parent, saved_name, mutate=True))
                except disk.Missing:
                    self.report('[WARN] Исходный файл восстановлен из копии. Его идентификатор может измениться.')
                else:
                    if (access._identity(info) != saved_identity
                            or digest(disk.read_bytes(handle, info, self.max_bytes)) != digest(content)):
                        raise TransactionError('Смещённый исходник не совпадает с журналом.')
                    disk.check_supported_metadata(handle, info)
                    if security is not None and digest(disk.security_descriptor(handle)) != security:
                        raise TransactionError('Разрешения исходника изменились после записи.')
                    yield handle, saved_identity, state
                    return
        with ExitStack() as opened:
            try:
                handle, info = opened.enter_context(disk.open_at(parent, slot, create=True, mutate=True))
            except disk.Exists:
                self.report('[WARN] Сохранён незавершённый временный файл транзакции.')
                slot += '-' + secrets.token_hex(8)
                handle, info = opened.enter_context(disk.open_at(parent, slot, create=True, mutate=True))
            try:
                if security is not None and digest(disk.security_descriptor(handle)) != security:
                    raise TransactionError('Замена изменила бы владельца или разрешения исходника.')
                disk.put_bytes(handle, content)
                yield handle, access._identity(info), state
            finally:
                if not state['placed']:
                    disk.remove(handle)

    def _replace(self, relative, current, content, stash, candidate, *, on_stage=None, original=None,
                 security=None):
        parts = self._parts(relative)
        with disk.parent_at(self.project.root, self.project.identity, parts[:-1], create=content is not None) as parent:
            if current is not None:
                with disk.open_at(parent, parts[-1], mutate=True) as (handle, info):
                    if Observation(digest(disk.read_bytes(handle, info, self.max_bytes)),
                                   access._identity(info)) != current:
                        raise TransactionError('Исходник изменился перед записью: ' + relative)
                    disk.check_supported_metadata(handle, info)
                    actual_security = digest(disk.security_descriptor(handle))
                    if security is not None and security != actual_security:
                        raise TransactionError('Разрешения исходника изменились.')
                    if content is None:
                        disk.rename(handle, parent, stash)
                    else:
                        with self._candidate(parent, candidate, content, original=original,
                                             security=actual_security) as (new, identity, state):
                            if on_stage is not None:
                                on_stage(identity)
                            disk.rename(handle, parent, stash)
                            disk.rename(new, parent, parts[-1])
                            state['placed'] = True
            elif content is not None:
                with self._candidate(parent, candidate, content, original=original,
                                     security=security) as (new, identity, state):
                    if on_stage is not None:
                        on_stage(identity)
                    disk.rename(new, parent, parts[-1])
                    state['placed'] = True

    def _clean(self, record):
        for index, entry in enumerate(record.entries):
            parts = self._parts(entry.relative)
            slots = _slots(record, index)
            verified = [(slots[1], entry.after, entry.after_id), (slots[2], entry.after, entry.after_id)]
            if record.status != 'applied':
                verified.append((slots[0], entry.before, entry.before_id))
            try:
                with disk.parent_at(self.project.root, self.project.identity, parts[:-1]) as parent:
                    for slot, expected, identity in verified:
                        if expected is None or identity is None:
                            continue
                        try:
                            with disk.open_at(parent, slot, mutate=True) as (handle, info):
                                if (access._identity(info) == identity
                                        and digest(disk.read_bytes(handle, info, self.max_bytes)) == expected):
                                    disk.remove(handle)
                                else:
                                    self.report('[WARN] Сохранён неизвестный временный файл транзакции.')
                        except disk.Missing:
                            pass
            except disk.Missing:
                continue
            except access.AccessError:
                self.report('[WARN] Не удалось убрать временные файлы транзакции.')

    def _select(self, state, *, recovery):
        candidate = None
        for record in self._records(state):
            if record.status in PENDING:
                if recovery:
                    return record
                raise TransactionError('Есть прерванная транзакция. Используйте /recover.')
            if not recovery and candidate is None and record.status == 'applied':
                candidate = record
        return candidate

    def pending(self):
        with self._operation() as state:
            return self._select(state, recovery=True) is not None

    def outcome(self, operation_id):
        with self._operation() as state:
            for record in self._records(state):
                if record.operation_id == operation_id and record.identity == self.project.identity:
                    return record.status
        return None

    def commit(self, before, after, *, operation_id=None):
        if operation_id is not None and (not isinstance(operation_id, str)
                                         or not re.fullmatch(r'[0-9a-f]{32}', operation_id)):
            raise TransactionError('Недействительный идентификатор операции.')
        if not after or before.keys() != after.keys() or len(after) > self.max_files:
            raise TransactionError('Недействительный набор файлов транзакции.')
        entries, encoded, paths = [], [], set()
        for i, (relative, updated) in enumerate(after.items()):
            self._parts(relative)
            key = relative.casefold()
            if key in paths:
                raise TransactionError('Два имени указывают на один исходник.')
            paths.add(key)
            old = before[relative]
            if old is not None:
                self._validate_payload(old)
            try:
                change = updated.encode('utf-8')
            except (AttributeError, UnicodeError):
                raise TransactionError('Изменяемый исходник должен быть в UTF-8.') from None
            self._validate_payload(change)
            encoded.append(change)
            entries.append(Entry(relative, digest(old), digest(change), f'{i}.bak' if old is not None else None))
        if any(parent in paths for key in paths for parent in _parents(key)):
            raise TransactionError('Один исходник выбран как родительская папка другого.')
        with self._operation() as state:
            records = tuple(self._records(state))
            if any(record.status in PENDING for record in records):
                raise TransactionError('Есть прерванная транзакция. Используйте /recover.')
            observed = [self._observe(entry.relative) for entry in entries]
            for index, (entry, current) in enumerate(zip(entries, observed)):
                if (None if current is None else current.checksum) != entry.before:
                    raise TransactionError('Исходник изменился после просмотра diff: ' + entry.relative)
                permissions = self._preflight_metadata(entry.relative, current)
                entries[index] = replace(entry, before_id=current.identity if current else None,
                                         before_security=permissions)
            last = max((int(record.name.split('-')[1]) for record in records), default=0)
            name = f'tx-{max(last + 1, time.time_ns())}-{secrets.token_hex(8)}'
            record = Record(name, 'prepared', tuple(entries), self.project.identity, operation_id=operation_id)
            with disk.private_backups() as security, \
                    disk.open_at(state, name, directory=True, create=True, security=security) as (folder, _):
                for entry in entries:
                    if entry.backup is not None:
                        with disk.open_at(folder, entry.backup, create=True, mutate=True) as (handle, _):
                            disk.put_bytes(handle, before[entry.relative])
                record = self._save(folder, record, 'prepared', initial=True)
                try:
                    for index, (entry, data, current) in enumerate(zip(entries, encoded, observed)):
                        stash, candidate, *_ = _slots(record, index)

                        def identified(identity):
                            nonlocal record
                            entries[index] = replace(entry, after_id=identity)
                            record = self._save(folder, replace(record, entries=tuple(entries)), 'prepared')

                        self._replace(entry.relative, current, data, stash, candidate, on_stage=identified,
                                      security=entry.before_security)
                    record = self._save(folder, record, 'applied')
                except Exception:
                    self.report('[WARN] Изменение прервано. Резервные копии сохранены. Используйте /recover.')
                    raise
            self._clean(record)
        tx = self.state / name
        self.report('APPLIED. Backup: ' + str(tx))
        return tx

    def restore(self, confirm, *, recovery):
        with self._operation() as state:
            record = self._select(state, recovery=recovery)
            if record is None:
                self.report('Нет незавершённых транзакций.' if recovery else 'Нет изменений для отката.')
                return False
            with disk.open_at(state, record.name, directory=True) as (folder, _):
                self._backups(folder, record)
            self._restore_plan(record, undo=not recovery)
        self.report('[INFO] Восстановление файлов: ' + ', '.join(e.relative for e in record.entries))
        if not confirm('Восстановить исходные файлы? Созданные этой транзакцией файлы будут убраны.'):
            return False
        with self._operation() as state:
            if self._select(state, recovery=recovery) != record:
                raise TransactionError('Журнал изменился после просмотра. Повторите команду.')
            with disk.open_at(state, record.name, directory=True) as (folder, _):
                originals = self._backups(folder, record)
                observed = self._restore_plan(record, undo=not recovery)
                for entry, current in zip(record.entries, observed):
                    if current is not None and current.checksum != entry.before:
                        self._preflight_metadata(entry.relative, current)
                if record.legacy:
                    # Older journals did not record file IDs. Pin the still-verified
                    # applied file before moving it so a second recovery can verify it.
                    entries = tuple(replace(entry, after_id=current.identity)
                                    if current is not None and current.checksum == entry.after else entry
                                    for entry, current in zip(record.entries, observed))
                    record = replace(record, entries=entries)
                if not recovery:
                    record = self._save(folder, record, 'undoing')
                elif record.legacy:
                    record = self._save(folder, record, record.status)
                try:
                    for index, (entry, current, original) in enumerate(zip(record.entries, observed, originals)):
                        if (None if current is None else current.checksum) != entry.before:
                            saved, _, stash, candidate = _slots(record, index)
                            original_slot = (saved, entry.before_id) if entry.before_id is not None else None
                            self._replace(entry.relative, current, original, stash, candidate,
                                          original=original_slot, security=entry.before_security)
                    status = 'undone' if record.status == 'undoing' else 'rolled_back'
                    record = self._save(folder, record, status)
                except Exception:
                    self.report('[WARN] Восстановление прервано. Используйте /recover.')
                    raise
            self._clean(record)
        self.report('Restored: ' + record.name)
        return True


def _parents(relative):
    while '/' in relative:
        relative = relative.rsplit('/', 1)[0]
        yield relative


def _slots(record, index):
    suffix = hashlib.sha256(record.name.encode()).hexdigest()[:20]
    prefix = f'.qde-{suffix}-{index}'
    return tuple(f'{prefix}-{kind}' for kind in ('before', 'apply', 'after', 'restore'))
