"""Experimental EFI generation dispatcher; not connected to the v1 installer.

Selector publication must be atomic on ext4. GRUB consumes the trial budget
before executing an EFI and records the selected generation/revision separately.
Host-side health confirmation and live migration are separate prerequisites.
"""
import re
import uuid
from .grub import grubenv
from .revisions import BOOT_REVISION_PATTERN, valid_revision


def generation(value):
    if not isinstance(value, str) or not re.fullmatch('[a-f0-9]{32}', value):
        raise ValueError('Invalid boot generation')
    return value


def selector(active, active_revision, pending='', pending_revision='', *, previous='', previous_revision=''):
    generation(active)
    if not valid_revision(active_revision):
        raise ValueError('Invalid confirmed revision')
    if pending:
        generation(pending)
        if pending == active or not valid_revision(pending_revision):
            raise ValueError('Invalid trial revision')
    elif pending_revision:
        raise ValueError('Trial revision without a generation')
    if previous:
        generation(previous)
        if previous == active or not valid_revision(previous_revision):
            raise ValueError('Invalid previous generation')
    elif previous_revision:
        raise ValueError('Previous revision without a generation')
    return grubenv({'ab_schema': '1', 'ab_active': active, 'ab_active_revision': active_revision,
                    'ab_pending': pending, 'ab_pending_revision': pending_revision,
                    'ab_previous': previous, 'ab_previous_revision': previous_revision})


def trial_budget(pending, attempts=2):
    generation(pending)
    if type(attempts) is not int or not 1 <= attempts <= 2:
        raise ValueError('Expected one or two trial attempts')
    return grubenv({'ab_trial_generation': pending, 'ab_remaining': str(attempts), 'ab_fallbacks': '0'})


def generation_prelude(system_uuid, selected):
    """Check the parent's choice and isolate its bounded trial from v1 latches."""
    system_uuid = str(uuid.UUID(system_uuid)); generation(selected)
    return f'''insmod part_gpt
insmod ext2
insmod regexp
search --no-floppy --fs-uuid --set=ab_system {system_uuid}
set ab_selected=invalid
set ab_revision=invalid
set ab_trial=invalid
set ab_decision_ok=0
if load_env -f ($ab_system)/boot/pantavisor/ab-selected.env ab_selected ab_revision ab_trial; then
    if [ "$ab_selected" = "{selected}" ]; then
        if regexp '^[01]$' "$ab_trial"; then
            if regexp '^{BOOT_REVISION_PATTERN}$' "$ab_revision"; then set ab_decision_ok=1; fi
        fi
    fi
fi
if [ "$ab_decision_ok" != 1 ]; then
    set ventuno_force_recovery=1
elif [ "$ab_trial" = 1 ]; then
    # The dispatcher already persisted a bounded generation attempt. A v1
    # recovery latch from the failed generation must not prevent its fallback.
    set ventuno_boots=0
    set ventuno_recovery=0
    if ! save_env -f ($ab_system)/boot/pantavisor/state/boot-budget ventuno_boots ventuno_recovery; then
        set ventuno_force_recovery=1
    fi
fi
'''


def generation_config(system_uuid, install_id, selected, *, emulated=False):
    from ..native import native_grub
    generation(selected)
    prefix = '/boot/pantavisor/generations/' + selected
    text = native_grub(system_uuid, install_id, emulated=emulated)
    lines = []
    kernels = initrds = 0
    for line in text.splitlines():
        if line.startswith('    linux /boot/pantavisor/kernel '):
            kernels += 1
            command = line.strip().replace('/boot/pantavisor/kernel', prefix + '/kernel', 1)
            command += ' ventuno_generation=' + selected
            lines += ['    insmod hashsum', '    insmod gcry_sha256',
                      '    if ! hashsum --hash sha256 --check ' + prefix + '/payload.sha256; then reboot; fi',
                      '    if ! ' + command + '; then reboot; fi']
        elif line == '    initrd /boot/pantavisor/initramfs':
            initrds += 1
            lines.append('    if ! initrd ' + prefix + '/initramfs; then reboot; fi')
        elif line == '    echo "PANTAVISOR_SELECTED=$ventuno_selected"':
            lines += ['    if [ "$ab_trial" = 1 ]; then set ventuno_selected="$ab_revision"; fi', line]
        else:
            lines.append(line)
    if (kernels, initrds) != (1, 1):
        raise ValueError('Unexpected native GRUB payload layout')
    return generation_prelude(system_uuid, selected) + '\n'.join(lines) + '\n'


