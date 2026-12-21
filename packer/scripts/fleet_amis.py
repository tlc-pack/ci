"""Generate a reviewable AMI pin patch for one completed Packer build."""

import argparse
import difflib
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
VARS = Path("terraform/vars/tvm-ci-prod.auto.tfvars")
ACCOUNT = "477529581014"
REGION = "us-west-2"
FAMILIES = {
    "cpu": ("jenkins-stock-agent-x64", "x86_64"),
    "gpu": ("jenkins-gpu-agent-x64", "x86_64"),
    "arm": ("jenkins-stock-agent-arm", "arm64"),
}


def cache_id():
    """Compute the same image manifest digest as Packer."""
    images = json.loads((ROOT / "terraform/fleet/catalog.json").read_text())["images"]
    return hashlib.sha256(
        json.dumps(images, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def select(images, build):
    """Require one matching private AMI per worker family."""
    pins = {}
    for key, (family, arch) in FAMILIES.items():
        name = f"{family}-v{build}"
        matches = [image for image in images if image["Name"] == name]
        if len(matches) != 1:
            raise ValueError(f"Expected one AMI named {name}")
        image = matches[0]
        tags = {tag["Key"]: tag["Value"] for tag in image["Tags"]}
        root = [
            d["Ebs"]
            for d in image["BlockDeviceMappings"]
            if d["DeviceName"] == image["RootDeviceName"]
        ]
        if not (
            image["OwnerId"] == ACCOUNT
            and image["State"] == "available"
            and image["Public"] is False
            and image["Architecture"] == arch
            and image["RootDeviceType"] == "ebs"
            and len(root) == 1
            and root[0]["Encrypted"]
            and 0 < root[0]["VolumeSize"] <= 150
            and tags.get("image_family") == family
            and tags.get("tvm_cache") == cache_id()
            and re.fullmatch(r"ami-[0-9a-f]{17}", image["ImageId"])
        ):
            raise ValueError(f"Review identity, root disk or Docker cache for {name}")
        pins[key] = image["ImageId"]
    if len(set(pins.values())) != len(FAMILIES):
        raise ValueError("Duplicate AMI IDs")
    return pins


def pin_patch(original, pins):
    """Generate a unified diff scoped to the three fleet AMI IDs."""
    blocks = list(
        re.finditer(r"^fleet_amis = \{\n([^}]*)^\}", original, flags=re.MULTILINE)
    )
    if len(blocks) != 1:
        raise ValueError("Expected one fleet_amis block")
    block = blocks[0]
    updated = block[1]
    for key, ident in pins.items():
        updated, count = re.subn(
            rf'^(  {key} += ")ami-[0-9a-f]{{17}}"$',
            rf'\g<1>{ident}"',
            updated,
            flags=re.MULTILINE,
        )
        if count != 1:
            raise ValueError(f"Expected one {key} pin")
    result = original[: block.start(1)] + updated + original[block.end(1) :]
    return "".join(
        difflib.unified_diff(
            original.splitlines(True), result.splitlines(True), f"a/{VARS}", f"b/{VARS}"
        )
    )


def main():
    """Look up one build and print its proposed Terraform patch."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--build", required=True, help="UTC build timestamp from Packer"
    )
    args = parser.parse_args()
    if not re.fullmatch(r"[0-9]{14}", args.build):
        parser.error("Expected YYYYMMDDhhmmss")
    names = ",".join(f"{family}-v{args.build}" for family, _ in FAMILIES.values())
    data = subprocess.check_output(
        [
            "aws",
            "ec2",
            "describe-images",
            "--region",
            REGION,
            "--owners",
            "self",
            "--filters",
            "Name=name,Values=" + names,
            "--output",
            "json",
            "--no-cli-pager",
        ],
        timeout=60,
    )
    pins = select(json.loads(data)["Images"], args.build)
    patch = pin_patch((ROOT / VARS).read_text(), pins)
    print("Verified", args.build, pins, file=sys.stderr)
    if not patch:
        print("These AMIs are already pinned.", file=sys.stderr)
    sys.stdout.write(patch)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, OSError, subprocess.SubprocessError) as error:
        sys.exit(str(error))
