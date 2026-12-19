"""Offline resource and gateway tests for the OpenShift tracing backend."""
import copy
import unittest

import backend as b

NS = "guardrail-observe"
TENANT = "nemo-guardrails-demo"
UUID = "feee4861-0124-4dea-9f41-b7a7e0977fb3"
NAME = "rails"
ARGS = (NS, NAME, TENANT, UUID)
SA = "rails-export"


def service(cr, port, port_name):
    return {"kind": "Service", "apiVersion": "v1", "metadata": {
        "name": "tempo-rails-gateway", "namespace": NS,
        "ownerReferences": [dict(apiVersion=cr["apiVersion"], name=NAME,
                                 uid=cr["metadata"]["uid"], kind=cr["kind"], controller=True)]},
        "spec": {"ports": [{"name": "public", "port": 8080},
                           {"name": port_name, "port": port, "targetPort": "grpc-public"}]}}


class TestBackend(unittest.TestCase):
    def setUp(self):
        self.mono = b.monolithic(*ARGS)
        self.stack = b.stack(*ARGS, "s3.tempo")
        self.mono["metadata"]["uid"] = "first-uid"
        self.stack["metadata"]["uid"] = "second-uid"
        self.svc = service(self.mono, 4317, "otlp-grpc")

    def test_plugin(self):
        self.assertEqual(b.plugin(), {"apiVersion": "observability.openshift.io/v1alpha1",
                                      "kind": "UIPlugin", "metadata": {"name": "distributed-tracing"},
                                      "spec": {"type": "DistributedTracing"}})

    def test_monolithic(self):
        s = self.mono["spec"]
        self.assertEqual(s["storage"]["traces"], {"backend": "pv", "size": "10Gi"})
        self.assertTrue(s["ingestion"]["otlp"]["grpc"]["enabled"])
        self.assertEqual(s["multitenancy"], {"mode": "openshift", "enabled": True,
                                             "authentication": [{"tenantName": TENANT, "tenantId": UUID}]})
        self.assertNotIn("jaegerui", s)

    def test_stack(self):
        s = self.stack["spec"]
        self.assertEqual(s["storage"], {"secret": {"name": "s3.tempo", "type": "s3"}})
        self.assertEqual(s["tenants"]["mode"], "openshift")
        self.assertEqual(s["template"], {"gateway": {"enabled": True}})

    def test_gateway(self):
        alt = copy.deepcopy(self.svc)
        alt["metadata"]["namespace"] = "other"
        self.assertEqual(b.gateway(self.mono, [alt, self.svc], TENANT), "tempo-rails-gateway.guardrail-observe.svc:4317")
        svc = service(self.stack, 8090, "grpc-public")
        self.assertEqual(b.gateway(self.stack, {"items": [svc]}, TENANT), "tempo-rails-gateway.guardrail-observe.svc:8090")
        # Do not infer the Service port from the resource kind.
        svc = service(self.mono, 8090, "grpc-public")
        self.assertTrue(b.gateway(self.mono, [svc], TENANT).endswith(":8090"))

    def test_tenant_mismatch(self):
        for tenant in ("other", "system:authenticated", "*", "../", None):
            with self.assertRaises(ValueError):
                b.gateway(self.mono, [self.svc], tenant)
        self.mono["spec"]["multitenancy"]["authentication"].append({"tenantName": "other", "tenantId": UUID})
        with self.assertRaises(ValueError):
            b.gateway(self.mono, [self.svc], TENANT)

    def test_gateway_required(self):
        for patch in ({"enabled": False}, {"mode": "static"}, {"authentication": []}):
            inst = copy.deepcopy(self.mono)
            inst["spec"]["multitenancy"].update(patch)
            with self.assertRaises(ValueError):
                b.gateway(inst, [self.svc], TENANT)
        self.stack["spec"]["template"]["gateway"]["enabled"] = False
        with self.assertRaises(ValueError):
            b.gateway(self.stack, [service(self.stack, 8090, "grpc-public")], TENANT)

    def test_no_unsafe_destinations(self):
        for patch in ({"type": "ExternalName", "externalName": "other.example"},
                      {"ports": [{"port": 4317, "protocol": "UDP"}]},
                      {"ports": [{"port": 4317, "name": "http"}]},
                      {"ports": [{"port": 3200}]}, {"ports": [{"port": 4317}, {"port": 8090}]}):
            svc = copy.deepcopy(self.svc)
            svc["spec"].update(patch)
            with self.assertRaises(ValueError):
                b.gateway(self.mono, [svc], TENANT)
        for patch in ({"ownerReferences": []}, {"ownerReferences": [{"uid": "stale"}]},
                      {"deletionTimestamp": "2026-12-01"}, {"namespace": "other"},
                      {"name": "tempo-rails-distributor"}):
            svc = copy.deepcopy(self.svc)
            svc["metadata"].update(patch)
            with self.assertRaises(ValueError):
                b.gateway(self.mono, [svc], TENANT)

    def test_rbac(self):
        role, binding = b.rbac(NS, SA, TENANT)
        self.assertEqual(role["rules"], [{"apiGroups": ["tempo.grafana.com"], "resources": [TENANT],
                                          "resourceNames": ["traces"], "verbs": ["create"]}])
        self.assertEqual(binding["subjects"], [{"kind": "ServiceAccount", "name": SA, "namespace": NS}])
        self.assertEqual(binding["roleRef"]["name"], SA + "-writer")
        a, c, rd, rb = b.rbac(NS, SA, TENANT, "reader@example.org")
        self.assertEqual((role, binding), (a, c))
        self.assertEqual(rd["rules"][0]["verbs"], ["get"])
        self.assertEqual(rb["roleRef"]["name"], SA + "-reader")
        self.assertEqual(rb["subjects"], [{"kind": "User", "apiGroup": "rbac.authorization.k8s.io",
                                           "name": "reader@example.org"}])
        for item in (role, binding, rd, rb):
            self.assertNotIn("namespace", item["metadata"])

    def test_reject_broad_role(self):
        for tenant in ("*", "prod/all", "tempostacks", "", "bad.header", 0):
            with self.assertRaises(ValueError):
                b.rbac(NS, SA, tenant)
        for reader in ("system:authenticated", "system:anonymous", "*", "", "admin\n", ["dev"]):
            with self.assertRaises(ValueError):
                b.rbac(NS, SA, TENANT, reader)

    def test_invalid_identity(self):
        for arg in (("openshift-monitoring", NAME, TENANT, UUID),
                    (NS, "bad name", TENANT, UUID), (NS, NAME, TENANT, "0000"),
                    (NS, NAME, TENANT, "00000000-0000-0000-0000-000000000000")):
            with self.assertRaises(ValueError):
                b.monolithic(*arg)
        for bad in ("a..b", "", "a/b", None):
            with self.assertRaises(ValueError):
                b.stack(*ARGS, bad)


if __name__ == "__main__":
    unittest.main()
