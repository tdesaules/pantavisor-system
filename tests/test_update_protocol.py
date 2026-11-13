from pathlib import Path
import tempfile
import unittest
from tools.pvbuild.model import load
from tools.pvbuild.update_protocol import stage, select, rollback, begin_trial, choose_trial_boot, confirm_trial


class UpdateProtocolTests(unittest.TestCase):
    def trial_fixture(self, root):
        system, esp, payload = (root / name for name in ('system', 'esp', 'payload'))
        payload.mkdir()
        for generation in ('a', 'b'):
            (payload / 'kernel').write_text(generation)
            stage(system, esp, payload, payload, generation * 32)
        select(system, esp, 'a' * 32, None)
        (system / 'pvstore.ext4').write_bytes(b'Core persistent store')
        (root / 'application-data').write_bytes(b'Kubernetes persistent data')
        return system, esp

    def test_trial_budget_recovers_confirmed_generation_without_touching_data(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            system, esp = self.trial_fixture(root)
            begin_trial(system, esp, 'b' * 32, 'a' * 32, 'k0s')
            self.assertEqual(load(system / 'selector.json')['active'], 'a' * 32)
            self.assertEqual(choose_trial_boot(system, esp), 'b' * 32)
            self.assertEqual(choose_trial_boot(system, esp), 'b' * 32)
            self.assertEqual(choose_trial_boot(system, esp), 'a' * 32)
            self.assertEqual((system / 'pvstore.ext4').read_bytes(), b'Core persistent store')
            self.assertEqual((root / 'application-data').read_bytes(), b'Kubernetes persistent data')

    def test_kubernetes_health_is_required_and_cannot_confirm_an_unbooted_trial(self):
        with tempfile.TemporaryDirectory() as temporary:
            system, esp = self.trial_fixture(Path(temporary))
            begin_trial(system, esp, 'b' * 32, 'a' * 32, 'k0s')
            health = dict(coreReady=True, timeSynchronized=True, apiReady=True, nodeReady=True)
            with self.assertRaisesRegex(ValueError, 'booted trial'):
                confirm_trial(system, esp, 'b' * 32, health)
            choose_trial_boot(system, esp)
            for missing in health:
                with self.subTest(missing=missing), self.assertRaisesRegex(ValueError, 'health'):
                    confirm_trial(system, esp, 'b' * 32, health | {missing: False})
                self.assertEqual(load(system / 'selector.json')['active'], 'a' * 32)
            confirm_trial(system, esp, 'b' * 32, health)
            self.assertEqual(load(system / 'selector.json'), {'active': 'b' * 32, 'previous': 'a' * 32, 'pending': None})
            rollback(system, esp)
            self.assertEqual(choose_trial_boot(system, esp), 'a' * 32)

    def test_interrupted_attempt_is_consumed_before_execution(self):
        with tempfile.TemporaryDirectory() as temporary:
            system, esp = self.trial_fixture(Path(temporary))
            begin_trial(system, esp, 'b' * 32, 'a' * 32, 'base', attempts=1)
            def cut(_):
                raise RuntimeError('power cut')
            with self.assertRaisesRegex(RuntimeError, 'power cut'):
                choose_trial_boot(system, esp, checkpoint=cut)
            self.assertEqual(choose_trial_boot(system, esp), 'a' * 32)

    def test_corruption_falls_back_to_confirmed_generation_or_rescue(self):
        with tempfile.TemporaryDirectory() as temporary:
            system, esp = self.trial_fixture(Path(temporary))
            begin_trial(system, esp, 'b' * 32, 'a' * 32, 'base')
            (esp / 'generations' / ('b' * 32) / 'kernel').write_text('corrupted EFI')
            self.assertEqual(choose_trial_boot(system, esp), 'a' * 32)
            (system / 'generations' / ('a' * 32) / 'kernel').write_text('corrupted kernel')
            self.assertIsNone(choose_trial_boot(system, esp))

    def test_confirmation_powercut_never_exposes_half_a_selector(self):
        for boundary in ('before-trial-confirmation', 'trial-confirmation-durable'):
            with self.subTest(boundary=boundary), tempfile.TemporaryDirectory() as temporary:
                system, esp = self.trial_fixture(Path(temporary))
                begin_trial(system, esp, 'b' * 32, 'a' * 32, 'base')
                choose_trial_boot(system, esp)
                def cut(point):
                    if point == boundary:
                        raise RuntimeError('power cut')
                with self.assertRaisesRegex(RuntimeError, 'power cut'):
                    confirm_trial(system, esp, 'b' * 32, dict(coreReady=True, timeSynchronized=True), cut)
                self.assertEqual(load(system / 'selector.json')['active'], ('b' if boundary.endswith('durable') else 'a') * 32)

    def test_stale_or_overlapping_trial_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            system, esp = self.trial_fixture(Path(temporary))
            with self.assertRaises(ValueError):
                begin_trial(system, esp, 'b' * 32, 'c' * 32, 'base')
            begin_trial(system, esp, 'b' * 32, 'a' * 32, 'base')
            with self.assertRaises(ValueError):
                begin_trial(system, esp, 'b' * 32, 'a' * 32, 'base')

    def test_failure_at_every_boundary_preserves_a_complete_generation(self):
        for boundary in ('esp-durable', 'system-durable', 'manifest-durable', 'before-selector', 'selector-durable'):
            with self.subTest(boundary=boundary), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                system, esp, payload, efi = [root / p for p in ('system', 'esp', 'payload', 'efi')]
                payload.mkdir(); efi.mkdir()
                (payload / 'kernel').write_bytes(b'old kernel')
                (efi / 'boot.efi').write_bytes(b'old EFI')
                stage(system, esp, payload, efi, 'a' * 32)
                select(system, esp, 'a' * 32, None)
                (payload / 'kernel').write_bytes(b'new kernel')
                (efi / 'boot.efi').write_bytes(b'new EFI')

                def powercut(point):
                    if point == boundary: raise RuntimeError('power cut')

                with self.assertRaisesRegex(RuntimeError, 'power cut'):
                    stage(system, esp, payload, efi, 'b' * 32, powercut)
                    select(system, esp, 'b' * 32, 'a' * 32, powercut)
                active = load(system / 'selector.json')['active']
                self.assertEqual(active, ('b' if boundary == 'selector-durable' else 'a') * 32)
                self.assertEqual((system / 'generations' / active / 'kernel').read_bytes(),
                                 b'new kernel' if active == 'b' * 32 else b'old kernel')
                self.assertEqual((esp / 'generations' / active / 'boot.efi').read_bytes(),
                                 b'new EFI' if active == 'b' * 32 else b'old EFI')
                if active == 'b' * 32:
                    rollback(system, esp)
                    self.assertEqual(load(system / 'selector.json')['active'], 'a' * 32)

    def test_corrupt_esp_cannot_be_selected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            payload = root / 'payload'; payload.mkdir()
            (payload / 'file').write_bytes(b'valid')
            system, esp = root / 'system', root / 'esp'
            stage(system, esp, payload, payload, 'a' * 32)
            (esp / 'generations' / ('a' * 32) / 'file').write_bytes(b'corrupt')
            with self.assertRaisesRegex(ValueError, 'integrity'):
                select(system, esp, 'a' * 32, None)
            self.assertFalse((system / 'selector.json').exists())
