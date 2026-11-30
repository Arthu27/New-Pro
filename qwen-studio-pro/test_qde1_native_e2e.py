"""Chrome + Studio worker + real MCP on temporary files, with an explicit model fixture."""

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

HERE = Path(__file__).resolve().parent
SOURCE = HERE / 'src' if (HERE / 'src').is_dir() else HERE / 'qde1-native-agent'
sys.path.insert(0, str(SOURCE))
from qwen_python_checks import TEST_FILE

BROKEN_DOUBLE = 'def double(x):\n    return x + 2\n'
CHROME = r'C:\Program Files\Google\Chrome\Application\chrome.exe'
PYTHON = r'D:\AI\BionicTools\.venv\Scripts\python.exe'
TREE = 'Расскажи, как устроен мой проект'
FIX = 'Найди ошибку и исправь её'
TEST = 'Добавь новую функцию и напиши тесты'
BUILD = 'Проверь, почему проект не собирается'
DESIGN = 'Улучши дизайн сайта'
RESUME = 'Продолжи предыдущую задачу'
UNDO = 'Отмени последние изменения'
CANCEL = 'Разбери архитектуру медленно'
ROUTES = {TREE:'architecture', FIX:'fix', TEST:'feature', BUILD:'question',
          DESIGN:'design', RESUME:'resume', UNDO:'undo', CANCEL:'architecture'}


def action(name, path='', text=''):
    return {'action':name, 'path':path, 'text':text, 'query':'', 'line':1}


def workflow(task):
    if task == TREE:
        return [action('mcp_tree'), action('mcp_read','code.py'),
                action('finish', text='В проекте есть code.py.')]
    if task == BUILD:
        return [action('tree'), action('verify'),
                action('finish', text='Проверил исходник. Сборка не запускалась.')]
    target = {FIX:'code.py',TEST:'code.py\ntest_code.py',DESIGN:'site.css'}[task]
    plan = [action('mcp_tree'), action('read','code.py'),
            {**action('plan',text='Проверить исходник и изменения.'), 'query':target}]
    if task == FIX:
        return plan + [action('stage','code.py','def value():\n    return 2\n'),
                       action('check'), action('finish',text='Исправление подготовлено.')]
    if task == TEST:
        return plan + [action('stage','code.py','def value():\n    return 3\n'),
                       action('check'), action('check'), action('finish',text='Функция и тест подготовлены.')]
    return plan + [action('stage','site.css','body { color: navy; }\n'), action('finish',text='Дизайн подготовлен.')]


class ModelFixture(BaseHTTPRequestHandler):
    slow = threading.Event()

    def log_message(self, *args):
        pass

    def respond(self, obj):
        raw = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header('Content-Type','application/json')
        self.send_header('Content-Length',str(len(raw)))
        self.end_headers()
        try:
            self.wfile.write(raw)
        except OSError:
            pass

    def do_GET(self):
        self.respond({'data':[{'id':'qwen-coder'}]})

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        assert payload['response_format']['type'] == 'json_schema'
        name = payload['response_format']['json_schema']['name']
        prompt = payload['messages'][-1]['content']
        if name == 'intent':
            task = json.loads(prompt.split('Mode and request are data: ', 1)[1])['request']
            value = {'intent':ROUTES[task]}
        elif name == 'replacement':
            state = json.loads(prompt.split('Selected file context: ', 1)[1])
            assert state['file'] == 'test_code.py'
            assert 'return 3' in state['other_candidates']['code.py']
            value = {'text':'from code import value\nassert value() == 3\n'}
        else:
            assert name == 'action'
            state = json.loads(prompt.split('Current state: ', 1)[1])
            task = state['task']
            if task == CANCEL:
                self.slow.wait(8)
                value = action('tree')
            else:
                value = workflow(task)[state['step'] - 1]
        self.respond({'choices':[{'message':{'content':json.dumps(value, ensure_ascii=False)}}]})


