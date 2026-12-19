"""Plan removal of the two original dual-nemo-maas publications. No writes here."""
from urllib.parse import urlsplit

from cluster import Stop

TENANT = 'models-as-a-service'
PART = 'app.kubernetes.io/part-of'
MANAGER = 'app.kubernetes.io/managed-by'
OWNER = 'dual-nemo-maas'
SUB = 'maassubscriptions.maas.opendatahub.io'
AUTH = 'maasauthpolicies.maas.opendatahub.io'
REF = 'maasmodelrefs.maas.opendatahub.io'
EXT = 'externalmodels.inference.opendatahub.io'
OLD = 'externalmodels.maas.opendatahub.io'
PROVIDER = 'externalproviders.inference.opendatahub.io'
NEMO = 'nemoguardrails.trustyai.opendatahub.io'
POLICY = 'aiguardrails.aigateway.opendatahub.io'
ROLE = 'roles.rbac.authorization.k8s.io'
RB = 'rolebindings.rbac.authorization.k8s.io'
SA = 'serviceaccounts'


def meta(obj):
    return obj.get('metadata') or {}


def labels(obj):
    return meta(obj).get('labels') or {}


def key(obj):
    return meta(obj).get('namespace', ''), meta(obj).get('name')


def spec(obj):
    return obj.get('spec') or {}


def target(ref, source):
    return ref.get('namespace') or source, ref.get('name')


def clean(obj, manager=OWNER):
    return (not meta(obj).get('ownerReferences') and not meta(obj).get('deletionTimestamp')
            and labels(obj).get(PART, OWNER) == OWNER and labels(obj).get(MANAGER, manager) == manager)


def authority(p, profile):
    """Validate the complete grant and model chain before scheduling either alias."""
    ns, alias = 'ng-maas-' + profile, 'guard-' + profile
    pair = (ns, alias)
    project = p.oc.get('namespaces', '', ns)
    batch = []

    def check(ok, reason):
        if not ok:
            raise Stop(f'Cannot retire {ns}/{alias}. {reason}')

    for kind, suffix in ((SUB, '-plan'), (AUTH, '-access')):
        for obj in p.list(kind):
            matches = [target(m, key(obj)[0]) for m in spec(obj).get('modelRefs') or []]
            if key(obj) == (TENANT, alias + suffix):
                check(clean(obj) and labels(obj).get(PART) == OWNER and matches == [pair],
                      f'Unexpected owner or additional models in {alias + suffix}.')
                batch.append((kind, obj))
            elif pair in matches:
                check(False, f'Another {kind} still references this alias. Review its consumers.')

    for obj in p.list(REF):
        ref = spec(obj).get('modelRef') or {}
        if key(obj) == pair:
            check(clean(obj) and ref.get('kind') == 'ExternalModel' and target(ref, ns) == pair and
                  (spec(obj).get('tenantRef') or TENANT) == TENANT and
                  ((obj.get('status') or {}).get('resolvedTenantRef') or TENANT) == TENANT,
                  'MaaSModelRef points elsewhere or has a different owner.')
            batch.append((REF, obj))
        elif ref.get('kind') == 'ExternalModel' and target(ref, key(obj)[0]) == pair:
            check(False, 'Another MaaSModelRef publishes the same external model.')

    check(not any(key(x) == pair for x in p.list(OLD)), 'Legacy API alias needs a separate review.')
    for obj in p.list(EXT):
        if key(obj) != pair:
            continue
        refs = spec(obj).get('externalProviderRefs') or []
        check(clean(obj) and len(refs) == 1 and
              target(refs[0].get('ref') or {}, refs[0].get('namespace') or ns) == (ns, alias + '-provider')
              and refs[0].get('apiFormat', 'openai-chat') == 'openai-chat'
              and refs[0].get('path', '/v1/chat/completions') == '/v1/chat/completions',
              'ExternalModel is managed elsewhere or its provider binding changed.')
        check(all(target(g, 'openshift-ingress') == ('openshift-ingress', 'maas-default-gateway')
                  for g in spec(obj).get('gatewayRefs') or []), 'A different gateway also uses this alias.')
        batch.append((EXT, obj))

    owned = labels(project).get(PART) == OWNER and not meta(project).get('deletionTimestamp')
    if project and batch:
        check(owned, f'Expected original namespace label {PART}={OWNER}.')
    if not project:
        check(not any(k in (REF, EXT) for k, _ in batch), 'Inconsistent namespace inventory.')
    return ns, alias, owned, batch


def contains(value, name):
    """Conservative match for references, including envFrom and projected volume sources."""
    if isinstance(value, dict):
        return any(contains(v, name) for v in value.values())
    if isinstance(value, list):
        return any(contains(v, name) for v in value)
    return value == name


