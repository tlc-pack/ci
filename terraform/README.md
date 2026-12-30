# TVM and TIRX Jenkins fleet

Terraform manages the controller, worker pools and stage access in us-west-2.
Jenkins assigns each build worker one queue item after checking its EC2 identity,
SSH host key, launch template, pipeline and stage. Workers use a short-lived
session for that stage’s ECR pulls and S3 paths. Only main builds can deploy docs.
Keep registry publishing on separate trusted infrastructure.

## Choose the operation

In [Actions → terraform apply](https://github.com/tlc-pack/ci/actions/workflows/terraform_apply.yml),
run on `main`. Select **plan**, review the summary, then **apply** with the
same scope, revision and review ID. A push only runs a full plan.

| Scope | When to use it | Effect |
| --- | --- | --- |
| `worker-amis` (manual default) | [Routine image rollouts](#refresh-worker-amis-with-the-installed-controller) | Updates worker templates and group versions. Jenkins verifies workers against AWS |
| `fleet-baseline` | Initialize fleet outputs for Ansible | Saves fleet outputs to state. Rejects managed resource changes |
| `full` | Infrastructure changes and [imports](#one-time-adoption-of-existing-resources) | Reviews the entire workspace, requires a separate controller deployment for hook changes |

## Verify changes

Run from the repository root. The [PR workflow](../.github/workflows/terraform_plan.yml)
also runs the first command with mock providers. It needs Terraform 1.9.8,
jq, Python 3.9+, PyYAML, Ansible, Java 21 and Groovy 2.4.21. The second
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

## GitHub Actions authentication

Bootstrap [the OIDC provider and roles](bootstrap/github-oidc.yaml) once
through CloudFormation, outside the Terraform state they protect. Use a
reviewed checkout and an authorized operator session in account
`477529581014`, region `us-west-2`. Keep the old IAM access keys disabled.

1. Check IAM → Identity providers for `token.actions.githubusercontent.com`.
   The template creates the account-wide provider. If one already exists,
   reuse it by adapting the template before deployment. Never replace a
   shared provider. Update the original stack on subsequent changes.
2. In **CloudFormation → Create stack**, upload the template, name the stack
   `tvm-ci-github-oidc` and leave **EnableDeployment** set to **no**. Review
   the named IAM resources before creating the stack. Wait for
   `CREATE_COMPLETE` before running the updated workflows.
3. In **tlc-pack/ci → Settings → Environments**, limit `tvm-ci-plan` and
   `tvm-ci-production` to the selected branch `main` with no tag rules.
   Require an independent reviewer for `tvm-ci-production`, prevent
   self-review and disable administrator bypass. Keep plans automatic.
   Protect changes to main, especially workflows and Terraform code.
4. After merging, verify **terraform apply → plan** on main. A successful
   backend initialization confirms state access. Review any remaining
   provider or state adoption errors separately. Keep full plans and
   Terraform state private. State can contain secrets.
5. **Only when authorized to enable writes**, confirm the environment
   protections above and update the same stack with **EnableDeployment**
   set to **yes**. Review the change set. This creates the deployment role
   and its policy. It can write production state and assume the existing
   `Administrator` role. Approve only reviewed manual import or apply runs.
   To disable future deployment sessions, set the parameter back to **no**.

The roles check the repository and owner IDs, branch, workflow name,
audience and exact OIDC subject. Both GitHub subject formats are covered.
Custom subjects need separate review. The plan role can list workspace
keys, read the production state object and inspect infrastructure. The
Jenkins preparation role can only read that object. The Docker build has
no OIDC permission. Packer and the separate Jenkins deployment workflow
keep their existing credentials.

## One-time adoption of existing resources

Pull requests run Terraform validation and mock tests without production credentials.
The [terraform apply workflow](../.github/workflows/terraform_apply.yml) runs a
**plan only** on pushes to main under `terraform/`. Only a manual run on the
current upstream main can import or apply. Both require the protected
deployment environment and the review ID from the corresponding preview.

For the recovered account, pause concurrent Terraform changes and verify a
restorable state version for the `tvm-ci-prod` workspace. Confirm the original
controller instance ID and the security group ID for `tvm-ci-stage-private-3020`
in the [production VPC](vars/tvm-ci-prod.auto.tfvars). Keep state, credentials
and complete plans private.

1. Select **Actions → terraform apply → Run workflow → main → preview-import**.
   Use **full** scope for all three adoption steps.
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

## Refresh worker AMIs with the installed controller

After each [Packer build](../packer/README.md), review and merge the three
AMI IDs. Leave Jenkins running throughout the rollout.

1. In **Actions → terraform apply → Run workflow**, select `main`, **plan**
   and **worker-amis**. The automatic push plan has scope **full** and a
   different review ID.
2. Review the AMI and ASG version changes for up to eight pools. The only
   permitted output change is the production variables file checksum.
   Copy the review ID from the summary and run **apply** on the same revision
   with scope **worker-amis**. This leaves IAM, security groups, fleet sizes
   and legacy ARM unchanged.
3. Check a fresh TVM and TIRX build for the expected AMIs, cached layers,
   artifact transfer and GitHub results. Terraform reports AWS changes.
   Jenkins verifies workers independently. Running stages can finish.
   Idle workers from superseded versions retire as Jenkins processes work.

### Rollback and interrupted updates

For immediate rollback, an authorized operator can select a previous numbered
version of the same launch template on the affected ASG. Preserve the mixed
instances policy and instance types. The version must use the approved startup
script and worker settings. Jenkins accepts a lower version as soon as it
verifies the selection. Reconcile the AMI IDs in Git before the next apply.
For a planned rollback, follow the routine rollout with the previous AMI IDs.
After a manual rollback, the next AMI rollout compares the active version
with the latest version in EC2 and stops if other settings differ.

If Terraform created a template version but stopped before updating the ASG,
run a fresh **worker-amis** plan and review it before applying. The workflow
can skip intervening versions after a rollback. It verifies that the active
and latest versions differ only in AMI and that the latest image matches Git.

### Full fleet configuration changes

The controller needs **EnableWorkerReload** set to **yes** in the
[OIDC stack](bootstrap/github-oidc.yaml) to read launch template versions.
If the fleet outputs are missing or outdated, run **fleet-baseline** first.

Use [refresh_fleet.yaml](scripts/refresh_fleet.yaml) for the initial migration
and for changes to the hook or trusted stage catalog. Changes confined to the
fleet role, tests and production job YAML skip automatic controller preparation. The fleet playbook
does not apply job definitions. To publish those, manually run
[prepare_jenkins](../.github/workflows/jenkins_prepare.yml) on `main` during
a maintenance window after backing up the controller configuration. Other
Jenkins changes in the same push can still trigger automatic preparation.

Start from a clean, reviewed checkout matching the Terraform outputs.
Use a control host with
Ansible, jq, AWS CLI read access to production state, and verified private
SSH access to the controller. Set `JENKINS_PRIVATE_IP` to the verified address.
Preview the rendered configuration before scheduling maintenance.

```bash
export GITHUB_WORKSPACE="$(git rev-parse --show-toplevel)"
ansible-playbook -i 'jenkins_head_node,' -u ubuntu -b \
  -e "ansible_host=${JENKINS_PRIVATE_IP:?Set the controller private IP}" \
  "$GITHUB_WORKSPACE/terraform/scripts/refresh_fleet.yaml" --check
```

For a change, schedule a maintenance window, put Jenkins in quiet mode,
drain builds and reconcile temporary queue holds. Repeat the command without
`--check`. The playbook backs up both files under `/root`, restarts the existing
service on a configuration change and verifies the same image logged
`TVM verified six AWS worker groups` and completed Jenkins startup. Confirm
Jenkins is accepting work.

Ansible includes `tvm-pr-policy.groovy` in the rendered `worker-security.groovy`
startup script. It migrates the old script in place. The rollback archive uses
the new filename even when it contains the previous code. To roll back, stop
Jenkins, restore both files from the archive relative to `/var/jenkins`, verify
that only one worker hook is installed, and start the same service.

## Deploy a controller image

1. Use scope **full** for both operations. Review the **plan** for unexpected IAM, capacity, controller or disk changes.
   Select **apply** on main and provide the plan review ID. This recomputes
   the plan and checks the revision and changes before applying that saved plan.
   Replan on mismatch. Deletions and replacements require separate review.
   Preserve scaling holds and keep retained workers detached.
2. Run [prepare_jenkins](../.github/workflows/jenkins_prepare.yml) after apply.
   Rerun it if automatic preparation started against stale state. It builds
   the controller image and stages the service definitions, job configuration
   and scheduling hook.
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
and subnet capacity. Compare the ASG's mixed instances launch template ID
and numeric version with the running instance. Check the actual image against
that version and look for `TVM held` or `TVM worker groups unavailable` in
the controller log. Missing or expired AWS data blocks new assignments.
Check the queued label, revision and stage. Check the read-write jobs mount
and Docker network if the controller fails to start.

For a full controller rollback, drain affected workers, restore the catalog and
controller code, then repeat the rollout. Keep the worker profile restricted.