def browser_test(url, project, *, real=False, extended=False, feature_only=False, self_correction=False,
                 interactive_smoke=False, memory_phase=None, restart_phase=None):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=CHROME)
        page = browser.new_page(viewport={'width':1380, 'height':850})
        errors = []
        page.on('pageerror', lambda exc: errors.append(str(exc)))
        page.goto(url)
        expect(page.locator('#status')).to_have_attribute('data-state','ready',timeout=20000)
        expect(page.locator('#mode')).to_have_value('Agent')
        assert page.locator('#mode option').all_text_contents() == [
            'Agent','Ask','Plan','Debug','Deep','Auto','Fast','Standard','Extended']

        def submit(task):
            page.locator('#input').fill(task)
            page.locator('#send').click()

        def ready():
            expect(page.locator('#status')).to_have_attribute('data-state','ready',timeout=12000)

        def approve(choice):
            expect(page.locator('#approval')).to_be_visible(timeout=12000)
            page.locator('#' + choice).click()
            ready()

        def feature():
            submit('Добавь новую функцию double(x) в extra.py и напиши unittest для неё в test_extra.py. '
                   'Проверь кандидаты, подготовь и покажи изменения.')
            expect(page.locator('#status')).not_to_have_attribute('data-state','ready',timeout=10000)
            page.locator('#status:is([data-state=ready],[data-state=approval])').wait_for(timeout=170000)
            expect(page.locator('#approval')).to_be_visible(timeout=3000)
            page.locator('#reviewLog').click()
            page.locator('#wideDiff').click()
            expect(page.locator('#wideLogBody')).to_contain_text('+++ after/extra.py')
            expect(page.locator('#wideLogBody')).to_contain_text('+++ after/test_extra.py')
            page.locator('#wideClose').click()
            approve('yes')
            assert 'def double' in (project / 'extra.py').read_text()
            assert (project / 'test_extra.py').is_file()
            print('Real Qwen feature and test files passed', flush=True)

        if real:
            try:
                if restart_phase:
                    if restart_phase == 'interrupt':
                        submit('Исправь логическую ошибку в extra.py. Функция double(x) должна удваивать число. '
                               'Проверь через test_extra.py, сохрани сигнатуру и одно выражение return.')
                        expect(page.locator('#approval')).to_contain_text('Запустить доверенный unittest', timeout=90000)
                        approve('no')
                        assert (project / 'extra.py').read_text() == BROKEN_DOUBLE
                    else:
                        submit(RESUME)
                        expect(page.locator('#approval')).to_contain_text('Запустить доверенный unittest', timeout=90000)
                        expect(page.locator('#log')).to_contain_text('Продолжаю с новой проверкой состояния файлов')
                        page.locator('#yes').click()
                        expect(page.locator('#approval')).to_contain_text('Применить показанный diff', timeout=170000)
                        assert (project / 'extra.py').read_text() == BROKEN_DOUBLE
                        approve('yes')
                        from qwen_python_checks import check
                        assert check((project / 'extra.py').read_text(), TEST_FILE)['status'] == 'PASS'
                    assert not errors, errors
                    return
                if memory_phase:
                    page.locator('#mode').select_option('Ask')
                    if memory_phase.startswith('experience-'):
                        task = ('Объясни, откуда estimate получает данные и как рассчитывается итог заказа '
                                'при нулевой цене. Укажи функцию, выполняющую арифметику.')
                    else:
                        task = ('Как связаны checkout и estimate в проекте заказов?' if memory_phase == 'seed' else
                                'Объясни, откуда estimate получает данные и через какую функцию считает итог.')
                    start = time.monotonic()
                    submit(task)
                    answer = page.locator('#chat .message.assistant .body').last
                    expect(answer).to_be_visible(timeout=120000)
                    expect(page.locator('#status')).to_have_attribute('data-state','ready',timeout=120000)
                    log = page.locator('#log').inner_text()
                    if memory_phase.startswith('experience-'):
                        assert ('Подтверждённый опыт проекта ·' in log) == (memory_phase == 'experience-on')
                        if memory_phase == 'experience-on':
                            assert '"evidence_status": "HISTORICAL"' in log
                    else:
                        assert ('Архитектурная память ·' in log) == (memory_phase != 'cold')
                        expect(page.locator('#log')).to_contain_text('"updated": ' + ('37' if memory_phase == 'seed' else '0'))
                    usage = [json.loads(line.split('Токены модели · ', 1)[1])
                             for line in log.splitlines() if 'Токены модели · ' in line]
                    assert usage and all('total_tokens' in call for call in usage)
                    response = answer.inner_text()
                    passed = 'estimate' in response and ('checkout' if memory_phase == 'seed' else 'subtotal') in response
                    print(json.dumps({'phase':memory_phase, 'status':'PASS' if passed else 'FAIL', 'calls':len(usage),
                                      'tokens':sum(call['total_tokens'] for call in usage),
                                      'seconds':round(time.monotonic()-start, 2)}), flush=True)
                    assert passed, response[:700]
                    return
                if '--orders-fix' in sys.argv:
                    from qde1_orders_checks import ARITHMETIC, PRICING, evaluate

                    def score():
                        return evaluate(*( (project / path).read_text(encoding='utf-8')
                                           for path in (ARITHMETIC, PRICING)))

                    before = {p.relative_to(project):p.read_bytes() for p in project.rglob('*.py')}
                    baseline = score()
                    assert baseline['status'] == 'FAIL'
                    submit('При заказе трёх товаров по 5 итог должен быть 15, а сейчас он неверный. '
                           'Итог должен быть произведением количества и цены без надбавки, '
                           'в том числе при нулевой цене. Исправь все причины, сохрани публичный API.')
                    expect(page.locator('#status')).not_to_have_attribute('data-state','ready',timeout=10000)
                    expect(page.locator('#approval')).to_contain_text('контрольный проект заказов', timeout=90000)
                    page.locator('#yes').click()
                    expect(page.locator('#log')).to_contain_text('Функциональная проверка baseline')
                    expect(page.locator('#log')).to_contain_text('Функциональная проверка candidate', timeout=180000)
                    page.locator('#status:is([data-state=ready],[data-state=approval])').wait_for(timeout=210000)
                    expect(page.locator('#approval')).to_contain_text('Применить показанный diff', timeout=3000)
                    expect(page.locator('#approval')).to_be_visible(timeout=3000)
                    page.locator('#reviewLog').click()
                    page.locator('#wideDiff').click()
                    for path in (ARITHMETIC, PRICING):
                        expect(page.locator('#wideLogBody')).to_contain_text('+++ after/' + path)
                    page.locator('#wideClose').click()
                    assert score() == baseline
                    approve('yes')
                    expect(page.locator('#chat')).to_contain_text('Ограниченная функциональная проверка: PASS')
                    result = score()
                    actual = {p.relative_to(project):p.read_bytes() for p in project.rglob('*.py')}
                    changed = {(p.as_posix()) for p in before.keys() | actual.keys() if before.get(p) != actual.get(p)}
                    print('Independent orders checks:', json.dumps({'baseline':baseline, 'result':result,
                                                                    'changed':sorted(changed)}), flush=True)
                    for line in page.locator('#log').inner_text().splitlines():
                        if 'Токены модели · ' in line:
                            print(line.strip(), flush=True)
                    assert result['status'] == 'PASS' and changed == {ARITHMETIC, PRICING}
                    assert not errors, errors
                    return
                if interactive_smoke:
                    page.locator('#mode').select_option('Ask')
                    submit('Привет! Коротко скажи, что ты можешь делать в этом чате.')
                    expect(page.locator('#chat .message.assistant .body').last).to_be_visible(timeout=100000)
                    ready()
                    expect(page.locator('#log')).to_contain_text('Токены модели')
                    submit('Объясни путь вызова от invoice в app.py до total в pricing.py. '
                           'Прочитай оба файла и назови их в ответе.')
                    answer = page.locator('#chat .message.assistant .body').nth(1)
                    expect(answer).to_contain_text('app.py',timeout=120000)
                    expect(answer).to_contain_text('pricing.py')
                    ready()
                    assert not errors, errors
                    return
                if '--orders-read' in sys.argv:
                    page.locator('#mode').select_option('Ask')
                    submit('Объясни, где в orders считается итог заказа и куда записывается заказ. '
                           'Прочитай orders/handlers/checkout.py и orders/services/pricing.py. Ничего не меняй.')
                    answer = page.locator('#chat .message.assistant .body').last
                    expect(answer).to_contain_text('checkout', timeout=120000)
                    expect(answer).to_contain_text('estimate')
                    expect(answer).to_contain_text('subtotal')
                    expect(page.locator('#log')).to_contain_text('Токены модели')
                    ready()
                    for line in page.locator('#log').inner_text().splitlines():
                        if 'Токены модели · ' in line:
                            print(line.strip(), flush=True)
                    print('Orders read-only smoke: checkout, estimate and subtotal', flush=True)
                    return
                if self_correction:
                    submit('Исправь логическую ошибку в extra.py: double(x) должна возвращать удвоенное число. '
                           'Используй контрольный test_extra.py. Сохрани def double(x) и одно выражение return.')
                    expect(page.locator('#approval')).to_contain_text('Запустить доверенный unittest',timeout=120000)
                    page.locator('#yes').click()
                    expect(page.locator('#log')).to_contain_text('unittest baseline · {"status": "FAIL"',timeout=15000)
                    expect(page.locator('#approval')).to_contain_text('Применить показанный diff',timeout=170000)
                    expect(page.locator('#log')).to_contain_text('unittest candidate · {"status": "PASS"')
                    expect(page.locator('#log')).to_contain_text('Влияние правки')
                    expect(page.locator('#log')).to_contain_text('Quality Gate · {"status": "INCOMPLETE"')
                    assert (project / 'extra.py').read_text() == BROKEN_DOUBLE
                    page.locator('#reviewLog').click()
                    page.locator('#wideDiff').click()
                    expect(page.locator('#wideLogBody')).to_contain_text('+++ after/extra.py')
                    expect(page.locator('#wideLogBody')).to_contain_text('-    return x + 2')
                    page.locator('#wideClose').click()
                    approve('yes')
                    expect(page.locator('#chat')).to_contain_text('Проверка исполнения: PASS')
                    assert (project / 'extra.py').read_text() != BROKEN_DOUBLE
                    assert (project / 'test_extra.py').read_text() == TEST_FILE
                    assert not errors, errors
                    return
                if feature_only:
                    feature()
                    return
                submit('Расскажи, как устроен мой проект. Прочитай code.py и назови функцию value.')
                expect(page.locator('#chat .message.assistant .body').last).to_contain_text('value',timeout=120000)
                expect(page.locator('#log')).to_contain_text('Инструмент')
                ready()
                submit('Исправь ошибку в code.py. Функция value должна возвращать 2 вместо 1. '
                       'Измени только этот файл.')
                expect(page.locator('#approval')).to_be_visible(timeout=170000)
                assert 'return 1' in (project / 'code.py').read_text()
                approve('yes')
                assert 'return 2' in (project / 'code.py').read_text()
                submit(UNDO)
                approve('yes')
                assert 'return 1' in (project / 'code.py').read_text()
                if extended:
                    feature()
                    submit('Проверь, почему проект не собирается. Запусти статические проверки проекта '
                           'инструментом verify и объясни результат. Файлы не меняй.')
                    expect(page.locator('#log')).to_contain_text('Инструмент · verify',timeout=120000)
                    expect(page.locator('#status')).to_have_attribute('data-state','ready',timeout=120000)
                    print('Real Qwen static build diagnosis passed', flush=True)
                    submit('Улучши дизайн сайта. Создай site.css и задай фону body цвет #eef2ff. '
                           'Покажи точный diff.')
                    expect(page.locator('#approval')).to_be_visible(timeout=170000)
                    approve('no')
                    assert not (project / 'site.css').exists()
                    submit(RESUME)
                    expect(page.locator('#approval')).to_be_visible(timeout=170000)
                    approve('yes')
                    assert '#eef2ff' in (project / 'site.css').read_text()
                    print('Real Qwen design refusal and resume passed', flush=True)
            except Exception:
                print(page.locator('#log').inner_text()[-2000:], flush=True)
                raise
            finally:
                if page.locator('#stopAgent').is_visible() and page.locator('#stopAgent').is_enabled():
                    page.locator('#stopAgent').click()
                    expect(page.locator('#status')).to_have_attribute('data-state','ready',timeout=12000)
                if page.locator('#status').get_attribute('data-state') == 'approval':
                    approve('no')
                if page.locator('#status').get_attribute('data-state') == 'ready':
                    page.on('dialog', lambda dialog: dialog.accept())
                    page.locator('#shutdown').click()
                    expect(page.locator('#statusText')).to_have_text('Studio остановлена')
            assert not errors, errors
            browser.close()
            return

        submit(TREE)
        try:
            expect(page.locator('#chat')).to_contain_text('В проекте есть code.py.', timeout=20000)
        except AssertionError:
            print(page.locator('#log').inner_text()[-1500:], flush=True)
            raise
        expect(page.locator('#log')).to_contain_text('mcp_read')
        ready()
        submit(FIX)
        expect(page.locator('#approval')).to_be_visible(timeout=12000)
        page.locator('#reviewLog').click()
        page.locator('#wideDiff').click()
        expect(page.locator('#wideLogBody')).to_contain_text('+    return 2')
        page.locator('#wideClose').click()
        assert 'return 1' in (project / 'code.py').read_text()
        approve('yes')
        assert 'return 2' in (project / 'code.py').read_text()
        submit(TEST)
        approve('yes')
        assert (project / 'test_code.py').is_file()
        assert 'return 3' in (project / 'code.py').read_text()
        submit(BUILD)
        expect(page.locator('#chat')).to_contain_text('Сборка не запускалась.')
        ready()
        submit(DESIGN)
        approve('no')
        assert not (project / 'site.css').exists()
        submit(RESUME)
        approve('yes')
        assert (project / 'site.css').read_text().startswith('body')
        submit(UNDO)
        approve('yes')
        assert not (project / 'site.css').exists()
        submit(CANCEL)
        expect(page.locator('#stopAgent')).to_be_visible()
        page.locator('#stopAgent').click()
        expect(page.locator('#chat')).to_contain_text('остановлен')
        ready()
        page.on('dialog', lambda dialog: dialog.accept())
        page.locator('#shutdown').click()
        expect(page.locator('#statusText')).to_have_text('Studio остановлена')
        assert not errors, errors
        browser.close()


