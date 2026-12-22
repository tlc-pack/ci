"""Check state adoption and production plan gates without a backend or AWS."""

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


class Rollout(unittest.TestCase):
    """Exercise the production scripts with a local Terraform stub."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        scripts = self.root / "scripts"
        scripts.mkdir()
        for name in [
            "adopt_fleet.sh",
            "production_plan.sh",
            "worker_amis.jq",
            "verify_worker_versions.py",
        ]:
            shutil.copy(Path(__file__).resolve().parents[1] / name, scripts)
        (self.root / "modules/autoscaler").mkdir(parents=True)
        self.env = {
            "PATH": f"{self.root}:/usr/bin:/bin",
            "GITHUB_SHA": "1" * 40,
            "RESULT": str(self.root / "applied"),
            "TVM_CONTROLLER_ID": "i-" + "1" * 17,
            "TVM_STAGE_SG_ID": "sg-" + "2" * 17,
        }
        terraform = self.root / "terraform"
        terraform.write_text("""#!/bin/bash
set -eu
case "$1" in
    workspace) echo "${WORKSPACE:-tvm-ci-prod}" ;;
    state) echo module.head_node.aws_instance.jenkins_head_node
           if [[ -f imported ]]; then cat imported; fi ;;
    plan) echo private-plan
          if [[ -f worker_override.tf && -f tvm_bot/lambda_function.py ]]; then
              stat -c %a tvm_bot/lambda_function.py > "$RESULT.mode"
          fi ;;
    show) cat fixture.json ;;
    import) echo "${@: -2:1}" >> imported ;;
    apply) [[ ! -f "$RESULT.fail" ]] && touch "$RESULT" ;;
    *) exit 2 ;;
