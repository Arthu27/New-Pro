"""A trusted unittest profile for the small double(x) acceptance fixture."""
import ast
import hashlib
import io
import operator
import time
import types
import unittest

# The profile declares which project file it verifies; the agent core reads it from the report.
SOURCE_PATH = 'extra.py'
TEST_FILE = """import unittest
from extra import double


class DoubleTests(unittest.TestCase):
    def test_positive(self):
        self.assertEqual(double(5), 10)

    def test_zero(self):
        self.assertEqual(double(0), 0)

    def test_negative(self):
        self.assertEqual(double(-3), -6)
"""
OPERATORS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul}
UNARY = {ast.UAdd: operator.pos, ast.USub: operator.neg}


def suite_matches(text):
    return isinstance(text, str) and text.replace('\r\n','\n') == TEST_FILE


def numeric_function(source):
    module = ast.parse(source)
    body = module.body
    if len(body) != 1 or not isinstance(body[0], ast.FunctionDef):
        raise ValueError('Профилю нужна одна функция double(x).')
    fn = body[0]
    args = fn.args
    if (fn.name != 'double' or fn.decorator_list or fn.returns is not None or args.posonlyargs
            or args.vararg or args.kwarg or args.kwonlyargs or args.defaults
            or len(args.args) != 1 or args.args[0].arg != 'x' or args.args[0].annotation is not None):
        raise ValueError('Профиль поддерживает только сигнатуру double(x).')
    body = fn.body
    if ast.get_docstring(fn, clean=False) is not None:
        body = body[1:]
    if len(body) != 1 or not isinstance(body[0], ast.Return):
        raise ValueError('Тело должно содержать один return с арифметикой.')
    expression = body[0].value
    nodes = tuple(ast.walk(expression)) if expression else ()
    allowed = (ast.BinOp, ast.UnaryOp, ast.Name, ast.Load, ast.Constant, *OPERATORS, *UNARY)
    if not nodes or len(nodes) > 40 or any(
        not isinstance(node, allowed)
        or isinstance(node, ast.Name) and node.id != 'x'
        or isinstance(node, ast.Constant) and (type(node.value) is not int or abs(node.value) > 1000000)
        for node in nodes
    ):
        raise ValueError('Поддерживаются только x, целые числа, +, − и умножение.')

    def calculate(node, x):
        if isinstance(node, ast.Name):
            return x
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.UnaryOp):
            return UNARY[type(node.op)](calculate(node.operand, x))
        return OPERATORS[type(node.op)](calculate(node.left, x), calculate(node.right, x))

    return lambda x: calculate(expression, x)


def check(source, tests):
    start = time.monotonic()
    if not suite_matches(tests):
        return {'status':'BLOCKED','tests':0,'reason':'Контрольный test_extra.py изменён.'}
    if not isinstance(source, str) or len(source.encode()) > 8000:
        return {'status':'BLOCKED','tests':0,'reason':'Нет подходящего extra.py.'}
    try:
        function = numeric_function(source)
    except (SyntaxError, ValueError, RecursionError) as exc:
        return {'status':'BLOCKED','tests':0,'reason':str(exc)[:300]}
    extra = types.SimpleNamespace(double=function)
    permitted_imports = {'unittest':unittest, 'extra':extra}

    def fixture_import(name, *args):
        return permitted_imports[name]

    fixture = types.ModuleType('test_extra')
    fixture.__dict__['__builtins__'] = {'__import__':fixture_import, '__build_class__':__build_class__}
    # Execute only the bundled literal. The candidate is interpreted by calculate().
    exec(compile(TEST_FILE, 'test_extra.py', 'exec'), fixture.__dict__)
    stream = io.StringIO()
    result = unittest.TextTestRunner(stream=stream, verbosity=2).run(
        unittest.TestLoader().loadTestsFromModule(fixture))
    passed = result.wasSuccessful()
    return {'status':'PASS' if passed else 'FAIL', 'runner':'unittest', 'target_paths':[SOURCE_PATH],
            'exit_code':0 if passed else 1,
            'tests':result.testsRun, 'failures':len(result.failures), 'errors':len(result.errors),
            'skipped':len(result.skipped), 'output':stream.getvalue()[-3200:],
            'source_sha256':hashlib.sha256(source.encode()).hexdigest(),
            'test_sha256':hashlib.sha256(TEST_FILE.encode()).hexdigest(),
            'elapsed_ms':round((time.monotonic()-start)*1000, 2)}
