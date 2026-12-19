# TVM and TIRX Jenkins fleet

Terraform manages the controller, worker pools and stage access in us-west-2.
Jenkins assigns each build worker one queue item after checking its EC2 identity,
SSH host key, launch template, pipeline and stage. Workers use a short-lived
session for that stage’s ECR pulls and S3 paths. Only main builds can deploy docs.
Keep registry publishing on separate trusted infrastructure.

## Verify changes

Run from the repository root. The first command uses mock providers and needs
Terraform 1.9.8, jq, Python 3.9+, PyYAML, Ansible and Groovy 2.4.21. The second
compares the [catalog](fleet/catalog.json) with both projects’ Jenkinsfiles,
helpers and Docker image requests. It expects sibling checkouts by default.

```bash
jenkins/tests/fleet.sh
python3 -IB terraform/scripts/check_fleet.py
```

Use `--tvm PATH --tirx PATH` for other checkouts. Add `--aws` to check AMIs
and cached ECR digests with read access. Review any changed pipeline hashes,
artifact paths and images before updating the catalog. See the [Packer
workflow](../packer/README.md) for building and selecting new worker AMIs.

## One-time adoption of existing resources

**Import before the first merge that changes Terraform.** A push to main
under `terraform/` triggers the apply workflow. Pause competing changes,
confirm a restorable state version and use the same backend, role and
`TF_VAR_*` inputs as [terraform apply](../.github/workflows/terraform_apply.yml).
Keep credentials, state and plans out of Git.

In EC2, verify the production controller and the `tvm-ci-stage-private-3020`
security group in the [production VPC](vars/tvm-ci-prod.auto.tfvars).
From the repository root, enter their IDs locally and preview the import.

```bash
cd terraform
terraform init
terraform workspace select tvm-ci-prod
read -rp 'Controller instance ID: ' TVM_CONTROLLER_ID
read -rp 'Private stage security group ID: ' TVM_STAGE_SG_ID
export TVM_CONTROLLER_ID TVM_STAGE_SG_ID
./scripts/adopt_fleet.sh
```

Check the two roles, one instance profile, four inline policies and one
security group. Import only missing bindings and review the plan.

```bash
./scripts/adopt_fleet.sh --import
terraform plan -var-file=vars/tvm-ci-prod.auto.tfvars
```

Skip import for a new account. Review account, VPC, private subnet NAT and DNS,
keys, AMIs, ECR cache, backend and docs build numbers before provisioning.
Restore Jenkins home, encryption keys and jobs volume together. The bootstrap
mounts the separate XFS jobs disk. A blank disk has no build history.

## Deploy or update

1. Review the plan before [Terraform apply](../.github/workflows/terraform_apply.yml).
   Stop on unexpected controller or disk replacement, access changes, or
   capacity changes. CPU-Small-Spot’s maximum of 200 matches production.
   Terraform preserves existing scaling holds. Keep retained workers detached.
2. Run [prepare_jenkins](../.github/workflows/jenkins_prepare.yml) after apply,
   including for Terraform-only changes. Rerun it if automatic preparation
   started against stale state. It builds the controller image and stages the
   service definitions, job configuration and scheduling hook.
3. Drain builds and reconcile pre-cutover queue items before restarting.
   Temporary queue holds disappear on restart. Run
   [deploy_jenkins](../.github/workflows/jenkins_deploy.yml) on the same main
   revision. A configuration reload alone cannot activate a new startup hook.
4. Confirm the startup log includes `TVM single-use worker scheduling installed`.
   Run an approved PR through its normal trigger and verify worker assignment,
   artifact transfer and GitHub reporting. Verify each project’s next main
   docs revision on tvm-site independently of the Jenkins result.

## If a job waits

Compare desired and healthy capacity, suspended processes, Spot availability
and subnet capacity. Check the Jenkins log for held assignments. Compare
`terraform output -json fleet_guard` with the running worker template version
and the queued job’s label, revision and stage. Check the read-write jobs
mount and Docker network if the controller fails to start.

To roll back, drain affected workers, restore compatible pins, catalog and
controller code, then repeat the rollout. Keep the worker profile restricted.
