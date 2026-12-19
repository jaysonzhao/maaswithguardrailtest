# OpenShift AI 3.6 references

Use the product documentation as the primary source. Check the installed CRDs and admission responses for the target patch release.

| Reference | Use |
|---|---|
| [Documentation index](https://docs.redhat.com/en/documentation/red_hat_openshift_ai/3.6) | Version 3.6 |
| [Getting started with MaaS guardrails](https://docs.redhat.com/en/documentation/red_hat_openshift_ai/3.6/secure-getting_started_with_maas_guardrails) | NeMo gateway mode, built-in configuration names, AIGuardrail phases and scope attachments |
| [Release notes](https://docs.redhat.com/en/documentation/red_hat_openshift_ai/3.6/whats_new-red_hat_openshift_ai_3_6_release_notes) | Guardrails support, external model risk and nonstreaming output check limitation |
| [Platform prerequisites](https://docs.redhat.com/en/documentation/red_hat_openshift_ai/3.6/configure-assembly_prerequisites_mass) | RHCL, Authorino TLS, gateway and PostgreSQL |
| [Enable MaaS](https://docs.redhat.com/en/documentation/red_hat_openshift_ai/3.6/configure-assembly_enable_mass) | DSC management state and optional dashboard features |
| [Verify MaaS](https://docs.redhat.com/en/documentation/red_hat_openshift_ai/3.6/configure-verify_maas_installation) | Controller readiness, tenant configuration and Kuadrant enforcement |
| [Set up multi-tenancy](https://docs.redhat.com/en/documentation/red_hat_openshift_ai/3.6/configure-set_up_maas_multi_tenancy) and [tenant reference](https://docs.redhat.com/en/documentation/red_hat_openshift_ai/3.6/configure-maas_multi_tenancy_reference) | Additional isolated tenants, Technology Preview status and lifecycle |
| [Tenant resolution](https://docs.redhat.com/en/documentation/red_hat_openshift_ai/3.6/configure-maas_model_ref_tenant_resolution) | Gateway ownership and explicit model tenant |
| [API reference](https://docs.redhat.com/en/documentation/red_hat_openshift_ai/3.6/configure-maas_api_reference) | Health, model discovery, subscription-bound keys, inference and revocation |
| [Red Hat GPT-OSS-20B model card](https://huggingface.co/RedHatAI/gpt-oss-20b) | ModelCar storage URI and model background |
| [External model routing](https://docs.redhat.com/en/documentation/red_hat_openshift_ai/3.6/configure-route_inference_traffic_to_external_model_providers) | ExternalModel API group and how missing or multiple gateway references affect tenants |
| [Manage subscriptions and access](https://docs.redhat.com/en/documentation/red_hat_openshift_ai/3.6/configure-managing_maas_subscriptions_dashboard) | Administrator dashboard, matching authorization policy and subscription table |
| [Manage MaaS resources using YAML](https://docs.redhat.com/en/documentation/red_hat_openshift_ai/3.6/configure-manage_maas_resources_using_yaml) | Subscription owners, quotas, tenant namespaces and model references |

## Implementation notes

The 3.6 release notes document 401 and 403 responses for external models when guardrails are attached to any MaaS scope in their tenant. The default workflow therefore previews two plans using empty subject groups, and runs actual tests on a separate tenant. This arrangement is specific to the observed installation. Dashboard visibility must be checked on the running cluster.

The preflight treats missing `ExternalModel.spec.gatewayRefs` as default routing. It inspects every gateway on shared objects and cross-checks `MaaSModelRef.status.resolvedTenantRef` and `spec.tenantRef` against tenant plan and policy references. A legacy API list by itself can be empty even with two active resources in `inference.opendatahub.io`.

The deployment uses the cluster-provided inference runtime and sets the context cap to 8,192 tokens. Verify your installation's runtime and device compatibility. The model card and the field manual are not certification of every possible GPU or patch combination.

Use these companion references for practical details. The field manual describes observations from specific installations, so reproduce symptoms before applying workarounds.

- [MaaS model deployment](https://rh-aiservices-bu.github.io/CAI-Field-Manual-MaaS/maas/model-deployment/maas-models/) covers model-level token windows and service account ownership. This kit places limits on each model reference and uses a numeric duration.
- [Tenant Gateway example](https://rh-aiservices-bu.github.io/CAI-Field-Manual-MaaS/maas/reference/multi-tenancy/) covers the hostname, TLS and namespace selector.
- [Guardrail field notes](https://rh-aiservices-bu.github.io/CAI-Field-Manual-MaaS/maas/guardrails/) describe classifier response evidence, output redaction and rollout timing issues.
- [Open Data Hub model setup](https://opendatahub-io.github.io/models-as-a-service/dev/configuration-and-management/model-setup/) illustrates the v1alpha2 API variant. The skill checks served versions before using it.
