#!/usr/bin/env bash
# Validate the actual Packer inputs before the workflow gets AWS credentials.
set -euo pipefail
cd "$(dirname "$0")/.."
export CHECKPOINT_DISABLE=1 AWS_EC2_METADATA_DISABLED=true
export PKR_VAR_buildtime="${PKR_VAR_buildtime:-20260101000000}"
for script in scripts/{preload-docker-images,verify-docker-cache,jenkins-docker-cleanup}.sh; do
    bash -n "$script"
done
python3 -IB -m unittest discover -s tests -v

for path in base-images/aws jenkins-agents/stock jenkins-agents/gpu; do
    packer init "$path"
done
PKR_VAR_image_prefix=ci-base packer validate base-images/aws
export PKR_VAR_source_buildtime="$PKR_VAR_buildtime"
export PKR_VAR_source_image_family=ci-base PKR_VAR_image_prefix=jenkins-stock-agent
packer validate jenkins-agents/stock
stock=$(packer console jenkins-agents/stock <<< 'jsonencode(local.cache_images)')
export PKR_VAR_source_image_family=jenkins-stock-agent PKR_VAR_image_prefix=jenkins-gpu-agent
export PKR_VAR_nvidia_driver_version=570
packer validate jenkins-agents/gpu
gpu=$(packer console jenkins-agents/gpu <<< 'jsonencode(local.cache_images)')

# Check the actual HCL expressions before allocating any builders.
python3 -IB - "$stock" "$gpu" <<'PYTHON'
import json
import sys
from pathlib import Path

stock, gpu = map(json.loads, sys.argv[1:])
catalog = json.loads(Path("../terraform/fleet/catalog.json").read_text())
if not gpu or stock["amd64"] != gpu or not stock["arm64"]:
    sys.exit("The stock and GPU cache manifests disagree")
for name, stage in catalog["stages"].items():
    arch = "arm64" if stage["label"].startswith("ARM") else "amd64"
    repo = stage["repository"]
    ref = repo.removeprefix("docker-hub/") + "@" + catalog["images"][repo]
    if ref not in stock[arch]:
        sys.exit(f"Missing {arch} cache entry for {name}")
print("PASS Packer cache for all TVM and TIRX stages")
PYTHON
