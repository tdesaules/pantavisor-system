"""Exercise live generation staging and automatic rollback in an isolated VM."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import time
from .generation_update import prepare, deliver
from .host import efi_firmware
from .model import canonical, digest, load
from .native import append_overlay
from . import cluster_test


def qualify(package, key, public_key, output, scenarios=None, *, modules):
    metadata = load(package / 'installation.json')
    if not metadata['emulated'] or metadata['bootContract'] != 'emmc-generations-v2':
        raise ValueError('OTA probe requires an isolated v2 package')
    cluster = metadata.get('profile') == 'k0s'
    fixture = None
    node_uid = None
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    esp = output / 'esp'
    shutil.copytree(package / 'esp', esp)
    (esp / 'EFI/BOOT').mkdir()
    shutil.copyfile(esp / 'EFI/ventuno/bootaa64.efi', esp / 'EFI/BOOT/BOOTAA64.EFI')
    disk = output / 'system.ext4'
    with disk.open('xb') as stream: stream.truncate(2 * 1024**3)
    subprocess.run(['mkfs.ext4', '-q', '-F', '-U', metadata['systemUUID'],
                    '-E', 'lazy_itable_init=0,lazy_journal_init=0', '-d', str(package / 'system'), str(disk)], check=True)
    for field in ('uid', 'gid'):
        subprocess.run(['debugfs', '-w', '-R', 'set_inode_field /boot/pantavisor/ab-selector.env ' + field + ' 0', str(disk)], check=True)
    known = output / 'known_hosts'
    known.write_text('ota-probe ' + public_key + '\n')
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0)); port = sock.getsockname()[1]
    ssh = ['ssh', '-F', '/dev/null', '-i', str(key), '-p', str(port), '-o', 'BatchMode=yes',
           '-o', 'IdentitiesOnly=yes', '-o', 'StrictHostKeyChecking=yes', '-o', 'HostKeyAlias=ota-probe',
           '-o', 'ConnectTimeout=3', '-o', 'UserKnownHostsFile=' + str(known), 'root@127.0.0.1']

    def request(command, data=None, timeout=30):
        return subprocess.run(ssh + [command], input=data, capture_output=True, timeout=timeout)

    def text_request(command, timeout=30):
        r = request(command, timeout=timeout)
        return subprocess.CompletedProcess(r.args, r.returncode, r.stdout.decode(), r.stderr.decode())

    def cluster_wait(process, command, expected, seconds=900):
        return wait(command, expected, seconds)

    def wait(command, expected, seconds=400):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if process.poll() is not None: raise RuntimeError('QEMU exited during OTA probe')
            try:
                r = request(command)
                if r.returncode == 0 and expected in r.stdout.decode(): return r.stdout.decode()
            except subprocess.TimeoutExpired: pass
            time.sleep(2)
        raise RuntimeError('OTA deadline: ' + command)

    def healthy(generation, revision, seconds=400):
        if cluster: seconds = max(seconds, 900)
        wait('cat /proc/cmdline', 'ventuno_generation=' + generation, seconds)
        wait('cat /pantavisor/device-meta/pantavisor.revision', revision, seconds)
        wait('cat /trial-status/health.status', 'applications_ready=1', seconds)
        wait("awk -F= '/^elapsed=/ {if ($2 >= 145) print \"STABLE\"}' /trial-status/guard.status", 'STABLE', seconds)
        wait('cat /boot-state/boot-budget', 'ventuno_boots=0', seconds)
        if fixture:
            cluster_test.check(text_request, cluster_wait, process, fixture, persisted=True)
            node = json.loads(request(cluster_test.KUBECTL + 'get node -o json').stdout)['items'][0]
            if node['metadata']['uid'] != node_uid: raise RuntimeError('Kubernetes node identity changed')

    def reboot():
        try: request('pvcontrol cmd reboot', timeout=15)
        except subprocess.TimeoutExpired: pass

    def changed_state(source, target, revision, marker):
        shutil.copytree(source, target)
        state = load(target / 'state.json')
        image = target / 'objects' / state['bsp/pantavisor']
        data = append_overlay(image.read_bytes(), {'etc/ota-qualification': (0o644, marker.encode())})
        checksum = hashlib.sha256(data).hexdigest()
        (target / 'objects' / checksum).write_bytes(data)
        state['bsp/pantavisor'] = checksum
        (target / 'state.json').write_bytes(canonical(state))
        device = load(target / 'device-state.json')
        device.update(revision=revision, stateSha256=digest(target / 'state.json'))
        (target / 'device-state.json').write_bytes(canonical(device))

    log_path = output / 'console.log'
    command = ['qemu-system-aarch64', '-machine', 'virt,gic-version=3', '-cpu', 'cortex-a57', '-m', str(metadata.get('memoryMiB', 3072)),
               '-smp', '4' if cluster else '2', '-display', 'none', '-serial', 'stdio', '-monitor', 'none', '-bios', efi_firmware(),
               '-drive', f'file={disk},format=raw,if=virtio',
               '-drive', f'file=fat:rw:{esp},format=raw,if=virtio',
               '-netdev', f'user,id=net0,hostfwd=tcp:127.0.0.1:{port}-:2222',
               '-device', 'virtio-net-pci,netdev=net0,romfile=,mac=' + metadata['ethernetMAC']]
    if cluster:
        application = output / 'applications.ext4'
        with application.open('xb') as stream: stream.truncate(12 * 1024**3)
        seed = output / 'application-seed'
        for name in ('data', 'workloads', 'access', 'log'):
            (seed / 'perm/k0s' / name).mkdir(parents=True, mode=0o700)
        storage_uuid = metadata['appStorage']['uuid']
        (seed / '.ventuno-app-storage').write_text('ventuno-appdata-v1 ' + storage_uuid + '\n')
        subprocess.run(['mkfs.ext4', '-q', '-F', '-U', storage_uuid, '-E', 'lazy_itable_init=0,lazy_journal_init=0',
                        '-d', str(seed), str(application)], check=True)
        command += ['-drive', f'file={application},format=raw,if=virtio']
    with log_path.open('wb') as log:
        process = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT,
                                   env=os.environ | {'TMPDIR': str(output.resolve())})
        try:
            healthy(metadata['generation'], metadata['revision'])
            if cluster:
                fixture = cluster_test.start(text_request, cluster_wait, process)
                node_uid = json.loads(request(cluster_test.KUBECTL + 'get node -o json').stdout)['items'][0]['metadata']['uid']
            wait('test -d /run/platform/generation-update && echo UPDATER', 'UPDATER')
            r = request('echo retained-by-live-updater > /data/state/ota-token; sync')
            if r.returncode: raise RuntimeError('Cannot seed Core data')
            initial_boot = request('cat /proc/sys/kernel/random/boot_id').stdout
            state = package.parent / 'state'
            changed_state(state, output / 'healthy-state', 'locals/ota-healthy', 'healthy OTA\n')
            prepare(output / 'healthy-state', package, metadata['generation'], metadata['revision'], state / 'state.json',
                    modules, output / 'healthy-update', esp_uuid='FABE-1AFD')
            good = load(output / 'healthy-update/manifest.json')
            staged = deliver(output / 'healthy-update', request)
            if request('cat /proc/sys/kernel/random/boot_id').stdout != initial_boot:
                raise RuntimeError('Staging unexpectedly rebooted the host')
            reboot()
            healthy(good['generation'], good['revision'])
            wait('cat /data/state/ota-token', 'retained-by-live-updater')
            good_boot = request('cat /proc/sys/kernel/random/boot_id').stdout
            reboot()
            wait('test "$(cat /proc/sys/kernel/random/boot_id)" != ' + good_boot.decode().strip() + ' && echo NEW_BOOT', 'NEW_BOOT')
            healthy(good['generation'], good['revision'])
            changed_state(output / 'healthy-state', output / 'fault-state', 'locals/ota-fault', 'fault OTA\n')
            prepare(output / 'fault-state', package, good['generation'], good['revision'], output / 'healthy-state/state.json',
                    modules, output / 'fault-update', esp_uuid='FABE-1AFD', fault_bootstrap=True)
            bad = load(output / 'fault-update/manifest.json')
            deliver(output / 'fault-update', request)
            before_fault = request('cat /proc/sys/kernel/random/boot_id').stdout
            reboot()
            wait('test "$(cat /proc/sys/kernel/random/boot_id)" != ' + before_fault.decode().strip() + ' && echo NEW_BOOT', 'NEW_BOOT', 1000)
            healthy(good['generation'], good['revision'], 1000)
            wait('cat /data/state/ota-token', 'retained-by-live-updater')
            console = log_path.read_text(errors='replace')
            if 'AB_SELECTED=' + bad['generation'] not in console or 'PID1_BOOTSTRAP_STALLED' not in console:
                raise RuntimeError('Failed bootstrap was not observed')
            if 'AB_ROLLBACK_CONFIRMED=' + good['generation'] not in console:
                raise RuntimeError('Fallback was not confirmed')
            result = {'liveStaging': True, 'healthyGenerationConfirmed': True,
                      'confirmedRevisionRebooted': True, 'bootstrapFailureRolledBack': True,
                      'coreDataPreserved': True, 'physicalPowerCut': False, 'staged': staged}
            if fixture:
                cluster_test.cleanup(text_request, fixture)
                result.update(kubernetesNetworkAndPVC=True, nodeUID=node_uid, fixtureCleaned=True)
            (output / 'results.json').write_bytes(canonical(result))
            print(json.dumps(result), flush=True)
        finally:
            process.terminate()
            try: process.wait(timeout=10)
            except subprocess.TimeoutExpired: process.kill(); process.wait()


if __name__ == '__main__':
    from .integration import integration
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bundle', type=Path, required=True)
    parser.add_argument('--modules', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    def run(package, key, public_key, output, scenarios=None):
        qualify(package, key, public_key, output, modules=args.modules)
    integration(args.bundle, args.modules, args.output, qualifier=run)
