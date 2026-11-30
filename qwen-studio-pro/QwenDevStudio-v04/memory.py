"""Bounded, local-only lexical project index and durable project notes."""
from __future__ import annotations
import contextlib, json, re, sqlite3, time
from pathlib import Path

MAX_INDEX_FILES = 400
MAX_INDEX_BYTES = 6_000_000
TOKEN = re.compile(r'[\w-]{2,}', re.UNICODE)

def terms(text):
    return set(TOKEN.findall(text.casefold()))

def excerpts(text, size=1200):
    lines=text.splitlines(keepends=True)
    out=[]; buf=''; start=1
    for n,line in enumerate(lines,1):
        if buf and len(buf)+len(line)>size:
            out.append((start,buf)); buf=''; start=n
        if len(line)>size:
            for i in range(0,len(line),size): out.append((n,line[i:i+size]))
        else:
            if not buf: start=n
            buf+=line
    if buf: out.append((start,buf))
    return out

class Memory:
    def __init__(self,path):
        self.path=Path(path)
        with self.connect() as c:
            c.executescript('''CREATE TABLE IF NOT EXISTS notes(id INTEGER PRIMARY KEY, text TEXT NOT NULL, created INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS tasks(id INTEGER PRIMARY KEY, task TEXT NOT NULL, status TEXT NOT NULL, files TEXT NOT NULL, created INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS chunks(path TEXT NOT NULL, line INTEGER NOT NULL, text TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS chunks_path ON chunks(path);''')
    @contextlib.contextmanager
    def connect(self):
        c=sqlite3.connect(self.path,timeout=5)
        c.execute('PRAGMA secure_delete=ON')
        try:
            with c: yield c
        finally: c.close()
    def note(self,text):
        with self.connect() as c:
            c.execute('INSERT INTO notes(text,created) VALUES(?,?)',(text[:1500],int(time.time())))
            c.execute('DELETE FROM notes WHERE id NOT IN (SELECT id FROM notes ORDER BY id DESC LIMIT 100)')
    def notes(self,limit=8):
        with self.connect() as c: return [r[0] for r in c.execute('SELECT text FROM notes ORDER BY id DESC LIMIT ?',(limit,))]
    def record(self,task,status,files=()):
        with self.connect() as c:
            c.execute('INSERT INTO tasks(task,status,files,created) VALUES(?,?,?,?)',(task[:1500],status,json.dumps(list(files),ensure_ascii=False),int(time.time())))
            c.execute('DELETE FROM tasks WHERE id NOT IN (SELECT id FROM tasks ORDER BY id DESC LIMIT 200)')
    def history(self,limit=12):
        with self.connect() as c: return list(c.execute('SELECT id,task,status,files FROM tasks ORDER BY id DESC LIMIT ?',(limit,)))
    def clear(self):
        with self.connect() as c:
            for table in ('notes','tasks','chunks'): c.execute('DELETE FROM '+table)
    def refresh(self,ws):
        # Atomic replacement; stale/deleted files cannot stay in the next index.
        from engine import EngineError, SECRET_TEXT
        rows=[]; total=0; count=0; skipped=0; capped=False
        for rel in ws.inventory(limit=MAX_INDEX_FILES+1):
            if count>=MAX_INDEX_FILES: capped=True; break
            try: text=ws.read_large(rel)
            except (EngineError,OSError): skipped+=1; continue
            if not text or SECRET_TEXT.search(text): skipped+=1; continue
            n=len(text.encode('utf-8'))
            if total+n>MAX_INDEX_BYTES: capped=True; break
            total+=n; count+=1
            rows.extend((rel,line,chunk) for line,chunk in excerpts(text))
        with self.connect() as c:
            c.execute('DELETE FROM chunks'); c.executemany('INSERT INTO chunks(path,line,text) VALUES(?,?,?)',rows)
        return {'files':count,'chunks':len(rows),'bytes':total,'skipped':skipped,'capped':capped}
    def retrieve(self,query,limit=5):
        q=terms(query)
        if not q: return []
        ranked=[]
        with self.connect() as c:
            for path,line,content in c.execute('SELECT path,line,text FROM chunks'):
                score=5*len(q & terms(path))+len(q & terms(content))
                if score: ranked.append((score,path,line,content))
        ranked.sort(key=lambda r:(-r[0],r[1],r[2]))
        return [{'path':p,'line':line,'text':s} for _,p,line,s in ranked[:limit]]
