"""Offline full-plan migration tests. No login, live cluster, keys or network."""
import contextlib
import io
import json
import sys
import tempfile
import types
import unittest
from copy import deepcopy
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import migrate as d
import retire as r

HOST = 'maas.apps.example.org'
INFRA = 'redhat-ai-gateway-infra'
LAB = {d.OWNER: 'maas-oss-demo', d.TAG: d.LAB}
EXT = {r.PART: r.OWNER}
READY = {'conditions': [{'type': 'Ready', 'status': 'True'}]}
ACTIVE = {'phase': 'Active'}
STOPPED = {'conditions': [{'type': 'Ready', 'status': 'False', 'reason': 'Stopped'}]}
TARGET = {'name': d.M, 'namespace': d.MN}
LAB_TARGET = {'name': d.M, 'namespace': d.LM}
OTHER = {'name': 'another', 'namespace': 'shared', 'guardrails': [{'ref': {'name': 'unrelated'}}]}


def patch_json(obj, ops):
    for op in ops:
        parent = obj
        fields = [x.replace('~1', '/').replace('~0', '~') for x in op['path'].split('/')[1:]]
        for field in fields[:-1]:
            parent = parent[int(field)] if isinstance(parent, list) else parent[field]
        final = fields[-1]
        if op['op'] == 'test':
            assert parent[int(final) if isinstance(parent, list) else final] == op['value']
        elif op['op'] == 'remove':
            del parent[int(final) if isinstance(parent, list) else final]
        elif op['op'] == 'add':
            if final == '-':
                parent.append(deepcopy(op['value']))
            else:
                parent[final] = deepcopy(op['value'])
        else:
            raise AssertionError(op['op'])


class Simulated:
    server, context = 'https://api.example.org:6443', 'offline'

    def __init__(self):
        self.store, self.writes, self.permissions, self.dry = {}, [], [], []

    def put(self, kind, ns, name, spec=None, status=None, labels=None, **fields):
        ident = (kind, ns, name)
        assert ident not in self.store
        info = {'namespace': ns, 'name': name, 'uid': '/'.join(ident), 'resourceVersion': '1',
                'labels': deepcopy(labels or {}), 'generation': 1}
        obj = {'apiVersion': 'v1', 'kind': kind.split('.')[0], 'metadata': info,
               'spec': deepcopy(spec or {}), 'status': deepcopy(status or {}), **fields}
        self.store[ident] = obj
        return obj

    def get(self, kind, ns, name):
        assert kind != 'secrets', 'Secret values must never be fetched'
        return deepcopy(self.store.get((kind, ns, name), {}))

    def ls(self, kind, ns='*'):
        assert kind != 'secrets'
        return [deepcopy(o) for (k, project, _), o in self.store.items() if k == kind and ns in ('*', project)]

    def call(self, *args, **kwargs):
        assert args[:2] == ('get', 'secrets') and args[3] == '-n'
        assert 'go-template' in args[-1] and '.data' not in args[-1]
        current = self.store.get(('secrets', args[4], args[2]))
        if not current:
            return ''
        fields = [d.uid(current), d.meta(current)['resourceVersion'],
                  'owned' if d.meta(current).get('ownerReferences') else 'none',
                  'deleting' if d.meta(current).get('deletionTimestamp') else 'active']
        return ' '.join(fields + [k + '=' + v for k, v in d.labels(current).items()])

    def need(self, verb, kind, ns, name=''):
        self.permissions.append((verb, kind, ns, name))
        return True

    def create(self, obj, dry=False):
        kind = {'NemoGuardrails': d.NEMO, 'AIGuardrail': d.POL}[obj['kind']]
        key = (kind, *d.idof(obj))
        assert key not in self.store
        live = deepcopy(obj)
        d.meta(live).update(uid='/'.join(key), generation=1, resourceVersion='1')
        live['status'] = {'phase': 'Ready'} if kind == d.NEMO else {'conditions': [{'type': 'Accepted', 'status': 'True'}]}
        if not dry:
            self.store[key] = live
            self.writes.append(('create', *key))
        return deepcopy(live)

    def patch(self, kind, obj, ops, dry=False):
        key = (kind, *d.idof(obj))
        assert obj == self.store[key]
        live = deepcopy(obj)
        patch_json(live, ops)
        d.meta(live)['resourceVersion'] = str(1 + int(d.meta(live)['resourceVersion']))
        if kind == d.LLM:
            if d.ann(live).get(d.PAUSE) == 'true':
                live['status'] = deepcopy(STOPPED)
                if not dry:
                    self.store.pop(('pods', d.LM, 'model-gpu'), None)
            else:
                live['status'] = deepcopy(READY)
                if not dry:
                    self.store[d.MR, d.MN, d.M]['status'].update(phase='Ready', endpoint='https://' + HOST)
        if not dry and kind in (d.AT, d.SUB):
            pp = self.store['deployments.apps', d.INGRESS, 'payload-processing']
            pp['metadata']['generation'] += 1
            pp['status']['observedGeneration'] = pp['metadata']['generation']
        if dry:
            self.dry.append(('patch', *key))
        else:
            self.writes.append(('patch', *key))
            self.store[key] = live
        return deepcopy(live)

    def delete(self, kind, obj, timeout=360):
        key = (kind, *d.idof(obj))
        live = self.store[key]
        assert d.uid(live) == d.uid(obj) and d.meta(live)['resourceVersion'] == d.meta(obj)['resourceVersion']
        assert kind != 'namespaces'
        if key == (d.AT, d.MG, d.LAB):
            gateway = d.status(obj)['gatewayRef']['name']
            assert (d.GATE, d.INGRESS, gateway) in self.store
            assert (d.ROUTE, d.INGRESS, gateway + '-access') in self.store
            assert not d.spec(live).get('guardrails')
            self.store.pop((d.TC, d.LN, 'default-tenant'))
        self.writes.append(('delete', *key))
        del self.store[key]


