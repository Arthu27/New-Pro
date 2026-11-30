"""Bounded project map backed by the current project's existing database."""

import ast
import hashlib
import json
import posixpath
import re
from xml.etree import ElementTree
from pathlib import PurePosixPath
from qwen_execution import candidate_digest, evidence_scope
from qwen_workspace_access import SECRET_CONTENT

LIMIT = 180
MAX_SOURCE = 64_000
RULE_FILES = {'agents.md', 'contributing.md', 'pyproject.toml', 'package.json', 'tsconfig.json',
              'directory.build.props', 'requirements.txt', 'package-lock.json', 'global.json'}
ENTRY_FILES = {'main.py', '__main__.py', 'app.py', 'index.js', 'index.ts', 'program.cs', 'server.js', 'server.ts'}
JS_IMPORT = re.compile(r"""(?:\bfrom\s*|\brequire\s*\(\s*|\bimport\s*\(?\s*)['"]([^'"\r\n]+)['"]""")
DECLARATION = re.compile(r'(?m)^\s*(?P<signature>(?:export|public)\s+[^\n{;]{1,240})')
CS_USING = re.compile(r'(?m)^\s*(?:global\s+)?using\s+([\w.]+)\s*;')
SAFE_META = re.compile(r'^[\w./@+-]{1,160}$')


def is_test(path):
    parts = [part.lower() for part in PurePosixPath(path).parts]
    stem = PurePosixPath(parts[-1]).stem
    return (any(part in ('tests', 'test', '__tests__', 'spec') for part in parts[:-1])
            or stem.startswith('test_') or stem.endswith(('_test', '.test', '.spec'))
            or stem.endswith('tests') and parts[-1].endswith(('.cs', '.csproj')))


def is_rule(path):
    file = PurePosixPath(path)
    return file.name.lower() in RULE_FILES or file.suffix.lower() in ('.csproj', '.sln', '.props', '.targets')


def describe(path, data):
    file = PurePosixPath(path)
    source = data.decode('utf-8-sig')
    public, imports, entry, parsed = {}, set(), file.name.lower() in ENTRY_FILES, True
    rules, definitions, references = [], {}, {}
    if file.suffix.lower() in ('.py', '.pyw'):
        try:
            tree = ast.parse(source, filename=path)
        except (SyntaxError, ValueError, RecursionError):
            return {'public': {}, 'imports': [], 'parsed': False, 'entry': entry}
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                kind = 'class' if isinstance(node, ast.ClassDef) else 'function'
                if len(definitions) < 200:
                    definitions.setdefault(node.name, []).append({'kind':kind, 'line':node.lineno})
            if isinstance(node, (ast.Name, ast.Attribute)) and isinstance(node.ctx, ast.Load):
                symbol = node.id if isinstance(node, ast.Name) else node.attr
                if len(references) < 500 or symbol in references:
                    lines = references.setdefault(symbol, [])
                    if len(lines) < 20 and node.lineno not in lines:
                        lines.append(node.lineno)
            if isinstance(node, ast.Import):
                imports.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                module = '.' * node.level + (node.module or '')
                imports.add(module)
                imports.update(module + ('.' if node.module else '') + alias.name
                               for alias in node.names if alias.name != '*')
        def collect(nodes, prefix=''):
            nonlocal entry
            for node in nodes:
                if prefix == '' and isinstance(node, (ast.Assign, ast.AnnAssign)):
                    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                    for target in targets:
                        if isinstance(target, ast.Name) and not target.id.startswith('_'):
                            annotation = ast.dump(node.annotation) if isinstance(node, ast.AnnAssign) else None
                            public[target.id] = ['binding', annotation]
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and not node.name.startswith('_'):
                    name = prefix + node.name
                    if isinstance(node, ast.ClassDef):
                        public[name] = ['class', [ast.dump(base) for base in node.bases],
                                        [ast.dump(keyword) for keyword in node.keywords]]
                        collect(node.body, name + '.')
                    else:
                        public[name] = [type(node).__name__, ast.dump(node.args),
                                        ast.dump(node.returns) if node.returns else None]
                    public[name].append([ast.dump(decorator) for decorator in node.decorator_list])
                if isinstance(node, ast.If) and any(isinstance(child, ast.Name) and child.id == '__name__'
                                                    for child in ast.walk(node.test)):
                    entry = True
        collect(tree.body)
    elif file.suffix.lower() in ('.js', '.mjs', '.cjs', '.jsx', '.ts', '.tsx', '.cts', '.mts', '.cs'):
        imports.update(JS_IMPORT.findall(source))
        if file.suffix.lower() == '.cs':
            imports.update(CS_USING.findall(source))
        for match in DECLARATION.finditer(source):
            signature = re.split(r'=>|(?<![=!<>])=(?!=)', match['signature'], maxsplit=1)[0]
            public[' '.join(signature.split())] = []
        parsed = False
    elif file.name.lower() in ('package.json', 'tsconfig.json'):
        try:
            config = json.loads(source)
        except (ValueError, RecursionError):
            config, parsed = {}, False
        if isinstance(config, dict):
            for field in ('dependencies', 'devDependencies', 'peerDependencies', 'scripts', 'compilerOptions'):
                values = config.get(field)
                if isinstance(values, dict):
                    rules.extend(field + ':' + name for name in sorted(values) if SAFE_META.fullmatch(name))
                    if field.endswith('Dependencies') or field == 'dependencies':
                        imports.update(values)
    elif file.suffix.lower() == '.csproj':
        try:
            if '<!DOCTYPE' in source or '<!ENTITY' in source:
                raise ElementTree.ParseError('Project XML declarations are disabled')
            root = ElementTree.fromstring(source)
            for node in root.iter():
                kind = node.tag.rsplit('}', 1)[-1]
                include = node.get('Include', '').replace('\\', '/')
                if kind in ('PackageReference', 'ProjectReference') and SAFE_META.fullmatch(include):
                    imports.add(include)
                if kind in ('TargetFramework', 'OutputType') and SAFE_META.fullmatch(node.text or ''):
                    rules.append(kind + ':' + node.text)
        except ElementTree.ParseError:
            parsed = False
    elif is_rule(path):
        rules = [line.strip('# ') for line in source.splitlines()
                 if line.startswith('# ') and re.fullmatch(r'[\w .-]{1,100}', line.strip('# '))][:12]
    return {'public': public, 'imports': sorted(name for name in imports if SAFE_META.fullmatch(name)),
            'parsed': parsed, 'entry': entry, 'rules': rules[:30],
            'definitions': definitions, 'references': references}


