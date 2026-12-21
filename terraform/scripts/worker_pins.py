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


def verify_split(split):
    """Compare actual EC2 versions before completing an ASG-only update."""
    template = split["template"]
    version = split["version"]
    if not re.fullmatch("lt-[0-9a-f]{17}", template):
        raise ValueError("Invalid launch template")
    result = subprocess.run(
        [
            "aws",
            "ec2",
            "describe-launch-template-versions",
            "--region",
            REGION,
            "--launch-template-id",
            template,
            "--versions",
            str(version - 1),
            str(version),
            "--output",
            "json",
        ],
        capture_output=True,
        check=True,
        timeout=30,
    )
    rows = json.loads(result.stdout)["LaunchTemplateVersions"]
    versions = {
        row["VersionNumber"]: row["LaunchTemplateData"]
        for row in rows
        if row["LaunchTemplateId"] == template
    }
    if len(rows) != 2 or versions.keys() != {version - 1, version}:
        raise ValueError("Missing launch template versions")
    old = versions[version - 1]
    if (
        not re.fullmatch("ami-[0-9a-f]{17}", old["ImageId"])
        or old["ImageId"] == split["ami"]
        or versions[version] != dict(old, ImageId=split["ami"])
    ):
        raise ValueError("Expected only an image change")
    return dict(split, previous_ami=old["ImageId"])


def current_pin(template, asg, image, split):
    """Bind the controller check to the version the ASG actually uses."""
    original = template["before"]
    policy = asg["before"]["mixed_instances_policy"][0]["launch_template"][0]
    spec = policy["launch_template_specification"][0]
    version = original["latest_version"]
    ami = original["image_id"]
    if split:
        if (split["template"], split["version"], split["ami"]) != (
            original["id"],
            version,
            image,
        ):
            raise ValueError("Unverified template change")
        version -= 1
        ami = split["previous_ami"]
    if (
        not re.fullmatch("ami-[0-9a-f]{17}", image)
        or template["after"]["image_id"] != image
        or original["id"] != spec["launch_template_id"]
        or str(version) != spec["version"]
    ):
        raise ValueError("Unexpected fleet binding")
    return {"template": original["id"], "version": version, "ami": ami}


def reviewed_groups(plan, verified):
    """Extract original ASG pins and distinguish completed from pending pairs."""
    changes = {
        item["address"]: item["change"]
        for item in plan["resource_changes"]
        if item["mode"] == "managed"
    }
    before, images, completed = {}, {}, set()
    for family, key in FAMILIES.items():
        for suffix in ("", "-SPOT"):
            name = family + suffix
            group = "Prod-Autoscaler-Jenkins-" + name
            module = f'module.Jenkins-Autoscalers["{group}"].'
            template = changes[module + "aws_launch_template.autoscaler"]
            asg = changes[module + "aws_autoscaling_group.agents"]
            images[group] = plan["variables"]["fleet_amis"]["value"][key]
            pin = current_pin(template, asg, images[group], verified.get(group))
            before[group] = dict(pin, label=name.upper())
            if (
                template["actions"] == asg["actions"] == ["no-op"]
                and pin["ami"] == images[group]
            ):
                completed.add(group)
    return before, images, completed


def applied_groups(guard, before, images, verified):
    """Exclude the catalog, IAM settings and every other Terraform output."""
    if guard["region"] != REGION or guard["account"] != ACCOUNT:
        raise ValueError("Wrong deployment")
    groups = guard["groups"]
    if groups.keys() != before.keys():
        raise ValueError("Wrong groups")
    for name, previous in before.items():
        current = groups[name]
        version = current["version"]
        if name in verified and version != verified[name]["version"]:
            raise ValueError("Different template version after recovery")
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


def transfer(directory, key, data=None, *, initialize=False):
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
        if initialize:
            args.extend(["--if-none-match", "*"])
    else:
        args.append(str(path))
    try:
        subprocess.run(args, check=True, capture_output=True, timeout=15)
    except subprocess.CalledProcessError as error:
        if initialize and b"(PreconditionFailed)" in error.stderr:
            return None
        raise
    if data:
        return None
    if path.stat().st_size > 8192:
        raise ValueError("Oversized acknowledgement")
    return json.loads(path.read_bytes())


def exchange(directory, phase, groups, completed=()):
    """Only a fresh reply from the live guard can complete this operation."""
    probe = {"id": secrets.token_hex(16), "phase": phase}
    if phase == "load":
        transfer(directory, "pins", dict(probe, groups=groups))
    else:
        # Ensure Jenkins can distinguish first use from a failed S3 read.
        transfer(directory, "pins", {"phase": "initial"}, initialize=True)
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
            # Only completed pairs may be ahead of Jenkins. Every outstanding
            # change requires an exact match with its current ASG pin.
            if (
                phase == "check"
                and active.keys() == groups.keys()
                and all(
                    active[k] == target
                    or (
                        k in completed
                        and active[k]["version"] < target["version"]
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


def main(phase, path, verification=None):
    """Check the live baseline before apply and publish only after success."""
    plan = json.loads(path.read_bytes())
    if phase == "verify":
        verified = {split["group"]: verify_split(split) for split in plan}
        print(json.dumps(verified, sort_keys=True))
        return
    verified = json.loads(Path(verification).read_bytes())
    before, images, completed = reviewed_groups(plan, verified)
    with tempfile.TemporaryDirectory() as directory:
        if phase == "check":
            exchange(Path(directory), phase, before, completed)
        elif phase == "load":
            output = subprocess.check_output(
                ["terraform", "output", "-json", "fleet_guard"], stderr=subprocess.PIPE
            )
            groups = applied_groups(json.loads(output), before, images, verified)
            exchange(Path(directory), phase, groups)
        else:
            raise ValueError("Unsupported phase")
    print(f"Jenkins worker pin {phase} acknowledged for six guarded fleets.")


if __name__ == "__main__":
    try:
        main(sys.argv[1], Path(sys.argv[2]), *sys.argv[3:])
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
