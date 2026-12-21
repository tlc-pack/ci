#!/usr/bin/env bash
# Plan the eight bindings together. Only an explicit --import changes state.
set -euo pipefail
cd "$(dirname "$0")/.."
mode=${1:---preview}
[[ $# -le 1 && ($mode == --preview || $mode == --import) ]] ||
    { echo "Usage: $0 [--preview|--import]" >&2; exit 2; }
[[ $(terraform workspace show) == tvm-ci-prod ]] ||
    { echo "Expected the existing tvm-ci-prod workspace" >&2; exit 1; }
[[ ${TVM_CONTROLLER_ID:-} =~ ^i-[0-9a-f]{17}$ && ${TVM_STAGE_SG_ID:-} =~ ^sg-[0-9a-f]{17}$ ]] ||
    { echo "Set TVM_CONTROLLER_ID and TVM_STAGE_SG_ID to the verified EC2 IDs" >&2; exit 1; }

# Terraform 1.9 reads every object through the configured AWS provider before
# the first state write. Keep the plan and generated import blocks private.
umask 077
work=$(mktemp -d)
blocks=$(mktemp fleet-import-XXXXXXXX.tf)
trap 'rm -f "$blocks"; rm -rf "$work"' EXIT
prepare=tvm-ci-cpu-small-prepare-cyops3020
stage=tvm-ci-stage-3020
cat >"$work/bindings" <<BINDINGS
aws_iam_role.prepare $prepare
aws_iam_role_policy.prepare $prepare:PrepareOnly
aws_iam_instance_profile.prepare $prepare
aws_iam_role.stage $stage
aws_iam_role_policy.stage $stage:TVMStageData3020
aws_iam_role_policy.docs $stage:TVMTirxDocsRead3020
aws_iam_role_policy.broker jenkins_fleet_role:TVMStageBroker3020
aws_security_group.stage $TVM_STAGE_SG_ID
BINDINGS
controller=module.head_node.aws_instance.jenkins_head_node
terraform state list -id="$TVM_CONTROLLER_ID" | grep -Fx "$controller" >/dev/null ||
    { echo "Expected the original production controller in state" >&2; exit 1; }
while read -r addr id; do
    printf 'import {\n  to = %s\n  id = "%s"\n}\n' "$addr" "$id"
done <"$work/bindings" >"$blocks"

vars=vars/tvm-ci-prod.auto.tfvars
terraform plan -input=false -lock-timeout=60s -var-file="$vars" -out="$work/plan" >"$work/log" 2>&1 ||
    { echo "Import preview failed. Check the resource IDs, backend and provider access." >&2; exit 1; }
rm -f "$blocks"
terraform show -json "$work/plan" | jq -e --arg controller "$controller" --arg id "$TVM_CONTROLLER_ID" '
    [.resource_changes[] | select(.mode == "managed")] | INDEX(.address) |
    select(.[$controller].change.before.id == $id) |
    select(.["aws_security_group.stage"].change |
        .before.name == "tvm-ci-stage-private-3020" and .before.vpc_id == .after.vpc_id) |
    map_values(.change | {id: .before.id, pending: (.importing != null), actions})
' >"$work/checked" || { echo "Controller or private security group mismatch" >&2; exit 1; }

while read -r addr id; do
    jq -e --arg a "$addr" --arg id "$id" '
        .[$a] | .id == $id and (.actions | index("delete") == null)
    ' "$work/checked" >/dev/null || { echo "Unexpected ID or replacement for $addr" >&2; exit 1; }
    if jq -e --arg a "$addr" '.[$a].pending' "$work/checked" >/dev/null; then
        echo "Would import $addr"
        echo "$addr $id" >>"$work/pending"
    else
        echo "Managed $addr"
    fi
done <"$work/bindings"

# Never apply the preview plan. It can also contain live infrastructure changes.
if [[ -s $work/pending ]]; then
    review=$( { echo "import ${GITHUB_SHA:-$(git rev-parse HEAD)} $TVM_CONTROLLER_ID"; cat "$work/pending"; } | sha256sum)
    echo "Import review ID ${review%% *}"
    [[ $mode == --import ]] || exit 0
    [[ ${REVIEW_ID:-} == "${review%% *}" ]] ||
        { echo "Preview the current bindings and supply the import review ID." >&2; exit 1; }
    while read -r addr id; do
        terraform import -input=false -lock-timeout=60s -var-file="$vars" "$addr" "$id" >"$work/log" 2>&1 ||
            { echo "Import failed for $addr. Preview again before retrying." >&2; exit 1; }
        terraform state list -id="$id" | grep -Fx "$addr" >/dev/null
        echo "Imported $addr"
    done <"$work/pending"
fi
