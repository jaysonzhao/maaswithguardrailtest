#!/usr/bin/env python3
"""Read-only OpenShift diagnostics for Kuadrant WASM failures on the default MaaS gateway."""
import argparse
import datetime
import http.client
import json
import os
import re
import ssl
import subprocess
import sys
import time
from urllib.parse import urlsplit

OP = 'kuadrant-operator-controller-manager'
GW = 'maas-default-gateway'
OPS, ING = 'openshift-operators', 'openshift-ingress'
MGT, API = 'ai-tenants', 'redhat-ai-gateway-infra'
SVC = 'kuadrant-operator-wasm'
RULES = {
    'wasm_fail_stream': r'\bwasm_fail_stream\b',
    'shim_load_failed': r'kuadrant-wasm-shim failed to load',
    'remote_fetch_failed': r'Retry limit exceeded for fetching',
    'fail_closed': r'configured to fail closed failed to load',
    'liveness_failure': r'(failed liveness probe|liveness probe failed)',
    'probe_timeout': r'(probe|/readyz|/healthz).*(timeout|deadline exceeded)',
    'eviction': r'evicted|low on resource: ephemeral-storage',
    'oom': r'\bOOMKilled\b|out of memory',
    'panic': r'panic:|fatal error:',
    'election_failure': r'(leader election lost|failed to renew lease|error retrieving resource lock)',
    'api_throttled': r'(client-side throttling|TooManyRequests|throttling request)',
    'timeout': r'(context deadline exceeded|i/o timeout)',
    'forbidden': r'forbidden|Unauthorized',
    'tls': r'x509:|TLS handshake error',
    'refused': r'connection refused',
    'disk_full': r'no space left on device',
    'reconcile_error': r'reconciler error|failed to reconcile',
}


def counts(text):
    return dict((k, len(items)) for k, pat in RULES.items() if (items := re.findall(pat, text, re.I)))


def field(o, k):
    return o.get(k) or {}


def meta(o):
    return field(o, 'metadata')


def name(o):
    return meta(o).get('name', '?')


def state(o):
    return field(o, 'status')


def spec(o):
    return field(o, 'spec')


def cond(o, key):
    return next((v.get('status') for v in state(o).get('conditions') or [] if v.get('type') == key), '?')


def owner(o, kind):
    return next((x.get('name') for x in meta(o).get('ownerReferences') or []
                 if x.get('controller') and x.get('kind') == kind), '')


def live(pod):
    return not meta(pod).get('deletionTimestamp') and state(pod).get('phase') not in ('Failed', 'Succeeded')


def valid(s):
    return isinstance(s, str) and re.fullmatch(r'[a-z0-9][a-z0-9.-]{0,252}', s) and '..' not in s


class Reader:
    def __init__(self):
        self.prefix = ['oc', '--request-timeout=18s']
        self.gaps = 0
        context = self.read('context', 'config', 'current-context').strip()
        if not context:
            raise RuntimeError('No oc context. Sign in first.')
        self.prefix.append('--context=' + context)
        server = self.read('server', 'whoami', '--show-server').strip()
        parsed = urlsplit(server)
        if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.query or parsed.fragment:
            raise RuntimeError('Check your OpenShift API server.')
        self.prefix.append('--server=' + server)
        if not self.read('login', 'whoami').strip():
            raise RuntimeError('Check oc login.')
        print('Cluster', parsed.hostname, flush=True)

    def read(self, title, *args):
        if args[0] not in ('get', 'logs', 'config', 'whoami'):
            raise RuntimeError('Read-only operations required.')
        try:
            out = subprocess.run(self.prefix + list(args), capture_output=True, stdin=subprocess.DEVNULL,
                                 timeout=30, check=False)
        except (OSError, subprocess.TimeoutExpired):
            out = None
        if not out or out.returncode:
            msg = out.stderr.decode(errors='replace') if out else ''
            code = next((i for i in ['Forbidden', 'Unauthorized', 'NotFound', 'timeout', 'BadRequest']
                         if i.lower() in msg.lower()), 'read failed')
            print('GAP', title, code)
            self.gaps += 1
            return ''
        return out.stdout.decode(errors='replace')

    def data(self, title, *args):
        text = self.read(title, 'get', *args)
        if not text.strip():
            return {}
        try:
            obj = json.loads(text)
            if isinstance(obj, dict):
                return obj
        except ValueError:
            pass
        self.gaps += 1
        print('GAP', title, 'unexpected result')
        return {}

    def get(self, kind, ns='', key='', selector=''):
        where = ['-A'] if ns == '*' else (['-n', ns] if ns else [])
        args = [key, '--ignore-not-found'] if key else []
        if selector:
            args.extend(['-l', selector])
        obj = self.data('/'.join((ns, kind, key)), kind, *args, *where, '-o', 'json')
        return obj if key else obj.get('items') or []


