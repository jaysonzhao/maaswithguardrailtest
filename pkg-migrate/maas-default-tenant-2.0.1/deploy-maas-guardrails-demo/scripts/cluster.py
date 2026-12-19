"""Minimal OpenShift client for the default-tenant migration. Python 3.9+, Linux/macOS."""
import json
import re
import subprocess
import time
from urllib.parse import urlsplit


class Stop(Exception):
    """Stop safely without exposing captured output or credentials."""


def _name(symbol):
    if (not isinstance(symbol, str) or len(symbol) > 253 or
            not re.fullmatch(r'[A-Za-z0-9](?:[A-Za-z0-9._:-]*[A-Za-z0-9])?', symbol)
            or '..' in symbol):
        raise Stop('Unsafe or empty resource identifier.')
    return symbol


def _scope(ns, allow_all=False):
    if ns == '*' and allow_all:
        return ['-A']
    return [] if ns == '' else ['-n', _name(ns)]


def _json(text):
    try:
        obj = json.loads(text)
    except (ValueError, TypeError, RecursionError):
        raise Stop('Invalid JSON from oc. Inspect access and API availability.') from None
    if not isinstance(obj, dict):
        raise Stop('Expected a Kubernetes object from oc.')
    return obj


def _identity(obj):
    meta = obj.get('metadata') or {}
    ns = meta.get('namespace', '')
    _scope(ns)
    return ns, _name(meta.get('name'))


def _version(obj):
    meta = obj.get('metadata') or {}
    values = (meta.get('uid'), meta.get('resourceVersion'))
    if any(not isinstance(v, str) or not v.strip() for v in values):
        raise Stop('Missing UID or resourceVersion. Refresh the inventory.')
    return values


def _path(kind, obj):
    """Use the installed resource's actual served version. No guessed plurals."""
    ns, name = _identity(obj)
    plural, _, group = _name(kind).partition('.')
    api = obj.get('apiVersion', '')
    if group:
        if not isinstance(api, str) or not api.startswith(group + '/'):
            raise Stop('Resource group and apiVersion disagree.')
        version = _name(api[len(group) + 1:])
        prefix = '/apis/' + _name(group) + '/' + version
    elif api == 'v1':
        prefix = '/api/v1'
    else:
        raise Stop('Use the fully qualified plural API resource name.')
    return prefix + ('/namespaces/' + ns if ns else '') + '/' + _name(plural) + '/' + name


def _failure(text):
    # Never return server text. Some validation errors echo the submitted body.
    for pattern, reason in (
        ('forbidden', 'Forbidden'), ('unauthorized', 'Unauthorized'),
        ('notfound', 'NotFound'), ('not found', 'NotFound'),
        ('doesn\'t have a resource type', 'API not installed'),
        ('no matches for kind', 'API not installed'),
        ('x509:', 'TLS verification failed'), ('conflict', 'conflict or stale resource version'),
        ('test failed', 'JSON Patch test failed'), ('alreadyexists', 'already exists'),
        ('invalid', 'rejected by API validation'), ('timeout', 'timeout'),
        ('serviceunavailable', 'Service Unavailable'), ('connection refused', 'connection refused')
    ):
        if pattern in text.lower():
            return reason
    return 'command failed'


