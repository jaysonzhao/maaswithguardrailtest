"""Offline regression tests. No cluster, network, runtime packages or real credentials."""
import contextlib
import copy
import importlib.util
import io
import pathlib
import ssl
import types
import unittest
from unittest import mock

src = pathlib.Path(__file__).with_name("maas-doctor.py")
spec = importlib.util.spec_from_file_location("doctor", src)
d = importlib.util.module_from_spec(spec)
spec.loader.exec_module(d)
ns = 'redhat-ai-gateway-infra'
host = 'maas.apps.example.org'
label = d.LABELS[0]
parent = {'name': d.GW, 'namespace': d.GW_NS, 'sectionName': 'https'}
svc = {'metadata': {'name': 'maas-api', 'namespace': ns}, 'spec': {'ports': [{'port': 8443}]}}
nsobj = {'metadata': {'name': ns, 'labels': {}, 'resourceVersion': '27'}}
gateway = {'spec': {'listeners': [{'name': 'https', 'protocol': 'HTTPS', 'port': 443, 'hostname': host,
            'allowedRoutes': {'namespaces': {'from': 'Selector', 'selector': {'matchLabels': {label: 'true'}}}}}]}}
route = {'metadata': {'namespace': ns, 'generation': 3},
         'spec': {'parentRefs': [parent], 'rules': [{'matches': [{'path': {'value': '/maas-api'}}],
                   'backendRefs': [{'name': 'maas-api', 'port': 8443}]}]},
         'status': {'parents': [{'parentRef': parent, 'conditions': [
             {'type': 'Accepted', 'status': 'False', 'reason': 'NotAllowedByListeners', 'observedGeneration': 3},
             {'type': 'ResolvedRefs', 'status': 'True'}]}]}}


def ready():
    r = copy.deepcopy(route)
    r['status']['parents'][0]['conditions'][0].update(status='True', reason='Accepted')
    return r


def doctor():
    oc = mock.Mock()
    oc.call.return_value = 'test-bearer-token'
    obj = d.Doctor(oc, types.SimpleNamespace(gateway_host=host, ca=None))
    obj.ref_ok = obj.identity_ok = True
    obj.gw, obj.hosts, obj.routes = gateway, [host], [ready()]
    return obj