def capacity(k):
    return ('%.2fGiB' % (k / (1024 ** 3))) if isinstance(k, (float, int)) else '?'


def show_disk(r, node):
    if not valid(node):
        return
    doc = r.data('filesystem summary ' + node, '--raw', '/api/v1/nodes/' + node + '/proxy/stats/summary')
    summary = field(doc, 'node')
    runtime = field(summary, 'runtime')
    for k, v in [('nodefs', field(summary, 'fs')), ('imagefs', field(runtime, 'imageFs')),
                 ('containerfs', field(runtime, 'containerFs'))]:
        if v:
            print('  FS', node, k, 'available', capacity(v.get('availableBytes')),
                  'total', capacity(v.get('capacityBytes')), 'freeInodes', v.get('inodesFree', '?'))


def relevant_events(r, ns, uid):
    if not re.fullmatch('[a-zA-Z0-9-]+', uid or ''):
        return
    events = r.data('operator events', 'events', '-n', ns, '--field-selector=involvedObject.uid=' + uid,
                    '-o', 'json').get('items', [])
    for e in events:
        flags = counts(e.get('message', ''))
        if flags or e.get('type') == 'Warning':
            print('  EVENT', e.get('lastTimestamp') or e.get('eventTime') or meta(e).get('creationTimestamp'),
                  e.get('reason'), 'count', e.get('count', 1), *flags)


def health(r, host, ca):
    gw = r.get('gateways.gateway.networking.k8s.io', ING, GW)
    listeners = {x.get('hostname') for x in spec(gw).get('listeners', []) if x.get('port') == 443 and x.get('protocol') == 'HTTPS'}
    if not host:
        print('TLS probe skipped. Confirm a trusted listener first.', ', '.join(sorted(x for x in listeners if valid(x))))
        return None
    if not valid(host) or host not in listeners or '.' not in host or not re.search('[a-z]', host):
        raise RuntimeError('Expected a trusted, exact DNS listener on the default gateway.')
    conn = None
    try:
        conn = http.client.HTTPSConnection(host, 443, timeout=8, context=ssl.create_default_context(cafile=ca))
        conn.request('GET', '/maas-api/health', headers={'Connection': 'close'})
        res = conn.getresponse()
        print('TLS GET /maas-api/health', res.status)
        return res.status
    except (OSError, ValueError, http.client.HTTPException) as e:
        print('GAP health', type(e).__name__, 'verify DNS, certificate trust and routing')
        r.gaps += 1
        return 0
    finally:
        if conn:
            conn.close()


def monitor(r, pod, namespace, container, window):
    key = name(pod)
    node = spec(pod).get('nodeName')
    status = next((x for x in state(pod).get('containerStatuses', []) if x.get('name') == container), {})
    prior = field(field(status, 'lastState'), 'terminated')
    print('POD', key, 'node', node, 'ready', cond(pod, 'Ready'), 'restarts', status.get('restartCount', '?'),
          'now', field(field(status, 'state'), 'waiting').get('reason', state(pod).get('phase')),
          'last', prior.get('reason', '-'), prior.get('exitCode', '-'), prior.get('finishedAt', '-'))
    if not valid(key):
        return {}
    info = r.data('pod metrics ' + key, '--raw', '/apis/metrics.k8s.io/v1beta1/namespaces/' + namespace + '/pods/' + key)
    for c in info.get('containers', []):
        if c.get('name') == container:
            usage = field(c, 'usage')
            print('  CURRENT USAGE', container, 'CPU', usage.get('cpu'), 'memory', usage.get('memory'), info.get('timestamp'))
    if container == 'manager':
        relevant_events(r, namespace, meta(pod).get('uid'))
    recent = {}
    for previous in (False, True):
        if previous and (not status.get('restartCount') or container != 'manager'):
            continue
        opt = ['--previous'] if previous else ['--since=' + str(window) + 's']
        log = r.read(key + ' logs', 'logs', '-n', namespace, key, '-c', container, '--tail=1000', '--limit-bytes=1048576', *opt)
        if not previous:
            recent = counts(log)
        print('  SIGNALS', 'previous instance' if previous else 'recent instance', counts(log) if log else 'no log evidence')
    return recent


