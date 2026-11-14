"""Functional checks performed through Core's kubectl, before and after reboot."""
import json
import copy
import hashlib
import shlex
import subprocess
import time
import uuid

IMAGE = 'docker.io/library/busybox@sha256:bdf57e528e45e4433820e045b29b4597825a1c9e38353532d90a01445013f82e'
KUBECTL_BASE = 'kubectl --kubeconfig=/k0s-access/admin.conf '
KUBECTL = KUBECTL_BASE + '--request-timeout=10s '


def resources(name):
    labels = {'app': name}
    volume = {'name': 'data', 'persistentVolumeClaim': {'claimName': 'data'}}
    container = {'name': 'server', 'image': IMAGE, 'command': ['sh', '-ec',
        'mkdir -p /data/www; test -f /data/www/index.html || echo ' + name + ' > /data/www/index.html; exec httpd -f -p 8080 -h /data/www'],
        'volumeMounts': [{'name': 'data', 'mountPath': '/data'}]}
    return {'apiVersion': 'v1', 'kind': 'List', 'items': [
        {'apiVersion': 'v1', 'kind': 'Namespace', 'metadata': {'name': name}},
        {'apiVersion': 'v1', 'kind': 'PersistentVolume', 'metadata': {'name': name}, 'spec': {
            'capacity': {'storage': '32Mi'}, 'accessModes': ['ReadWriteOnce'], 'storageClassName': '',
            'persistentVolumeReclaimPolicy': 'Retain', 'hostPath': {'path': '/data/qualification/' + name, 'type': 'DirectoryOrCreate'}}},
        {'apiVersion': 'v1', 'kind': 'PersistentVolumeClaim', 'metadata': {'name': 'data', 'namespace': name}, 'spec': {
            'accessModes': ['ReadWriteOnce'], 'storageClassName': '', 'volumeName': name,
            'resources': {'requests': {'storage': '32Mi'}}}},
        {'apiVersion': 'apps/v1', 'kind': 'Deployment', 'metadata': {'name': 'server', 'namespace': name}, 'spec': {
            'replicas': 1, 'selector': {'matchLabels': labels}, 'template': {'metadata': {'labels': labels},
            'spec': {'containers': [container], 'volumes': [volume]}}}},
        {'apiVersion': 'v1', 'kind': 'Service', 'metadata': {'name': 'server', 'namespace': name}, 'spec': {
            'selector': labels, 'ports': [{'port': 8080, 'targetPort': 8080}]}},
        {'apiVersion': 'v1', 'kind': 'Pod', 'metadata': {'name': 'client', 'namespace': name}, 'spec': {
            'containers': [{'name': 'client', 'image': IMAGE, 'command': ['sleep', '86400']}]}}
    ]}


def apply_fixture(request, process, payload, seconds=300):
    # Reapply the same named resources after transient API/SSH timeouts. Keep
    # kubectl's schema validation enabled and fail immediately on other errors.
    # OpenAPI discovery is heavier than readiness probes in an emulated VM.
    command = 'printf %s ' + shlex.quote(payload) + ' | ' + KUBECTL_BASE + '--request-timeout=60s apply -f -'
    deadline = time.monotonic() + seconds
    last_error = 'No API response'
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError('QEMU exited during cluster fixture creation')
        try:
            result = request(command, timeout=min(75, max(1, deadline - time.monotonic())))
            if result.returncode == 0:
                return
            last_error = result.stderr
            if not any(reason in last_error for reason in (
                    'context deadline exceeded', 'i/o timeout', 'TLS handshake timeout',
                    'Client.Timeout exceeded while awaiting headers')):
                raise RuntimeError('Cluster fixture creation failed: ' + last_error)
        except subprocess.TimeoutExpired:
            last_error = 'SSH command timed out while applying cluster fixture'
        time.sleep(2)
    raise RuntimeError('Cluster fixture creation timed out: ' + last_error)


def start(request, wait, process):
    wait(process, KUBECTL + 'get --raw=/readyz', 'ok', seconds=900)
    wait(process, KUBECTL + 'wait --for=condition=Ready nodes --all --timeout=5s', 'condition met', seconds=900)
    name = 'qualification-' + uuid.uuid4().hex[:12]
    payload = json.dumps(resources(name))
    apply_fixture(request, process, payload)
    check(request, wait, process, name)
    # Replace the initial token with a unique persisted value; an empty volume
    # after reboot must not pass merely because the server recreated its data.
    result = request(KUBECTL + '-n ' + name + ' exec deployment/server -- sh -c ' +
                     shlex.quote('echo persisted-' + name + ' > /data/www/index.html; sync'))
    if result.returncode: raise RuntimeError('Cannot write persistence token')
    return name


def check(request, wait, process, name, persisted=False):
    prefix = KUBECTL + '-n ' + name + ' '
    wait(process, prefix + 'wait --for=condition=Available deployment/server --timeout=5s', 'condition met', seconds=900)
    wait(process, prefix + 'wait --for=condition=Ready pod/client --timeout=5s', 'condition met', seconds=900)
    token = ('persisted-' if persisted else '') + name
    # DNS + service routing + cross-pod traffic + persistent volume contents.
    return wait(process, prefix + 'exec client -- wget -qO- -T 5 http://server.' + name + '.svc.cluster.local:8080', token, seconds=300)