class Check(unittest.TestCase):
    def test_only_current_rejection_can_offer_a_new_label(self):
        self.assertEqual(d.selector_repair(route, gateway, nsobj, ns), label)
        self.assertIsNone(d.selector_repair(ready(), gateway, nsobj, ns))
        self.assertIsNone(d.selector_repair(route, gateway, nsobj, 'another-ns'))
        r = copy.deepcopy(route)
        r['metadata']['generation'] += 1
        self.assertIsNone(d.selector_repair(r, gateway, nsobj, ns))
        n = copy.deepcopy(nsobj)
        n['metadata']['labels'][label] = 'false'
        self.assertIsNone(d.selector_repair(route, gateway, n, ns))

    def test_complex_selectors_and_extra_listeners_are_not_automated(self):
        for sel in [{'matchLabels': {'random': 'true'}}, {'matchLabels': {label: 'true', 'other': 'x'}},
                    {'matchExpressions': [{'key': label, 'operator': 'Exists'}]}]:
            g = copy.deepcopy(gateway)
            g['spec']['listeners'][0]['allowedRoutes']['namespaces']['selector'] = sel
            self.assertIsNone(d.selector_repair(route, g, nsobj, ns))
        g = copy.deepcopy(gateway)
        g['spec']['listeners'] *= 2
        self.assertIsNone(d.selector_repair(route, g, nsobj, ns))

    def test_management_rule_must_itself_target_api(self):
        self.assertTrue(d.management_target(route, svc, ns))
        for extra in [{'name': 'other'}, {'kind': 'ServiceImport'}, {'port': 9443}, {'namespace': 'wrong'}]:
            r = copy.deepcopy(route)
            r['spec']['rules'][0]['backendRefs'][0].update(extra)
            r['spec']['rules'].append({'matches': [{'path': {'value': '/other'}}],
                                        'backendRefs': [{'name': d.API, 'port': 8443}]})
            self.assertFalse(d.management_target(r, svc, ns))

    @mock.patch.object(d, 'https')
    def test_probe_refuses_untrusted_host(self, request):
        x = doctor()
        x.a.gateway_host = 'arbitrary.example.org'
        with self.assertRaises(d.Stop):
            x.probe()
        x.oc.call.assert_not_called()
        request.assert_not_called()

    @mock.patch.object(d, 'https')
    def test_failed_health_or_wrong_attachment_never_sends_a_bearer(self, request):
        for res in [(503, 'HTML', None), (200, 'HTML', None), (302, 'text', None),
                    (0, 'TLS', None), (200, 'JSON', None)]:
            request.reset_mock()
            request.return_value = res
            x = doctor()
            if res[1] == 'JSON':
                x.routes = [route]
            with contextlib.redirect_stdout(io.StringIO()):
                x.probe()
            self.assertEqual(request.call_count, 1)
            self.assertEqual(len(request.call_args.args), 3)
            x.oc.call.assert_not_called()

    @mock.patch.object(d, 'https')
    def test_management_paths_and_hidden_token(self, request):
        request.side_effect = [(200, 'JSON', None), (200, 'JSON', 1), (200, 'JSON', 2), (200, 'JSON', 0)]
        x, out = doctor(), io.StringIO()
        with contextlib.redirect_stdout(out):
            x.probe()
        self.assertTrue(all(x.probes.values()))
        self.assertEqual([i.args[1] for i in request.call_args_list],
                         ['/maas-api/health', '/maas-api/v1/tenants', '/maas-api/v1/subscriptions',
                          '/maas-api/v1/api-keys/search'])
        self.assertNotIn('test-bearer-token', out.getvalue())

    @mock.patch.object(d, 'https')
    def test_key_handler_and_legacy_paths(self, request):
        for result in [(503, 'JSON error', None), (200, 'JSON', None), (401, 'JSON', None)]:
            request.side_effect = [(200, 'JSON', None), (200, 'JSON', 1), (200, 'JSON', 2),
                                   (405, 'JSON', None), result]
            x = doctor()
            with contextlib.redirect_stdout(io.StringIO()):
                x.probe()
            self.assertFalse(x.probes['api-keys/search'])
            self.assertEqual(request.call_args.args[1], '/maas-api/v1/api-keys')
            self.assertTrue(x.errors or x.gaps)

    @mock.patch.object(d.http.client, 'HTTPSConnection')
    def test_only_search_uses_post_and_bodies_are_discarded(self, factory):
        conn = factory.return_value
        conn.getresponse.return_value.status = 200
        conn.getresponse.return_value.read.return_value = b'{"api_keys":[{"name":"private"}]}'
        for suffix, method in [('api-keys/search', 'POST'), ('api-keys', 'GET'), ('subscriptions', 'GET')]:
            result = d.https(host, '/maas-api/v1/' + suffix, ssl.create_default_context(), 'fake')
            self.assertEqual(result, (200, 'JSON', 1))
            self.assertEqual(conn.request.call_args.args[0], method)
            self.assertEqual(conn.request.call_args.kwargs['body'], b'{}' if method == 'POST' else None)
        conn.getresponse.return_value.status = 503
        conn.getresponse.return_value.read.return_value = b'<html>upstream private body</html>'
        self.assertEqual(d.https(host, '/maas-api/health', None), (503, 'HTML', None))

    def test_invalid_db_uri_stays_private(self):
        with mock.patch.object(d.sys.stdin, 'isatty', return_value=True), \
                mock.patch.object(d.getpass, 'getpass', return_value='postgres://x:private@y/db?sslmode=disable'):
            with self.assertRaises(d.Stop) as raised:
                d.credential()
        self.assertNotIn('private', str(raised.exception))

    def test_patch_uses_dry_run_and_version(self):
        oc = mock.Mock()
        obj = {'metadata': {'name': 'maas-api', 'resourceVersion': '21', 'uid': 'x'}}
        d.patch(oc, 'deployment.apps', ns, obj, {'spec': {'replicas': 1}})
        self.assertEqual(oc.call.call_count, 2)
        self.assertIn('--dry-run=server', oc.call.call_args_list[0].args)
        self.assertNotIn('--dry-run=server', oc.call.call_args.args)
        self.assertIn('"resourceVersion": "21"', ' '.join(oc.call.call_args.args))


if __name__ == '__main__':
    unittest.main()
