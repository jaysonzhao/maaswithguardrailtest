"""Run offline with python3 -B scripts/test_retire.py. No oc process is invoked."""
import unittest
from copy import deepcopy

import retire as r
from cluster import Stop


class FakePlan:
    def __init__(self):
        self.oc = self
        self.items, self.deleted, self.warnings = {}, [], []
        self.deny = ''

    def add(self, kind, ns, name, spec=None, labels=None, **fields):
        obj = {'metadata': {'name': name, 'namespace': ns, 'uid': f'{ns}-{kind}-{name}', 'resourceVersion': '9',
                            'labels': labels or {}}, **fields}
        if spec is not None:
            obj['spec'] = spec
        self.items[kind, ns, name] = obj
        return obj

    def get(self, kind, ns, name):
        if kind == 'secrets':
            raise AssertionError('Full Secret read')
        return deepcopy(self.items.get((kind, ns, name), {}))

    def secret(self, ns, name):
        item = self.items.get(('secrets', ns, name))
        return {'metadata': deepcopy(item['metadata'])} if item else {}

    def ls(self, kind, ns):
        if kind == self.deny:
            raise Stop('Forbidden')
        if kind == 'secrets':
            raise AssertionError('Secret collection read')
        return [deepcopy(obj) for (k, n, _), obj in self.items.items() if k == kind and ns in (n, '*')]

    def list(self, kind):
        return self.ls(kind, '*')

    def delete(self, kind, obj):
        self.deleted.append((kind, *r.key(obj)))

    def keep(self, warning):
        self.warnings.append(warning)


def demo(profile='privacy'):
    p = FakePlan()
    ns, alias = 'ng-maas-' + profile, 'guard-' + profile
    owner = {r.PART: r.OWNER}
    p.add('namespaces', '', ns, labels=owner.copy())
    for kind, suffix in [(r.SUB, '-plan'), (r.AUTH, '-access')]:
        p.add(kind, r.TENANT, alias + suffix,
              {'modelRefs': [{'name': alias, 'namespace': ns}]}, owner.copy())
    p.add(r.REF, ns, alias, {'modelRef': {'name': alias, 'kind': 'ExternalModel'}},
          status={'resolvedTenantRef': r.TENANT})
    p.add(r.EXT, ns, alias, {'externalProviderRefs': [{'ref': {'name': alias + '-provider'}}]})
    p.add(r.PROVIDER, ns, alias + '-provider', {'provider': 'openai', 'endpoint': alias + '.example.org',
        'auth': {'type': 'apikey', 'secretRef': {'name': 'nemo-provider-key'}}})
    p.add('routes.route.openshift.io', ns, 'rails', {'host': alias + '.example.org'})
    p.add(r.NEMO, ns, 'rails', {'nemoConfigs': [{'name': profile, 'configMaps': ['rails-config'], 'default': True}],
        'env': [{'name': 'OPENAI_API_KEY', 'valueFrom': {'secretKeyRef': {'name': 'shared-model-auth'}}}],
        'caBundleConfig': {'configMapName': 'model-ca'}})
    p.add(r.RB, ns, 'maas-nemo-view', roleRef={'kind': 'ClusterRole', 'name': 'view'},
          subjects=[{'name': 'maas-nemo', 'kind': 'ServiceAccount', 'namespace': ns}])
    p.add(r.SA, ns, 'maas-nemo')
    p.add('secrets', ns, 'nemo-provider-key', labels={'inference.llm-d.ai/ipp-managed': 'true'})
    p.add('secrets', ns, 'shared-model-auth')
    p.add('configmaps', ns, 'rails-config', data={'config.yaml': '', 'rails.co': ''})
    p.add('configmaps', ns, 'model-ca', data={'ca-bundle.crt': ''})
    name = 'guardrail-lab-reader'
    p.add(r.ROLE, ns, name, labels={r.MANAGER: 'guardrail-lab'}, rules=[
        {'apiGroups': ['maas.opendatahub.io'], 'resources': ['maasmodelrefs'],
         'verbs': ['get'], 'resourceNames': [alias]}])
    p.add(r.RB, ns, name, labels={r.MANAGER: 'guardrail-lab'}, roleRef={'kind': 'Role', 'name': name},
          subjects=[{'name': 'guardrail-lab', 'kind': 'ServiceAccount', 'namespace': 'maas-guardrails-ui'}])
    return p


