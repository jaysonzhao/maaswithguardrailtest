#!/usr/bin/env python3
"""Default-tenant migration. A reviewed plan is data only and cannot select write targets."""
import argparse
import datetime as dt
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import sys
import time
import types

from cluster import Cluster, Stop
import retire

ROOT = Path(__file__).resolve().parents[1]
VERSION = '2.0.1'
T, MG, INGRESS, GW = 'models-as-a-service', 'ai-tenants', 'openshift-ingress', 'maas-default-gateway'
LAB, LN, LM = 'rails-lab', 'ai-tenant-rails-lab', 'oss-rails-lab'
LAB_GATEWAYS = (LAB, LAB + '-gateway')
LAB_CLASSES = ('openshift-default', 'data-science-gateway-class')
M, MN = 'gpt-oss-20b', 'llm'
A, B = M + '-free', M + '-premium'
OLD_PLANS = ('oss-pii-only', 'oss-protected')
MGROUP = '.maas.opendatahub.io'
AT, TC, MR, SUB, AUTH = [k + MGROUP for k in ('aitenants', 'maastenantconfigs', 'maasmodelrefs', 'maassubscriptions', 'maasauthpolicies')]
NEMO = 'nemoguardrails.trustyai.opendatahub.io'
POL = 'aiguardrails.aigateway.opendatahub.io'
LLM = 'llminferenceservices.serving.kserve.io'
GATE = 'gateways.gateway.networking.k8s.io'
ROUTE = 'routes.route.openshift.io'
GROUP = 'groups.user.openshift.io'
EXT = 'externalmodels.inference.opendatahub.io'
LEGACY = 'externalmodels' + MGROUP
OWNER, TAG = 'app.kubernetes.io/managed-by', 'demo.openshift.ai/tenant'
LABEL = 'maas.opendatahub.io/gateway-access-' + LAB
PAUSE = 'serving.kserve.io/stop'
HOLD = 'maas.opendatahub.io/retain-api-keys-on-delete'
PPI = ['payload-processing-' + T, T + '-payload-processing', 'payload-processing-' + GW, 'payload-processing']
EXTERNAL = {('ng-maas-privacy', 'guard-privacy'), ('ng-maas-ticket', 'guard-ticket')}


def require(value, why):
    if not value:
        raise Stop(why)


def asset(name):
    return json.loads((ROOT / 'assets' / (name + '.json')).read_text())


PII, INJ = asset('tenant-pii'), asset('premium-injection')


def meta(obj):
    return obj.get('metadata', {})


def name(obj):
    return meta(obj).get('name', '')


def ns(obj):
    return meta(obj).get('namespace', '')


def idof(obj):
    return ns(obj), name(obj)


def uid(obj):
    return meta(obj).get('uid', '')


def spec(obj):
    return obj.get('spec') or {}


def status(obj):
    return obj.get('status') or {}


def labels(obj):
    return meta(obj).get('labels') or {}


def ann(obj):
    return meta(obj).get('annotations') or {}


def owned(obj, tenant=LAB):
    return labels(obj).get(OWNER) == 'maas-oss-demo' and labels(obj).get(TAG) == tenant


def healthy(obj, condition='Ready'):
    return any(c.get('type') == condition and c.get('status') == 'True' and
               c.get('observedGeneration') in (None, meta(obj).get('generation')) for c in status(obj).get('conditions', []))


def ident(kind, obj):
    return '/'.join(filter(None, (kind, ns(obj), name(obj))))


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def fingerprint(kind, obj):
    # Exclude changing status, generated credentials and annotations containing applied manifests.
    fields = {k: obj.get(k) for k in ('spec', 'users', 'subjects', 'roleRef', 'rules', 'automountServiceAccountToken')}
    fields.update(uid=uid(obj), labels=labels(obj), owners=meta(obj).get('ownerReferences'), stop=ann(obj).get(PAUSE), hold=ann(obj).get(HOLD),
                  auth=ann(obj).get('security.opendatahub.io/enable-auth'))
    if kind in ('secrets', 'configmaps'):
        fields['version'] = meta(obj).get('resourceVersion')
    return digest(fields)


def wait(message, check, timeout=600):
    print('Waiting for ' + message, flush=True)
    until = time.monotonic() + timeout
    while True:
        value = check()
        if value:
            return value
        if time.monotonic() >= until:
            raise Stop('Timed out waiting for ' + message + '. Inspect conditions and events. Re-plan before retrying.')
        time.sleep(5)


def model_ids(obj):
    return [(x.get('namespace'), x.get('name')) for x in spec(obj).get('modelRefs', [])]


def check_target(ref):
    model = spec(ref).get('modelRef') or {}
    require(idof(ref) == (MN, M) and model.get('kind') == 'LLMInferenceService' and
            model.get('name') == M and (model.get('namespace') or MN) == MN and
            (spec(ref).get('tenantRef') or T) == T and status(ref).get('resolvedTenantRef') == T,
            'Expected an existing llm/gpt-oss-20b reference resolved to models-as-a-service.')


def index_for(sub):
    matches = [i for i, pair in enumerate(model_ids(sub)) if pair == (MN, M)]
    require(len(matches) == 1, f'{name(sub)} must have exactly one llm/gpt-oss-20b model entry.')
    return matches[0]


def guardops(obj, binding, index=None):
    parent = spec(obj) if index is None else spec(obj)['modelRefs'][index]
    path = '/spec' + ('' if index is None else '/modelRefs/' + str(index)) + '/guardrails'
    items = parent.get('guardrails') or []
    matching = [x for x in items if x.get('ref', {}).get('name') == 'oss-checks']
    require(not matching or matching == [binding], f'Unexpected selection of oss-checks on {name(obj)}. Resolve the conflict first.')
    if matching:
        return []
    if parent.get('guardrails') is None:
        return [{'op': 'add', 'path': path, 'value': [binding]}]
    return [{'op': 'add', 'path': path + '/-', 'value': binding}]


def profile(translation):
    guard = asset('guardrail')
    if translation is False:
        guard['spec']['checks'][0]['phases'].append('Output')
    return guard


