"""Deterministic cross-file checks and opt-in browser smoke tests."""
from __future__ import annotations
from html.parser import HTMLParser
from urllib.parse import urlsplit,unquote
from pathlib import PurePosixPath,Path
import posixpath,re,json
from engine import EngineError,static_checks,clipped

class Page(HTMLParser):
    def __init__(self): super().__init__(convert_charrefs=True); self.ids=set(); self.assets=[]; self.handlers=[]; self.scripts=[]; self.inline=[]; self.in_script=False; self.has_html=False
    def handle_starttag(self,tag,attrs):
        a=dict(attrs)
        if tag=='html': self.has_html=True
        if a.get('id'): self.ids.add(a['id'])
        for k,v in attrs:
            if k.startswith('on') and v: self.handlers.append(v)
        if tag=='script':
            if a.get('src'): self.scripts.append(a['src']); self.assets.append(a['src'])
            else: self.in_script=True
        if tag=='link' and 'stylesheet' in (a.get('rel') or '').split() and a.get('href'): self.assets.append(a['href'])
    def handle_endtag(self,tag):
        if tag=='script': self.in_script=False
    def handle_data(self,data):
        if self.in_script: self.inline.append(data)

def local_ref(page,url):
    p=urlsplit(url)
    if p.scheme or p.netloc or not p.path: return None
    path=unquote(p.path)
    if path.startswith('/'): return posixpath.normpath(path.lstrip('/'))
    return posixpath.normpath(posixpath.join(posixpath.dirname(page),path))

def check_project(ws,staged,node_check=False):
    checked,errors=static_checks(staged,node_check); warnings=[]
    def read(rel):
        if rel in staged: return staged[rel]
        try: return ws.read_large(rel)
        except (EngineError,OSError): return None
    pages=[f for f in staged if f.lower().endswith(('.html','.htm'))]
    # Include existing HTML affected by changed JS/CSS, but do not fail on unrelated old defects.
    changed_assets={f for f in staged if f.lower().endswith(('.js','.mjs','.cjs','.css'))}
    for f in ws.inventory(limit=400):
        if f in pages or not f.lower().endswith(('.html','.htm')) or not changed_assets: continue
        content=read(f)
        if not content: continue
        p=Page(); p.feed(content)
        if any(local_ref(f,a) in changed_assets for a in p.assets): pages.append(f)
    for rel in pages:
        html=read(rel)
        if html is None: continue
        p=Page(); p.feed(html); p.close(); js=list(p.inline)
        for url in p.assets:
            target=local_ref(rel,url)
            if target is None: continue
            source=read(target)
            if source is None:
                # Asset may be too large/blocked; do not falsely mark an existing file missing.
                try: exists=ws.path(target).is_file()
                except EngineError: exists=False
                if exists: warnings.append(f'{rel}: asset not inspected {target}')
                else: errors.append(f'{rel}: missing local asset {target}')
            elif url in p.scripts: js.append(source)
        scripts='\n'.join(js)
        # Heuristic: static ID references. Dynamically rendered IDs are possible, so advisory.
        for id_ in sorted(set(re.findall(r'''getElementById\(\s*["']([^"']+)["']\s*\)''',scripts)) - p.ids):
            warnings.append(f'{rel}: JS refers to ID absent from static HTML: {id_}')
        if p.handlers: warnings.append(f'{rel}: inline event handlers need browser verification')
        checked.append(rel+': local HTML asset links; static JS ID heuristic')
    return checked,errors,warnings

class BrowserError(Exception): pass

def browser_smoke(ws,entry='index.html',assertions=(),executable=None):
    """Use a fresh offline browser context, fulfill only approved project text files.
    Not an OS sandbox; no access to the user's browser profile. Requires explicit approval.
    """
    from playwright.sync_api import sync_playwright
    entry=entry.replace('\\','/'); ws.path(entry)
    if not entry.lower().endswith(('.html','.htm')): raise BrowserError('HTML entry required')
    mime={'.html':'text/html','.htm':'text/html','.js':'application/javascript','.mjs':'application/javascript','.css':'text/css','.json':'application/json','.txt':'text/plain'}
    origin='https://qde-preview.invalid'; issues=[]; checks=[]; blocked=[]; seen=[]
    def route_handler(route):
        p=urlsplit(route.request.url)
        if p.scheme!='https' or p.netloc!='qde-preview.invalid' or route.request.method!='GET':
            blocked.append(route.request.url[:200]); route.abort(); return
        rel=unquote(p.path).lstrip('/')
        try:
            ext=PurePosixPath(rel).suffix.lower()
            if ext not in mime: raise EngineError('unsupported preview asset')
            text=ws.read_large(rel)
            if text is None: raise EngineError('missing preview asset')
            route.fulfill(status=200,content_type=mime[ext]+'; charset=utf-8',body=text,headers={'Cache-Control':'no-store','Content-Security-Policy':"default-src 'self' data:; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; connect-src 'none'; form-action 'none'; object-src 'none'; frame-src 'none'; base-uri 'none'"})
            seen.append(rel)
        except (EngineError,OSError):
            issues.append('Missing/unsupported local asset: '+rel); route.fulfill(status=404,body='Not available')
    with sync_playwright() as pw:
        options={'headless':True,'chromium_sandbox':True}
        if executable: options['executable_path']=executable
        browser=pw.chromium.launch(**options)
        try:
            for width,height in ((1280,800),(390,844)):
                context=browser.new_context(viewport={'width':width,'height':height},offline=True,service_workers='block',accept_downloads=False)
                context.route('**/*',route_handler)
                if hasattr(context,'route_web_socket'): context.route_web_socket('**/*',lambda ws_:ws_.close())
                page=context.new_page(); page.set_default_timeout(2500)
                page.on('pageerror',lambda e:issues.append(f'{width}px JS: {e}'))
                page.on('console',lambda msg:issues.append(f'{width}px console: {msg.text[:500]}') if msg.type=='error' else None)
                page.on('dialog',lambda dialog:dialog.dismiss())
                page.on('popup',lambda popup:popup.close())
                try:
                    page.goto(origin+'/'+entry,wait_until='domcontentloaded',timeout=8000)
                    page.wait_for_timeout(500)
                    checks.append(f'{width}px page loaded')
                    if page.evaluate('document.documentElement.scrollWidth > innerWidth + 2'): issues.append(f'{width}px horizontal overflow')
                    for selector in assertions[:10]:
                        try:
                            if not page.locator(selector).first.is_visible(): issues.append(f'{width}px not visible: {selector}')
                            else: checks.append(f'{width}px visible: {selector}')
                        except Exception as e: issues.append(f'{width}px invalid/missing selector: {selector}: {str(e)[:200]}')
                    # Check actual same-page anchor target presence, independent of CSS visibility.
                    missing=page.evaluate("""() => [...document.querySelectorAll('a[href^="#"]')].map(a=>a.getAttribute('href')).filter(h=>h.length>1&&!document.getElementById(h.slice(1)))""")
                    issues.extend(f'{width}px missing DOM anchor {h}' for h in missing)
                except Exception as e: issues.append(f'{width}px browser check failed: {str(e)[:500]}')
                finally: context.close()
        finally: browser.close()
    return {'checks':checks,'errors':issues,'external_blocked':blocked,'assets':sorted(set(seen))}
