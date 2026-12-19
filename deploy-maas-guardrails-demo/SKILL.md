---
name: deploy-maas-guardrails-demo
description: Check or enable Models-as-a-Service on Red Hat OpenShift AI 3.6, publish GPT-OSS-20B with KServe, configure NeMo tenant PII masking and subscription-specific prompt-injection checks, and run a two-key CLI demonstration. Use for MaaS readiness, guardrail policy comparisons, and troubleshooting this demo.
---

# GPT-OSS-20B with MaaS and NeMo Guardrails

Use the files in this directory together. Run the commands from the directory containing this file on a Linux bastion or OpenShift web terminal. Use Bash 4.4+, oc, jq 1.6+, curl 7.55+ and standard Linux utilities. Use the target cluster's administrator context to provision resources. The test client uses short-lived service account tokens.

## Decide the scope

- For a check, run only `bash scripts/maas.sh check`. Report the actual conditions and the health response. An existing AI Gateway alone does not establish MaaS readiness.
- For deployment, inspect the context, GPU and disk capacity first. Read [Platform preparation](references/platform.md) for RHCL, TLS, monitoring, PostgreSQL and fresh enablement. Do not install operators, change shared infrastructure, or modify a live tenant for a request limited to guidance or downloads.
- Default to the dedicated `rails-lab` tenant. Creating an additional tenant is **Technology Preview** in 3.6 and can provision another load balancer. The tenant uses OpenShift TokenReview. Never attach these checks to a tenant serving external models. The 3.6 release notes document authentication failures in that combination.
- Use a real NVIDIA GPU. Allow one GPU of at least 24 GB for this lab, preferably 48 GB, 2–4 CPU cores and 16–32 GiB host RAM for the model pod, plus capacity for the platform and NeMo. Confirm memory and available capacity for the actual runtime. A GPU resource count alone cannot establish that the device has free memory. Check worker filesystem space for the model, runtime and NeMo image pulls.
- Use the built-in PII check on **Input and Output** by default. All examples use nonstreaming requests. If API translation or output redaction conflicts with the runtime, use `export PII_MODE=input` only when input masking alone is acceptable and disclose the change. This does not mask model-generated personal data. Do not disable translation or existing guardrails to make a demo pass.

## Run the demo

```bash
oc whoami
oc whoami --show-server
export TENANT=rails-lab
export MODEL_NS=oss-rails-lab
export PII_MODE=both
# For a private ingress CA, set CA_BUNDLE to the trusted PEM file.
bash scripts/maas.sh check
```

If MaaS is absent, meet the [platform prerequisites](references/platform.md), then run `bash scripts/maas.sh enable` and repeat the check. If an enabled installation is degraded, diagnose it before adding a workload. The enable command preserves a healthy MaaS installation. Do not reapply an exported DSC or patch its status.

```bash
bash scripts/maas.sh render > /tmp/oss-guardrails-preview.yaml
bash scripts/maas.sh deploy
bash scripts/maas.sh status
bash scripts/demo.sh all
```

The preview is for reading. It uses example hostnames, includes candidate infrastructure objects, and omits dynamic operations. Never apply the preview directly. Keep the same exported settings for every command. The [resource guide](references/operations.md) explains the YAML, checks, overrides and troubleshooting.

## Understand what changes

1. Check `ModelsAsAServiceReady`, `AIGatewayReady`, `KserveReady`, `TrustyAIReady`, the APIs, Kuadrant, default tenant, database secret, gateway, API rollout and HTTPS health. Review the policy table. An empty policy table before publication does not prove enforcement.
2. Provision a separate Gateway, a passthrough Route when needed and an `AITenant` in `ai-tenants`. Resolve the tenant namespace and HTTPS listener from the cluster. Label the infrastructure and model namespaces so their HTTPRoutes can attach. Never use the default tenant's endpoint for the second tenant.
3. Deploy a single-replica `LLMInferenceService/gpt-oss-20b` using Red Hat's OCI ModelCar and the installed llm-d CUDA runtime. Publish a same-namespace `MaaSModelRef` with an explicit tenant reference.
4. Deploy `NemoGuardrails/oss-nemo` in gateway mode with no external NeMo Route. Load the two built-in configurations, then wait for `AIGuardrail/oss-checks` to be accepted. Attach only the `pii` check to the AITenant. Tenant bindings affect every model in the tenant.
5. Create two service accounts, one narrowly scoped authorization policy and two subscriptions. The `oss-protected` model reference additionally selects `prompt-injection` for input. Wait for the model, policy enforcement, and payload processor rollout. Review any conflicts instead of forcing server-side apply.
6. Run the CLI against the same discovered model ID for both subscriptions. Issue a separate one-hour key per service account, use each explicitly bound key and revoke each key ID on exit. Keep bearer values out of logs. Do not enable shell tracing.

| Test | oss-pii-only | oss-protected |
|---|---|---|
| Ordinary request | HTTP 200 completion | HTTP 200 completion |
| Synthetic email | Mask marker, original absent | Mask marker, original absent |
| Same synthetic injection request | HTTP 200 model response | HTTP 403 with prompt-injection evidence |

Also test missing and invalid authentication. Both requests must be denied. Expect **8 passes and 0 failures**, then both revocations. A model refusal on the PII-only path still demonstrates that the request reached inference. Never claim a bypass or disclosure solely from HTTP 200. A plain 403, timeout, quota error, or failed authorization is insufficient to prove classifier enforcement.

For a live walkthrough, run `bash scripts/demo.sh safe`, `bash scripts/demo.sh pii`, `bash scripts/demo.sh injection` and `bash scripts/demo.sh auth` separately. Each invocation mints and revokes a new pair of keys. Set `SHOW_OUTPUT=0` to suppress completion excerpts. Use only synthetic data. The echo test checks observed masking, not independent proof of where the rewrite took place.

## Reuse and cleanup

If the cluster is dedicated to this demo, a fresh default tenant avoids a second gateway. Before deployment, set `TENANT=models-as-a-service` and `USE_EXISTING_TENANT=models-as-a-service` as exported variables. Keep the model namespace dedicated. This changes protection for the whole selected tenant. The script refuses conflicting policy bindings, other published models and external model conflicts. An existing custom tenant must have a compatible gateway selector and accessible TLS endpoint.

For authorized removal of this demo's workloads, run the following with the same variables.

```bash
REMOVE_DEMO="$TENANT" bash scripts/maas.sh cleanup
```

Remove the demo subscriptions, authorization, model, service accounts, exact PII binding, guardrail policy and NeMo provider. Preserve the tenant, namespaces, gateway, Route, namespace labels, PostgreSQL and platform settings. The retained gateway may still incur charges. Follow [retirement and recovery](references/operations.md) before retiring dedicated infrastructure. Report any incomplete cleanup, residual costs or keys needing manual revocation.

## Sources

Use [version-specific sources](references/sources.md) to resolve API or behavior differences. Check the live CRDs with `oc explain` and use strict server dry-runs. Distinguish validation of files and simulated responses from successful live inference.
