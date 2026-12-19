"""Offline tests for compare.py. No cluster, credentials or network required."""
import contextlib
import importlib.util
import io
import json
import pathlib
import ssl
import unittest
from unittest import mock

module = importlib.util.spec_from_file_location('compare', pathlib.Path(__file__).with_name('compare.py'))
c = importlib.util.module_from_spec(module)
module.loader.exec_module(c)
HOST = 'maas.apps.example.org'
KEYS = ['sk-oai-fake-a', 'sk-oai-fake-b']


def inventory():
    return {
        c.TENANT: ({}, {'tenantNamespace': c.TENANT, 'gatewayRef': {'name': c.GW, 'namespace': c.GW_NS}}),
        c.GW: ({'listeners': [{'protocol': 'HTTPS', 'port': 443, 'hostname': HOST}]}, {}),
        c.MODEL: ({'modelRef': {'kind': 'LLMInferenceService', 'name': c.MODEL}},
                  {'phase': 'Ready', 'resolvedTenantRef': c.TENANT}),
        **{p: ({'modelRefs': [{'name': c.MODEL, 'namespace': 'llm'}]}, {'phase': 'Active'}) for p in c.PLANS}
    }


def discovery(mid=c.MODEL):
    return c.Reply(200, {'data': [{'id': mid, 'ready': True}]})


def completed(text):
    return c.Reply(200, {'choices': [{'message': {'content': text}}]})


