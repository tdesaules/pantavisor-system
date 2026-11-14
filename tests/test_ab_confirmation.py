import fcntl
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest
from tools.pvbuild.adapters.grub_ab import selector


class NativeConfirmationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not shutil.which('cc') or not shutil.which('pkg-config'):
            raise unittest.SkipTest('Native confirmation fixture requires cc and json-c')
        flags = subprocess.run(['pkg-config', '--cflags', '--libs', 'json-c'], capture_output=True, text=True)
        if flags.returncode:
            raise unittest.SkipTest('Native confirmation fixture requires json-c development headers')
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.root = Path(cls.tmp.name)
        cls.binary = cls.root / 'bootctl'
        source = Path(__file__).resolve().parents[1] / 'runtime/boot/ventuno-bootctl.c'
        defines = [f'-D{name}="{cls.root / path}"' for name, path in
                   [('AB_ROOT', 'store'), ('AB_MARKER', 'marker'), ('AB_CMDLINE', 'cmdline'),
                    ('AB_HEALTH', 'health'), ('AB_CLOCK', 'clock')]]
        subprocess.run(['cc', '-Wall', '-Wextra', '-Werror', *defines, str(source), '-o', str(cls.binary), *flags.stdout.split()], check=True)

    def setUp(self):
        store = self.root / 'store'
        if store.exists():
            shutil.rmtree(store)
        store.mkdir()
        self.path = store / 'ab-selector.env'
        self.original = selector('a' * 32, 'locals/old', 'b' * 32, 'locals/new')
        self.path.write_bytes(self.original)
        (self.root / 'marker').write_text('experimental-v2\n')
        (self.root / 'cmdline').write_text('ventuno_generation=' + 'b' * 32 + ' pv_rev=locals/new\n')
        (self.root / 'health').write_text(f'response_at={int(time.clock_gettime(time.CLOCK_BOOTTIME))}\nready=1\napplications_ready=1\n')
        (self.root / 'clock').write_text(str(int(time.time())) + '\n')

    def run_confirmation(self):
        return subprocess.run([str(self.binary), 'ab-confirm'], capture_output=True, text=True)

    def values(self):
        raw = self.path.read_bytes()
        self.assertEqual(len(raw), 1024)
        return dict(line.split('=', 1) for line in raw.decode().splitlines() if not line.startswith('#'))

    def test_healthy_pending_generation_is_atomically_promoted(self):
        result = self.run_confirmation()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('AB_CONFIRMED=' + 'b' * 32, result.stdout)
        values = self.values()
        self.assertEqual((values['ab_active'], values['ab_active_revision']), ('b' * 32, 'locals/new'))
        self.assertEqual((values['ab_previous'], values['ab_previous_revision']), ('a' * 32, 'locals/old'))
        self.assertEqual(values['ab_pending'], '')
        self.assertFalse(list(self.path.parent.glob('*.tmp')))

    def test_healthy_fallback_clears_trial_without_promoting_failed_generation(self):
        (self.root / 'cmdline').write_text('ventuno_generation=' + 'a' * 32 + ' pv_rev=locals/old\n')
        result = self.run_confirmation()
        self.assertEqual(result.returncode, 0)
        self.assertIn('AB_ROLLBACK_CONFIRMED=', result.stdout)
        self.assertEqual(self.values()['ab_active'], 'a' * 32)
        self.assertEqual(self.values()['ab_pending'], '')

    def test_missing_or_unhealthy_evidence_does_not_change_selector(self):
        cases = [('cmdline', 'ventuno_generation=' + 'c' * 32 + ' pv_rev=locals/new\n'),
                 ('cmdline', 'ventuno_generation=' + 'b' * 32 + ' pv_rev=locals/wrong\n'),
                 ('health', 'response_at=0\nready=1\napplications_ready=1\n'),
                 ('health', f'response_at={int(time.clock_gettime(time.CLOCK_BOOTTIME))}\nready=1\napplications_ready=0\n'),
                 ('clock', '0\n')]
        for name, data in cases:
            with self.subTest(name=name, data=data):
                self.setUp()
                (self.root / name).write_text(data)
                self.assertNotEqual(self.run_confirmation().returncode, 0)
                self.assertEqual(self.path.read_bytes(), self.original)
        self.setUp()
        (self.root / 'marker').unlink()
        self.assertNotEqual(self.run_confirmation().returncode, 0)
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_concurrent_writer_and_truncated_selector_fail_closed(self):
        with (self.path.parent / '.ab-selector.lock').open('w') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertNotEqual(self.run_confirmation().returncode, 0)
        self.assertEqual(self.path.read_bytes(), self.original)
        self.path.write_bytes(self.original[:800])
        self.assertNotEqual(self.run_confirmation().returncode, 0)
        self.assertEqual(self.path.read_bytes(), self.original[:800])
