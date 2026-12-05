"""Disposable ARM64/UEFI base → k0s acceptance run. Never opens a board device."""
import argparse
import json
from pathlib import Path
import socket
import socketserver
import subprocess
import threading
import time
import uuid

from . import cluster_test
from .components import assemble, verify_bundle
from .environment import qualification_environment
from .factory import MIB, gpt_media, partition_images
from .generation_update import deliver
from .host import efi_firmware
from .integration import NTPHandler, qualification_override
from .model import canonical, load
from .native import prepare
from .postinstall import add_k0s
from .render import render


def probe(base, k0s, modules, output):
    env = qualification_environment()
    output = output.resolve()
    output.mkdir(parents=True, mode=0o700, exist_ok=False)
    with socketserver.ThreadingUDPServer(('127.0.0.1', 0), NTPHandler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            _probe(base, k0s, modules, output, server.server_address[1], env)
        finally:
            server.shutdown()


def _probe(base, k0s, modules, out, ntp_port, env):
    for path, profile in ((base, 'base'), (k0s, 'k0s')):
        bundle = verify_bundle(path)
        override = out / (profile + '.json')
        override.write_bytes(canonical(qualification_override(bundle, '10.0.2.2:' + str(ntp_port))))
        components = path / 'components'
        assemble(components/'bsp', components/'core', components/'k0s' if profile == 'k0s' else None,
                 out/('platform-' + profile), bundle['version'], profile, overrides=[override])
    key = out/'client'
    subprocess.run(['ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-f', str(key)], check=True)
    device = {'schema': 1, 'rootUUID': str(uuid.uuid4()), 'memoryKiB': 8*1024**2,
              'ethernetMAC': '02:00:00:00:00:01', 'authorizedKeys': [key.with_suffix('.pub').read_text().strip()]}
    (out/'device.json').write_bytes(canonical(device))
    state, installation, images = out/'state', out/'installation', out/'images'
    render(out/'platform-base', out/'device.json', state)
    prepare(state, device['rootUUID'], modules, installation, emulated=True, size_mib=1024, esp_uuid='C0DE-1205')
    partition_images(installation, images, 2048)
    # OVMF sees a GPT ESP, not vvfat. Both filesystems are freshly created;
    # the system support disk has no Ubuntu userspace or GRUB config.
    esp = out/'gpt.img'
    gpt_media(images/'esp.img', esp)
    meta = load(installation/'installation.json')
    # Disk prepared offline; attach only on *second* boot. The initial board
    # and initial Core must work with just ESP + eMMC.
    storage_uuid = str(uuid.uuid4())
    device['appStorage'] = {'uuid': storage_uuid, 'partuuid': str(uuid.uuid4()), 'serial': 'qemu-qualification'}
    (out/'device-k0s.json').write_bytes(canonical(device))
    update = out/'add'
    revision = 'locals/factory-add-k0s'
    add_k0s(state, out/'platform-k0s', out/'device-k0s.json', installation, meta['generation'], revision, modules, update)
    candidate = load(update/'update/manifest.json')
    appdisk = out/'application.ext4'
    with appdisk.open('xb') as f: f.truncate(12*1024**3)
    seed = out/'nvme-seed'
    for n in ('data', 'workloads', 'access', 'log'): (seed/'perm/k0s'/n).mkdir(parents=True, mode=0o700)
    (seed/'.ventuno-app-storage').write_text('ventuno-appdata-v1 ' + storage_uuid + '\n')
    subprocess.run(['mkfs.ext4', '-qF', '-U', storage_uuid, '-d', str(seed), str(appdisk)], check=True)
    known = out/'known_hosts'
    known.write_text('factory-test ' + load(state/'device-state.json')['sshHostPublicKey'] + '\n')
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0)); port = sock.getsockname()[1]
    ssh = ['ssh', '-F', '/dev/null', '-i', str(key), '-p', str(port), '-o', 'HostKeyAlias=factory-test',
           '-o', 'StrictHostKeyChecking=yes', '-o', 'IdentitiesOnly=yes', '-o', 'BatchMode=yes',
           '-o', 'ConnectTimeout=3', '-o', 'UserKnownHostsFile='+str(known), 'root@127.0.0.1']
    common = ['qemu-system-aarch64', '-machine', 'virt,gic-version=3', '-cpu', 'cortex-a57', '-smp', '4',
              '-m', '8192', '-display', 'none', '-serial', 'stdio', '-monitor', 'none', '-bios', efi_firmware(),
              '-drive', f'file={images}/system.img,format=raw,if=virtio', '-drive', f'file={esp},format=raw,if=virtio',
              '-netdev', f'user,id=n,hostfwd=tcp:127.0.0.1:{port}-:2222',
              '-device', 'virtio-net-pci,netdev=n,romfile=,mac='+device['ethernetMAC']]

    def request(command, data=None, timeout=30):
        return subprocess.run(ssh+[command], input=data, capture_output=True, timeout=timeout)

    def text(command, timeout=30):
        p = request(command, timeout=timeout)
        return subprocess.CompletedProcess(p.args, p.returncode, p.stdout.decode(), p.stderr.decode())

    def wait(process, command, expected, seconds=900):
        end = time.monotonic() + seconds
        while time.monotonic() < end and process.poll() is None:
            try:
                p = text(command)
                if not p.returncode and expected in p.stdout: return p.stdout
            except subprocess.TimeoutExpired: pass
            time.sleep(2)
        raise RuntimeError('Factory qualification deadline: '+command)

    def stable(process, generation):
        wait(process, 'cat /proc/cmdline', 'ventuno_generation='+generation)
        wait(process, 'cat /trial-status/health.status', 'applications_ready=1')
        wait(process, '''awk -F= '/^elapsed=/ {if ($2 >= 145) print "STABLE"}' /trial-status/guard.status''', 'STABLE')
        wait(process, 'cat /boot-state/boot-budget', 'ventuno_boots=0')

    def reboot():
        try: request('pvcontrol cmd reboot', timeout=15)
        except subprocess.TimeoutExpired: pass

    marker = uuid.uuid4().hex
    for phase in ('base', 'cluster'):
        opts = ['-no-reboot'] if phase == 'base' else ['-drive', f'file={appdisk},format=raw,if=virtio']
        with (out/(phase+'.log')).open('wb') as log:
            proc = subprocess.Popen(common+opts, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
            try:
                if phase == 'base':
                    stable(proc, meta['generation'])
                    containers = json.loads(text('pvcontrol containers ls').stdout)
                    if {p['name'] for p in containers} != {'core'}: raise RuntimeError('Not Core-only')
                    p = text('echo '+marker+' > /data/state/factory-core; sync')
                    p.check_returncode()
                    deliver(update/'update', request)
                    reboot()
                    proc.wait(timeout=120)
                else:
                    stable(proc, candidate['generation'])
                    wait(proc, 'cat /data/state/factory-core', marker)
                    cluster_test.native_ready(text, proc)
                    fixture = cluster_test.start(text, wait, proc)
                    uid = json.loads(text(cluster_test.KUBECTL+'get node -o json').stdout)['items'][0]['metadata']['uid']
                    before = text('cat /proc/sys/kernel/random/boot_id').stdout.strip()
                    reboot()
                    wait(proc, f'test "$(cat /proc/sys/kernel/random/boot_id)" != {before} && echo rebooted', 'rebooted')
                    stable(proc, candidate['generation'])
                    wait(proc, 'cat /pantavisor/device-meta/pantavisor.revision', revision)
                    cluster_test.native_ready(text, proc)
                    cluster_test.check(text, wait, proc, fixture, persisted=True)
                    after = json.loads(text(cluster_test.KUBECTL+'get node -o json').stdout)['items'][0]['metadata']['uid']
                    if uid != after: raise RuntimeError('Node UID changed')
                    wait(proc, 'cat /data/state/factory-core', marker)
                    cluster_test.cleanup(text, fixture)
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    try: proc.wait(timeout=15)
                    except subprocess.TimeoutExpired: proc.kill(); proc.wait()
    (out/'results.json').write_bytes(canonical({'factoryBaseBootWithoutNVMe': True, 'k0sAddedWithoutFlash': True,
        'coreToken': True, 'hostKeyPinnedAcrossTransition': True, 'pvcAndNetworkAfterReboot': True,
        'physicalFlash': False, 'nodeUID': uid, **env}))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ('base', 'k0s', 'modules', 'output'): parser.add_argument('--'+key, type=Path, required=True)
    args = parser.parse_args()
    probe(args.base, args.k0s, args.modules, args.output)
