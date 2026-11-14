"""Isolated QEMU proof of invalid-generation fallback into Linux and rescue.

This is a fixture, not an installer. Default mode probes fallback into the v1
payload. Confirmation mode uses distinct generation initramfs overlays and the
marker-gated native helper. No physical device is used.
"""
import argparse
import gzip
import json
import re
from collections import Counter
from pathlib import Path
import shutil
import socket
import subprocess
import time
import uuid
from .adapters.grub import grubenv
from .adapters.grub_ab import dispatcher, selector, trial_budget, generation_prelude
from .host import efi_firmware, grub_checker
from .model import load
from .native import recovery_config, append_overlay, native_grub
from .cpio import newc_members


def qualify(package, key, public_key, output, scenarios=None, *, confirmation=False, fail_bootstrap=False):
    metadata = load(package / 'installation.json')
    if not metadata.get('emulated') or metadata.get('profile') != 'base':
        raise ValueError('Linux A/B probe requires an isolated emulated base package')
    if fail_bootstrap and not confirmation:
        raise ValueError('Bootstrap fault requires generation confirmation mode')
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    active, pending = 'a' * 32, 'b' * 32
    candidate_revision = 'locals/ab-new-revision' if confirmation else metadata['revision']
    seed = output / 'seed'
    shutil.copytree(package / 'system', seed)
    boot = seed / 'boot/pantavisor'
    (boot / 'ab-selector.env').write_bytes(selector(active, metadata['revision']))
    (boot / 'ab-trial.env').write_bytes(trial_budget(pending))
    (boot / 'ab-selected.env').write_bytes(grubenv({}))
    (boot / 'ab-control.env').write_bytes(grubenv({'ab_recovery': '0'}))
    if confirmation:
        # Materialize a distinct revision in the offline fixture. Previous probes
        # reused one revision and could not detect stale grubenv after promotion.
        extracted = output / 'revision-copy'
        extracted.mkdir()
        subprocess.run(['debugfs', '-R', 'rdump /trails/' + metadata['revision'] + ' ' + str(extracted),
                        str(boot / 'pvstore.ext4')], check=True)
        old_trail = extracted / metadata['revision'].split('/')[-1]
        state = load(package.parent / 'state/state.json')
        links = Counter()
        commands = ['mkdir /trails/' + candidate_revision]
        for path in sorted(old_trail.rglob('*')):
            name = path.relative_to(old_trail).as_posix()
            destination = '/trails/' + candidate_revision + '/' + name
            if path.is_dir():
                commands.append('mkdir ' + destination)
            elif isinstance(state.get(name), str):
                checksum = state[name]
                commands.append('ln /objects/' + checksum + ' ' + destination)
                links[checksum] += 1
            else:
                commands.append('write ' + json.dumps(str(path)) + ' ' + destination)
        # debugfs ln adds the directory entry but does not update link counts.
        for checksum, added in links.items():
            stat = subprocess.check_output(['debugfs', '-R', 'stat /objects/' + checksum,
                                            str(boot / 'pvstore.ext4')], text=True)
            count = int(re.search(r'Links:\s+(\d+)', stat)[1])
            commands.append(f'set_inode_field /objects/{checksum} links_count {count + added}')
        batch = output / 'materialize-revision.debugfs'
        batch.write_text('\n'.join(commands) + '\n')
        subprocess.run(['debugfs', '-w', '-f', str(batch), str(boot / 'pvstore.ext4')], check=True)
        original = (boot / 'initramfs').read_bytes()
        members = {name: data for name, _, data in newc_members(gzip.decompress(original))}
        runtime = members['usr/sbin/ventuno-runtime'].decode()
        anchor = 'image="$directory/pvstore.ext4"'
        if runtime.count(anchor) != 1:
            raise ValueError('Unexpected runtime layout in confirmation fixture')
        runtime = runtime.replace(anchor, 'cp /etc/ab-generation /ventuno-trial/control/ab-generation\n' + anchor)
        for generation in (active, pending):
            directory = boot / 'generations' / generation
            directory.mkdir(parents=True)
            shutil.copyfile(boot / 'kernel', directory / 'kernel')
            (directory / 'initramfs').write_bytes(append_overlay(original, {
                'etc/ventuno-generations-v2': (0o644, b'experimental-confirmation-fixture\n'),
                'etc/ab-generation': (0o644, (generation + '\n').encode()),
                'usr/sbin/ventuno-runtime': (0o755, runtime.encode()),
            }))
    disk = output / 'system.ext4'
    with disk.open('xb') as stream:
        stream.truncate(2 * 1024**3)
    subprocess.run(['mkfs.ext4', '-q', '-F', '-U', metadata['systemUUID'],
                    '-E', 'lazy_itable_init=0,lazy_journal_init=0', '-d', str(seed), str(disk)], check=True)
    for field in ('uid', 'gid'):
        subprocess.run(['debugfs', '-w', '-R', 'set_inode_field /boot/pantavisor/ab-selector.env ' + field + ' 0', str(disk)], check=True)
    esp = output / 'esp'
    (esp / 'EFI/BOOT').mkdir(parents=True)
    (esp / 'EFI/ABPROBE.ID').write_text(metadata['installId'] + '\n')
    for generation in (active, pending):
        (esp / 'EFI/generations' / generation).mkdir(parents=True)
    shutil.copyfile(package / 'esp/EFI/ventuno/bootaa64.efi', esp / 'EFI/generations' / active / 'bootaa64.efi')
    (esp / 'EFI/generations' / pending / 'bootaa64.efi').write_bytes(b'intentionally invalid candidate EFI')
    cfg = output / 'dispatcher.cfg'
    cfg.write_text(dispatcher(metadata['systemUUID'], metadata['installId'], emulated=True, verify_payloads=False))
    recovery = output / 'recovery.cfg'
    recovery.write_text('set timeout=0\nset default=0\n' + recovery_config())
    subprocess.run([grub_checker(), str(cfg)], check=True)
    maker = shutil.which('grub-mkstandalone') or shutil.which('grub2-mkstandalone')
    if not maker:
        raise ValueError('GRUB standalone builder is required')
    modules = package.parent / 'ab-modules-path'
    # integration prepares a private package; the caller supplies the pinned modules.
    module_directory = Path(modules.read_text().strip())
    if confirmation:
        for generation in (active, pending):
            child = output / ('generation-' + generation + '.cfg')
            text = native_grub(metadata['systemUUID'], metadata['installId'], emulated=True)
            text = text.replace('linux /boot/pantavisor/kernel', 'linux /boot/pantavisor/generations/' + generation + '/kernel')
            text = text.replace('initrd /boot/pantavisor/initramfs', 'initrd /boot/pantavisor/generations/' + generation + '/initramfs')
            text = text.replace('ventuno_install=' + metadata['installId'], 'ventuno_install=' + metadata['installId'] + ' ventuno_generation=' + generation)
            text = text.replace('    echo "PANTAVISOR_SELECTED=$ventuno_selected"',
                                '    if [ "$ab_trial" = 1 ]; then set ventuno_selected="$ab_revision"; fi\n'
                                '    echo "PANTAVISOR_SELECTED=$ventuno_selected"')
            if fail_bootstrap and generation == pending:
                text = text.replace('ventuno_generation=' + generation, 'ventuno_generation=' + generation + ' ventuno_pid1_test_stall=1')
            text = generation_prelude(metadata['systemUUID'], generation) + text
            child.write_text(text)
            subprocess.run([grub_checker(), str(child)], check=True)
            subprocess.run([maker, '-O', 'arm64-efi', '-d', str(module_directory), '--locales=', '--fonts=', '--themes=',
                            '-o', str(esp / 'EFI/generations' / generation / 'bootaa64.efi'), 'boot/grub/grub.cfg=' + str(child),
                            'recovery/kernel=' + str(package / 'recovery/kernel'),
                            'recovery/initramfs=' + str(package / 'recovery/initramfs')], check=True)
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
        if confirmation:
            wait(process, 'cat /run/platform/ab-generation', active)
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
    incoming.write_bytes(selector(active, metadata['revision'], pending, candidate_revision))
    for command in ['rm /boot/pantavisor/ab-selector.env',
                    'write ' + json.dumps(str(incoming)) + ' /boot/pantavisor/ab-selector.env']:
        subprocess.run(['debugfs', '-w', '-R', command, str(disk)], check=True)
    for field in ('uid', 'gid'):
        subprocess.run(['debugfs', '-w', '-R', 'set_inode_field /boot/pantavisor/ab-selector.env ' + field + ' 0', str(disk)], check=True)
    actual = subprocess.check_output(['debugfs', '-R', 'cat /boot/pantavisor/ab-selector.env', str(disk)], stderr=subprocess.DEVNULL)
    if actual != incoming.read_bytes():
        raise RuntimeError('Pending selector was not staged exactly')
    transition = ('failed-bootstrap-fallback' if fail_bootstrap else 'healthy-candidate-linux') if confirmation else 'invalid-efi-fallback-linux'
    process, log = launch(transition)
    try:
        wait(process, 'cat /trial-status/health.status', 'ready=1', seconds=900 if fail_bootstrap else 240)
        wait(process, stable, 'BOOT_STABLE')
        if confirmation:
            wait(process, 'cat /run/platform/ab-generation', active if fail_bootstrap else pending)
            wait(process, 'cat /pantavisor/device-meta/pantavisor.revision', metadata['revision'] if fail_bootstrap else candidate_revision)
        wait(process, 'cat /data/state/ab-persistence', marker)
        second = request('cat /proc/sys/kernel/random/boot_id').stdout.strip()
        if first == second:
            raise RuntimeError('Fallback did not execute a new Linux boot')
    finally:
        interrupt(process, log)
    text = (output / (transition + '.log')).read_text(errors='replace')
    if confirmation:
        confirmed = active if fail_bootstrap else pending
        confirmation_marker = 'AB_ROLLBACK_CONFIRMED=' if fail_bootstrap else 'AB_CONFIRMED='
        if confirmation_marker + confirmed not in text:
            raise RuntimeError('Native guardian did not confirm the healthy generation')
        process, log = launch('confirmed-candidate-reboot')
        try:
            wait(process, 'cat /trial-status/health.status', 'ready=1')
            wait(process, 'cat /run/platform/ab-generation', confirmed)
            wait(process, 'cat /pantavisor/device-meta/pantavisor.revision', metadata['revision'] if fail_bootstrap else candidate_revision)
            wait(process, 'cat /data/state/ab-persistence', marker)
            wait(process, stable, 'BOOT_STABLE')
        finally:
            interrupt(process, log)
        actual = subprocess.check_output(['debugfs', '-R', 'cat /boot/pantavisor/ab-selector.env', str(disk)], stderr=subprocess.DEVNULL)
        expected = (selector(active, metadata['revision']) if fail_bootstrap else
                    selector(pending, candidate_revision, previous=active, previous_revision=metadata['revision']))
        if actual != expected:
            raise RuntimeError('Native confirmation did not retain the exact previous generation')
        result = {'healthyGenerationConfirmed': not fail_bootstrap, 'confirmedGenerationRebooted': True,
                  'coreDataPreserved': True, 'previousGenerationRetained': True,
                  'generationSpecificInitramfsObserved': True, 'physicalMigration': False,
                  'failedBootstrapRolledBack': fail_bootstrap, 'distinctCandidateRevision': candidate_revision}
        (output / 'results.json').write_text(json.dumps(result, indent=2) + '\n')
        print(json.dumps(result), flush=True)
        return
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
    parser.add_argument('--confirmation', action='store_true', help='Require the experimental native confirmation helper in the BSP')
    parser.add_argument('--fail-bootstrap', action='store_true', help='Inject a stalled candidate initramfs in the isolated VM')
    args = parser.parse_args()

    def run(package, key, public_key, output, scenarios=None):
        (package.parent / 'ab-modules-path').write_text(str(args.modules.resolve()) + '\n')
        qualify(package, key, public_key, output, scenarios, confirmation=args.confirmation, fail_bootstrap=args.fail_bootstrap)

    integration(args.bundle, args.modules, args.output, qualifier=run)
