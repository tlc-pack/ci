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

Use this path for an existing guarded fleet. Packer builds the worker images
and proposes the three AMI IDs. Review and merge that patch first. Jenkins
checks both the AMI and launch template version, so changing the AWS groups
alone can leave new workers waiting indefinitely.

1. Complete any outstanding state adoption above. Review the automatic full
   plan for the merged revision. To deploy just the pinned images, run
   **terraform apply → Run workflow → main → plan** with **Update only worker
   AMIs and ASG template versions** checked. The workflow reads the current
   legacy ARM image and plans again in a disposable copy. Temporary Terraform
   overrides leave the recovered IAM policies, stage security group, fleet
   limits, template descriptions and legacy ARM image in place. Review these
   deferred changes separately before any full apply.

   The scoped plan accepts only paired image and template version updates
   for the eight pinned groups and the `fleet_guard` output. Stop if the
   plan includes unrelated changes or a missing group. Save the scoped review
   ID. Full and scoped review IDs are not interchangeable. Confirm
   that the installed controller and plugins support the fleet hook in this
   revision. The refresh installs the complete fleet YAML and startup hook.
2. In Jenkins, select **Prepare for Shutdown** and drain running builds.
   Reconcile held and queued requests before restarting, since temporary
   holds disappear. Keep the controller running in quiet mode.
3. Run **apply** on the same revision with the same checkbox selected
   and the scoped review ID. Coordinate replacement
   of idle workers still on old templates, including the warm GPU pool.
   Leave detached evidence instances alone. Pause other deployments until
   the controller has loaded the matching worker settings.
4. From a clean checkout of the same revision, run the following on a
   trusted control host with Ansible, AWS CLI read access to the production
   state, jq and private SSH access to the controller. Set
   `JENKINS_PRIVATE_IP` to its verified private address. Use the existing
   SSH agent or key and verify the host key. Keep SSH private.

   ```bash
   export GITHUB_WORKSPACE="$(git rev-parse --show-toplevel)"
   ansible-playbook -i 'jenkins_head_node,' -u ubuntu -b \
     -e "ansible_host=${JENKINS_PRIVATE_IP:?Set the controller private IP}" \
     "$GITHUB_WORKSPACE/terraform/scripts/refresh_fleet.yaml"
   ```

Add `--check` for a preflight only. It downloads the applied settings locally,
checks the Terraform source hashes, fleet activation timestamp, systemd unit
and Docker image, then stops before changing the controller.

The live run also checks quiet mode and executor activity. It prints the
controller backup path, runs `setup_jenkins_fleet`, then restarts only Jenkins
and verifies the image ID and startup logs. Expect a brief interruption.
It leaves the service unit, job definitions, controller image and plugin
versions alone. Skip both Jenkins image workflows for this operation.

Verify a new TVM and TIRX build on fresh workers. Check instance AMI IDs,
Docker layer reuse, artifact transfer and GitHub results. If activation
fails, stop scheduling, review the service logs and restore a matching
pair of worker template versions and controller files. The backup archive
is relative to `/var/jenkins`. Restore it with Jenkins stopped.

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

To roll back, drain affected workers, restore compatible pins, catalog and
controller code, then repeat the rollout. Keep the worker profile restricted.
