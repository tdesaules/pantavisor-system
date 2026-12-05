import hashlib
import os
import re
import shutil
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from tools.pvbuild.factory import factory_inputs, release_kit
from tools.pvbuild.factory_flash import flash, preflight, program


class FactoryTests(unittest.TestCase):
    def test_factory_excludes_server_storage_and_shared_credentials(self):
        bundle = {'profile': 'base', 'composition': {'profile': 'base', 'platform': 'ventuno-q', 'bootContract': 'emmc-generations-v2',
                                                    'containers': {'core': {}}}}
        d = {'rootUUID': '11111111-1111-4111-8111-111111111111'}
        self.assertEqual(factory_inputs(bundle, d, 'a'*32), d['rootUUID'])
        for field in ('appStorage', 'sshHostKeyFile'):
            with self.assertRaises(ValueError): factory_inputs(bundle, {**d, field: 'unexpected'}, 'a'*32)
        bundle['composition']['containers']['k0s'] = {}
        with self.assertRaises(ValueError): factory_inputs(bundle, d, 'a'*32)

    @unittest.skipUnless(shutil.which('gzip'), 'requires gzip for compressed transport')
    def test_flash_plan_and_failed_readback_never_write_esp(self):
        calls = []
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            for name in ('system.img', 'esp.img'): (path/name).write_bytes(b'test fixture')
            meta = {'cid': 'a'*32, 'installId': 'b'*32, 'generation': 'c'*32,
                    'files': {n.name: {'size': 1048576, 'sha256': hashlib.sha256(n.read_bytes()).hexdigest()}
                              for n in path.iterdir()}}
            def execute(args, **kw):
                calls.append(args[-1])
                if 'stdin' in kw and hasattr(kw['stdin'], 'read'): kw['stdin'].read()
            with patch('subprocess.run', side_effect=execute), patch('subprocess.check_output', return_value='wrong  -\n'):
                plan = program(path, meta, ['ssh'], False)
                self.assertEqual(plan['written'], [])
                self.assertEqual(len(calls), 1)
                self.assertNotIn('gzip -dc', calls[0])
                with self.assertRaisesRegex(RuntimeError, 'system readback'): program(path, meta, ['ssh'], True)
                writes = [line for c in calls for line in c.splitlines() if line.startswith('gzip -dc')]
                self.assertEqual(writes, ['gzip -dc > /dev/mmcblk0p71'])

    @unittest.skipUnless(shutil.which('ssh-keygen'), 'requires OpenSSH signatures')
    def test_untrusted_signature_fails_before_network(self):
        with tempfile.TemporaryDirectory() as temp:
            d = Path(temp)
            (d/'factory.json').write_text('{}')
            subprocess.run(['ssh-keygen', '-q', '-N', '', '-t', 'ed25519', '-f', str(d/'key')], check=True)
            subprocess.run(['ssh-keygen', '-q', '-Y', 'sign', '-n', 'pantavisor-factory-v1',
                            '-f', str(d/'key'), str(d/'factory.json')], check=True)
            (d/'allowed').write_text('factory '+(d/'key.pub').read_text())
            (d/'factory.json').write_text('{"tampered":true}')
            with patch('tools.pvbuild.factory_flash.program') as remote, self.assertRaises(subprocess.CalledProcessError):
                flash(d, d/'allowed', ['ssh'], 'a'*32, True, d/'receipt')
            remote.assert_not_called()
            self.assertFalse((d/'receipt').exists())

    def test_public_kit_refuses_private_extra_even_if_listed_in_outer_inventory(self):
        desc = {'source': {'dirty': False}, 'files': {}}
        meta = {'profile':'base', 'composition':{'profile':'base','platform':'ventuno-q','bootContract':'emmc-generations-v2'},
                'source':{'dirty':False}, 'components':{k:{'directory':'components/'+k,'metadata':desc} for k in ('core','bsp')},
                'files': {'components/core/component.json':{},'components/bsp/component.json':{},'state/ssh-host-key':{}}}
        with tempfile.TemporaryDirectory() as temp, patch('tools.pvbuild.factory.verify_bundle', return_value=meta):
            root = Path(temp)
            with self.assertRaisesRegex(ValueError, 'non-component'):
                release_kit(root, root/'key', root/'public')
            self.assertFalse((root/'public').exists())

    @unittest.skipUnless(all(shutil.which(n) for n in ('gzip','dd','sha256sum','sh','sync')), 'requires POSIX transport tools')
    def test_flash_transport_roundtrip_on_regular_file_fixture(self):
        """Only substitute the remote RAM/hardware checks, using two ordinary files."""
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            local = root/'images'
            local.mkdir()
            remote = root/'mock-board'
            (remote/'run').mkdir(parents=True)
            (remote/'dev').mkdir()
            files = {}
            for name in ('system.img','esp.img'):
                data = os.urandom(2**20)
                (local/name).write_bytes(data)
                files[name] = {'size':len(data),'sha256':hashlib.sha256(data).hexdigest()}
            meta = {'cid':'a'*32,'installId':'b'*32,'generation':'c'*32,'files':files}
            sentinel = remote/'dev/mmcblk0p70'
            sentinel.write_bytes(b'preserve vendor persist')
            for n in (69,71): (remote/f'dev/mmcblk0p{n}').write_bytes(b'old filesystem')
            transport = root/'transport'
            transport.write_text(f'''#!/usr/bin/env python3
import os, sys
cmd=sys.argv[-1].replace("/dev/mmcblk0", "{remote}/dev/mmcblk0").replace("/run/pantavisor-factory.lock", "{remote}/run/pantavisor-factory.lock")
os.execl("/bin/sh","sh","-c",cmd)
''')
            transport.chmod(0o700)
            with patch('tools.pvbuild.factory_flash.preflight', return_value='set -eu\n'):
                report = program(local, meta, [str(transport)], True)
            self.assertEqual(len(report['written']), 2)
            self.assertEqual((remote/'dev/mmcblk0p71').read_bytes(), (local/'system.img').read_bytes())
            self.assertEqual((remote/'dev/mmcblk0p69').read_bytes(), (local/'esp.img').read_bytes())
            self.assertEqual(sentinel.read_bytes(), b'preserve vendor persist')
            self.assertFalse((remote/'run/pantavisor-factory.lock').exists())

    @unittest.skipUnless(all(shutil.which(n) for n in ('tr','awk','wc','ls','readlink','grep','cat')),
                         'requires the target POSIX utilities')
    def test_remote_preflight_executes_layout_guards(self):
        # Execute the generated shell, substituting only Linux hardware facts.
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for name in ('proc/device-tree', 'proc/self', 'run', 'bin', 'dev', 'sys/class/block', 'sys/devices/mmcblk0/device'):
                (root/name).mkdir(parents=True)
            (root/'run/ventuno-recovery').touch()
            (root/'proc/device-tree/compatible').write_bytes(b'arduino,monza\0qcom,qcs8300\0')
            (root/'proc/self/mountinfo').write_text('')
            (root/'proc/swaps').write_text('Filename Type Size Used Priority\n')
            disk = root/'sys/devices/mmcblk0'
            (disk/'device/type').write_text('MMC\n')
            (disk/'device/cid').write_text('a'*32+'\n')
            (root/'sys/class/block/mmcblk0').symlink_to(disk)
            for part in ('69', '71'):
                p = disk/('mmcblk0p'+part)
                (p/'holders').mkdir(parents=True)
                for name, value in [('ro','0'),('partition',part),('dev','259:'+part)]: (p/name).write_text(value+'\n')
                (root/'sys/class/block'/p.name).symlink_to(p)
                (root/'dev'/p.name).touch()
            for name, script in {
                'id': 'echo 0', 'blockdev': 'echo 4294967296',
                'blkid': '''case "$*" in *PTTYPE*) echo gpt;; *PART_ENTRY_NAME*p69) echo efi;;
*PART_ENTRY_NAME*p71) echo system;; *PART_ENTRY_TYPE*p69) echo c12a7328-f81f-11d2-ba4b-00a0c93ec93b;;
*PART_ENTRY_TYPE*p71) echo b921b045-1df0-41c3-af44-4c6f280d3fae;; *) exit 1;; esac'''
            }.items():
                f = root/'bin'/name; f.write_text('#!/bin/sh\n'+script+'\n'); f.chmod(0o700)
            meta = {'cid': 'a'*32, 'files': {'system.img': {'size': 2**31}, 'esp.img': {'size': 512*1024**2}}}
            def check():
                cmd = re.sub(r'(?<!\w)/(sys|proc|run|dev)/', lambda m: temp+m[0], preflight(meta))
                cmd = cmd.replace('test -b ', 'test -f ').replace('export PATH=', 'export PATH='+str(root/'bin')+':')
                return subprocess.run(['sh','-c',cmd], capture_output=True).returncode
            self.assertEqual(check(), 0)
            (root/'proc/self/mountinfo').write_text('1 2 259:69 / /boot/efi rw 0\n')
            self.assertNotEqual(check(), 0)
            (root/'proc/self/mountinfo').write_text('')
            (disk/'device/cid').write_text('b'*32)
            self.assertNotEqual(check(), 0)
