#!/bin/bash
set -euo pipefail
umask 077

export AWS_DEFAULT_REGION=us-west-2
state=$(mktemp)
trap 'rm -f "$state"' EXIT
aws s3 cp s3://tvm-ci-terraform-state-new/env:/tvm-ci-prod/tfstate "$state"
jq -e '.outputs.fleet_guard.value | (.groups | length) == 6 and (.catalog | length) == 13' "$state" >/dev/null ||
    { echo "Missing fleet guard. Apply the matching Terraform revision before preparing Jenkins." >&2; exit 1; }
for file in fleet/catalog.json fleet/docker-guard.sh fleet/worker.sh.tftpl vars/tvm-ci-prod.auto.tfvars; do
    hash=$(sha256sum "../terraform/$file" | cut -d ' ' -f1)
    jq -e --arg file "$file" --arg hash "$hash" \
        '.outputs.fleet_guard.value.sourceSha256[$file] == $hash' "$state" >/dev/null ||
        { echo "$file differs from Terraform. Apply the matching revision first." >&2; exit 1; }
done
jq -ce '.outputs.fleet_guard.value' "$state" > fleet_guard.json
jq -er '.outputs.fleet_config.value' "$state" > fleet_config.yaml
jq -er '.outputs.ansible_inventory.value' "$state" > ansible_inventory.txt
jq -er '.outputs.persistent_agent_config.value' "$state" > persistent_agent_config.yaml
