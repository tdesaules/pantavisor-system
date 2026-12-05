"""Flash exactly two existing GPT partitions from a pinned, RAM-rescue SSH session."""
import os
import re
import secrets
import shlex
import subprocess
from .factory import MIB, verify
from .model import ROOT, canonical, load

LAYOUT = ROOT / 'boards/ventuno-q/factory.json'


def ssh_transport(host, port, key, known_hosts):
    if not host or host.startswith('-') or not re.fullmatch(r'[\w.:%@\[\]-]+', host) or not 1 <= port <= 65535:
        raise ValueError('Invalid SSH host or port')
    return ['ssh', '-F', '/dev/null', '-T', '-i', str(key), '-p', str(port), '-o', 'BatchMode=yes',
            '-o', 'IdentitiesOnly=yes', '-o', 'StrictHostKeyChecking=yes', '-o', 'ConnectTimeout=5',
            '-o', 'GlobalKnownHostsFile=/dev/null', '-o', 'UserKnownHostsFile=' + str(known_hosts), host]


def preflight(meta):
    layout = load(LAYOUT)
    if not re.fullmatch('[a-f0-9]{32}', meta['cid']): raise ValueError('Invalid target CID')
    disk = layout['disk']
    checks = [
        'set -eu', 'export PATH=/usr/sbin:/usr/bin:/sbin:/bin', 'test -f /run/ventuno-recovery',
        'test "$(id -u)" = 0',
        f"tr '\\000' '\\n' </proc/device-tree/compatible | grep -Fxq {shlex.quote(layout['boardCompatible'])}",
        f'test "$(cat /sys/class/block/{disk}/device/cid)" = {meta["cid"]}',
        f'test "$(cat /sys/class/block/{disk}/device/type)" = MMC',
        f'test "$(blkid -p -s PTTYPE -o value /dev/{disk})" = gpt',
        # An independent rescue must not have a file-backed store or an fs on
        # this disk in use. Check major:minor, not mount-source aliases.
        'test ! -e /sys/class/block/loop32/loop/backing_file',
        'test "$(wc -l < /proc/swaps)" -eq 1',
    ]
    for role, part in layout['partitions'].items():
        number = part['number']
        node = f'{disk}p{number}'
        sysfs = '/sys/class/block/' + node
        dev = '/dev/' + node
        checks += [f'test -b {dev}', f'test "$(cat {sysfs}/partition)" = {number}',
                   f'test "$(readlink -f {sysfs})" = "$(readlink -f /sys/class/block/{disk})/{node}"',
                   f'test "$(cat {sysfs}/ro)" = 0', f'test -z "$(ls -A {sysfs}/holders)"',
                   f'test "$(blkid -p -s PART_ENTRY_NAME -o value {dev})" = {part["name"]}',
                   f'test "$(blkid -p -s PART_ENTRY_TYPE -o value {dev})" = {part["type"]}',
                   f'test "$(blockdev --getsize64 {dev})" -ge {meta["files"][role + ".img"]["size"]}',
                   f'''awk -v d="$(cat {sysfs}/dev)" '$3==d {{ busy=1 }} END {{ exit busy }}' /proc/self/mountinfo''']
    return '\n'.join(checks) + '\n'


def program(images, meta, ssh, apply, progress=lambda _: None):
    """Preflight both targets before any write. Read back the system before touching EFI."""
    layout = load(LAYOUT)
    checks = preflight(meta)
    subprocess.run(ssh + [checks], stdin=subprocess.DEVNULL, check=True)
    order = ['system', 'esp']
    report = {'cid': meta['cid'], 'installId': meta['installId'], 'generation': meta['generation'],
              'targets': ['/dev/' + layout['disk'] + 'p' + str(layout['partitions'][r]['number']) for r in order],
              'written': [], 'mode': 'apply' if apply else 'plan'}
    if not apply: return report
    lock = '/run/pantavisor-factory.lock'
    token = secrets.token_hex(16)
    subprocess.run(ssh + [checks + f'set -C; umask 077; echo {token} > {lock}'], check=True, stdin=subprocess.DEVNULL)
    try:
        for role, target in zip(order, report['targets']):
            image = images / (role + '.img')
            info = meta['files'][image.name]
            progress(dict(report, state='writing', inProgress=target))
            command = checks + f'test "$(cat {lock})" = {token}\ngzip -dc > {target}\nsync'
            with image.open('rb') as stream, subprocess.Popen(['gzip', '-1c'], stdin=stream, stdout=subprocess.PIPE) as compressor:
                try:
                    subprocess.run(ssh + [command], stdin=compressor.stdout, check=True)
                finally:
                    compressor.stdout.close()
                if compressor.wait(): raise RuntimeError('Image transport failed: ' + role)
            actual = subprocess.check_output(ssh + [f'dd if={target} bs=1048576 count={info["size"]//MIB} | sha256sum'],
                                             stdin=subprocess.DEVNULL, text=True)
            if actual.split()[0] != info['sha256']:
                raise RuntimeError(f'{role} readback failed; stay in rescue and inspect both targets')
            report['written'].append({'partition': target, **info})
            progress(dict(report, state='read-back', inProgress=None))
    finally:
        subprocess.run(ssh + [f'test "$(cat {lock})" = {token} && rm {lock}'], stdin=subprocess.DEVNULL, check=True)
    return report


def flash(images, allowed_signers, ssh, expected_cid, apply, receipt):
    meta = verify(images, allowed_signers)
    if expected_cid != meta['cid']:
        raise ValueError("Operator's eMMC CID does not match the signed package")
    # Reserve the local evidence file before any remote write. On a
    # disconnect it retains the last verified partition and uncertain target.
    with receipt.open('xb') as stream:
        def persist(value):
            stream.seek(0)
            stream.write(canonical(value))
            stream.truncate()
            stream.flush()
            os.fsync(stream.fileno())
        persist({'cid': expected_cid, 'state': 'checking', 'written': []})
        report = program(images, meta, ssh, apply, persist)
        persist(dict(report, state='complete'))
    return report
