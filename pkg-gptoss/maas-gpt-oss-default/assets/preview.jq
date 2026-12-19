# This file generates only group, subscription and authorization resources.
# The tenant UID prevents reusing groups from a previous tenant instance.
def meta($name):
  {name:$name,labels:{"app.kubernetes.io/managed-by":"oss-dashboard-preview",
      "demo.openshift.ai/tenant-uid":$uid,"demo.openshift.ai/mode":"preview"},
   annotations:{"openshift.io/description":"Dashboard preview only. No guardrails here. Empty demo group. No inference test."}};
def namespaced($name): meta($name)+{namespace:"models-as-a-service"};
def model: {namespace:$ns,name:$ref};
def group($name):
  {apiVersion:"user.openshift.io/v1",kind:"Group",metadata:meta($name),users:[]};
def sub($name;$group;$priority;$tokens):
  {apiVersion:"maas.opendatahub.io/v1alpha1",kind:"MaaSSubscription",
   metadata:namespaced($name),
   spec:{owner:{groups:[{kind:"Group",name:$group}]},priority:$priority,
         modelRefs:[model+{tokenRateLimits:[{limit:$tokens,window:"1m"}]}]}};
("oss-preview-pii-"+$uid) as $a |
("oss-preview-protected-"+$uid) as $b |
[
  group($a), group($b),
  {apiVersion:"maas.opendatahub.io/v1alpha1",kind:"MaaSAuthPolicy",
   metadata:namespaced("preview-oss-access"),
   spec:{subjects:{groups:[{name:$a},{name:$b}]},modelRefs:[model]}},
  sub("preview-oss-pii-only";$a;10;20000),
  sub("preview-oss-protected";$b;20;30000)
]