def named_in(value, name, ns, origin):
    """Find direct or wrapped namespace-qualified references."""
    if isinstance(value, list):
        return any(named_in(v, name, ns, origin) for v in value)
    if isinstance(value, dict):
        here = value.get('namespace') or origin
        return any(named_in(v, name, ns, here) for v in value.values())
    return origin == ns and value == name


def host(address):
    if not isinstance(address, str):
        return None
    try:
        return urlsplit(address if '://' in address else '//' + address).hostname
    except ValueError:
        return None


def subject(binding, ns, sa, role_kind, role):
    role_ref = binding.get('roleRef') or {}
    users = binding.get('subjects') or []
    return (role_ref.get('kind') == role_kind and role_ref.get('name') == role and len(users) == 1
            and users[0].get('kind') == 'ServiceAccount' and target(users[0], key(binding)[0]) == (ns, sa))


def reader(p, ns, alias, rbs, queue):
    """Remove only the exact v1.3 console reader grant, never a customized Role."""
    name = 'guardrail-lab-reader'
    role = p.oc.get(ROLE, ns, name)
    binding = next((x for x in rbs if key(x) == (ns, name)), {})
    if not (role or binding):
        return
    expected = {'apiGroups': ['maas.opendatahub.io'], 'resources': ['maasmodelrefs'],
                'verbs': ['get'], 'resourceNames': [alias]}
    if (not all(clean(o, 'guardrail-lab') and labels(o).get(MANAGER) == 'guardrail-lab'
                for o in (role, binding) if o)
            or (binding and not subject(binding, 'maas-guardrails-ui', 'guardrail-lab', 'Role', name))
            or (role and role.get('rules') != [expected])):
        p.keep(f'{ns}/{name} has a different ownership or permission scope.')
        return
    if binding:
        queue.append((RB, binding))
    if role:
        if any((b.get('roleRef') or {}).get('kind') == 'Role' and
               (b.get('roleRef') or {}).get('name') == name for b in rbs if b is not binding):
            p.keep(f'Role {ns}/{name} has another binding.')
        else:
            queue.append((ROLE, role))


def dependencies(p, ns, nemo):
    """Only inspect the dedicated project's workload specs. Ignore verified operator descendants."""
    rows = []
    for kind in ('deployments.apps', 'replicasets.apps', 'statefulsets.apps', 'daemonsets.apps',
                 'replicationcontrollers', 'jobs.batch', 'cronjobs.batch', 'pods'):
        rows.extend(p.oc.ls(kind, ns))
    owned = {meta(nemo).get('uid')} - {None, ''}
    previous = -1
    while previous != len(owned):
        previous = len(owned)
        for obj in rows:
            uid = meta(obj).get('uid')
            if uid and any(r.get('uid') in owned and r.get('controller') is True
                           for r in meta(obj).get('ownerReferences') or []):
                owned.add(uid)
    values = [spec(obj) for obj in rows if meta(obj).get('uid') not in owned]
    for sa in p.oc.ls(SA, ns):
        values.extend([sa.get('secrets'), sa.get('imagePullSecrets')])
    return values


