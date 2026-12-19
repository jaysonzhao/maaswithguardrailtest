#!/usr/bin/env python3
"""OpenShift AI MaaS management-path diagnostics. Python 3.9+, oc, no third-party modules."""
import argparse
import base64
import datetime
import getpass
import http.client
import json
import os
import re
import select
import socket
import ssl
import subprocess
import sys
import time
import warnings
from urllib.parse import parse_qs, urlsplit

VERSION = '1.0.0'
TENANT, GW_NS, GW = 'models-as-a-service', 'openshift-ingress', 'maas-default-gateway'
API, SECRET, DB_KEY = 'maas-api', 'maas-db-config', 'DB_CONNECTION_URL'
DASH = ('rhods-dashboard', 'odh-dashboard', 'redhat-ods-dashboard')
LABELS = ('maas.opendatahub.io/gateway-access', 'maas-gateway-access')
FALLBACK = ('redhat-ai-gateway-infra', 'redhat-ods-applications', 'odh-ai-gateway-infra', 'opendatahub')
HTTPROUTES = 'httproutes.gateway.networking.k8s.io'
GATEWAYS = 'gateways.gateway.networking.k8s.io'
SUBS = 'maassubscriptions.maas.opendatahub.io'
CATEGORIES = {
    'gateway hostname discovery': r'failed to (extract gateway metadata|resolve gateway)|could not determine external hostname',
    'certificate validation': r'x509:|certificate verify failed|unknown certificate authority|certificate has expired',
    'database authentication': r'password authentication failed|SQLSTATE 28P01|no pg_hba.conf entry',
    'database capacity': r'too many (clients|connections)|SQLSTATE 53300|remaining connection slots',
    'database schema or migration': r'migration.*fail|relation .* does not exist|SQLSTATE 42P01',
    'database connection': r'failed to (connect to|ping|open) (database|postgres)|database is unavailable|:5432.*(timeout|refused)|DB_CONNECTION_URL.*(missing|required)',
    'DNS resolution': r'no such host|temporary failure in name resolution|server misbehaving|cannot resolve host',
    'upstream unavailable': r'no healthy upstream|upstream connect error|upstream reset|service unavailable|HTTP[ /0-9.]+503',
    'timeout or refused': r'connection refused|context deadline exceeded|i/o timeout',
    'authorization': r'forbidden|unauthorized|tokenreview.*failed|auth_failure',
}


class Stop(Exception):
    pass


def safe(s):
    # Print names and condition codes only. Never pass a body, log, exception or annotation here.
    return re.sub(r'[^a-zA-Z0-9./:_@*=-]', '?', str(s))[:253]


def namespace(value):
    if not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', value or ''):
        raise Stop('Expected a Kubernetes namespace name.')
    return value