class Retirement(unittest.TestCase):
    ns = 'ng-maas-privacy'

    def test_both_stacks_then_rerun(self):
        p = demo()
        p.items.update(demo('ticket').items)
        p.add(r.REF, 'llm', 'gpt-oss-20b', {'modelRef': {'name': 'gpt-oss-20b', 'kind': 'LLMInferenceService'}})
        p.add(r.SUB, r.TENANT, 'gpt-oss-20b-free', {'modelRefs': [{'name': 'gpt-oss-20b', 'namespace': 'llm'}]})
        r.inventory(p)
        self.assertEqual(len(p.deleted), 28)
        self.assertEqual([x[0] for x in p.deleted[:8]], [r.SUB, r.AUTH, r.REF, r.EXT] * 2)
        self.assertFalse(p.warnings)
        for target in p.deleted:
            self.assertNotIn(target[0], ('namespaces', 'routes.route.openshift.io'))
            self.assertNotIn('gpt-oss-20b', target[2])
            p.items.pop(target)
        p.deleted.clear()
        r.inventory(p)
        self.assertFalse(p.deleted)
        r.inventory(FakePlan())

    def test_drift_blocks_both_deletion_queues(self):
        for part in ['grant', 'ref', 'project', 'provider', 'other', 'legacy', 'link']:
            with self.subTest(part=part):
                p = demo()
                p.items.update(demo('ticket').items)
                ns, alias = 'ng-maas-ticket', 'guard-ticket'
                if part == 'grant':
                    p.items[r.AUTH, r.TENANT, alias + '-access']['spec']['modelRefs'].append({'name': 'second'})
                elif part == 'ref':
                    p.items[r.REF, ns, alias]['status']['resolvedTenantRef'] = 'other'
                elif part == 'project':
                    p.items['namespaces', '', ns]['metadata']['labels'] = {}
                elif part == 'provider':
                    p.items[r.EXT, ns, alias]['spec']['externalProviderRefs'][0]['ref']['name'] = 'different'
                elif part == 'other':
                    p.add(r.SUB, 'other', 'someone', {'modelRefs': [{'name': alias, 'namespace': ns}]})
                elif part == 'legacy':
                    p.add(r.OLD, ns, alias)
                else:
                    p.add(r.REF, ns, 'different', {'modelRef': {'kind': 'ExternalModel', 'name': alias}})
                with self.assertRaises(Stop):
                    r.inventory(p)
                self.assertFalse(p.deleted)

    def test_shared_provider_or_nemo(self):
        for variant in ('shared', 'endpoint', 'policy'):
            with self.subTest(variant=variant):
                p = demo()
                if variant == 'shared':
                    p.add(r.EXT, 'other', 'other', {'externalProviderRefs': [
                        {'ref': {'name': 'guard-privacy-provider', 'namespace': self.ns}}]})
                elif variant == 'endpoint':
                    p.add(r.PROVIDER, 'other', 'other', {'endpoint': 'https://guard-privacy.example.org/v1'})
                else:
                    p.add(r.POLICY, 'other', 'other',
                          {'provider': {'nemo': {'ref': {'name': 'rails', 'namespace': self.ns}}}})
                r.inventory(p)
                if variant == 'shared':
                    self.assertNotIn((r.PROVIDER, self.ns, 'guard-privacy-provider'), p.deleted)
                self.assertNotIn((r.NEMO, self.ns, 'rails'), p.deleted)
                self.assertFalse(any(x[0] == 'secrets' for x in p.deleted))
                self.assertTrue(p.warnings)

    def test_shared_secret_and_config(self):
        p = demo()
        p.add(r.PROVIDER, 'other', 'other', {'auth': {'secretRef': {
            'name': 'nemo-provider-key', 'namespace': self.ns}}})
        p.add('jobs.batch', self.ns, 'unrelated', {'template': {'spec': {'volumes': [
            {'secret': {'secretName': 'shared-model-auth'}}, {'configMap': {'name': 'model-ca'}}]}}})
        r.inventory(p)
        self.assertNotIn(('secrets', self.ns, 'shared-model-auth'), p.deleted)
        self.assertNotIn(('secrets', self.ns, 'nemo-provider-key'), p.deleted)
        self.assertNotIn(('configmaps', self.ns, 'model-ca'), p.deleted)
        self.assertNotIn((r.SA, self.ns, 'maas-nemo'), p.deleted)
        self.assertIn(('configmaps', self.ns, 'rails-config'), p.deleted)

    def test_partial_or_unproven_ancillary_cleanup(self):
        p = demo()
        p.items.pop((r.EXT, self.ns, 'guard-privacy'))
        p.items.pop((r.REF, self.ns, 'guard-privacy'))
        p.items[r.ROLE, self.ns, 'guardrail-lab-reader']['rules'][0]['verbs'].append('update')
        p.deny = 'pods'
        r.inventory(p)
        self.assertIn((r.SUB, r.TENANT, 'guard-privacy-plan'), p.deleted)
        self.assertNotIn((r.ROLE, self.ns, 'guardrail-lab-reader'), p.deleted)
        self.assertEqual([k for k, _, _ in p.deleted], [r.SUB, r.AUTH])
        self.assertTrue(p.warnings)

    def test_interrupted_cleanup_preserves_unproven_leftovers(self):
        p = demo()
        for key in list(p.items):
            if key[0] not in ('namespaces', 'secrets', 'configmaps', r.SA):
                del p.items[key]
        r.inventory(p)
        self.assertFalse(p.deleted)
        self.assertTrue(any('shared-model-auth' in x for x in p.warnings))
        self.assertTrue(any('maas-nemo' in x for x in p.warnings))

    def test_dependent_pods_and_third_party_secret(self):
        p = demo()
        p.items['secrets', self.ns, 'shared-model-auth']['metadata']['ownerReferences'] = [{'controller': True}]
        parent = p.items[r.NEMO, self.ns, 'rails']
        for kind in ('deployments.apps', 'replicasets.apps', 'pods'):
            child = p.add(kind, self.ns, 'rails-instance', {'volumes': [{'configMap': {'name': 'rails-config'}}]})
            child['metadata']['ownerReferences'] = [{'uid': parent['metadata']['uid'], 'controller': True}]
            parent = child
        r.inventory(p)
        self.assertIn(('configmaps', self.ns, 'rails-config'), p.deleted)
        self.assertNotIn(('secrets', self.ns, 'shared-model-auth'), p.deleted)


if __name__ == '__main__':
    unittest.main()
