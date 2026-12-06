"""Build private OS partition images. No loop mounts, physical disks or NVRAM."""
import gzip
import json
from pathlib import Path
import re
import secrets
import shutil
import stat
import subprocess
import tempfile
import uuid

from .components import verify_bundle
from .cpio import newc_members
from .model import ROOT, canonical, digest, load
from .native import prepare
from .render import render

MIB = 1024**2
NAMESPACE = 'pantavisor-factory-v1'


def factory_inputs(bundle, device, cid):
    composition = bundle['composition']
    if (bundle['profile'] != 'base' or composition.get('profile') != 'base' or composition['platform'] != 'ventuno-q'
            or composition['bootContract'] != 'emmc-generations-v2'
            or set(composition['containers']) != {'core'} or device.get('appStorage') is not None):
        raise ValueError('Factory requires a base-only ventuno-q v2 bundle and no appStorage')
    if not re.fullmatch('[a-f0-9]{32}', cid):
        raise ValueError('Expected the 32 lowercase hex digits of the target eMMC CID')
    if device.get('sshHostKeyFile'):
        raise ValueError('Factory personalization generates a fresh SSH host key')
    return str(uuid.UUID(device['rootUUID']))


def require_updater(bundle, metadata):
    bsp = bundle / metadata['components'][metadata['composition']['bsp']]['directory']
    names = {n for n, _, _ in newc_members(gzip.decompress((bsp / 'initramfs-base.cpio.gz').read_bytes()))}
    if not {'etc/pantavisor/generation-update-capability', 'usr/sbin/ventuno-generation-update',
            'usr/sbin/ventuno-update-watch'} <= names:
        raise ValueError('BSP must include the live generation updater')


def release_kit(bundle, signing_key, output):
    """Archive the verified public base and its matching provisioning tools."""
    from .build import deterministic_tar
    meta = verify_bundle(bundle)
    if (meta['profile'] != 'base' or meta['composition']['profile'] != 'base'
            or meta['composition']['platform'] != 'ventuno-q'
            or meta['composition']['bootContract'] != 'emmc-generations-v2'
            or set(meta['components']) != {'core', 'bsp'} or meta['source']['dirty']):
        raise ValueError('Public kit requires a clean base-only v2 assembly')
    expected = set()
    common = {'build-provenance.json', 'sbom.spdx.tar.zst'}
    allowed = {'core': {'core-release.json','lxc.conf.in','rootfs.squashfs','rootfs.tar.gz','packages.manifest','runtime.json'},
               'bsp': {'bsp.json','initramfs-base.cpio.gz','kernel.img','platform.lock.json','selection.json',
                       'selection-result.json','vendor-root.tar.gz'}}
    for name, component in meta['components'].items():
        desc = component['metadata']
        if desc['source']['dirty']: raise ValueError('Dirty component in public kit')
        for file in desc['files']:
            if file not in common | allowed[name] and not (name == 'bsp' and re.fullmatch(r'licenses/[\w.+-]+\.copyright', file)):
                raise ValueError('Unexpected public kit member: '+file)
        expected.update(component['directory']+'/'+f for f in set(desc['files']) | {'component.json'})
    if set(meta['files']) != expected: raise ValueError('Public kit contains non-component files')
    require_updater(bundle, meta)
    top = Path(subprocess.check_output(['git', 'rev-parse', '--show-toplevel'], cwd=ROOT, text=True).strip())
    if top.resolve() != ROOT or subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip() != meta['source']['commit']:
        raise ValueError('Build the kit with the same System commit as the public assembly')
    output.mkdir(parents=True, mode=0o700, exist_ok=False)
    archive = output / f'pantavisor-ventuno-q-base-{meta["version"]}.tar.gz'
    with tempfile.TemporaryDirectory(dir=output) as temp:
        tree = Path(temp)/'base-platform'
        for f in sorted(expected | {'bundle.json'}):
            target = tree/f
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(bundle/f, target)
        verify_bundle(tree)
        # Ship the exact public workstation tools, board policy and recovery
        # entrypoint, not a second hand-maintained flasher or a lab checkout.
        tools = Path(temp)/'operator'
        tools.mkdir()
        paths = ('VERSION', 'LICENSE', 'project.json', 'tools', 'boards/ventuno-q', 'compositions',
                 'recovery/init', 'recovery/usb-ecm', 'kas/system.yml', 'devices/base.example.json', 'devices/example.json',
                 'build/Containerfile.tools', 'schemas/component.schema.json',
                 'docs/factory-install.md', 'docs/operations.md', 'docs/postinstall.md',
                 'docs/develop-component.md', 'docs/components.md', 'docs/updates.md',
                 'docs/automation.md', 'docs/ci-migration.md')
        with subprocess.Popen(['git', 'archive', meta['source']['commit'], '--', *paths],
                              cwd=ROOT, stdout=subprocess.PIPE) as archive_proc:
            subprocess.run(['tar', '-xf', '-', '-C', str(tools)], stdin=archive_proc.stdout, check=True)
            if archive_proc.wait(): raise RuntimeError('Cannot export the matching workstation tools')
        deterministic_tar(Path(temp), archive, meta['source']['epoch'])
    subprocess.run(['ssh-keygen','-Y','sign','-n','pantavisor-factory-kit-v1','-f',str(signing_key),str(archive)],check=True)
    return archive


