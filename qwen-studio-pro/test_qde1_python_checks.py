import sys
import unittest
from pathlib import Path

here = Path(__file__).resolve().parent
sys.path.insert(0, str(here / 'src' if (here / 'src').is_dir() else here / 'qde1-native-agent'))
from qwen_python_checks import TEST_FILE, check


class PythonChecks(unittest.TestCase):
    def test_logic_failure_then_success(self):
        bad = check('def double(x):\n    return x + 2\n', TEST_FILE)
        good = check('def double(x):\n    return x * 2\n', TEST_FILE)
        self.assertEqual((bad['status'], bad['tests'], bad['failures']), ('FAIL', 3, 3))
        self.assertEqual((good['status'], good['tests'], good['failures']), ('PASS', 3, 0))
        self.assertIn('AssertionError', bad['output'])
        self.assertNotEqual(bad['source_sha256'], good['source_sha256'])

    def test_untrusted_suite_and_unsupported_source_are_blocked(self):
        for source, tests in [
            ('def double(x):\n    return x*2\n', TEST_FILE + '# rewritten\n'),
            ('import os\ndef double(x):\n    return x*2\n', TEST_FILE),
            ('def double(x):\n    return str(x)\n', TEST_FILE),
        ]:
            result = check(source, tests)
            self.assertEqual(result['status'], 'BLOCKED')
            self.assertEqual(result['tests'], 0)
