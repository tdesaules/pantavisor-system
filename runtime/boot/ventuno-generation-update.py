#!/usr/bin/python3
"""Stage a trusted management upload on a running generation-based host.

Transport authentication belongs to Core SSH. Files are immutable, checked and
durable before the pending selector is published. This command never reboots.
"""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

BOOT = Path('/mnt/pv-system/boot/pantavisor')
STORE = Path('/storage')
ESP = Path('/mnt/ventuno-update-esp')
CONTROL = Path('/ventuno-trial/control/generation-update')
HEADER = b'# GRUB Environment Block\n'
CHECKPOINT = 0x4004662b  # Linux 6.8 _IOW('f', 43, __u32)


def canonical(value):
    return (json.dumps(value, sort_keys=True, separators=(',', ':')) + '\n').encode()


def checksum(path):
    digest = hashlib.sha256()
    with open_regular(path) as stream:
        for data in iter(lambda: stream.read(1024 * 1024), b''): digest.update(data)
    return digest.hexdigest()


def open_regular(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise ValueError('Not a regular file: ' + str(path))
    return os.fdopen(fd, 'rb')


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try: os.fsync(fd)
    finally: os.close(fd)


def checkpoint(path, dry=False):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try: fcntl.ioctl(fd, CHECKPOINT, (4 if dry else 0).to_bytes(4, sys.byteorder))
    finally: os.close(fd)


def environment(values):
    body = HEADER + ''.join(k + '=' + v + '\n' for k, v in values.items()).encode()
    if len(body) >= 1024: raise ValueError('Environment too large')
    return body.ljust(1024, b'#')


def read_environment(path):
    with open_regular(path) as stream: data = stream.read(1025)
    if len(data) != 1024 or not data.startswith(HEADER) or b'\0' in data:
        raise ValueError('Invalid boot environment')
    values = {}
    for line in data[len(HEADER):].decode().splitlines():
        if line.startswith('#'): continue
        key, value = line.split('=', 1)
        if key in values: raise ValueError('Duplicate environment key')
        values[key] = value
    return values


def atomic_write(path, data):
    temporary = path.with_name('.' + path.name + '.ota-' + os.urandom(8).hex())
    try:
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data); stream.flush(); os.fsync(stream.fileno())
        os.replace(temporary, path)
        sync_directory(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


def valid(value, pattern):
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise ValueError('Invalid update identifier')
    return value


GENERATION = r'[0-9a-f]{32}'
REVISION = r'locals/[A-Za-z0-9][A-Za-z0-9._-]{0,63}'
HASH = r'[0-9a-f]{64}'


def checked_manifest(inbox):
    with open_regular(inbox / 'manifest.json') as stream:
        raw = stream.read(65537)
    if len(raw) > 65536: raise ValueError('Manifest too large')
    value = json.loads(raw)
    expected = {'schema', 'installId', 'generation', 'revision', 'expectedGeneration',
                'expectedRevision', 'expectedStateSha256', 'systemUUID', 'espUUID', 'files'}
    if set(value) != expected or value['schema'] != 1: raise ValueError('Unsupported manifest')
    for key in ('installId', 'generation', 'expectedGeneration'): valid(value[key], GENERATION)
    for key in ('revision', 'expectedRevision'): valid(value[key], REVISION)
    valid(value['expectedStateSha256'], HASH)
    valid(value['systemUUID'], r'[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}')
    valid(value['espUUID'], r'[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}')
    if value['generation'] == value['expectedGeneration'] or value['revision'] == value['expectedRevision']:
        raise ValueError('A new generation and revision are required')
    if set(value['files']) != {'kernel', 'initramfs', 'bootaa64.efi', 'state.json'}:
        raise ValueError('Unexpected payload inventory')
    for name, digest in value['files'].items():
        valid(digest, HASH)
        if checksum(inbox / name) != digest: raise ValueError('Upload checksum mismatch: ' + name)
    return value


def mounted_device(mountpoint):
    matches = []
    for line in Path('/proc/self/mountinfo').read_text().splitlines():
        fields = line.split(); split = fields.index('-')
        if fields[4] == str(mountpoint):
            matches.append((fields[2], fields[3], fields[5], fields[split + 1], fields[split + 2]))
    if len(matches) != 1: raise ValueError('Expected a unique mount: ' + str(mountpoint))
    major_minor, root, options, filesystem, device = matches[0]
    if root != '/' or 'rw' not in options.split(','): raise ValueError('Mount is not a writable filesystem root')
    info = os.stat(device)
    if not stat.S_ISBLK(info.st_mode) or major_minor != f'{os.major(info.st_rdev)}:{os.minor(info.st_rdev)}':
        raise ValueError('Mount device identity mismatch')
    return filesystem, device


def uuid_of(device):
    return subprocess.check_output(['blkid', '-s', 'UUID', '-o', 'value', device], text=True).strip()


def verify_running(manifest):
    if not Path('/etc/ventuno-generations-v2').is_file(): raise ValueError('Generation ABI is disabled')
    tokens = Path('/proc/cmdline').read_text().split()
    for key, expected in [('ventuno_install', manifest['installId']),
                          ('ventuno_generation', manifest['expectedGeneration']),
                          ('pv_rev', manifest['expectedRevision'])]:
        if [x for x in tokens if x.startswith(key + '=')] != [key + '=' + expected]:
            raise ValueError('Running boot identity changed')
    if (BOOT / 'install-id').read_text().strip() != manifest['installId']: raise ValueError('Installation changed')
    filesystem, device = mounted_device(BOOT.parents[1])
    if filesystem != 'ext4' or uuid_of(device) != manifest['systemUUID']: raise ValueError('Wrong system partition')
    live = json.loads(subprocess.check_output(['pvcontrol', 'steps', 'get', 'current']))
    if hashlib.sha256(canonical(live)).hexdigest() != manifest['expectedStateSha256']:
        raise ValueError('Running Pantavisor state changed')
    current = read_environment(BOOT / 'ab-selector.env')
    if (current.get('ab_schema'), current.get('ab_active'), current.get('ab_pending')) != (
            '1', manifest['expectedGeneration'], ''):
        raise ValueError('Generation is not confirmed or another trial exists')
    if manifest['generation'] in (current.get('ab_active'), current.get('ab_previous')):
        raise ValueError('Cannot replace a retained generation')
    if read_environment(BOOT / 'ab-control.env').get('ab_recovery') != '0':
        raise ValueError('Recovery is queued')
    health = dict(line.split('=', 1) for line in Path('/ventuno-trial/health.status').read_text().splitlines())
    uptime = float(Path('/proc/uptime').read_text().split()[0])
    if uptime < 140 or health.get('ready') != '1' or health.get('applications_ready') != '1' or not 0 <= uptime - int(health['response_at']) <= 15:
        raise ValueError('Host and applications are not stably ready')
    return current


def directory(path, mode=0o700):
    path.mkdir(mode=mode, exist_ok=True)
    if path.is_symlink() or not path.is_dir(): raise ValueError('Unsafe directory: ' + str(path))
    if mode == 0o755:
        # Pantavisor merges configuration directory metadata into the container.
        # These parents must remain traversable by non-root component processes.
        path.chmod(mode)
    sync_directory(path.parent)


def immutable_copy(source, destination, digest):
    if destination.exists() or destination.is_symlink():
        if checksum(destination) != digest: raise ValueError('Immutable payload collision')
        return
    temporary = destination.with_name('.' + destination.name + '.ota-' + os.urandom(8).hex())
    try:
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'wb') as output, open_regular(source) as stream:
            for data in iter(lambda: stream.read(1024 * 1024), b''): output.write(data)
            output.flush(); os.fsync(output.fileno())
        if checksum(temporary) != digest: raise ValueError('Copied payload checksum mismatch')
        # FAT has no hard links; single updater lock serializes generation writes.
        if destination.exists(): raise ValueError('Concurrent payload collision')
        os.rename(temporary, destination)
        sync_directory(destination.parent)
    finally:
        temporary.unlink(missing_ok=True)