def same_config(live, desired):
    s, expected = spec(live), spec(desired)
    if desired['kind'] == 'NemoGuardrails':
        configs = lambda obj: sorted((v.get('name'), tuple(v.get('configMaps', [])), bool(v.get('default'))) for v in obj.get('nemoConfigs', []))
        return (s.get('aiGatewayMode') is True and s.get('exposeRoute') is False and
                ann(live).get('security.opendatahub.io/enable-auth') == 'true' and configs(s) == configs(expected))
    checks = lambda obj: sorted((c.get('name'), c.get('configId'), sorted(c.get('phases', []))) for c in obj.get('checks', []))
    return (s.get('provider', {}).get('nemo', {}).get('ref', {}).get('name') == 'oss-nemo' and
            checks(s) == checks(expected))


def phase_ok(obj, phase):
    return status(obj).get('phase') == phase and not meta(obj).get('deletionTimestamp')


def gpu_pods(rows):
    out = []
    for pod in rows:
        if status(pod).get('phase') in ('Succeeded', 'Failed'):
            continue
        containers = spec(pod).get('containers', []) + spec(pod).get('initContainers', [])
        if any(re.search(r'(^|/)(gpu|mig-.+)$', key) and str(value) != '0' for c in containers
               for group in ('requests', 'limits') for key, value in c.get('resources', {}).get(group, {}).items()):
            out.append(name(pod))
    return out


def external_conflicts(p, allow_targets):
    used = {key for k in (SUB, AUTH) for s in p.list(k) if ns(s) == T for key in model_ids(s)}
    conflicts = []
    for api in (EXT, LEGACY):
        for obj in p.list(api):
            refs = spec(obj).get('gatewayRefs') or []
            if allow_targets and api == EXT and idof(obj) in EXTERNAL:
                continue
            if not refs or any(not g.get('name') or (g['name'] == GW and (g.get('namespace') or INGRESS) == INGRESS) for g in refs):
                conflicts.append(ident(api, obj))
    for r in p.list(MR):
        model = spec(r).get('modelRef') or {}
        require(model.get('kind') and model.get('name'), 'Incomplete MaaSModelRef ' + ident(MR, r))
        if model['kind'] != 'ExternalModel':
            continue
        if allow_targets and idof(r) in EXTERNAL:
            continue
        want, got = spec(r).get('tenantRef'), status(r).get('resolvedTenantRef')
        if (not (got or want) or T in (want, got) or (want and got and want != got) or idof(r) in used
                or (model.get('namespace') or ns(r), model['name']) in EXTERNAL):
            conflicts.append(ident(MR, r))
    require(not conflicts, 'Unresolved or additional external model conflicts. No broad deletion allowed: ' + ', '.join(conflicts))


