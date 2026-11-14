"""Exercise the experimental generation dispatcher with real GRUB/EFI in QEMU.

The payloads are EFI markers, not Linux. This proves boot routing and persisted
budgets only, never live migration, Linux readiness or physical FAT durability.
"""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import time
import uuid
from .adapters.grub import grubenv
from .adapters.grub_ab import dispatcher, selector, trial_budget
from .host import efi_firmware, grub_checker


def probe(modules, output):
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=False)
    modules = Path(modules).resolve()
    maker = shutil.which('grub-mkstandalone') or shutil.which('grub2-mkstandalone')
    if not maker:
        raise ValueError('GRUB standalone builder is required')
    system_uuid, identity = str(uuid.uuid4()), uuid.uuid4().hex
    active, pending = 'a' * 32, 'b' * 32
    esp = output / 'esp-template'
    (esp / 'EFI/BOOT').mkdir(parents=True)
    (esp / 'EFI/ABPROBE.ID').write_text(identity + '\n')

    def build(config, destination, extras=()):
        source = destination.with_suffix('.cfg')
        source.write_text(config)
        subprocess.run([grub_checker(), str(source)], check=True)
        subprocess.run([maker, '-O', 'arm64-efi', '-d', str(modules), '--locales=', '--fonts=', '--themes=',
                        '-o', str(destination), 'boot/grub/grub.cfg=' + str(source), *extras], check=True)

    recovery = output / 'recovery.cfg'
    recovery.write_text('echo AB_RECOVERY_PAYLOAD\nsleep 1\nhalt\n')
    build(dispatcher(system_uuid, identity, emulated=True, verify_payloads=False), esp / 'EFI/BOOT/BOOTAA64.EFI',
          ['boot/grub/recovery.cfg=' + str(recovery)])
    for name in (active, pending):
        destination = esp / 'EFI/generations' / name / 'bootaa64.efi'
        destination.parent.mkdir(parents=True)
        build('echo AB_PAYLOAD_' + name + '\nsleep 1\nhalt\n', destination)
    cases = [('unconfirmed', [pending, pending, active, 'recovery']),
             ('invalid-candidate-efi', [active, 'recovery']),
             ('invalid-trial-budget', ['recovery']),
             ('missing-confirmed-efi', ['recovery']),
             ('operator-recovery', ['recovery'])]
    results = {}
    for name, expected in cases:
        directory = output / name
        seed = directory / 'seed/boot/pantavisor'
        seed.mkdir(parents=True)
        (seed / 'ab-selector.env').write_bytes(selector(active, 'locals/confirmed', pending, 'locals/candidate'))
        (seed / 'ab-trial.env').write_bytes(b'broken' if name == 'invalid-trial-budget' else trial_budget(pending))
        (seed / 'ab-selected.env').write_bytes(grubenv({}))
        (seed / 'ab-control.env').write_bytes(grubenv({'ab_recovery': '1' if name == 'operator-recovery' else '0'}))
        sentinel = b'persistent-data-must-survive-generation-selection\n'
        (seed / 'pvstore.ext4').write_bytes(sentinel)
        case_esp = directory / 'esp'
        shutil.copytree(esp, case_esp)
        if name == 'invalid-candidate-efi':
            (case_esp / 'EFI/generations' / pending / 'bootaa64.efi').write_bytes(b'not an EFI executable')
        if name == 'missing-confirmed-efi':
            (case_esp / 'EFI/generations' / active / 'bootaa64.efi').unlink()
        disk = directory / 'system.ext4'
        with disk.open('xb') as stream:
            stream.truncate(64 * 1024**2)
        subprocess.run(['mkfs.ext4', '-q', '-F', '-U', system_uuid, '-E', 'lazy_itable_init=0,lazy_journal_init=0',
                        '-d', str(directory / 'seed'), str(disk)], check=True)
        observed = []
        for number, target in enumerate(expected):
            console = directory / f'boot-{number}.log'
            command = ['qemu-system-aarch64', '-machine', 'virt,gic-version=3', '-cpu', 'cortex-a57',
                       '-m', '512', '-smp', '1', '-display', 'none', '-serial', 'stdio', '-monitor', 'none',
                       '-bios', efi_firmware(), '-net', 'none',
                       '-drive', f'file={disk},format=raw,if=virtio',
                       '-drive', f'file=fat:ro:{case_esp},format=raw,if=virtio,readonly=on']
            marker = 'AB_RECOVERY_PAYLOAD' if target == 'recovery' else 'AB_PAYLOAD_' + target
            with console.open('wb') as log:
                process = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
                try:
                    deadline = time.monotonic() + 90
                    while time.monotonic() < deadline:
                        text = console.read_text(errors='replace')
                        if marker in text:
                            observed.append(target)
                            break
                        if process.poll() is not None:
                            raise RuntimeError(f'{name}: QEMU exited before {marker}; see {console}')
                        time.sleep(0.1)
                    else:
                        raise RuntimeError(f'{name}: expected {marker}; see {console}')
                finally:
                    process.terminate()
                    try:
                        process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        process.kill(); process.wait()
        retained = subprocess.check_output(['debugfs', '-R', 'cat /boot/pantavisor/pvstore.ext4', str(disk)], stderr=subprocess.DEVNULL)
        if retained != sentinel:
            raise RuntimeError('Generation selection changed persistent data')
        results[name] = {'boots': observed, 'dataRetained': True}
    (output / 'results.json').write_text(json.dumps(results, indent=2) + '\n')
    return results


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--modules', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(probe(args.modules, args.output), indent=2))