esac
""")
        terraform.chmod(0o700)
        self.changes = []
        self.outputs = {}
        self.variables = {}
        self.output = ""
        self.add(
            "module.head_node.aws_instance.jenkins_head_node",
            self.env["TVM_CONTROLLER_ID"],
        )

    def add(self, address, identity, pending=False):
        """Append one simulated managed resource to the plan."""
        before = {
            "id": identity,
            "name": "tvm-ci-stage-private-3020",
            "vpc_id": "vpc-test",
        }
        change = {"before": before, "after": before.copy(), "actions": ["no-op"]}
        if pending:
            change["importing"] = {"id": identity}
        self.changes.append({"mode": "managed", "address": address, "change": change})
        return change

    def execute(self, script, mode, success=True, review=""):
        """Run a rollout operation and verify it keeps the full plan private."""
        plan = {
            "resource_changes": self.changes,
            "output_changes": self.outputs,
            "variables": self.variables,
        }
        (self.root / "fixture.json").write_text(json.dumps(plan))
        result = subprocess.run(
            [f"scripts/{script}.sh", mode],
            cwd=self.root,
            env=dict(self.env, REVIEW_ID=review),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode == 0, success, result.stdout + result.stderr)
        self.assertNotIn("private-plan", result.stdout + result.stderr)
        self.assertFalse(list(self.root.glob("fleet-import-*.tf")))
        self.output = result.stdout
        return result.stdout.split()[-1] if success else None

    def test_plan_fields(self):
        """Only true leaves of after_unknown indicate unresolved values."""
        change = self.add("aws_launch_template.worker", "lt-test")
        change["actions"] = ["update"]
        change["before"].update(tags={}, network_interfaces=[], ebs=[{"size": 150}])
        change["after"] = dict(change["before"], image_id="private-plan")
        change["after_unknown"] = {
            "tags": {},
            "network_interfaces": [],
            "ebs": [{"size": False}],
            "latest_version": True,
            "placement": [{"group_name": True}],
        }
        self.execute("production_plan", "plan")
        self.assertEqual(
            self.output.splitlines()[0],
            "aws_launch_template.worker\tupdate\t"
            "image_id,latest_version (unknown),placement (unknown)",
        )

    def test_wrong_workspace(self):
        """Refuse to operate outside the production workspace."""
        self.env["WORKSPACE"] = "default"
        self.execute("adopt_fleet", "--preview", False)
        self.execute("production_plan", "plan", False)

    def worker_pair(self):
        """Represent the two linked updates Terraform plans for a new AMI."""
        self.env["PLAN_SCOPE"] = "worker-amis"
        ami = "ami-" + "1" * 17
        self.variables["fleet_amis"] = {"value": {"cpu": ami}}
        prefix = 'module.Jenkins-Autoscalers["Prod-Autoscaler-Jenkins-'
        template = '"].aws_launch_template.autoscaler'
        legacy = self.add(prefix + "ARM" + template, "lt-arm")
        legacy["before"]["image_id"] = "ami-" + "2" * 17
        legacy["after"] = legacy["before"].copy()
        worker = self.add(prefix + "CPU" + template, "lt-0123456789abcdef0")
        worker["actions"] = ["update"]
        worker["before"].update(image_id="ami-" + "3" * 17, latest_version=12)
        worker["after"]["image_id"] = ami
        worker["after_unknown"] = {"latest_version": True}
        group = self.add(prefix + 'CPU"].aws_autoscaling_group.agents', "asg")
        group["actions"] = ["update"]

        def policy(**spec):
            return [{"launch_template": [{"launch_template_specification": [spec]}]}]

        group["before"]["mixed_instances_policy"] = policy(
            launch_template_id="lt-0123456789abcdef0", version="12"
        )
        group["after"]["mixed_instances_policy"] = policy(
            launch_template_id="lt-0123456789abcdef0"
        )
        group["after_unknown"] = {"mixed_instances_policy": policy(version=True)}
        return worker, group

    def test_worker_archive_mode(self):
        """The archive provider includes source permissions in the Lambda ZIP."""
        self.worker_pair()
        source = self.root / "tvm_bot/lambda_function.py"
        source.parent.mkdir()
        source.touch()
        source.chmod(0o644)
        self.execute("production_plan", "plan")
        self.assertEqual((self.root / "applied.mode").read_text().strip(), "644")

    def mock_workers(self):
        """Simulate the Terraform pairs and allow only version reads outside Terraform."""
        self.worker_pair()
        target = "ami-" + "1" * 17
        self.variables["fleet_amis"]["value"].update(gpu=target, arm=target)
        groups = {}
        for label in [
            "CPU",
            "CPU-SPOT",
            "GPU",
            "GPU-SPOT",
            "ARM-Graviton3",
            "ARM-Graviton3-SPOT",
        ]:
            if label != "CPU":
                for item in self.changes[2:4]:
                    self.changes.append(
                        json.loads(
                            json.dumps(item).replace("Jenkins-CPU", "Jenkins-" + label)
                        )
                    )
            groups["Prod-Autoscaler-Jenkins-" + label] = {
                "label": label.upper(),
                "template": "lt-0123456789abcdef0",
            }
        aws = self.root / "aws"
        aws.write_text("""#!/bin/bash