class Plan:
    def __init__(self, oc):
        self.oc, self.cache, self.deletes, self.notes = oc, {}, [], []
        self.pinned, self.labels, self.creates, self.binds = {}, [], [], []
        self.lab_detach, self.old, self.oldref = [], {}, {}
        self.target, self.trans = {}, None
        self.hosts, self.stages, self.survivors = [], {}, []
        self.lab_tenant = {}
        self.lab_gateway = ''

    def list(self, kind):
        if kind not in self.cache:
            if kind == LEGACY and not self.oc.get('customresourcedefinitions.apiextensions.k8s.io', '', kind):
                self.cache[kind] = []
            else:
                self.cache[kind] = self.oc.ls(kind, '*')
        return self.cache[kind]

    def select(self, kind, project, key):
        if kind in self.cache:
            return next((o for o in self.cache[kind] if idof(o) == (project, key)), {})
        return self.oc.get(kind, project, key)

    def pin(self, kind, obj):
        require(name(obj) and uid(obj) and not meta(obj).get('deletionTimestamp'),
                'Missing, deleting or unverified ' + ident(kind, obj))
        self.pinned[ident(kind, obj)] = fingerprint(kind, obj)
        return obj

    def must(self, kind, project, key):
        obj = self.select(kind, project, key)
        require(obj and idof(obj) == (project, key), 'Missing required ' + '/'.join((kind, project, key)))
        return self.pin(kind, obj)

    def secret(self, project, key):
        # Emit only metadata through oc, never secret values or last-applied annotations.
        tpl = ('go-template={{.metadata.uid}} {{.metadata.resourceVersion}} '
               '{{if .metadata.ownerReferences}}owned{{else}}none{{end}} '
               '{{if .metadata.deletionTimestamp}}deleting{{else}}active{{end}}'
               '{{range $k, $v := .metadata.labels}} {{$k}}={{$v}}{{end}}')
        output = self.oc.call('get', 'secrets', key, '-n', project, '--ignore-not-found', '-o', tpl).strip()
        if not output:
            return {}
        fields = output.split()
        require(len(fields) >= 4 and fields[2] in ('owned', 'none') and fields[3] in ('deleting', 'active')
                and all('=' in pair for pair in fields[4:]), 'Could not verify Secret metadata.')
        include = ('inference.llm-d.ai/ipp-managed', 'app.kubernetes.io/part-of', OWNER)
        select = {k: v for k, v in (item.split('=', 1) for item in fields[4:]) if k in include}
        return {'apiVersion': 'v1', 'kind': 'Secret', 'metadata': {'name': key, 'namespace': project,
                'uid': fields[0], 'resourceVersion': fields[1], 'labels': select,
                'ownerReferences': [{'controller': True}] if fields[2] == 'owned' else [],
                'deletionTimestamp': 'pending' if fields[3] == 'deleting' else None}}

    def delete(self, kind, obj):
        if not obj:
            return
        self.pin(kind, obj)
        require(ann(obj).get(HOLD) != 'true', 'Retain-keys annotation requires review on ' + ident(kind, obj))
        require(kind != 'namespaces' and idof(obj) not in ((MG, T), (MN, M), (INGRESS, GW), (T, A), (T, B)),
                'Protected object ' + ident(kind, obj))
        if not any(ident(k, o) == ident(kind, obj) for k, o in self.deletes):
            self.deletes.append((kind, obj))

    def keep(self, message):
        self.notes.append(message)

    def stage(self, label):
        self.stages[label] = list(self.deletes)
        self.deletes = []

    def inventory(self):
        tenant = self.must(AT, MG, T)
        gw = status(tenant).get('gatewayRef') or {}
        require(status(tenant).get('tenantNamespace') == T and gw.get('name') == GW and gw.get('namespace') == INGRESS,
                'Default tenant has an unexpected gateway or namespace.')
        gateway = self.must(GATE, INGRESS, GW)
        self.hosts = sorted(set(x['hostname'] for x in spec(gateway).get('listeners', [])
                                if x.get('protocol') == 'HTTPS' and x.get('port') == 443 and x.get('hostname') and '*' not in x['hostname']))
        require(self.hosts, 'No concrete default gateway HTTPS listener.')
        config = self.must(TC, T, 'default-tenant')
        self.trans = (spec(config).get('apiTranslation') or {}).get('enabled')
        self.infra = status(config).get('infraNamespace') or 'redhat-ai-gateway-infra'
        self.target = self.must(LLM, MN, M)
        require(not any(g.get('name') in LAB_GATEWAYS for g in spec(self.target).get('router', {}).get('gateway', {}).get('refs', [])),
                'The default model still points to the retiring gateway.')
        self.ref = self.must(MR, MN, M)
        check_target(self.ref)
        require(ann(self.target).get(PAUSE, 'false') in ('true', 'false'), 'Unexpected target stop annotation.')
        self.tenant = tenant
        self.gateway = gateway
        self.tc = config
        for k in (SUB, AUTH, MR, EXT, LEGACY):
            self.list(k)
        self.plans = [self.must(SUB, T, plan) for plan in (A, B)]
        for sub in self.plans:
            index_for(sub)
        external_conflicts(self, True)
        retire.inventory(self)
        self.stage('external')
        self.preview(tenant)
        self.stage('preview')
        self.lab()
        self.stage('lab')
        self.default_config()
        self.grants = [self.pin(AUTH, o) for o in self.list(AUTH) if ns(o) == T and
                       (MN, M) in model_ids(o) and name(o) != 'preview-oss-access']
        require(self.grants, 'Missing existing MaaSAuthPolicy for llm/gpt-oss-20b in models-as-a-service. Restore access first.')
        removed = {name(x) for group in self.stages.values() for k, x in group if k == SUB and ns(x) == T}
        self.survivors = sorted(name(o) for o in self.list(SUB) if ns(o) == T and name(o) not in removed)
        return self

    def preview(self, tenant):
        # Retire only this kit's inert preview entries, not active pre-existing subscriptions.
        uid_t = uid(tenant)
        groups = ['oss-preview-pii-' + uid_t, 'oss-preview-protected-' + uid_t]
        targets = [(SUB, T, 'preview-' + n) for n in OLD_PLANS] + [(AUTH, T, 'preview-oss-access')]
        targets += [(GROUP, '', g) for g in groups]
        for i, (kind, project, key) in enumerate(targets):
            obj = self.select(kind, project, key)
            if not obj:
                continue
            bits = labels(obj)
            require(bits.get(OWNER) == 'oss-dashboard-preview' and bits.get('demo.openshift.ai/tenant-uid') == uid_t
                    and bits.get('demo.openshift.ai/mode') == 'preview', 'Unrecognized preview owner ' + key)
            if kind == GROUP:
                require(not obj.get('users'), 'Preview group has live members ' + key)
                for k in (AUTH, SUB):
                    for entry in self.list(k):
                        principals = spec(entry).get('subjects' if k == AUTH else 'owner', {})
                        if key in [g.get('name') for g in principals.get('groups', [])]:
                            require((k, ns(entry), name(entry)) in targets, 'Preview group used by another grant.')
            else:
                sp = spec(obj)
                who = sp['owner'] if kind == SUB else sp['subjects']
                expected = [groups[i]] if kind == SUB else groups
                require(model_ids(obj) == [(MN, M)] and not who.get('users') and
                        sorted(g['name'] for g in who.get('groups', [])) == sorted(expected) and
                        not sp.get('guardrails') and not sp['modelRefs'][0].get('guardrails'),
                        'Preview is no longer inert ' + key)
            self.delete(kind, obj)

    def resolve_lab_gateway(self, tenant, mtc, model):
        """Use only current server objects. Neither policy names nor saved plans select a Gateway."""
        candidates = set()

        def observe(ref, source):
            require(isinstance(ref, dict) and ref.get('name') in LAB_GATEWAYS and
                    ref.get('namespace', INGRESS) == INGRESS,
                    'Unexpected gateway reference on ' + source)
            candidates.add(ref['name'])

        if tenant:
            observe(status(tenant).get('gatewayRef'), 'rails-lab AITenant status')
        for source, obj in (('AITenant', tenant), ('MaaSTenantConfig', mtc)):
            for ref in (spec(obj).get('gateway'), spec(obj).get('gatewayRef'), status(obj).get('gatewayRef')):
                if ref:
                    observe(ref, source)
        for ref in spec(model).get('router', {}).get('gateway', {}).get('refs', []):
            observe(ref, 'old GPT-OSS workload')

        gate, route = {}, {}
        for key in LAB_GATEWAYS:
            for kind, ident_key in ((GATE, key), (ROUTE, key + '-access')):
                obj = self.select(kind, INGRESS, ident_key)
                if not obj:
                    continue
                require(idof(obj) == (INGRESS, ident_key) and owned(obj) and not meta(obj).get('ownerReferences'),
                        'Unexpected owner of ' + ident(kind, obj) + '. Check lab gateway ownership.')
                candidates.add(key)
                if kind == GATE:
                    gate = obj
                else:
                    route = obj
        require(len(candidates) <= 1, 'Conflicting rails-lab gateway names. Reconcile the live references before retirement.')
        self.lab_gateway = next(iter(candidates), '')
        require(not tenant or gate, 'Cannot verify the Gateway of the existing rails-lab tenant.')
        # Exact kit signatures also identify remaining objects on a retry after tenant finalization.
        cls = spec(gate).get('gatewayClassName')
        if gate:
            listeners = spec(gate).get('listeners') or []
            require(cls in LAB_CLASSES and len(listeners) == 1, 'Unexpected class or shared lab Gateway listeners.')
            listener = listeners[0]
            rules = listener.get('allowedRoutes', {}).get('namespaces', {})
            host = listener.get('hostname') or ''
            require(listener.get('port') == 443 and listener.get('protocol') == 'HTTPS' and
                    listener.get('tls', {}).get('mode', 'Terminate') == 'Terminate' and host and '*' not in host and
                    host not in self.hosts and rules.get('from') == 'Selector' and
                    rules.get('selector', {}).get('matchLabels') == {LABEL: 'true'},
                    'Unexpected lab Gateway listener, hostname or access selector.')
        if route:
            dest = spec(route).get('to') or {}
            host = spec(route).get('host') or ''
            services = {self.lab_gateway + '-' + c for c in ((cls,) if gate else LAB_CLASSES)}
            require(dest.get('kind', 'Service') == 'Service' and dest.get('name') in services and
                    not spec(route).get('alternateBackends') and spec(route).get('tls', {}).get('termination') == 'passthrough'
                    and host and '*' not in host and host not in self.hosts and
                    (not gate or host == listener.get('hostname')), 'Unexpected old gateway Route host, TLS or Service.')
            service = self.select('services', INGRESS, dest['name'])
            for label in ('gateway.networking.k8s.io/gateway-name', 'istio.io/gateway-name'):
                require(labels(service).get(label, self.lab_gateway) == self.lab_gateway,
                        'The old Route targets a Service labeled for another Gateway.')
            for ref in meta(service).get('ownerReferences') or []:
                if ref.get('kind') == 'Gateway':
                    require(ref.get('name') == self.lab_gateway and (not gate or ref.get('uid') == uid(gate)),
                            'Service ownership conflicts with the retiring Gateway.')
        return gate, route

    def lab(self):
        tenant = self.select(AT, MG, LAB)
        self.lab_tenant = tenant
        project = self.select('namespaces', '', LM)
        mtc = self.select(TC, LN, 'default-tenant')
        model = self.select(LLM, LM, M)
        ref = self.select(MR, LM, M)
        self.old, self.oldref = model, ref
        gate, route = self.resolve_lab_gateway(tenant, mtc, model)
        require(all(name(c) == 'default-tenant' for c in self.oc.ls(TC, LN)),
                'Unexpected additional tenant configuration in ai-tenant-rails-lab.')
        for r in self.list(MR):
            require(ns(r) != LN, 'Unexpected model reference inside the retiring tenant namespace.')
            if idof(r) == (LM, M):
                continue
            dest = spec(r).get('modelRef') or {}
            require(LAB not in (spec(r).get('tenantRef'), status(r).get('resolvedTenantRef')) and
                    (dest.get('namespace') or ns(r), dest.get('name')) != (LM, M),
                    'Another model uses rails-lab or its backend: ' + ident(MR, r))
        for s in self.list(SUB) + self.list(AUTH):
            if ns(s) != LN:
                require(all(x[0] != LM for x in model_ids(s)), 'Another tenant uses a rails-lab model: ' + name(s))
                require('system:serviceaccount:' + LM + ':' not in json.dumps(spec(s)), 'Another tenant uses a lab identity: ' + name(s))
        if tenant:
            g = status(tenant).get('gatewayRef') or {}
            require(owned(tenant) and status(tenant).get('tenantNamespace') == LN and
                    g.get('name') == self.lab_gateway and g.get('namespace') == INGRESS,
                    'Unverified rails-lab AITenant. Refusing a tenant-wide cascade.')
            require(not spec(mtc).get('guardrails'), 'Additional tenant guardrails in rails-lab. Review consumers.')
            attachments = spec(tenant).get('guardrails') or []
            require(attachments in ([], [PII]), 'Custom rails-lab guardrail bindings found.')
            if attachments:
                self.lab_detach = [{'op': 'test', 'path': '/spec/guardrails/0', 'value': PII},
                                   {'op': 'remove', 'path': '/spec/guardrails/0'}]
        elif mtc:
            raise Stop('A rails-lab tenant config remains without its AITenant. Check finalizers and controller recovery.')
        if model or ref:
            require(owned(project), 'The old model project is not marked as this lab.')
        if model:
            require(owned(model) and ann(model).get(PAUSE, 'false') in ('true', 'false') and
                    spec(model).get('model', {}).get('name') == M and
                    [(x.get('name'), x.get('namespace')) for x in
                     spec(model).get('router', {}).get('gateway', {}).get('refs', [])] == [(self.lab_gateway, INGRESS)],
                    'Unverified old GPT-OSS workload. Refusing to stop it.')
        if ref:
            r = spec(ref).get('modelRef', {})
            require(owned(ref) and spec(ref).get('tenantRef') == LAB and
                    status(ref).get('resolvedTenantRef') in ('', None, LAB) and
                    r.get('kind') == 'LLMInferenceService' and r.get('name') == M and
                    (r.get('namespace') or LM) == LM, 'Unexpected rails-lab model reference.')
        if project:
            require(all(name(o) == M for o in self.oc.ls(LLM, LM)), 'Additional serving workloads in the old project.')
            if not model:
                require(not gpu_pods(self.oc.ls('pods', LM)), 'GPU pods remain with no verified lab serving resource.')
        user_ids = ['system:serviceaccount:' + LM + ':' + n for n in OLD_PLANS]
        for kind in (SUB, AUTH):
            for obj in sorted((o for o in self.list(kind) if ns(o) == LN), key=name):
                sub = kind == SUB
                require(owned(obj) and name(obj) in (OLD_PLANS if sub else ('oss-demo-access',))
                        and model_ids(obj) == [(LM, M)], 'Shared or unrelated lab resource ' + ident(kind, obj))
                who = spec(obj).get('owner' if sub else 'subjects', {})
                expected = [user_ids[OLD_PLANS.index(name(obj))]] if sub else user_ids
                require(not who.get('groups') and sorted(who.get('users', [])) == sorted(expected),
                        'Additional principals in ' + ident(kind, obj))
                self.delete(kind, obj)
        self.delete(MR, ref)
        self.delete(LLM, model)
        for key in OLD_PLANS:
            sa = self.select('serviceaccounts', LM, key)
            if sa:
                require(owned(sa) and owned(project), 'Unverified lab service account ' + key)
                self.delete('serviceaccounts', sa)
        for kind, key in ((POL, 'oss-checks'), (NEMO, 'oss-nemo')):
            for obj in self.oc.ls(kind, LN):
                require(name(obj) == key and owned(obj), 'Additional or foreign lab policy/provider ' + ident(kind, obj))
                self.delete(kind, obj)
        # Tenant finalization must run while the tenant API and its gateway still exist.
        self.delete(AT, tenant)
        if self.lab_gateway:
            self.check_gateway(self.lab_gateway)
        self.delete(ROUTE, route)
        self.delete(GATE, gate)
        lab_infra = status(mtc).get('infraNamespace') or self.infra
        for project_name in sorted({LM, lab_infra}):
            require(project_name not in (T, MG, MN, INGRESS, 'default') and project_name, 'Unexpected infrastructure namespace.')
            obj = self.select('namespaces', '', project_name)
            if labels(obj).get(LABEL) == 'true':
                if owned(tenant) or owned(gate) or (project_name == LM and owned(project)):
                    self.labels.append(self.pin('namespaces', obj))
                else:
                    self.keep('Unverified gateway access label on ' + project_name)

    def check_gateway(self, gateway, retiring=False):
        require(gateway in LAB_GATEWAYS, 'Unverified lab gateway.')
        for model in self.list(LLM):
            if not retiring and idof(model) == (LM, M):
                continue
            refs = ((spec(model).get('router') or {}).get('gateway') or {}).get('refs') or []
            require(not any(g.get('name') == gateway and g.get('namespace', INGRESS) == INGRESS for g in refs),
                    'Lab Gateway is in use by another LLMInferenceService.')
        services = {gateway + '-' + c for c in LAB_CLASSES}
        for route in self.oc.ls(ROUTE, INGRESS):
            if name(route) == gateway + '-access':
                continue
            destinations = [spec(route).get('to') or {}] + (spec(route).get('alternateBackends') or [])
            require(not any(d.get('name') in services for d in destinations),
                    'Another OpenShift Route uses the old Gateway Service.')

        for kind, source in ((AT, (MG, LAB)), (TC, (LN, 'default-tenant'))):
            for t in self.list(kind):
                if not retiring and idof(t) == source:
                    continue
                refs = (status(t).get('gatewayRef'), spec(t).get('gatewayRef'), spec(t).get('gateway'))
                require(not any(ref and ref.get('name') == gateway for ref in refs),
                        'Lab gateway reused by another tenant.')
        for api in (EXT, LEGACY):
            require(not any(g.get('name') == gateway for em in self.list(api) for g in spec(em).get('gatewayRefs', [])),
                    'Lab gateway is used by another external model.')
        # Only known operator routes and lab model references can use this gateway.
        for hr in self.list('httproutes.gateway.networking.k8s.io'):
            if any(g.get('name') == gateway and (g.get('namespace') or ns(hr)) == INGRESS for g in spec(hr).get('parentRefs', [])):
                backends = [b.get('name') for rule in spec(hr).get('rules', []) for b in rule.get('backendRefs', [])]
                require(not retiring and (ns(hr) in (LM, LN) or (backends and all(b == 'maas-api-' + LAB for b in backends))),
                        'Check another HTTPRoute attached to the rails-lab gateway: ' + name(hr))

    def default_config(self):
        desired = [(NEMO, asset('nemo')), (POL, profile(self.trans))]
        for kind, obj in desired:
            current = self.select(kind, T, name(obj))
            if current:
                self.pin(kind, current)
                require(owned(current, T) and same_config(current, obj),
                        'Existing ' + ident(kind, current) + ' is different or not managed by this demo. Review it before migration.')
            else:
                self.creates.append((kind, obj))
        # Do not remove a shared safeguard or claim an A/B difference on an unknown baseline.
        for obj in (self.tc, self.ref, *self.plans):
            require(not spec(obj).get('guardrails'), 'Review extra inherited or subscription-wide guardrails on ' + name(obj))
        require(all(b == PII for b in spec(self.tenant).get('guardrails') or []),
                'Unexpected tenant checks. Preserve existing policy and review before adding this demo.')
        free, paid = self.plans
        ia, ib = index_for(free), index_for(paid)
        require(not spec(free)['modelRefs'][ia].get('guardrails'), 'Free already has model-specific checks. No safeguard removed.')
        require(all(b == INJ for b in spec(paid)['modelRefs'][ib].get('guardrails') or []),
                'Unexpected premium model checks. No existing checks overwritten.')
        for k, obj, binding, i in ((AT, self.tenant, PII, None), (SUB, paid, INJ, ib)):
            ops = guardops(obj, binding, i)
            if ops:
                self.binds.append((k, obj, ops))
        deployments = {name(x) for x in self.oc.ls('deployments.apps', INGRESS)}
        self.pp = next((n for n in PPI if n in deployments), '')
        require(self.pp, 'No recognized default payload-processing Deployment. Check AI Gateway health.')

    def record(self):
        return {'version': VERSION, 'cluster': self.oc.server, 'context': digest(self.oc.context), 'hosts': self.hosts,
                'pinned': self.pinned, 'target': MN + '/' + M, 'policy': profile(self.trans),
                'labGateway': self.lab_gateway,
                'survivingSubscriptions': self.survivors,
                'delete': {stage: [ident(k, o) for k, o in rows] for stage, rows in self.stages.items()},
                'removeLabLabelFrom': [name(o) for o in self.labels],
                'create': [o for _, o in self.creates],
                'bindings': [{'target': ident(k, o), 'changes': ops} for k, o, ops in self.binds],
                'oldModelStop': bool(self.old), 'targetResume': ann(self.target).get(PAUSE) == 'true',
                'detachLabPII': self.lab_detach, 'retained': sorted(set(self.notes)), 'payloadDeployment': self.pp}

    def display(self):
        print('OpenShift server', self.oc.server)
        print('HTTPS listener candidates', ', '.join(self.hosts))
        print('KEEP  llm/gpt-oss-20b, both GPT plans, their membership, quotas and model mapping')
        print('CURRENT  model reference', status(self.ref).get('phase', 'unknown'),
              '  plans', ', '.join(name(x) + '=' + str(status(x).get('phase', 'unknown')) for x in self.plans))
        print('CURRENT  default gateway', GW, '  lab tenant', 'present' if self.lab_tenant else 'absent')
        if self.lab_gateway:
            print('RETIRE  verified lab gateway target', INGRESS + '/' + self.lab_gateway)
        print('CURRENT  guardrail definitions', 'need creation' if self.creates else 'present',
              '  bindings', 'need changes' if self.binds else 'match target')
        print('DEFAULT TENANT  API translation', self.trans, 'PII', profile(self.trans)['spec']['checks'][0]['phases'])
        print('TARGET  A', A, 'inherits PII. B', B, 'also checks prompt injection on llm/gpt-oss-20b.')
        print('Tenant-wide PII covers all remaining subscriptions:', ', '.join(self.survivors))
        if self.old:
            print('STOP  oss-rails-lab/gpt-oss-20b before retiring it')
        if ann(self.target).get(PAUSE) == 'true':
            print('RESUME  llm/gpt-oss-20b')
        for phase, rows in self.stages.items():
            for kind, obj in rows:
                print('DELETE', phase, ident(kind, obj))
        for obj in self.labels:
            print('REMOVE LABEL', LABEL, 'on', name(obj))
        for msg in self.notes:
            print('KEEP', msg)
        for kind, obj in self.creates:
            print('CREATE', ident(kind, obj))
        for kind, obj, ops in self.binds:
            print('ATTACH', ident(kind, obj), json.dumps(ops))
        print('Deletion of retired plans and rails-lab can permanently invalidate their API keys.')

    def current(self, kind, obj, optional=False):
        project, key = idof(obj)
        now = self.secret(project, key) if kind == 'secrets' else self.oc.get(kind, project, key)
        if not now and optional:
            return {}
        require(now and not meta(now).get('deletionTimestamp') and
                self.pinned.get(ident(kind, obj)) == fingerprint(kind, now),
                'Changed or missing ' + ident(kind, obj) + '. Re-plan before retrying.')
        return now

    def permission_checks(self):
        for rows in self.stages.values():
            for k, o in rows:
                self.oc.need('delete', k, ns(o), name(o))
        for k, obj in self.creates:
            self.oc.need('create', k, T)
        for k, obj, _ in self.binds:
            self.oc.need('patch', k, ns(obj), name(obj))
        for obj in self.labels:
            self.oc.need('patch', 'namespaces', '', name(obj))
        if self.lab_detach:
            self.oc.need('patch', AT, MG, LAB)
        for obj, paused in ((self.old, True), (self.target, False)):
            if obj and (ann(obj).get(PAUSE) == 'true') != paused:
                self.oc.need('patch', LLM, ns(obj), name(obj))
                self.oc.patch(LLM, obj, stop_ops(obj, paused), dry=True)

    def delete_stage(self, stage):
        detached = False
        for kind, original in self.stages[stage]:
            if stage == 'lab' and kind in (POL, NEMO, AT) and not detached:
                if self.lab_detach:
                    current = self.current(AT, self.lab_tenant)
                    result = self.oc.patch(AT, current, self.lab_detach)
                    self.pin(AT, result)
                detached = True
            if stage == 'lab' and kind == AT:
                fresh = Plan(self.oc)
                fresh.hosts = self.hosts
                gate, route = fresh.resolve_lab_gateway(self.current(AT, original), self.oc.get(TC, LN, 'default-tenant'), {})
                require(fresh.lab_gateway == self.lab_gateway, 'Tenant gateway changed during retirement.')
                self.current(GATE, gate)
                if route:
                    self.current(ROUTE, route)
                fresh.check_gateway(self.lab_gateway)
                require(all(name(c) == 'default-tenant' for c in self.oc.ls(TC, LN)), 'Unexpected tenant config. Tenant retained.')
                for api in (SUB, AUTH, NEMO, POL):
                    require(not self.oc.ls(api, LN), 'New lab consumers detected. Tenant retained.')
                require(not any(ns(x) == LN or LAB in (spec(x).get('tenantRef'), status(x).get('resolvedTenantRef'))
                                for x in self.oc.ls(MR, '*')), 'Additional references now use rails-lab.')
            if stage == 'lab' and kind in (GATE, ROUTE):
                require(not self.oc.get(AT, MG, LAB), 'The old gateway still has a tenant.')
                fresh = Plan(self.oc)
                fresh.hosts = self.hosts
                current_gate, current_route = fresh.resolve_lab_gateway({}, {}, {})
                require(fresh.lab_gateway in ('', self.lab_gateway), 'The lab gateway changed during retirement.')
                if kind == GATE:
                    require(not current_route, 'A lab Route reappeared. Retain the Gateway and re-plan.')
                if current_gate:
                    self.current(GATE, current_gate)
                fresh.check_gateway(self.lab_gateway, retiring=True)
            obj = self.current(kind, original, optional=True)
            if obj:
                print('Deleting', ident(kind, obj), flush=True)
                self.oc.delete(kind, obj, timeout=900 if kind == AT else 360)
        if stage == 'lab':
            require(not self.oc.get(AT, MG, LAB), 'Lab deletion did not finish. Leave finalizers intact.')
            for original in self.labels:
                obj = self.current('namespaces', original, optional=True)
                if obj:
                    path = '/metadata/labels/' + LABEL.replace('/', '~1')
                    self.oc.patch('namespaces', obj, [{'op': 'test', 'path': path, 'value': 'true'}, {'op': 'remove', 'path': path}])

