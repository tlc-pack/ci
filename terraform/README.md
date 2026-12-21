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

Complete state adoption and [enable live updates](#enable-live-worker-updates-once)
once. For each subsequent [Packer build](../packer/README.md), review and
merge the three AMI IDs. Leave Jenkins running throughout the rollout.

1. Open **Actions → terraform apply → Run workflow → main**. Choose **plan**
   and check **Update only worker AMIs and ASG template versions**.
   The automatic push plan covers the full infrastructure and has a different
   review ID.
2. Review the paired image and ASG template version changes for up to eight
   worker groups and the `fleet_guard` output. An interrupted rollout may
   also show a [remaining ASG version change](#if-a-live-update-fails).
   The scoped plan preserves
   IAM, security groups, fleet sizes, descriptions and legacy ARM. Copy
   the worker plan review ID from the run summary.
3. Run **apply** on the same revision with the same checkbox and review ID.
   Expect `Jenkins worker pin load acknowledged for six guarded fleets.`
   The two CPU-Small Prepare pools use the updated templates directly.
   Keep both Jenkins image workflows and the restart playbook out of this
   operation.
4. Check a fresh TVM and TIRX build for the expected AMIs, cached layers,
   artifact transfer and GitHub results. Existing workers, including warm
   GPUs, can finish their original single use. An acknowledgement confirms
   the live configuration only. It does not replace existing EC2 instances.

### Enable live worker updates once

Use the reviewed main revision on the existing guarded controller. This
requires the installed fleet startup hook, Java 21 and the AWS SDK v1 S3
client on Jenkins' plugin classpath ([AWS SDK Minimal](https://plugins.jenkins.io/aws-java-sdk-minimal/)).

1. Update the existing `tvm-ci-github-oidc` CloudFormation stack with
   [github-oidc.yaml](bootstrap/github-oidc.yaml). Keep **EnableDeployment**
   set to **yes** and set **EnableWorkerReload** to **yes**. Leave the latter
   enabled even when pausing deployments so Jenkins can recover its pins on
   restart. Review the change set for `DeploymentAccess` and the new
   `WorkerReload` policy on `jenkins_fleet_role`. Wait for `UPDATE_COMPLETE`.
   The deploy role writes the probe and pins and reads the acknowledgement.
   The controller has the reverse permissions on these three objects under
   `s3://tvm-ci-terraform-state-new/jenkins/tvm-ci-prod/worker-ami/`.
   The new policy grants no access to Terraform state or to build agents.
   For interrupted updates, the deployment role also needs
   `ec2:DescribeLaunchTemplateVersions` in us-west-2 to compare the old and
   new versions. The plan role already has this read permission.
2. From a trusted, clean checkout at that revision, set `JENKINS_PRIVATE_IP`
   to the controller's verified private IP. Run this from the repository
   root using your existing SSH agent and verified host key.

   ```bash
   ssh -o StrictHostKeyChecking=yes "ubuntu@${JENKINS_PRIVATE_IP:?}" '
     set -eu
     d=/var/jenkins/home/init.groovy.d
     sudo -n test -s "$d/tvm-stage-3020.groovy"
     f=$(mktemp)
     trap "rm -f $f" EXIT
     cat > "$f"
     test -s "$f"
     sudo -n install -o root -g 1000 -m 0640 "$f" "$d/tvm_worker_pins.groovy"
   ' < terraform/scripts/tvm_worker_pins.groovy
   ```

3. In **Manage Jenkins → Script Console**, run this once to activate the
   installed file immediately. It loads automatically on future startups.

   ```groovy
   def j = jenkins.model.Jenkins.get()
   def hook = new File(j.rootDir, 'init.groovy.d/tvm_worker_pins.groovy')
   println new GroovyShell(j.pluginManager.uberClassLoader).evaluate(hook)
   ```

   Expect `Worker reload installed for six guarded fleets`. The adapter
   requires a single `FleetBoot3020` listener and `FleetGate3020` dispatcher
   and the existing listener's captured configuration. If the hook changes,
   check compatibility before rollout. Run the offline tests from the repo
   root with `groovy terraform/scripts/tests/worker_pins.groovy` and
   `python3 -IB -m unittest discover -s terraform/scripts/tests -p test_rollout.py`.

### If a live update fails

The controller checks for requests every ten seconds. It swaps all six
rows together, preserving template IDs, labels, trusted pipelines, queue
holds and active leases. A worker connecting during the brief gap between
the AWS update and acknowledgement may need to reconnect.

- **Before apply**, the workflow waits up to 90 seconds for a fresh reply.
  It [creates an initial marker only if no saved pins exist](https://docs.aws.amazon.com/AmazonS3/latest/userguide/conditional-writes.html).
  If Jenkins cannot read the object, check S3 access and the controller
  log for `tvm.ci.worker-pins`. A full controller deployment can supersede
  an older snapshot. Jenkins keeps the newer settings and reports them.
- **After an interruption**, run a fresh worker-only **plan**, review it,
  then run **apply** with the new ID. Jenkins may lag behind groups that
  already reached the reviewed AMI. Pending groups must still match their
  current ASG pins. A plan with zero changes republishes the applied settings.
- **If only the template updated**, the workflow can finish the ASG switch
  to the next numeric version of the same template. Both plan and apply
  compare the two versions in EC2. Only the image may differ and the new
  image must match the reviewed AMI. Other differences require separate
  review. Never edit the S3 files manually.

To roll back, review a PR pinning the previous AMIs and deploy them in new
launch template versions.

### Full fleet configuration changes

Reserve [refresh_fleet.yaml](scripts/refresh_fleet.yaml) for replacing
the full configuration, including the trusted stage catalog or hook code.
This separate operation requires a maintenance window. Drain running builds
and reconcile temporary queue holds before restarting. From the same
reviewed revision with private SSH and read access to production state, run

```bash
export GITHUB_WORKSPACE="$(git rev-parse --show-toplevel)"
ansible-playbook -i 'jenkins_head_node,' -u ubuntu -b \
  -e "ansible_host=${JENKINS_PRIVATE_IP:?Set the controller private IP}" \
  "$GITHUB_WORKSPACE/terraform/scripts/refresh_fleet.yaml" --check
```

Remove `--check` after review and put Jenkins in quiet mode first. The playbook
backs up the fleet files under `/root`, restarts Jenkins and checks that the
same image loaded. Restore a matching backup relative to `/var/jenkins`
with Jenkins stopped if needed.

## Deploy a controller image

1. Review the **plan** for unexpected IAM, capacity, controller or disk changes.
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
and subnet capacity. Compare
`terraform output -json fleet_guard` with the running worker template version
and the queued job’s label, revision and stage. Check the read-write jobs
mount and Docker network if the controller fails to start.

For a full controller rollback, drain affected workers, restore the catalog and
controller code, then repeat the rollout. Keep the worker profile restricted.
