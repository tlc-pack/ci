#!/usr/bin/env bash
# One-time migration for the resources already created in the production
# account. Default is a preview. Imports only write to Terraform state.
set -euo pipefail
cd "$(dirname "$0")/.."
mode=${1:---preview}
[[ $# -le 1 && ($mode == --preview || $mode == --import) ]] ||
    { echo "Usage: $0 [--preview|--import]" >&2; exit 2; }
[[ $(terraform workspace show) == tvm-ci-prod ]] ||
    { echo "Expected the existing tvm-ci-prod workspace" >&2; exit 1; }
# Verify the state identity before importing any object.
controller=module.head_node.aws_instance.jenkins_head_node
[[ ${TVM_CONTROLLER_ID:-} =~ ^i-[0-9a-f]{17}$ && ${TVM_STAGE_SG_ID:-} =~ ^sg-[0-9a-f]{17}$ ]] ||
    { echo "Set TVM_CONTROLLER_ID and TVM_STAGE_SG_ID to the verified EC2 IDs" >&2; exit 1; }
matches=$(terraform state list -id="$TVM_CONTROLLER_ID")
grep -Fxq "$controller" <<<"$matches" ||
    { echo "Expected the original production controller in state" >&2; exit 1; }
managed=$(terraform state list)
adopt() {
    local addr=$1 id=$2 existing
    existing=$(terraform state list -id="$id")
    if grep -Fxq "$addr" <<<"$managed"; then
        grep -Fxq "$addr" <<<"$existing" ||
            { echo "Unexpected ID for $addr" >&2; exit 1; }
        echo "Managed $addr"
    elif [[ $mode == --import ]]; then
        terraform import -input=false -lock-timeout=60s \
            -var-file=vars/tvm-ci-prod.auto.tfvars "$addr" "$id"
    else
        printf 'Would import %s %s\n' "$addr" "$id"
    fi
}

prepare=tvm-ci-cpu-small-prepare-cyops3020
stage=tvm-ci-stage-3020
adopt aws_iam_role.prepare "$prepare"
adopt aws_iam_role_policy.prepare "$prepare:PrepareOnly"
adopt aws_iam_instance_profile.prepare "$prepare"
adopt aws_iam_role.stage "$stage"
adopt aws_iam_role_policy.stage "$stage:TVMStageData3020"
adopt aws_iam_role_policy.docs "$stage:TVMTirxDocsRead3020"
adopt aws_iam_role_policy.broker jenkins_fleet_role:TVMStageBroker3020
adopt aws_security_group.stage "$TVM_STAGE_SG_ID"