def stop_ops(obj, pause):
    path = '/metadata/annotations/serving.kserve.io~1stop'
    if pause:
        if meta(obj).get('annotations') is None:
            return [{'op': 'add', 'path': '/metadata/annotations', 'value': {PAUSE: 'true'}}]
        return [{'op': 'add', 'path': path, 'value': 'true'}]
    return [{'op': 'test', 'path': path, 'value': 'true'}, {'op': 'remove', 'path': path}]


def default_ready(p):
    live = p.current(LLM, p.target)
    ref = p.current(MR, p.ref)
    check_target(ref)
    return (healthy(live) and ann(live).get(PAUSE) != 'true' and phase_ok(ref, 'Ready') and
            bool(status(ref).get('endpoint')) and any(phase_ok(p.current(AUTH, o), 'Active') for o in p.grants) and
            all(phase_ok(p.current(SUB, s), 'Active') for s in p.plans))


def switch(p):
    target = p.current(LLM, p.target)
    if p.old:
        old = p.current(LLM, p.old)
        if ann(old).get(PAUSE) != 'true':
            print('Stopping only oss-rails-lab/gpt-oss-20b.')
            p.old = p.pin(LLM, p.oc.patch(LLM, old, stop_ops(old, True)))
        def stopped():
            v = p.current(LLM, p.old)
            return (ann(v).get(PAUSE) == 'true' and not healthy(v) and
                    any(c.get('reason') == 'Stopped' for c in status(v).get('conditions', [])) and
                    not gpu_pods(p.oc.ls('pods', LM)))
        wait('KServe Stopped and no active GPU pods in oss-rails-lab', stopped, 900)
    if ann(target).get(PAUSE) == 'true':
        target = p.current(LLM, p.target)
        p.target = p.pin(LLM, p.oc.patch(LLM, target, stop_ops(target, False)))
    wait('llm/gpt-oss-20b and its endpoint Ready, an Active grant and both existing plans Active', lambda: default_ready(p), 1800)