def external(oc, profile):
    ns, name = 'ng-maas-' + profile, 'guard-' + profile
    oc.put('namespaces', '', ns, labels=EXT)
    pair = {'name': name, 'namespace': ns}
    for kind, suffix in [(d.SUB, '-plan'), (d.AUTH, '-access')]:
        oc.put(kind, d.T, name + suffix, {'modelRefs': [pair]}, ACTIVE, EXT)
    oc.put(d.MR, ns, name, {'modelRef': {'kind': 'ExternalModel', 'name': name}},
           {'phase': 'Ready', 'resolvedTenantRef': d.T, 'endpoint': 'https://' + HOST}, EXT)
    oc.put(d.EXT, ns, name, {'externalProviderRefs': [{'ref': {'name': name + '-provider'}}]}, labels=EXT)
    host = name + '.apps.example.org'
    oc.put(r.PROVIDER, ns, name + '-provider', {'endpoint': 'https://' + host, 'provider': 'openai',
           'auth': {'type': 'apikey', 'secretRef': {'name': 'nemo-provider-key'}}}, labels=EXT)
    oc.put(d.NEMO, ns, 'rails', {'nemoConfigs': [{'name': profile, 'configMaps': ['rails-config'], 'default': True}],
           'caBundleConfig': {'configMapName': 'model-ca'},
           'env': [{'name': 'OPENAI_API_KEY', 'valueFrom': {'secretKeyRef': {'name': 'shared-model-auth'}}}]},
           {'phase': 'Ready'}, EXT)
    oc.put('configmaps', ns, 'model-ca', labels=EXT, data={'ca-bundle.crt': 'WITHHOLD-CA'})
    oc.put('configmaps', ns, 'rails-config', labels=EXT, data={'config.yaml': 'WITHHOLD-YAML', 'rails.co': 'WITHHOLD-RAILS'})
    for secret in ['nemo-provider-key', 'shared-model-auth']:
        oc.put('secrets', ns, secret, labels={'inference.llm-d.ai/ipp-managed': 'true'}, data={'secret': 'WITHHOLD-SECRET'})
    oc.put(r.SA, ns, 'maas-nemo', labels=EXT)
    oc.put(r.RB, ns, 'maas-nemo-view', labels=EXT, roleRef={'kind': 'ClusterRole', 'name': 'view'},
           subjects=[{'kind': 'ServiceAccount', 'name': 'maas-nemo', 'namespace': ns}])
    reader = 'guardrail-lab-reader'
    role_labels = {d.OWNER: 'guardrail-lab'}
    oc.put(r.ROLE, ns, reader, labels=role_labels, rules=[{'apiGroups': ['maas.opendatahub.io'],
           'resources': ['maasmodelrefs'], 'verbs': ['get'], 'resourceNames': [name]}])
    oc.put(r.RB, ns, reader, labels=role_labels, roleRef={'kind': 'Role', 'name': reader},
           subjects=[{'kind': 'ServiceAccount', 'name': 'guardrail-lab', 'namespace': 'maas-guardrails-ui'}])


