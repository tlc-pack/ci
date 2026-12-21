"""Validate AMI selection, Terraform patch scope and cache pins without AWS."""

import os
import platform
import runpy
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
amis = runpy.run_path(str(SCRIPTS / "fleet_amis.py"))
BUILD = "20261218100000"


class FleetAMIs(unittest.TestCase):
    """Check AMI pin selection and cache integrity."""

    def setUp(self):
        self.images = [
            {
                "Name": f"{family}-v{BUILD}",
                "ImageId": f"ami-{i:017x}",
                "State": "available",
                "Public": False,
                "OwnerId": amis["ACCOUNT"],
                "Architecture": arch,
                "RootDeviceType": "ebs",
                "RootDeviceName": "/dev/sda1",
                "BlockDeviceMappings": [
                    {
                        "DeviceName": "/dev/sda1",
                        "Ebs": {"VolumeSize": 100, "Encrypted": True},
                    }
                ],
                "Tags": [
                    {"Key": "image_family", "Value": family},
                    {"Key": "tvm_cache", "Value": amis["cache_id"]()},
                ],
            }
            for i, (family, arch) in enumerate(amis["FAMILIES"].values(), 1)
        ]

    def test_only_updates_worker_pins(self):
        """Preserve the rest of the production variables."""
        pins = amis["select"](self.images[::-1], BUILD)
        original = (amis["ROOT"] / amis["VARS"]).read_text()
        patch = amis["pin_patch"](original, pins)
        changed = [line for line in patch.splitlines() if line.startswith(("+ ", "- "))]
        self.assertEqual(len(changed), 6)
        for key, value in pins.items():
            self.assertTrue(
                any(line.startswith("+  " + key) and value in line for line in changed)
            )

    def test_rejects_incomplete_or_ambiguous_build(self):
        """Reject missing or duplicate image families."""
        for images in [self.images[:2], self.images + self.images[:1]]:
            with self.assertRaises(ValueError):
                amis["select"](images, BUILD)
        with self.assertRaises(ValueError):
            amis["select"](self.images, "20261218100100")

    def test_rejects_unexpected_cache_or_image(self):
        """Reject unexpected image attributes and cache digests."""
        for field, value in (
            ("State", "pending"),
            ("Public", True),
            ("OwnerId", "000000000000"),
            ("Architecture", "arm64"),
            ("ImageId", "ami-bad"),
            ("Tags", []),
        ):
            with self.subTest(field=field), self.assertRaises(ValueError):
                amis["select"](
                    [dict(self.images[0], **{field: value}), *self.images[1:]], BUILD
                )
        disk = self.images[0]["BlockDeviceMappings"][0]["Ebs"]
        for size, encrypted in [(151, True), (100, False)]:
            disk.update(VolumeSize=size, Encrypted=encrypted)
            with self.assertRaises(ValueError):
                amis["select"](self.images, BUILD)

    def test_verify_requires_native_stopped_pin(self):
        """Require a stopped cache container for the expected architecture."""
        with tempfile.TemporaryDirectory() as path:
            root = Path(path)
            (root / "jenkins").mkdir()
            manifest = root / "jenkins/docker-cache-images"
            manifest.write_text("example/cache@sha256:" + "a" * 64 + "\n")
            docker = root / "docker"
            docker.write_text("""#!/bin/bash
case "$*" in
    'image inspect --format {{.Id}} '*) echo sha256:x ;;
    'image inspect --format {{.Os}}/'*) echo "$PLATFORM" ;;
    'container inspect '*ci-ami-cache-0) echo "$PIN" ;;
    'system df') exit 0 ;;
    *) exit 1 ;;
esac
""")
            docker.chmod(0o755)
            (root / "sync").symlink_to("/bin/true")
            native = (
                "linux/" + {"aarch64": "arm64", "x86_64": "amd64"}[platform.machine()]
            )
            for image, pin, success in (
                (native, "sha256:x false true", True),
                (native, "sha256:x true true", False),
                (native, "sha256:y false true", False),
                (native, "sha256:x false false", False),
                ("other", "sha256:x false true", False),
            ):
                env = dict(
                    os.environ,
                    DOCKER_CACHE_CONFIG_ROOT=path,
                    PLATFORM=image,
                    DOCKER_CACHE_IMAGES=manifest.read_text().strip(),
                    PIN=pin,
                    PATH=path + ":" + os.environ["PATH"],
                )
                result = subprocess.run(
                    ["bash", str(SCRIPTS / "verify-docker-cache.sh")],
                    env=env,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(result.returncode == 0, success, result.stderr)
            env.update(
                PLATFORM=native,
                DOCKER_CACHE_IMAGES=env["DOCKER_CACHE_IMAGES"]
                + " example/missing@sha256:"
                + "b" * 64,
            )
            result = subprocess.run(
                ["bash", str(SCRIPTS / "verify-docker-cache.sh")],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("differ from the expected catalog", result.stderr)