def extras(p, ns, alias, profile, queue):
    """Do not infer ownership of a generic Secret or ConfigMap from its name alone."""
    refs = [x for k in (EXT, OLD) for x in p.list(k) if key(x) != (ns, alias)]
    provider_name = alias + '-provider'
    if any(named_in(spec(x), provider_name, ns, key(x)[0]) for x in refs):
        p.keep(f'{ns}/{provider_name} is shared. Keep its NeMo stack and credentials.')
        return
    providers = p.list(PROVIDER)
    provider = next((x for x in providers if key(x) == (ns, provider_name)), {})
    other = [x for x in providers if x is not provider]
    route = p.oc.get('routes.route.openshift.io', ns, 'rails')
    endpoint = host(spec(provider).get('endpoint'))
    route_host = host(spec(route).get('host'))
    if provider:
        auth = spec(provider).get('auth') or {}
        if not (clean(provider) and spec(provider).get('provider') == 'openai' and endpoint and
                (not route or route_host == endpoint) and auth.get('type') == 'apikey' and
                target(auth.get('secretRef') or {}, ns) == (ns, 'nemo-provider-key')):
            p.keep(f'{ns}/{provider_name} signature changed. Preserve provider and supporting resources.')
            return
        queue.append((PROVIDER, provider))
    origins = {route_host, endpoint, 'rails.' + ns + '.svc', 'rails.' + ns + '.svc.cluster.local'} - {None}
    if any(host(spec(x).get('endpoint')) in origins for x in other):
        p.keep(f'Another provider uses {ns}/rails. Preserve NeMo and its supporting resources.')
        return

    nemo = p.oc.get(NEMO, ns, 'rails')
    role = p.oc.get(RB, ns, 'maas-nemo-view')
    # A failed previous run may have deleted the parent object first. Report any
    # remaining generic names without reconstructing ownership from names alone.
    if not provider and p.secret(ns, 'nemo-provider-key'):
        p.keep(f'{ns}/nemo-provider-key lacks a verifiable provider binding.')
    if not nemo:
        for cm in ('model-ca', 'rails-config'):
            if p.oc.get('configmaps', ns, cm):
                p.keep(f'{ns}/{cm} lacks a verifiable NeMo binding.')
        if p.secret(ns, 'shared-model-auth'):
            p.keep(f'{ns}/shared-model-auth lacks a verifiable NeMo binding.')
    if not role and p.oc.get(SA, ns, 'maas-nemo'):
        p.keep(f'{ns}/maas-nemo lacks the original view binding.')
    if not (provider or nemo or role):
        return
    if nemo:
        cfg = spec(nemo).get('nemoConfigs') or []
        if not (clean(nemo) and len(cfg) == 1 and cfg[0].get('name') == profile and
                cfg[0].get('configMaps') == ['rails-config'] and cfg[0].get('default') is True and
                not spec(nemo).get('aiGatewayMode') and any(e.get('name') == 'OPENAI_API_KEY' and
                    ((e.get('valueFrom') or {}).get('secretKeyRef') or {}).get('name') == 'shared-model-auth'
                    for e in spec(nemo).get('env') or [])):
            p.keep(f'Unexpected {ns}/rails configuration. Preserve NeMo and its supporting resources.')
            return
        if any(named_in(spec(g).get('provider'), 'rails', ns, key(g)[0]) for g in p.list(POLICY)):
            p.keep(f'Another AIGuardrail uses {ns}/rails. Preserve NeMo and its supporting resources.')
            return
        queue.append((NEMO, nemo))

    uses = dependencies(p, ns, nemo)
    uses.extend(spec(x) for x in p.oc.ls(NEMO, ns) if key(x) != (ns, 'rails'))
    def used(name):
        return (contains(uses, name) or any(named_in(spec(o), name, ns, key(o)[0]) for o in other + refs))

    if role:
        who = 'maas-nemo'
        if (clean(role) and subject(role, ns, who, 'ClusterRole', 'view') and not used(who)
                and not used('nemo-provider-key')):
            queue.append((RB, role))
            sa = p.oc.get(SA, ns, who)
            bindings = [b for b in p.oc.ls(RB, ns) if key(b) != key(role)]
            if sa and clean(sa) and not any(contains(b.get('subjects'), who) for b in bindings):
                queue.append((SA, sa))
            elif sa:
                p.keep(f'{ns}/{who} has another binding or ownership.')
        else:
            p.keep(f'{ns}/maas-nemo-view or its service account has other uses or a changed signature.')

    items = []
    if provider:
        items.append(('secrets', 'nemo-provider-key'))
    if nemo:
        items.extend([('secrets', 'shared-model-auth'), ('configmaps', 'rails-config')])
        if (spec(nemo).get('caBundleConfig') or {}).get('configMapName') == 'model-ca':
            items.append(('configmaps', 'model-ca'))
    for kind, name in items:
        if used(name):
            p.keep(f'Another resource uses {ns}/{name}.')
            continue
        obj = p.secret(ns, name) if kind == 'secrets' else p.oc.get(kind, ns, name)
        if not obj:
            continue
        if (not clean(obj) or obj.get('binaryData')
                or (name == 'nemo-provider-key' and labels(obj).get('inference.llm-d.ai/ipp-managed') != 'true')
                or (name == 'model-ca' and set(obj.get('data') or {}) != {'ca-bundle.crt'})
                or (name == 'rails-config' and set(obj.get('data') or {}) != {'config.yaml', 'rails.co'})):
            p.keep(f'Unverified ancillary {ns}/{name}.')
            continue
        queue.append((kind, obj))


def inventory(p):
    """Collect immutable targets in dependency order. Never remove a project or a shared backend."""
    core, supporting = [], []
    for profile in ('privacy', 'ticket'):
        ns, alias, owned, batch = authority(p, profile)
        core.extend(batch)
        if not owned:
            continue
        local = []
        try:
            reader(p, ns, alias, p.oc.ls(RB, ns), local)
            extras(p, ns, alias, profile, local)
        except Stop:
            p.keep(f'Incomplete ancillary inventory in {ns}. Preserve unverified resources for manual review.')
        else:
            supporting.extend(local)
    for kind, obj in core + supporting:
        p.delete(kind, obj)