def cleanup(request, name):
    result = request(KUBECTL + 'delete namespace ' + name + ' --wait=false && ' + KUBECTL + 'delete pv ' + name + ' --wait=false')
    if result.returncode: raise RuntimeError('Cluster fixture cleanup failed: ' + result.stderr)


def native_ready(request, process, seconds=900):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError('QEMU exited before native k0s readiness')
        try:
            result = request('pvcontrol containers ls')
            if result.returncode == 0:
                containers = json.loads(result.stdout)
                if any(item.get('name') == 'k0s' and item.get('status') == 'READY' and
                       item.get('status_goal') == 'READY' for item in containers):
                    return
        except subprocess.TimeoutExpired:
            pass
        time.sleep(2)
    raise RuntimeError('Pantavisor did not observe native k0s READY')


def qualify_readiness_rollback(request, wait, process):
    """VM-only fault injection: an unready k0s must roll back without an operator."""
    native_ready(request, process)
    wait(process, "awk -F= '/^elapsed=/ {if ($2 >= 130) print \"BOOT_STABLE\"}' /trial-status/guard.status",
         'BOOT_STABLE', seconds=180)

    def checked(command):
        result = request(command)
        if result.returncode:
            raise RuntimeError('Readiness rollback fixture: ' + result.stderr)
        return result.stdout

    before = checked('cat /pantavisor/device-meta/pantavisor.revision').strip().strip('"')
    boot = checked('cat /proc/sys/kernel/random/boot_id').strip()
    original = json.loads(checked('pvcontrol steps get current'))
    if original['k0s/run.json']['status_goal'] != 'READY':
        raise ValueError('Rollback fixture requires native readiness contract')
    config = checked('pvcontrol objects get ' + original['k0s/lxc.container.conf'])
    if hashlib.sha256(config.encode()).hexdigest() != original['k0s/lxc.container.conf']:
        raise ValueError('Readiness fixture configuration integrity failure')
    lines = config.splitlines(keepends=True)
    matches = [i for i, line in enumerate(lines) if line.startswith('lxc.init.cmd = ')]
    if len(matches) != 1:
        raise ValueError('Expected one k0s entrypoint')
    lines[matches[0]] = 'lxc.init.cmd = /usr/sbin/init.lxc.static --name k0s -- /bin/sleep 3600\n'
    broken = ''.join(lines)
    digest = hashlib.sha256(broken.encode()).hexdigest()
    target = 'locals/qualification-k0s-unready-' + uuid.uuid4().hex[:12]
    candidate = copy.deepcopy(original)
    candidate['k0s/lxc.container.conf'] = digest
    # Shorten only the injected faulty revision; the actual candidate keeps its
    # production readiness budget. Failure must come from Pantavisor's goal.
    group = candidate['k0s/run.json']['group']
    for entry in candidate['device.json']['groups']:
        if entry['name'] == group:
            entry['timeout'] = 20
    checked('printf %s ' + shlex.quote(broken) + ' > /tmp/k0s-unready.conf && '
            'pvcontrol objects put /tmp/k0s-unready.conf ' + digest)
    checked('printf %s ' + shlex.quote(json.dumps(candidate)) + ' > /tmp/k0s-unready.json && '
            'pvcontrol steps put /tmp/k0s-unready.json ' + target)
    # This is intentionally the only activation. No host-driven fallback command
    # is issued, so recovery proves the runtime's native rollback behavior.
    try:
        checked('pvcontrol cmd run ' + target)
    except subprocess.TimeoutExpired:
        pass
    deadline = time.monotonic() + 900
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError('QEMU exited during native k0s rollback')
        try:
            result = request('pvcontrol steps show-progress ' + target)
            if result.returncode == 0:
                progress = json.loads(result.stdout)
                revision = request('cat /pantavisor/device-meta/pantavisor.revision')
                current_boot = request('cat /proc/sys/kernel/random/boot_id')
                if (progress.get('status') == 'ERROR' and revision.returncode == 0 and
                        revision.stdout.strip().strip('"') == before and current_boot.returncode == 0 and
                        current_boot.stdout.strip() != boot):
                    if json.loads(checked('pvcontrol steps get current')) != original:
                        raise RuntimeError('Rollback selected a different state')
                    native_ready(request, process)
                    wait(process, KUBECTL + 'get --raw=/readyz', 'ok', seconds=900)
                    wait(process, "awk -F= '/^elapsed=/ {if ($2 >= 130) print \"BOOT_STABLE\"}' /trial-status/guard.status",
                         'BOOT_STABLE', seconds=180)
                    return {'failedRevision': target, 'status': progress['status'],
                            'previousRevision': before, 'bootChanged': True, 'nativeReady': True}
        except subprocess.TimeoutExpired:
            pass
        time.sleep(2)
    raise RuntimeError('Native k0s readiness rollback was not observed')
