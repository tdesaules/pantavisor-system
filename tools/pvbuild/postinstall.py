"""Prepare changes from the installed private snapshot, never from a fresh store."""
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
from string import Template
import tempfile

from .adapters.revisions import valid_revision
from .components import verify_bundle, verify_component
from .factory import require_updater
from .generation_update import prepare as prepare_generation
from .model import ROOT, canonical, digest, load
from .render import render


def baseline(directory, revision):
    meta = load(directory / 'device-state.json')
    if not valid_revision(revision, allow_factory=False) or revision == meta['revision']:
        raise ValueError('Choose a distinct locals/ revision')
    state = load(directory / 'state.json')
    if digest(directory / 'state.json') != meta['stateSha256'] or 'core/run.json' not in state:
        raise ValueError('Invalid installed snapshot')
    for name in object_ids(state):
        p = directory / 'objects' / name
        if p.is_symlink() or not p.is_file() or digest(p) != name:
            raise ValueError('Invalid baseline object: ' + name)
    return meta, state


def object_ids(state):
    values = {v for k, v in state.items() if k != '#spec' and not isinstance(v, dict)}
    if any(not isinstance(v, str) or not re.fullmatch('[a-f0-9]{64}', v) for v in values):
        raise ValueError('Unexpected state object reference')
    return values


def keep_objects(directory, state, sources):
    directory.mkdir(exist_ok=True)
    for name in object_ids(state):
        target = directory / name
        if target.exists():
            if digest(target) != name: raise ValueError('Candidate object collision')
            continue
        for source in sources:
            obj = source / name
            if obj.is_file() and not obj.is_symlink() and digest(obj) == name:
                shutil.copyfile(obj, target)
                target.chmod(0o600)
                break
        else:
            raise ValueError('Missing candidate object ' + name)


def write_state(directory, meta, state, revision):
    (directory / 'state.json').write_bytes(canonical(state))
    meta.update(revision=revision, stateSha256=digest(directory / 'state.json'))
    (directory / 'device-state.json').write_bytes(canonical(meta))


def merge_k0s(old, rendered):
    """Keep unknown applications/configuration; add only System-owned k0s entries."""
    state = copy.deepcopy(old)
    if any(k.startswith(('k0s/', '_config/k0s/')) for k in old):
        raise ValueError('k0s is already installed')
    for k in ('core/run.json', 'core/root.squashfs', 'bsp/run.json', '#spec'):
        if rendered[k] != old[k]: raise ValueError('Unexpected replacement: ' + k)
    # In particular never rotate access keys, host identity or network settings.
    for k in set(rendered) | set(old):
        if k.startswith('_config/core/') and rendered.get(k) != old.get(k):
            raise ValueError('Core configuration changed: ' + k)
    groups = state['device.json']['groups']
    if any(g['name'] == 'app' for g in groups): raise ValueError('k0s group name collision')
    groups.append(next(g for g in rendered['device.json']['groups'] if g['name'] == 'app'))
    for k, v in rendered.items():
        if k.startswith(('k0s/', '_config/k0s/')) or k in ('core/lxc.container.conf', 'bsp/kernel.img', 'bsp/pantavisor'):
            state[k] = v
    return state