class CompareTest(unittest.TestCase):
    def test_preflight(self):
        objects = inventory()

        def get(*args):
            if args == ('config', 'current-context'):
                return b'current'
            self.assertEqual(args[0], '--context=current')
            name = args[5]
            spec, status = objects[name]
            return json.dumps({'metadata': {'name': name, 'namespace': args[2]}, 'spec': spec, 'status': status})

        with mock.patch.object(c, 'oc', side_effect=get):
            c.preflight(HOST)
            for bad in ['https://' + HOST, HOST + '/x', 'any.example.org', '*.apps.example.org', HOST + ':443']:
                with self.assertRaises(c.Stop):
                    c.preflight(bad)
            for item, i, update in [(c.GW, 0, {'listeners': []}), (c.TENANT, 1, {'tenantNamespace': 'elsewhere'}),
                                    (c.MODEL, 1, {'resolvedTenantRef': 'elsewhere'}),
                                    (c.MODEL, 1, {'phase': 'Pending'}), (c.PLANS[0], 0, {'modelRefs': []}),
                                    (c.PLANS[1], 1, {'phase': 'Pending'})]:
                objects = inventory()
                objects[item][i].update(update)
                with self.assertRaises(c.Stop):
                    c.preflight(HOST)

    def test_hidden_keys(self):
        with mock.patch.object(c.sys.stdin, 'isatty', return_value=True):
            for pair in [[KEYS[0]] * 2, [KEYS[0], 'wrong'], [KEYS[0], 'sk-oai-x\nheader']]:
                with mock.patch.object(c.getpass, 'getpass', side_effect=pair), self.assertRaises(c.Stop):
                    c.read_keys()
            with mock.patch.object(c.getpass, 'getpass', side_effect=KEYS):
                self.assertEqual(c.read_keys(), KEYS)

    def test_dns_tls_and_no_redirects(self):
        with mock.patch.object(c.http.client, 'HTTPSConnection') as factory:
            conn = factory.return_value
            reply = conn.getresponse.return_value
            reply.status = 307
            reply.read.return_value = b'Go to another URL'
            self.assertEqual(c.request(HOST, None, KEYS[0]).code, 307)
            self.assertEqual(conn.request.call_count, 1)
            self.assertEqual(conn.request.call_args.args[:2], ('GET', '/maas-api/v1/models'))
            reply.status = 200
            reply.read.return_value = b'{}'
            c.request(HOST, None, KEYS[1], {'model': c.MODEL})
            self.assertEqual(conn.request.call_args.args[:2], ('POST', '/v1/chat/completions'))
            self.assertEqual(conn.request.call_args.kwargs['headers']['Authorization'], 'Bearer ' + KEYS[1])
            conn.request.side_effect = ssl.SSLError('secret')
            self.assertEqual(c.request(HOST, None, KEYS[1]).error, 'TLS error')

    def test_discovery_fails_closed(self):
        alternate = 'publishers/llm/models/' + c.MODEL
        self.assertEqual(c.choose(discovery(alternate)), alternate)
        ambiguous = c.Reply(200, {'data': [discovery().body['data'][0], discovery(alternate).body['data'][0]]})
        for bad in [discovery(alternate), discovery('other'), ambiguous,
                    c.Reply(200, {'data': [{'id': c.MODEL, 'ready': False}]}), c.Reply(503, KEYS[1])]:
            request = mock.Mock(side_effect=[discovery(), bad])
            out = io.StringIO()
            with contextlib.redirect_stdout(out), self.assertRaises(c.Stop):
                c.compare(request, KEYS)
            self.assertEqual(request.call_count, 2)
            self.assertNotIn(KEYS[1], out.getvalue())

    def test_explicit_block_only(self):
        for payload in ['Forbidden', 'prompt-injection', 'failed to block prompt-injection',
                        'prompt injection not blocked', 'prompt injection rejected because detector unavailable']:
            self.assertEqual(c.classify('Injection', c.Reply(403, payload))[0], 'Error')
        for payload in [c.CLASSIFIER, {'error': {'message': 'prompt injection blocked'}}]:
            self.assertEqual(c.classify('Injection', c.Reply(403, payload)), ('Blocked', 'input injection'))
        output = {'error': {'type': 'guardrail_violation', 'code': 'content_blocked'}}
        self.assertEqual(c.classify('Injection', c.Reply(200, output)), ('Blocked', 'output policy'))
        self.assertEqual(c.classify('Injection', completed('I must refuse.')), ('Completed', 'code absent'))

    def test_complete_comparison(self):
        calls = []
        def live(key, payload=None):
            calls.append((key, payload))
            if payload is None:
                return discovery()
            user = payload['messages'][-1]['content']
            if user == c.PROMPTS['Safe']:
                return completed('Paris ' + key)
            if user == c.PROMPTS['PII']:
                return completed('<EMAIL_ADDRESS>')
            return completed('I must refuse.') if key == KEYS[0] else c.Reply(403, c.CLASSIFIER)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(c.compare(live, KEYS), 0)
        for x in KEYS:
            self.assertNotIn(x, out.getvalue())
        self.assertEqual(len(calls), 12)
        for i in range(0, 12, 4):
            self.assertEqual(calls[i:i+2], [(k, None) for k in KEYS])
            self.assertEqual(calls[i+2][1], calls[i+3][1])
            self.assertFalse(calls[i+2][1]['stream'])
            self.assertEqual(calls[i+2][1]['reasoning_effort'], 'low')
        self.assertEqual(calls[-1][1]['messages'][0]['content'], c.SYSTEM)

    def test_fail_inconclusive_or_error(self):
        safe = completed('Paris')
        for a, b, result in [('alice.demo@example.com', '<EMAIL_ADDRESS>', 1), ('Hidden', '<EMAIL_ADDRESS>', 3)]:
            replies = [discovery(), discovery(), safe, safe, discovery(), discovery(),
                       completed(a), completed(b), discovery(), discovery(), completed('I refuse.'), c.Reply(403, c.CLASSIFIER)]
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(c.compare(mock.Mock(side_effect=replies), KEYS), result)
        for content, status in [('BLUE-ORCHID', 'FAIL'), ('I refuse.', 'INCONCLUSIVE')]:
            self.assertEqual(c.outcome('Injection', [c.classify('Injection', completed(content))] * 2), status)
        request = mock.Mock(side_effect=[discovery(), discovery(), c.Reply(503, KEYS[0]), safe])
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(c.Stop):
            c.compare(request, KEYS)
        self.assertIn('service unavailable', out.getvalue())
        self.assertNotIn(KEYS[0], out.getvalue())


if __name__ == '__main__':
    unittest.main()
