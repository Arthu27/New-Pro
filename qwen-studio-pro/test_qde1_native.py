import asyncio
import os
import sqlite3
import subprocess
import sys
import unittest
from pathlib import Path

here = Path(__file__).resolve().parent
sys.path.insert(0, str(here / 'src' if (here / 'src').is_dir() else here / 'qde1-native-agent'))
from qwen_native_agent import Agent, AgentError, parse_route, MODES
import qwen_native_agent as native
from qwen_project_intelligence import ProjectIntelligence
from qwen_python_checks import TEST_FILE, check as check_python


def message(action, *, path='', query='', line=1, text=''):
    return dict(action=action, path=path, query=query, line=line, text=text)


class NativeTest(unittest.IsolatedAsyncioTestCase):
    def test_adaptive_routing_reserves_experience_for_deeper_edits(self):
        self.assertEqual(native.task_depth('Auto', 'question', False), 'FAST')
        self.assertEqual(native.task_depth('Auto', 'fix', True), 'STANDARD')
        self.assertEqual(native.task_depth('Auto', 'multi', True), 'DEEP')
        self.assertEqual(native.task_depth('Extended', 'multi', True), 'EXTENDED')
        self.assertFalse(native.use_experience('adaptive', 'FAST', False, 'question'))
        self.assertTrue(native.use_experience('adaptive', 'DEEP', True, 'fix'))
        self.assertTrue(native.use_experience('always', 'FAST', False, 'question'))
        self.assertFalse(native.use_experience('off', 'DEEP', True, 'fix'))

    def test_indexed_plan_resolves_unambiguous_paths(self):
        indexed = {'orders/services/pricing.py', 'orders/app.py', 'other/app.py'}
        self.assertEqual(native.indexed_plan_paths('1. `pricing.py`\n- orders.app', '', indexed),
                         ('orders/services/pricing.py', 'orders/app.py'))
        self.assertEqual(native.indexed_plan_paths('app.py; ../pricing.py', '', indexed), ())

    async def test_bounded_functional_failure_delays_confirmation(self):
        first = 'def f():\n    return 2\n'
        fixed = 'def f():\n    return 3\n'
        agent, source, events, _ = self.setup_agent('fix', [
            message('tree'), message('plan', query='code.py', text='Проверить'),
            message('stage', path='code.py', text=first), message('finish', text='Проверить'),
            message('stage', path='code.py', text=fixed), message('finish', text='Готово'),
        ])
        confirmations = []
        agent.confirm = lambda question: confirmations.append(question) or True
        agent.baseline = lambda _: {'runner':'bounded-functional', 'status':'FAIL'}
        agent.runtime = lambda staged: {'runner':'bounded-functional', 'test_sha256':'fixed-suite',
                                        'status':'PASS' if staged['code.py'] == fixed else 'FAIL'}
        result = await agent.run('Исправь вычисление', 'Agent')
        self.assertEqual(source['code.py'], fixed.encode())
        self.assertEqual(len(confirmations), 1)
        self.assertIn('функциональная проверка: PASS', result)
        reports = [value for kind, value in events if kind == 'event' and ' candidate ' in value]
        self.assertIn('"status": "FAIL"', reports[0])
        self.assertIn('"status": "PASS"', reports[1])

    async def test_identical_failed_tool_is_not_reexecuted(self):
        agent, _, events, _ = self.setup_agent('architecture', [
            message('read', path='missing.py'), message('read', path='missing.py'),
            message('tree'), message('finish', text='Получено дерево проекта'),
        ])
        calls = []

        def read(action):
            calls.append(action['path'])
            raise native.AgentError('Файл недоступен')

        agent.tools['read'] = read
        await agent.run('Где находится модуль?', 'Ask')
        self.assertEqual(calls, ['missing.py'])
        self.assertTrue(any('Повтор инструмента' in value for kind, value in events if kind == 'event'))

    def test_lookup_accepts_bare_function_call_spelling(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        files = {'code.py': b'def calculate(): return 1\n'}
        project = ProjectIntelligence(db, lambda _: list(files), files.get)
        project.refresh()
        self.assertEqual(project.lookup('calculate()'), project.lookup('calculate'))
        with self.assertRaises(ValueError):
            project.lookup('calculate(42)')

    async def test_changed_related_source_prevents_previewing_old_patch(self):
        agent, source, events, db = self.setup_agent('fix', [
            message('read', path='code.py'), message('plan', query='code.py', text='Проверить функцию'),
            message('stage', path='code.py', text='def f():\n    return 2\n'),
            message('finish', text='Проверка завершена'),
        ])
        source['consumer.py'] = b'from code import f\n'
        agent.tools['read'] = lambda _: {'found':True, 'lines':[{'text':line} for line in
                                         source['code.py'].decode().splitlines()]}
        agent.project = ProjectIntelligence(db, lambda _: list(source), source.get)
        original_model = agent.model

        async def model(name, schema, prompt, tokens):
            if name == 'action':
                import json
                state = json.loads(prompt.split('Current state: ', 1)[1])
                if state['step'] == 3:
                    self.assertIn('consumer.py', prompt)
                if state['step'] == 4:
                    source['consumer.py'] += b'# externally changed\n'
            return await original_model(name, schema, prompt, tokens)

        agent.model = model
        result = await agent.run('Исправь code.py', 'Agent')
        self.assertIn('Снимок исследования изменился', result)
        self.assertFalse(any(kind == 'commit' for kind, _ in events))

    async def test_source_requested_before_an_edit_reaches_the_model(self):
        # Stage asks the model to study the full source first; that source must be in the next prompt.
        body = ''.join(f'def f{i}(x):\n    return "value-{i}" + str(x)\n\n\n' for i in range(160))
        original = body + 'def last_marker():\n    return "END-OF-SOURCE"\n'
        candidate = original.replace('"value-3"', '"value-three"')
        self.assertLess(len(original.encode()), 8000)
        agent, source, events, db = self.setup_agent('fix', [
            message('tree'), message('plan', query='big.py', text='Исправить f3'),
            message('stage', path='big.py', text=candidate),
            message('stage', path='big.py', text=candidate), message('finish', text='Готово'),
        ])
        source['big.py'] = original.encode()
        agent.project = ProjectIntelligence(db, lambda _: list(source), source.get)
        result = await agent.run('Исправь f3 в big.py', 'Agent')
        prompts = [prompt for name, prompt in events if name == 'action']
        self.assertIn('END-OF-SOURCE', prompts[3])
        self.assertIn('Применено: big.py', result)

    def test_required_evidence_survives_the_observation_budget(self):
        source = {'action':'impact_read', 'path':'big.py', 'result':'y' * 500}
        later = [{'action':'stage', 'result':'error %d' % index} for index in range(3)]
        self.assertEqual(native.context_observations([source, *later], 120), later[-2:])
        kept = native.context_observations([source, *later], 120, source)
        self.assertEqual(kept[0], source)
        self.assertEqual(kept, [source])

    def test_context_keeps_newest_diagnostic_with_duplicates_removed(self):
        error = {'action':'check', 'result':'failing import'}
        large = {'action':'tree', 'result':'x' * 300}
        self.assertEqual(native.context_observations([large, error, error], 120), [error])
        self.assertLess(native.context_size([error]), native.context_size([large, error, error]))

    def setup_agent(self, intent, actions, approve=True):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        source = {'code.py': b'def f():\n    return 1\n'}
        events = []
        outputs = iter([dict(intent=intent), *actions])

        async def model(name, schema, prompt, tokens):
            events.append((name, prompt))
            return next(outputs)

        def commit(before, after, *, operation_id=None):
            self.assertEqual({path: source.get(path) for path in before}, before)
            source.update({path: text.encode() for path, text in after.items()})
            events.append(('commit', after))

        def check(files):
            failures = []
            for path, text in files.items():
                try:
                    compile(text, path, 'exec')
                except SyntaxError:
                    failures.append(path)
            return {'status': 'FAIL' if failures else 'PASS', 'checks': list(files), 'problems': failures}

        agent = Agent(db, model, {'tree': lambda _: {'files': list(source)}},
                      snapshot=source.get, check=check, confirm=lambda _: approve, commit=commit,
                      allowed_path=lambda p: p.endswith('.py'), undo=lambda: True,
                      report=lambda line: events.append(('event', line)))
        return agent, source, events, db

    async def test_dynamic_repair_and_confirmed_transaction(self):
        agent, source, events, _ = self.setup_agent('fix', [
            message('tree'), message('plan', text='Проверить и исправить функцию'),
            message('stage', path='code.py', text='def broken('), message('check'),
            message('stage', path='code.py', text='def f():\n    return 2\n'), message('check'),
            message('finish', text='Функция теперь возвращает 2.'),
        ])
        result = await agent.run('Проверь функцию и исправь ошибку', 'Agent')
        self.assertEqual(source['code.py'], b'def f():\n    return 2\n')
        self.assertIn('Применено', result)
        self.assertTrue(any('+++ after/code.py' in result for kind, result in events if kind == 'event'))

    async def test_unittest_feedback_repairs_a_logical_error_before_commit(self):
        bad = 'def double(x):\n    return x + 2\n'
        wrong = 'def double(x):\n    return x - 1\n'
        good = 'def double(x):\n    return x * 2\n'
        agent, source, events, _ = self.setup_agent('fix', [
            message('tree'), message('plan', query='extra.py', text='Исправить double'),
            message('stage', path='extra.py', text=wrong), message('finish', text='Проверить кандидата'),
            message('stage', path='extra.py', text=good), message('finish', text='Исправление проверено'),
        ])
        source['extra.py'] = bad.encode()
        agent.baseline = lambda _: check_python(bad, TEST_FILE)
        agent.runtime = lambda staged: check_python(staged['extra.py'], TEST_FILE)
        result = await agent.run('Исправь double в extra.py', 'Agent')
        self.assertEqual(source['extra.py'], good.encode())
        self.assertIn('PASS', result)
        self.assertTrue(any('unittest baseline' in line and '"status": "FAIL"' in line
                            for kind, line in events if kind == 'event'))
        statuses = [line for kind, line in events if kind == 'event' and 'unittest candidate' in line]
        self.assertIn('"status": "FAIL"', statuses[0])
        self.assertIn('"status": "PASS"', statuses[1])

    async def test_check_profile_scope_comes_from_the_profile_not_a_fixture_name(self):
        bad = 'def double(x):\n    return x + 2\n'
        good = 'def double(x):\n    return x * 2\n'
        agent, source, events, _ = self.setup_agent('fix', [
            message('tree'), message('plan', query='code.py', text='Исправить double'),
            message('stage', path='code.py', text='def f():\n    return 9\n'),
            message('stage', path='calc.py', text=good), message('finish', text='Исправление проверено'),
        ])
        source['calc.py'] = bad.encode()

        def profile(text):
            return {**check_python(text, TEST_FILE), 'target_paths':['calc.py']}

        agent.baseline = lambda _: profile(bad)
        agent.runtime = lambda staged: profile(staged['calc.py'])
        result = await agent.run('Исправь double в calc.py', 'Agent')
        self.assertIn('Применено: calc.py', result)
        self.assertEqual(source['calc.py'], good.encode())
        self.assertIn(b'return 1', source['code.py'])
        self.assertNotIn('extra.py', source)
        self.assertTrue(any('План' in line for kind, line in events if kind == 'event'))

    async def test_profile_without_declared_files_fails_closed(self):
        agent, source, events, _ = self.setup_agent('fix', [
            message('tree'), message('plan', query='code.py', text='Исправить'),
            message('stage', path='code.py', text='def f():\n    return 2\n'), message('finish', text='Готово'),
        ])
        report = {key: value for key, value in check_python('def double(x):\n    return x\n', TEST_FILE).items()
                  if key != 'target_paths'}
        agent.baseline = lambda _: report
        agent.runtime = lambda staged: report
        result = await agent.run('Исправь функцию', 'Agent')
        self.assertIn('не указал проверяемые файлы', result)
        self.assertNotIn('commit', [kind for kind, _ in events])
        self.assertIn(b'return 1', source['code.py'])

    async def test_changed_control_suite_blocks_confirmed_write(self):
        bad = 'def double(x):\n    return x + 2\n'
        good = 'def double(x):\n    return x * 2\n'
        agent, source, _, _ = self.setup_agent('fix', [
            message('tree'), message('plan', query='extra.py', text='Исправить double'),
            message('stage', path='extra.py', text=good), message('finish', text='Исправление проверено'),
        ])
        source['extra.py'] = bad.encode()
        source['test_extra.py'] = TEST_FILE.encode()
        agent.baseline = lambda _: check_python(bad, TEST_FILE)
        agent.runtime = lambda staged: check_python(staged['extra.py'], source['test_extra.py'].decode())

        def confirm(_):
            source['test_extra.py'] += b'# changed during approval\n'
            return True

        agent.confirm = confirm
        result = await agent.run('Исправь double в extra.py', 'Agent')
        self.assertIn('Запись отменена', result)
        self.assertEqual(source['extra.py'], bad.encode())

    async def test_plan_cannot_escalate(self):
        agent, source, events, _ = self.setup_agent('fix', [
            message('tree'), message('plan', text='Проверить'), message('stage', path='code.py', text='x=1'),
            message('finish', text='План готов.'),
        ])
        result = await agent.run('Предложи план исправления', 'Plan')
        self.assertIn(b'return 1', source['code.py'])
        self.assertNotIn('commit', [kind for kind, _ in events])
        self.assertIn('План готов', result)

    async def test_denied_write_is_recorded_and_can_be_resumed(self):
        agent, source, _, db = self.setup_agent('feature', [
            message('tree'), message('plan', text='Добавить'), message('stage', path='new.py', text='x=1'),
            message('finish', text='Подготовлено.'),
        ], approve=False)
        await agent.run('Добавь модуль', 'Agent')
        self.assertNotIn('new.py', source)
        self.assertEqual(db.execute('select status from native_agent_task').fetchone()[0], 'declined')
        script = iter([dict(intent='resume'), message('tree'), message('plan', text='Повторить'),
                       message('stage', path='new.py', text='x=2'), message('finish', text='Готово')])
        async def model(*args):
            return next(script)
        agent.model, agent.confirm = model, lambda _: True
        result = await agent.run('Продолжи предыдущую задачу', 'Agent')
        self.assertIn('Применено', result)
        self.assertEqual(source['new.py'], b'x=2')

    async def test_architecture_question_cannot_write_and_uses_evidence(self):
        agent, source, events, _ = self.setup_agent('architecture', [
            message('tree'), message('plan', text='Обзор'), message('stage', path='new.py', text='x=1'),
            message('finish', text='В проекте есть code.py.'),
        ])
        response = await agent.run('Расскажи, как устроен мой проект', 'Agent')
        self.assertIn('code.py', response)
        self.assertNotIn('new.py', source)
        self.assertNotIn('commit', [kind for kind, _ in events])

    async def test_failed_final_check_prevents_write(self):
        agent, source, _, _ = self.setup_agent('test', [
            message('tree'), message('plan', text='Добавить тест'),
            message('stage', path='new.py', text='def broken('),
            *[message('finish', text='Готово') for _ in range(9)],
        ])
        result = await agent.run('Добавь новую функцию и напиши тесты', 'Agent')
        self.assertNotIn('new.py', source)
        self.assertIn('исчерпан', result)

    async def test_missing_planned_test_file_blocks_partial_write(self):
        agent, source, events, _ = self.setup_agent('feature', [
            message('tree'), message('plan', query='code.py\ntest_code.py', text='Функция и тест'),
            message('stage', path='code.py', text='def f():\n    return 5\n'),
            *[message('finish', text='Готово') for _ in range(9)],
        ])
        result = await agent.run('Добавь функцию и тесты', 'Agent')
        self.assertIn('исчерпан', result)
        self.assertNotIn('commit', [kind for kind, _ in events])
        self.assertIn(b'return 1', source['code.py'])

    async def test_remaining_test_file_uses_a_file_specific_generation_step(self):
        agent, source, events, _ = self.setup_agent('feature', [
            message('tree'), message('plan', query='code.py\ntest_code.py', text='Функция и тест'),
            message('stage', path='code.py', text='def f():\n    return 5\n'),
            message('check'), message('tree'),
            {'text':'from code import f\nassert f() == 5\n'},
            message('finish', text='Подготовлено.'),
        ])
        result = await agent.run('Добавь функцию и тесты', 'Agent')
        self.assertIn('Применено: code.py, test_code.py', result)
        self.assertTrue(source['test_code.py'].endswith(b'f() == 5\n'))
        prompts = [prompt for name, prompt in events if name == 'replacement']
        self.assertEqual(len(prompts), 1)
        self.assertIn('"file": "test_code.py"', prompts[0])
        self.assertIn('return 5', prompts[0])

    async def test_named_new_test_is_kept_when_model_leaves_file_list_empty(self):
        agent, source, events, _ = self.setup_agent('feature', [
            message('tree'), message('plan', text='Добавить extra.py и test_extra.py'),
            message('stage', path='extra.py', text='def double(x):\n    return x * 2\n'),
            message('check'), message('tree'),
            {'text':'from extra import double\nassert double(3) == 6\n'},
            message('finish', text='Подготовлено.'),
        ])
        result = await agent.run('Добавь функцию в extra.py и тесты в test_extra.py', 'Agent')
        self.assertIn('Применено: extra.py, test_extra.py', result)
        self.assertIn('test_extra.py', source)

    async def test_model_cancel_interrupts_awaiting_action(self):
        agent, source, _, db = self.setup_agent('fix', [])
        entered, cancelled = asyncio.Event(), asyncio.Event()
        agent.cancelled = cancelled.is_set

        async def model(name, *args):
            if name == 'intent':
                return {'intent':'fix'}
            entered.set()
            await asyncio.sleep(10)

        agent.model = model
        task = asyncio.create_task(agent.run('Найди ошибку и исправь её', 'Agent'))
        await asyncio.wait_for(entered.wait(), 1)
        cancelled.set()
        result = await asyncio.wait_for(task, 2)
        self.assertIn('остановлена', result)
        self.assertEqual(db.execute('select status from native_agent_task').fetchone()[0], 'cancelled')
        self.assertIn(b'return 1', source['code.py'])

    async def test_natural_undo_dispatches_existing_boundary(self):
        agent, _, _, _ = self.setup_agent('undo', [])
        self.assertIn('выполнено', await agent.run('Отмени последние изменения', 'Agent'))
        agent, _, _, _ = self.setup_agent('undo', [])
        agent.undo = lambda: self.fail('read-only mode called the writer')
        self.assertIn('чтения', await agent.run('Отмени последние изменения', 'Ask'))

    async def test_reconcile_before_and_after_native_transaction(self):
        for journal, expected in ((None,'failed'), ('applied','applied'), ('prepared','applying:'+'a'*32)):
            with self.subTest(journal=journal):
                agent, _, _, db = self.setup_agent('fix', [])
                agent.save('Исправь', 'Agent', 'fix', 'applying:'+'a'*32, 4)
                agent.outcome = lambda operation_id: journal if operation_id == 'a'*32 else self.fail(operation_id)
                agent.reconcile()
                self.assertEqual(db.execute('select status from native_agent_task').fetchone()[0], expected)

    def test_stale_cancellation_and_ambiguous_diff_are_rejected(self):
        before, after = 'a'*32, 'b'*32
        try:
            native.start_control(native.envelope('Вопрос', 'Agent', before))
            native.start_control(native.envelope('Другая задача', 'Agent', after))
            native.stop_control(before)
            self.assertFalse(native.CANCEL.is_set())
            native.stop_control(after)
            self.assertTrue(native.CANCEL.is_set())
        finally:
            native.start_control()
        self.assertTrue(native.unsafe_display('value\u202e=2'))
        self.assertFalse(native.unsafe_display('\ufeffvalue=2\r\n'))

    def test_agent_core_imports_without_the_win32_layer(self):
        # Path and secret rules are shared; loading the agent core must not need kernel32.
        import qwen_access_rules
        self.assertIs(native.access, qwen_access_rules)
        probe = ('import sys, qwen_native_agent, qwen_project_intelligence, qwen_execution; '
                 'print("qwen_workspace_access" in sys.modules)')
        loaded = subprocess.run([sys.executable, '-c', probe], cwd=native.__file__.rsplit(os.sep, 1)[0],
                                capture_output=True, text=True, timeout=60)
        self.assertEqual((loaded.returncode, loaded.stdout.strip()), (0, 'False'), loaded.stderr)
        if os.name == 'nt':
            import qwen_workspace_access
            for name in ('AccessError', 'parts_for', 'safe_name', 'SECRET_CONTENT', 'BINARY_CONTROL',
                         'SKIP_NAMES', 'MAX_DEPTH', 'MAX_DIR_ITEMS'):
                self.assertIs(getattr(qwen_workspace_access, name), getattr(qwen_access_rules, name))

    def test_router_rejects_invalid_contract(self):
        self.assertEqual(parse_route({'intent':'architecture'}), 'architecture')
        for bad in ({'intent':'shell'}, {'intent':'fix','confirmed':True}, ['fix']):
            with self.assertRaises(AgentError):
                parse_route(bad)
        self.assertEqual(MODES, ('Ask','Agent','Plan','Debug','Deep','Auto','Fast','Standard','Extended'))