if __name__ == '__main__':
    feature_only = '--feature-only' in sys.argv
    self_correction = '--self-correction' in sys.argv
    interactive_smoke = '--interactive-smoke' in sys.argv
    memory_test = '--orders-memory' in sys.argv
    experience_test = '--orders-experience' in sys.argv
    restart_test = '--restart-task' in sys.argv
    if experience_test and '--orders-fix' not in sys.argv:
        sys.argv.append('--orders-fix')
    real = '--real' in sys.argv or feature_only or self_correction or interactive_smoke or restart_test or any(
        option in sys.argv for option in ('--orders-read', '--orders-fix', '--orders-memory'))
    server = ThreadingHTTPServer(('127.0.0.1',0), ModelFixture)
    listener = threading.Thread(target=server.serve_forever, daemon=True)
    listener.start()
    try:
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            root = Path(tmp)
            project = root / 'project'
            project.mkdir()
            if not memory_test:
                (project / 'code.py').write_text('def value():\n    return 1\n', encoding='utf-8')
            if any(option in sys.argv for option in ('--orders-read', '--orders-fix', '--orders-memory')):
                from qde1_benchmark_fixtures import generate_orders
                assert generate_orders(project) == 37
            if '--orders-fix' in sys.argv:
                from qde1_orders_checks import PRICING
                pricing = project / PRICING
                pricing.write_text(pricing.read_text(encoding='utf-8').rstrip() + ' + 1\n', encoding='utf-8')
            if interactive_smoke:
                from qde1_benchmark_fixtures import PROJECTS
                for name, source in PROJECTS['python'].items():
                    target = project / name
                    target.parent.mkdir(exist_ok=True)
                    target.write_text(source, encoding='utf-8')
            if self_correction or restart_test:
                (project / 'extra.py').write_text(BROKEN_DOUBLE, encoding='utf-8')
                (project / 'test_extra.py').write_text(TEST_FILE, encoding='utf-8')
            app = root / 'app'
            shutil.copytree(SOURCE, app, ignore=shutil.ignore_patterns('__pycache__'))
            engine = root / 'QwenDevStudio-v04'
            engine.mkdir()
            for name in ('engine.py','memory.py','token_budget.py'):
                shutil.copy2(Path(r'D:\AI\QwenDevStudio-v04') / name, engine)
            worker = app / 'qwen_v089.py'
            text = worker.read_text(encoding='utf-8')
            assert text.count('http://127.0.0.1:1234/v1') == 1
            if not real:
                worker.write_text(text.replace('http://127.0.0.1:1234/v1',
                                               f'http://127.0.0.1:{server.server_port}/v1'), encoding='utf-8')
            env = dict(os.environ, PYTHONUTF8='1')
            if '--orders-fix' in sys.argv:
                env['QDE_ORDERS_FIXTURE'] = '1'
            failed = []
            phases = ('seed', 'warm', 'cold', 'cold', 'warm') if memory_test else (
                (None, 'experience-on', 'experience-off', 'experience-adaptive') if experience_test else (None,))
            for trial, phase in enumerate(('interrupt', 'resume') if restart_test else phases):
                trial_app = app
                if experience_test and trial == 1:
                    fixture = project / 'orders' / 'tests' / 'test_batch_eur.py'
                    with fixture.open('a', encoding='utf-8') as file:
                        file.write('\n# Unrelated comment after the first task.\n')
                if phase and phase != 'seed' and not restart_test:
                    trial_app = root / ('trial-' + str(trial))
                    shutil.copytree(app, trial_app, ignore=shutil.ignore_patterns('__pycache__'))
                    for history_db in (trial_app / 'state_v05').glob('*/chat_history.db'):
                        with closing(sqlite3.connect(history_db)) as db, db:
                            db.execute('DELETE FROM history')
                if phase:
                    env['QDE_ARCHITECTURE_RECALL'] = '0' if phase == 'cold' else '1'
                    env['QDE_EXPERIENCE_RECALL'] = {'experience-off':'0', 'experience-on':'1'}.get(phase, 'adaptive')
                with subprocess.Popen([PYTHON,'-u','qwen_pro.py','--no-browser','--project',str(project)], cwd=trial_app, env=env,
                                      stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                      text=True, encoding='utf-8') as proc:
                    try:
                        url = proc.stdout.readline().strip().removeprefix('Qwen Dev Studio Pro: ')
                        assert url.startswith('http://127.0.0.1:')
                        browser_test(url, project, real=real, extended='--extended' in sys.argv,
                                     feature_only=feature_only, self_correction=self_correction,
                                     interactive_smoke=interactive_smoke, memory_phase=None if restart_test else phase,
                                     restart_phase=phase if restart_test else None)
                        assert proc.wait(timeout=15) == 0
                    except Exception as error:
                        if not phase or phase == 'seed' or restart_test:
                            raise
                        failed.append(trial)
                        print(json.dumps({'trial':trial, 'phase':phase, 'status':'FAIL',
                                          'error':type(error).__name__}), flush=True)
                    finally:
                        if proc.poll() is None:
                            proc.terminate()
                            proc.wait(timeout=5)
            assert not failed, f'Failed memory trials: {failed}'
    finally:
        ModelFixture.slow.set()
        server.shutdown()
        server.server_close()
    print('Chrome and real Qwen passed: resumed declined task after Studio restart' if restart_test else
          'Chrome and real Qwen passed: repaired orders and compared experience recall' if experience_test else
          'Chrome and real Qwen passed: architecture recall after restart' if memory_test else
          'Chrome and real Qwen passed: two-file orders fix' if '--orders-fix' in sys.argv else
          'Chrome and real Qwen passed: read-only orders smoke' if '--orders-read' in sys.argv else
          'Chrome and real Qwen passed: chat and multi-file explanation' if interactive_smoke else
          'Chrome and real Qwen passed: unittest FAIL, correction, PASS, confirmed write' if self_correction else
          'Chrome and real Qwen passed: feature and test files' if feature_only else
          'Chrome and real Qwen passed: architecture, correction, undo' if real else
          'Chrome, Studio, MCP, 7 natural requests and cancellation passed with simulated model')
