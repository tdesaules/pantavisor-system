"""Prepare an opt-in generation boot package; never write a board or block device."""
import shutil
import subprocess
import uuid
from pathlib import Path
from .adapters.grub import grubenv
from .adapters.grub_ab import dispatcher, generation_config, selector
from .host import grub_checker
from .model import canonical, digest, load


def prepare(state_directory, system_uuid, modules, output, *, emulated=False, size_mib=4096, esp_uuid=None):
    from .native import prepare as prepare_layout, recovery_config
    if not emulated and esp_uuid is None:
        raise ValueError('Generation boot requires the physical ESP UUID')
    modules, output = Path(modules), Path(output)
    for name in ('hashsum.mod', 'gcry_sha256.mod'):
        if not (modules / name).is_file():
            raise ValueError('Generation boot requires GRUB checksum modules')
    layout = prepare_layout(state_directory, system_uuid, modules, output, emulated=emulated,
                            size_mib=size_mib, esp_uuid=esp_uuid, _layout_only=True)
    metadata = load(layout)
    selected = uuid.uuid4().hex
    boot = output / 'system/boot/pantavisor'
    directory = boot / 'generations' / selected
    directory.mkdir(parents=True)
    for name in ('kernel', 'initramfs'):
        shutil.copyfile(boot / name, directory / name)
    (directory / 'payload.sha256').write_text(''.join(
        digest(directory / name) + '  /boot/pantavisor/generations/' + selected + '/' + name + '\n'
        for name in ('kernel', 'initramfs')))
    (boot / 'ab-selector.env').write_bytes(selector(selected, metadata['revision']))
    (boot / 'ab-trial.env').write_bytes(grubenv({}))
    (boot / 'ab-selected.env').write_bytes(grubenv({}))
    (boot / 'ab-control.env').write_bytes(grubenv({'ab_recovery': '0'}))
    maker = shutil.which('grub-mkstandalone') or shutil.which('grub2-mkstandalone')
    if not maker:
        raise ValueError('Install grub-mkstandalone')
    recovery = output / 'recovery/ab-recovery.cfg'
    recovery.write_text('set timeout=0\nset default=0\n' + recovery_config())

    def build(text, destination, name):
        config = output / 'recovery' / name
        config.write_text(text)
        subprocess.run([grub_checker(), str(config)], check=True)
        subprocess.run([maker, '-O', 'arm64-efi', '-d', str(modules), '--locales=', '--fonts=', '--themes=',
                        '-o', str(destination), 'boot/grub/grub.cfg=' + str(config),
                        'boot/grub/recovery.cfg=' + str(recovery),
                        'recovery/kernel=' + str(output / 'recovery/kernel'),
                        'recovery/initramfs=' + str(output / 'recovery/initramfs')], check=True)

    child = output / 'esp/EFI/generations' / selected / 'bootaa64.efi'
    child.parent.mkdir(parents=True)
    build(generation_config(system_uuid, metadata['installId'], selected, emulated=emulated), child, 'generation.cfg')
    (directory / 'efi.sha256').write_text(digest(child) + '  /EFI/generations/' + selected + '/bootaa64.efi\n')
    if emulated:
        (output / 'esp/EFI/ABPROBE.ID').write_text(metadata['installId'] + '\n')
    # A fixture with a real FAT filesystem ID can exercise the same ESP search
    # as the board. Keep the vvfat marker for the older isolated fixtures.
    build(dispatcher(system_uuid, metadata['installId'], esp_uuid, emulated=emulated and not esp_uuid),
          output / 'esp/EFI/ventuno/bootaa64.efi', 'dispatcher.cfg')
    (directory / 'generation.json').write_bytes(canonical({
        'schema': 1, 'generation': selected, 'revision': metadata['revision'],
        'kernelSha256': digest(directory / 'kernel'), 'initramfsSha256': digest(directory / 'initramfs'),
        'efiSha256': digest(child), 'stateSha256': metadata['stateSha256'],
    }))
    metadata.update(generation=selected, experimental=True)
    layout.unlink()
    metadata['files'] = {p.relative_to(output).as_posix(): digest(p) for p in sorted(output.rglob('*')) if p.is_file()}
    descriptor = output / 'installation.json'
    descriptor.write_bytes(canonical(metadata))
    return descriptor
