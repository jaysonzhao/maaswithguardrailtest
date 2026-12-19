# Render exact namespaced permissions for the names in the configuration panel.
def readRule($group;$resource;$names):
  {apiGroups:[$group],resources:[$resource],verbs:["get"],resourceNames:$names};
def grant($project;$rules):
  {name:"guardrail-lab-reader",namespace:$project,labels:{"app.kubernetes.io/managed-by":"guardrail-lab"}} as $meta |
  {apiVersion:"rbac.authorization.k8s.io/v1",kind:"Role",metadata:$meta,rules:$rules},
  {apiVersion:"rbac.authorization.k8s.io/v1",kind:"RoleBinding",metadata:$meta,
   subjects:[{kind:"ServiceAccount",name:"guardrail-lab",namespace:"maas-guardrails-ui"}],
   roleRef:{apiGroup:"rbac.authorization.k8s.io",kind:"Role",name:$meta.name}};
"maas.opendatahub.io" as $maas | "trustyai.opendatahub.io" as $trust |
grant("maas-guardrails-ui";[
  readRule($trust;"nemoguardrails";["lab-nemo"]),
  readRule("";"services";["lab-nemo"]),
  readRule("";"configmaps";["lab-default-pii","lab-default-injection"]),
  {apiGroups:[""],resources:["services/proxy"],resourceNames:["lab-nemo"],verbs:["get","create"]}
]),
grant("ai-tenants";[readRule($maas;"aitenants";["models-as-a-service"])]),
grant("models-as-a-service";[
  readRule($maas;"maastenantconfigs";["default-tenant"]),
  readRule($maas;"maassubscriptions";[$planA,$planB]),
  readRule("aigateway.opendatahub.io";"aiguardrails";(($ARGS.named.policyNames // []) + ["oss-checks"]|unique)),
  readRule($trust;"nemoguardrails";["oss-nemo"])
]),
grant("llm";[readRule($maas;"maasmodelrefs";["gpt-oss-20b"])] +
  (if ($ARGS.named.modelPolicyNames // [] | length)>0 then
     [readRule("aigateway.opendatahub.io";"aiguardrails";$ARGS.named.modelPolicyNames)]
   else [] end)),
grant("ng-maas-privacy";[readRule($maas;"maasmodelrefs";["guard-privacy"])]),
grant("ng-maas-ticket";[readRule($maas;"maasmodelrefs";["guard-ticket"])])
