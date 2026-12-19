---
name: repair-maas-api-keys
description: Diagnose and repair OpenShift AI 3.6 dashboard “Error loading API keys”, HTTP 503 Service Unavailable, tenant discovery, and missing or failing MaaS subscription lists. Use for the models-as-a-service default tenant on OpenShift 4.22, including gateway and HTTPRoute attachment, endpoint readiness, dashboard backend failures, RHCL authorization and PostgreSQL Secret issues. Run read-only checks first, preview one evidence-based change and verify the same user's dashboard.
---

# Restore access to MaaS API keys and subscriptions

Use a Linux or macOS terminal with Python 3.9+ and the logged-in `oc` client. Run from this directory. The included [maas-doctor.py](scripts/maas-doctor.py) uses the Python standard library. Read [the repair guide](references/repair-guide.md) for symptom mapping, manual recovery, rollback and verification.

## Establish where the failure occurs

1. Record the affected page and time. Distinguish the OpenShift AI dashboard API keys page and user subscriptions from **Settings → MaaS governance → Subscriptions** and the OpenShift console’s separate **Guardrail Lab** plugin. Preserve the existing default tenant, models, keys, subscriptions, policy bindings and external models. Do not start the stopped rails-lab model.
2. Confirm the target login. Start read-only. Run the following on the intended cluster.

   ```bash
   oc whoami --show-server
   oc whoami
   python3 scripts/maas-doctor.py check --logs
   ```

   Raw logs, tokens and API responses do not belong in chat. If a cluster is unavailable, provide the command and ask for the redacted findings, backend HTTP status and path without query strings. Never ask for a dashboard key or database URI in chat.
3. Inspect the default `AITenant` gateway, `MaaSTenantConfig.status.infraNamespace`, API Service and Deployment, EndpointSlices, Gateway listener and HTTPRoute parent, AuthPolicy, backend TLS and dashboard containers. Treat forbidden or unsupported reads as missing evidence. An Active subscription or a healthy GPT-OSS endpoint does not establish management API availability.
4. For a confirmed trusted listener, run `python3 scripts/maas-doctor.py verify --gateway-host HOST` with the exact DNS name printed by the check. Use `--ca PEM_FILE` for a trusted private ingress CA. Use `--backend` for a temporary verified loopback check of the API Service. Use `--check-db` only when the operator has permission to read the referenced Secret. Refer to the guide for users who cannot read the gateway objects.
5. Compare tenant discovery, user subscriptions and API key search. An HTML 503 may come from ingress. If management requests work but the dashboard fails for the same identity, investigate the dashboard backend, its gateway URL, session, DNS, trusted certificates and egress. A 401 or 403 calls for identity and policy checks. Empty lists can be valid.

## Repair only the confirmed cause

Use exactly one matching preview. A preview performs no cluster writes.

| Confirmed finding | Preview command |
|---|---|
| Rejected management route and exact missing permitted namespace label | `python3 scripts/maas-doctor.py repair attach-route` |
| API explicitly scaled to zero by mistake | `python3 scripts/maas-doctor.py repair resume-api` |
| Missing referenced `maas-db-config` Secret and unavailable API pods | `python3 scripts/maas-doctor.py repair restore-db` |
| Authoritative DB credential just corrected or rotated | `python3 scripts/maas-doctor.py repair restart-api --after-db-update` |

Review the proposed change, namespace and service impact with the operator. For an authorized repair, repeat that command with the printed `--apply --api-namespace PROJECT --server URL` arguments. If an operator, GitOps or secret manager owns the setting, restore it there first. The DB restore prompt is private and accepts only the original TLS connection. Existing Secrets are never overwritten. Follow the manual branches in the guide if the evidence does not fit a supported action.

Never delete or recreate tenants, subscription CRs, API keys, models or databases to fix a list error. Do not remove security policies, widen the gateway to all namespaces, disable TLS verification or restart the entire platform.

## Verify and report

Run the same check and explicit gateway verification again. Confirm the original failed request succeeds after reloading the dashboard as the affected user. Verify both API keys and subscriptions. Check the governance table separately if that was affected. Report the relevant before/after status, target, action, any remaining gaps and whether the user-facing failure is confirmed resolved. A successful rollout alone is insufficient.

Run `python3 -B scripts/test_doctor.py` for offline regression tests. It makes no network requests.
