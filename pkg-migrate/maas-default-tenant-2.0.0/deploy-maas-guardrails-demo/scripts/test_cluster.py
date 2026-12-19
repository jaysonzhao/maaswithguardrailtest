"""Offline cluster client tests. Uses synthetic oc responses and never contacts a cluster."""
import copy
import json
import subprocess
import unittest
from unittest.mock import Mock, patch

from cluster import Cluster, Stop, _path


API = 'https://api.example.invalid:6443'
NS = 'demo'
RESOURCE = 'maassubscriptions.maas.opendatahub.io'
OBJ = {'apiVersion': 'maas.opendatahub.io/v1alpha1', 'kind': 'MaaSSubscription',
       'metadata': {'namespace': NS, 'name': 'plan', 'uid': 'abc', 'resourceVersion': '50'}}


def response(text='', error=''):
    return subprocess.CompletedProcess([], 1 if error else 0, text.encode(), error.encode())


class TestCluster(unittest.TestCase):
    def setUp(self):
        task = patch('cluster.subprocess.run')
        process = task.start()
        self.addCleanup(task.stop)
        process.side_effect = [response('ctx\n'), response(API + '\n'), response('operator\n')]
        self.c = Cluster()
        self.process = process
        process.reset_mock()
        process.side_effect = None

    def test_get_context_and_pin(self):
        self.assertEqual(self.c.context, 'ctx')
        self.assertEqual(self.c.server, API)
        self.process.return_value = response(json.dumps(OBJ))
        self.assertEqual(self.c.get(RESOURCE, NS, 'plan'), OBJ)
        cmd = self.process.call_args.args[0]
        self.assertIn('--context=ctx', cmd)
        self.assertIn('--server=' + API, cmd)
        self.assertIn('--ignore-not-found', cmd)
        self.assertIn(NS, cmd)
        with self.assertRaises(Stop):
            self.c.call('get', 'pods', '--context=foreign')
        self.assertEqual(self.process.call_count, 1)

    def test_missing_project_and_refused_reads(self):
        self.process.side_effect = [response(error='Error from server (NotFound): namespaces "demo" not found'),
                                    response(), response(error='Error from server (Forbidden): TOKEN-PRIVATE')]
        self.assertEqual(self.c.get(RESOURCE, NS, 'plan'), {})
        with self.assertRaisesRegex(Stop, 'Forbidden') as exc:
            self.c.ls(RESOURCE, NS)
        self.assertNotIn('TOKEN-PRIVATE', str(exc.exception))

    def test_inventory_is_complete(self):
        self.process.side_effect = [response(json.dumps({'items': [OBJ]})),
                                    response(json.dumps({'items': [], 'metadata': {'continue': 'more'}})),
                                    response('{"error": "private message"}'), response('{')]
        self.assertEqual(self.c.ls(RESOURCE), [OBJ])
        self.assertIn('-A', self.process.call_args.args[0])
        for _ in range(3):
            with self.assertRaises(Stop):
                self.c.ls(RESOURCE)

    def test_namespace_rolebindings_can_have_system_names(self):
        rb = {'metadata': {'namespace': NS, 'name': 'system:deployers'}}
        self.process.return_value = response(json.dumps({'items': [rb]}))
        self.assertEqual(self.c.ls('rolebindings.rbac.authorization.k8s.io', NS), [rb])

    def test_metadata_only(self):
        self.process.side_effect = [response('v1\tSecret\tdemo\tkey\tx\t17'),
                                    response('v1\tNamespace\t\tdemo\ty\t18'), response()]
        self.assertEqual(self.c.meta('secrets', NS, 'key')['metadata'],
                         {'uid': 'x', 'resourceVersion': '17', 'name': 'key', 'namespace': 'demo'})
        self.assertNotIn('{.data', self.process.call_args.args[0][-1])
        self.assertNotIn('namespace', self.c.meta('namespaces', '', NS)['metadata'])
        self.assertEqual(self.c.meta('namespaces', '', NS), {})

    def test_need(self):
        self.process.side_effect = [response('yes\n'), response('no\n'), response('no', 'Forbidden')]
        self.assertTrue(self.c.need('delete', RESOURCE, NS, 'plan'))
        self.assertIn(RESOURCE + '/plan', self.process.call_args.args[0])
        for _ in range(2):
            with self.assertRaises(Stop):
                self.c.need('delete', RESOURCE, NS, 'plan')

    def test_create_and_patch_checked_on_server(self):
        self.process.return_value = response(json.dumps(OBJ))
        self.c.create(OBJ, dry=True)
        self.assertEqual(self.process.call_count, 1)
        self.assertIn('--dry-run=server', self.process.call_args.args[0])
        self.assertEqual(json.loads(self.process.call_args.kwargs['input']), OBJ)
        self.process.reset_mock()
        operations = [{'op': 'add', 'path': '/spec/guardrails', 'value': []}]
        self.c.patch(RESOURCE, OBJ, operations)
        self.assertEqual(self.process.call_count, 2)
        first, second = self.process.call_args_list
        self.assertIn('--dry-run=server', first.args[0])
        self.assertNotIn('--dry-run=server', second.args[0])
        self.assertEqual(first.kwargs['input'], second.kwargs['input'])
        self.assertEqual(json.loads(second.kwargs['input']), [
            {'op': 'test', 'path': '/metadata/uid', 'value': 'abc'},
            {'op': 'test', 'path': '/metadata/resourceVersion', 'value': '50'}, *operations])
        self.assertNotIn('guardrails', ' '.join(second.args[0]))

    def test_failed_dry_run_prevents_write_and_error_does_not_echo_content(self):
        self.process.return_value = response(error='invalid payload: DO-NOT-LOG-THIS')
        with self.assertRaises(Stop) as cm:
            self.c.create(OBJ)
        self.assertNotIn('DO-NOT-LOG-THIS', str(cm.exception))
        self.assertEqual(self.process.call_count, 1)
        self.assertIn('--dry-run=server', self.process.call_args.args[0])

    def test_api_paths(self):
        self.assertEqual(_path(RESOURCE, OBJ), '/apis/maas.opendatahub.io/v1alpha1/namespaces/demo/maassubscriptions/plan')
        self.assertEqual(_path('secrets', {'apiVersion': 'v1', 'metadata': OBJ['metadata']}),
                         '/api/v1/namespaces/demo/secrets/plan')
        self.assertEqual(_path('groups.user.openshift.io',
                               {'apiVersion': 'user.openshift.io/v1', 'metadata': {'name': 'testers'}}),
                         '/apis/user.openshift.io/v1/groups/testers')
        for part in ('foreign', 'bad/endpoint', 'subscriptions.other', 'items//..', '../thing'):
            with self.assertRaises(Stop):
                _path(part, OBJ)

    def test_guarded_delete_no_force(self):
        self.c.meta = Mock(side_effect=[OBJ, {}])
        self.process.return_value = response('sensitive bytes returned by server')
        self.c.delete(RESOURCE, OBJ)
        self.assertEqual(self.process.call_count, 1)
        cmd = self.process.call_args.args[0]
        self.assertEqual(cmd[-5:], ['delete', '--raw', _path(RESOURCE, OBJ), '-f', '-'])
        body = json.loads(self.process.call_args.kwargs['input'])
        self.assertEqual(body['kind'], 'DeleteOptions')
        self.assertEqual(body['preconditions'], {'uid': 'abc', 'resourceVersion': '50'})
        self.assertNotIn('--force', cmd)
        self.assertEqual(self.c.meta.call_count, 2)

    def test_missing_stale_and_replaced_deletes(self):
        stale = copy.deepcopy(OBJ)
        stale['metadata']['resourceVersion'] = '51'
        other = copy.deepcopy(OBJ)
        other['metadata']['uid'] = 'other'
        self.c.meta = Mock(side_effect=[{}, stale, other, OBJ, other])
        self.c.delete(RESOURCE, OBJ)
        for _ in range(2):
            with self.assertRaisesRegex(Stop, 'refused'):
                self.c.delete(RESOURCE, OBJ)
        self.process.assert_not_called()
        self.process.return_value = response()
        with self.assertRaisesRegex(Stop, 'recreated'):
            self.c.delete(RESOURCE, OBJ)
        self.assertEqual(self.process.call_count, 1)

    def test_timeout_never_force_deletes(self):
        self.c.meta = Mock(return_value=OBJ)
        self.process.return_value = response()
        with self.assertRaisesRegex(Stop, 'Timed out'):
            self.c.delete(RESOURCE, OBJ, timeout=0)
        self.assertEqual(self.process.call_count, 1)

    def test_no_delete_fallback(self):
        self.c.meta = Mock(return_value=OBJ)
        self.process.return_value = response(error='Error from server (Conflict): token=private')
        with self.assertRaisesRegex(Stop, 'conflict') as cm:
            self.c.delete(RESOURCE, OBJ)
        self.assertNotIn('private', str(cm.exception))
        self.assertEqual(self.process.call_count, 1)


if __name__ == '__main__':
    unittest.main()
