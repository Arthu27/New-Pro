"""Bounded input and output for the local Studio worker."""

import io
import threading
import time

MAX_WORKER_LINE = 128 * 1024
MAX_PROMPT_BYTES = 4096
TRUNCATED_LINE = '[WARN] Строка вывода движка превышает лимит.'
TRUNCATED_PROMPT = 'Запрос подтверждения превышает лимит. Отклоните действие.'
INVALID_FRAME = '[WARN] Повреждённое сообщение движка пропущено.'


def worker_output(stream, decode, nonce):
    while raw := stream.readline(MAX_WORKER_LINE + 1):
        if len(raw) > MAX_WORKER_LINE:
            prompt = raw.startswith(nonce.encode('ascii'))
            yield ('prompt' if prompt else 'log'), (TRUNCATED_PROMPT if prompt else TRUNCATED_LINE), True
            while raw and not raw.endswith(b'\n'):
                raw = stream.readline(MAX_WORKER_LINE + 1)
            continue
        line = raw.decode('utf-8', 'replace')
        try:
            kind, value = decode(line, nonce)
        except (ValueError, RecursionError):
            yield 'log', INVALID_FRAME, True
            continue
        if kind != 'prompt' and line.startswith(nonce):
            yield 'log', INVALID_FRAME, True
            continue
        value = value.encode('utf-8', 'replace').decode('utf-8')
        if kind == 'prompt' and len(value.encode('utf-8')) > MAX_PROMPT_BYTES:
            yield 'prompt', TRUNCATED_PROMPT, True
        else:
            yield kind, value, False


class WorkerInput:
    def __init__(self, stream, on_error):
        self.stream = stream
        self.on_error = on_error
        self.condition = threading.Condition()
        self.pending = None
        self.finishing = False

    def submit(self, text):
        with self.condition:
            if self.finishing or self.pending is not None:
                raise ValueError('Движок завершает работу или уже принял команду.')
            self.pending = text
            self.condition.notify()

    def finish(self, final=None):
        with self.condition:
            if self.finishing:
                return
            self.finishing = True
            self.pending = final
            self.condition.notify()

    def run(self):
        failed = False
        try:
            while True:
                with self.condition:
                    self.condition.wait_for(lambda: self.finishing or self.pending is not None)
                    text, self.pending = self.pending, None
                    if text is None:
                        return
                self.stream.write((text + '\n').encode('utf-8'))
                self.stream.flush()
        except (OSError, ValueError):
            failed = True
        finally:
            self.finish()
            try:
                self.stream.close()
            except (OSError, ValueError):
                pass
            if failed:
                self.on_error()


class InputLimit(OSError):
    pass


class DeadlineReader(io.RawIOBase):
    """Read at most a fixed amount of data before a monotonic deadline."""

    def __init__(self, connection, timeout, limit):
        super().__init__()
        self.connection = connection
        self.reset(timeout, limit)

    def reset(self, timeout, limit):
        self.deadline = time.monotonic() + timeout
        self.remaining = limit

    def readable(self):
        return True

    def readinto(self, target):
        if self.remaining <= 0:
            raise InputLimit('HTTP input limit exceeded')
        remaining_time = self.deadline - time.monotonic()
        if remaining_time <= 0:
            raise TimeoutError('HTTP input deadline exceeded')
        self.connection.settimeout(remaining_time)
        count = self.connection.recv_into(memoryview(target)[:self.remaining])
        self.remaining -= count
        return count
