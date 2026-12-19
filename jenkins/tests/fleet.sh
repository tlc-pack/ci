#!/usr/bin/env bash
# Local smoke test. Terraform runs against mock providers only.
set -euo pipefail
cd "$(dirname "$0")/../.."
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
export GITHUB_WORKSPACE="$work"
mkdir "$work/jenkins"

# Keep the mock run separate from any initialized production checkout.
mkdir "$work/terraform"
cp -R terraform/{*.tf,modules,templates,vars,fleet,tests,tvm_bot} "$work/terraform/"
tf() { terraform -chdir="$work/terraform" "$@"; }
tf init -input=false -backend=false >/dev/null
tf validate -no-color
if ! tf test -var-file=vars/tvm-ci-prod.auto.tfvars -verbose -json >"$work/result"; then
    jq -r 'select(.type=="diagnostic")|.diagnostic|.summary,.detail' "$work/result"
    exit 1
fi
jq -ce 'select(.type=="test_state")|.test_state|del(.provider_schemas)' "$work/result" > "$work/mock.json"
python3 -B jenkins/tests/check_fleet.py "$work/mock.json"
ansible-playbook -i localhost, jenkins/tests/fleet.yml
if [[ -n "${GROOVY_JAR:-}" ]]; then
    java -cp "$GROOVY_JAR" groovy.ui.GroovyMain jenkins/tests/fleet.groovy "$work/jenkins/hook.groovy"
else
    groovy jenkins/tests/fleet.groovy "$work/jenkins/hook.groovy"
fi
