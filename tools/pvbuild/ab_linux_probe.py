"""Isolated QEMU proof of invalid-generation fallback into Linux and rescue.

This is a boot-routing fixture, not an installer or a health-confirming updater.
The active EFI boots the existing v1 Linux payload. No physical device is used.
"""
import argparse
import json
from pathlib import Path
import shutil
import socket
import subprocess
import time
import uuid
from .adapters.grub import grubenv
from .adapters.grub_ab import dispatcher, selector, trial_budget
from .host import efi_firmware, grub_checker
from .model import load
from .native import recovery_config


def qualify(package, key, public_key, output, scenarios=None):
    metadata = load(package / 'installation.json')
    if not metadata.get('emulated') or metadata.get('profile') != 'base':
        raise ValueError('Linux A/B probe requires an isolated emulated base package')
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    active, pending = 'a' * 32, 'b' * 32
    seed = output / 'seed'
    shutil.copytree(package / 'system', seed)
    boot = seed / 'boot/pantavisor'
    (boot / 'ab-selector.env').write_bytes(selector(active, metadata['revision']))
    (boot / 'ab-trial.env').write_bytes(trial_budget(pending))
    (boot / 'ab-selected.env').write_bytes(grubenv({}))
    disk = output / 'system.ext4'
    with disk.open('xb') as stream:
        stream.truncate(2 * 1024**3)
    subprocess.run(['mkfs.ext4', '-q', '-F', '-U', metadata['systemUUID'],
                    '-E', 'lazy_itable_init=0,lazy_journal_init=0', '-d', str(seed), str(disk)], check=True)
    esp = output / 'esp'
    (esp / 'EFI/BOOT').mkdir(parents=True)
    (esp / 'EFI/ABPROBE.ID').write_text(metadata['installId'] + '\n')
    for generation in (active, pending):
        (esp / 'EFI/generations' / generation).mkdir(parents=True)
    shutil.copyfile(package / 'esp/EFI/ventuno/bootaa64.efi', esp / 'EFI/generations' / active / 'bootaa64.efi')
    (esp / 'EFI/generations' / pending / 'bootaa64.efi').write_bytes(b'intentionally invalid candidate EFI')
    cfg = output / 'dispatcher.cfg'
    cfg.write_text(dispatcher(metadata['systemUUID'], metadata['installId'], emulated=True))
    recovery = output / 'recovery.cfg'
    recovery.write_text('set timeout=0\nset default=0\n' + recovery_config())
    subprocess.run([grub_checker(), str(cfg)], check=True)
    maker = shutil.which('grub-mkstandalone') or shutil.which('grub2-mkstandalone')
    if not maker:
        raise ValueError('GRUB standalone builder is required')
    modules = package.parent / 'ab-modules-path'
    # integration prepares a private package; the caller supplies the pinned modules.
    module_directory = Path(modules.read_text().strip())
    subprocess.run([maker, '-O', 'arm64-efi', '-d', str(module_directory), '--locales=', '--fonts=', '--themes=',
                    '-o', str(esp / 'EFI/BOOT/BOOTAA64.EFI'), 'boot/grub/grub.cfg=' + str(cfg),
                    'boot/grub/recovery.cfg=' + str(recovery),
                    'recovery/kernel=' + str(package / 'recovery/kernel'),
                    'recovery/initramfs=' + str(package / 'recovery/initramfs')], check=True)
    known = output / 'known_hosts'; known.write_text('ab-linux-probe ' + public_key + '\n')
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0)); port = sock.getsockname()[1]
    ssh = ['ssh', '-F', '/dev/null', '-i', str(key), '-p', str(port), '-o', 'BatchMode=yes',
           '-o', 'IdentitiesOnly=yes', '-o', 'ConnectTimeout=3', '-o', 'StrictHostKeyChecking=yes',
           '-o', 'HostKeyAlias=ab-linux-probe', '-o', 'UserKnownHostsFile=' + str(known), 'root@127.0.0.1']

    def request(command):
        return subprocess.run(ssh + [command], capture_output=True, text=True, timeout=15)

    def wait(process, command, expected, seconds=240):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError('QEMU exited before Linux A/B readiness')
            try:
                result = request(command)
                if result.returncode == 0 and expected in result.stdout:
                    return result.stdout
            except subprocess.TimeoutExpired:
                pass
            time.sleep(2)
        raise RuntimeError('Linux A/B probe timed out waiting for ' + expected)

    def launch(name):
        log = (output / (name + '.log')).open('wb')
        command = ['qemu-system-aarch64', '-machine', 'virt,gic-version=3', '-cpu', 'cortex-a57',
                   '-m', '2048', '-smp', '2', '-display', 'none', '-serial', 'stdio', '-monitor', 'none',
                   '-bios', efi_firmware(), '-drive', f'file={disk},format=raw,if=virtio',
                   '-drive', f'file=fat:ro:{esp},format=raw,if=virtio,readonly=on',
                   '-netdev', f'user,id=net0,hostfwd=tcp:127.0.0.1:{port}-:2222',
                   '-device', 'virtio-net-pci,netdev=net0,romfile=,mac=' + metadata['ethernetMAC']]
        return subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT), log

    def interrupt(process, log):
        process.kill(); process.wait(timeout=10); log.close()

    stable = "awk -F= '/^elapsed=/ {if ($2 >= 130) print \"BOOT_STABLE\"}' /trial-status/guard.status"
    marker = uuid.uuid4().hex
    process, log = launch('confirmed-linux')
    try:
        wait(process, 'cat /trial-status/health.status', 'ready=1')
        wait(process, stable, 'BOOT_STABLE')
        result = request('printf "%s\\n" ' + marker + ' > /data/state/ab-persistence; sync')
        if result.returncode:
            raise RuntimeError('Cannot seed persistent Core data')
        first = request('cat /proc/sys/kernel/random/boot_id').stdout.strip()
    finally:
        interrupt(process, log)
    # The activation below occurs on an offline disposable image. It is not the
    # atomic publisher implementation; that boundary is covered by separate tests.
    checked = subprocess.run(['e2fsck', '-p', '-f', str(disk)])
    if checked.returncode not in (0, 1):
        raise RuntimeError('Fixture filesystem did not recover cleanly')
    incoming = output / 'pending-selector.env'
    incoming.write_bytes(selector(active, metadata['revision'], pending, metadata['revision']))
    for command in ['rm /boot/pantavisor/ab-selector.env',
                    'write ' + json.dumps(str(incoming)) + ' /boot/pantavisor/ab-selector.env']:
        subprocess.run(['debugfs', '-w', '-R', command, str(disk)], check=True)
    actual = subprocess.check_output(['debugfs', '-R', 'cat /boot/pantavisor/ab-selector.env', str(disk)], stderr=subprocess.DEVNULL)
    if actual != incoming.read_bytes():
        raise RuntimeError('Pending selector was not staged exactly')
    process, log = launch('invalid-efi-fallback-linux')
    try:
        wait(process, 'cat /trial-status/health.status', 'ready=1')
        wait(process, stable, 'BOOT_STABLE')
        wait(process, 'cat /data/state/ab-persistence', marker)
        second = request('cat /proc/sys/kernel/random/boot_id').stdout.strip()
        if first == second:
            raise RuntimeError('Fallback did not execute a new Linux boot')
    finally:
        interrupt(process, log)
    text = (output / 'invalid-efi-fallback-linux.log').read_text(errors='replace')
    if 'AB_SELECTED=' + pending not in text or 'AB_SELECTED=' + active not in text:
        raise RuntimeError('Candidate attempt and confirmed fallback were not both observed')
    process, log = launch('unconfirmed-fallback-rescue')
    try:
        mounts = wait(process, 'test -f /run/ventuno-recovery && echo RECOVERY; cat /proc/mounts', 'RECOVERY')
        if '/mnt/pv-system ' in mounts or '/storage ' in mounts:
            raise RuntimeError('Independent rescue mounted persistent storage')
    finally:
        interrupt(process, log)
    result = {'invalidEFIRejected': True, 'linuxFallback': True, 'coreDataPreserved': True,
              'bootChanged': True, 'independentRecovery': True, 'healthConfirmationImplemented': False}
    (output / 'results.json').write_text(json.dumps(result, indent=2) + '\n')
    print(json.dumps(result), flush=True)


if __name__ == '__main__':
    from .integration import integration
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bundle', type=Path, required=True)
    parser.add_argument('--modules', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()

    def run(package, key, public_key, output, scenarios=None):
        (package.parent / 'ab-modules-path').write_text(str(args.modules.resolve()) + '\n')
        qualify(package, key, public_key, output, scenarios)

    integration(args.bundle, args.modules, args.output, qualifier=run)
