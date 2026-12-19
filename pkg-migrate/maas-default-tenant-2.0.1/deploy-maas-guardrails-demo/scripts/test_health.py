"""Offline tests for the actual management gate, metadata and rollout checks."""
import contextlib
import io
import types
import unittest
from copy import deepcopy
from unittest import mock

import migrate as m
import retire as r
import test_migrate as fixtures


class GateTest(unittest.TestCase):
    def setUp(self):
        self.sim = fixtures.baseline()
        self.plan = m.Plan(self.sim).inventory()
        self.host = self.plan.hosts[0]

    def probe(self, return_code=0, probes=(True, True, True), server=None):
        oc = types.SimpleNamespace(server=server or self.sim.server, cmd=['oc', '--context=' + self.sim.context])
        diagnostic = types.SimpleNamespace(run=lambda: return_code, probes=dict(enumerate(probes)))
        with mock.patch.object(m.importlib.util, 'module_from_spec', wraps=m.importlib.util.module_from_spec) as loader:
            real = m.importlib.util.spec_from_file_location
            def discovery(*args):
                module = real(*args)
                exec_original = module.loader.exec_module
                def inject(mod):
                    exec_original(mod)
                    mod.OC = lambda: oc
                    mod.Doctor = lambda c, options: diagnostic
                module.loader.exec_module = inject
                return module
            with mock.patch.object(m.importlib.util, 'spec_from_file_location', side_effect=discovery):
                m.management(self.plan, self.host, None)
            loader.assert_called_once()
        self.assertIn('--server=' + self.sim.server, oc.cmd)

    def test_authenticated_gate(self):
        self.probe()
        for kwargs in ({'server': 'https://another.example'}, {'return_code': 1}, {'probes': (True, True)},
                       {'probes': (True, True, False)}):
            with self.assertRaises(m.Stop):
                self.probe(**kwargs)
        with self.assertRaises(m.Stop):
            m.management(self.plan, 'untrusted.invalid', None)
        self.assertFalse(self.sim.writes)

    def test_projected_ownership(self):
        ns = 'ng-maas-privacy'
        key = 'shared-model-auth'
        for change in ({'ownerReferences': [{'name': 'other'}]}, {'deletionTimestamp': 'earlier'},
                       {'labels': {m.OWNER: 'someone-else'}}, {'labels': {r.PART: 'elsewhere'}}):
            obj = self.sim.store['secrets', ns, key]
            orig = deepcopy(obj['metadata'])
            obj['metadata'].update(change)
            secret = self.plan.secret(ns, key)
            self.assertNotIn('data', secret)
            self.assertFalse(r.clean(secret))
            obj['metadata'] = orig

    def test_stale_payload_rollout_stops(self):
        old = self.sim.get('deployments.apps', m.INGRESS, self.plan.pp)
        with mock.patch.object(m.time, 'sleep'), mock.patch.object(m.time, 'monotonic', side_effect=[0, 1000]), \
             contextlib.redirect_stdout(io.StringIO()), self.assertRaises(m.Stop):
            m.payload(self.plan, True, old)

    def test_sensitive_material(self):
        secret = {'spec': {'tls': {'key': 'HIDDEN', 'caCertificate': 'HIDDEN'},
                           'extra': '-----BEGIN PRIVATE KEY-----\nHIDDEN'}}
        self.assertNotIn('HIDDEN', str(m.redact(secret)))

    def test_missing_grant(self):
        self.sim.store.pop((m.AUTH, m.T, 'existing-access'))
        with self.assertRaises(m.Stop):
            m.Plan(self.sim).inventory()

    def test_unresolved_lab_reference(self):
        self.sim.put(m.MR, m.LN, 'custom', {'modelRef': {'name': 'other', 'kind': 'LLMInferenceService'}})
        with self.assertRaises(m.Stop):
            m.Plan(self.sim).inventory()


if __name__ == '__main__':
    unittest.main()