class Cluster:
    def __init__(self):
        self._cmd = ['oc']
        self.context = self.call('config', 'current-context').strip()
        if not self.context:
            raise Stop('Sign in with oc and select the intended context.')
        self._cmd.append('--context=' + self.context)
        self.server = self.call('whoami', '--show-server').strip().rstrip('/')
        try:
            parsed = urlsplit(self.server)
            valid = (parsed.scheme == 'https' and parsed.hostname and parsed.username is None
                     and not parsed.query and not parsed.fragment and (parsed.port or 443) > 0
                     and not re.search(r'\s', self.server))
        except ValueError:
            valid = False
        if not valid:
            raise Stop('Invalid OpenShift API server URL. Check the selected context.')
        self._cmd.append('--server=' + self.server)
        self.call('whoami')

    def call(self, *args, data=None, timeout=45):
        """Pin context and server. Only a short failure category reaches the caller."""
        cmd = list(self._cmd)
        if any(str(arg).split('=', 1)[0] in ('--server', '--context', '--kubeconfig', '-s') for arg in args):
            raise Stop('A pinned oc command cannot override cluster selection.')
        if not any(str(x).split('=', 1)[0] == '--request-timeout' for x in args):
            cmd.append('--request-timeout=' + str(max(1, int(timeout) - 2)) + 's')
        if isinstance(data, (dict, list)):
            data = json.dumps(data)
        if isinstance(data, str):
            data = data.encode()
        try:
            res = subprocess.run(cmd + list(args), input=data, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, timeout=timeout, check=False)
        except FileNotFoundError:
            raise Stop('Install oc and ensure it is in PATH.') from None
        except (OSError, subprocess.TimeoutExpired):
            raise Stop('oc failed or timed out. Recheck cluster state before retrying.') from None
        if res.returncode:
            reason = _failure(res.stderr.decode('utf-8', errors='replace'))
            verb = args[0] if args and str(args[0]).isalpha() else 'request'
            raise Stop('oc ' + verb + ' failed (' + reason + ').')
        try:
            return res.stdout.decode('utf-8')
        except UnicodeDecodeError:
            raise Stop('Unexpected response encoding from oc.') from None

    def _read(self, kind, ns, name, output):
        key = _name(kind) + '/' + _name(name)
        try:
            return self.call('get', kind, name, *_scope(ns), '--ignore-not-found', '-o', output).strip()
        except Stop as exc:
            # Some oc versions surface a deleted project as a separate NotFound.
            if ns and '(NotFound)' in str(exc) and not self.meta('namespaces', '', ns):
                return ''
            raise Stop(f'Cannot read {ns}/{key}. {exc}') from None

    def get(self, kind, ns, name):
        text = self._read(kind, ns, name, 'json')
        if not text:
            return {}
        obj = _json(text)
        if _identity(obj) != (ns, name):
            raise Stop('Unexpected resource returned by oc get.')
        return obj

    def meta(self, kind, ns, name):
        """Only output metadata from oc, even for the last pre-delete checks on Secrets."""
        cols = ('apiVersion', 'kind', 'metadata.namespace', 'metadata.name',
                'metadata.uid', 'metadata.resourceVersion')
        fmt = 'jsonpath=' + r'{"\t"}'.join('{.' + col + '}' for col in cols)
        raw = self._read(kind, ns, name, fmt)
        if not raw:
            return {}
        fields = raw.split('\t')
        if len(fields) != 6 or not fields[0] or not fields[1] or fields[2:4] != [ns, name]:
            raise Stop('Unexpected metadata from oc. Refresh the inventory.')
        meta = {'name': name, 'uid': fields[4], 'resourceVersion': fields[5]}
        if ns:
            meta['namespace'] = ns
        obj = {'apiVersion': fields[0], 'kind': fields[1], 'metadata': meta}
        _version(obj)
        return obj

    def ls(self, kind, ns='*'):
        _name(kind)
        try:
            result = _json(self.call('get', kind, *_scope(ns, True), '-o', 'json', timeout=90))
        except Stop as exc:
            if ns and ns != '*' and '(NotFound)' in str(exc) and not self.meta('namespaces', '', ns):
                return []
            raise Stop(f'Cannot inventory {ns}/{kind}. {exc}') from None
        rows = result.get('items')
        if not isinstance(rows, list) or (result.get('metadata') or {}).get('continue'):
            raise Stop(f'Incomplete inventory for {kind}.')
        for item in rows:
            if not isinstance(item, dict) or (_identity(item)[0] != ns and ns != '*'):
                raise Stop(f'Unexpected item in inventory for {kind}.')
        return rows

    def need(self, verb, kind, ns, name=''):
        resource = _name(kind) + ('/' + _name(name) if name else '')
        try:
            response = self.call('auth', 'can-i', _name(verb), resource, *_scope(ns, True))
        except Stop as exc:
            raise Stop(f'Cannot confirm {verb} permission on {ns}/{resource}. {exc}') from None
        if response.strip() != 'yes':
            raise Stop(f'Permission required for {verb} on {ns}/{resource}.')
        return True

    def _write(self, args, data, obj, dry):
        identity = _identity(obj)
        for preview in (True,) if dry else (True, False):
            command = args + (['--dry-run=server'] if preview else [])
            try:
                result = _json(self.call(*command, data=json.dumps(data)))
            except Stop as exc:
                step = 'server dry-run' if preview else 'write'
                raise Stop(f'{step} failed for {identity[0]}/{identity[1]}. {exc}') from None
            if args[0] == 'patch' and result.get('metadata', {}).get('uid') != obj['metadata']['uid']:
                raise Stop('UID changed in patch result. Refresh the inventory.')
            if _identity(result) != identity:
                raise Stop('Unexpected resource identity returned by a write. Recheck cluster state.')
        return result

    def patch(self, kind, obj, ops, dry=False):
        ns, name = _identity(obj)
        uid, rv = _version(obj)
        if (obj.get('metadata') or {}).get('deletionTimestamp'):
            raise Stop(f'Cannot patch terminating {ns}/{name}.')
        if not isinstance(ops, list) or not ops:
            raise Stop('A nonempty JSON Patch list is required.')
        changes = [{'op': 'test', 'path': '/metadata/uid', 'value': uid},
                   {'op': 'test', 'path': '/metadata/resourceVersion', 'value': rv}] + ops
        # Avoid command-line exposure of patches. oc reads --patch-file via os.ReadFile.
        args = ['patch', _name(kind), name, *_scope(ns), '--type=json',
                '--patch-file', '/dev/stdin', '-o', 'json']
        return self._write(args, changes, obj, dry)

    def create(self, obj, dry=False):
        ns, _ = _identity(obj)
        return self._write(['create', '-f', '-', *_scope(ns), '--validate=strict', '-o', 'json'], obj, obj, dry)

    def delete(self, kind, obj, timeout=360):
        """Never fall back to an unguarded delete, force deletion or remove finalizers."""
        ns, name = _identity(obj)
        uid, rv = _version(obj)
        endpoint = _path(kind, obj)
        live = self.meta(kind, ns, name)
        if not live:
            return
        if (_version(live) != (uid, rv) or _path(kind, live) != endpoint or
                (obj.get('kind') and live['kind'] != obj['kind'])):
            raise Stop(f'Delete refused for changed or replaced {ns}/{kind}/{name}. Refresh the inventory.')
        options = {'apiVersion': 'v1', 'kind': 'DeleteOptions',
                   'preconditions': {'uid': uid, 'resourceVersion': rv},
                   'propagationPolicy': 'Background'}
        try:
            self.call('delete', '--raw', endpoint, '-f', '-', data=json.dumps(options))
        except Stop as exc:
            raise Stop(f'Guarded delete failed for {ns}/{kind}/{name}. Inspect current state. {exc}') from None
        deadline = time.monotonic() + timeout
        while True:
            current = self.meta(kind, ns, name)
            if not current:
                return
            if _version(current)[0] != uid:
                raise Stop(f'{ns}/{kind}/{name} was recreated. Its replacement has not been deleted.')
            if time.monotonic() >= deadline:
                raise Stop(f'Timed out waiting for {ns}/{kind}/{name}. Check the owning controller and finalizers.')
            time.sleep(2)
