"""Exchange only reviewed worker pins with the running Jenkins controller."""

import json
import re
import secrets
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ACCOUNT = "477529581014"
REGION = "us-west-2"
BUCKET = "tvm-ci-terraform-state-new"
PREFIX = "jenkins/tvm-ci-prod/worker-ami/"
FAMILIES = {"CPU": "cpu", "GPU": "gpu", "ARM-Graviton3": "arm"}


def reviewed_groups(plan):
    """Extract the six original ASG pins and the approved target images."""
    changes = {
        item["address"]: item["change"]
        for item in plan["resource_changes"]
        if item["mode"] == "managed"
    }
    before, images = {}, {}
    for family, key in FAMILIES.items():
        for suffix in ("", "-SPOT"):
            name = family + suffix
            group = "Prod-Autoscaler-Jenkins-" + name
            module = f'module.Jenkins-Autoscalers["{group}"].'
            template = changes[module + "aws_launch_template.autoscaler"]
            original = template["before"]
            asg = changes[module + "aws_autoscaling_group.agents"]["before"]
            spec = asg["mixed_instances_policy"][0]["launch_template"][0][
                "launch_template_specification"
            ][0]
            image = plan["variables"]["fleet_amis"]["value"][key]
            if (
                not re.fullmatch("ami-[0-9a-f]{17}", image)
                or template["after"]["image_id"] != image
                or original["id"] != spec["launch_template_id"]
                or str(original["latest_version"]) != spec["version"]
            ):
                raise ValueError("Unexpected fleet binding")
            before[group] = {
                "template": original["id"],
                "label": name.upper(),
                "version": original["latest_version"],
                "ami": original["image_id"],
            }
            images[group] = image
    return before, images


def applied_groups(guard, before, images):
    """Exclude the catalog, IAM settings and every other Terraform output."""
    if guard["region"] != REGION or guard["account"] != ACCOUNT:
        raise ValueError("Wrong deployment")
    groups = guard["groups"]
    if groups.keys() != before.keys():
        raise ValueError("Wrong groups")
    for name, previous in before.items():
        current = groups[name]
        version = current["version"]
        changed = previous["ami"] != images[name]
        if (
            not isinstance(version, int)
            or isinstance(version, bool)
            or (
                version <= previous["version"]
                if changed
                else version != previous["version"]
            )
            or current != dict(previous, ami=images[name], version=version)
        ):
            raise ValueError("Unexpected applied pins")
    return groups


def transfer(directory, key, data=None):
    """Use the workflow's OIDC session, outside the Terraform provider."""
    path = directory / key
    args = [
        "aws",
        "s3api",
        "put-object" if data else "get-object",
        "--region",
        REGION,
        "--bucket",
        BUCKET,
        "--expected-bucket-owner",
        ACCOUNT,
        "--key",
        PREFIX + key + ".json",
    ]
    if data:
        path.write_text(json.dumps(data))
        args.extend(["--body", str(path)])
    else:
        args.append(str(path))
    subprocess.run(args, check=True, capture_output=True, timeout=15)
    if data:
        return None
    if path.stat().st_size > 8192:
        raise ValueError("Oversized acknowledgement")
    return json.loads(path.read_bytes())


def exchange(directory, phase, groups, repairing=False):
    """Only a fresh reply from the live guard can complete this operation."""
    probe = {"id": secrets.token_hex(16), "phase": phase}
    if phase == "load":
        transfer(directory, "pins", dict(probe, groups=groups))
    transfer(directory, "probe", probe)
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        try:
            reply = transfer(directory, "ack")
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            reply = {}
        if reply.get("id") == probe["id"] and reply.get("phase") == phase:
            active = reply["groups"]
            if active == groups:
                return
            # A previous apply may have finished before publishing. Only a
            # reviewed no-op may reconcile an older version on the same LT.
            if (
                phase == "check"
                and repairing
                and active.keys() == groups.keys()
                and all(
                    active[k] == target
                    or (
                        active[k]["version"] < target["version"]
                        and active[k]["template"] == target["template"]
                        and active[k]["label"] == target["label"]
                    )
                    for k, target in groups.items()
                )
            ):
                return
            raise ValueError("Controller pins differ")
        time.sleep(4)
    raise TimeoutError("No fresh acknowledgement")


def main(phase, path):
    """Check the live baseline before apply and publish only after success."""
    plan = json.loads(path.read_bytes())
    before, images = reviewed_groups(plan)
    with tempfile.TemporaryDirectory() as directory:
        if phase == "check":
            unchanged = all(
                item["change"]["actions"] == ["no-op"]
                for item in plan["resource_changes"]
                if item["mode"] == "managed"
            )
            exchange(Path(directory), phase, before, repairing=unchanged)
        elif phase == "load":
            output = subprocess.check_output(
                ["terraform", "output", "-json", "fleet_guard"], stderr=subprocess.PIPE
            )
            groups = applied_groups(json.loads(output), before, images)
            exchange(Path(directory), phase, groups)
        else:
            raise ValueError("Unsupported phase")
    print(f"Jenkins worker pin {phase} acknowledged for six guarded fleets.")


if __name__ == "__main__":
    try:
        main(sys.argv[1], Path(sys.argv[2]))
    except (
        AttributeError,
        LookupError,
        TypeError,
        ValueError,
        OSError,
        subprocess.SubprocessError,
    ) as error:
        # Never print private plan or S3 values into the public Actions log.
        sys.exit(f"Jenkins worker pin exchange failed ({type(error).__name__}).")