def endpoints(r, ns, svc):
    rows = r.get('endpointslices.discovery.k8s.io', ns, selector='kubernetes.io/service-name=' + svc)
    ready, total = set(), set()
    for row in rows:
        for ep in row.get('endpoints', []):
            target = field(ep, 'targetRef').get('name') or ','.join(ep.get('addresses') or [])
            c = field(ep, 'conditions')
            total.add(target)
            if c.get('ready') is True and not c.get('terminating'):
                ready.add(target)
    print('ENDPOINTS', ns + '/' + svc, 'explicitly Ready', len(ready), 'of', len(total), 'targets', *sorted(ready))
    return ready


def sample(r, args):
    print('\nUTC', datetime.datetime.now(datetime.timezone.utc).isoformat(), flush=True)
    blocked, members, pressure = [], [], set()
    installed = False
    for c in r.get('clusterserviceversions.operators.coreos.com', OPS):
        if name(c).startswith('rhcl-operator.'):
            print('RHCL', name(c), state(c).get('phase'), state(c).get('reason'))
            installed |= state(c).get('phase') == 'Succeeded'
    if not installed:
        blocked.append('no Succeeded RHCL CSV')
    dep = r.get('deployments.apps', OPS, OP)
    print('OPERATOR ready/desired', state(dep).get('readyReplicas', 0), '/', spec(dep).get('replicas', '?'))
    template = spec(spec(dep).get('template') or {})
    for c in template.get('containers', []):
        if c.get('name') == 'manager':
            res = field(c, 'resources')
            print('  manager requests', res.get('requests'), 'limits', res.get('limits'))
            for probe in ['startupProbe', 'readinessProbe', 'livenessProbe']:
                if probe in c:
                    p = c[probe]
                    print(' ', probe, 'timeout', p.get('timeoutSeconds', 1), 'period', p.get('periodSeconds', 10),
                          'failures', p.get('failureThreshold', 3))
    for node in r.get('nodes'):
        if cond(node, 'DiskPressure') == 'True':
            pressure.add(name(node))
        if name(node) in pressure or cond(node, 'Ready') != 'True' or cond(node, 'MemoryPressure') == 'True':
            print('NODE', name(node), 'Ready', cond(node, 'Ready'), 'DiskPressure', cond(node, 'DiskPressure'),
                  'MemoryPressure', cond(node, 'MemoryPressure'))
    for tenant in ['models-as-a-service', 'rails-lab']:
        t = r.get('aitenants.maas.opendatahub.io', MGT, tenant)
        g = field(state(t), 'gatewayRef')
        print('TENANT', tenant, 'gateway', g.get('namespace', '?'), g.get('name', '?'), 'phase', state(t).get('phase', '?'))
    for project in ['llm', 'oss-rails-lab']:
        model = r.get('llminferenceservices.serving.kserve.io', project, 'gpt-oss-20b')
        print('MODEL', project, 'gateway refs', [(g.get('namespace'), g.get('name')) for g in
              field(field(spec(model), 'router'), 'gateway').get('refs', [])], 'ready', cond(model, 'Ready'))
    operator_pods = [p for p in r.get('pods', OPS) if name(p).startswith(OP + '-') and live(p)]
    gateway_pods = [p for p in r.get('pods', ING) if live(p) and
                    (name(p).startswith(GW + '-') or field(meta(p), 'labels').get('gateway.networking.k8s.io/gateway-name') == GW)]
    if not operator_pods or not all(cond(p, 'Ready') == 'True' for p in operator_pods):
        blocked.append('operator unready')
    if not gateway_pods or not all(cond(p, 'Ready') == 'True' for p in gateway_pods):
        blocked.append('gateway pod readiness')
    for p in operator_pods + gateway_pods:
        node = spec(p).get('nodeName')
        if node:
            members.append(node)
        if node in pressure:
            print('  DISK PRESSURE COLOCATED', name(p), node)
    if pressure:
        blocked.append('node disk pressure')
    if args.disk:
        for node in sorted(set(members) | pressure):
            show_disk(r, node)
    for p in operator_pods:
        monitor(r, p, OPS, 'manager', args.window)
    services = [s for s in r.get('services', OPS) if 'wasm' in name(s)]
    if not any(name(x) == SVC for x in services):
        services += [s for s in r.get('services', '*') if name(s) == SVC]
    verified = False
    for s in services:
        ready = endpoints(r, meta(s)['namespace'], name(s))
        if name(s) == SVC and ready.intersection(name(p) for p in operator_pods if cond(p, 'Ready') == 'True'):
            verified = True
    if not verified:
        blocked.append('no confirmed Ready operator WASM endpoint')
    for svc in ['maas-api', 'postgres']:
        if not endpoints(r, API, svc):
            print('  REVIEW', svc, 'check actual project and service before diagnosing dependency failure')
    replicas = {name(x): owner(x, 'Deployment') for x in r.get('replicasets.apps', ING)}
    for p in gateway_pods:
        print('GATEWAY owner', replicas.get(owner(p, 'ReplicaSet')) or 'unverified')
        recent = monitor(r, p, ING, 'istio-proxy', args.window)
        if recent.get('wasm_fail_stream') or recent.get('shim_load_failed'):
            blocked.append('recent proxy WASM errors on ' + name(p))
    for f in r.get('envoyfilters.networking.istio.io', ING):
        source = json.dumps(spec(f))
        if GW in source or GW in name(f):
            print('FILTER', name(f), 'generation', meta(f).get('generation'),
                  'WASM name found', 'kuadrant-wasm-shim' in source,
                  'retry field present', bool(re.search(r'"retry(_policy|Policy)"', source)))
    for kind in ['authpolicies.kuadrant.io', 'ratelimitpolicies.kuadrant.io']:
        for p in r.get(kind, ING):
            if field(spec(p), 'targetRef').get('name') == GW:
                signals = [(x.get('type'), x.get('status'), x.get('reason')) for x in state(p).get('conditions', [])
                           if x.get('type') in ['Enforced', 'Accepted']]
                print('POLICY', kind, name(p), signals)
                if any(x[1] != 'True' for x in signals):
                    blocked.append('review policy ' + name(p))
    for hpa in r.get('horizontalpodautoscalers.autoscaling', ING):
        target = field(spec(hpa), 'scaleTargetRef').get('name', '')
        if target.startswith(GW + '-'):
            live_deploy = target in set(replicas.values())
            print('HPA', name(hpa), 'target', target, 'owns replica set', live_deploy, 'AbleToScale', cond(hpa, 'AbleToScale'))
    code = health(r, args.gateway_host, args.ca)
    if code is not None and code != 200:
        blocked.append('gateway health failed or unverified')
    print('REVIEW', ', '.join(blocked) or 'No selected blockers found. Verify WASM loads and authenticated API responses separately.')
    return bool(blocked)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--disk', action='store_true', help='Read node filesystem summary metrics. Requires node proxy access.')
    parser.add_argument('--repeat-after', type=int, default=0, metavar='SECONDS', help='Collect a second sample after 10 to 900 seconds.')
    parser.add_argument('--gateway-host', help='Trusted exact default HTTPS listener for an unauthenticated health GET.')
    parser.add_argument('--ca', help='PEM bundle for the optional TLS check')
    args = parser.parse_args()
    if args.repeat_after and not 10 <= args.repeat_after <= 900:
        parser.error('--repeat-after must be 0 or 10 to 900')
    os.umask(0o077)
    r = Reader()
    args.window = 600
    blocked = sample(r, args)
    if args.repeat_after:
        print('Waiting for the second sample.', flush=True)
        time.sleep(args.repeat_after)
        args.window = args.repeat_after
        blocked = sample(r, args)
    print('Read gaps across samples', r.gaps, 'No cluster changes. Review names before sharing.')
    return 1 if blocked else (3 if r.gaps else 0)


if __name__ == '__main__':
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
    except RuntimeError as err:
        sys.exit(str(err))
    except Exception as err:
        sys.exit('Check interrupted. ' + type(err).__name__ + '. Details withheld.')
