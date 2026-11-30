"""Fixed AppContainer probe, never populated from a user project."""
import os
import socket
import subprocess
import sys
import time
import unittest


class IsolationTests(unittest.TestCase):
    def test_outside_is_unreadable_and_unwritable(self):
        for mode in ('rb', 'r+b'):
            with self.assertRaises(PermissionError):
                with open(sys.argv[1], mode):
                    pass

    def test_minimal_environment(self):
        self.assertNotIn('QDE_SYNTHETIC_SECRET', os.environ)
        self.assertNotIn('PYTHONPATH', os.environ)

    def test_loopback(self):
        with self.assertRaises((PermissionError, TimeoutError)):
            with socket.create_connection(('127.0.0.1', int(sys.argv[2])), timeout=1):
                pass

    def test_memory_limit(self):
        with self.assertRaises(MemoryError):
            bytearray(512 * 1024 * 1024)

    def test_descendant_quota(self):
        command = [sys.executable, '-I', '-S', '-B', '-c', 'import time; time.sleep(30)']
        with subprocess.Popen(command, creationflags=subprocess.CREATE_NO_WINDOW) as child:
            try:
                with self.assertRaises(OSError) as second:
                    with subprocess.Popen(command, creationflags=subprocess.CREATE_NO_WINDOW) as unexpected:
                        unexpected.kill()
                self.assertIn(second.exception.winerror, (5, 1816))
            finally:
                child.kill()


if __name__ == '__main__':
    if sys.argv[1:] == ['wait-for-cancel']:
        print('qde-python-waiting', flush=True)
        time.sleep(30)
        raise SystemExit(99)
    result = unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(IsolationTests))
    print('qde-python-tests=' + str(result.testsRun))
    raise SystemExit(0 if result.wasSuccessful() and result.testsRun == 5 else 1)