def add_k0s(installed, bundle, device_path, installation, expected_generation, revision, modules, output,
            *, replace_bsp=False):
    previous, old = baseline(installed, revision)
    platform = verify_bundle(bundle)
    layout = load(installation / 'installation.json')
    device = load(device_path)
    if (previous['bootContract'] != 'emmc-generations-v2' or platform['composition']['profile'] != 'k0s'
            or platform['composition']['bootContract'] != previous['bootContract']
            or layout['systemUUID'] != device['rootUUID'] or not device.get('appStorage')
            or layout['ethernetMAC'] != device['ethernetMAC'] or previous['ethernetMAC'] != device['ethernetMAC']):
        raise ValueError('Expected v2 k0s bundle and matching installation/device with provisioned NVMe')
    core = previous['composition']['containers']['core']
    if 'k0s/run.json' in old: raise ValueError('k0s is already installed')
    if previous.get('appStorage') and previous['appStorage'] != device['appStorage']:
        raise ValueError('Cannot rebind an installed application disk while adding k0s')
    bsp = previous['composition']['bsp']
    if not replace_bsp and (platform['components'][bsp]['digest'] != previous['components'][bsp]['digest'] or
                            old['bsp/kernel.img'] != layout['files']['system/boot/pantavisor/kernel'] or
                            old['bsp/pantavisor'] != layout['files']['system/boot/pantavisor/initramfs']):
        raise ValueError('Installed BSP differs from factory or target; review local BSP changes before using --replace-bsp')
    require_updater(bundle, platform)
    if (core != platform['composition']['containers']['core'] or
            previous['components'][core['artifact']]['digest'] != platform['components'][core['artifact']]['digest']):
        raise ValueError('Adding k0s must retain the installed Core descriptor and settings')
    key = installed / 'objects' / old['_config/core/etc/dropbear/dropbear_ed25519_host_key']
    device['sshHostKeyFile'] = str(key.resolve())
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    target = output / 'state'
    with tempfile.TemporaryDirectory(dir=output) as temp:
        inputs = Path(temp) / 'device.json'
        inputs.write_bytes(canonical(device))
        render(bundle, inputs, target)
    rendered = load(target / 'state.json')
    state = merge_k0s(old, rendered)
    # Preserve local LXC additions instead of silently regenerating a stock Core.
    board = load(ROOT / 'boards' / platform['composition']['platform'] / 'board.json')
    binding = f"lxc.mount.entry = {board['applicationSource']}/access k0s-access none bind,ro,optional,create=dir 0 0\n".encode()
    config = (installed / 'objects' / old['core/lxc.container.conf']).read_bytes()
    if b' k0s-access ' in config or not config.endswith(b'\n'):
        raise ValueError('Core has a conflicting k0s-access binding or invalid configuration')
    new = config + binding
    sha = hashlib.sha256(new).hexdigest()
    (target / 'objects' / sha).write_bytes(new)
    state['core/lxc.container.conf'] = sha
    keep_objects(target / 'objects', state, [installed / 'objects'])
    meta = load(target / 'device-state.json')
    meta['components'] = {**previous['components'], **meta['components']}
    # dropbearkey includes user@builder in its display comment.
    if meta['sshHostPublicKey'].split()[:2] != previous['sshHostPublicKey'].split()[:2]:
        raise ValueError('Host identity changed')
    write_state(target, meta, state, revision)
    return prepare_generation(target, installation, expected_generation, previous['revision'], installed / 'state.json',
                              modules, output / 'update')


def component_revision(installed, component, revision, output, previous_component=None):
    """Rootfs-only upgrade or first install of a simple, non-management application."""
    base, old = baseline(installed, revision)
    meta = verify_component(component)
    name = meta['name']
    if (meta['kind'] != 'rootfs' or meta['architecture'] != base['composition']['architecture']
            or name in ('bsp', 'device', 'root', 'objects', 'trails', 'pv')):
        raise ValueError('Incompatible component kind, architecture or name')
    if name == 'core' and 'kubernetes-clients' not in meta.get('features', []):
        raise ValueError('The installed Core ABI requires Kubernetes clients')
    state = copy.deepcopy(old)
    entry = name + '/root.squashfs'
    new_config = None
    if previous_component:
        prior = verify_component(previous_component)
        if (prior['name'] != name or base['components'][name]['digest'] != 'sha256:' + digest(previous_component / 'component.json')
                or prior['rootfsSha256'] != old.get(entry) or prior['runtimeABI'] != meta['runtimeABI']
                or prior['files']['runtime.json'] != meta['files']['runtime.json']
                or prior['files']['lxc.conf.in'] != meta['files']['lxc.conf.in']):
            raise ValueError('Rootfs-only replacement requires the installed descriptor and an identical runtime contract/template')
        if meta['rootfsSha256'] == old[entry]: raise ValueError('Rootfs unchanged')
    else:
        if name in ('core', 'k0s') or name in base['components'] or any(k.startswith((name+'/', '_config/'+name+'/')) for k in old):
            raise ValueError('Existing or integrated component: use --previous-component or add-k0s')
        if meta['runtimeABI'] != 'pantavisor-app-v1' or meta['requires']:
            raise ValueError('Simple apps require pantavisor-app-v1 and no extra host capabilities')
        runtime = load(component / 'runtime.json')
        if runtime.get('persistentTargets', []) not in ([], ['/data']) or runtime.get('configuration') or runtime.get('readinessSignal'):
            raise ValueError('Use a System adapter for custom mounts, configuration or readiness')
        group = 'app-' + name
        groups = state['device.json']['groups']
        if any(g['name'] == group for g in groups): raise ValueError('Application group name collision')
        groups.append({'name': group, 'status_goal': 'STARTED', 'restart_policy': 'container', 'timeout': 60})
        storage = {'lxc-overlay': {'persistence': 'boot'}}
        if runtime.get('persistentTargets'): storage['data'] = {'persistence': 'permanent'}
        state[name + '/run.json'] = {'#spec': 'service-manifest-run@1', 'name': name, 'type': 'lxc', 'group': group,
                                     'config': 'lxc.container.conf', 'root-volume': 'root.squashfs', 'volumes': [],
                                     'roles': ['nobody'], 'status_goal': 'STARTED', 'restart_policy': 'container', 'storage': storage}
        new_config = Template((component / 'lxc.conf.in').read_text()).substitute(name=name).encode()
        state[name + '/lxc.container.conf'] = hashlib.sha256(new_config).hexdigest()
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    target = output / 'state'
    objects = target / 'objects'
    objects.mkdir(parents=True)
    state[entry] = meta['rootfsSha256']
    shutil.copyfile(component / 'rootfs.squashfs', objects / state[entry])
    if new_config is not None: (objects / state[name + '/lxc.container.conf']).write_bytes(new_config)
    keep_objects(objects, state, [installed / 'objects'])
    metadata = copy.deepcopy(base)
    key = next((v['artifact'] for k, v in base['composition']['containers'].items() if k == name), name)
    metadata['components'][key] = {'version': meta['version'], 'source': meta['source'], 'digest': 'sha256:' + digest(component / 'component.json')}
    write_state(target, metadata, state, revision)
    update = output / 'update'
    delta = update / 'objects'
    delta.mkdir(parents=True)
    for h in sorted(object_ids(state) - object_ids(old)): os.link(objects / h, delta / h)
    (update / 'state.json').write_bytes(canonical(state))
    (update / 'revision.json').write_bytes(canonical({'schema': 1, 'kind': 'application-revision', 'revision': revision,
        'expectedRevision': base['revision'], 'expectedStateSha256': base['stateSha256'], 'stateSha256': metadata['stateSha256']}))
    return update / 'revision.json'


