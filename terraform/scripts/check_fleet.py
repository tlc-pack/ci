"""Check trusted checkout hashes and optionally the production AMI and ECR pins.

Reads the local repository files as data. Never executes Jenkinsfiles or updates
pins. --aws requires AWS CLI access to the target account and makes only reads.
"""

import argparse
import configparser
import hashlib
import json
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PINS = ROOT / "fleet/catalog.json"
ACCOUNT = "477529581014"
REGION = "us-west-2"


def verify_sources(catalog, tvm, tirx):
    """Compare the pipeline and shared helper hashes to the reviewed catalog."""
    generated = tvm / "ci/jenkins/generated"
    projects = {"tvm": generated, "tvm-tirx": tirx / "ci/jenkins"}
    checks = [
        (projects[name] / "common.groovy", digest)
        for name, digest in catalog["helpers"].items()
    ]
    for name, digest in catalog["files"].items():
        file = (
            projects["tvm-tirx"] / "jenkinsfile.groovy"
            if name == "tvm-tirx"
            else generated / (name[4:] + "_jenkinsfile.groovy")
        )
        checks.append((file, digest))
    errors = []
    for file, expected in checks:
        observed = hashlib.sha256(file.read_bytes()).hexdigest()
        if observed != expected:
            errors.append(f"Review {file} (observed SHA256 {observed})")
    if errors:
        raise ValueError("\n".join(errors))
    print(f"PASS {len(checks)} pipeline and helper files")


def verify_image_requests(catalog, tvm, tirx):
    """Match Docker image references for all configured pipeline stages."""

    # docker-images.ini can change independently of the Jenkinsfile hashes.
    def images(project):
        config = configparser.ConfigParser()
        config.read_string((project / "ci/jenkins/docker-images.ini").read_text())
        return config["jenkins"]

    normal, extension = images(tvm), images(tirx)
    tirx_keys = {
        "arm": "ci_arm",
        "build": "ci_gpu",
        "cpu-test": "ci_cpu",
        "gpu-test": "ci_gpu",
        "docs": "ci_gpu",
        "extra": "ci_extra",
    }
    for kind, stage in catalog["stages"].items():
        family, action = kind.split(".")
        repo = stage["repository"]
        if family == "tirx":
            requested = extension[tirx_keys[action]]
        else:
            requested = normal["ci_" + family]
        # The shared TVM tags use the staging mirror. Manylinux is pinned directly.
        if repo.startswith("docker-hub/tlcpackstaging/"):
            image = repo.split("/")[-1].replace("_", "-")
            expected = f"tlcpack/{image}:{catalog['tag']}"
        else:
            expected = repo.removeprefix("docker-hub/") + "@" + catalog["images"][repo]
        if requested != expected:
            raise ValueError(
                f"Review {kind} in docker-images.ini and the fleet catalog"
            )
    print(f"PASS Docker image requests for {len(catalog['stages'])} stages")


def aws(service, operation, *args):
    """Run a read-only AWS CLI query and decode its JSON response."""
    cmd = [
        "aws",
        service,
        operation,
        "--region",
        REGION,
        "--no-cli-pager",
        "--output",
        "json",
        *args,
    ]
    return json.loads(subprocess.check_output(cmd, timeout=45))


def verify_aws(catalog):
    """Verify the production account, private AMIs and ECR cache digests."""
    if aws("sts", "get-caller-identity")["Account"] != ACCOUNT:
        raise ValueError("Expected the TVM production account")
    values = (ROOT / "vars/tvm-ci-prod.auto.tfvars").read_text()
    images = re.findall(
        r'^  (?:cpu|gpu|arm)\s*=\s*"(ami-[a-f0-9]{17})"$', values, re.MULTILINE
    )
    if len(set(images)) != 3:
        raise ValueError("Check the three fleet_amis in the production variables")
    found = aws("ec2", "describe-images", "--owners", "self", "--image-ids", *images)
    if {
        img["ImageId"]
        for img in found["Images"]
        if img["State"] == "available" and not img["Public"]
    } != set(images):
        raise ValueError("Expected all three private AMIs to be available")

    def check_image(pair):
        repo, digest = pair
        # The TVM wrapper maps the shared tag to an exact index. TIRX also
        # requests the manylinux image directly by digest.
        image = (
            "imageTag=" + catalog["tag"]
            if "/tlcpackstaging/" in repo
            else "imageDigest=" + digest
        )
        result = aws(
            "ecr",
            "describe-images",
            "--registry-id",
            ACCOUNT,
            "--repository-name",
            repo,
            "--image-ids",
            image,
        )
        if [v["imageDigest"] for v in result["imageDetails"]] != [digest]:
            raise ValueError(f"Review the cached image in {repo}")

    with ThreadPoolExecutor(5) as pool:
        list(pool.map(check_image, catalog["images"].items()))
    print("PASS private AMIs and cached ECR manifests")


def main():
    """Check the two source trees and optionally query the deployed resources."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tvm", type=Path, default=ROOT.parent.parent / "tvm")
    parser.add_argument("--tirx", type=Path, default=ROOT.parent.parent / "tvm-tirx")
    parser.add_argument("--aws", action="store_true")
    args = parser.parse_args()
    catalog = json.loads(PINS.read_text())
    verify_sources(catalog, args.tvm, args.tirx)
    verify_image_requests(catalog, args.tvm, args.tirx)
    if args.aws:
        verify_aws(catalog)


if __name__ == "__main__":
    try:
        main()
    except (
        OSError,
        ValueError,
        KeyError,
        configparser.Error,
        subprocess.SubprocessError,
    ) as error:
        sys.exit(str(error))
