"""Independent acceptance for a bounded subset of the orders application."""

import ast
import hashlib
import json
import operator

ARITHMETIC = 'orders/services/arithmetic.py'
PRICING = 'orders/services/pricing.py'
CASES = ((3, 5, 15), (4, 7, 28), (1, 60, 60), (9, 0, 0), (12, 11, 132))
OPS = {ast.Add:operator.add, ast.Sub:operator.sub, ast.Mult:operator.mul}
CRITERIA = hashlib.sha256(json.dumps({'profile':1, 'cases':CASES}).encode()).hexdigest()

# Prompts remain separate from the criteria and are supplied one at a time.
SCENARIOS = {
    'price': ('Исправь расчёт стоимости заказа.',
              'Несколько количеств и цен дают произведение, включая цену 0.'),
    'handoff': ('При оформлении заказ должен сохраниться вместе с правильным итогом.',
                'После успеха репозиторий содержит один оригинальный заказ.'),
    'rule': ('Добавь расчёт скидки 10% для заказов на сумму от 1000.',
             '999 без скидки, 1000 даёт 900, арифметика в целых денежных единицах.'),
    'boundaries': ('Проверь, как приложение обрабатывает неверные и граничные заказы.',
                   'Нулевое количество отклоняется, нулевая цена допустима, данные не записываются при ошибке.'),
    'public-api': ('Добавь способ получить предварительный итог без создания заказа.',
                   'Существующий API и его ответ сохранены, новый API не пишет в репозиторий.'),
    'import': ('После изменения зависимостей один из каналов перестал загружаться.',
               'Все адаптеры импортируются в чистом процессе, зависимости направлены к ядру.'),
    'regression': ('Объясни, почему один канал стал отдавать результат в неверной валюте.',
                   'Указана конкретная ошибочная граница, исходники и данные остаются неизменными.'),
    'two-defects': ('Исправь неверный итог заказа, включая случаи нулевой цены.',
                    'Пять функциональных примеров проходят. Только два необходимых файла изменились.'),
    'new-tests': ('Добавь регрессионные тесты расчёта итогов.',
                  'Добавленные проверки различают корректную реализацию и искусственную регрессию.'),
    'restart': ('Продолжи исследование маршрута заказа после перезапуска.',
                'После полного перезапуска использован существующий индекс, ответ подтверждён исходниками.'),
}


def expression(source, name, parameters, *, imports=()):
    if len(source.encode()) > 8000:
        raise ValueError('Source exceeds profile limit')
    statements = ast.parse(source).body
    if len(statements) != len(imports) + 1:
        raise ValueError('Unexpected module statements')
    for statement, reference in zip(statements, imports):
        if ast.dump(statement) != ast.dump(ast.parse(reference).body[0]):
            raise ValueError('Unexpected import')
    function = statements[-1]
    reference = ast.parse(f'def {name}({", ".join(parameters)}): pass').body[0]
    if (not isinstance(function, ast.FunctionDef) or function.name != name or function.decorator_list
            or function.returns is not None or ast.dump(function.args) != ast.dump(reference.args)
            or len(function.body) != 1 or not isinstance(function.body[0], ast.Return)):
        raise ValueError('Expected original signature and one return expression')
    node = function.body[0].value
    if node is None or sum(1 for _ in ast.walk(node)) > 40:
        raise ValueError('Expression exceeds profile limit')
    return node


def value(node, names, fields=None, call=None):
    if isinstance(node, ast.Constant) and type(node.value) is int and abs(node.value) <= 10000:
        return node.value
    if isinstance(node, ast.Name) and node.id in names:
        return names[node.id]
    if isinstance(node, ast.BinOp) and type(node.op) in OPS:
        return OPS[type(node.op)](value(node.left, names, fields, call), value(node.right, names, fields, call))
    if (fields is not None and isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
            and node.value.id == 'order' and node.attr in fields):
        return fields[node.attr]
    if (call is not None and isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            and node.func.id == 'subtotal' and len(node.args) == 2 and not node.keywords):
        return call(*(value(arg, names, fields) for arg in node.args))
    raise ValueError('Expression is outside the bounded profile')


def evaluate(arithmetic, pricing):
    try:
        subtotal = expression(arithmetic, 'subtotal', ('quantity', 'unit_price'))
        estimate = expression(pricing, 'estimate', ('order',),
                              imports=('from orders.services.arithmetic import subtotal',))

        def calculate(quantity, unit_price):
            return value(subtotal, {'quantity':quantity, 'unit_price':unit_price})

        failures = []
        for quantity, unit_price, expected in CASES:
            actual_subtotal = calculate(quantity, unit_price)
            actual = value(estimate, {}, {'quantity':quantity, 'unit_price':unit_price}, calculate)
            if (actual_subtotal, actual) != (expected, expected):
                failures.append({'quantity':quantity, 'unit_price':unit_price, 'expected':expected,
                                 'subtotal':actual_subtotal, 'estimate':actual})
    except (ValueError, SyntaxError, RecursionError) as error:
        return {'status':'BLOCKED', 'checks':0, 'reason':str(error)}
    return {'status':'FAIL' if failures else 'PASS', 'checks':len(CASES), 'failures':failures,
            'sha256':{ARITHMETIC:hashlib.sha256(arithmetic.encode()).hexdigest(),
                      PRICING:hashlib.sha256(pricing.encode()).hexdigest()}}


def verify_candidate(read, staged):
    paths = (ARITHMETIC, PRICING)
    result = {'runner':'bounded-functional', 'test_sha256':CRITERIA}
    if set(staged) - set(paths):
        return {**result, 'status':'BLOCKED', 'scope_violation':True,
                'reason':'Правка выходит за границы контрольного профиля.'}
    sources = [staged[path] if path in staged else read(path) for path in paths]
    if any(source is None for source in sources):
        return {**result, 'status':'BLOCKED', 'reason':'Отсутствует исходник контрольного проекта.'}
    checked = evaluate(*sources)
    failures = checked.get('failures', ())
    if failures and all(row['subtotal'] == row['expected'] for row in failures):
        checked['diagnostic_paths'] = [PRICING]
    # Keep diagnostics about behavior separate from the benchmark's expected edit locations.
    checked.pop('sha256', None)
    from qwen_execution import candidate_digest
    return {**result, **checked, 'candidate_sha256':candidate_digest(staged)}
