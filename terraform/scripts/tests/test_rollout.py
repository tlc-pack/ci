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
        for name in ["adopt_fleet.sh", "production_plan.sh", "worker_amis.jq"]:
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
    apply) touch "$RESULT" ;;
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
        self.env["WORKER_AMIS_ONLY"] = "true"
        ami = "ami-" + "1" * 17
        self.variables["fleet_amis"] = {"value": {"cpu": ami}}
        prefix = 'module.Jenkins-Autoscalers["Prod-Autoscaler-Jenkins-'
        template = '"].aws_launch_template.autoscaler'
        legacy = self.add(prefix + "ARM" + template, "lt-arm")
        legacy["before"]["image_id"] = "ami-" + "2" * 17
        legacy["after"] = legacy["before"].copy()
        worker = self.add(prefix + "CPU" + template, "lt-cpu")
        worker["actions"] = ["update"]
        worker["before"].update(image_id="ami-" + "3" * 17, latest_version=12)
        worker["after"]["image_id"] = ami
        worker["after_unknown"] = {"latest_version": True}
        group = self.add(prefix + 'CPU"].aws_autoscaling_group.agents', "asg")
        group["actions"] = ["update"]

        def policy(**spec):
            return [{"launch_template": [{"launch_template_specification": [spec]}]}]

        group["before"]["mixed_instances_policy"] = policy(
            launch_template_id="lt-cpu", version="12"
        )
        group["after"]["mixed_instances_policy"] = policy(launch_template_id="lt-cpu")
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

    def test_worker_approval(self):
        """A full plan and an AMI refresh cannot share an approval."""
        self.worker_pair()
        self.outputs["fleet_guard"] = {"actions": ["update"]}
        review = self.execute("production_plan", "plan")
        self.env["WORKER_AMIS_ONLY"] = "false"
        self.execute("production_plan", "apply", False, review)
        self.assertFalse((self.root / "applied").exists())
        self.env["WORKER_AMIS_ONLY"] = "true"
        self.execute("production_plan", "apply", review=review)
        self.assertTrue((self.root / "applied").exists())
        self.assertFalse(list(self.root.rglob("*_override.tf")))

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
