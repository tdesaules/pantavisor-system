import fcntl
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('generation_update', Path(__file__).resolve().parents[1] /
                                             'runtime/boot/ventuno-generation-update.py')
updater = importlib.util.module_from_spec(spec)
spec.loader.exec_module(updater)


class GenerationUpdateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.boot, self.store, self.esp, self.inbox = [self.root / name for name in ('boot', 'store', 'esp', 'inbox')]
        for path in (self.boot, self.store, self.esp, self.inbox): path.mkdir()
        self.active = 'a' * 32
        self.pending = 'b' * 32
        self.current = {'ab_schema': '1', 'ab_active': self.active, 'ab_active_revision': 'locals/old',
                        'ab_pending': '', 'ab_pending_revision': '', 'ab_previous': '', 'ab_previous_revision': ''}
        self.original = updater.environment(self.current)
        (self.boot / 'ab-selector.env').write_bytes(self.original)
        (self.store / 'objects').mkdir()
        state = {'#spec': 'pantavisor-service-system@1', 'core/run.json': {'name': 'core'},
                 '_config/core/home/root/.ssh/settings.json': {'fixture': True}}
        for name, entry in [('kernel', 'bsp/kernel.img'), ('initramfs', 'bsp/pantavisor')]:
            data = name.encode()
            digest = hashlib.sha256(data).hexdigest()
            (self.inbox / name).write_bytes(data)
            (self.store / 'objects' / digest).write_bytes(data)
            state[entry] = digest
        (self.inbox / 'bootaa64.efi').write_bytes(b'EFI fixture')
        (self.inbox / 'state.json').write_bytes(updater.canonical(state))
        self.trail = self.store / 'trails/locals/new'
        (self.trail / '.pvr').mkdir(parents=True)
        (self.trail / '.pvr/json').write_bytes(updater.canonical(state))
        self.manifest = {'schema': 1, 'installId': 'c' * 32, 'generation': self.pending,
                         'revision': 'locals/new', 'expectedGeneration': self.active, 'expectedRevision': 'locals/old',
                         'expectedStateSha256': 'd' * 64, 'systemUUID': '11111111-1111-4111-8111-111111111111',
                         'espUUID': '1234-ABCD', 'files': {p.name: updater.checksum(p) for p in self.inbox.iterdir()}}
        (self.inbox / 'manifest.json').write_bytes(updater.canonical(self.manifest))
        for name, value in [('BOOT', self.boot), ('STORE', self.store), ('ESP', self.esp)]:
            p = patch.object(updater, name, value); p.start(); self.addCleanup(p.stop)
        mocks = {
            'verify_running': lambda _: updater.read_environment(self.boot / 'ab-selector.env'),
            'checkpoint': lambda *a, **kw: None,
            'mounted_device': lambda _: ('vfat', '/dev/fixture'),
            'uuid_of': lambda _: '1234-ABCD',
        }
        for name, value in mocks.items():
            p = patch.object(updater, name, value); p.start(); self.addCleanup(p.stop)
        for name, value in [('check_output', b'/dev/fixture'), ('run', None)]:
            p = patch.object(updater.subprocess, name, return_value=value.decode() if isinstance(value, bytes) else value)
            p.start(); self.addCleanup(p.stop)

    def test_live_transaction_publishes_verified_payloads_and_hard_linked_revision(self):
        events = []
        result = updater.stage(self.inbox, events.append)
        self.assertEqual(events, ['payloads-durable', 'trial-durable', 'selector-durable'])
        self.assertEqual(result['status'], 'staged')
        current = updater.read_environment(self.boot / 'ab-selector.env')
        self.assertEqual(current['ab_active'], self.active)
        self.assertEqual(current['ab_pending'], self.pending)
        digest = self.manifest['files']['kernel']
        self.assertEqual((self.trail / 'bsp/kernel.img').stat().st_ino, (self.store / 'objects' / digest).stat().st_ino)
        self.assertTrue((self.trail / '_config/core/home/root/.ssh/settings.json').is_file())
        self.assertEqual((self.trail / 'core/run.json').read_bytes(), b'{"name":"core"}')
        for name in ('_config', '_config/core', '_config/core/home', '_config/core/home/root',
                     '_config/core/home/root/.ssh', 'bsp', 'core'):
            self.assertEqual((self.trail / name).stat().st_mode & 0o777, 0o755)

    def test_interruption_before_selector_keeps_previous_boot_selected(self):
        def fail(event):
            if event == 'trial-durable': raise InterruptedError(event)
        with self.assertRaises(InterruptedError): updater.stage(self.inbox, fail)
        self.assertEqual((self.boot / 'ab-selector.env').read_bytes(), self.original)
        # A repeated request verifies existing immutable payloads and completes.
        self.assertEqual(updater.stage(self.inbox)['status'], 'staged')

    def test_corrupt_upload_is_rejected_before_any_boot_write(self):
        (self.inbox / 'kernel').write_bytes(b'corrupt')
        with self.assertRaisesRegex(ValueError, 'checksum'): updater.stage(self.inbox)
        self.assertEqual((self.boot / 'ab-selector.env').read_bytes(), self.original)
        self.assertFalse((self.boot / 'generations').exists())

    def test_existing_payload_is_never_overwritten(self):
        destination = self.boot / 'generations' / self.pending
        destination.mkdir(parents=True)
        (destination / 'kernel').write_bytes(b'preserve')
        with self.assertRaisesRegex(ValueError, 'collision'): updater.stage(self.inbox)
        self.assertEqual((destination / 'kernel').read_bytes(), b'preserve')
        self.assertEqual((self.boot / 'ab-selector.env').read_bytes(), self.original)

    def test_selector_lock_excludes_native_confirmation_and_other_updaters(self):
        with (self.boot / '.ab-selector.lock').open('w') as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            with self.assertRaises(BlockingIOError): updater.stage(self.inbox)
        self.assertFalse((self.boot / 'generations').exists())

    def test_staged_state_mismatch_cannot_select_candidate(self):
        (self.trail / '.pvr/json').write_text('{}')
        with self.assertRaisesRegex(ValueError, 'revision differs'): updater.stage(self.inbox)
        self.assertEqual((self.boot / 'ab-selector.env').read_bytes(), self.original)

    def test_symlink_upload_is_refused(self):
        kernel = self.inbox / 'kernel'
        kernel.unlink(); kernel.symlink_to(self.store / 'objects' / self.manifest['files']['kernel'])
        with self.assertRaises(OSError): updater.stage(self.inbox)
        self.assertFalse((self.boot / 'generations').exists())

    def test_checkpoint_preflight_failure_prevents_staging(self):
        with patch.object(updater, 'checkpoint', side_effect=OSError('unsupported')):
            with self.assertRaises(OSError): updater.stage(self.inbox)
        self.assertFalse((self.boot / 'generations').exists())
