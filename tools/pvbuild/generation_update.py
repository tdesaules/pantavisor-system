"""Build and deliver an authenticated generation update to the live host service."""
import json
import hashlib
from pathlib import Path
import shutil
import subprocess
import time
import uuid
from .adapters.grub_ab import generation, generation_config
from .adapters.revisions import valid_revision
from .host import grub_checker
from .model import canonical, digest, load


def prepare(state_directory, installation, expected_generation, expected_revision, expected_state,
            modules, output, *, esp_uuid=None, fault_bootstrap=False):
    metadata = load(installation / 'installation.json')
    device = load(state_directory / 'device-state.json')
    state = load(state_directory / 'state.json')
    baseline = load(expected_state)
    if metadata['bootContract'] != 'emmc-generations-v2' or device['bootContract'] != 'emmc-generations-v2':
        raise ValueError('Generation update requires the v2 boot contract')
    generation(expected_generation)
    if not valid_revision(expected_revision, allow_factory=False) or not valid_revision(device['revision'], allow_factory=False):
        raise ValueError('Invalid revision')
    if expected_revision == device['revision']: raise ValueError('Use a distinct candidate revision')
    if digest(state_directory / 'state.json') != device['stateSha256']: raise ValueError('State checksum mismatch')
    selected = uuid.uuid4().hex
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    (output / 'objects').mkdir()
    for name, value in state.items():
        if isinstance(value, str) and len(value) == 64:
            source = state_directory / 'objects' / value
            if digest(source) != value: raise ValueError('Corrupt state object: ' + name)
            if value not in baseline.values() and not (output / 'objects' / value).exists():
                shutil.copyfile(source, output / 'objects' / value)
    for name, field in [('kernel', 'bsp/kernel.img'), ('initramfs', 'bsp/pantavisor')]:
        shutil.copyfile(state_directory / 'objects' / state[field], output / name)
    (output / 'state.json').write_bytes(canonical(state))
    config = output / 'grub.cfg'
    text = generation_config(metadata['systemUUID'], metadata['installId'], selected, emulated=metadata['emulated'])
    if fault_bootstrap:
        anchor = 'ventuno_generation=' + selected
        if text.count(anchor) != 1: raise ValueError('Unexpected GRUB generation identity')
        text = text.replace(anchor, anchor + ' ventuno_pid1_test_stall=1')
    config.write_text(text)
    subprocess.run([grub_checker(), str(config)], check=True)
    maker = shutil.which('grub-mkstandalone') or shutil.which('grub2-mkstandalone')
    if not maker: raise ValueError('Install grub-mkstandalone')
    subprocess.run([maker, '-O', 'arm64-efi', '-d', str(modules), '--locales=', '--fonts=', '--themes=',
                    '-o', str(output / 'bootaa64.efi'), 'boot/grub/grub.cfg=' + str(config),
                    'recovery/kernel=' + str(installation / 'recovery/kernel'),
                    'recovery/initramfs=' + str(installation / 'recovery/initramfs')], check=True)
    manifest = {'schema': 1, 'installId': metadata['installId'], 'generation': selected,
                'revision': device['revision'], 'expectedGeneration': expected_generation,
                'expectedRevision': expected_revision,
                'expectedStateSha256': hashlib.sha256(canonical(baseline)).hexdigest(),
                'systemUUID': metadata['systemUUID'], 'espUUID': esp_uuid or metadata['espUUID'],
                'files': {name: digest(output / name) for name in ('kernel', 'initramfs', 'bootaa64.efi', 'state.json')}}
    if not manifest['espUUID']: raise ValueError('A real writable ESP UUID is required')
    (output / 'manifest.json').write_bytes(canonical(manifest))
    return output / 'manifest.json'


def deliver(package, request, *, timeout=600):
    """request(command, data=None, timeout=...) returns a bytes CompletedProcess."""
    manifest = load(package / 'manifest.json')
    generation(manifest['generation']); generation(manifest['expectedGeneration'])
    for name, checksum in manifest['files'].items():
        if name not in ('kernel', 'initramfs', 'bootaa64.efi', 'state.json') or digest(package / name) != checksum:
            raise ValueError('Invalid update package')
    transaction = uuid.uuid4().hex
    control = '/run/platform/generation-update'
    remote = control + '/' + transaction

    def command(text, data=None, seconds=30):
        result = request(text, data=data, timeout=seconds)
        if result.returncode: raise RuntimeError(result.stderr.decode(errors='replace'))
        return result.stdout

    def upload(path, data):
        command('umask 077; cat > ' + path, data, seconds=180)
        if command('sha256sum ' + path).decode().split()[0] != hashlib.sha256(data).hexdigest():
            raise ValueError('Transport checksum mismatch')

    command('test -d ' + control)
    current = json.loads(command('pvcontrol steps get current'))
    if hashlib.sha256(canonical(current)).hexdigest() != manifest['expectedStateSha256']:
        raise ValueError('Running state differs from the update baseline')
    for obj in sorted((package / 'objects').iterdir()):
        if digest(obj) != obj.name: raise ValueError('Corrupt object')
        path = '/tmp/generation-' + obj.name
        upload(path, obj.read_bytes())
        command('pvcontrol objects put ' + path + ' ' + obj.name)
        command('rm ' + path)
    revision = manifest['revision']
    if not valid_revision(revision, allow_factory=False): raise ValueError('Invalid candidate revision')
    state_path = '/tmp/generation-state-' + transaction + '.json'
    upload(state_path, (package / 'state.json').read_bytes())
    existing = {item['name'] for item in json.loads(command('pvcontrol steps ls'))}
    if revision not in existing: command('pvcontrol steps put ' + state_path + ' ' + revision)
    command('rm ' + state_path)
    command('umask 077; mkdir ' + remote)
    for name in (*manifest['files'], 'manifest.json'):
        upload(remote + '/' + name, (package / name).read_bytes())
    # Exclusive publication: never replace another management request.
    upload(remote + '/ready', (transaction + '\n').encode())
    command('ln ' + remote + '/ready ' + control + '/ready')
    end = time.monotonic() + timeout
    result_path = control + '/' + transaction + '.result.json'
    while time.monotonic() < end:
        result = request('cat ' + result_path, timeout=15)
        if result.returncode == 0:
            report = json.loads(result.stdout)
            if report.get('status') != 'staged': raise RuntimeError('Host updater: ' + str(report))
            if report.get('generation') != manifest['generation']: raise ValueError('Wrong staged generation')
            report['transaction'] = transaction
            return report
        time.sleep(2)
    raise RuntimeError('Updater response deadline; inspect selector before retrying or rebooting')
