from pathlib import Path
import tempfile
import unittest
from tools.pvbuild.adapters.grub_ab import generation_config, dispatcher
from tools.pvbuild.integration import qualification_override
from tools.pvbuild.native_generations import prepare


class GenerationPackageTests(unittest.TestCase):
    def test_payload_uses_generation_paths_and_checksum_verification(self):
        text = generation_config('11111111-1111-4111-8111-111111111111', 'a' * 32, 'b' * 32, emulated=True)
        prefix = '/boot/pantavisor/generations/' + 'b' * 32
        self.assertIn('if ! linux ' + prefix + '/kernel', text)
        self.assertIn('if ! initrd ' + prefix + '/initramfs', text)
        self.assertIn('--check ' + prefix + '/payload.sha256', text)
        self.assertIn('ventuno_generation=' + 'b' * 32, text)
        self.assertNotIn('    linux /boot/pantavisor/kernel ', text)
        parent = dispatcher('11111111-1111-4111-8111-111111111111', 'a' * 32, '1234-ABCD')
        self.assertIn('/efi.sha256', parent)

    def test_test_composition_preserves_boot_contract_and_resource_settings(self):
        bundle = {'composition': {'bootContract': 'emmc-generations-v2', 'containers': {
            'core': {'memoryMiB': 768, 'settings': {'ntpServers': ['original']}},
            'k0s': {'hostReserveMiB': 1536}}}}
        result = qualification_override(bundle, '10.0.2.2:12345')
        self.assertEqual(result['bootContract'], 'emmc-generations-v2')
        self.assertEqual(result['containers']['core']['memoryMiB'], 768)
        self.assertEqual(result['containers']['k0s']['hostReserveMiB'], 1536)
        self.assertEqual(bundle['composition']['containers']['core']['settings']['ntpServers'], ['original'])

    def test_missing_esp_identity_or_modules_prevents_package_creation(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with self.assertRaisesRegex(ValueError, 'physical ESP'):
                prepare(root / 'state', '11111111-1111-4111-8111-111111111111', root / 'modules', root / 'out')
            self.assertFalse((root / 'out').exists())
            with self.assertRaisesRegex(ValueError, 'checksum modules'):
                prepare(root / 'state', '11111111-1111-4111-8111-111111111111', root / 'modules', root / 'out', emulated=True)
            self.assertFalse((root / 'out').exists())