def materialize(manifest, inbox):
    state = json.loads((inbox / 'state.json').read_bytes())
    if state.get('bsp/kernel.img') != manifest['files']['kernel'] or state.get('bsp/pantavisor') != manifest['files']['initramfs']:
        raise ValueError('State and BSP payload differ')
    trail = STORE / 'trails' / manifest['revision']
    for parent in (STORE / 'trails', STORE / 'trails/locals', trail, trail / '.pvr'):
        if parent.is_symlink() or not parent.is_dir(): raise ValueError('Stage the revision through Pantavisor first')
    if json.loads((trail / '.pvr/json').read_bytes()) != state: raise ValueError('Staged revision differs')
    for name, value in state.items():
        if name == '#spec': continue
        parts = name.split('/')
        if parts[0] in ('.pv', '.pvr') or any(part in ('.', '..') or not re.fullmatch(r'[A-Za-z0-9_.-]+', part) for part in parts):
            raise ValueError('Unsafe state path')
        target = trail
        for part in parts[:-1]: target /= part; directory(target, mode=0o755)
        target /= parts[-1]
        if isinstance(value, dict):
            # Pantavisor compares the compact JSON bytes, including length.
            # The outer state document has a newline; trail entries must not.
            encoded = json.dumps(value, sort_keys=True, separators=(',', ':')).encode()
            if target.exists() or target.is_symlink():
                with open_regular(target) as stream:
                    if stream.read() != encoded: raise ValueError('Immutable state collision')
            else: atomic_write(target, encoded)
        else:
            valid(value, HASH)
            obj = STORE / 'objects' / value
            if checksum(obj) != value: raise ValueError('Missing or corrupt object')
            if not target.exists(): os.link(obj, target, follow_symlinks=False)
            if target.is_symlink() or os.stat(obj).st_ino != os.stat(target).st_ino or os.stat(obj).st_dev != os.stat(target).st_dev:
                raise ValueError('State object is not a hard link')
        sync_directory(target.parent)
    checkpoint(STORE)


