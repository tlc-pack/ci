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

The [security job](../.github/workflows/lint.yml) scans both the base and the
candidate with the same Checkov and Trivy versions. It reports existing findings
and blocks new ones, secret matches and scanner failures. Review the inline
exceptions when changing manual workflow inputs, loopback readiness probes or
the stage security group.

Stage workers allow outbound TCP 443 to any IPv4 destination for GitHub, ECR,
S3 and dependency downloads. The mock test checks the port and group attachment
on all six stage pools. Before production rollout, test checkout, image pulls,
artifact transfer and docs generation on a private worker with this rule.
Review any additional destinations or ports before allowing them.

## One-time adoption of existing resources

Pull requests run Terraform validation and mock tests without production credentials.
The [terraform apply workflow](../.github/workflows/terraform_apply.yml) runs a
**plan only** on pushes to main under `terraform/`. Only a manual run on the
current upstream main can import or apply. Until this workflow lands, the old
workflow still handles main pushes. Merge the workflow change together with the
fleet configuration, or update the workflow first.

For the recovered account, pause concurrent Terraform changes and verify a
restorable state version for the `tvm-ci-prod` workspace. Confirm the original
controller instance ID and the security group ID for `tvm-ci-stage-private-3020`
in the [production VPC](vars/tvm-ci-prod.auto.tfvars). Keep state, credentials
and complete plans private.

1. Select **Actions → terraform apply → Run workflow → main → preview-import**.
   Enter the controller and security group IDs. Check the two roles, one
   instance profile, four inline policies and one security group. Already
   managed resources are skipped. If everything is managed, go to **plan**.
2. Select **import** with the same IDs and the import review ID printed by
   the preview. It imports only missing bindings into state. It never applies
   the preview plan. After a partial failure, repeat the preview before retrying.
3. Run **plan** on the same revision. The first automatic plan may have stopped
   on missing bindings. Review the resource addresses, actions and changed fields.
   For a full private review, use Terraform 1.9.8 with the same backend, AWS
   credentials and `TF_VAR_*` inputs as the workflow. From `terraform/`, run
   `terraform init`, `terraform workspace select tvm-ci-prod` and
   `terraform plan -var-file=vars/tvm-ci-prod.auto.tfvars`.

For a new account, use a separate bootstrap plan with the correct backend,
VPC, subnets, keys, AMIs, ECR cache and docs build numbers. The production
workflow expects the recovered fleet to exist. Restore Jenkins home, encryption
keys and jobs volume together. A blank XFS volume has no build history.

## Deploy or update

1. Review the **plan** for unexpected IAM, capacity, controller or disk changes.
   Select **apply** on main and provide the plan review ID. This recomputes
   the plan and checks the revision and changes before applying that saved plan.
   Replan on mismatch. Deletions and replacements require separate review.
   Preserve scaling holds and keep retained workers detached.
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

Overlapping main builds can finish their own build and test stages. Only the
latest main build can start a docs deployment. Jenkins cancels a superseded
docs queue item, which can mark that older run aborted.

The controller retries failed session requests after 30 seconds. If delivery
fails after a worker is claimed, Jenkins retires it and retries on a fresh
worker. For long stages, Jenkins requests a replacement one-hour session ten
minutes before expiry, only for the same running task, worker and connection.
Check the controller log for `TVM assignment held` or `TVM renewal failed`.

Compare desired and healthy capacity, suspended processes, Spot availability
and subnet capacity. Compare
`terraform output -json fleet_guard` with the running worker template version
and the queued job’s label, revision and stage. Check the read-write jobs
mount and Docker network if the controller fails to start.

To roll back, drain affected workers, restore compatible pins, catalog and
controller code, then repeat the rollout. Keep the worker profile restricted.