def gpt_media(fat, image):
    """Wrap a FAT partition in a new disposable GPT file (never open a disk)."""
    size = fat.stat().st_size
    if not stat.S_ISREG(fat.lstat().st_mode) or size % MIB: raise ValueError('Expected a FAT image in whole MiB')
    _allocate(image, size // MIB + 2)
    subprocess.run(['sfdisk', str(image)], input=f'label: gpt\nstart=2048,size={size // 512},type=U\n',
                   text=True, stdout=subprocess.DEVNULL, check=True)
    subprocess.run(['dd', 'if='+str(fat), 'of='+str(image), 'bs=1M', 'seek=1', 'conv=notrunc,sparse', 'status=none'], check=True)


def rescue_media(images, allowed_signers, output):
    """Build a separate USB image of the signed installation's independent EFI."""
    verify(images, allowed_signers)
    if output.exists() or output.is_symlink(): raise ValueError('Choose a new rescue image file')
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        work = Path(temp)
        tree = work/'EFI'
        (tree/'BOOT').mkdir(parents=True)
        subprocess.run(['mcopy','-i',str(images/'esp.img'),'::/EFI/Pantavisor/recoveryaa64.efi',
                        str(tree/'BOOT/BOOTAA64.EFI')], check=True)
        fat = work/'rescue.fat'
        _allocate(fat, max(128, (tree/'BOOT/BOOTAA64.EFI').stat().st_size // MIB + 32))
        subprocess.run(['mkfs.fat','-F','32','-n','PVRESCUE',str(fat)],check=True)
        subprocess.run(['mcopy','-i',str(fat),'-s',str(tree),'::/'],check=True)
        subprocess.run(['fsck.fat','-n',str(fat)],check=True)
        gpt_media(fat, output)
    output.chmod(0o600)
    return {'private': True, 'file': str(output), 'size': output.stat().st_size, 'sha256': digest(output)}


def _allocate(path, size_mib):
    with path.open('xb') as stream:
        path.chmod(0o600)
        stream.truncate(size_mib * MIB)


def partition_images(package, output, system_mib):
    """Only called on a freshly constructed native package. Also used by the VM test."""
    meta = load(package / 'installation.json')
    if meta['bootContract'] != 'emmc-generations-v2' or meta['profile'] != 'base' or meta['appStorage']:
        raise ValueError('Expected a new base generation without application storage')
    if not 1024 <= system_mib <= 65536:
        raise ValueError('System filesystem size must be 1024..65536 MiB')
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    esp = output / 'esp.img'
    system = output / 'system.img'
    fsid = meta['espUUID']
    if not re.fullmatch('[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}', fsid or ''):
        raise ValueError('FAT volume ID required')
    _allocate(esp, 512)
    subprocess.run(['mkfs.fat', '-F', '32', '-n', 'PANTAVISOR', '-i', fsid.replace('-', ''), str(esp)], check=True)
    with tempfile.TemporaryDirectory(dir=output) as temp:
        tree = Path(temp) / 'EFI'
        (tree / 'BOOT').mkdir(parents=True)
        shutil.copyfile(package / 'esp/EFI/ventuno/bootaa64.efi', tree / 'BOOT/BOOTAA64.EFI')
        (tree / 'Pantavisor').mkdir()
        shutil.copyfile(package / 'esp/EFI/ventuno/recoveryaa64.efi', tree / 'Pantavisor/recoveryaa64.efi')
        shutil.copytree(package / 'esp/EFI/generations', tree / 'generations')
        if meta['emulated']:
            shutil.copyfile(package / 'esp/EFI/ABPROBE.ID', tree / 'ABPROBE.ID')
        subprocess.run(['mcopy', '-i', str(esp), '-s', str(tree), '::/'], check=True)
    subprocess.run(['fsck.fat', '-n', str(esp)], check=True)
    seed = package / 'system'
    if system_mib * MIB < (seed / 'boot/pantavisor/pvstore.ext4').stat().st_size + 512 * MIB:
        raise ValueError('System filesystem needs at least 512 MiB beyond the store')
    _allocate(system, system_mib)
    subprocess.run(['mkfs.ext4', '-q', '-F', '-L', 'pv-system', '-U', meta['systemUUID'], '-E',
                    'root_owner=0:0,lazy_itable_init=0,lazy_journal_init=0', '-d', str(seed), str(system)], check=True)
    # mkfs -d preserves the builder's uid. The guard explicitly requires a
    # root-owned selector. Normalize all seed inodes, not just the root dir.
    commands = ''.join(f'set_inode_field /{p.relative_to(seed)} {field} 0\n'
                       for p in sorted(seed.rglob('*')) for field in ('uid', 'gid'))
    subprocess.run(['debugfs', '-w', '-f', '-', str(system)], input=commands, text=True,
                   check=True, stdout=subprocess.DEVNULL)
    subprocess.run(['e2fsck', '-fn', str(system)], check=True)
    return {p.name: {'size': p.stat().st_size, 'sha256': digest(p)} for p in (esp, system)}


def build(bundle, device_path, cid, modules, output, signing_key, system_mib=8192, store_mib=4096):
    device = load(device_path)
    public = verify_bundle(bundle)
    system_uuid = factory_inputs(public, device, cid)
    # This factory path promises later installation without a bootstrap flash.
    require_updater(bundle, public)
    output.mkdir(parents=True, mode=0o700, exist_ok=False)
    esp_id = secrets.token_hex(4).upper()
    esp_uuid = esp_id[:4] + '-' + esp_id[4:]
    render(bundle, device_path, output / 'state')
    package = output / 'installation'
    prepare(output / 'state', system_uuid, modules, package, esp_uuid=esp_uuid, size_mib=store_mib)
    meta = load(package / 'installation.json')
    images = output / 'images'
    files = partition_images(package, images, system_mib)
    manifest = {'schema': 1, 'kind': 'pantavisor-factory', 'private': True, 'platform': 'ventuno-q',
                'profile': 'base', 'bootContract': meta['bootContract'], 'version': public['version'],
                'cid': cid, 'systemUUID': system_uuid, 'espUUID': esp_uuid, 'installId': meta['installId'],
                'generation': meta['generation'], 'revision': meta['revision'], 'stateSha256': meta['stateSha256'],
                'sshHostPublicKey': load(output / 'state/device-state.json')['sshHostPublicKey'],
                'bundleSha256': digest(bundle / 'bundle.json'), 'ethernetMAC': device['ethernetMAC'], 'files': files}
    path = images / 'factory.json'
    path.write_bytes(canonical(manifest))
    subprocess.run(['ssh-keygen', '-Y', 'sign', '-n', NAMESPACE, '-f', str(signing_key), str(path)], check=True)
    return path


def verify(images, allowed_signers):
    manifest = images / 'factory.json'
    if not stat.S_ISREG(manifest.lstat().st_mode) or manifest.stat().st_size > 65536:
        raise ValueError('Expected a regular factory manifest')
    signed = manifest.read_bytes()
    subprocess.run(['ssh-keygen', '-Y', 'verify', '-I', 'factory', '-f', str(allowed_signers),
                    '-n', NAMESPACE, '-s', str(manifest) + '.sig'], input=signed, check=True,
                   stdout=subprocess.DEVNULL)
    meta = json.loads(signed)
    if (meta.get('schema') != 1 or meta.get('kind') != 'pantavisor-factory' or meta.get('profile') != 'base'
            or meta.get('platform') != 'ventuno-q' or meta.get('bootContract') != 'emmc-generations-v2'
            or meta.get('private') is not True or not re.fullmatch('[0-9a-f]{32}', meta['cid'])
            or set(meta['files']) != {'system.img', 'esp.img'}):
        raise ValueError('Invalid factory manifest')
    for name, info in meta['files'].items():
        path = images / name
        if not stat.S_ISREG(path.lstat().st_mode) or info['size'] != path.stat().st_size or info['size'] % MIB:
            raise ValueError('Invalid image: ' + name)
        if digest(path) != info['sha256']:
            raise ValueError('Image checksum mismatch: ' + name)
    if meta['files']['esp.img']['size'] != 512*MIB or not 1024*MIB <= meta['files']['system.img']['size'] <= 65536*MIB:
        raise ValueError('Unexpected partition image geometry')
    return meta
