#!/usr/bin/env bash
# Public Actions logs must never contain state, plan values or a binary plan.
set -euo pipefail
cd "$(dirname "$0")/.."
mode=${1:-plan}
[[ $mode == plan || $mode == apply ]] || exit 2
[[ $(terraform workspace show) == tvm-ci-prod ]] || exit 1
revision=${GITHUB_SHA:-$(git rev-parse HEAD)}
umask 077
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
plan="$work/plan"
make_plan() {
	terraform plan -input=false -lock-timeout=60s -var-file=vars/tvm-ci-prod.auto.tfvars \
		-out="$plan" >"$work/log" 2>&1 ||
		{
			echo "Plan failed. Inspect the plan privately in the production workspace." >&2
			exit 1
		}
	terraform show -json "$plan" >"$work/changes.json"
}

make_plan
scope=${WORKER_AMIS_ONLY:-false}
if [[ $scope == true ]]; then
	echo "Worker AMIs only. Deferring IAM, security group, sizes and legacy ARM."
	# Read the unpinned ARM image from the refreshed plan. Never substitute
	# the latest stock image for this held group.
	legacy=$(jq -er '
		[.resource_changes[] | select(.address ==
			"module.Jenkins-Autoscalers[\"Prod-Autoscaler-Jenkins-ARM\"].aws_launch_template.autoscaler")
			| .change.before.image_id] | select(length == 1) | .[0]' "$work/changes.json")
	[[ $legacy =~ ^ami-[0-9a-f]{17}$ ]]

	# Only the disposable copy gets overrides. Keep Terraform's full dependency
	# graph so fleet_guard is saved with the six new template versions.
	# Preserve file modes under umask 077. They affect the tvm_bot ZIP hash.
	cp -Rp . "$work/terraform"
	cd "$work/terraform"
	cat >worker_override.tf <<'EOF'
resource "aws_iam_role" "autoscalers" {
  lifecycle { ignore_changes = [description] }
}
resource "aws_iam_role" "stage" {
  lifecycle { ignore_changes = [assume_role_policy] }
}
resource "aws_iam_role_policy" "autoscalers" {
  lifecycle { ignore_changes = [policy] }
}
resource "aws_iam_role_policy" "stage" {
  lifecycle { ignore_changes = [policy] }
}
resource "aws_security_group" "stage" {
  lifecycle { ignore_changes = [ingress, egress, revoke_rules_on_delete, timeouts] }
}
EOF
	cat >modules/autoscaler/worker_override.tf <<EOF
resource "aws_launch_template" "autoscaler" {
  image_id = coalesce(var.ami_id, "$legacy")
  lifecycle { ignore_changes = [description] }
}
resource "aws_autoscaling_group" "agents" {
  lifecycle { ignore_changes = [protect_from_scale_in, suspended_processes, max_size] }
}
EOF
	make_plan
elif [[ $scope != false ]]; then
	exit 2
fi

# Report changed fields only. A replacement also contains a delete operation.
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
     else empty end)' "$work/changes.json"

if [[ $scope == true ]]; then
	jq -e -f scripts/worker_amis.jq "$work/changes.json" >"$work/splits.json"
	python3 -IB scripts/worker_pins.py verify "$work/splits.json" >"$work/verified.json"
fi
echo "Plan checks passed"

# Ignore timestamps and autoscaler drift outside Terraform's managed changes.
review=$(
	{
		echo "apply $scope $revision"
		jq -cS '[.resource_changes[] | select(.mode=="managed" and .change.actions!=["no-op"])] |
            sort_by(.address)' "$work/changes.json"
		jq -cS '.output_changes' "$work/changes.json"
		if [[ $scope == true ]]; then
			# Bind both sides of an interrupted update and all unchanged
			# worker identities to this approval, excluding capacity.
			cat "$work/verified.json"
			jq -cS '[.resource_changes[] |
                select(.address | startswith("module.Jenkins-Autoscalers[")) |
                select(.address | endswith(".aws_launch_template.autoscaler")) |
                {address, original:(.change.before | {id, image_id, latest_version})}
            ] | sort_by(.address)' "$work/changes.json"
		fi
	} | sha256sum
)
echo "Plan review ID ${review%% *}"
if [[ $mode == plan && $scope == true && -n ${GITHUB_STEP_SUMMARY:-} ]]; then
	{
		echo '### Worker AMI rollout'
		printf 'Review ID **%s**\n\n' "${review%% *}"
		echo 'After review, run **apply** on this revision with **Update only worker AMIs and ASG template versions** selected.'
		echo 'Jenkins loads the new worker settings automatically. Keep the controller running.'
		printf '\n[One-time setup and recovery](https://github.com/tlc-pack/ci/blob/%s/terraform/README.md#enable-live-worker-updates-once)\n' "$revision"
	} >>"$GITHUB_STEP_SUMMARY"
fi
if [[ $mode == apply ]]; then
	[[ ${REVIEW_ID:-} == "${review%% *}" ]] ||
		{
			echo "Plan changed or review ID missing. Review a new plan." >&2
			exit 1
		}
	if [[ $scope == true ]]; then
		python3 -IB scripts/worker_pins.py check "$work/changes.json" "$work/verified.json" || {
			echo "Check the Jenkins worker reload hook and S3 access. Terraform was not applied." >&2
			exit 1
		}
	fi
	terraform apply -input=false -lock-timeout=60s "$plan" >"$work/log" 2>&1 ||
		{
			echo "Apply failed. Review state and plan again before retrying." >&2
			exit 1
		}
	echo "Applied the production plan."
	if [[ $scope == true ]]; then
		python3 -IB scripts/worker_pins.py load "$work/changes.json" "$work/verified.json" || {
			echo "AWS applied. Jenkins reload unconfirmed. Review a fresh worker-only plan for recovery." >&2
			exit 1
		}
	fi
fi
