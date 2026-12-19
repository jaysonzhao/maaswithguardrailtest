"""Offline regression tests for the read-only gateway collector."""
import contextlib
import importlib.util
import io
from pathlib import Path
import types
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('rhcl', Path(__file__).with_name('maas-rhcl-check.py'))
r = importlib.util.module_from_spec(spec)
spec.loader.exec_module(r)


def mockobj(name, ready=True, **kwargs):
    return {'metadata': {'name': name, 'namespace': 'openshift-operators', 'uid': 'demo-id'},
            'status': {'phase': 'Running', 'conditions': [{'type': 'Ready', 'status': str(ready)}]}, **kwargs}


class MockCluster:
    def __init__(self, healthy):
        self.healthy = healthy
        self.gaps = 0

    def read(self, title, *args):
        assert args[0] == 'logs'
        if self.healthy:
            return 'private VALUE'
        return 'secret VALUE 503 - wasm_fail_stream -\nPlugin kuadrant-wasm-shim failed to load'

    def data(self, title, *args):
        assert args[0] in ('events', '--raw')
        if 'summary' in title:
            return {'node': {'fs': {'availableBytes': 1073741824, 'capacityBytes': 2147483648}}}
        return {}

    def get(self, kind, ns='', key='', selector=''):
        if kind.startswith('clusterserviceversions.'):
            return [mockobj('rhcl-operator.demo', status={'phase': 'Succeeded' if self.healthy else 'Installing'})]
        if kind == 'nodes':
            n = mockobj('sample-node')
            n['status']['conditions'].append({'type': 'DiskPressure', 'status': str(not self.healthy)})
            return [n]
        if kind == 'pods':
            return [mockobj(r.OP + '-abc' if ns == r.OPS else r.GW + '-abc',
                            self.healthy or ns == r.ING, spec={'nodeName': 'sample-node'})]
        if kind == 'services':
            return [mockobj(r.SVC)]
        if kind.startswith('endpointslices.'):
            return [{'endpoints': [{'targetRef': {'name': r.OP + '-abc'}, 'conditions': {'ready': self.healthy}}]}]
        if kind.startswith('gateways.'):
            return {'spec': {'listeners': [{'port': 443, 'protocol': 'HTTPS', 'hostname': 'gw.example.org'}]}}
        return {} if key else []


class Collector(unittest.TestCase):
    def test_collect(self):
        args = types.SimpleNamespace(disk=True, window=600, gateway_host=None, ca=None)
        for healthy in [False, True]:
            with self.subTest(healthy=healthy), contextlib.redirect_stdout(io.StringIO()) as result:
                self.assertEqual(r.sample(MockCluster(healthy), args), not healthy)
                output = result.getvalue()
                self.assertNotIn('VALUE', output)
                self.assertIn('1.00GiB', output)
                self.assertEqual('DISK PRESSURE COLOCATED' in output, not healthy)
                self.assertEqual('wasm_fail_stream' in output, not healthy)
                self.assertEqual('no confirmed Ready operator WASM endpoint' in output, not healthy)

    def test_destination_and_tls(self):
        for host in ['bad.example.org', 'gw.example.org:443', 'gw.example.org/path', '*.example.org']:
            with self.assertRaises(RuntimeError):
                r.health(MockCluster(True), host, None)
        with patch.object(r.http.client, 'HTTPSConnection') as cls, contextlib.redirect_stdout(io.StringIO()):
            client = cls.return_value
            client.getresponse.return_value.status = 503
            self.assertEqual(503, r.health(MockCluster(False), 'gw.example.org', None))
            client.request.assert_called_once_with('GET', '/maas-api/health', headers={'Connection': 'close'})
            self.assertTrue(cls.call_args.kwargs['context'].check_hostname)

    def test_no_writes(self):
        rd = object.__new__(r.Reader)
        with patch.object(r.subprocess, 'run') as attempt:
            for verb in ['delete', 'patch', 'replace', 'apply', 'create', 'rollout', 'exec', 'debug']:
                with self.assertRaises(RuntimeError):
                    rd.read('check', verb)
            attempt.assert_not_called()

    def test_reason_137_unknown(self):
        self.assertNotIn('oom', r.counts('exitCode=137 reason=Error'))
        self.assertEqual(1, r.counts('Container manager failed liveness probe, will be restarted')['liveness_failure'])
        self.assertEqual(1, r.counts('reason OOMKilled')['oom'])


if __name__ == '__main__':
    unittest.main()
