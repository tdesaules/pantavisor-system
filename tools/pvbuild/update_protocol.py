"""Offline A/B transaction prototype; not wired into the native v1 bootloader.

The ESP payload is immutable and durable before the ext4 selector changes.
Tests inject failures at each boundary. Native activation requires a new boot ABI.
"""
import os
from pathlib import Path
import re
import shutil
import uuid
from contextlib import contextmanager
import fcntl
from .model import canonical, digest, load


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try: os.fsync(fd)
    finally: os.close(fd)


def durable_write(path, data):
    temporary = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    try:
        with temporary.open('xb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        sync_directory(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


def inventory(directory):
    if directory.is_symlink() or any(p.is_symlink() for p in directory.rglob('*')):
        raise ValueError('Generation must contain regular files only')
    return {p.relative_to(directory).as_posix(): digest(p) for p in sorted(directory.rglob('*')) if p.is_file()}


def copy_durable(source, destination):
    expected = inventory(source)
    shutil.copytree(source, destination)
    for path in destination.rglob('*'):
        if path.is_file():
            with path.open('rb') as stream: os.fsync(stream.fileno())
    for path in sorted((p for p in destination.rglob('*') if p.is_dir()), key=lambda p: len(p.parts), reverse=True):
        sync_directory(path)
    sync_directory(destination)
    sync_directory(destination.parent)
    if inventory(destination) != expected: raise ValueError('Staged generation integrity failure')
    return expected


def stage(system_root, esp_root, system_payload, esp_payload, generation, checkpoint=lambda _: None):
    if not re.fullmatch('[a-f0-9]{32}', generation): raise ValueError('Expected a generation UUID hex')
    # The caller supplies ordinary offline directories, never mounted production
    # roots. A live updater must additionally lock, verify mount identities and
    # negotiate the boot ABI before using this protocol.
    for root in (system_root, esp_root):
        (root / 'generations').mkdir(parents=True, exist_ok=True)
        sync_directory(root)
    esp_files = copy_durable(esp_payload, esp_root / 'generations' / generation)
    checkpoint('esp-durable')
    system_files = copy_durable(system_payload, system_root / 'generations' / generation)
    checkpoint('system-durable')
    record = {'schema': 1, 'generation': generation, 'system': system_files, 'esp': esp_files}
    durable_write(system_root / 'generations' / generation / 'generation.json', canonical(record))
    checkpoint('manifest-durable')
    return record


def select(system_root, esp_root, generation, expected_active, checkpoint=lambda _: None):
    if not re.fullmatch('[a-f0-9]{32}', generation): raise ValueError('Invalid generation')
    selector = system_root / 'selector.json'
    current = load(selector) if selector.exists() else {'active': None, 'previous': None}
    if current['active'] != expected_active: raise ValueError('Active generation changed')
    record = load(system_root / 'generations' / generation / 'generation.json')
    actual = inventory(system_root / 'generations' / generation)
    actual.pop('generation.json', None)
    if record['generation'] != generation or actual != record['system'] or inventory(esp_root / 'generations' / generation) != record['esp']:
        raise ValueError('Generation integrity failure')
    checkpoint('before-selector')
    durable_write(selector, canonical({'active': generation, 'previous': current['active']}))
    checkpoint('selector-durable')


def rollback(system_root, esp_root):
    current = load(system_root / 'selector.json')
    if current['previous'] is None: raise ValueError('No previous generation')
    select(system_root, esp_root, current['previous'], current['active'])


@contextmanager
def selector_lock(system_root):
    """Serialize offline trial transitions; live mount/ABI checks remain required."""
    fd = os.open(system_root / '.selector.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def verify_generation(system_root, esp_root, generation):
    if not isinstance(generation, str) or not re.fullmatch('[a-f0-9]{32}', generation):
        raise ValueError('Invalid generation')
    directory = system_root / 'generations' / generation
    record = load(directory / 'generation.json')
    actual = inventory(directory)
    actual.pop('generation.json', None)
    if record['generation'] != generation or actual != record['system'] or inventory(esp_root / 'generations' / generation) != record['esp']:
        raise ValueError('Generation integrity failure')


def begin_trial(system_root, esp_root, generation, expected_active, profile, attempts=2, checkpoint=lambda _: None):
    """Prepare an offline boot trial without promoting the candidate to active."""
    if profile not in ('base', 'k0s') or type(attempts) is not int or not 1 <= attempts <= 3:
        raise ValueError('Invalid trial policy')
    with selector_lock(system_root):
        current = load(system_root / 'selector.json')
        if current['active'] != expected_active or current.get('pending') is not None or generation == expected_active:
            raise ValueError('Active generation changed or another trial exists')
        verify_generation(system_root, esp_root, current['active'])
        verify_generation(system_root, esp_root, generation)
        current['pending'] = {'generation': generation, 'profile': profile, 'remaining': attempts, 'boots': 0}
        checkpoint('before-trial-selector')
        durable_write(system_root / 'selector.json', canonical(current))
        checkpoint('trial-selector-durable')


def choose_trial_boot(system_root, esp_root, checkpoint=lambda _: None):
    """Offline boot-selector model: persist attempt consumption before booting."""
    with selector_lock(system_root):
        current = load(system_root / 'selector.json')
        # If even the confirmed generation is damaged, enter independent rescue.
        try:
            verify_generation(system_root, esp_root, current['active'])
        except (OSError, ValueError, KeyError):
            return None
        pending = current.get('pending')
        if pending is None:
            return current['active']
        valid = (isinstance(pending, dict) and pending.get('profile') in ('base', 'k0s')
                 and type(pending.get('remaining')) is int and 0 < pending['remaining'] <= 3
                 and type(pending.get('boots')) is int and 0 <= pending['boots'] < 3)
        if valid:
            try:
                verify_generation(system_root, esp_root, pending['generation'])
            except (OSError, ValueError, KeyError):
                valid = False
        if not valid:
            current['pending'] = None
            durable_write(system_root / 'selector.json', canonical(current))
            return current['active']
        pending['remaining'] -= 1
        pending['boots'] += 1
        durable_write(system_root / 'selector.json', canonical(current))
        checkpoint('boot-attempt-durable')
        return pending['generation']


def confirm_trial(system_root, esp_root, running_generation, health, checkpoint=lambda _: None):
    """Model confirmation from explicit successful management/cluster evidence."""
    with selector_lock(system_root):
        current = load(system_root / 'selector.json')
        pending = current.get('pending')
        if not pending or pending['generation'] != running_generation or pending['boots'] < 1:
            raise ValueError('No matching booted trial')
        required = ('coreReady', 'timeSynchronized') + (('apiReady', 'nodeReady') if pending['profile'] == 'k0s' else ())
        if any(health.get(key) is not True for key in required):
            raise ValueError('Trial health requirements not satisfied')
        verify_generation(system_root, esp_root, running_generation)
        result = {'active': running_generation, 'previous': current['active'], 'pending': None}
        checkpoint('before-trial-confirmation')
        durable_write(system_root / 'selector.json', canonical(result))
        checkpoint('trial-confirmation-durable')