def baseline(lab_gateway=d.LAB, gateway_class='openshift-default'):
    oc = Simulated()
    oc.put(d.AT, d.MG, d.T, {}, {'tenantNamespace': d.T, 'gatewayRef': {'name': d.GW, 'namespace': d.INGRESS}})
    oc.put(d.GATE, d.INGRESS, d.GW, {'listeners': [{'hostname': HOST, 'port': 443, 'protocol': 'HTTPS'}]})
    oc.put(d.TC, d.T, 'default-tenant', {'apiTranslation': {'enabled': True}}, {'infraNamespace': INFRA})
    oc.put('namespaces', '', INFRA, labels={d.LABEL: 'true', 'preserve': 'true'})
    oc.put(d.LLM, d.MN, d.M, {'model': {'name': d.M}}, STOPPED)['metadata']['annotations'] = {d.PAUSE: 'true'}
    model = {'modelRef': {'kind': 'LLMInferenceService', 'name': d.M}}
    oc.put(d.MR, d.MN, d.M, model, {'phase': 'Pending', 'resolvedTenantRef': d.T})
    for plan in (d.A, d.B):
        oc.put(d.SUB, d.T, plan, {'modelRefs': [OTHER, dict(TARGET, tokenRateLimits=[{'limit': 100, 'window': '1m'}])],
               'priority': 7, 'owner': {'users': ['original-user']}}, ACTIVE)
    oc.put(d.SUB, d.T, 'default-free', {'modelRefs': [OTHER]}, ACTIVE)
    oc.put(d.AUTH, d.T, 'existing-access', {'modelRefs': [TARGET]}, ACTIVE)
    oc.put('deployments.apps', d.INGRESS, 'payload-processing', {'selector': {'matchLabels': {'app': 'payload'}}},
           dict(observedGeneration=1, replicas=1, updatedReplicas=1, availableReplicas=1, readyReplicas=1))
    oc.put('pods', d.INGRESS, 'live-payload', status=READY, labels={'app': 'payload'})
    for profile in ('privacy', 'ticket'):
        external(oc, profile)
    lab_host = 'lab.apps.example.org'
    gw_ref = {'name': lab_gateway, 'namespace': d.INGRESS}
    oc.put(d.AT, d.MG, d.LAB, {'guardrails': [d.PII], 'gateway': {'name': lab_gateway}},
           {'tenantNamespace': d.LN, 'gatewayRef': gw_ref}, LAB)
    listener = {'protocol': 'HTTPS', 'port': 443, 'hostname': lab_host, 'tls': {'mode': 'Terminate'},
                'allowedRoutes': {'namespaces': {'from': 'Selector', 'selector': {'matchLabels': {d.LABEL: 'true'}}}}}
    oc.put(d.GATE, d.INGRESS, lab_gateway, {'gatewayClassName': gateway_class, 'listeners': [listener]}, labels=LAB)
    oc.put(d.ROUTE, d.INGRESS, lab_gateway + '-access', {'host': lab_host, 'tls': {'termination': 'passthrough'},
           'to': {'name': lab_gateway + '-' + gateway_class, 'kind': 'Service'}}, labels=LAB)
    oc.put(d.TC, d.LN, 'default-tenant', status={'infraNamespace': INFRA, 'gatewayRef': gw_ref})
    oc.put('namespaces', '', d.LM, labels=dict(LAB, **{d.LABEL: 'true'}))
    oc.put(d.LLM, d.LM, d.M, {'model': {'name': d.M}, 'router': {'gateway': {'refs': [
           gw_ref]}}}, READY, LAB)
    oc.put('pods', d.LM, 'model-gpu', {'containers': [{'resources': {'limits': {'nvidia.com/gpu': '1'}}}]},
           {'phase': 'Running'})
    oc.put(d.MR, d.LM, d.M, dict(model, tenantRef=d.LAB), {'phase': 'Ready', 'resolvedTenantRef': d.LAB, 'endpoint': 'https://lab.apps.example.org'}, LAB)
    principals = ['system:serviceaccount:' + d.LM + ':' + key for key in d.OLD_PLANS]
    for plan, user in zip(d.OLD_PLANS, principals):
        oc.put(d.SUB, d.LN, plan, {'modelRefs': [LAB_TARGET], 'owner': {'users': [user]}}, ACTIVE, LAB)
        oc.put(r.SA, d.LM, plan, labels=LAB)
    oc.put(d.AUTH, d.LN, 'oss-demo-access', {'modelRefs': [LAB_TARGET], 'subjects': {'users': principals}}, ACTIVE, LAB)
    oc.put(d.NEMO, d.LN, 'oss-nemo', labels=LAB)
    oc.put(d.POL, d.LN, 'oss-checks', labels=LAB)
    return oc


