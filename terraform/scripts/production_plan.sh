#!/usr/bin/env bash
# Public Actions logs must never contain state, plan values or a binary plan.
set -euo pipefail
cd "$(dirname "$0")/.."
mode=${1:-plan}
[[ $mode == plan || $mode == apply ]] || exit 2
[[ $(terraform workspace show) == tvm-ci-prod ]] || exit 1
umask 077
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
plan="$work/plan"
terraform plan -input=false -lock-timeout=60s -var-file=vars/tvm-ci-prod.auto.tfvars \
	-out="$plan" >"$work/log" 2>&1 ||
	{
		echo "Plan failed. Inspect the plan privately in the production workspace." >&2
		exit 1
	}

# Report changed fields only. A replacement also contains a delete operation.
terraform show -json "$plan" >"$work/changes.json"
jq -e -r '
    [.resource_changes[] | select(.mode=="managed" and .change.actions!=["no-op"])] as $changes |
    ($changes[] | .change as $c |
        [($c.before // {}), ($c.after // {}), ($c.after_unknown // {})] as $values |
        # Terraform includes empty collections for fully known nested blocks.
        ([$values[] | keys[]] | unique | map(. as $k |
            if any($values[2][$k] | ..; . == true) then $k + " (unknown)"
            elif $values[0][$k] != $values[1][$k] then $k
            else empty end)) as $fields |
        [.address, ($c.actions | join("/")), ($fields | join(","))] | @tsv),
    (.output_changes // {} | to_entries[] | select(.value.actions!=["no-op"]) | "Output: " + .key),
    "Managed resources changing: \($changes|length)",
    (if any($changes[]; .change.actions | index("delete")) then
        error("Deletion or replacement requires separate review")
     elif any($changes[]; .change.actions == ["create"] and
         (.address | test("^aws_(iam_role|iam_role_policy|iam_instance_profile|security_group)\\.(prepare|stage|docs|broker)$")))
     then error("Missing fleet state. Preview and import the recovered bindings first.")
     else "Plan checks passed" end)' "$work/changes.json"

# Ignore timestamps and autoscaler drift outside Terraform's managed changes.
review=$(
	{
		echo "apply ${GITHUB_SHA:-$(git rev-parse HEAD)}"
		jq -cS '[.resource_changes[] | select(.mode=="managed" and .change.actions!=["no-op"])] |
            sort_by(.address)' "$work/changes.json"
		jq -cS '.output_changes' "$work/changes.json"
	} | sha256sum
)
echo "Plan review ID ${review%% *}"
if [[ $mode == apply ]]; then
	[[ ${REVIEW_ID:-} == "${review%% *}" ]] ||
		{
			echo "Plan changed or review ID missing. Review a new plan." >&2
			exit 1
		}
	terraform apply -input=false -lock-timeout=60s "$plan" >"$work/log" 2>&1 ||
		{
			echo "Apply failed. Review state and plan again before retrying." >&2
			exit 1
		}
	echo "Applied the production plan."
fi
