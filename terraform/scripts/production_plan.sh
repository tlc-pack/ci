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

# Refuse legacy invocations instead of silently widening them to a full apply.
[[ -z ${WORKER_AMIS_ONLY+x} ]] || {
	echo "Use PLAN_SCOPE=worker-amis or full" >&2
	exit 2
}
scope=${PLAN_SCOPE-full}
case "$scope" in
full | worker-amis | fleet-baseline) ;;
*) exit 2 ;;
esac
make_plan
if [[ $scope != full ]]; then
	ignore=description
	if [[ $scope == fleet-baseline ]]; then
		echo "Fleet baseline only. Save fleet outputs for the initial Jenkins installation. No managed resource changes."
		ignore="description, image_id"
	else
		echo "Worker AMIs only. Deferring IAM, security group, sizes and legacy ARM."
	fi
	# Read the unpinned ARM image from the refreshed plan. Never substitute
	# the latest stock image for this held group.
	legacy=$(jq -er '
		[.resource_changes[] | select(.address ==
			"module.Jenkins-Autoscalers[\"Prod-Autoscaler-Jenkins-ARM\"].aws_launch_template.autoscaler")
			| .change.before.image_id] | select(length == 1) | .[0]' "$work/changes.json")
	[[ $legacy =~ ^ami-[0-9a-f]{17}$ ]]

	# Only the disposable copy gets overrides. Keep Terraform's full dependency
	# graph so the applied source hashes stay in sync.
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
  lifecycle { ignore_changes = [$ignore] }
}
resource "aws_autoscaling_group" "agents" {
  lifecycle { ignore_changes = [protect_from_scale_in, suspended_processes, max_size] }
}
EOF
	make_plan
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

if [[ $scope == fleet-baseline ]]; then
	# A recovered controller can predate the fleet_guard output. Save the
	# current bindings for Ansible before the one-time controller migration.
	jq -e '
		all(.resource_changes[] | select(.mode == "managed");
			.change.actions == ["no-op"] and .change.importing == null and .previous_address == null)
		and all(.output_changes | to_entries[];
			.value.actions == ["no-op"] or
			((.key == "fleet_guard" or .key == "fleet_config") and
			(.value.actions == ["create"] or .value.actions == ["update"])))
		and (.output_changes.fleet_guard.after.groups | length == 6)
		and (.output_changes.fleet_guard.after.bootSha256 | test("^[a-f0-9]{64}$"))
		and (.output_changes.fleet_guard.after.catalog | length == 13)
		and (.output_changes.fleet_config.after | type == "string" and length > 0)
	' "$work/changes.json" >/dev/null || {
		echo "Baseline requires complete fleet outputs and zero managed resource changes." >&2
		exit 1
	}
elif [[ $scope == worker-amis ]]; then
	jq -e -f scripts/worker_amis.jq "$work/changes.json" >"$work/splits.json"
	python3 -IB scripts/verify_worker_versions.py "$work/splits.json" >"$work/verified.json"
fi
echo "Plan checks passed"

# Ignore timestamps and autoscaler drift outside Terraform's managed changes.
review=$(
	{
		echo "apply $scope $revision"
		jq -cS '[.resource_changes[] | select(.mode=="managed" and .change.actions!=["no-op"])] |
            sort_by(.address)' "$work/changes.json"
		jq -cS '.output_changes' "$work/changes.json"
		if [[ $scope == worker-amis ]]; then
			# Bind both versions after rollback or interruption and all unchanged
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
if [[ $mode == plan && $scope != full && -n ${GITHUB_STEP_SUMMARY:-} ]]; then
	{
		echo "### Terraform plan ($scope)"
		printf 'Review ID **%s**\n\n' "${review%% *}"
		echo "After review, run **apply** on this revision with scope **$scope**."
		if [[ $scope == worker-amis ]]; then
			echo 'Jenkins reads the selected template versions from AWS. Keep the controller running.'
		else
			echo 'Save fleet outputs before installing the Jenkins integration.'
		fi
	} >>"$GITHUB_STEP_SUMMARY"
fi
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
