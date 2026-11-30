import os, sys, json, queue, threading, subprocess, secrets, runpy
import builtins, hashlib, sqlite3
from pathlib import Path
import qwen_workspace_access as access
from qwen_transport import WorkerInput, worker_output
import qwen_native_agent as native

ROOT = Path(__file__).resolve().parent
ENGINE = ROOT / 'qwen_v089.py'
DEFAULT = Path(r'D:\AI\QDE-TestProject')
SANDBOX = Path(r'D:\AI\QDE-Sandbox')


def engine_worker(project, nonce):
    original_input = builtins.input
    inbox = queue.Queue(maxsize=4)

    def receive():
        try:
            pending = bytearray()
            pipe = sys.stdin.fileno()
            while chunk := os.read(pipe, 2048):
                pending.extend(chunk)
                while (boundary := pending.find(b'\n')) >= 0:
                    command = bytes(pending[:boundary]).rstrip(b'\r').decode('utf-8', 'replace')
                    del pending[:boundary + 1]
                    if command.startswith(native.STOP + ':'):
                        native.stop_control(command[len(native.STOP) + 1:])
                    else:
                        if command.startswith(native.PREFIX):
                            native.start_control(command)
                        inbox.put(command)
                if len(pending) > 30000:
                    break
        finally:
            inbox.put(None)

    threading.Thread(target=receive, daemon=True).start()

    def framed_input(prompt=''):
        if str(prompt).strip() == 'YOU >':
            native.start_control()
        print('\n' + nonce + json.dumps(str(prompt), ensure_ascii=False), flush=True)
        command = inbox.get()
        if command is None:
            raise EOFError
        return command
    builtins.input = framed_input
    sys.argv = [str(ENGINE), '--project', project]
    try:
        runpy.run_path(str(ENGINE), run_name='__main__')
    finally:
        builtins.input = original_input


def decode_line(line, nonce):
    line = line.rstrip('\r\n')
    if line.startswith(nonce):
        try:
            prompt = json.loads(line[len(nonce):])
            if isinstance(prompt, str):
                return ('prompt', prompt)
        except ValueError:
            pass
    return ('log', line)


def read_worker(proc, nonce, events, command_input, drained):
    try:
        for kind, value, overflow in worker_output(proc.stdout, decode_line, nonce):
            if overflow:
                events.put((proc, 'overflow', None))
            events.put((proc, kind, value))
    except OSError:
        events.put((proc, 'log', '[ERROR] Канал вывода движка закрыт.'))
    finally:
        try:
            proc.stdout.close()
        finally:
            command_input.finish()
            drained.set()


def monitor_worker(proc, events, drained):
    code = proc.wait()
    drained.wait(.5)
    events.put((proc, 'exit', code))


def history_rows(project):
    selected = project if isinstance(project, access.Project) else access.admit(project, ROOT)
    with selected.verified_root() as path:
        key = hashlib.sha256(os.path.normcase(str(path)).encode('utf-8')).hexdigest()[:24]
        db = ROOT / 'chat_history.db' if os.path.normcase(str(path)) == os.path.normcase(str(SANDBOX)) else ROOT / 'state_v05' / key / 'chat_history.db'
        for p in (db, *db.parents):
            info = p.lstat()
            if p.is_symlink() or getattr(info, 'st_file_attributes', 0) & 1024:
                raise ValueError('Linked history path denied')
        if not db.is_file() or db.stat().st_nlink != 1:
            raise ValueError('Invalid history file')
        conn = sqlite3.connect(db.as_uri() + '?mode=ro', uri=True, timeout=2)
        try:
            sql = 'SELECT substr(user, 1, 10000), substr(assistant, 1, 16000) FROM history ORDER BY id DESC LIMIT 25'
            return list(reversed(conn.execute(sql).fetchall()))
        finally:
            conn.close()


