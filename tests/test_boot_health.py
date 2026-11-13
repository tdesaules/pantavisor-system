import json
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import threading
import unittest


class BootHealthTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not shutil.which('cc') or not shutil.which('pkg-config'):
            raise unittest.SkipTest('Native health fixture requires a C compiler and json-c development package')
        flags = subprocess.run(['pkg-config', '--cflags', '--libs', 'json-c'], capture_output=True, text=True)
        if flags.returncode:
            raise unittest.SkipTest('Native health fixture requires json-c development package')
        cls.temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temporary.cleanup)
        cls.binary = Path(cls.temporary.name) / 'bootctl'
        source = Path(__file__).resolve().parents[1] / 'runtime/boot/ventuno-bootctl.c'
        subprocess.run(['cc', '-Wall', '-Wextra', '-Werror', str(source), '-o', str(cls.binary), *flags.stdout.split()], check=True)

    def health(self, containers, status=200):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / 'socket')
            with socket.socket(socket.AF_UNIX) as server:
                server.bind(path); server.listen(1); server.settimeout(5)

                def respond():
                    connection, _ = server.accept()
                    with connection:
                        connection.recv(4096)
                        body = json.dumps(containers).encode()
                        connection.sendall(f'HTTP/1.0 {status} Test\r\nContent-Length: {len(body)}\r\n\r\n'.encode() + body)

                worker = threading.Thread(target=respond)
                worker.start()
                try:
                    result = subprocess.run([str(self.binary), 'health', path], capture_output=True, text=True, timeout=5)
                finally:
                    worker.join(timeout=6)
                return result

    def test_management_and_application_health_are_distinct(self):
        for core_state, app_state, expected in [('READY', 'STARTED', ('1', '0')),
                                                 ('READY', 'READY', ('1', '1')),
                                                 ('STARTED', 'READY', ('0', '0'))]:
            with self.subTest(core=core_state, app=app_state):
                result = self.health([{'name': 'core', 'status': core_state, 'status_goal': 'READY'},
                                      {'name': 'k0s', 'status': app_state, 'status_goal': 'READY'}])
                self.assertEqual(result.returncode, 0)
                values = dict(line.split('=', 1) for line in result.stdout.splitlines())
                self.assertEqual((values['ready'], values['applications_ready']), expected)

    def test_missing_core_and_api_failure_never_report_ready(self):
        result = self.health([])
        self.assertIn('ready=0\n', result.stdout)
        result = self.health([], status=500)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('ready=1', result.stdout)
