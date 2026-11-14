import unittest
import json
from pathlib import Path
import tempfile
from tools.pvbuild.adapters.grub_ab import dispatcher, selector, trial_budget
from tools.pvbuild.ab_linux_probe import qualify


class GenerationDispatcherTests(unittest.TestCase):
    def test_linux_probe_refuses_physical_packages_before_creating_outputs(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'installation.json').write_text(json.dumps({'emulated': False, 'profile': 'base'}))
            with self.assertRaisesRegex(ValueError, 'isolated emulated'):
                qualify(root, root / 'key', '', root / 'output')
            self.assertFalse((root / 'output').exists())

    def test_selector_is_bounded_and_requires_consistent_identities(self):
        self.assertEqual(len(selector('a' * 32, 'locals/base', 'b' * 32, 'locals/candidate')), 1024)
        for args in [('a' * 32, 'locals/base', '', 'locals/candidate'),
                     ('a' * 32, 'locals/base', 'a' * 32, 'locals/candidate'),
                     ('a' * 32, 'locals/base;halt'), ('../bad', 'locals/base')]:
            with self.assertRaises(ValueError):
                selector(*args)

    def test_trial_budget_is_small_and_generation_bound(self):
        self.assertIn(b'ab_trial_generation=' + b'b' * 32, trial_budget('b' * 32))
        for value in (0, 3, True, '2'):
            with self.assertRaises(ValueError):
                trial_budget('b' * 32, value)

    def test_physical_dispatcher_requires_esp_identity(self):
        with self.assertRaises(ValueError):
            dispatcher('11111111-1111-4111-8111-111111111111', 'a' * 32)
        text = dispatcher('11111111-1111-4111-8111-111111111111', 'a' * 32, '1234-ABCD')
        self.assertIn('--fs-uuid --set=ab_esp 1234-ABCD', text)
        self.assertNotIn('ABPROBE.ID', text)
