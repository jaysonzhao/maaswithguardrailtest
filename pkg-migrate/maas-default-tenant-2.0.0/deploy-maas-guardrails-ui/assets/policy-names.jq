# Run with jq -s on either tenant resources or the selected MaaSModelRef.
[.[] | (.spec.guardrails[]?, (.spec.modelRefs[]?
         | select(.namespace=="llm" and .name=="gpt-oss-20b") | .guardrails[]?))
     | .ref.name | strings | select(length<=253 and test("^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$"))] | unique
