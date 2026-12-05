"""System CLI: build BSP, consume components, render and qualify locally."""
import argparse
from pathlib import Path
import sys
from .model import ROOT, canonical, compose, load


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('build', help='Build only the System initramfs with KAS')
    p = commands.add_parser('package-bsp')
    p.add_argument('--deploy-dir', type=Path)
    p.add_argument('--output', type=Path, required=True)
    p = commands.add_parser('boot-tools', help='Fetch checksum-pinned public ARM64 GRUB modules')
    p.add_argument('--output', type=Path, required=True)
    p = commands.add_parser('compose')
    p.add_argument('--profile', choices=('base', 'k0s'), default='base')
    p.add_argument('--override', type=Path, action='append', default=[])
    p = commands.add_parser('assemble', help='Consume independently versioned local component exports')
    p.add_argument('--bsp', type=Path, required=True)
    p.add_argument('--core', type=Path, required=True)
    p.add_argument('--k0s', type=Path)
    p.add_argument('--profile', choices=('base', 'k0s'), default='base')
    p.add_argument('--override', type=Path, action='append', default=[])
    p.add_argument('--version', default=(ROOT / 'VERSION').read_text().strip())
    p.add_argument('--output', type=Path, required=True)
    p = commands.add_parser('verify')
    p.add_argument('path', type=Path)
    p = commands.add_parser('fetch-component')
    p.add_argument('--reference', required=True)
    p.add_argument('--output', type=Path, required=True)
    p = commands.add_parser('publish-component')
    p.add_argument('path', type=Path)
    p.add_argument('--registry', required=True)
    p = commands.add_parser('render')
    p.add_argument('--bundle', type=Path, required=True)
    p.add_argument('--device', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    p = commands.add_parser('native-package')
    p.add_argument('--state', type=Path, required=True)
    p.add_argument('--system-uuid', required=True)
    p.add_argument('--esp-uuid')
    p.add_argument('--grub-modules', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--emulated', action='store_true')
    p.add_argument('--store-mib', type=int, default=4096)
    p = commands.add_parser('factory-kit', help='Make a signed public Release asset from a clean base-only bundle')
    p.add_argument('--bundle', type=Path, required=True)
    p.add_argument('--signing-key', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    p = commands.add_parser('factory-image', help='Personalize and sign base-only eMMC partition images (files only)')
    p.add_argument('--bundle', type=Path, required=True)
    p.add_argument('--device', type=Path, required=True)
    p.add_argument('--cid', required=True, help='CID of the target eMMC')
    p.add_argument('--grub-modules', type=Path, required=True)
    p.add_argument('--signing-key', type=Path, required=True)
    p.add_argument('--store-mib', type=int, default=4096)
    p.add_argument('--system-mib', type=int, default=8192)
    p.add_argument('--output', type=Path, required=True)
    p = commands.add_parser('factory-rescue-media', help='Create a standalone private GPT/FAT USB rescue image (new file only)')
    p.add_argument('--images', type=Path, required=True)
    p.add_argument('--allowed-signers', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    p = commands.add_parser('factory-verify', help='Verify signed private partition images on the workstation')
    p.add_argument('--images', type=Path, required=True)
    p.add_argument('--allowed-signers', type=Path, required=True)
    def transport(parser):
        parser.add_argument('--host', required=True)
        parser.add_argument('--port', type=int, default=2222)
        parser.add_argument('--ssh-key', type=Path, required=True)
        parser.add_argument('--known-hosts', type=Path, required=True)
    p = commands.add_parser('factory-flash', help='Check a signed package and the RAM-rescue target; --apply writes only p71 then p69')
    p.add_argument('--images', type=Path, required=True)
    p.add_argument('--allowed-signers', type=Path, required=True)
    p.add_argument('--expect-cid', required=True)
    p.add_argument('--apply', action='store_true')
    p.add_argument('--output', type=Path, required=True, help='New host-side receipt file')
    transport(p)
    p = commands.add_parser('app-storage-init', help='Check, or initialize with --apply, empty ext4 on the named NVMe in rescue')
    p.add_argument('--device', type=Path, required=True)
    p.add_argument('--partition', required=True)
    p.add_argument('--apply', action='store_true')
    transport(p)
    p = commands.add_parser('add-k0s', help='Prepare base → k0s from a private snapshot; never flash or reboot')
    p.add_argument('--installed-state', type=Path, required=True)
    p.add_argument('--bundle', type=Path, required=True, help='Target v2 k0s bundle with identical Core')
    p.add_argument('--replace-bsp', action='store_true', help='Accept a reviewed change of BSP export or locally customized initramfs')
    p.add_argument('--device', type=Path, required=True, help='Same device plus provisioned appStorage')
    p.add_argument('--installation', type=Path, required=True)
    p.add_argument('--expected-generation', required=True)
    p.add_argument('--revision', required=True)
    p.add_argument('--grub-modules', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    p = commands.add_parser('component-revision', help='Prepare a simple app addition or same-contract rootfs replacement')
    p.add_argument('--installed-state', type=Path, required=True)
    p.add_argument('--component', type=Path, required=True)
    p.add_argument('--previous-component', type=Path)
    p.add_argument('--revision', required=True)
    p.add_argument('--output', type=Path, required=True)
    p = commands.add_parser('revision-stage', help='Stage a rootfs-only revision in Pantavisor; activation is separate')
    p.add_argument('--package', type=Path, required=True)
    transport(p)
    p = commands.add_parser('generation-update-package', help='Build a private update for an existing v2 installation')
    p.add_argument('--state', type=Path, required=True)
    p.add_argument('--installation', type=Path, required=True)
    p.add_argument('--expected-generation', required=True)
    p.add_argument('--expected-revision', required=True)
    p.add_argument('--expected-state', type=Path, required=True)
    p.add_argument('--grub-modules', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    p = commands.add_parser('generation-update', help='Upload and stage through Core SSH; reboot is separate')
    p.add_argument('--package', type=Path, required=True)
    transport(p)
    p.add_argument('--output', type=Path, required=True)
    p = commands.add_parser('native-test', help='QEMU only: no board connection')
    p.add_argument('--package', type=Path, required=True)
    p.add_argument('--ssh-key', type=Path, required=True)
    p.add_argument('--state', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--scenario', action='append')
    p = commands.add_parser('integration', help='Isolated local base/k0s VM with ephemeral inputs')
    p.add_argument('--bundle', type=Path, required=True)
    p.add_argument('--grub-modules', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--scenario', action='append')
    commands.add_parser('check')
    p = commands.add_parser('diagnostics', help='Read-only board sampling over SSH')
    p.add_argument('--host', required=True)
    p.add_argument('--port', type=int, default=2222)
    p.add_argument('--ssh-key', type=Path, required=True)
    p.add_argument('--known-hosts', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--samples', type=int, default=60)
    p.add_argument('--interval', type=int, default=10)
    args = parser.parse_args()
    (ROOT / 'artifacts').mkdir(exist_ok=True)
    if args.command == 'build':
        from .build import run_build
        run_build()
    elif args.command == 'package-bsp':
        from .build import package_bsp
        print(package_bsp(args.output, args.deploy_dir))
    elif args.command == 'boot-tools':
        from .build import boot_tools
        print(boot_tools(args.output))
    elif args.command == 'compose':
        sys.stdout.buffer.write(canonical(compose(args.profile, overrides=args.override)))
    elif args.command == 'assemble':
        from .components import assemble
        print(assemble(args.bsp, args.core, args.k0s, args.output, args.version, args.profile, args.override))
    elif args.command == 'verify':
        from .components import verify_bundle, verify_component
        metadata = verify_bundle(args.path) if (args.path / 'bundle.json').exists() else verify_component(args.path)
        print('PASS:', metadata['kind'], metadata['version'])
    elif args.command == 'fetch-component':
        from .fetch import fetch
        print(fetch(args.reference, args.output))
    elif args.command == 'publish-component':
        from .publish import publish
        print(publish(args.path, args.registry))
    elif args.command == 'render':
        from .render import render
        print(render(args.bundle, args.device, args.output))
    elif args.command == 'native-package':
        from .native import prepare
        print(prepare(args.state, args.system_uuid, args.grub_modules, args.output,
                      emulated=args.emulated, size_mib=args.store_mib, esp_uuid=args.esp_uuid))
    elif args.command == 'native-test':
        from .native_test import SCENARIOS, qualify
        qualify(args.package, args.ssh_key, load(args.state / 'device-state.json')['sshHostPublicKey'],
                args.output, scenarios=args.scenario or SCENARIOS)
    elif args.command == 'generation-update-package':
        from .generation_update import prepare
        print(prepare(args.state, args.installation, args.expected_generation, args.expected_revision,
                      args.expected_state, args.grub_modules, args.output))
    elif args.command == 'factory-kit':
        from .factory import release_kit
        print(release_kit(args.bundle, args.signing_key, args.output))
    elif args.command == 'factory-image':
        from .factory import build
        print(build(args.bundle, args.device, args.cid, args.grub_modules, args.output, args.signing_key,
                    args.system_mib, args.store_mib))
    elif args.command == 'add-k0s':
        from .postinstall import add_k0s
        print(add_k0s(args.installed_state, args.bundle, args.device, args.installation, args.expected_generation,
                      args.revision, args.grub_modules, args.output, replace_bsp=args.replace_bsp))
    elif args.command == 'factory-rescue-media':
        from .factory import rescue_media
        print(canonical(rescue_media(args.images, args.allowed_signers, args.output)).decode(), end='')
    elif args.command == 'factory-verify':
        from .factory import verify
        meta = verify(args.images, args.allowed_signers)
        print(canonical({k: meta[k] for k in ('platform', 'version', 'profile', 'generation', 'files')}).decode(), end='')
    elif args.command == 'component-revision':
        from .postinstall import component_revision
        print(component_revision(args.installed_state, args.component, args.revision, args.output, args.previous_component))
    elif args.command in ('generation-update', 'revision-stage', 'factory-flash', 'app-storage-init'):
        import subprocess
        from .generation_update import deliver
        from .factory_flash import flash, ssh_transport
        ssh = ssh_transport(args.host, args.port, args.ssh_key, args.known_hosts)
        def request(command, data=None, timeout=30):
            return subprocess.run(ssh + [command], input=data, capture_output=True, timeout=timeout)
        if args.command == 'factory-flash':
            print(canonical(flash(args.images, args.allowed_signers, ssh, args.expect_cid, args.apply, args.output)).decode(), end='')
            return
        if args.command == 'app-storage-init':
            from .app_storage import provision
            print(provision(load(args.device)['appStorage'], args.partition, args.apply, ssh))
            return
        if args.command == 'revision-stage':
            from .postinstall import stage_revision
            print(canonical(stage_revision(args.package, request)).decode(), end='')
            return
        if args.output.exists(): raise ValueError('Result output already exists')
        result = deliver(args.package, request)
        args.output.write_bytes(canonical(result))
        print(canonical(result).decode(), end='')
    elif args.command == 'check':
        from .checks import check
        check()
    elif args.command == 'integration':
        from .integration import integration
        integration(args.bundle, args.grub_modules, args.output, args.scenario)
    elif args.command == 'diagnostics':
        from .diagnostics import collect
        print(collect(args.host, args.port, args.ssh_key, args.known_hosts, args.output, args.samples, args.interval))


if __name__ == '__main__':
    try: main()
    except (ValueError, RuntimeError, KeyError, FileNotFoundError) as error: raise SystemExit(str(error)) from error
