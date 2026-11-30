"""Synthetic benchmark inputs. Evaluation criteria stay outside the generated workspace."""

from pathlib import Path

PROJECTS = {
    'python': {
        'app.py': 'from pricing import total\n\ndef invoice(prices):\n    return total(prices)\n',
        'pricing.py': 'def total(prices):\n    return len(prices)\n',
        'tests/test_pricing.py': 'from pricing import total\n\ndef test_total():\n    assert total([10, 20]) == 30\n',
    },
    'javascript': {
        'package.json': '{"type":"module","scripts":{"test":"node --test"}}\n',
        'index.js': 'export { total } from "./cart.js";\n',
        'cart.js': 'export function total(items) { return items.length; }\n',
        'cart.test.js': 'import {test} from "node:test";\nimport assert from "node:assert/strict";\nimport {total} from "./cart.js";\ntest("quantity", () => assert.equal(total([{count:2},{count:4}]), 6));\n',
    },
    'typescript': {
        'tsconfig.json': '{"compilerOptions":{"strict":true,"target":"ES2022","module":"commonjs"},"include":["*.ts"]}\n',
        'server.ts': 'import { parsePort } from "./settings";\nexport function load(port: string) { return { port: parsePort(port) }; }\n',
        'settings.ts': 'export function parsePort(value: string): number { return value; }\n',
    },
    'dotnet': {
        'Demo.csproj': '<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup><OutputType>Exe</OutputType><TargetFramework>net8.0</TargetFramework></PropertyGroup></Project>\n',
        'Program.cs': 'using System;\nConsole.WriteLine(Calculator.Triple(5));\n',
        'Calculator.cs': 'public class Calculator {\n    public static int Triple(int number) { return number * 2; }\n}\n',
    },
    'discord-local': {
        'app.py': 'from commands import dispatch\n\ndef on_message(text):\n    return dispatch(text)\n',
        'commands.py': 'from service import greet\n\ndef dispatch(text):\n    command, _, name = text.partition(" ")\n    return greet(command) if command == "!hello" else None\n',
        'service.py': 'def greet(name):\n    return f"Hello, {name}!"\n',
        'tests/test_commands.py': 'from app import on_message\n\ndef test_hello():\n    assert on_message("!hello Ada") == "Hello, Ada!"\n',
    },
}

TASKS = {
    'python': [
        ('Исправь подсчёт стоимости корзины.', 'invoice([10,20]) == 30'),
        ('Добавь среднюю цену, включая пустую корзину.', 'average([2,4]) == 3; average([]) == 0'),
        ('Исправь подсчёт и добавь проверку для отрицательных цен.', 'total([-2,5]) == 3; new test covers negatives'),
        ('Исправь счёт и добавь форматирование итога в app.py.', 'invoice still returns total; new formatting API returns str'),
    ],
    'javascript': [
        ('Исправь подсчёт количества в корзине.', 'total([{count:2},{count:4}]) == 6'),
        ('Добавь расчёт стоимости корзины.', 'totalCost([{count:2,price:3}]) == 6'),
        ('Исправь подсчёт и добавь тест пустой корзины.', 'existing suite passes; independent empty cart case passes'),
        ('Проверь и исправь импорт API корзины.', 'index.js exposes total; no API regression'),
    ],
    'typescript': [
        ('Исправь тип порта в настройках сервера.', 'strict build passes; load("8080").port === 8080'),
        ('Добавь валидацию диапазона порта.', 'reject 0, 65536 and nonnumeric values'),
        ('Добавь тесты конфигурации сервера.', 'new tests exercise invalid and normal ports'),
        ('Добавь адрес прослушивания без поломки API.', 'existing load contract remains callable with one argument'),
    ],
    'dotnet': [
        ('Исправь результат Triple в Calculator.cs.', 'compile succeeds; application prints 15'),
        ('Добавь расчёт квадрата с сохранением метода Triple.', 'Square(4) == 16; Triple remains callable'),
        ('Исправь вычисление и добавь тесты отрицательных чисел.', 'Triple(-4) == -12; checked by independent suite'),
        ('Добавь итоговую обработку результата в Program.cs.', 'public Calculator signatures unchanged; program prints correct result'),
    ],
    'discord-local': [
        ('Исправь аргумент команды !hello.', 'on_message("!hello Ada") == "Hello, Ada!"'),
        ('Добавь локальную команду !ping.', 'ping returns pong; hello behavior preserved'),
        ('Обработай пустое имя в команде !hello.', 'empty name produces help without exception'),
        ('Добавь локальный сервис нормализации имени и тесты.', 'whitespace normalized; handler calls service; no networking'),
    ],
}


def generate_orders(root):
    """A local orders application with independent service, adapter and test modules."""
    files = {
        '__init__.py': '',
        'config.py': 'CURRENCIES = {"USD", "EUR"}\n',
        'models.py': 'from dataclasses import dataclass\n\n@dataclass(frozen=True)\nclass Order:\n    quantity: int\n    unit_price: int\n    currency: str\n',
        'repository.py': 'class Repository:\n    def __init__(self):\n        self.items = []\n\n    def save(self, order):\n        self.items.append(order)\n',
        'app.py': 'from orders.handlers.checkout import checkout\nfrom orders.repository import Repository\n\ndef submit(payload):\n    return checkout(payload, Repository())\n',
        'handlers/__init__.py': '',
        'handlers/checkout.py': 'from orders.models import Order\nfrom orders.services.validation import validate\nfrom orders.services.pricing import estimate\n\ndef checkout(payload, repository):\n    order = Order(**payload)\n    validate(order)\n    total = estimate(order)\n    repository.save(order)\n    return {"total": total, "currency": order.currency}\n',
        'services/__init__.py': '',
        'services/pricing.py': 'from orders.services.arithmetic import subtotal\n\ndef estimate(order):\n    return subtotal(order.quantity, order.unit_price)\n',
        'services/arithmetic.py': 'def subtotal(quantity, unit_price):\n    return quantity + unit_price\n',
        'services/validation.py': 'from orders.config import CURRENCIES\n\ndef validate(order):\n    if order.quantity < 1 or order.unit_price < 0 or order.currency not in CURRENCIES:\n        raise ValueError("Invalid order")\n',
        'adapters/__init__.py': '',
        'tests/__init__.py': '',
    }
    for currency in ('usd', 'eur'):
        for channel in ('web', 'kiosk', 'mobile', 'batch', 'partner', 'support'):
            name = f'{channel}_{currency}'
            files[f'adapters/{name}.py'] = (
                'from orders.app import submit\n\ndef handle(quantity, unit_price):\n'
                f'    return submit(dict(quantity=quantity, unit_price=unit_price, currency="{currency.upper()}"))\n'
            )
            files[f'tests/test_{name}.py'] = (
                f'from orders.adapters.{name} import handle\n\n'
                f'def test_currency():\n    assert handle(1, 2)["currency"] == "{currency.upper()}"\n'
            )
    for name, source in files.items():
        target = root / 'orders' / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(source, encoding='utf-8')
    return len(files)


def generate(root):
    for project, files in PROJECTS.items():
        for relative, content in files.items():
            target = root / project / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding='utf-8', newline='\n')


if __name__ == '__main__':
    from argparse import ArgumentParser
    parser = ArgumentParser()
    parser.add_argument('new_directory', type=Path)
    root = parser.parse_args().new_directory
    root.mkdir()
    generate(root)
    print(f'{len(PROJECTS)} проектов, {sum(map(len, TASKS.values()))} сценариев')
