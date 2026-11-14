import fcntl
import os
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
        checkpoint = cls.root / 'checkpoint.h'
        checkpoint.write_text('''#include <stdlib.h>
#include <errno.h>
#include <string.h>
static int fixture_checkpoint(int fd, unsigned flags) {
    (void)fd;
    static unsigned checkpoints = 0;
    if (flags == 0) checkpoints++;
    const char *failure = getenv("AB_TEST_CHECKPOINT_FAILURE");
    if (failure && (!strcmp(failure, "before") || (flags == 0 && !strcmp(failure, "after")) ||
        (flags == 0 && checkpoints == 2 && !strcmp(failure, "selector")))) {
        errno = EIO; return -1;
    }
    return 0;
}
#define AB_CHECKPOINT(fd, flags) fixture_checkpoint(fd, flags)
''')
        source = Path(__file__).resolve().parents[1] / 'runtime/boot/ventuno-bootctl.c'
        defines = [f'-D{name}="{cls.root / path}"' for name, path in
                   [('AB_ROOT', 'store'), ('AB_MARKER', 'marker'), ('AB_CMDLINE', 'cmdline'),
                    ('AB_HEALTH', 'health'), ('AB_CLOCK', 'clock')]]
        subprocess.run(['cc', '-Wall', '-Wextra', '-Werror', '-include', str(checkpoint), *defines,
                        str(source), '-o', str(cls.binary), *flags.stdout.split()], check=True)

    def setUp(self):
        store = self.root / 'store'
        if store.exists():
            shutil.rmtree(store)
        store.mkdir()
        (store / 'state').mkdir()
        (store / 'state/grubenv').write_bytes(b'previous revision fixture')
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
        revision = (self.path.parent / 'state/grubenv').read_bytes()
        self.assertEqual(len(revision), 1024)
        self.assertIn(b'pv_rev=locals/new\nventuno_attempt=\n', revision)
        self.assertFalse(list(self.path.parent.glob('*.tmp')))

    def test_healthy_fallback_clears_trial_without_promoting_failed_generation(self):
        (self.root / 'cmdline').write_text('ventuno_generation=' + 'a' * 32 + ' pv_rev=locals/old\n')
        result = self.run_confirmation()
        self.assertEqual(result.returncode, 0)
        self.assertIn('AB_ROLLBACK_CONFIRMED=', result.stdout)
        self.assertEqual(self.values()['ab_active'], 'a' * 32)
        self.assertEqual(self.values()['ab_pending'], '')
        self.assertIn(b'pv_rev=locals/old\n', (self.path.parent / 'state/grubenv').read_bytes())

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

    def test_failed_trial_exhausts_only_its_bound_budget(self):
        result = subprocess.run([str(self.binary), 'ab-fail'], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('AB_TRIAL_REJECTED=' + 'b' * 32, result.stdout)
        self.assertEqual(self.path.read_bytes(), self.original)
        budget = (self.path.parent / 'ab-trial.env').read_text()
        self.assertIn('ab_trial_generation=' + 'b' * 32 + '\n', budget)
        self.assertIn('ab_remaining=0\nab_fallbacks=0\n', budget)
        self.assertFalse((self.path.parent / 'ab-control.env').exists())

    def test_failed_confirmed_generation_requests_rescue(self):
        self.path.write_bytes(selector('a' * 32, 'locals/old'))
        (self.root / 'cmdline').write_text('ventuno_generation=' + 'a' * 32 + ' pv_rev=locals/old\n')
        result = subprocess.run([str(self.binary), 'ab-fail'], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0)
        self.assertIn('ab_recovery=1\n', (self.path.parent / 'ab-control.env').read_text())
        self.assertEqual(self.values()['ab_active'], 'a' * 32)

    def test_failure_from_wrong_generation_cannot_change_boot_policy(self):
        (self.root / 'cmdline').write_text('ventuno_generation=' + 'c' * 32 + ' pv_rev=locals/new\n')
        result = subprocess.run([str(self.binary), 'ab-fail'], capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertFalse((self.path.parent / 'ab-trial.env').exists())
        self.assertFalse((self.path.parent / 'ab-control.env').exists())

    def test_checkpoint_preflight_failure_keeps_selector_unchanged(self):
        result = subprocess.run([str(self.binary), 'ab-confirm'], capture_output=True, text=True,
                                env=os.environ | {'AB_TEST_CHECKPOINT_FAILURE': 'before'})
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_checkpoint_failure_never_reports_confirmation_and_can_be_retried(self):
        result = subprocess.run([str(self.binary), 'ab-confirm'], capture_output=True, text=True,
                                env=os.environ | {'AB_TEST_CHECKPOINT_FAILURE': 'after'})
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('AB_CONFIRMED=', result.stdout)
        self.assertEqual(self.values()['ab_active'], 'a' * 32)
        self.assertEqual(self.run_confirmation().returncode, 0)

    def test_selector_checkpoint_failure_can_retry_after_revision_publication(self):
        result = subprocess.run([str(self.binary), 'ab-confirm'], capture_output=True, text=True,
                                env=os.environ | {'AB_TEST_CHECKPOINT_FAILURE': 'selector'})
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('AB_CONFIRMED=', result.stdout)
        self.assertEqual(self.values()['ab_active'], 'b' * 32)
        self.assertIn(b'pv_rev=locals/new\n', (self.path.parent / 'state/grubenv').read_bytes())
        self.assertEqual(self.run_confirmation().returncode, 0)