def stage(inbox, boundary=lambda _: None):
    manifest = checked_manifest(inbox)
    fd = os.open(BOOT / '.ab-selector.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    mounted = False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        current = verify_running(manifest)
        checkpoint(BOOT, dry=True)
        directory(ESP)
        device = subprocess.check_output(['blkid', '-U', manifest['espUUID']], text=True).strip()
        if not device.startswith('/dev/') or uuid_of(device) != manifest['espUUID']: raise ValueError('ESP not found')
        subprocess.run(['mount', '-t', 'vfat', '-o', 'nosuid,nodev,noexec', device, str(ESP)], check=True)
        mounted = True
        filesystem, actual = mounted_device(ESP)
        if filesystem != 'vfat' or uuid_of(actual) != manifest['espUUID']: raise ValueError('Wrong ESP')
        generation = manifest['generation']
        for parent in (BOOT / 'generations', ESP / 'EFI', ESP / 'EFI/generations'):
            directory(parent)
        system = BOOT / 'generations' / generation
        efi = ESP / 'EFI/generations' / generation
        directory(system); directory(efi)
        immutable_copy(inbox / 'bootaa64.efi', efi / 'bootaa64.efi', manifest['files']['bootaa64.efi'])
        for name in ('kernel', 'initramfs'):
            immutable_copy(inbox / name, system / name, manifest['files'][name])
        atomic_write(system / 'payload.sha256', ''.join(manifest['files'][name] +
            '  /boot/pantavisor/generations/' + generation + '/' + name + '\n' for name in ('kernel', 'initramfs')).encode())
        atomic_write(system / 'efi.sha256', (manifest['files']['bootaa64.efi'] +
            '  /EFI/generations/' + generation + '/bootaa64.efi\n').encode())
        atomic_write(system / 'generation.json', canonical(manifest))
        materialize(manifest, inbox)
        subprocess.run(['umount', str(ESP)], check=True); mounted = False
        checkpoint(BOOT)
        boundary('payloads-durable')
        if verify_running(manifest) != current: raise ValueError('Boot selection changed during staging')
        atomic_write(BOOT / 'ab-trial.env', environment({'ab_trial_generation': generation, 'ab_remaining': '2', 'ab_fallbacks': '0'}))
        checkpoint(BOOT)
        boundary('trial-durable')
        current.update(ab_active_revision=manifest['expectedRevision'],
                       ab_pending=generation, ab_pending_revision=manifest['revision'])
        atomic_write(BOOT / 'ab-selector.env', environment(current))
        checkpoint(BOOT)
        boundary('selector-durable')
        return {'status': 'staged', 'generation': generation, 'revision': manifest['revision'], 'rebootRequired': True}
    finally:
        if mounted: subprocess.run(['umount', str(ESP)], check=False)
        os.close(fd)


if __name__ == '__main__':
    transaction = valid(sys.argv[1] if len(sys.argv) == 2 else '', GENERATION)
    inbox = CONTROL / transaction
    try:
        if inbox.is_symlink() or not inbox.is_dir(): raise ValueError('Invalid inbox')
        result = stage(inbox)
    except Exception as error:
        result = {'status': 'error', 'message': str(error), 'rebootRequired': False}
    atomic_write(CONTROL / (transaction + '.result.json'), canonical(result))
    sys.exit(0 if result['status'] == 'staged' else 1)
