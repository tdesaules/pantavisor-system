"""Initialize the Pantavisor layout on an existing, empty ext4 NVMe partition."""
import re
import subprocess
import uuid


def provision(storage, partition, apply, ssh):
    match = re.fullmatch(r'(/dev/(nvme[0-9]+)n[0-9]+p[1-9][0-9]*)', partition)
    if not match or not re.fullmatch('[a-zA-Z0-9_-]+', storage['serial']):
        raise ValueError('Expected an NVMe partition and its exact controller serial')
    expected = str(uuid.UUID(storage['uuid']))
    partuuid = str(uuid.UUID(storage['partuuid']))
    # Create no partition, filesystem, PKI or workload on behalf of the caller.
    # Run in RAM rescue, where no live kubelet consumes this disk. Bind by UUID,
    # PARTUUID and controller serial exactly as the runtime does.
    script = f'''set -eu
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
test -f /run/ventuno-recovery && test "$(id -u)" = 0 || exit 2
test -b {partition}
read -r serial < /sys/class/nvme/{match[2]}/serial
test "$serial" = {storage['serial']}
test "$(blkid -p -s UUID -o value {partition})" = {expected}
test "$(blkid -p -s PART_ENTRY_UUID -o value {partition})" = {partuuid}
test "$(blkid -p -s TYPE -o value {partition})" = ext4
awk -v d="$(cat /sys/class/block/{partition.split('/')[-1]}/dev)" '$3==d {{ busy=1 }} END {{ exit busy }}' /proc/self/mountinfo
test -z "$(ls -A /sys/class/block/{partition.split('/')[-1]}/holders)"
test "$(wc -l < /proc/swaps)" -eq 1
mkdir -p /mnt/pv-provision
mount -t ext4 -o ro,noload,nosuid,nodev {partition} /mnt/pv-provision
trap 'cd /; umount /mnt/pv-provision' EXIT
cd /mnt/pv-provision
if [ -e .ventuno-app-storage ]; then
    test ! -L .ventuno-app-storage
    test "$(cat .ventuno-app-storage)" = "ventuno-appdata-v1 {expected}"
    for d in perm perm/k0s perm/k0s/data perm/k0s/workloads perm/k0s/access perm/k0s/log; do
        test -d "$d" && test ! -L "$d" || exit 3
    done
    cd /
    echo already-provisioned
    exit 0
fi
test -z "$(ls -A | grep -vx lost+found || :)"
cd /
'''
    if apply:
        script += f'''umount /mnt/pv-provision
trap - EXIT
mount -t ext4 -o nosuid,nodev {partition} /mnt/pv-provision
trap 'cd /; umount /mnt/pv-provision' EXIT
cd /mnt/pv-provision
test -z "$(ls -A | grep -vx lost+found || :)"
umask 077
mkdir -p perm/k0s/data perm/k0s/workloads perm/k0s/access perm/k0s/log
printf 'ventuno-appdata-v1 %s\\n' {expected} > .ventuno-app-storage
cd /
sync
echo provisioned
'''
    else:
        script += 'echo empty-ext4-plan\n'
    return subprocess.check_output(ssh + [script], text=True, stdin=subprocess.DEVNULL).strip()