set -eu
[[ "$1 $2" == "ec2 describe-launch-template-versions" && "$4" == us-west-2 ]]
[[ "$6" == lt-0123456789abcdef0 && "$7" == --versions ]]
[[ "$8 $9" == "12 13" || "$8 $9" == "11 13" || "$8 $9" == "10 12" ]]
cat versions.json
""")
        aws.chmod(0o700)
        return {"groups": groups, "bootSha256": "a" * 64}

    def test_apply_errors(self):
        """Apply requires a current review and propagates Terraform errors."""
        self.mock_workers()
        review = self.execute("production_plan", "plan")
        self.execute("production_plan", "apply", False, "0" * 64)
        self.assertFalse((self.root / "applied").exists())
        (self.root / "applied.fail").touch()
        self.execute("production_plan", "apply", False, review)
        self.assertNotIn("Applied the production plan.", self.output)

    def test_worker_approval(self):
        """A full plan and an AMI refresh cannot share an approval."""
        self.mock_workers()
        path = "vars/tvm-ci-prod.auto.tfvars"
        self.outputs["fleet_guard"] = {
            "actions": ["update"],
            "before": {"sourceSha256": {path: "a" * 64}},
            "after": {"sourceSha256": {path: "b" * 64}},
            "after_unknown": False,
        }
        with patch.dict(self.outputs["fleet_guard"]["after"], bootSha256="unreviewed"):
            self.execute("production_plan", "plan", False)
        review = self.execute("production_plan", "plan")
        self.env["PLAN_SCOPE"] = "full"
        self.execute("production_plan", "apply", False, review)
        self.assertFalse((self.root / "applied").exists())
        self.env["PLAN_SCOPE"] = "worker-amis"
        self.execute("production_plan", "apply", review=review)
        self.assertTrue((self.root / "applied").exists())
        self.assertFalse(list(self.root.rglob("*_override.tf")))
        self.assertIn("Applied the production plan.", self.output)

    def _finish_pair(self, index, *, template_only=False):
        """Simulate an interrupted Terraform apply, starting at one LT."""
        template, group = [item["change"] for item in self.changes[index : index + 2]]
        template["after"]["latest_version"] = 13
        template.update(
            actions=["no-op"], before=template["after"].copy(), after_unknown={}
        )
        policy = group["after"]["mixed_instances_policy"][0]["launch_template"][0]
        policy["launch_template_specification"][0]["version"] = "13"
        group["after_unknown"] = {}
        if not template_only:
            group.update(actions=["no-op"], before=group["after"].copy())

    def test_baseline(self):
        """Save the hook inputs without changing managed resources."""
        guard = self.mock_workers()
        self.env["PLAN_SCOPE"] = "fleet-baseline"
        guard["catalog"] = {str(i): {} for i in range(13)}
        self.outputs["fleet_guard"] = {"actions": ["create"], "after": guard}
        self.outputs["fleet_config"] = {"actions": ["no-op"], "after": "private-plan"}
        self.execute("production_plan", "plan", False)
        for index in range(2, len(self.changes), 2):
            self._finish_pair(index)
        with patch.dict(self.outputs, unrelated={"actions": ["update"]}):
            self.execute("production_plan", "plan", False)
        with patch.dict(guard, bootSha256="invalid"):
            self.execute("production_plan", "plan", False)
        with patch.dict(guard, groups={}):
            self.execute("production_plan", "plan", False)
        with patch.dict(self.changes[0]["change"], importing={"id": "existing"}):
            self.execute("production_plan", "plan", False)
        review = self.execute("production_plan", "plan")
        for scope in ["full", "worker-amis", "", "unknown"]:
            with patch.dict(self.env, PLAN_SCOPE=scope):
                self.execute("production_plan", "apply", False, review)
        self.assertFalse((self.root / "applied").exists())
        self.execute("production_plan", "apply", review=review)
        self.assertTrue((self.root / "applied").exists())

    def test_partial_apply(self):
        """Resume partial updates only with the current review ID."""
        self.mock_workers()
        self._finish_pair(2)
        review = self.execute("production_plan", "plan")
        with patch.dict(
            self.changes[4]["change"]["before"], image_id="ami-" + "4" * 17
        ):
            other = self.execute("production_plan", "plan")
            self.assertNotEqual(review, other)
            self.execute("production_plan", "apply", False, review)
        self.assertFalse((self.root / "applied").exists())
        self.execute("production_plan", "apply", review=review)
        self.assertIn("Applied the production plan.", self.output)

    def test_split_pair(self):
        """Resume an interrupted update with or without a prior ASG rollback."""
        self.mock_workers()
        self._finish_pair(2, template_only=True)
        self._finish_pair(4)
        for previous in (12, 11):
            with self.subTest(previous=previous):
                self._check_split_pair(previous)
                (self.root / "applied").unlink()

    def _check_split_pair(self, previous):
        group = self.changes[3]["change"]
        launch = group["before"]["mixed_instances_policy"][0]["launch_template"][0]
        launch["launch_template_specification"][0]["version"] = str(previous)
        rows = [
            {
                "LaunchTemplateId": "lt-0123456789abcdef0",
                "VersionNumber": number,
                "LaunchTemplateData": {
                    "ImageId": "ami-" + digit * 17,
                    "UserData": "private-plan",
                },
            }
            for number, digit in [(13, "1"), (previous, "3")]
        ]
        versions = self.root / "versions.json"
        versions.write_text(json.dumps({"LaunchTemplateVersions": rows}))
        review = self.execute("production_plan", "plan")
        with patch.dict(rows[0]["LaunchTemplateData"], UserData="unapproved"):
            versions.write_text(json.dumps({"LaunchTemplateVersions": rows}))
            self.execute("production_plan", "plan", False)
            self.execute("production_plan", "apply", False, review)
        with patch.dict(rows[1]["LaunchTemplateData"], ImageId="ami-" + "5" * 17):
            versions.write_text(json.dumps({"LaunchTemplateVersions": rows}))
            self.execute("production_plan", "apply", False, review)
            self.assertNotIn("Plan review ID " + review, self.output)
        self.assertFalse((self.root / "applied").exists())
        versions.write_text(json.dumps({"LaunchTemplateVersions": rows}))
        spec = group["after"]["mixed_instances_policy"][0]["launch_template"][0]
        for obj, field, value in [
            (group["after"], "max_size", 9),
            (spec["launch_template_specification"][0], "version", "12"),
            (spec["launch_template_specification"][0], "version", "14"),
            (
                spec["launch_template_specification"][0],
                "launch_template_id",
                "lt-wrong",
            ),
        ]:
            with self.subTest(field=field), patch.dict(obj, {field: value}):
                self.execute("production_plan", "plan", False)
        self.execute("production_plan", "apply", review=review)
        self.assertIn("Applied the production plan.", self.output)

    def test_rollout_after_rollback(self):
        """An AMI-only plan must compare the actual ASG pin to the latest version."""
        self.mock_workers()
        group = self.changes[3]["change"]["before"]
        launch = group["mixed_instances_policy"][0]["launch_template"][0]
        spec = launch["launch_template_specification"][0]
        spec["version"] = "10"
        self.execute("production_plan", "plan", False)
        rows = [
            {
                "LaunchTemplateId": spec["launch_template_id"],
                "VersionNumber": number,
                "LaunchTemplateData": {"ImageId": "ami-" + digit * 17},
            }
            for number, digit in [(12, "3"), (10, "5")]
        ]
        versions = self.root / "versions.json"
        versions.write_text(json.dumps({"LaunchTemplateVersions": rows}))
        review = self.execute("production_plan", "plan")
        with patch.dict(rows[1]["LaunchTemplateData"], UserData="private-plan"):
            versions.write_text(json.dumps({"LaunchTemplateVersions": rows}))
            self.execute("production_plan", "plan", False)
            self.execute("production_plan", "apply", False, review)
        self.assertFalse((self.root / "applied").exists())
        versions.write_text(json.dumps({"LaunchTemplateVersions": rows}))
        self.execute("production_plan", "apply", review=review)
        self.assertTrue((self.root / "applied").exists())

    def test_noop_approval(self):
        """A reviewed no-op still binds the template versions."""
        self.mock_workers()
        for index in range(2, len(self.changes), 2):
            self._finish_pair(index)
        review = self.execute("production_plan", "plan")
        with patch.dict(self.changes[2]["change"]["before"], latest_version=14):
            self.execute("production_plan", "apply", False, review)
            self.assertNotIn("Plan review ID " + review, self.output)
        self.execute("production_plan", "apply", review=review)
        self.assertIn("Applied the production plan.", self.output)

    def test_worker_versions(self):
        """Reject floating, missing and ambiguous ASG version references."""
        _, group = self.worker_pair()
        launch = group["before"]["mixed_instances_policy"][0]["launch_template"][0]
        spec = launch["launch_template_specification"][0]
        for version in ("$Latest", "$Default", "0", "13", None):
            with patch.dict(spec, version=version):
                self.execute("production_plan", "plan", False)

    def test_worker_scope(self):
        """Reject unrelated writes, including nested and unresolved fields."""
        worker, group = self.worker_pair()
        for obj, key, value in [
            (worker["after"], "image_id", "ami-" + "4" * 17),
            (worker["after_unknown"], "user_data", True),
            (group["after"], "max_size", 150),
            (group["after"]["mixed_instances_policy"][0], "instances_distribution", []),
            (group, "actions", ["no-op"]),
        ]:
            with self.subTest(field=key), patch.dict(obj, {key: value}):
                self.execute("production_plan", "plan", False)
        self.outputs["fleet_config"] = {"actions": ["update"]}
        self.execute("production_plan", "plan", False)
        self.outputs.clear()
        self.add("aws_iam_role.stage", "stage")["actions"] = ["update"]
        self.execute("production_plan", "plan", False)

    def test_adoption(self):
        """Import only reviewed bindings and handle a repeated import."""
        self.add("aws_iam_role.prepare", "tvm-ci-cpu-small-prepare-cyops3020")
        for address, identity in [
            (
                "aws_iam_role_policy.prepare",
                "tvm-ci-cpu-small-prepare-cyops3020:PrepareOnly",
            ),
            ("aws_iam_instance_profile.prepare", "tvm-ci-cpu-small-prepare-cyops3020"),
            ("aws_iam_role.stage", "tvm-ci-stage-3020"),
            ("aws_iam_role_policy.stage", "tvm-ci-stage-3020:TVMStageData3020"),
            ("aws_iam_role_policy.docs", "tvm-ci-stage-3020:TVMTirxDocsRead3020"),
            ("aws_iam_role_policy.broker", "jenkins_fleet_role:TVMStageBroker3020"),
            ("aws_security_group.stage", self.env["TVM_STAGE_SG_ID"]),
        ]:
            group = self.add(address, identity, pending=True)
        review = self.execute("adopt_fleet", "--preview")
        self.execute("adopt_fleet", "--import", False)
        group["before"]["vpc_id"] = "wrong"
        self.execute("adopt_fleet", "--import", False, review)
        group["before"]["vpc_id"] = "vpc-test"
        group["before"]["id"] = "wrong"
        self.execute("adopt_fleet", "--import", False, review)
        group["before"]["id"] = self.env["TVM_STAGE_SG_ID"]
        self.assertFalse((self.root / "imported").exists())
        self.execute("adopt_fleet", "--import", review=review)
        imported = (self.root / "imported").read_text().splitlines()
        self.assertEqual(imported, [item["address"] for item in self.changes[2:]])
        for item in self.changes:
            item["change"].pop("importing", None)
        self.execute("adopt_fleet", "--import", review=review)
        self.assertEqual((self.root / "imported").read_text().splitlines(), imported)
        self.assertFalse((self.root / "applied").exists())

    def test_reviewed_apply(self):
        """Bind approval to both the revision and the planned changes."""
        role = self.add("aws_iam_role.stage", "tvm-ci-stage-3020")
        role["actions"] = ["update"]
        role["after"]["name"] = "private-plan"
        review = self.execute("production_plan", "plan")
        self.execute("production_plan", "apply", False)
        self.env["GITHUB_SHA"] = "2" * 40
        self.execute("production_plan", "apply", False, review)
        self.env["GITHUB_SHA"] = "1" * 40
        role["after"]["name"] = "different"
        self.execute("production_plan", "apply", False, review)
        role["after"]["name"] = "private-plan"
        self.assertFalse((self.root / "applied").exists())
        self.execute("production_plan", "apply", review=review)
        self.assertTrue((self.root / "applied").exists())

    def test_no_replacements_or_duplicate_bindings(self):
        """Reject destructive operations and duplicate fleet resources."""
        role = self.add("aws_iam_role.stage", "tvm-ci-stage-3020")
        for actions in [["delete"], ["create", "delete"], ["create"]]:
            role["actions"] = actions
            self.execute("production_plan", "plan", False)
