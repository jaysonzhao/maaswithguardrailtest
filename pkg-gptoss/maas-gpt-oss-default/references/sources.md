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
| [External model routing](https://docs.redhat.com/en/documentation/red_hat_openshift_ai/3.6/configure-route_inference_traffic_to_external_model_providers) | ExternalModel API group and how missing or multiple gateway references affect tenants |
| [Manage subscriptions and access](https://docs.redhat.com/en/documentation/red_hat_openshift_ai/3.6/configure-managing_maas_subscriptions_dashboard) | Administrator dashboard, matching authorization policy and subscription table |
| [Manage MaaS resources using YAML](https://docs.redhat.com/en/documentation/red_hat_openshift_ai/3.6/configure-manage_maas_resources_using_yaml) | Subscription owners, quotas, tenant namespaces and model references |
| [KServe LLMInferenceService condition reasons](https://kserve.github.io/website/docs/0.20/model-serving/generative-inference/llmisvc/llmisvc-status) | The `Stopped` condition reason and the serving stop annotation |
| [KServe lifecycle and rollout](https://kserve.github.io/website/docs/0.20/model-serving/generative-inference/llmisvc/canary-rollout) | Stop and resume behavior |
| [Red Hat distributed inference lifecycle](https://docs.redhat.com/en/documentation/red_hat_openshift_ai_self-managed/3.5/html/deploy_models_using_distributed_inference_with_llm-d/controlled-deployment_distributed-inference) | Red Hat documents the stop annotation for controlled deployments in 3.5. Confirm the installed 3.6 controller reconciles it. |

## Interpretation

The external-model conflict applies to every MaaS scope in the same tenant, including a subscription-specific binding. The API group `inference.opendatahub.io` can contain active models while the legacy `maas.opendatahub.io` group reports none. An omitted external Gateway selects the default route. A model reference with no explicit tenant can still resolve to the default tenant through its HTTPRoute. The preflight inspects both API groups, all gateway entries, model references and policy dependencies.

The stop mechanism is documented by KServe. Server acceptance of an annotation alone is insufficient. Verify the actual KServe condition, GPU pod drain and default-tenant model readiness. No automatic scale-to-zero or deletion fallback is used.
