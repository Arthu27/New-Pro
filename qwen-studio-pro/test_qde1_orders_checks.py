import sys
import unittest
from pathlib import Path

root = Path(__file__).resolve().parent
sys.path.insert(0, str(root / ('src' if (root / 'src').is_dir() else 'qde1-native-agent')))
from qde1_orders_checks import ARITHMETIC, PRICING, evaluate, verify_candidate


class OrdersChecks(unittest.TestCase):
    def test_two_defects_and_independent_oracle(self):
        arithmetic = 'def subtotal(quantity, unit_price):\n    return quantity + unit_price\n'
        pricing = ('from orders.services.arithmetic import subtotal\n'
                   'def estimate(order):\n    return subtotal(order.quantity, order.unit_price) + 1\n')
        self.assertEqual(evaluate(arithmetic, pricing)['status'], 'FAIL')
        fixed = arithmetic.replace('quantity + unit_price', 'quantity * unit_price')
        self.assertEqual(evaluate(fixed, pricing)['status'], 'FAIL')
        self.assertEqual(evaluate(fixed, pricing.replace(' + 1', ''))['status'], 'PASS')

    def test_untrusted_constructs_are_blocked(self):
        self.assertEqual(evaluate('import os', 'raise SystemExit')['status'], 'BLOCKED')

    def test_candidate_overlay_and_scope(self):
        files = {
            ARITHMETIC: 'def subtotal(quantity, unit_price):\n    return quantity + unit_price\n',
            PRICING: 'from orders.services.arithmetic import subtotal\ndef estimate(order):\n    return subtotal(order.quantity, order.unit_price)\n',
        }
        self.assertEqual(verify_candidate(files.get, {})['status'], 'FAIL')
        fixed = {ARITHMETIC:files[ARITHMETIC].replace(' + ', ' * ')}
        report = verify_candidate(files.get, fixed)
        self.assertEqual(report['status'], 'PASS')
        self.assertEqual(verify_candidate(files.get, {**fixed, 'unrelated.py':'x=1'})['status'], 'BLOCKED')
