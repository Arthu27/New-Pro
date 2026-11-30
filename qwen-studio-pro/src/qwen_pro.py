import io, os, sys, json, secrets, threading, subprocess, webbrowser
from pathlib import Path
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, parse_qs
import qwen_studio as studio
import qwen_workspace as workspace
import qwen_workspace_access as access
from qwen_transport import DeadlineReader, InputLimit, TRUNCATED_LINE, WorkerInput, worker_output
import qwen_native_agent as native

ROOT = Path(__file__).resolve().parent
PAGE = ROOT / 'qwen_pro.html'
TOKEN = secrets.token_urlsafe(32)
HTTP_HEADER_TIMEOUT = 3.0
HTTP_BODY_TIMEOUT = 3.0
HTTP_RESPONSE_TIMEOUT = 3.0
HTTP_HEADER_BYTES = 32 * 1024
HTTP_BODY_BYTES = 20000
MAX_EVENT_BYTES = 192 * 1024
EVENT_BUFFER_BYTES = 2 * 1024 * 1024
WORKER_STOP_GRACE = 5.0


class WorkspaceChanged(ValueError):
    pass


class Session:
    def __init__(self):
        self.lock = threading.RLock()
        self.events = deque(maxlen=4000)
        self.event_bytes = 0
        self.seq = 0
        self.proc = None
        self.input = None
        self.worker_exited = None
        self.exit_watch_started = False
        self.state = 'offline'
        self.project = ''
        self.project_access = None
        self.workspace_id = ''
        self.prompt = ''
        self.prompt_id = 0
        self.next_project = None
        self.stopping = False
        self.stop_slow = False
        self.stop_complete = threading.Event()
        self.operation_first = None
        self.review_incomplete = False
        self.native_active = False
        self.native_id = None

    def emit(self, kind, value):
        with self.lock:
            self.seq += 1
            event = {'id': self.seq, 'kind': kind, 'value': value}
            size = len(json.dumps(event, ensure_ascii=False).encode('utf-8')) + 2
            if size > MAX_EVENT_BYTES:
                event.update(kind='log', value=TRUNCATED_LINE)
                size = len(json.dumps(event, ensure_ascii=False).encode('utf-8')) + 2
                self.review_incomplete = True
            while self.events and (len(self.events) >= self.events.maxlen
                                   or self.event_bytes + size > EVENT_BUFFER_BYTES):
                dropped_size, dropped_event = self.events.popleft()
                self.event_bytes -= dropped_size
                if self.operation_first is not None and dropped_event['id'] >= self.operation_first:
                    self.review_incomplete = True
            self.events.append((size, event))
            self.event_bytes += size

    def start(self, project):
        with self.lock:
            if self.stopping:
                raise ValueError('Studio завершает работу.')
            if self.proc is not None:
                raise ValueError('Engine already running')
            selected = project if isinstance(project, access.Project) else access.admit(project, ROOT)
            if isinstance(project, access.Project):
                selected.check()
            if not (ROOT/'qwen_v089.py').is_file():
                raise ValueError('Missing qwen_v089.py')
            nonce = '@QDE-' + secrets.token_hex(24) + ':'
            self.project_access = selected
            self.project, self.state, self.prompt = str(selected.root), 'starting', ''
            self.workspace_id = secrets.token_urlsafe(18)
            self.events.clear()
            self.event_bytes = 0
            self.operation_first = None
            self.review_incomplete = False
            self.native_active = False
            self.native_id = None
            self.stop_slow = False
            self.emit('reset', self.project)
            exe = Path(sys.executable)
            if exe.name.lower() == 'pythonw.exe':
                exe = exe.with_name('python.exe')
            env = dict(os.environ, PYTHONUTF8='1', PYTHONIOENCODING='utf-8', PYTHONUNBUFFERED='1')
            env[access.PROJECT_ID_ENV] = selected.identity
            try:
                self.proc = subprocess.Popen([str(exe), '-u', str(ROOT/'qwen_studio.py'), '--worker', self.project, nonce],
                    cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    env=env,
                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            except OSError:
                self.state = 'offline'
                raise
            proc = self.proc
            drained = threading.Event()
            self.worker_exited = threading.Event()
            self.exit_watch_started = False
            self.input = WorkerInput(proc.stdin, lambda: self.writer_failed(proc))
            threading.Thread(target=self.input.run, daemon=True).start()
            threading.Thread(target=self.read, args=(proc, nonce, drained), daemon=True).start()
            threading.Thread(target=self.monitor_worker, args=(proc, self.worker_exited, drained), daemon=True).start()

    def on_worker_output(self, proc, kind, value, *, overflow):
        with self.lock:
            if self.proc is not proc:
                return False
            if kind != 'prompt':
                self.review_incomplete |= overflow
                self.emit('log', value)
            elif self.state != 'closing':
                self.prompt = value.strip()
                self.prompt_id += 1
                self.state = 'ready' if self.prompt == 'YOU >' else 'approval'
                if self.state == 'ready':
                    self.operation_first = None
                    self.review_incomplete = False
                    self.native_active = False
                    self.native_id = None
                else:
                    self.review_incomplete |= overflow
                self.emit('prompt', self.prompt)
            return True

    def writer_failed(self, proc):
        with self.lock:
            if self.proc is proc:
                self.begin_worker_exit(None, idle=self.state in ('ready', 'starting'))
                self.emit('log', '[ERROR] Канал команд движка закрыт.')

    def read(self, proc, nonce, drained):
        try:
            for kind, value, overflow in worker_output(proc.stdout, studio.decode_line, nonce):
                if not self.on_worker_output(proc, kind, value, overflow=overflow):
                    break
        except OSError:
            self.on_worker_output(proc, 'log', '[ERROR] Канал вывода движка закрыт.', overflow=True)
        finally:
            try:
                proc.stdout.close()
            finally:
                with self.lock:
                    if self.proc is proc and self.input is not None:
                        self.input.finish()
                drained.set()

    def monitor_worker(self, proc, exited, drained):
        code = proc.wait()
        exited.set()
        drained.wait(.5)
        with self.lock:
            if self.proc is not proc:
                return
            if self.input is not None:
                self.input.finish()
            self.proc, self.input, self.worker_exited = None, None, None
            self.state, self.prompt, self.stop_slow = 'offline', '', False
            self.emit('exit', code)
            target, self.next_project = self.next_project, None
            if self.stopping:
                self.stop_complete.set()
            elif target:
                try: self.start(target)
                except (OSError, ValueError) as e: self.emit('log', '[ERROR] '+str(e))

    def begin_worker_exit(self, final, *, idle):
        """Called with the session lock held; safe escalation only before a task."""
        self.state, self.prompt = 'closing', ''
        if self.input is not None:
            self.input.finish(final)
        if self.worker_exited is not None and not self.exit_watch_started:
            self.exit_watch_started = True
            threading.Thread(target=self.limit_worker_exit,
                             args=(self.proc, self.worker_exited, idle), daemon=True).start()

    def limit_worker_exit(self, proc, exited, idle):
        if exited.wait(WORKER_STOP_GRACE):
            return
        with self.lock:
            if self.proc is not proc or exited.is_set():
                return
            self.stop_slow = True
            if not idle:
                self.emit('log', '[INFO] Studio ждёт завершения текущей операции движка.')
                return
            self.emit('log', '[WARN] Движок без активной задачи превысил срок завершения.')
        try:
            proc.terminate()
        except OSError:
            self.on_worker_output(proc, 'log', '[WARN] Windows пока не подтвердила остановку движка.', overflow=False)

    def write(self, text):
        if self.proc is None or self.input is None or self.proc.poll() is not None:
            raise ValueError('Engine offline')
        self.input.submit(text)

    def require_workspace(self, expected):
        # Call with self.lock held so the validated project cannot change before use.
        if not self.workspace_id or expected != self.workspace_id or self.state == 'closing' or self.stopping:
            raise WorkspaceChanged('Рабочая область изменилась. Повторите действие в текущем проекте.')

    def send(self, text, workspace_id, mode=None):
        with self.lock:
            self.require_workspace(workspace_id)
            if self.state != 'ready': raise ValueError('Engine not ready')
            if not isinstance(text, str) or not text.strip() or len(text.encode('utf-8')) > 10000 or any(ord(c)<32 for c in text):
                raise ValueError('Invalid single-line message')
            text = text.strip()
            if text.startswith((native.PREFIX,native.STOP)) or mode is not None and mode not in native.MODES:
                raise ValueError('Invalid agent request')
            is_agent = not text.lstrip().startswith('/')
            operation_id = secrets.token_hex(16) if is_agent else None
            self.write(native.envelope(text, mode or 'Agent', operation_id) if is_agent else text)
            self.native_active = is_agent
            self.native_id = operation_id
            self.state, self.prompt = 'busy', ''
            self.review_incomplete = False
            self.operation_first = self.seq + 1
            self.emit('user', text)

    def cancel_agent(self, workspace_id, operation_id):
        with self.lock:
            self.require_workspace(workspace_id)
            if self.state != 'busy' or not self.native_active or not self.native_id or self.native_id != operation_id:
                raise ValueError('Нет активного агентного шага для остановки.')
            self.write(native.STOP + ':' + operation_id)
            self.emit('log', '[AGENT] Запрошена остановка.')

    def approve(self, value, prompt_id, workspace_id):
        with self.lock:
            self.require_workspace(workspace_id)
            if self.state != 'approval' or prompt_id != self.prompt_id:
                raise ValueError('Approval is no longer current')
            if value not in ('yes','no') or (value == 'yes' and not self.prompt.lower().endswith('[yes/no]')):
                raise ValueError('Unsupported approval')
            if value == 'yes' and self.review_incomplete:
                raise ValueError('Часть вывода недоступна. Отклоните действие и повторите задачу.')
            self.write(value)
            self.state, self.prompt = 'busy', ''
            self.emit('decision', value)

    def switch(self, project):
        with self.lock:
            if not isinstance(project, str) or not project.strip(): raise ValueError('Project path required')
            if self.stopping or self.state not in ('offline', 'ready'):
                raise ValueError('Finish or decline current operation first')
            selected = access.admit(project, ROOT)
            if self.state == 'offline':
                self.start(selected)
            else:
                self.next_project = selected
                self.begin_worker_exit('/exit', idle=True)

    def request_shutdown(self, *, interrupted=False):
        with self.lock:
            if self.stopping:
                return False
            if not interrupted and self.state in ('busy', 'approval'):
                raise ValueError('Дождитесь завершения задачи или отклоните подтверждение.')
            self.stopping = True
            self.next_project = None
            if self.proc is None:
                self.state, self.prompt = 'offline', ''
                self.stop_complete.set()
            else:
                final = {'ready': '/exit', 'approval': 'no'}.get(self.state)
                self.begin_worker_exit(final, idle=self.state in ('starting', 'ready'))
            return True

    def snapshot(self, after):
        with self.lock:
            oldest = self.events[0][1] if self.events else None
            gap = bool(oldest and oldest['kind'] != 'reset' and after < oldest['id'] - 1)
            return {'state':self.state,'project':self.project,'prompt':self.prompt,'prompt_id':self.prompt_id,
                    'workspace': self.workspace_id if self.state != 'closing' and not self.stopping else '',
                    'events':[e for _, e in self.events if e['id'] > after], 'last':self.seq,
                    'gap':gap, 'stopping':self.stopping, 'stop_slow':self.stop_slow,
                    'review_incomplete':self.review_incomplete, 'native_active':self.native_active,
                    'native_id':self.native_id}

S = Session()

class LocalServer(ThreadingHTTPServer):
    request_queue_size = 16

    def __init__(self, address, handler, *, workers=16):
        self.slots = threading.BoundedSemaphore(workers)
        self.stop_reported = threading.Event()
        super().__init__(address, handler)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            try:
                request.settimeout(.1)
                request.sendall(b'HTTP/1.0 503 Service Unavailable\r\nConnection: close\r\nContent-Length: 0\r\n\r\n')
            except OSError:
                pass
            finally:
                self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.rfile.close()
        self.incoming = DeadlineReader(self.connection, HTTP_HEADER_TIMEOUT, HTTP_HEADER_BYTES)
        self.rfile = io.BufferedReader(self.incoming)

    def handle(self):
        try:
            super().handle()
        except (InputLimit, ConnectionError):
            self.close_connection = True

    def log_message(self, *args): pass
    def respond(self, obj, status=200, html=False):
        body = obj if html else json.dumps(obj, ensure_ascii=False).encode('utf-8')
        self.connection.settimeout(HTTP_RESPONSE_TIMEOUT)
        self.send_response(status)
        self.send_header('Connection','close')
        self.send_header('Content-Type','text/html; charset=utf-8' if html else 'application/json; charset=utf-8')
        self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Referrer-Policy','no-referrer')
        self.send_header('Content-Security-Policy',"default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; img-src 'self' data:; base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
        self.send_header('Content-Length',str(len(body)))
        try:
            self.end_headers()
            self.wfile.write(body)
        except (ConnectionError, TimeoutError):
            self.close_connection = True
            return False
        return True

    def host_ok(self): return self.headers.get('Host') == '127.0.0.1:'+str(self.server.server_port)
    def auth(self):
        token = self.headers.get('X-QDE-Token', '')
        return self.host_ok() and token.isascii() and secrets.compare_digest(token, TOKEN)

    def browse(self, route, query):
        if len(query) > 8192:
            return self.respond({'error': 'Слишком длинный запрос.'}, 400)
        try:
            args = parse_qs(query, keep_blank_values=True, errors='strict', max_num_fields=8)
            if any(len(values) != 1 for values in args.values()):
                raise ValueError
            args = {key: values[0] for key, values in args.items()}
        except ValueError:
            return self.respond({'error': 'Недопустимый запрос.'}, 400)
        generation = args.get('workspace')
        with S.lock:
            project = S.project_access if generation == S.workspace_id and S.state != 'closing' and not S.stopping else None
        if project is None:
            return self.respond({'error': 'Рабочая область изменилась. Откройте файл снова.'}, 409)
        try:
            result = workspace.browse(project, route, args)
        except workspace.BrowseError as exc:
            return self.respond({'error': str(exc)}, 400)
        except OSError:
            return self.respond({'error': 'Файл или папка недоступны.'}, 400)
        with S.lock:
            current = generation == S.workspace_id and S.state != 'closing' and not S.stopping
        if not current:
            return self.respond({'error': 'Рабочая область изменилась. Откройте файл снова.'}, 409)
        return self.respond(result)
    def do_GET(self):
        url = urlsplit(self.path)
        if self.host_ok() and url.path == '/': return self.respond(PAGE.read_bytes(),html=True)
        if not self.auth(): return self.respond({'error':'Unauthorized'},403)
        if url.path in ('/workspace/list', '/workspace/file', '/workspace/search'):
            return self.browse(url.path.rsplit('/', 1)[1], url.query)
        try:
            if url.path == '/state':
                state = S.snapshot(max(0,int(parse_qs(url.query).get('after',['0'])[0])))
                sent = self.respond(state)
                if sent and state['stopping'] and state['state'] == 'offline':
                    self.server.stop_reported.set()
                return
            if url.path == '/history':
                expected = parse_qs(url.query, keep_blank_values=True, max_num_fields=1).get('workspace', [None])[0]
                with S.lock:
                    S.require_workspace(expected)
                    if S.state != 'ready': raise ValueError('Engine not ready')
                    selected = S.project_access
                rows = studio.history_rows(selected)
                with S.lock:
                    S.require_workspace(expected)
                return self.respond({'rows':[[u[:10000],a[:16000]] for u,a in rows]})
            return self.respond({'error':'Not found'},404)
        except WorkspaceChanged as e: return self.respond({'error':str(e)},409)
        except (ValueError, OSError, studio.sqlite3.Error) as e: return self.respond({'error':str(e)},400)

    def do_POST(self):
        origin = 'http://127.0.0.1:'+str(self.server.server_port)
        if not self.auth() or self.headers.get('Origin') != origin: return self.respond({'error':'Unauthorized'},403)
        try:
            lengths = self.headers.get_all('Content-Length', [])
            if (len(lengths) != 1 or self.headers.get_all('Transfer-Encoding') is not None
                    or len(lengths[0]) > 5 or not lengths[0].isascii() or not lengths[0].isdecimal()):
                raise ValueError('Недопустимый размер запроса.')
            n = int(lengths[0])
            if not 0 < n <= HTTP_BODY_BYTES: raise ValueError('Недопустимый размер запроса.')
            self.incoming.reset(HTTP_BODY_TIMEOUT, n)
            raw = self.rfile.read(n)
            if len(raw) != n: raise ValueError('Неполный запрос.')
            data = json.loads(raw)
            if not isinstance(data,dict): raise ValueError('Invalid request')
            path = urlsplit(self.path).path
            if path == '/send': S.send(data.get('text'), data.get('workspace'), data.get('mode'))
            elif path == '/agent/cancel': S.cancel_agent(data.get('workspace'), data.get('id'))
            elif path == '/approve': S.approve(data.get('value'),data.get('prompt_id'), data.get('workspace'))
            elif path == '/project': S.switch(data.get('project'))
            elif path == '/shutdown':
                first = S.request_shutdown()
                try:
                    complete = S.stop_complete.is_set()
                    sent = self.respond({'ok':True, 'complete':complete})
                    if sent and complete:
                        self.server.stop_reported.set()
                finally:
                    if first:
                        threading.Thread(target=self.close_when_stopped, daemon=True).start()
                return
            else: return self.respond({'error':'Not found'},404)
            return self.respond({'ok':True})
        except WorkspaceChanged as e: return self.respond({'error':str(e)},409)
        except TimeoutError: return self.respond({'error':'Истекло время приёма запроса.'},408)
        except (ValueError, OSError, TypeError, RecursionError) as e: return self.respond({'error':str(e)},400)

    def close_when_stopped(self):
        S.stop_complete.wait()
        self.server.stop_reported.wait(2)
        self.server.shutdown()

def main():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('--no-browser', action='store_true')
    parser.add_argument('--project', type=Path)
    args = parser.parse_args()
    server = LocalServer(('127.0.0.1',0),Handler)
    try:
        try:
            project = args.project
            if project is None:
                project = studio.DEFAULT if studio.DEFAULT.is_dir() else studio.SANDBOX
            S.start(str(project))
        except (OSError,ValueError) as e:
            S.emit('log','[ERROR] '+str(e))
        url = f'http://127.0.0.1:{server.server_port}/#{TOKEN}'
        print('Qwen Dev Studio Pro:',url,flush=True)
        if not args.no_browser: webbrowser.open(url)
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        S.request_shutdown(interrupted=True)
        server.server_close()
        while not S.stop_complete.is_set():
            try:
                if not S.stop_complete.wait(10):
                    print('Studio: ожидание завершения текущей операции движка.', flush=True)
            except KeyboardInterrupt:
                print('Studio: завершение уже запрошено.', flush=True)


if __name__ == '__main__':
    main()
