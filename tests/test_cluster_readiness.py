import unittest
from tools.pvbuild.render import cluster_readiness


class ClusterReadinessTests(unittest.TestCase):
    def test_published_legacy_components_do_not_claim_native_readiness(self):
        self.assertEqual(cluster_readiness({}, {}), ('STARTED', 60, '', {}))

    def test_supported_contract_requires_ready_and_enables_signal(self):
        contract = {'readinessSignal': {'type': 'pantavisor-ready-v1', 'timeoutSeconds': 900}}
        goal, timeout, mount, env = cluster_readiness(contract, {'signalSocketSource': '/run/pantavisor/pv/pv-ctrl'})
        self.assertEqual((goal, timeout, env), ('READY', 900, {'K0S_PANTAVISOR_READY': 1}))
        self.assertIn('pantavisor/pv-ctrl none bind,ro,create=file', mount)
        self.assertNotIn('mgmt', mount)

    def test_unknown_contract_and_invalid_source_fail_closed(self):
        contract = {'readinessSignal': {'type': 'pantavisor-ready-v1', 'timeoutSeconds': 900}}
        with self.assertRaises(ValueError):
            cluster_readiness({'readinessSignal': {}}, {})
        for path in ('', 'relative', '/run/../secret', '/socket extra-option'):
            with self.subTest(path=path), self.assertRaises(ValueError):
                cluster_readiness(contract, {'signalSocketSource': path})
