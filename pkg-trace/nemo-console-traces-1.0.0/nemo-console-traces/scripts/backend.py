"""Construct OpenShift tracing resources. No I/O, discovery, credentials or mutations."""
import re
import uuid

_TEMPO = "tempo.grafana.com/v1alpha1"
_RBAC = "rbac.authorization.k8s.io"
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


def _check(condition, message):
    if not condition:
        raise ValueError(message)


def _label(value):
    _check(isinstance(value, str) and _LABEL.fullmatch(value), "Expected a DNS label.")


def _tenant(value):
    _label(value)
    _check(value not in ("tempostacks", "tempomonolithics"),
           "Choose a dedicated tenant name distinct from Tempo API resources.")


def _authentication(ns, name, tenant, tenant_id):
    _label(ns)
    _label(name)
    _label("tempo-" + name + "-gateway")
    _tenant(tenant)
    _check(not ns.startswith(("openshift-", "kube-")) and ns not in ("openshift", "kube"),
           "Use a dedicated non-system project for new trace storage.")
    # Red Hat accepts a unique identifier. Require a stable UUID for new installations.
    try:
        parsed = uuid.UUID(tenant_id) if isinstance(tenant_id, str) else None
    except ValueError:
        parsed = None
    _check(parsed and parsed.int and str(parsed) == tenant_id.lower(),
           "Provide a canonical, nonzero tenant UUID. Preserve it on later runs.")
    return {"mode": "openshift",
            "authentication": [{"tenantName": tenant, "tenantId": tenant_id}]}


def plugin():
    """One cluster-scoped UIPlugin managed by Cluster Observability Operator."""
    return {"apiVersion": "observability.openshift.io/v1alpha1", "kind": "UIPlugin",
            "metadata": {"name": "distributed-tracing"}, "spec": {"type": "DistributedTracing"}}


def monolithic(ns, name, tenant, tenant_id):
    """Lab only. TempoMonolithic is Technology Preview in distributed tracing 3.11."""
    tenancy = _authentication(ns, name, tenant, tenant_id)
    return {"apiVersion": _TEMPO, "kind": "TempoMonolithic",
            "metadata": {"namespace": ns, "name": name},
            "spec": {"storage": {"traces": {"backend": "pv", "size": "10Gi"}},
                     "ingestion": {"otlp": {"grpc": {"enabled": True}}},
                     "multitenancy": dict(tenancy, enabled=True)}}


def stack(ns, name, tenant, tenant_id, secret):
    """Use a pre-existing S3 credentials Secret in the TempoStack namespace."""
    tenancy = _authentication(ns, name, tenant, tenant_id)
    _check(isinstance(secret, str) and len(secret) <= 253 and
           all(_LABEL.fullmatch(p) for p in secret.split(".")), "Expected a valid S3 Secret name.")
    return {"apiVersion": _TEMPO, "kind": "TempoStack",
            "metadata": {"namespace": ns, "name": name},
            "spec": {"storage": {"secret": {"name": secret, "type": "s3"}},
                     "storageSize": "10Gi", "tenants": tenancy,
                     "template": {"gateway": {"enabled": True}}}}


def _obj(value):
    _check(isinstance(value, dict), "Expected a Kubernetes object.")
    return value


def _items(value):
    _check(isinstance(value, list), "Expected a Kubernetes list.")
    return [_obj(i) for i in value]


