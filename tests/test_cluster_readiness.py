import unittest
from tools.pvbuild.render import cluster_readiness


class ClusterReadinessTests(unittest.TestCase):
    def test_published_legacy_components_do_not_claim_native_readiness(self):
        self.assertEqual(cluster_readiness({}), ('STARTED', 60, {}))

    def test_supported_contract_requires_ready_and_enables_signal(self):
        contract = {'readinessSignal': {'type': 'pantavisor-ready-v1', 'timeoutSeconds': 900}}
        goal, timeout, env = cluster_readiness(contract)
        self.assertEqual((goal, timeout, env), ('READY', 900, {'K0S_PANTAVISOR_READY': 1}))

    def test_unknown_contract_fails_closed(self):
        with self.assertRaises(ValueError):
            cluster_readiness({'readinessSignal': {}})
