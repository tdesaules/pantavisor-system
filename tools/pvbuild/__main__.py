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
    p.add_argument('--host', required=True)
    p.add_argument('--port', type=int, default=2222)
    p.add_argument('--ssh-key', type=Path, required=True)
    p.add_argument('--known-hosts', type=Path, required=True)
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
    elif args.command == 'generation-update':
        import subprocess
        from .generation_update import deliver
        if args.host.startswith('-') or not args.host or any(c.isspace() for c in args.host):
            raise ValueError('Invalid SSH host')
        if not 1 <= args.port <= 65535: raise ValueError('Invalid SSH port')
        ssh = ['ssh', '-F', '/dev/null', '-i', str(args.ssh_key), '-p', str(args.port),
               '-o', 'BatchMode=yes', '-o', 'IdentitiesOnly=yes', '-o', 'StrictHostKeyChecking=yes',
               '-o', 'ConnectTimeout=5', '-o', 'UserKnownHostsFile=' + str(args.known_hosts), args.host]
        def request(command, data=None, timeout=30):
            return subprocess.run(ssh + [command], input=data, capture_output=True, timeout=timeout)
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