class ProjectIntelligence:
    def __init__(self, db, inventory, snapshot, *, verify_snapshot=None):
        self.db, self.inventory, self.snapshot = db, inventory, snapshot
        self.verify_snapshot = verify_snapshot or snapshot
        db.execute('''CREATE TABLE IF NOT EXISTS native_architecture_v4 (
            path TEXT PRIMARY KEY, sha256 TEXT NOT NULL, facts TEXT NOT NULL,
            observed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)''')
        db.execute('''CREATE TABLE IF NOT EXISTS native_acceptance_v1 (
            operation TEXT PRIMARY KEY, candidate_sha256 TEXT NOT NULL, evidence TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)''')
        db.execute('''CREATE TABLE IF NOT EXISTS native_incident_v1 (
            id INTEGER PRIMARY KEY, path TEXT NOT NULL, kind TEXT NOT NULL, source_sha256 TEXT NOT NULL,
            impact TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(path, kind, source_sha256))''')
        db.execute('''CREATE TABLE IF NOT EXISTS native_experience_v1 (
            operation TEXT PRIMARY KEY, request TEXT NOT NULL, sources TEXT NOT NULL,
            proof TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)''')

    def record_incident(self, path, kind):
        if kind not in {'test_failure', 'build_failure'}:
            raise ValueError('Недопустимый тип диагностического события.')
        row = self.db.execute('SELECT sha256 FROM native_architecture_v4 WHERE path=?', (path,)).fetchone()
        data = self.snapshot(path) if row else None
        if data is None or hashlib.sha256(data).hexdigest() != row[0]:
            raise ValueError('Компонент не найден в актуальной карте проекта.')
        impact = self.impact(path)
        with self.db:
            self.db.execute('INSERT OR IGNORE INTO native_incident_v1(path,kind,source_sha256,impact) VALUES (?,?,?,?)',
                            (path, kind, row[0], json.dumps(impact, ensure_ascii=False)))
            incident_id = self.db.execute('SELECT id FROM native_incident_v1 WHERE path=? AND kind=? AND source_sha256=?',
                                          (path, kind, row[0])).fetchone()[0]
        return {'id':incident_id, 'status':'DIAGNOSTIC', 'kind':kind, 'impact':impact}

    def record_acceptance(self, operation, gate):
        with self.db:
            self.db.execute('INSERT INTO native_acceptance_v1(operation,candidate_sha256,evidence) VALUES (?,?,?)',
                            (operation, gate['candidate_sha256'], json.dumps(gate, ensure_ascii=False)))

    def record_experience(self, operation, request, changes, evidence):
        if not changes or SECRET_CONTENT.search(request) or evidence.get('runner') != 'bounded-functional':
            return False
        digest = candidate_digest(changes)
        if (evidence.get('status') != 'PASS' or evidence.get('candidate_sha256') != digest
                or not evidence.get('test_sha256') or not evidence.get('checks')):
            return False
        row = self.db.execute('SELECT evidence FROM native_acceptance_v1 WHERE operation=? AND candidate_sha256=?',
                              (operation, digest)).fetchone()
        gate = json.loads(row[0]) if row else {}
        scope = gate.get('scope') or {}
        if (gate.get('bounded_functional') != 'PASS' or not scope.get('tree')
                or scope.get('limited') or scope.get('omitted')):
            return False
        sources = {path:hashlib.sha256(text.encode()).hexdigest() for path, text in changes.items()}
        if not self.sources_current(sources):
            return False
        proof = {key:evidence[key] for key in ('runner', 'status', 'candidate_sha256', 'test_sha256', 'checks')}
        proof['tree'] = scope['tree']
        proof['contracts'] = {path: candidate_digest({
            'public': json.dumps(describe(path, text.encode())['public'], sort_keys=True)
        }) for path, text in changes.items()}
        with self.db:
            self.db.execute('INSERT OR IGNORE INTO native_experience_v1(operation,request,sources,proof) VALUES (?,?,?,?)',
                            (operation, request[:1200], json.dumps(sources), json.dumps(proof)))
        return True

    def sources_current(self, sources):
        for path, digest in sources.items():
            data = self.snapshot(path)
            if data is None or hashlib.sha256(data).hexdigest() != digest:
                return False
        return True

    def find_experience(self, request):
        words = set(re.findall(r'\w{4,}', request.casefold()))
        ranked = []
        for operation, old_request, sources, proof in self.db.execute(
                'SELECT operation,request,sources,proof FROM native_experience_v1 ORDER BY rowid DESC LIMIT 40'):
            similarity = len(words & set(re.findall(r'\w{4,}', old_request.casefold())))
            if similarity:
                ranked.append((similarity, operation, json.loads(sources), json.loads(proof)))
        result = []
        current_tree = None
        for _, operation, sources, proof in sorted(ranked, key=lambda item: -item[0]):
            if current_tree is None:
                scope = self.verification_scope({}, {})
                current_tree = scope['tree'] if not scope['omitted'] and not scope['limited'] else ''
            if proof.get('tree') == current_tree and self.sources_current(sources):
                result.append({'operation':operation, 'paths':list(sources),
                               'proof':{key:proof[key] for key in ('test_sha256', 'checks', 'candidate_sha256')},
                               'scope':'bounded_functional_only', 'evidence_status':'CURRENT'})
            elif self.experience_contracts_match(sources, proof.get('contracts', {})):
                result.append({'operation':operation, 'paths':list(sources), 'evidence_status':'HISTORICAL',
                               'diagnostic_method':'Изучите контракт и цепочку зависимостей. Сравните результаты '
                                                   'на границах модулей и повторите независимую проверку.'})
        return sorted(result, key=lambda item: item['evidence_status'] != 'CURRENT')[:2]

    def experience_contracts_match(self, sources, contracts):
        if not sources or contracts.keys() != sources.keys():
            return False
        for path, expected in contracts.items():
            data = self.snapshot(path)
            if data is None or len(data) > MAX_SOURCE:
                return False
            facts = describe(path, data)
            if not facts['parsed'] or not facts['public'] or candidate_digest({
                    'public': json.dumps(facts['public'], sort_keys=True)}) != expected:
                return False
        return True

    def verification_scope(self, changes, criteria):
        paths = self.inventory(LIMIT + 1)
        baseline = {}
        omitted = []
        for path in paths[:LIMIT]:
            data = self.snapshot(path)
            if data is None or len(data) > MAX_SOURCE:
                omitted.append(path)
            else:
                baseline[path] = data
        scope = evidence_scope(baseline, changes, criteria)
        scope['coverage'] = 'bounded_inventory'
        scope['omitted'] = len(omitted)
        scope['limited'] = len(paths) > LIMIT
        scope['omitted_paths_sha256'] = hashlib.sha256(json.dumps(sorted(omitted)).encode()).hexdigest()
        return scope

    def refresh(self, cancelled=lambda: False):
        names = self.inventory(LIMIT + 1)
        previous = dict(self.db.execute('SELECT path, sha256 FROM native_architecture_v4'))
        updated, omitted, seen = [], 0, set()
        for path in names[:LIMIT]:
            if cancelled():
                return {'status': 'CANCELLED'}
            data = self.snapshot(path)
            if data is None or len(data) > MAX_SOURCE:
                omitted += 1
                continue
            digest = hashlib.sha256(data).hexdigest()
            seen.add(path)
            if previous.get(path) != digest:
                facts = describe(path, data)
                updated.append((path, digest, json.dumps(facts, ensure_ascii=False)))
        with self.db:
            self.db.executemany('INSERT OR REPLACE INTO native_architecture_v4(path,sha256,facts) VALUES (?,?,?)',
                                updated)
            self.db.executemany('DELETE FROM native_architecture_v4 WHERE path=?',
                                [(path,) for path in previous.keys() - seen])
        rows = self.facts()
        return {'status': 'PARTIAL' if len(names) > LIMIT or omitted or
                any(not facts['parsed'] for facts in rows.values()) else 'PASS',
                'files': len(rows), 'updated': len(updated), 'reused': len(seen & previous.keys()) - sum(
                    path in previous for path, _, _ in updated), 'omitted': omitted,
                'entry_points': [p for p, facts in rows.items() if facts['entry']][:8],
                'tests': [p for p in rows if is_test(p)][:12],
                'rules': {p: rows[p].get('rules', [])[:5] for p in [p for p in rows if is_rule(p)][:8]}}

    def facts(self):
        return {path: json.loads(facts) for path, facts in
                self.db.execute('SELECT path, facts FROM native_architecture_v4 ORDER BY path')}

    def architecture_context(self, request):
        words = {word.casefold() for word in re.findall(r'[\w]+', request) if len(word) >= 3}
        ranked = []
        for path, facts in self.facts().items():
            symbols = {name.rsplit('.', 1)[-1].casefold() for name in facts['public']}
            stem = PurePosixPath(path).stem.casefold()
            score = 3 * len(words & symbols) + (2 if stem in words else 0)
            if score:
                ranked.append((-score, path))
        paths = tuple(path for _, path in sorted(ranked)[:2])
        context = self.review_context(paths) if paths else {'components':[], 'sources':[]}
        return {'source':'local_index_validated_by_refresh',
                'components':context['components'],
                'excerpts':[{key:item[key] for key in ('path', 'text', 'truncated')}
                            for item in context['sources'][:3]]}

    def lookup(self, symbol):
        # Accept the common model spelling of a bare function as a zero-argument call.
        symbol = symbol.strip().removesuffix('()').strip()
        if not symbol.isidentifier() or len(symbol) > 100:
            raise ValueError('Нужно точное имя символа.')
        definitions, references = [], []
        for path, facts in self.facts().items():
            definitions.extend({'path':path, **item} for item in facts.get('definitions', {}).get(symbol, ()))
            references.extend({'path':path, 'line':line} for line in facts.get('references', {}).get(symbol, ()))
        return {'definitions':definitions[:20], 'references':references[:30],
                'reference_kind':'syntactic_name_match'}

    def dependency_graph(self):
        rows = self.facts()
        edges = {path: [target for target in rows if target != path and any(
            self.imports_path(path, dependency, target) for dependency in facts['imports']
        )] for path, facts in rows.items()}
        # Tarjan components distinguish cycles from chains leading into cycles.
        seen, low, pending, active, cycles = {}, {}, [], set(), []

        def visit(path):
            seen[path] = low[path] = len(seen)
            pending.append(path)
            active.add(path)
            for target in edges[path]:
                if target not in seen:
                    visit(target)
                    low[path] = min(low[path], low[target])
                elif target in active:
                    low[path] = min(low[path], seen[target])
            if low[path] == seen[path]:
                component = []
                while pending:
                    target = pending.pop()
                    active.remove(target)
                    component.append(target)
                    if target == path:
                        break
                if len(component) > 1:
                    cycles.append(sorted(component))

        for path in edges:
            if path not in seen:
                visit(path)
        return {'edges':edges, 'cycles':sorted(cycles), 'source':'imports_in_index'}

    @staticmethod
    def imports_path(source, dependency, target):
        path = PurePosixPath(target)
        module = path.with_suffix('').as_posix().replace('/', '.').removesuffix('.__init__')
        if dependency.startswith(('./', '../')):
            normalized = posixpath.normpath(posixpath.join(posixpath.dirname(source), dependency))
            return normalized in (target, path.with_suffix('').as_posix(), posixpath.dirname(target)
                                  if path.stem == 'index' else target)
        if dependency.startswith('.') and PurePosixPath(source).suffix == '.py':
            dots = len(dependency) - len(dependency.lstrip('.'))
            parents = PurePosixPath(source).parts[:-dots]
            dependency = '.'.join((*parents, dependency[dots:])).rstrip('.')
        return bool(dependency) and (dependency == module or dependency.startswith(module + '.'))

    def impact(self, path):
        rows = self.facts()
        affected = {path}
        pending = [path]
        while pending:
            target = pending.pop()
            for name, facts in rows.items():
                if name not in affected and any(self.imports_path(name, dep, target) for dep in facts['imports']):
                    affected.add(name)
                    pending.append(name)
        facts = rows.get(path, {})
        tests = sorted(name for name in affected if is_test(name))[:12]
        extension = PurePosixPath(path).suffix.lower()
        checks = ['static', 'public-contract']
        if extension in ('.ts', '.tsx', '.cs', '.csproj'):
            checks.append('build')
        if extension in ('.py', '.js', '.mjs', '.cjs', '.ts', '.tsx', '.cs'):
            checks.append('tests')
        return {'path': path, 'dependents': sorted(affected - {path})[:15],
                'tests': tests, 'required_checks': checks,
                'public_symbols': sorted(name for name in facts.get('public', {}) if SAFE_META.fullmatch(name))[:20],
                'imports': facts.get('imports', [])[:15], 'entry': facts.get('entry', False)}

    def component_profile(self, path):
        facts = self.facts().get(path)
        if facts is None:
            return {'path':path, 'status':'UNKNOWN'}
        impact = self.impact(path)
        return {'path':path, 'status':'INDEXED' if facts['parsed'] else 'PARTIAL',
                'source':'indexed_imports_and_declarations',
                'contracts':impact['public_symbols'], 'test_mapping':impact['tests'],
                'imported_by':impact['dependents'], 'imports':impact['imports'],
                'entry_point':impact['entry'], 'checks':impact['required_checks']}

    def review_context(self, targets):
        rows = self.facts()
        components = [self.component_profile(path) for path in targets]
        related = []
        for profile in components:
            path = profile['path']
            imports = profile.get('imports', ())
            related.extend(name for name in rows if name != path and any(
                self.imports_path(path, dependency, name) for dependency in imports))
            related.extend(profile.get('test_mapping', ()))
            related.extend(profile.get('imported_by', ()))
        sources = []
        for path in dict.fromkeys((*targets, *related, *(p for p in rows if is_rule(p)))):
            if len(sources) >= 8:
                break
            data = self.snapshot(path)
            if data is None:
                continue
            limit = 760 if path in targets else 420
            sources.append({'path':path, 'sha256':hashlib.sha256(data).hexdigest(),
                            'text':data[:limit].decode('utf-8-sig', errors='ignore'),
                            'truncated':len(data) > limit})
        return {'components':components, 'sources':sources}

    def protect(self, before, changes, scope, intent):
        problems, partial = [], []
        for path, candidate in changes.items():
            old = before[path]
            if (scope and path not in scope) or self.verify_snapshot(path) != old:
                problems.append(path + ': файл вне плана либо исходник изменился')
                continue
            if is_rule(path) or old is not None and is_test(path):
                problems.append(path + ': существующие тесты, правила и манифесты защищены')
                continue
            after = describe(path, candidate.encode())
            if old is None:
                if intent not in ('feature', 'design', 'test') and not is_test(path):
                    problems.append(path + ': новый модуль вне профиля задачи')
                if not after['parsed']:
                    partial.append(path)
                continue
            original = describe(path, old)
            if any(after['public'].get(name) != signature for name, signature in original['public'].items()):
                problems.append(path + ': изменён существующий публичный контракт')
            if set(after['imports']) - set(original['imports']):
                problems.append(path + ': добавлены зависимости в существующем модуле')
            if not after['parsed'] or not original['parsed']:
                partial.append(path)
        return {'status': 'FAIL' if problems else 'PARTIAL' if partial else 'PASS',
                'problems': problems, 'partial': partial}