def ensure_providers(p):
    for kind, obj in ((NEMO, asset('nemo')), (POL, profile(p.trans))):
        if any(k == kind for k, _ in p.creates):
            print('Creating', ident(kind, obj))
            p.pin(kind, p.oc.create(obj))
        def ready():
            live = p.current(kind, obj)
            require(same_config(live, obj), 'Effective provider or check definitions differ from plan.')
            if kind == NEMO:
                return phase_ok(live, 'Ready')
            for c in status(live).get('conditions', []):
                if c.get('type') == 'Accepted' and c.get('status') == 'False' and c.get('reason') == 'OutputChecksUnsupported':
                    raise Stop('Output checks rejected. Verify API translation and installed release. No binding was added.')
            return healthy(live, 'Accepted')
        wait('NeMo Ready' if kind == NEMO else 'AIGuardrail Accepted', ready, 1200 if kind == NEMO else 360)


def payload(p, changed, previous=None):
    if changed:
        # Allow asynchronous reconciliation to start, then require a stable, drained rollout.
        time.sleep(12)
    def ready():
        d = p.oc.get('deployments.apps', INGRESS, p.pp)
        s = status(d)
        if previous and uid(d) == uid(previous) and meta(d).get('generation') == meta(previous).get('generation'):
            return False
        selector = (spec(d).get('selector') or {}).get('matchLabels') or {}
        count = spec(d).get('replicas', 1)
        if not d or not selector or not count or s.get('observedGeneration') != meta(d).get('generation'):
            return False
        if any(s.get(k, 0) != count for k in ('updatedReplicas', 'availableReplicas', 'readyReplicas', 'replicas')):
            return False
        pods = [v for v in p.oc.ls('pods', INGRESS) if all(labels(v).get(k) == val for k, val in selector.items())]
        return len(pods) == count and all(healthy(v) and not meta(v).get('deletionTimestamp') for v in pods)
    wait('payload-processing ready with old pods drained', ready, 720)
    if changed:
        time.sleep(7)
        wait('stable payload-processing replicas', ready, 720)