def gateway(instance, services, tenant):
    """Return the authenticated OTLP gRPC gateway's Service DNS name and Service port.

    Only use the gateway for this instance. A monolithic Service can map 4317 to
    the gateway container's grpc-public port. Do not use the container port or
    a distributor or direct ingestion Service in place of the gateway.
    """
    _tenant(tenant)
    kind = _obj(instance).get("kind")
    _check(instance.get("apiVersion", _TEMPO) == _TEMPO and kind in ("TempoStack", "TempoMonolithic"),
           "Select an OpenShift TempoStack or TempoMonolithic.")
    meta, spec = _obj(instance.get("metadata")), _obj(instance.get("spec"))
    ns, name = meta.get("namespace"), meta.get("name")
    _label(ns)
    _label(name)
    _check(not meta.get("deletionTimestamp"), "Selected Tempo instance is deleting.")
    if kind == "TempoStack":
        tenancy = _obj(spec.get("tenants"))
        enabled = _obj(_obj(spec.get("template", {})).get("gateway", {})).get("enabled")
    else:
        tenancy = _obj(spec.get("multitenancy"))
        enabled = tenancy.get("enabled")
    _check(tenancy.get("mode") == "openshift" and enabled is True,
           "The selected Tempo instance requires an enabled OpenShift tenant gateway.")
    tenants = _items(tenancy.get("authentication", []))
    hits = [t for t in tenants if t.get("tenantName") == tenant]
    _check(len(hits) == 1 and isinstance(hits[0].get("tenantId"), str)
           and hits[0]["tenantId"].strip()
           and sum(t.get("tenantId") == hits[0]["tenantId"] for t in tenants) == 1,
           "Verify the configured tenant name and its unique Tempo tenant ID.")

    svc_name = "tempo-" + name + "-gateway"
    _label(svc_name)
    if isinstance(services, dict):
        services = services.get("items")
    matches = [s for s in _items(services) if _obj(s.get("metadata")).get("namespace") == ns
               and s["metadata"].get("name") == svc_name]
    _check(len(matches) == 1, "Expected one matching Tempo gateway Service. Wait for the operator.")
    svc = matches[0]
    sm, ss = svc["metadata"], _obj(svc.get("spec"))
    _check(svc.get("kind", "Service") == "Service" and not sm.get("deletionTimestamp")
           and ss.get("type") != "ExternalName" and not ss.get("externalName"),
           "Refusing an invalid or external gateway Service.")
    refs = _items(sm.get("ownerReferences", []))
    if meta.get("uid") or refs:
        owners = [r for r in refs if r.get("kind", kind) == kind and r.get("name", name) == name
                  and r.get("apiVersion", _TEMPO) == _TEMPO and r.get("controller") is not False
                  and (not meta.get("uid") or r.get("uid") == meta["uid"])]
        _check(len(owners) == 1, "Gateway Service ownership does not match the selected Tempo instance.")
    ports = [p for p in _items(ss.get("ports", []))
             if p.get("protocol", "TCP") == "TCP" and p.get("port") in (8090, 4317)
             and p.get("name") in (None, "grpc-public", "otlp-grpc", "grpc", "grpc-otlp")]
    _check(len(ports) == 1, "Expected one OTLP gRPC gateway Service port. Check 8090 or 4317.")
    return f"{svc_name}.{ns}.svc:{ports[0]['port']}"


def rbac(ns, sa, tenant, reader=None):
    """Tenant permissions apply across the cluster. Never bind all viewers by default."""
    _label(ns)
    _label(sa)
    _tenant(tenant)
    pairs = [("writer", "create", {"kind": "ServiceAccount", "name": sa, "namespace": ns})]
    if reader is not None:
        _check(isinstance(reader, str) and re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9@._:+-]{0,252}", reader)
               and not reader.lower().startswith("system:"), "Provide one explicit human OpenShift username.")
        pairs.append(("reader", "get", {"kind": "User", "apiGroup": _RBAC, "name": reader}))
    out = []
    for suffix, verb, subject in pairs:
        name = sa + "-" + suffix
        out.append({"apiVersion": _RBAC + "/v1", "kind": "ClusterRole", "metadata": {"name": name},
                    "rules": [{"apiGroups": ["tempo.grafana.com"], "resources": [tenant],
                               "resourceNames": ["traces"], "verbs": [verb]}]})
        out.append({"apiVersion": _RBAC + "/v1", "kind": "ClusterRoleBinding", "metadata": {"name": name},
                    "roleRef": {"apiGroup": _RBAC, "kind": "ClusterRole", "name": name},
                    "subjects": [subject]})
    return out