def stage_revision(package, request):
    meta = load(package / 'revision.json')
    rev = meta['revision']
    if (meta['kind'] != 'application-revision' or meta['schema'] != 1 or not valid_revision(rev, allow_factory=False)
            or digest(package / 'state.json') != meta['stateSha256']):
        raise ValueError('Invalid application revision package')

    def checked(cmd, data=None, timeout=30):
        p = request(cmd, data=data, timeout=timeout)
        if p.returncode: raise RuntimeError('Remote command failed: ' + cmd)
        return p.stdout

    def check_live():
        current = json.loads(checked('pvcontrol steps get current'))
        if (checked('cat /pantavisor/device-meta/pantavisor.revision').decode().strip().strip('"') != meta['expectedRevision']
                or hashlib.sha256(canonical(current)).hexdigest() != meta['expectedStateSha256']):
            raise ValueError('Installed revision/state changed; recapture the baseline')
        return current

    current = check_live()
    state = load(package / 'state.json')
    if {k:v for k,v in current.items() if k.startswith('bsp/')} != {k:v for k,v in state.items() if k.startswith('bsp/')}:
        raise ValueError('Changed BSP requires generation-update')
    delta = object_ids(state) - object_ids(current)
    if {p.name for p in (package / 'objects').iterdir()} != delta:
        raise ValueError('Wrong object delta')
    for h in delta:
        p = package / 'objects' / h
        if p.is_symlink() or digest(p) != h: raise ValueError('Object digest mismatch')
    if rev in {x['name'] for x in json.loads(checked('pvcontrol steps ls'))}:
        raise ValueError('Candidate revision already exists; inspect it before proceeding')
    remote = checked('umask 077; mktemp -d /tmp/pv-component-XXXXXXXX').decode().strip()
    if not re.fullmatch('/tmp/pv-component-[A-Za-z0-9]+', remote): raise ValueError('Unexpected staging directory')
    path = remote + '/upload'
    try:
        for h in sorted(delta):
            checked('umask 077; cat > ' + path, (package/'objects'/h).read_bytes(), timeout=300)
            if checked('sha256sum ' + path).decode().split()[0] != h: raise ValueError('Upload checksum mismatch')
            checked('pvcontrol objects put ' + path + ' ' + h)
        checked('umask 077; cat > ' + path, (package/'state.json').read_bytes())
        if checked('sha256sum ' + path).decode().split()[0] != meta['stateSha256']: raise ValueError('State upload mismatch')
        check_live()
        checked('pvcontrol steps put ' + path + ' ' + rev)
        if json.loads(checked('pvcontrol steps get ' + rev)) != state: raise RuntimeError('Staged state differs')
    finally:
        checked('rm -rf ' + remote)
    return {'status': 'staged', 'revision': rev, 'activationCommand': 'pvcontrol cmd run ' + rev}