def management(p, host, ca):
    require(host in p.hosts, 'Supply the trusted DNS name printed by plan with --gateway-host. No scheme or port.')
    # Use the separately testable diagnostic module. No key creation, inference or repair.
    path = ROOT / 'scripts' / 'maas-doctor.py'
    loader = importlib.util.spec_from_file_location('maas_doctor', path)
    module = importlib.util.module_from_spec(loader)
    loader.loader.exec_module(module)
    opts = types.SimpleNamespace(logs=False, action=None, gateway_host=host, ca=ca, backend=False,
                                 api_namespace=None, dashboard_namespace=None, check_db=False)
    try:
        oc = module.OC()
        require(oc.server == p.oc.server and oc.cmd[1] == '--context=' + p.oc.context, 'OpenShift context changed.')
        oc.cmd.append('--server=' + p.oc.server)
        d = module.Doctor(oc, opts)
        result = d.run()
        require(result != 1 and len(d.probes) == 3 and all(d.probes.values()),
                'Management verification incomplete. Resolve the 503 or authorization error before continuing. See references/repair-guide.md.')
    except module.Stop as e:
        raise Stop('MaaS management preflight stopped: ' + str(e)) from None


def check_providers(p):
    nemo = p.current(NEMO, asset('nemo'))
    policy = p.current(POL, profile(p.trans))
    require(phase_ok(nemo, 'Ready') and healthy(policy, 'Accepted'), 'The default provider or policy is no longer ready.')


