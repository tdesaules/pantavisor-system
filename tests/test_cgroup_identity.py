from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


class CgroupIdentityTests(unittest.TestCase):
    def test_patched_parser_keeps_the_outer_platform_identity(self):
        if not shutil.which('cc') or not shutil.which('patch'):
            self.skipTest('Cgroup patch fixture requires cc and patch')
        root = Path(__file__).resolve().parents[1]
        patch = root / 'build/meta-system/recipes-pv/pantavisor/files/0005-identify-platform-in-nested-cgroups.patch'
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            shutil.copyfile(root / 'tests/fixtures/cgroup-unified.c', directory / 'cgroup.c')
            subprocess.run(['patch', '--fuzz=0', '-p1', '-i', str(patch)], cwd=directory, check=True, capture_output=True)
            binary = directory / 'parser'
            subprocess.run(['cc', '-Wall', '-Werror', 'cgroup.c', '-o', str(binary)], cwd=directory, check=True)
            cases = {
                '0::/lxc/k0s/k0s-system\n': 'k0s',
                '0::/lxc/k0s/kubepods/pod123\n': 'k0s',
                '0::/lxc/k0s/lxc/core\n': 'k0s',
                '0::/lxc/core-untrusted/child\n': 'core-untrusted',
                '0::/lxc/core\n': 'core',
                '0::/lxc/k0s': 'k0s',
                '0::/lxc/\n': '<none>',
                '0::/\n': '_pv_',
                '0::/unrecognized\n': '<none>',
            }
            for data, expected in cases.items():
                with self.subTest(data=data):
                    result = subprocess.check_output([str(binary)], input=data, text=True).strip()
                    self.assertEqual(result, expected)
