# MaaS Usage recovery toolkit 1.0.0

Use the OpenShift CLI and Python 3.9+ on Linux or macOS. No Python packages are required.
From this directory start with the read-only command below.

    python3 scripts/maas-usage.py check

Follow [the recovery guide](references/recovery.md) for each finding. It covers both OpenShift AI 3.6 dashboards, operator reconciliation, permissions, storage, migration, tenant settings, verification and recovery. The checker never needs a MaaS API key. Keep reports private until redacted.

The three patch actions use server dry runs by default. They only write with an explicit action, --apply and --server matching the current context. The optional new-storage-secret.py helper creates a new static S3 Secret for a dedicated bucket after private terminal prompts. It never overwrites an existing Secret.

Run the offline tests locally without logging in.

    python3 -B -m unittest discover -s scripts -p 'test_*.py'
