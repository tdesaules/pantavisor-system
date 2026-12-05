import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock

from tools.pvbuild.model import canonical, digest
from tools.pvbuild.postinstall import component_revision, merge_k0s, stage_revision
import test_components


class PostinstallTests(unittest.TestCase):
    def test_merge_keeps_other_apps_and_rejects_key_rotation(self):
        old = {'#spec': 'v1', 'core/run.json': {}, 'bsp/run.json': {}, 'core/root.squashfs': 'root',
               'sensor/run.json': {'custom': True}, 'device.json': {'groups': [{'name': 'root'}, {'name': 'app-sensor'}]},
               '_config/core/ssh-key': 'existing'}
        new = {**old, 'device.json': {'groups': [{'name':'root'}, {'name':'app'}]}, 'k0s/run.json': {'roles':['nobody']}}
        del new['sensor/run.json']
        state = merge_k0s(old, new)
        self.assertIn('sensor/run.json', state)
        self.assertEqual([x['name'] for x in state['device.json']['groups']], ['root','app-sensor','app'])
        self.assertNotIn('k0s/run.json', old)
        new['_config/core/ssh-key'] = 'new'
        with self.assertRaisesRegex(ValueError, 'configuration changed'): merge_k0s(old, new)

    def test_simple_app_delta_preserves_baseline_and_has_no_mgmt_role(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            directory = root/'installed'
            (directory/'objects').mkdir(parents=True)
            state = {'core/run.json': {'roles':['mgmt']}, 'bsp/run.json': {}, 'device.json': {'groups':[{'name':'root'}]}}
            (directory/'state.json').write_bytes(canonical(state))
            (directory/'device-state.json').write_bytes(canonical({'revision':'locals/old','components':{},
                'composition': {'architecture':'arm64','containers':{}}, 'stateSha256':digest(directory/'state.json')}))
            fixture = test_components.ComponentsTests()
            comp = fixture.component(root,'sensor',abi='pantavisor-app-v1')
            component_revision(directory, comp, 'locals/sensor-1', root/'change')
            update = root/'change/update'
            new = json.loads((update/'state.json').read_text())
            self.assertEqual(new['core/run.json'], state['core/run.json'])
            self.assertEqual(new['sensor/run.json']['roles'], ['nobody'])
            self.assertTrue((update/'objects'/new['sensor/root.squashfs']).is_file())
            self.assertEqual(json.loads((directory/'state.json').read_text()), state)
            with self.assertRaisesRegex(ValueError, 'Existing'):
                component_revision(root/'change/state', comp, 'locals/conflict', root/'conflict')
            request = Mock(return_value=subprocess.CompletedProcess([],0,b'{}',b''))
            with self.assertRaisesRegex(ValueError,'baseline'): stage_revision(update,request)
            self.assertFalse(any('put' in str(call) for call in request.call_args_list))

    def test_staged_application_cannot_change_bsp(self):
        with tempfile.TemporaryDirectory() as temp:
            d = Path(temp)
            old = {'bsp/run.json': {'linux':'kernel'}}
            (d/'old').write_bytes(canonical(old))
            (d/'state.json').write_bytes(canonical({'bsp/run.json': {'linux':'different'}}))
            (d/'revision.json').write_bytes(canonical({'schema':1,'kind':'application-revision','revision':'locals/new',
                'expectedRevision':'locals/old','expectedStateSha256':digest(d/'old'),'stateSha256':digest(d/'state.json')}))
            def request(cmd, **kw):
                return subprocess.CompletedProcess([],0,canonical(old) if cmd.endswith('get current') else b'locals/old',b'')
            with self.assertRaisesRegex(ValueError,'Changed BSP'): stage_revision(d,request)
