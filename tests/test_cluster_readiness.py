import unittest
import json
import subprocess
from unittest.mock import Mock, patch
from tools.pvbuild import cluster_test
from tools.pvbuild.render import cluster_readiness


class ClusterReadinessTests(unittest.TestCase):
    def test_vm_check_rejects_started_then_accepts_native_ready(self):
        replies = [subprocess.CompletedProcess([], 0, json.dumps([{'name': 'k0s', 'status': state, 'status_goal': 'READY'}]), '')
                   for state in ('STARTED', 'READY')]
        request = Mock(side_effect=replies)
        with patch.object(cluster_test.time, 'monotonic', return_value=0), patch.object(cluster_test.time, 'sleep'):
            cluster_test.native_ready(request, Mock(poll=Mock(return_value=None)))
        self.assertEqual(request.call_count, 2)

    def test_vm_check_does_not_accept_legacy_goal(self):
        request = Mock(return_value=subprocess.CompletedProcess([], 0, '[{"name":"k0s","status":"READY","status_goal":"STARTED"}]', ''))
        with patch.object(cluster_test.time, 'monotonic', side_effect=[0, 0, 901]), \
                patch.object(cluster_test.time, 'sleep'), self.assertRaisesRegex(RuntimeError, 'native k0s READY'):
            cluster_test.native_ready(request, Mock(poll=Mock(return_value=None)))

    def test_published_legacy_components_do_not_claim_native_readiness(self):
        self.assertEqual(cluster_readiness({}), ('STARTED', 60, {}))

    def test_supported_contract_requires_ready_and_enables_signal(self):
        contract = {'readinessSignal': {'type': 'pantavisor-ready-v1', 'timeoutSeconds': 900}}
        goal, timeout, env = cluster_readiness(contract)
        self.assertEqual((goal, timeout, env), ('READY', 900, {'K0S_PANTAVISOR_READY': 1}))

    def test_unknown_contract_fails_closed(self):
        with self.assertRaises(ValueError):
            cluster_readiness({'readinessSignal': {}})