def conflict_free(p):
    snap = Plan(p.oc)
    external_conflicts(snap, False)
    for k in (SUB, AUTH):
        for obj in snap.list(k):
            require(not any(x in EXTERNAL for x in model_ids(obj)), 'Stale grant still references an external alias.')
    check_providers(p)
    for k, o in ((GATE, p.gateway), (AT, p.tenant), (TC, p.tc), (MR, p.ref), (SUB, p.plans[0]), (SUB, p.plans[1])):
        p.current(k, o)


def attach(p):
    conflict_free(p)
    require(default_ready(p), 'Default model or subscriptions no longer ready.')
    for k, obj, changes in p.binds:
        p.oc.patch(k, p.current(k, obj), changes, dry=True)
    for k, obj, changes in p.binds:
        conflict_free(p)
        print('Installing', ident(k, obj), 'binding', flush=True)
        previous = p.oc.get('deployments.apps', INGRESS, p.pp)
        require(previous, 'Missing payload-processing Deployment. Check the gateway controller.')
        updated = p.oc.patch(k, p.current(k, obj), changes)
        p.pin(k, updated)
        if k == AT:
            p.tenant = updated
        else:
            p.plans[1] = updated
        payload(p, True, previous)
    if not p.binds:
        payload(p, False)
    wait('both GPT plans Active after attachment', lambda: default_ready(p), 480)


