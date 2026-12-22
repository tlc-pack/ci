"""Verify worker version differences without printing private template data."""

import json
import re
import subprocess
import sys
from pathlib import Path


def verify_split(split):
    """Check the active and latest EC2 versions after rollback or interruption."""
    template = split["template"]
    previous = split["previous"]
    version = split["version"]
    if not re.fullmatch("lt-[0-9a-f]{17}", template):
        raise ValueError("Invalid launch template")
    result = subprocess.run(
        [
            "aws",
            "ec2",
            "describe-launch-template-versions",
            "--region",
            "us-west-2",
            "--launch-template-id",
            template,
            "--versions",
            str(previous),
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
    if len(rows) != 2 or versions.keys() != {previous, version}:
        raise ValueError("Missing launch template versions")
    old = versions[previous]
    if (
        not re.fullmatch("ami-[0-9a-f]{17}", old["ImageId"])
        or old["ImageId"] == split["ami"]
        or versions[version] != dict(old, ImageId=split["ami"])
    ):
        raise ValueError("Expected only an image change")
    return dict(split, previous_ami=old["ImageId"])


if __name__ == "__main__":
    try:
        pairs = json.loads(Path(sys.argv[1]).read_bytes())
        print(json.dumps({p["group"]: verify_split(p) for p in pairs}, sort_keys=True))
    except (LookupError, TypeError, ValueError, OSError, subprocess.SubprocessError):
        sys.exit("Could not verify the active and latest worker template versions.")