class Migration(unittest.TestCase):
    def setUp(self):
        self.oc = baseline()
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.args = types.SimpleNamespace(plan=Path(temp.name) / 'plan.json', ca=None, gateway_host=HOST)
        self.output = io.StringIO()
        def once(message, check, timeout=600):
            if not check():
                raise d.Stop('simulated timeout: ' + message)
        for ctx in [contextlib.redirect_stdout(self.output), mock.patch.object(d, 'wait', once),
                    mock.patch.object(d.time, 'sleep'), mock.patch.object(d, 'management')]:
            result = ctx.__enter__()
            self.addCleanup(ctx.__exit__, None, None, None)
        self.management = result

    def plan(self):
        p = d.Plan(self.oc).inventory()
        d.localfile(self.args.plan, p.record())
        return p

    def test_migrate_complete_then_reapply(self):
        p = self.plan()
        before = deepcopy(self.oc.store)
        self.assertEqual(self.oc.writes, [])
        self.assertEqual(p.binds[1][2][0]['path'], '/spec/modelRefs/1/guardrails')
        self.assertTrue(p.trans)
        d.apply(p, self.args)
        after, trace = self.oc.store, self.oc.writes
        self.assertGreaterEqual(self.management.call_count, 3)
        self.assertEqual(after[d.AT, d.MG, d.T]['spec']['guardrails'], [d.PII])
        self.assertEqual(after[d.POL, d.T, 'oss-checks']['spec']['checks'][0]['phases'], ['Input'])
        self.assertTrue(after[d.NEMO, d.T, 'oss-nemo']['spec']['aiGatewayMode'])
        for key in [(d.SUB, d.T, d.A), (d.SUB, d.T, 'default-free'), (d.AUTH, d.T, 'existing-access'),
                    (d.GATE, d.INGRESS, d.GW), (d.TC, d.T, 'default-tenant')]:
            self.assertEqual(after[key], before[key])
        expected = before[d.SUB, d.T, d.B]['spec']
        expected['modelRefs'][1]['guardrails'] = [d.INJ]
        self.assertEqual(after[d.SUB, d.T, d.B]['spec'], expected)
        self.assertEqual(after['namespaces', '', INFRA]['metadata']['labels'], {'preserve': 'true'})
        self.assertTrue(d.healthy(after[d.LLM, d.MN, d.M]))
        self.assertFalse(any(o[0] == 'delete' and o[1] == 'namespaces' for o in trace))
        self.assertFalse(any(key[1] in (d.LM, d.LN) for key in after))
        self.assertNotIn((d.AT, d.MG, d.LAB), after)
        for project, alias in d.EXTERNAL:
            self.assertIn(('namespaces', '', project), after)
            self.assertFalse(any(key[1] == project for key in after))
            self.assertNotIn((d.SUB, d.T, alias + '-plan'), after)
            self.assertNotIn((d.AUTH, d.T, alias + '-access'), after)
            self.assertLess(trace.index(('delete', d.MR, project, alias)), trace.index(('delete', d.EXT, project, alias)))
            self.assertLess(trace.index(('delete', d.EXT, project, alias)),
                            trace.index(('delete', r.PROVIDER, project, alias + '-provider')))
        order = [('patch', d.LLM, d.LM, d.M), ('patch', d.LLM, d.MN, d.M),
                 ('create', d.NEMO, d.T, 'oss-nemo'), ('create', d.POL, d.T, 'oss-checks'),
                 ('delete', d.EXT, 'ng-maas-ticket', 'guard-ticket'), ('delete', d.SUB, d.LN, d.OLD_PLANS[0]),
                 ('patch', d.AT, d.MG, d.LAB), ('delete', d.POL, d.LN, 'oss-checks'),
                 ('delete', d.AT, d.MG, d.LAB), ('delete', d.ROUTE, d.INGRESS, d.LAB + '-access'),
                 ('delete', d.GATE, d.INGRESS, d.LAB), ('patch', d.AT, d.MG, d.T), ('patch', d.SUB, d.T, d.B)]
        self.assertEqual(sorted(map(trace.index, order)), list(map(trace.index, order)))
        self.assertTrue(set(order[-2:]).issubset(self.oc.dry))
        backup = next(self.args.plan.parent.glob('recovery-*/before.json')).read_text()
        self.assertNotIn('WITHHOLD-', backup + self.output.getvalue() + self.args.plan.read_text())
        trace.clear()
        self.args.plan = self.args.plan.with_name('second.json')
        again = self.plan()
        self.assertFalse(again.creates or again.binds or any(again.stages.values()))
        d.apply(again, self.args)
        self.assertFalse(trace)

    def test_observed_gateway_name(self):
        gw = 'rails-lab-gateway'
        self.oc = baseline(gw, 'data-science-gateway-class')
        p = self.plan()
        self.assertEqual(p.record()['labGateway'], gw)
        d.apply(p, self.args)
        self.assertNotIn((d.GATE, d.INGRESS, gw), self.oc.store)
        self.assertNotIn((d.ROUTE, d.INGRESS, gw + '-access'), self.oc.store)
        self.assertNotIn((d.AT, d.MG, d.LAB), self.oc.store)
        self.assertIn((d.GATE, d.INGRESS, d.GW), self.oc.store)
        self.assertFalse(d.Plan(self.oc).inventory().lab_gateway)

    def test_inconsistent_lab_gateway(self):
        gw = 'rails-lab-gateway'
        for key, change in [
            ((d.AT, d.MG, d.LAB), lambda o: o['spec']['gateway'].update(name=d.LAB)),
            ((d.AT, d.MG, d.LAB), lambda o: o['status']['gatewayRef'].update(namespace='elsewhere')),
            ((d.TC, d.LN, 'default-tenant'), lambda o: o['status']['gatewayRef'].update(name=d.GW)),
            ((d.LLM, d.LM, d.M), lambda o: o['spec']['router']['gateway']['refs'][0].update(name=d.LAB)),
            ((d.LLM, d.MN, d.M), lambda o: o['spec'].update(router={'gateway': {'refs': [{'name': gw}]}})),
            ((d.GATE, d.INGRESS, gw), lambda o: o['metadata'].update(ownerReferences=[{'name': 'elsewhere'}])),
            ((d.ROUTE, d.INGRESS, gw + '-access'), lambda o: o['spec']['to'].update(name=gw + '-other-service')),
            ((d.ROUTE, d.INGRESS, gw + '-access'), lambda o: o['spec'].update(host=HOST))]:
            oc = baseline(gw)
            change(oc.store[key])
            with self.subTest(key=key), self.assertRaises(d.Stop):
                d.Plan(oc).inventory()
            self.assertFalse(oc.writes)

    def test_shared_lab_gateway(self):
        gw = 'rails-lab-gateway'
        for kind, project, name, sp in [
                (d.GATE, d.INGRESS, d.LAB, {}),
                (d.AT, d.MG, 'customer', {'gateway': {'name': gw}}),
                (d.TC, 'other', 'default-tenant', {'gatewayRef': {'name': gw}}),
                (d.LLM, 'another', 'other', {'router': {'gateway': {'refs': [{'name': gw}]}}}),
                (d.ROUTE, d.INGRESS, 'customer', {'to': {'name': gw + '-openshift-default'}}),
                ('httproutes.gateway.networking.k8s.io', 'another', 'other',
                 {'parentRefs': [{'name': gw, 'namespace': d.INGRESS}]})]:
            oc = baseline(gw)
            oc.put(kind, project, name, sp, labels=LAB)
            with self.subTest(kind=kind), self.assertRaises(d.Stop):
                d.Plan(oc).inventory()
            self.assertFalse(oc.writes)

    def test_route_service_reference_conflict(self):
        self.oc.put('services', d.INGRESS, d.LAB + '-openshift-default',
                    labels={'gateway.networking.k8s.io/gateway-name': d.GW})
        with self.assertRaises(d.Stop):
            d.Plan(self.oc).inventory()
        self.assertFalse(self.oc.writes)

    def test_orphan_retry(self):
        for gw in d.LAB_GATEWAYS:
            for key in [(d.GATE, d.INGRESS, gw), (d.ROUTE, d.INGRESS, gw + '-access')]:
                oc = baseline(gw)
                p = d.Plan(oc).inventory()
                for kind, obj in p.stages['lab']:
                    if (kind, *d.idof(obj)) != key:
                        oc.store.pop((kind, *d.idof(obj)))
                oc.store.pop((d.TC, d.LN, 'default-tenant'))
                oc.store.pop(('pods', d.LM, 'model-gpu'))
                with self.subTest(gateway=gw, key=key):
                    p = d.Plan(oc).inventory()
                    self.assertEqual(p.lab_gateway, gw)
                    self.assertEqual([(k, *d.idof(v)) for k, v in p.stages['lab']], [key])
                    changed = deepcopy(oc)
                    changed.store[key]['metadata']['labels'].clear()
                    with self.assertRaises(d.Stop):
                        d.Plan(changed).inventory()
                    changed = deepcopy(oc)
                    changed.store[key]['spec'] = {}
                    with self.assertRaises(d.Stop):
                        d.Plan(changed).inventory()
                    p.delete_stage('lab')
                    self.assertNotIn(key, oc.store)

    def test_only_inert_preview_grants_are_retired(self):
        uid = d.uid(self.oc.store[d.AT, d.MG, d.T])
        labels = {d.OWNER: 'oss-dashboard-preview', 'demo.openshift.ai/tenant-uid': uid,
                  'demo.openshift.ai/mode': 'preview'}
        subjects = []
        for key, suffix in zip(d.OLD_PLANS, ('pii', 'protected')):
            group = 'oss-preview-' + suffix + '-' + uid
            subjects.append({'name': group})
            self.oc.put(d.GROUP, '', group, labels=labels, users=[])
            self.oc.put(d.SUB, d.T, 'preview-' + key, {'modelRefs': [TARGET],
                        'owner': {'groups': [{'name': group}]}}, labels=labels)
        self.oc.put(d.AUTH, d.T, 'preview-oss-access', {'modelRefs': [TARGET],
                    'subjects': {'groups': subjects}}, labels=labels)
        group_obj = self.oc.store[d.GROUP, '', subjects[0]['name']]
        group_obj['users'] = ['real-user']
        with self.assertRaises(d.Stop):
            d.Plan(self.oc).inventory()
        self.assertFalse(self.oc.writes)
        group_obj['users'] = []
        p = self.plan()
        self.assertEqual(len(p.stages['preview']), 5)
        d.apply(p, self.args)
        self.assertTrue(all((k, *d.idof(o)) not in self.oc.store for k, o in p.stages['preview']))
        self.assertIn((d.AUTH, d.T, 'existing-access'), self.oc.store)

    def test_block_old_gpu_reservation(self):
        self.oc.put('pods', d.LM, 'pending-gpu',
                    {'initContainers': [{'resources': {'requests': {'nvidia.com/mig-1g.5gb': '1'}}}]},
                    status={'phase': 'Pending'})
        with self.assertRaises(d.Stop):
            d.apply(self.plan(), self.args)
        self.assertFalse(any(row[0] == 'delete' for row in self.oc.writes))
        self.assertNotIn(('patch', d.LLM, d.MN, d.M), self.oc.writes)

    def test_503_stops_before_any_writes(self):
        self.management.side_effect = d.Stop('503 Service Unavailable')
        with self.assertRaisesRegex(d.Stop, '503'):
            d.apply(self.plan(), self.args)
        self.assertFalse(self.oc.writes or self.oc.dry or self.oc.permissions)
        self.assertFalse(list(self.args.plan.parent.glob('recovery-*')))

    def test_management_failure_before_delete(self):
        self.management.side_effect = [None, d.Stop('503')]
        with self.assertRaisesRegex(d.Stop, '503'):
            d.apply(self.plan(), self.args)
        self.assertFalse(any(row[0] == 'delete' for row in self.oc.writes))

    def test_reviewed_plan_drift(self):
        self.plan()
        self.oc.store[d.SUB, d.T, d.B]['spec']['priority'] = 42
        with self.assertRaises(d.Stop):
            d.apply(d.Plan(self.oc).inventory(), self.args)
        self.assertFalse(self.oc.writes)
        self.management.assert_not_called()

    def test_other_external_or_legacy_consumers(self):
        for kind, ns, alias, spec in [(d.EXT, 'unknown', 'extra', {}),
                                      (d.AUTH, d.T, 'another', {'modelRefs': [{'name': 'guard-ticket', 'namespace': 'ng-maas-ticket'}]}),
                                      (d.SUB, d.T, 'another', {'modelRefs': [LAB_TARGET]}),
                                      (d.POL, d.LN, 'foreign', {})]:
            oc = baseline()
            oc.put(kind, ns, alias, spec)
            with self.subTest(alias=alias), self.assertRaises(d.Stop):
                d.Plan(oc).inventory()
            self.assertFalse(oc.writes)

    def test_refuse_conflicting_guards_wrong_owner_and_ambiguous_mapping(self):
        for key, change in [((d.AT, d.MG, d.T), lambda obj: obj['spec'].update(guardrails=[d.INJ])),
                            ((d.SUB, d.T, d.A), lambda obj: obj['spec']['modelRefs'][1].update(guardrails=[d.INJ])),
                            ((d.SUB, d.T, d.B), lambda obj: obj['spec']['modelRefs'].append(TARGET)),
                            ((d.AUTH, d.T, 'existing-access'), lambda obj: obj['spec'].update(modelRefs=[])),
                            ((d.GATE, d.INGRESS, d.LAB), lambda obj: obj['metadata']['labels'].clear()),
                            ((d.SUB, d.T, 'guard-ticket-plan'), lambda obj: obj['spec']['modelRefs'].append(TARGET)),
                            ((d.SUB, d.T, 'guard-ticket-plan'), lambda obj: obj['metadata'].update(annotations={d.HOLD: 'true'}))]:
            oc = baseline()
            change(oc.store[key])
            with self.subTest(key=key), self.assertRaises(d.Stop):
                d.Plan(oc).inventory()
            self.assertFalse(oc.writes)

    def test_unrelated_consumer_keeps_shared_secret(self):
        self.oc.put('deployments.apps', 'ng-maas-ticket', 'other',
                    {'template': {'spec': {'volumes': [{'secret': {'secretName': 'shared-model-auth'}}]}}})
        p = self.plan()
        self.assertTrue(any('shared-model-auth' in msg for msg in p.notes))
        d.apply(p, self.args)
        self.assertIn(('secrets', 'ng-maas-ticket', 'shared-model-auth'), self.oc.store)

    def test_translation_false_includes_output(self):
        self.oc.store[d.TC, d.T, 'default-tenant']['spec']['apiTranslation']['enabled'] = False
        d.apply(self.plan(), self.args)
        checks = self.oc.store[d.POL, d.T, 'oss-checks']['spec']['checks']
        self.assertEqual(checks[0]['phases'], ['Input', 'Output'])
        self.assertEqual(checks[1]['phases'], ['Input'])


if __name__ == '__main__':
    unittest.main()
