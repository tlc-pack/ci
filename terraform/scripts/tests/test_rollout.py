"""Check state adoption and production plan gates without a backend or AWS."""

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


class Rollout(unittest.TestCase):
    """Exercise the production scripts with a local Terraform stub."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        scripts = self.root / "scripts"
        scripts.mkdir()
        for name in ["adopt_fleet.sh", "production_plan.sh"]:
            shutil.copy(Path(__file__).resolve().parents[1] / name, scripts)
        self.env = {
            "PATH": f"{self.root}:/usr/bin:/bin",
            "GITHUB_SHA": "1" * 40,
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
    plan) echo private-plan ;;
    show) cat fixture.json ;;
    import) echo "${@: -2:1}" >> imported ;;
    apply) touch applied ;;
    *) exit 2 ;;
esac
""")
        terraform.chmod(0o700)
        self.changes = []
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
        plan = {"resource_changes": self.changes, "output_changes": {}}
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