def hostname(value):
    if not value or len(value) > 253 or '.' not in value or not re.search('[a-z]', value):
        return False
    return all(re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', s) for s in value.split('.'))


def m(obj, key):
    return (obj or {}).get('metadata', {}).get(key, '')


def spec(obj):
    return (obj or {}).get('spec') or {}


def status(obj):
    return (obj or {}).get('status') or {}


def cond(obj, kind):
    return next((x for x in obj.get('conditions', []) if x.get('type') == kind), {})


def observed(c, obj):
    return c.get('observedGeneration') in (None, m(obj, 'generation'))


def conditions(obj, keys):
    texts = []
    for key in keys:
        c = cond(obj, key)
        if c:
            texts.append(key + '=' + safe(c.get('status')) + '/' + safe(c.get('reason', '-')))
    return ' '.join(texts) or 'conditions unknown'


def container_specs(dep):
    return spec(spec(dep).get('template')).get('containers', [])


def db_refs(dep):
    refs = []
    for container in container_specs(dep):
        for e in container.get('env', []):
            if e.get('name') in (DB_KEY, 'DB_READ_CONNECTION_URL'):
                ref = e.get('valueFrom', {}).get('secretKeyRef', {})
                refs.append((e['name'], ref.get('name'), ref.get('key')))
        for item in container.get('envFrom', []):
            if not item.get('prefix') and item.get('secretRef', {}).get('name') == SECRET:
                refs.append((DB_KEY, SECRET, DB_KEY))
    return refs


def kind_of_failure(err):
    s = err.lower()
    for part, label in [('forbidden', 'Forbidden'), ('unauthorized', 'Unauthorized'),
                        ('notfound', 'NotFound'), ('not found', 'NotFound'),
                        ("doesn't have a resource type", 'API unavailable'),
                        ('no matches for kind', 'API unavailable'), ('timed out', 'timeout'),
                        ('deadline exceeded', 'timeout'), ('x509:', 'TLS'), ('conflict', 'conflict')]:
        if part in s:
            return label
    return 'oc failed'


class OC:
    def __init__(self):
        self.cmd = ['oc']
        context = self.call('config', 'current-context').strip()
        if not context:
            raise Stop('No current context. Sign in with oc first.')
        self.cmd += ['--context=' + context, '--request-timeout=18s']
        self.server = self.call('whoami', '--show-server').strip().rstrip('/')
        if not self.server.startswith('https://') or '@' in self.server:
            raise Stop('Check your OpenShift API server URL.')
        self.call('whoami')

    def call(self, *args, data=None, timeout=26):
        try:
            out = subprocess.run(self.cmd + list(args), input=data, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True, errors='replace', timeout=timeout)
        except FileNotFoundError:
            raise Stop('Install oc and confirm it is in PATH.')
        except (OSError, subprocess.TimeoutExpired):
            raise Stop('oc unavailable or timed out. Verify the active context and recheck before retrying any change.')
        if out.returncode:
            raise Stop(kind_of_failure(out.stderr + ' ' + out.stdout[:120]))
        return out.stdout

    def get(self, resource, name='', ns='', selector=''):
        args = ['get', resource]
        if name:
            args += [name, '--ignore-not-found']
        if ns:
            args.extend(['-A'] if ns == '*' else ['-n', namespace(ns)])
        if selector:
            args += ['-l', selector]
        raw = self.call(*args, '-o', 'json')
        if not raw.strip() and name:
            return {}
        try:
            obj = json.loads(raw)
        except ValueError:
            raise Stop('Unexpected response from oc.')
        if not isinstance(obj, dict) or (not name and not isinstance(obj.get('items'), list)):
            raise Stop('Unexpected Kubernetes response.')
        return obj if name else obj['items']

    def dbkey(self, ns):
        # Only a presence marker may leave oc. This request requires Secret get permission.
        template = 'go-template={{if index .data "DB_CONNECTION_URL"}}present{{else}}missing-key{{end}}'
        result = self.call('get', 'secret', SECRET, '-n', ns, '--ignore-not-found', '-o', template).strip()
        if result not in ('', 'present', 'missing-key'):
            raise Stop('Cannot establish DB Secret key presence.')
        return result or 'missing-secret'


def count_entries(body):
    if isinstance(body, list):
        return len(body)
    if not isinstance(body, dict):
        return None
    for key in ('data', 'items', 'apiKeys', 'api_keys', 'keys', 'subscriptions', 'tenants', 'results'):
        if isinstance(body.get(key), list):
            return len(body[key])
    return None


def https(host, path, ctx, token=None, local_port=None):
    """Fixed path, no redirects, no proxy, no payloads returned to the caller."""
    conn = http.client.HTTPSConnection(host, timeout=10, context=ctx)
    sock = None
    try:
        if local_port:
            sock = socket.create_connection(('127.0.0.1', local_port), timeout=8)
            conn.sock = ctx.wrap_socket(sock, server_hostname=host)
        headers = {'Accept': 'application/json', 'Connection': 'close'}
        if token:
            headers['Authorization'] = 'Bearer ' + token
        search = path == '/maas-api/v1/api-keys/search'
        if search:
            headers['Content-Type'] = 'application/json'
        conn.request('POST' if search else 'GET', path, body=b'{}' if search else None, headers=headers)
        response = conn.getresponse()
        data = response.read(2 * 1024 * 1024 + 1)
        if len(data) > 2 * 1024 * 1024:
            return response.status, 'large response', None
        if data.lstrip().startswith(b'<'):
            return response.status, 'HTML', None
        try:
            body = json.loads(data)
        except (ValueError, RecursionError):
            return response.status, 'text', None
        kind = 'JSON'
        if isinstance(body, dict):
            if body.get('error') or body.get('errors'):
                kind = 'JSON error'
            elif str(body.get('status', '')).lower() in ('degraded', 'unhealthy', 'failed', 'unavailable'):
                kind = 'unhealthy'
        if not isinstance(body, (list, dict)):
            kind = 'unexpected JSON'
        return response.status, kind, count_entries(body)
    except ssl.SSLCertVerificationError:
        return 0, 'TLS certificate verification failed', None
    except ssl.SSLError:
        return 0, 'TLS negotiation failed', None
    except socket.gaierror:
        return 0, 'DNS failed', None
    except (TimeoutError, socket.timeout):
        return 0, 'timeout', None
    except (OSError, ValueError, http.client.HTTPException):
        return 0, 'connection failed', None
    finally:
        conn.close()
        if sock:
            sock.close()


def loopback_health(oc, ns, port):
    ca = oc.get('configmap', 'service-ca-bundle', 'openshift-config-managed')
    bundle = ca.get('data', {}).get('service-ca.crt')
    if not bundle:
        raise Stop('OpenShift service CA bundle unavailable.')
    try:
        ctx = ssl.create_default_context(cadata=bundle)
    except (ValueError, ssl.SSLError):
        raise Stop('Service CA bundle invalid.')
    command = [x for x in oc.cmd if not x.startswith('--request-timeout=')]
    command += ['-n', ns, 'port-forward', '--address=127.0.0.1', 'svc/' + API, ':' + str(port)]
    proc = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        buf = b''
        until = time.monotonic() + 20
        while time.monotonic() < until and len(buf) < 16384:
            if not select.select([proc.stdout], [], [], 1)[0]:
                continue
            part = os.read(proc.stdout.fileno(), 2048)
            if not part:
                break
            buf += part
            match = re.search(rb'Forwarding from 127\.0\.0\.1:(\d+) ->', buf)
            if match:
                host = API + '.' + ns + '.svc'
                return {p: https(host, p, ctx, local_port=int(match.group(1))) for p in ('/health', '/health/database')}
        raise Stop('Local port-forward unavailable. Check the ready pod, port and pods/portforward access.')
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        proc.stdout.close()


def route_backends(route):
    ns = m(route, 'namespace')
    return [(b.get('namespace') or ns, b.get('port')) for rule in spec(route).get('rules', [])
            for b in rule.get('backendRefs', []) if b.get('name') == API and b.get('kind', 'Service') == 'Service'
            and not b.get('group') and b.get('weight', 1) != 0]


def default_parent(parent, ns):
    return (parent.get('name') == GW and (parent.get('namespace') or ns) == GW_NS and
            parent.get('kind', 'Gateway') == 'Gateway' and
            parent.get('group', 'gateway.networking.k8s.io') == 'gateway.networking.k8s.io')


def routes_for_api(rows):
    return [r for r in rows if route_backends(r) and
            any(default_parent(p, m(r, 'namespace')) for p in spec(r).get('parentRefs', []))]


def listener_matches(listener, parent, route):
    if parent.get('sectionName') and parent['sectionName'] != listener.get('name'):
        return False
    if parent.get('port') and parent['port'] != listener.get('port'):
        return False
    host = listener.get('hostname')
    names = spec(route).get('hostnames', [])
    return not names or not host or host in names or any(x.startswith('*.') and host.endswith(x[1:]) for x in names)


def management_target(route, service, infra):
    """Require the management prefix and its backend on the same rule."""
    if m(service, 'name') != API or m(service, 'namespace') != infra:
        return False
    ports = {p.get('port') for p in spec(service).get('ports', []) if p.get('port')}
    seen = False
    for rule in spec(route).get('rules', []):
        prefix = False
        relevant = False
        for match in rule.get('matches') or [{}]:
            path = match.get('path') or {}
            value = path.get('value', '/').rstrip('/')
            if value == '/maas-api' and path.get('type', 'PathPrefix') == 'PathPrefix':
                prefix = True
            if not value or value.startswith('/maas-api') or path.get('type') == 'RegularExpression':
                relevant = True
        if not relevant:
            continue
        seen |= prefix
        active = [b for b in rule.get('backendRefs', []) if b.get('weight', 1) != 0]
        if not active or any(b.get('name') != API or b.get('group') or b.get('kind', 'Service') != 'Service'
                             or (b.get('namespace') or m(route, 'namespace')) != infra or b.get('port') not in ports
                             for b in active):
            return False
        if any(f.get('type') in ('RequestMirror', 'RequestRedirect') for f in rule.get('filters', [])):
            return False
    return seen


def verified_attachment(route, gw, host):
    ns = m(route, 'namespace')
    for entry in status(route).get('parents', []):
        parent = entry.get('parentRef', {})
        if not default_parent(parent, ns):
            continue
        if not all(cond(entry, k).get('status') == 'True' and observed(cond(entry, k), route)
                   for k in ('Accepted', 'ResolvedRefs')):
            continue
        if any(l.get('hostname') == host and l.get('protocol') == 'HTTPS' and l.get('port') == 443
               and listener_matches(l, parent, route) for l in spec(gw).get('listeners', [])):
            return True
    return False


def selector_repair(route, gw, nsobj, infra):
    """Return only an unambiguous, missing, pre-approved label. Never widen allowedRoutes."""
    ns = m(route, 'namespace')
    if (ns != infra or m(nsobj, 'name') != ns or not m(nsobj, 'resourceVersion') or
            m(nsobj, 'deletionTimestamp') or {s for s, _ in route_backends(route)} != {infra}):
        return None
    matches = [p for p in spec(route).get('parentRefs', []) if default_parent(p, ns)]
    parents = [p for p in status(route).get('parents', []) if default_parent(p.get('parentRef', {}), ns)]
    if len(matches) != 1 or len(parents) != 1:
        return None
    p = parents[0]
    if any(p['parentRef'].get(k) != matches[0].get(k) for k in ('sectionName', 'port')):
        return None
    accepted = cond(p, 'Accepted')
    if (accepted.get('status') != 'False' or accepted.get('reason') != 'NotAllowedByListeners'
            or not observed(accepted, route)):
        return None
    listeners = [x for x in spec(gw).get('listeners', []) if x.get('port') == 443 and
                 x.get('protocol') == 'HTTPS' and listener_matches(x, matches[0], route)]
    if len(listeners) != 1:
        return None
    allowed = listeners[0].get('allowedRoutes', {})
    if allowed.get('kinds') and not any(k.get('kind') == 'HTTPRoute' for k in allowed['kinds']):
        return None
    rule = allowed.get('namespaces', {})
    sel = rule.get('selector', {})
    labels = sel.get('matchLabels', {})
    if rule.get('from') != 'Selector' or sel.get('matchExpressions') or len(labels) != 1:
        return None
    key = next(iter(labels))
    if key not in LABELS or labels[key] != 'true' or key in (m(nsobj, 'labels') or {}):
        return None
    return key

class Doctor:
    def __init__(self, oc, args):
        self.oc, self.a = oc, args
        self.errors, self.gaps, self.next = [], [], []
        self.hosts, self.probes = [], {}
        self.ref_ok = self.declared = self.route_ok = self.identity_ok = False
        self.label, self.infra, self.dep, self.svc = None, '', {}, {}
        self.db_state = 'unchecked'
        self.known = {}
        self.nsobj = {}
        self.backend_ok = None

    def say(self, level, msg, hint=''):
        print(f'[{level}] {msg}')
        if level == 'FAIL':
            self.errors.append(msg)
        if level == 'GAP':
            self.gaps.append(msg)
        if hint and hint not in self.next:
            self.next.append(hint)

    def read(self, res, name='', ns='', selector='', optional=False):
        try:
            return self.oc.get(res, name, ns, selector)
        except Stop as e:
            self.say('NOTE' if optional else 'GAP', f'{safe(ns)}/{safe(res)} {safe(name)} unavailable ({e}).')
            return None

    def services(self, ns, svc, role, required_port=None):
        name = m(svc, 'name')
        ports = [p.get('port') for p in spec(svc).get('ports', [])]
        if required_port and required_port not in ports:
            self.say('FAIL', f'{ns}/{name} lacks expected Service port {required_port}.',
                     'Compare Service port, targetPort and route backendRef with the installed owner manifest.')
        slices = self.read('endpointslices.discovery.k8s.io', ns=ns, selector='kubernetes.io/service-name=' + name)
        if slices is None:
            return
        eps = [ep for sl in slices for ep in sl.get('endpoints', [])]
        usable = sum(1 for ep in eps if ep.get('conditions', {}).get('ready') is not False
                     and not ep.get('conditions', {}).get('terminating'))
        self.say('OK' if usable else 'FAIL', f'{role} Service {ns}/{name} ports {ports}, usable endpoints {usable}/{len(eps)}.',
                 '' if usable else f'Inspect {ns}/{name} Service selectors, pod readiness and serving TLS before retrying the dashboard.')

    def deployment(self, ns, name, dep, role):
        desired = spec(dep).get('replicas', 1)
        available = status(dep).get('availableReplicas', 0)
        ready = status(dep).get('readyReplicas', 0)
        lvl = 'OK' if desired and available >= desired else ('WARN' if available else 'FAIL')
        self.say(lvl, f'{role} {ns}/{name} desired={desired}, ready={ready}, available={available}.',
                 '' if available else f'Inspect {ns}/{name} pod events and owner reconciliation.')
        containers = container_specs(dep)
        if role == 'Dashboard':
            self.say('INFO', 'Dashboard containers ' + ', '.join(safe(c.get('name')) for c in containers))
            for c in containers:
                for e in c.get('env', []):
                    if e.get('name') == 'MAAS_API_URL':
                        try:
                            override = urlsplit(e.get('value', '')).hostname
                        except ValueError:
                            override = None
                        if override and self.hosts and override not in self.hosts:
                            self.say('WARN', 'Dashboard MAAS_API_URL differs from default listener.',
                                     'Verify the dashboard override, tenant discovery and intended hostname. Internal routing can be deliberate.')
                        else:
                            self.say('INFO', 'Dashboard MAAS_API_URL is configured. Its value is withheld.')
        selector = spec(dep).get('selector', {}).get('matchLabels', {})
        if selector:
            labels = ','.join(k + '=' + v for k, v in selector.items())
            pods = self.read('pods', ns=ns, selector=labels) or []
            for p in pods[:12]:
                st = status(p)
                codes = []
                for cs in st.get('initContainerStatuses', []) + st.get('containerStatuses', []):
                    codes += [safe(cs.get('name')) + '=' + safe(reason) for reason in (
                        cs.get('state', {}).get('waiting', {}).get('reason'),
                        cs.get('lastState', {}).get('terminated', {}).get('reason')) if reason and reason != 'Completed']
                    if cs.get('restartCount', 0):
                        codes.append(safe(cs.get('name')) + '-restarts=' + str(cs['restartCount']))
                if cond(st, 'PodScheduled').get('status') == 'False':
                    codes.append('unscheduled')
                if codes:
                    self.say('WARN', f'{ns}/{safe(m(p,"name"))} ' + ', '.join(codes))
                if self.a.logs:
                    for c in containers:
                        if role == 'Dashboard' and not re.search(r'maas|dashboard|gen-ai', c['name'], re.I):
                            continue
                        try:
                            lines = self.oc.call('logs', '-n', ns, m(p, 'name'), '-c', c['name'], '--since=20m',
                                                 '--tail=200', '--limit-bytes=131072')
                        except Stop as e:
                            self.say('GAP', f'Cannot inspect {ns}/{name} log categories ({e}).')
                            continue
                        matches = [k for k, pat in CATEGORIES.items() if re.search(pat, lines, re.I)]
                        if matches:
                            self.say('WARN', f'{ns}/{safe(m(p,"name"))} {safe(c["name"])} recent log categories ' +
                                     ', '.join(matches) + '. Confirm against the failure time.')
        if not available:
            events = self.read('events', ns=ns, optional=True) or []
            reasons = {safe(e.get('reason')) for e in events if e.get('type') == 'Warning' and
                       e.get('involvedObject', {}).get('name', '').startswith(name)}
            if reasons:
                self.say('INFO', 'Recent warning reasons ' + ', '.join(sorted(reasons)) + '. Messages withheld.')

    def platform(self):
        dscs = self.read('datascienceclusters.datasciencecluster.opendatahub.io', optional=True)
        for d in dscs or []:
            components = spec(d).get('components', {})
            gateway = components.get('aigateway') or components.get('aiGateway') or {}
            state = (gateway.get('modelsAsAService') or components.get('modelsAsAService') or {}).get('managementState')
            self.say('WARN' if state and state != 'Managed' else 'INFO',
                     'OpenShift AI ' + safe(status(d).get('release', {}).get('version', 'unknown')) +
                     ', modelsAsAService=' + safe(state or 'unknown') + ' ' +
                     conditions(status(d), ('Ready', 'ModelsAsAServiceReady', 'AIGatewayReady', 'DashboardReady')))
        for ku in self.read('kuadrants.kuadrant.io', ns='*', optional=True) or []:
            state = status(ku)
            self.say('WARN' if cond(state, 'Ready').get('status') == 'False' else 'INFO',
                     'Kuadrant ' + safe(m(ku, 'namespace')) + '/' + safe(m(ku, 'name')) + ' ' +
                     conditions(state, ('Ready', 'AuthorinoReady', 'DNSReady')))
        t = self.read('aitenants.maas.opendatahub.io', TENANT, 'ai-tenants')
        tc = self.read('maastenantconfigs.maas.opendatahub.io', 'default-tenant', TENANT)
        ref = status(t).get('gatewayRef') or {}
        self.ref_ok = (ref.get('name') == GW and ref.get('namespace') == GW_NS and
                       (status(t).get('tenantNamespace') or TENANT) == TENANT and not m(t, 'deletionTimestamp'))
        if not self.ref_ok:
            self.say('FAIL' if t is not None else 'GAP', 'Default tenant gateway reference missing, unreadable or different.',
                     'Verify AITenant models-as-a-service and the actual gateway. Writes and token probes are disabled on a mismatched target.')
        else:
            self.say('OK', f'{TENANT} resolves to {GW_NS}/{GW}.')
        if tc == {}:
            self.say('FAIL', 'MaaSTenantConfig default-tenant is missing.', 'Inspect maas-controller and the default AITenant. Preserve all existing tenants.')
        self.declared = status(tc).get('infraNamespace') or ''
        if self.declared:
            namespace(self.declared)
            self.say('INFO', 'MaaSTenantConfig infraNamespace=' + self.declared)
        if tc:
            self.say('INFO', 'Tenant configuration ' + conditions(status(tc), ('Ready', 'Accepted', 'Available')))
        try:
            can = self.oc.call('auth', 'can-i', 'list', SUBS, '-n', TENANT).strip()
        except Stop:
            can = 'denied or unavailable'
        self.say('INFO', 'Current identity can list governance subscription CRs: ' + ('yes' if can == 'yes' else 'no or unknown'))
        if can == 'yes':
            plans = self.read(SUBS, ns=TENANT)
            if plans is not None:
                self.say('INFO', f'Governance subscriptions {len(plans)}, Active {sum(status(p).get("phase")=="Active" for p in plans)}. This is separate from user subscriptions.')
        else:
            self.say('NOTE', 'Governance read access is distinct from MaaS API access. Recheck the affected identity if the admin list fails.')

    def gateway(self):
        self.gw = self.read(GATEWAYS, GW, GW_NS)
        if not self.gw:
            if self.gw == {}:
                self.say('FAIL', 'Default Gateway not found.', 'Check the platform gateway owner and gateway controller.')
            return
        gs = status(self.gw)
        pr = cond(gs, 'Programmed')
        self.say('OK' if pr.get('status') == 'True' else 'WARN', 'Gateway ' +
                 conditions(gs, ('Accepted', 'Programmed')) + f', addresses={len(gs.get("addresses", []))}.',
                 '' if pr.get('status') == 'True' else 'Check Gateway controller, listener TLS and external routing. AddressNotAssigned can occur with a ClusterIP plus Route.')
        candidates = [x for x in spec(self.gw).get('listeners', []) if x.get('protocol') == 'HTTPS' and x.get('port') == 443]
        if not candidates:
            self.say('FAIL', 'No HTTPS listener on 443 for the default gateway.')
        for x in candidates:
            ls = next((s for s in gs.get('listeners', []) if s.get('name') == x.get('name')), {})
            name = x.get('hostname')
            if hostname(name):
                self.hosts.append(name)
            attached = ls.get('attachedRoutes')
            ok = hostname(name) and bool(attached)
            self.say('INFO' if ok else 'WARN', f'HTTPS listener {safe(x.get("name"))} host={safe(name or "unset")} attachedRoutes={safe(attached)} '
                     + conditions(ls, ('Accepted', 'Programmed', 'ResolvedRefs')),
                     '' if ok else 'Inspect /v1/tenants discovery, the intended public hostname and listener attachments. Do not guess a hostname.')
            if cond(ls, 'ResolvedRefs').get('status') == 'False':
                self.say('FAIL', 'Listener has unresolved references.', 'Check certificateRefs, ReferenceGrants and serving certificate issuance.')
        services = self.read('services', ns=GW_NS) or []
        selected = []
        for svc in services:
            labels = m(svc, 'labels') or {}
            if (labels.get('gateway.networking.k8s.io/gateway-name') == GW or labels.get('istio.io/gateway-name') == GW
                    or m(svc, 'name') == GW + '-openshift-default'):
                if any(p.get('port') == 443 for p in spec(svc).get('ports', [])):
                    selected.append(m(svc, 'name'))
                    self.services(GW_NS, svc, 'Gateway', 443)
        if not selected:
            self.say('GAP', 'Could not identify the gateway Service on port 443. Check the gateway controller and Service labels.')
        routes = self.read('routes.route.openshift.io', ns=GW_NS, optional=True) or []
        matched = [r for r in routes if spec(r).get('host') in self.hosts or spec(r).get('to', {}).get('name') in selected]
        if not matched:
            self.say('NOTE', 'No matching OpenShift Route observed. A load balancer or external ingress may serve the listener.')
        for r in matched:
            sp = spec(r)
            admitted = any(cond(i, 'Admitted').get('status') == 'True' for i in status(r).get('ingress', []))
            svc = sp.get('to', {}).get('name')
            consistent = admitted and svc in selected and sp.get('host') in self.hosts
            self.say('OK' if consistent else 'WARN', 'OpenShift Route ' + safe(m(r, 'name')) + ' host=' + safe(sp.get('host')) +
                     ' service=' + safe(svc) + ' admitted=' + str(admitted) + ' termination=' + safe((sp.get('tls') or {}).get('termination')),
                     '' if consistent else 'Compare the Route host and target with the intended listener, port, TLS termination, DNS and gateway Service.')

    def stack(self):
        targets = [API, 'maas-controller', *DASH]
        try:
            listing = self.oc.call('get', 'deployments.apps', '-A', '--no-headers',
                                   '-o', 'custom-columns=NS:.metadata.namespace,NAME:.metadata.name')
            for line in listing.splitlines():
                row = line.split()
                if len(row) == 2 and row[1] in targets:
                    self.known.setdefault(row[1], []).append(namespace(row[0]))
        except Stop:
            self.say('NOTE', 'Cluster-wide deployment discovery unavailable. Using named reads.')
        for name in targets:
            if self.known.get(name):
                continue
            if name in DASH and any(self.known.get(k) for k in DASH):
                continue
            fallback = ([self.declared, self.a.api_namespace, *FALLBACK] if name == API
                        else [self.a.dashboard_namespace, 'redhat-ods-applications', 'opendatahub'])
            for ns in dict.fromkeys(filter(None, fallback)):
                try:
                    if self.oc.get('deployments.apps', name, ns):
                        self.known.setdefault(name, []).append(ns)
                except Stop:
                    continue
        for name in targets[1:]:
            for ns in self.known.get(name, []):
                if name in DASH and self.a.dashboard_namespace and ns != self.a.dashboard_namespace:
                    continue
                d = self.read('deployments.apps', name, ns)
                if d:
                    self.deployment(ns, name, d, 'Dashboard' if name in DASH else 'Controller')
                if name in DASH:
                    svc = self.read('services', name, ns, optional=True)
                    if svc:
                        self.services(ns, svc, 'Dashboard')
        if not any(any(not self.a.dashboard_namespace or self.a.dashboard_namespace == ns for ns in self.known.get(n, [])) for n in DASH):
            self.say('GAP', 'Dashboard deployment not discovered. Check the dashboard project, deployment name and permissions.')
        if not self.known.get('maas-controller'):
            self.say('GAP', 'MaaS controller not discovered. Inspect the DataScienceCluster, operator and controller namespace.')
        apis = self.known.get(API, [])
        self.infra = self.a.api_namespace or self.declared or (apis[0] if len(apis) == 1 else '')
        if not self.infra:
            self.say('GAP', 'Missing or ambiguous maas-api deployment. Candidates ' + str(apis),
                     'Locate the default tenant HTTPRoute backend and maas-api Deployment. Specify --api-namespace for inspection.')
            return
        ns = namespace(self.infra)
        if self.declared and self.declared != ns:
            self.say('FAIL', 'Explicit API namespace disagrees with tenant status. Changes are disabled.')
        if len(apis) > 1:
            self.say('WARN', 'Several maas-api Deployments detected ' + ', '.join(apis) + '. Check migration state.')
        self.dep = self.read('deployments.apps', API, ns)
        self.svc = self.read('services', API, ns)
        if self.dep:
            self.deployment(ns, API, self.dep, 'MaaS API')
            refs = db_refs(self.dep)
            for field, secret, key in refs:
                self.say('INFO', f'{field} reference {safe(secret or "not-disclosed")}/{safe(key or "unknown")}.')
            if spec(self.dep).get('replicas', 1) > 0 and not status(self.dep).get('availableReplicas', 0):
                self.next.append('If pods show CreateContainerConfigError, repeat check with --check-db. Look for a missing or stale Secret in the API namespace.')
            if not refs:
                self.say('NOTE', 'No conventional DB Secret reference found in the Deployment. Verify the installed configuration.')
            if self.a.check_db or self.a.action == 'restore-db':
                if (DB_KEY, SECRET, DB_KEY) in refs:
                    try:
                        self.db_state = self.oc.dbkey(ns)
                        self.say('OK' if self.db_state == 'present' else 'FAIL',
                                 f'{ns}/{SECRET} {DB_KEY}={self.db_state}. Presence does not verify connectivity.',
                                 '' if self.db_state == 'present' else 'Restore the original connection from its authoritative secret manager in the API namespace.')
                    except Stop as e:
                        self.say('GAP', f'Secret presence could not be checked ({e}).')
                else:
                    self.say('GAP', 'Nonstandard DB wiring. No Secret read attempted.')
        elif self.dep == {}:
            self.say('FAIL', f'No {ns}/maas-api Deployment.', 'Check the operator, tenant configuration and migration state. Do not deploy another MaaS instance.')
        if self.svc:
            self.services(ns, self.svc, 'MaaS API')
        elif self.svc == {}:
            self.say('FAIL', f'No {ns}/maas-api Service. Inspect controller reconciliation.')
        policies = self.read('networkpolicies.networking.k8s.io', ns=ns, optional=True)
        if policies is not None:
            selected = [safe(m(p, 'name')) for p in policies if 'maas-api' in m(p, 'name')]
            self.say('INFO', 'Named API network policies ' + (', '.join(selected) or 'none observed') + '. Names alone do not establish connectivity.')

    def routing(self):
        try:
            routes = routes_for_api(self.oc.get(HTTPROUTES, ns='*'))
        except Stop:
            routes = []
            for ns in dict.fromkeys(filter(None, (self.infra, GW_NS, TENANT, 'redhat-ods-applications'))):
                routes.extend(routes_for_api(self.read(HTTPROUTES, ns=ns, optional=True) or []))
            self.say('NOTE', 'Using namespaced route discovery. Global conflicts may be hidden.')
        self.routes = routes
        if not routes:
            self.say('GAP', 'No visible HTTPRoute from the default Gateway to Service maas-api.',
                     'Inspect the controller-managed MaaS HTTPRoute, service name, route parent and gateway namespace.')
            return
        if len(routes) > 1:
            self.say('WARN', 'Multiple HTTPRoutes point to maas-api. Check path conflicts. Automated changes disabled.')
        for r in routes:
            ns, name = m(r, 'namespace'), m(r, 'name')
            targets = route_backends(r)
            self.say('INFO', f'HTTPRoute {ns}/{name} backends ' + ', '.join(s + '/maas-api:' + safe(p) for s, p in targets))
            paths = [match.get('path', {}).get('value') for rule in spec(r).get('rules', []) for match in rule.get('matches', [])]
            if paths and not any(x and ('/maas-api'.startswith(x) or x.startswith('/maas-api/')) for x in paths):
                self.say('WARN', 'HTTPRoute has no obvious /maas-api path. Check installed route rules and prefix rewriting.')
            parent_statuses = [p for p in status(r).get('parents', []) if default_parent(p.get('parentRef', {}), ns)]
            if not parent_statuses:
                self.say('GAP', 'No status for this HTTPRoute on the default gateway.')
            for ps in parent_statuses:
                a, rr = cond(ps, 'Accepted'), cond(ps, 'ResolvedRefs')
                self.route_ok = (a.get('status') == 'True' and rr.get('status') == 'True' and
                                 observed(a, r) and observed(rr, r))
                lvl = 'OK' if self.route_ok else ('FAIL' if 'False' in (a.get('status'), rr.get('status')) else 'GAP')
                self.say(lvl, 'Route parent ' + conditions(ps, ('Accepted', 'ResolvedRefs')),
                         '' if self.route_ok else 'Check allowedRoutes, listener host and section, service port, ReferenceGrant and route conditions.')
            if self.infra and any(x != self.infra for x, _ in targets):
                self.say('FAIL', 'HTTPRoute backend namespace differs from selected API namespace.')
            if self.svc and any(p not in {v.get('port') for v in spec(self.svc).get('ports', [])} for _, p in targets):
                self.say('FAIL', 'Backend reference port mismatch. Compare the HTTPRoute and Service ports.')
            self.nsobj = self.read('namespaces', ns)
            if self.nsobj and self.gw and management_target(r, self.svc, self.infra):
                self.label = selector_repair(r, self.gw, self.nsobj, self.infra)
                if self.label:
                    self.say('FAIL', f'Confirmed selector mismatch on {ns}. Missing {self.label}=true.',
                             'Review other Routes in this namespace. Preview repair attach-route if the access is intended.')
            aps = self.read('authpolicies.kuadrant.io', ns=ns, optional=True)
            matches = [p for p in aps or [] if spec(p).get('targetRef', {}).get('name') == name or m(p, 'name') == 'maas-api-auth-policy']
            if not matches:
                self.say('NOTE', 'No matching route AuthPolicy visible. Check delegated or gateway-level policies and RHCL.')
            for p in matches:
                st = status(p)
                bad = any(cond(st, k).get('status') == 'False' for k in ('Accepted', 'Enforced'))
                self.say('FAIL' if bad else 'INFO', 'AuthPolicy ' + safe(m(p, 'name')) + ' ' + conditions(st, ('Accepted', 'Enforced')),
                         'Inspect Kuadrant and Authorino dependencies. Keep authorization enabled.' if bad else '')
        if not self.infra:
            return
        bt = self.read('backendtlspolicies.gateway.networking.k8s.io', ns=self.infra, optional=True)
        for p in bt or []:
            if any(x.get('name') == API for x in spec(p).get('targetRefs', [])):
                for anc in status(p).get('ancestors', []):
                    bad = any(cond(anc, k).get('status') == 'False' for k in ('Accepted', 'ResolvedRefs'))
                    self.say('FAIL' if bad else 'INFO', 'BackendTLSPolicy ' + safe(m(p, 'name')) + ' ' +
                             conditions(anc, ('Accepted', 'ResolvedRefs')),
                             'Check the API serving certificate, service CA and policy hostname.' if bad else '')
        self.identity_ok = bool(self.ref_ok and self.dep and self.svc and len(routes) == 1 and
                                management_target(routes[0], self.svc, self.infra) and
                                (not self.declared or self.declared == self.infra) and
                                {ns for ns, _ in route_backends(routes[0])} == {self.infra} and
                                (self.declared or self.known.get(API, []) == [self.infra]) and
                                not m(self.dep, 'deletionTimestamp') and not m(self.svc, 'deletionTimestamp'))

    def backend(self):
        ports = [p['port'] for p in spec(self.svc).get('ports', [])
                 if p.get('port') in (443, 8443) and 'metrics' not in p.get('name', '')]
        if len(ports) != 1:
            self.say('GAP', 'Direct API health skipped. Need a unique HTTPS Service port 443 or 8443.')
            return
        try:
            results = loopback_health(self.oc, self.infra, ports[0])
        except Stop as e:
            self.say('GAP', f'Backend check unavailable ({e}).')
            return
        for path, (code, kind, _) in results.items():
            ok = code == 200 and kind in ('JSON', 'text')
            if path == '/health':
                self.backend_ok = ok
            if path == '/health/database' and code in (401, 403, 404, 405):
                self.say('NOTE', f'Internal {path} returned {code}. Endpoint may be restricted or absent on this version.')
                continue
            self.say('OK' if ok else 'FAIL', f'Direct service {path} {code or "-"} {kind}.',
                     '' if ok else 'Check service TLS, API health, database access and pod logs. The port-forward tests one pod.')

    def probe(self):
        host = self.a.gateway_host
        if not self.ref_ok or not hostname(host) or host not in self.hosts:
            raise Stop('Token probe refused. Supply a trusted exact HTTPS 443 listener hostname on the verified default gateway.')
        try:
            context = ssl.create_default_context(cafile=self.a.ca)
        except (OSError, ValueError, ssl.SSLError):
            raise Stop('Cannot load the trusted gateway CA file.')
        code, kind, _ = https(host, '/maas-api/health', context)
        self.say('OK' if code == 200 and kind in ('JSON', 'text') else 'WARN',
                 f'Gateway health {code or "-"} {kind}.')
        if code != 200 or kind != 'JSON':
            self.say('FAIL', 'Expected HTTP 200 JSON from gateway health. No bearer sent.',
                     'Verify trusted ingress CA, DNS target, listener certificate, Route and gateway endpoints. Compare with --backend.')
            return
        if not self.identity_ok or not verified_attachment(self.routes[0], self.gw, host):
            self.say('GAP', 'No verified management path to the selected backend on this listener. No bearer sent.',
                     'Confirm the default /maas-api HTTPRoute and current Accepted and ResolvedRefs status. Use the dashboard Network panel for limited-access users.')
            return
        token = self.oc.call('whoami', '-t').strip()
        if not token or not re.fullmatch(r'[!-~]+', token):
            raise Stop('No usable OpenShift login token. Sign in as the affected user.')
        try:
            for op in ('tenants', 'subscriptions', 'api-keys/search'):
                path = '/maas-api/v1/' + op
                res = https(host, path, context, token)
                if op == 'api-keys/search' and res[0] in (404, 405):
                    self.say('NOTE', f'Key search returned {res[0]}. Trying the legacy read-only GET /v1/api-keys.')
                    path = '/maas-api/v1/api-keys'
                    res = https(host, path, context, token)
                code, kind, size = res
                ok = code == 200 and kind == 'JSON' and size is not None
                self.probes[op] = ok
                suf = f' entries={size}' if size is not None else ''
                lvl = 'OK' if ok else ('GAP' if op == 'tenants' and code in (404, 405) else 'FAIL')
                if code == 200 and kind == 'JSON' and size is None:
                    lvl, suf = 'GAP', ' unrecognized list schema'
                self.say(lvl, ('POST ' if path.endswith('/search') else 'GET ') + path + f' {code or "-"} {kind}{suf}.')
                if code in (401, 403):
                    self.next.append('Check the affected login, AuthPolicy, token audience, subscription membership and Authorino. Do not rotate keys based on this alone.')
                elif code == 429:
                    self.next.append('Check rate limits. Retry once after the limit window.')
                elif code == 503 or kind == 'HTML':
                    self.next.append('Compare the OpenShift Route and gateway endpoints with direct API health. Inspect RHCL authorization and upstream TLS.')
                elif not ok and op == 'tenants':
                    self.next.append('Check tenant discovery and gateway hostname resolution against the failing dashboard request.')
                if ok and size == 0 and op == 'subscriptions':
                    self.next.append('An empty user subscription list can be valid. Compare identity, groups and tenant with governance access.')
        finally:
            token = None
        if all(self.probes.values()):
            self.next.insert(0, 'All three management endpoints responded with JSON for this login. If the UI still fails, compare the dashboard session, failed path, backend container logs, DNS and trusted CA.')
        elif self.probes.get('subscriptions') and not self.probes.get('api-keys/search'):
            self.next.insert(0, 'Key search failed while subscriptions succeeded. Inspect database access and the key handler before changing the gateway.')
        elif self.backend_ok and not self.probes.get('subscriptions') and not self.probes.get('api-keys/search'):
            self.next.insert(0, 'One pod passed direct health. Trace the shared gateway, AuthPolicy, service routing and backend TLS. Health alone cannot prove database readiness.')

    def run(self):
        print('MaaS dashboard doctor ' + VERSION + '  ' + datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds'))
        print('Cluster ' + safe(self.oc.server) + '  Tenant ' + TENANT)
        self.platform()
        self.gateway()
        self.stack()
        self.routing()
        if self.a.backend:
            self.backend()
        if self.a.gateway_host:
            self.probe()
        elif self.hosts:
            self.say('NOTE', 'Management endpoints untested. Confirm the displayed host and repeat check with --gateway-host HOST as the affected user.')
        if self.dep and spec(self.dep).get('replicas', 1) == 0:
            self.next.insert(0, 'maas-api is scaled to zero. Confirm intended state and scaling ownership before previewing resume-api.')
        print(f'Findings: {len(self.errors)} failed, {len(self.gaps)} gaps. Dashboard recovery requires a signed-in browser check.')
        for msg in dict.fromkeys(self.next):
            print('Next: ' + msg)
        return 1 if self.errors else 3 if self.gaps else 0

def credential():
    if not sys.stdin.isatty():
        raise Stop('Use a private interactive terminal to restore the original DB connection.')
    with warnings.catch_warnings():
        warnings.simplefilter('error', getpass.GetPassWarning)
        try:
            uri = getpass.getpass('Original PostgreSQL TLS URI (hidden): ')
        except (EOFError, getpass.GetPassWarning):
            raise Stop('Cannot securely read the URI.')
    try:
        v = urlsplit(uri)
        modes = parse_qs(v.query).get('sslmode', [])
        valid = (v.scheme in ('postgres', 'postgresql') and v.hostname and v.username and
                 v.path.strip('/') and not v.fragment and not re.search(r'\s', uri) and
                 (v.port or 5432) > 0 and len(modes) == 1 and modes[0] in ('require', 'verify-ca', 'verify-full'))
    except ValueError:
        valid = False
    if not valid:
        raise Stop('Expected the original PostgreSQL URI with database name and explicit TLS mode. Otherwise use your secret manager.')
    return base64.b64encode(uri.encode()).decode()


def patch(oc, resource, ns, obj, change):
    rv = m(obj, 'resourceVersion')
    if not rv or not m(obj, 'uid'):
        raise Stop('No object version. Review the target manually.')
    change.setdefault('metadata', {}).update({'resourceVersion': rv, 'uid': m(obj, 'uid')})
    args = ['patch', resource, m(obj, 'name'), '--type=merge', '-p', json.dumps(change), '-o', 'name']
    if ns:
        args.extend(['-n', ns])
    oc.call(*args, '--dry-run=server')
    oc.call(*args)


def repair(d):
    a, ns, oc = d.a, d.infra, d.oc
    if a.apply and (not a.server or a.server.rstrip('/') != oc.server or a.api_namespace != ns):
        raise Stop('Supply the reviewed --server and --api-namespace from the check for an apply.')
    if not d.identity_ok or a.api_namespace and a.api_namespace != d.declared and d.declared:
        raise Stop('Cannot confirm one default tenant API backend. Resolve discovery or ownership first.')
    if not d.gw or m(d.gw, 'deletionTimestamp') or m(d.routes[0], 'deletionTimestamp'):
        raise Stop('Gateway or route unavailable or terminating.')
    action = a.action
    dep = d.dep
    if action == 'attach-route':
        if not d.label:
            raise Stop('No unique missing permitted selector label with current NotAllowedByListeners evidence.')
        route = d.routes[0]
        if not any(match.get('path', {}).get('value') in ('/maas-api', '/maas-api/')
                   for rule in spec(route).get('rules', []) for match in rule.get('matches', [])):
            raise Stop('Expected a management path /maas-api on the selected HTTPRoute.')
        rows = oc.get(HTTPROUTES, ns=ns)
        others = [m(r, 'name') for r in rows if m(r, 'uid') != m(route, 'uid') and
                  any(default_parent(p, ns) for p in spec(r).get('parentRefs', []))]
        print(f'Plan: add {d.label}=true to namespace {ns}. This permits eligible routes in that namespace.')
        print('Other HTTPRoutes targeting this gateway: ' + (', '.join(map(safe, others)) or 'none observed'))
    elif action == 'resume-api':
        if spec(dep).get('replicas') != 0 or spec(dep).get('paused') or status(dep).get('availableReplicas', 0) > 0:
            raise Stop('Only an unpaused maas-api Deployment explicitly scaled to zero is eligible.')
        hpas = oc.get('horizontalpodautoscalers.autoscaling', ns=ns)
        if any(spec(h).get('scaleTargetRef', {}).get('name') == API for h in hpas):
            raise Stop('Autoscaler owns maas-api. Correct its intended configuration.')
        print(f'Plan: set {ns}/maas-api from 0 to 1 replica. Confirm this agrees with operator and GitOps intent.')
    elif action == 'restart-api':
        if not a.after_db_update:
            raise Stop('Only use restart-api with --after-db-update after correcting or rotating the existing DB Secret.')
        if (spec(dep).get('paused') or spec(dep).get('replicas', 1) < 1 or
                (DB_KEY, SECRET, DB_KEY) not in db_refs(dep) or oc.dbkey(ns) != 'present'):
            raise Stop('Expected an active API Deployment with its referenced DB Secret key present.')
        if status(dep).get('observedGeneration') != m(dep, 'generation'):
            raise Stop('Deployment generation has not been observed. Recheck before restarting.')
        print(f'Plan: roll only {ns}/maas-api to reload DB credentials. This may briefly interrupt key operations.')
    elif action == 'restore-db':
        if (d.db_state != 'missing-secret' or status(dep).get('availableReplicas', 0) > 0
                or spec(dep).get('replicas', 1) < 1 or spec(dep).get('paused')
                or status(dep).get('observedGeneration') != m(dep, 'generation')):
            raise Stop('Restore only when the exact referenced Secret is confirmed missing and the API has no available replicas. Existing Secrets are never overwritten.')
        print(f'Plan: create missing {ns}/{SECRET} with {DB_KEY} for the original database. Use a secret manager instead if managed externally.')
    if not a.apply:
        print('Preview only. No resource was changed. Review the plan and run the same repair with --apply --api-namespace ' + ns + ' --server ' + safe(oc.server))
        return 0
    if action == 'attach-route':
        current = oc.get(HTTPROUTES, m(route, 'name'), ns)
        gw = oc.get(GATEWAYS, GW, GW_NS)
        nsobj = oc.get('namespaces', ns)
        if (m(current, 'uid') != m(route, 'uid') or m(gw, 'uid') != m(d.gw, 'uid') or
                m(current, 'generation') != m(route, 'generation') or m(gw, 'generation') != m(d.gw, 'generation') or
                not management_target(current, oc.get('services', API, ns), ns) or
                m(nsobj, 'uid') != m(d.nsobj, 'uid') or selector_repair(current, gw, nsobj, ns) != d.label):
            raise Stop('Attachment evidence changed. Recheck.')
        patch(oc, 'namespace', '', nsobj, {'metadata': {'labels': {d.label: 'true'}}})
        print('Namespace label applied. Waiting up to 90 seconds for route acceptance.')
        for _ in range(18):
            r = oc.get(HTTPROUTES, m(route, 'name'), ns)
            if m(r, 'uid') != m(route, 'uid'):
                raise Stop('Route changed after patch. Inspect live state.')
            if any(default_parent(p.get('parentRef', {}), ns) and
                   all(cond(p, k).get('status') == 'True' and observed(cond(p, k), r) for k in ('Accepted', 'ResolvedRefs'))
                   for p in status(r).get('parents', [])):
                break
            time.sleep(5)
        else:
            raise Stop('Label applied but route acceptance unconfirmed. Check listener conditions and rollback guidance.')
    else:
        if action == 'restore-db':
            payload = {'apiVersion': 'v1', 'kind': 'Secret', 'metadata': {'name': SECRET, 'namespace': ns},
                       'type': 'Opaque', 'data': {DB_KEY: credential()}}
            current = oc.get('deployments.apps', API, ns)
            if (oc.dbkey(ns) != 'missing-secret' or m(current, 'uid') != m(dep, 'uid')
                    or (DB_KEY, SECRET, DB_KEY) not in db_refs(current) or spec(current).get('replicas', 1) < 1
                    or status(current).get('observedGeneration') != m(current, 'generation')
                    or m(current, 'generation') != m(dep, 'generation') or status(current).get('availableReplicas', 0) > 0):
                raise Stop('Resource changed since inspection. Repeat the check.')
            oc.call('create', '-f', '-', '-n', ns, '-o', 'name', data=json.dumps(payload))
            print('Missing Secret created. Waiting for the existing pods to recover.')
        else:
            if action == 'resume-api':
                change = {'replicas': 1}
            else:
                stamp = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds')
                change = {'template': {'metadata': {'annotations': {'kubectl.kubernetes.io/restartedAt': stamp}}}}
            patch(oc, 'deployment.apps', ns, dep, {'spec': change})
            print('Deployment patch submitted. Checking rollout.')
        try:
            oc.call('rollout', 'status', 'deployment/maas-api', '-n', ns, '--timeout=180s', '--request-timeout=200s', timeout=215)
        except Stop:
            raise Stop('Change submitted but rollout unconfirmed. Inspect readiness and events before another change.')
    print('Rechecking cluster state. Confirm recovery in both dashboard views after testing the gateway.')
    return Doctor(oc, a).run()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['check', 'verify', 'repair'], nargs='?', default='check')
    parser.add_argument('action', choices=['attach-route', 'resume-api', 'restore-db', 'restart-api'], nargs='?')
    parser.add_argument('--api-namespace', help='Explicit project for the default maas-api. Required for apply.')
    parser.add_argument('--dashboard-namespace', help='Override the dashboard project lookup.')
    parser.add_argument('--logs', action='store_true', help='Print recent log categories only, never raw lines.')
    parser.add_argument('--check-db', action='store_true', help='Check existence of the referenced maas-db-config key via oc. Needs get Secret.')
    parser.add_argument('--gateway-host', help='Trusted exact 443 listener DNS name. Enables affected-user token checks over HTTPS.')
    parser.add_argument('--ca', help='Trusted PEM bundle for the gateway.')
    parser.add_argument('--backend', action='store_true', help='Probe API health via transient loopback-only port-forward and service CA.')
    parser.add_argument('--after-db-update', action='store_true', help='Confirm an actual DB Secret update for restart-api.')
    parser.add_argument('--server', help='Expected OpenShift API server URL, required for writes.')
    parser.add_argument('--apply', action='store_true', help='Apply one eligible repair after reviewing the preview.')
    parser.add_argument('--version', action='version', version=VERSION)
    a = parser.parse_args(argv)
    if (a.command == 'repair') != bool(a.action) or (a.command != 'repair' and (a.apply or a.after_db_update)):
        parser.error('Use repair with one action. Writes require --apply.')
    if a.command == 'verify' and not a.gateway_host:
        parser.error('verify requires --gateway-host with the trusted exact listener DNS name.')
    if a.ca and not a.gateway_host:
        parser.error('--ca requires --gateway-host.')
    if a.after_db_update and a.action != 'restart-api':
        parser.error('--after-db-update is for restart-api only.')
    if a.apply and not (a.server and a.api_namespace):
        parser.error('--apply requires --server and --api-namespace.')
    if a.api_namespace:
        namespace(a.api_namespace)
    if a.dashboard_namespace:
        namespace(a.dashboard_namespace)
    oc = OC()
    if a.server and a.server.rstrip('/') != oc.server:
        raise Stop('API server mismatch. No changes submitted.')
    check = Doctor(oc, a)
    result = check.run()
    if a.command == 'repair':
        return repair(check)
    return result


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (Stop, KeyboardInterrupt) as exc:
        print('Stopped: ' + str(exc or 'interrupted') + '. Recheck current state before retrying.', file=sys.stderr)
        sys.exit(2)
    except Exception as exc:
        print('Stopped: unexpected ' + type(exc).__name__ + '. Details withheld to keep cluster data private. Recheck live state.', file=sys.stderr)
        sys.exit(2)