def main():
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk
    bg, panel, card = '#101218', '#171b24', '#202633'
    fg, muted, accent = '#e5e9f4', '#98a4ba', '#556ce5'
    root = tk.Tk()
    root.title('Qwen Dev Studio | 0.9.0')
    root.geometry('1160x800'); root.minsize(820, 720)
    root.configure(bg=bg)
    events = queue.Queue(maxsize=96)
    proc = None; command_input = None; state = 'stopped'; pending_project = None; closing = False
    review_incomplete = False
    project = str(DEFAULT if DEFAULT.is_dir() else SANDBOX)
    project_access = None
    path_text = tk.StringVar(value=project)
    status = tk.StringVar(value='OFFLINE')
    prompt_text = tk.StringVar(value='')
    mode = tk.StringVar(value='Agent')
    commands = []

    def label(parent, text='', **kw):
        return tk.Label(parent, text=text, bg=panel, fg=fg, anchor='w', font=('Segoe UI', 10), **kw)
    def button(parent, text, cmd, primary=False):
        return tk.Button(parent, text=text, command=cmd, bg=accent if primary else card,
                         fg=fg, activebackground='#35415c', activeforeground=fg,
                         disabledforeground='#6b7488', relief='flat', bd=0,
                         padx=12, pady=6, font=('Segoe UI', 10), cursor='hand2')

    side = tk.Frame(root, bg=panel, width=250, padx=14, pady=14)
    side.pack(side='left', fill='y'); side.pack_propagate(False)
    tk.Label(side, text='Qwen Dev Studio', bg=panel, fg=fg, font=('Segoe UI', 17, 'bold')).pack(anchor='w')
    tk.Label(side, text='LOCAL WORKSPACE / 0.9.0', bg=panel, fg=muted, font=('Segoe UI', 9)).pack(anchor='w', pady=(0,22))
    label(side, 'ПРОЕКТ').pack(anchor='w')
    tk.Label(side, textvariable=path_text, bg=panel, fg=muted, wraplength=218, justify='left', anchor='w').pack(fill='x', pady=(4,9))
    choose = button(side, 'Открыть папку проекта', lambda: choose_project())
    choose.pack(fill='x', pady=(0,18))
    label(side, 'ИНСТРУМЕНТЫ').pack(anchor='w', pady=(0,6))
    for caption, cmd in [('Файлы проекта','/files'),('Инспектор','/inspect'),('Индекс файлов','/index'),('Проверки проекта','/project-check'),('Навыки','/skills'),('Память','/memory'),('Индекс RAG','/rag-index'),('Статус RAG','/rag-status'),('Задачи','/task-status'),('Продолжить разработку','/develop-continue'),('Откат изменений','/undo'),('Справка','/help')]:
        b = button(side, caption, lambda c=cmd: send(c)); b.pack(fill='x', pady=2); commands.append(b)
    hist = button(side, 'История чата', lambda: show_history()); hist.pack(fill='x', pady=(10,0))
    restart = button(side, 'Перезапустить движок', lambda: switch(project)); restart.pack(side='bottom', fill='x')

    area = tk.Frame(root, bg=bg, padx=16, pady=14); area.pack(side='left', fill='both', expand=True)
    header = tk.Frame(area, bg=bg); header.pack(fill='x')
    tk.Label(header, text='Рабочая сессия', bg=bg, fg=fg, font=('Segoe UI', 18, 'bold')).pack(side='left')
    tk.Label(header, textvariable=status, bg=bg, fg='#8ac6a0', font=('Segoe UI', 10, 'bold')).pack(side='right')
    tk.Label(area, text='Qwen 4B  •  LM Studio  •  MCP  •  Local RAG', bg=bg, fg=muted, anchor='w').pack(fill='x', pady=(3,12))
    logs = tk.Frame(area, bg=panel); logs.pack(fill='both', expand=True)
    scroll = tk.Scrollbar(logs); scroll.pack(side='right', fill='y')
    output = tk.Text(logs, bg=panel, fg=fg, insertbackground=fg, relief='flat', wrap='word', padx=14, pady=12,
                     font=('Consolas', 11), yscrollcommand=scroll.set, state='disabled')
    output.pack(fill='both', expand=True); scroll.config(command=output.yview)
    for tag, color in [('user','#a5b4ff'),('ok','#82d5a5'),('error','#ff9999'),('meta','#95a3ba'),('plus','#82d5a5'),('minus','#ff9999'),('prompt','#f3c879')]:
        output.tag_configure(tag, foreground=color)
    approval = tk.Frame(area, bg=card, padx=12, pady=10)
    tk.Label(approval, textvariable=prompt_text, bg=card, fg='#f3c879', wraplength=610, justify='left').pack(side='left', fill='x', expand=True)
    button(approval, 'Нет', lambda: reply('no')).pack(side='right', padx=4)
    yes_button = button(approval, 'Да', lambda: reply('yes'), True); yes_button.pack(side='right', padx=4)
    composer = tk.Frame(area, bg=card, padx=10, pady=10); composer.pack(fill='x', pady=(10,0))
    entry = tk.Text(composer, height=3, bg=panel, fg=fg, insertbackground=fg, relief='flat', wrap='word', font=('Segoe UI', 11), padx=8, pady=8)
    entry.pack(fill='x')
    bar = tk.Frame(composer, bg=card); bar.pack(fill='x', pady=(8,0))
    selector = ttk.Combobox(bar, textvariable=mode, values=native.MODES, state='readonly', width=22); selector.pack(side='left')
    tk.Label(bar, text='Ctrl+Enter — отправить', bg=card, fg=muted).pack(side='left', padx=12)
    send_button = button(bar, 'Отправить', lambda: send_entry(), True); send_button.pack(side='right')

    def append(text, tag=''):
        output.configure(state='normal')
        output.insert('end', text+'\n', tag)
        count, = output.count('1.0', 'end-1c', 'chars') or (0,)
        if count > 2_097_152:
            output.delete('1.0', f'1.0+{count - 2_097_152}c')
        output.see('end'); output.configure(state='disabled')

    def set_state(value, question=''):
        nonlocal state
        state = value
        status.set({'stopped':'OFFLINE','starting':'CONNECTING','ready':'READY','busy':'WORKING','approval':'APPROVAL REQUIRED','closing':'STOPPING'}[value])
        ready = value == 'ready'
        for b in commands+[send_button]: b.configure(state='normal' if ready else 'disabled')
        for b in (choose, restart): b.configure(state='normal' if value in ('ready','stopped') else 'disabled')
        hist.configure(state='normal' if ready else 'disabled')
        if value == 'approval':
            prompt_text.set(question)
            yes_button.configure(state='normal' if not review_incomplete and question.rstrip().lower().endswith('[yes/no]') else 'disabled')
            approval.pack(fill='x', pady=(8,0), before=composer)
        else: approval.pack_forget()

    def start(selected):
        nonlocal proc, command_input, project, project_access, review_incomplete
        if not ENGINE.is_file():
            messagebox.showerror('Запуск', 'Проверь наличие qwen_v089.py и папки проекта.'); return
        try:
            selected.check()
        except access.AccessError as exc:
            messagebox.showerror('Запуск', str(exc)); return
        project_access = selected
        project = str(selected.root); path_text.set(project)
        nonce = '@QDE-' + secrets.token_hex(24) + ':'
        env = dict(os.environ, PYTHONUTF8='1', PYTHONIOENCODING='utf-8', PYTHONUNBUFFERED='1')
        env[access.PROJECT_ID_ENV] = selected.identity
        try:
            python = Path(sys.executable)
            if python.name.lower() == 'pythonw.exe': python = python.with_name('python.exe')
            proc = subprocess.Popen([str(python),'-u',str(Path(__file__).resolve()),'--worker',project,nonce],
                cwd=str(ROOT), env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        except OSError as exc:
            append(str(exc),'error'); set_state('stopped'); return
        owner = proc
        command_input = WorkerInput(proc.stdin, lambda: events.put((owner, 'input_failed', None)))
        threading.Thread(target=command_input.run, daemon=True).start()
        review_incomplete = False
        set_state('starting'); append('--- '+project+' ---','meta')
        drained = threading.Event()
        threading.Thread(target=read_worker, args=(proc, nonce, events, command_input, drained), daemon=True).start()
        threading.Thread(target=monitor_worker, args=(proc, events, drained), daemon=True).start()

    def finish_worker(final):
        owner = proc
        if owner is None or command_input is None:
            return
        idle = state in ('ready','starting')
        command_input.finish(final)
        set_state('closing')
        if idle:
            def finish_idle():
                if proc is owner and state == 'closing' and owner.poll() is None:
                    append('Движок без активной задачи превысил срок завершения.','meta')
                    try:
                        owner.terminate()
                    except OSError:
                        append('Windows пока не подтвердила остановку движка.','error')
            root.after(5000, finish_idle)

    def write(value):
        if proc is None or command_input is None or proc.poll() is not None: return False
        try:
            command_input.submit(value)
            return True
        except (OSError, ValueError):
            append('Соединение с движком закрыто.','error'); return False

    def send(value, agent_mode=None):
        nonlocal review_incomplete
        if state != 'ready' or not value.strip() or len(value.encode('utf-8')) > 10000:
            return False
        if not write(native.envelope(value, agent_mode) if agent_mode and not value.startswith('/') else value):
            return False
        review_incomplete = False
        append('YOU > '+value,'user')
        set_state('busy')
        return True
    def send_entry():
        text = ' '.join(entry.get('1.0','end-1c').splitlines()).strip()
        if not text or state != 'ready': return
        if send(text, mode.get()): entry.delete('1.0','end')
    def reply(value):
        if state == 'approval' and (value == 'no' or not review_incomplete) and write(value):
            append('APPROVAL > '+value,'prompt'); set_state('busy')
    def switch(p):
        nonlocal pending_project
        if state not in ('stopped', 'ready'):
            return
        try:
            selected = access.admit(p, ROOT)
        except access.AccessError as exc:
            messagebox.showerror('Проект', str(exc)); return
        if state == 'stopped': start(selected)
        elif state == 'ready' and command_input is not None:
            pending_project = selected
            finish_worker('/exit')
    def choose_project():
        path = filedialog.askdirectory(initialdir=project)
        if path: switch(path)
    def show_history():
        if project_access is None:
            messagebox.showinfo('История', 'Сначала откройте проект.'); return
        try: rows = history_rows(project_access)
        except (OSError, sqlite3.Error, ValueError) as exc:
            messagebox.showerror('История', str(exc)); return
        win = tk.Toplevel(root); win.title('История проекта — последние 25 диалогов'); win.geometry('800x600')
        t = tk.Text(win,bg=panel,fg=fg,wrap='word',font=('Segoe UI',11),padx=12,pady=12); t.pack(fill='both',expand=True)
        for u,a in rows: t.insert('end','YOU > '+u[:6000]+'\n\nQWEN > '+a[:12000]+'\n\n'+'-'*50+'\n')
        t.configure(state='disabled')
    def close():
        nonlocal closing, pending_project
        if state == 'stopped': root.destroy()
        elif state in ('ready', 'starting', 'closing') and command_input is not None:
            closing, pending_project = True, None
            finish_worker('/exit' if state == 'ready' else None)
        else: messagebox.showinfo('Движок занят','Дождись завершения текущего действия или отклони запрос подтверждения.')
    def pump():
        nonlocal proc, pending_project, command_input, review_incomplete
        for _ in range(250):
            try: owner, kind, value = events.get_nowait()
            except queue.Empty: break
            if owner is not proc: continue
            if kind == 'log':
                tag = 'error' if value.startswith('[ERROR]') else 'ok' if value.startswith(('[OK]','APPLIED.','[SUCCESS]','[DEVELOP] DONE')) else 'plus' if value.startswith('+') else 'minus' if value.startswith('-') else 'meta' if value.startswith('[') else ''
                append(value,tag)
            elif kind == 'overflow':
                review_incomplete = True
                if state == 'approval':
                    yes_button.configure(state='disabled')
            elif kind == 'input_failed':
                append('Канал команд движка закрыт.','error'); set_state('closing')
            elif kind == 'prompt' and state != 'closing':
                if value.strip() == 'YOU >':
                    review_incomplete = False
                    set_state('ready')
                elif value.rstrip().lower().endswith('[yes/no]'): append(value,'prompt'); set_state('approval',value)
                else:
                    append('Неизвестный запрос движка: '+value,'error')
                    set_state('approval', 'Неизвестный запрос. Нажми Нет для отмены: '+value)
            elif kind == 'exit':
                if command_input is not None:
                    command_input.finish()
                    command_input = None
                append('Движок остановлен. Код: '+str(value),'meta'); proc = None; set_state('stopped')
                if closing: root.destroy(); return
                if pending_project:
                    p,pending_project = pending_project,None; start(p)
        root.after(40,pump)

    entry.bind('<Control-Return>',lambda e:(send_entry(),'break')[1])
    root.protocol('WM_DELETE_WINDOW',close)
    set_state('stopped'); switch(project); root.after(40,pump); root.mainloop()


if __name__ == '__main__':
    if len(sys.argv)==4 and sys.argv[1]=='--worker': engine_worker(sys.argv[2],sys.argv[3])
    else: main()
