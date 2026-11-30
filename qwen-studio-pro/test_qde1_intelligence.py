import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

here = Path(__file__).resolve().parent
sys.path.insert(0, str(here / 'src' if (here / 'src').is_dir() else here / 'qde1-native-agent'))
from qwen_project_intelligence import ProjectIntelligence
from qwen_execution import blocked_execution, candidate_digest, evidence_scope, quality_gate
from qde1_benchmark_fixtures import PROJECTS, TASKS, generate


class IntelligenceTests(unittest.TestCase):
    def test_experience_requires_evidence_and_current_sources(self):
        changed = {'logic.py': self.files['logic.py'].decode()}
        self.project.refresh()
        gate = {'status':'INCOMPLETE', 'bounded_functional':'PASS'}
        runtime = {'runner':'bounded-functional', 'status':'PASS',
                   'candidate_sha256':candidate_digest(changed), 'test_sha256':'suite', 'checks':5}
        scope = self.project.verification_scope(changed, {'policy':'native-v1', 'test':'suite'})
        self.project.record_acceptance('verified', {**gate, 'candidate_sha256':candidate_digest(changed), 'scope':scope})
        self.assertFalse(self.project.record_experience('wrong', 'logic total', changed, runtime))
        self.assertFalse(self.project.record_experience('verified', 'logic total', changed, {**runtime, 'status':'FAIL'}))
        self.assertTrue(self.project.record_experience('verified', 'logic total', changed, runtime))
        self.assertEqual(self.project.find_experience('total')[0]['operation'], 'verified')
        self.assertEqual(self.project.find_experience('total')[0]['evidence_status'], 'CURRENT')
        self.assertEqual(self.project.find_experience('unrelated'), [])
        original = self.files['test_logic.py']
        self.files['test_logic.py'] += b'\n'
        historical = self.project.find_experience('total')[0]
        self.assertEqual(historical['evidence_status'], 'HISTORICAL')
        self.assertNotIn('proof', historical)
        self.files['test_logic.py'] = original
        self.files['logic.py'] += b'\n'
        self.assertEqual(self.project.find_experience('total')[0]['evidence_status'], 'HISTORICAL')
        self.files['logic.py'] = b'def total(other): return other\n'
        self.assertEqual(self.project.find_experience('total'), [])

    def test_architecture_context_uses_only_current_facts(self):
        self.project.refresh()
        result = self.project.architecture_context('Где вызывается total?')
        self.assertEqual(result['components'][0]['path'], 'logic.py')
        self.assertIn('app.py', result['components'][0]['imported_by'])
        self.files['logic.py'] = b'def changed(price): return price\n'
        self.project.refresh()
        self.assertEqual(self.project.architecture_context('Где вызывается total?')['components'], [])

    def test_review_reads_related_sources_and_checks_target_freshness(self):
        self.project.refresh()
        review = self.project.review_context(('logic.py',))
        self.assertEqual(review['components'][0]['path'], 'logic.py')
        self.assertEqual({item['path'] for item in review['sources']}, {'logic.py', 'app.py', 'test_logic.py'})
        self.assertIn('return price', review['sources'][0]['text'])
        self.files['logic.py'] = b'def total(price):\n    return price * 2\n'
        self.assertNotEqual(review['sources'][0]['sha256'], self.project.review_context(('logic.py',))['sources'][0]['sha256'])

    def test_component_profile_connects_contract_importers_and_tests(self):
        self.project.refresh()
        profile = self.project.component_profile('logic.py')
        self.assertEqual(profile['contracts'], ['total'])
        self.assertEqual(profile['test_mapping'], ['test_logic.py'])
        self.assertEqual(profile['imported_by'], ['app.py', 'test_logic.py'])
        self.assertEqual(profile['source'], 'indexed_imports_and_declarations')
        self.assertEqual(self.project.component_profile('missing.py')['status'], 'UNKNOWN')

    def test_dependency_graph_reports_cycles_with_file_evidence(self):
        self.files.update({'a.py': b'import b\n', 'b.py': b'from a import run\n'})
        self.project.refresh()
        graph = self.project.dependency_graph()
        self.assertEqual(graph['edges']['a.py'], ['b.py'])
        self.assertEqual(graph['edges']['b.py'], ['a.py'])
        self.assertIn(['a.py', 'b.py'], graph['cycles'])
        self.assertEqual(graph['cycles'], [['a.py', 'b.py']])

    def test_project_and_criteria_changes_invalidate_pass(self):
        baseline = {'app.py': b'x=1', 'requirements.txt': b'library==1'}
        changes = {'app.py': 'x=2'}
        scope = evidence_scope(baseline, changes, {'tests': 'suite-a'})
        other = evidence_scope({**baseline, 'requirements.txt': b'library==2'}, changes, {'tests': 'suite-a'})
        self.assertNotEqual(scope, other)
        self.assertNotEqual(scope, evidence_scope(baseline, changes, {'tests': 'suite-b'}))
        report = {'status': 'PASS', 'candidate_sha256': candidate_digest(changes), 'scope': scope}
        gate = quality_gate(report, report, report, report, expected_digest=candidate_digest(changes), expected_scope=other)
        self.assertEqual(gate['status'], 'INCOMPLETE')
        self.assertEqual(gate['checks']['execution'], 'STALE')

    def test_incident_is_linked_deduplicated_and_diagnostic_only(self):
        self.project.refresh()
        incident = self.project.record_incident('logic.py', 'test_failure')
        self.assertEqual(incident['status'], 'DIAGNOSTIC')
        self.assertEqual(incident['impact']['dependents'], ['app.py', 'test_logic.py'])
        self.assertEqual(self.project.record_incident('logic.py', 'test_failure')['id'], incident['id'])
        self.files['logic.py'] += b'\n'
        self.project.refresh()
        self.assertNotEqual(self.project.record_incident('logic.py', 'test_failure')['id'], incident['id'])
        with self.assertRaises(ValueError):
            self.project.record_incident('outside.py', 'test_failure')

    def test_acceptance_requires_evidence_for_exact_candidate(self):
        digest = candidate_digest({'b.py': 'x=2', 'a.py': 'x=1'})
        self.assertEqual(digest, candidate_digest({'a.py': 'x=1', 'b.py': 'x=2'}))
        self.assertNotEqual(digest, candidate_digest({'a.py': 'x=1', 'b.py': 'x=2\n'}))
        valid = {'status': 'PASS', 'candidate_sha256': digest}
        stale = {'status': 'PASS', 'candidate_sha256': 'other'}
        self.assertEqual(quality_gate(valid, valid, valid, valid, expected_digest=digest)['status'], 'PASS')
        self.assertEqual(quality_gate(valid, valid, stale, valid, expected_digest=digest)['status'], 'INCOMPLETE')
        self.project.record_acceptance('operation-1', quality_gate(valid, valid, stale, valid, expected_digest=digest))
        saved = self.project.db.execute('SELECT candidate_sha256, evidence, created_at FROM native_acceptance_v1').fetchone()
        self.assertEqual(saved[0], digest)
        self.assertIn('INCOMPLETE', saved[1])
        self.assertTrue(saved[2])

    def setUp(self):
        self.files = {
            'logic.py': b'def total(price):\n    return price\n',
            'app.py': b'from logic import total\n',
            'test_logic.py': b'from logic import total\n',
            'api.ts': b'export function health(): boolean { return true }\n',
            'Rules.cs': b'public class Rules { }\n',
        }
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        self.project = ProjectIntelligence(db, lambda _: list(self.files), self.files.get)

    def test_incremental_map_and_reverse_dependencies(self):
        self.assertEqual(self.project.refresh()['updated'], 5)
        self.assertEqual(self.project.refresh()['updated'], 0)
        self.assertEqual(self.project.impact('logic.py')['dependents'], ['app.py', 'test_logic.py'])
        self.assertEqual(self.project.impact('logic.py')['tests'], ['test_logic.py'])
        self.files['logic.py'] += b'\n'
        self.assertEqual(self.project.refresh()['updated'], 1)
        del self.files['app.py']
        self.project.refresh()
        self.assertEqual(self.project.impact('logic.py')['dependents'], ['test_logic.py'])

    def test_python_definitions_and_uses_survive_restart_and_refresh(self):
        with tempfile.TemporaryDirectory() as scratch:
            path = Path(scratch) / 'architecture.sqlite'
            first = sqlite3.connect(path)
            try:
                project = ProjectIntelligence(first, lambda _: list(self.files), self.files.get)
                self.files['app.py'] = b'from logic import total\n\nprint(total(2))\n'
                project.refresh()
            finally:
                first.close()
            second = sqlite3.connect(path)
            try:
                project = ProjectIntelligence(second, lambda _: list(self.files), self.files.get)
                result = project.lookup('total')
                self.assertEqual(result['definitions'][0], {'path':'logic.py', 'kind':'function', 'line':1})
                self.assertIn({'path':'app.py', 'line':3}, result['references'])
                self.files['app.py'] = b'print(2)\n'
                project.refresh()
                self.assertNotIn({'path':'app.py', 'line':3}, project.lookup('total')['references'])
            finally:
                second.close()

    def test_gate_preserves_contract_tests_scope_and_snapshot(self):
        before = {'logic.py': self.files['logic.py']}
        self.assertEqual(self.project.protect(before, {'logic.py': 'def total(price):\n    return price * 2\n'},
                                              ['logic.py'], 'fix')['status'], 'PASS')
        for content in ('def total(cost):\n    return cost\n', 'def replacement(): pass\n',
                        'import urllib.request\ndef total(price): return price\n'):
            self.assertEqual(self.project.protect(before, {'logic.py': content}, ['logic.py'], 'fix')['status'], 'FAIL')
        tests = {'test_logic.py': self.files['test_logic.py']}
        self.assertEqual(self.project.protect(tests, {'test_logic.py': '# removed'}, ['test_logic.py'], 'fix')['status'], 'FAIL')
        self.assertEqual(self.project.protect(before, {'logic.py': 'x=2'}, ['app.py'], 'fix')['status'], 'FAIL')
        self.files['logic.py'] += b'\n'
        self.assertEqual(self.project.protect(before, {'logic.py': 'x=2'}, ['logic.py'], 'fix')['status'], 'FAIL')

    def test_generic_execution_fails_closed_and_missing_evidence_stays_pending(self):
        result = blocked_execution(['main.py', 'app.js', 'tsconfig.json', 'Demo.csproj'])
        self.assertEqual(result['status'], 'BLOCKED')
        self.assertEqual(set(result['profiles']), {'python', 'javascript', 'typescript', 'dotnet'})
        self.assertEqual(quality_gate({'status': 'PASS'}, {'status': 'PASS'}, result)['status'], 'INCOMPLETE')
        self.assertEqual(quality_gate({'status': 'PASS'}, {'status': 'FAIL'}, result)['status'], 'FAIL')

    def test_manifest_metadata_and_benchmark_fixtures(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            generate(root)
            self.assertEqual(len(PROJECTS), 5)
            self.assertEqual(sum(map(len, TASKS.values())), 20)
            self.assertTrue((root / 'discord-local' / 'service.py').is_file())
            self.files.update({
                'tsconfig.json': (root / 'typescript' / 'tsconfig.json').read_bytes(),
                'Demo.csproj': (root / 'dotnet' / 'Demo.csproj').read_bytes(),
            })
        summary = self.project.refresh()
        self.assertIn('compilerOptions:strict', summary['rules']['tsconfig.json'])
        self.assertIn('TargetFramework:net8.0', summary['rules']['Demo.csproj'])
        self.assertEqual(summary['status'], 'PARTIAL')
        self.assertIn('build', self.project.impact('api.ts')['required_checks'])