def validate(p):
    require(not any(p.stages.values()) and not p.labels and not p.old and not p.lab_tenant,
            'Retired resources are still present. Check the remaining inventory.')
    require(not p.creates and not p.binds, 'Missing native guardrail definitions or bindings.')
    require(default_ready(p), 'Default model or plans not ready.')
    require(phase_ok(p.must(NEMO, T, 'oss-nemo'), 'Ready') and healthy(p.must(POL, T, 'oss-checks'), 'Accepted'),
            'NeMo or policy not ready.')
    external_conflicts(p, False)
    payload(p, False)
    print('Bindings and workload readiness verified. This does not prove policy propagation. Run the comparison with both dashboard keys.')


def localfile(path, data):
    with path.open('x', encoding='utf-8') as f:
        os.fchmod(f.fileno(), 0o600)
        json.dump(data, f, indent=2, sort_keys=True)
        f.write('\n')


def backup(p, destination):
    """Preserve targeted, noncredential resource definitions. Never archive Secret bodies or applied annotations."""
    destination.mkdir(mode=0o700, parents=False, exist_ok=False)
    out = []
    objects = [(AT, p.tenant), (SUB, p.plans[0]), (SUB, p.plans[1]), (LLM, p.target)]
    objects += [row for batch in p.stages.values() for row in batch]
    for kind, o in objects:
        record = {'apiVersion': o['apiVersion'], 'kind': o['kind'], 'metadata':
                  {'name': name(o), 'labels': labels(o), **({'namespace': ns(o)} if ns(o) else {})}}
        if kind not in ('secrets', 'configmaps'):
            for key in ('roles', 'rules', 'subjects', 'roleRef', 'users', 'spec', 'automountServiceAccountToken'):
                if key in o:
                    record[key] = redact(o[key])
        out.append(record)
    localfile(destination / 'before.json', out)
    localfile(destination / 'plan.json', p.record())
    print('Private inventory and redacted recovery material in', destination, flush=True)


def redact(value):
    if isinstance(value, dict):
        return {k: ('[withheld]' if re.search(r'^(password|apiKey|token|credential|value|args|command|headers|env|data|stringData|key|privateKey|clientKey|certificate|caCertificate|destinationCACertificate)$', k, re.I)
                    else redact(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v) for v in value]
    if isinstance(value, str) and (re.search(r'(?i)(-----BEGIN [^-]*PRIVATE KEY|sk-oai-|bearer\s|://[^/]+@|postgres(ql)?://)', value)):
        return '[withheld]'
    return value


def apply(p, args):
    saved = json.loads(args.plan.read_text())
    require(saved == p.record(), 'Live inventory or plan has changed. Review a fresh plan. No cluster changes attempted.')
    management(p, args.gateway_host, args.ca)
    p.permission_checks()
    folder = args.plan.parent / ('recovery-' + dt.datetime.now(dt.timezone.utc).strftime('%Y%m%d-%H%M%S-%f'))
    backup(p, folder)
    switch(p)
    ensure_providers(p)
    payload(p, False)
    # Switches can take many minutes. Re-check consumers and the exact deletion set before any destructive action.
    again = Plan(p.oc).inventory()
    require(again.lab_gateway == p.lab_gateway and again.pinned == p.pinned and
            again.record()['delete'] == saved['delete'] and again.survivors == p.survivors and
            again.trans == p.trans and again.record()['removeLabLabelFrom'] == saved['removeLabLabelFrom'], 'Dependency inventory changed. Re-plan.')
    management(p, args.gateway_host, args.ca)
    check_providers(p)
    require(default_ready(p), 'Target model or permission status changed before cleanup.')
    for k, obj in ((AT, p.tenant), (TC, p.tc), (GATE, p.gateway)):
        p.current(k, obj)
    p.delete_stage('external')
    p.delete_stage('preview')
    conflict_free(p)
    # The retired lab still has a running management API until its AITenant is finalized.
    p.delete_stage('lab')
    payload(p, bool(p.lab_detach))
    management(p, args.gateway_host, args.ca)
    attach(p)
    now = Plan(p.oc).inventory()
    now.display()
    validate(now)
    management(now, args.gateway_host, args.ca)
    print('MaaS migration complete. Check all KEEP items and keep the recovery directory private.')


def main(argv=None):
    os.umask(0o077)
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('mode', choices=['plan', 'apply', 'verify', 'status'])
    cli.add_argument('--plan', type=Path, default=Path('maas-plan.json'), help='New plan output or previously reviewed plan input')
    cli.add_argument('--gateway-host', help='Explicitly trusted default HTTPS listener hostname')
    cli.add_argument('--ca', help='Trusted private ingress CA in PEM format')
    args = cli.parse_args(argv)
    if args.mode in ('apply', 'verify') and not args.gateway_host:
        cli.error('apply and verify require --gateway-host from the reviewed plan')
    plan = Plan(Cluster()).inventory()
    plan.display()
    if args.mode == 'plan':
        localfile(args.plan, plan.record())
        print('Read-only plan saved in', args.plan, 'Include --plan FILE on apply if you used a custom file.')
    elif args.mode == 'apply':
        apply(plan, args)
    elif args.mode == 'verify':
        validate(plan)
        management(plan, args.gateway_host, args.ca)


if __name__ == '__main__':
    try:
        main()
    except FileExistsError as e:
        print('STOP File already exists. Use --plan with an unused path for the next inventory.', file=sys.stderr)
        sys.exit(2)
    except (Stop, FileNotFoundError, PermissionError, KeyboardInterrupt) as e:
        print('STOP', str(e) or 'Interrupted. Recheck live state.', file=sys.stderr)
        sys.exit(2)
    except Exception as e:
        print('STOP Unexpected', type(e).__name__, 'Review the live resource schemas and re-plan. Details withheld.', file=sys.stderr)
        sys.exit(2)