def dispatcher(system_uuid, install_id, esp_uuid=None, *, emulated=False, verify_payloads=True):
    system_uuid = str(uuid.UUID(system_uuid))
    generation(install_id)
    if not emulated and not re.fullmatch(r'[A-Fa-f0-9]{4}-[A-Fa-f0-9]{4}', esp_uuid or ''):
        raise ValueError('Physical dispatcher requires the ESP filesystem UUID')
    # QEMU vvfat exposes an MBR partition; the physical ESP uses GPT.
    esp_search = ('insmod part_msdos\nsearch --no-floppy --file --set=ab_esp /EFI/ABPROBE.ID' if emulated else
                  f'search --no-floppy --fs-uuid --set=ab_esp {esp_uuid}')
    verify_active = '''set root=$ab_esp
insmod hashsum
insmod gcry_sha256
if ! hashsum --hash sha256 --check ($ab_system)/boot/pantavisor/generations/$ab_active/efi.sha256; then ab_rescue; fi
''' if verify_payloads else ''
    load_efi = '''function ab_load_efi {
    set root=$ab_esp
    if ! hashsum --hash sha256 --check ($ab_system)/boot/pantavisor/generations/$ab_selected/efi.sha256; then return 1; fi
    chainloader ($ab_esp)/EFI/generations/$ab_selected/bootaa64.efi
}
''' if verify_payloads else '''function ab_load_efi {
    set root=$ab_esp
    chainloader ($ab_esp)/EFI/generations/$ab_selected/bootaa64.efi
}
'''
    return f'''set timeout=0
insmod part_gpt
insmod ext2
insmod fat
insmod regexp
insmod chain
function ab_rescue {{
    echo AB_INDEPENDENT_RECOVERY
    configfile (memdisk)/boot/grub/recovery.cfg
    halt
}}
search --no-floppy --fs-uuid --set=ab_system {system_uuid}
{esp_search}
set ab_recovery=invalid
if ! load_env -f ($ab_system)/boot/pantavisor/ab-control.env ab_recovery; then ab_rescue; fi
if [ "$ab_recovery" != 0 ]; then ab_rescue; fi
set ab_schema=invalid
set ab_active=invalid
set ab_pending=
set ab_active_revision=invalid
set ab_pending_revision=
if ! load_env -f ($ab_system)/boot/pantavisor/ab-selector.env ab_schema ab_active ab_active_revision ab_pending ab_pending_revision; then
    ab_rescue
fi
if [ "$ab_schema" != 1 ]; then ab_rescue; fi
if ! regexp '^[a-f0-9]{{32}}$' "$ab_active"; then ab_rescue; fi
if ! regexp '^{BOOT_REVISION_PATTERN}$' "$ab_active_revision"; then ab_rescue; fi
if [ ! -f ($ab_esp)/EFI/generations/$ab_active/bootaa64.efi ]; then ab_rescue; fi
{verify_active}
set ab_selected=$ab_active
set ab_revision=$ab_active_revision
set ab_trial=0
if [ -n "$ab_pending" ]; then
    set ab_trial=1
    if ! regexp '^[a-f0-9]{{32}}$' "$ab_pending"; then ab_rescue; fi
    if ! regexp '^{BOOT_REVISION_PATTERN}$' "$ab_pending_revision"; then ab_rescue; fi
    if [ "$ab_pending" = "$ab_active" ]; then ab_rescue; fi
    set ab_trial_generation=invalid
    set ab_remaining=invalid
    set ab_fallbacks=invalid
    if ! load_env -f ($ab_system)/boot/pantavisor/ab-trial.env ab_trial_generation ab_remaining ab_fallbacks; then ab_rescue; fi
    if [ "$ab_trial_generation" != "$ab_pending" ]; then ab_rescue; fi
    if ! regexp '^[012]$' "$ab_remaining"; then ab_rescue; fi
    if ! regexp '^[01]$' "$ab_fallbacks"; then ab_rescue; fi
    if [ "$ab_remaining" = 2 ]; then
        set ab_remaining=1
        set ab_selected=$ab_pending
        set ab_revision=$ab_pending_revision
    elif [ "$ab_remaining" = 1 ]; then
        set ab_remaining=0
        set ab_selected=$ab_pending
        set ab_revision=$ab_pending_revision
    elif [ "$ab_fallbacks" = 0 ]; then
        set ab_fallbacks=1
    else
        ab_rescue
    fi
    if ! save_env -f ($ab_system)/boot/pantavisor/ab-trial.env ab_remaining ab_fallbacks; then ab_rescue; fi
fi
function ab_record_choice {{
    if ! save_env -f ($ab_system)/boot/pantavisor/ab-selected.env ab_selected ab_revision ab_trial; then ab_rescue; fi
    echo "AB_SELECTED=$ab_selected REVISION=$ab_revision"
}}
ab_record_choice
# GRUB's EFI chainloader derives the device handle from root, not from the
# explicit filename device. A standalone parent defaults root to its memdisk.
set root=$ab_esp
{load_efi}
if ab_load_efi; then
    boot
fi
if [ "$ab_selected" != "$ab_active" ]; then
    set ab_remaining=0
    set ab_fallbacks=1
    if ! save_env -f ($ab_system)/boot/pantavisor/ab-trial.env ab_remaining ab_fallbacks; then ab_rescue; fi
    set ab_selected=$ab_active
    set ab_revision=$ab_active_revision
    ab_record_choice
    if ab_load_efi; then boot; fi
fi
ab_rescue
'''
