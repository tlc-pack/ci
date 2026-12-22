# Build Jenkins worker AMIs

The stock amd64 image caches the CPU, GPU, WASM and TIRX manylinux images.
Stock arm64 caches the ARM and TIRX manylinux images. GPU workers inherit the
amd64 cache and verify it again after the NVIDIA runtime starts. TIRX EXTRA
uses the same GPU toolchain image as TVM, on an amd64 CPU worker.

Packer reads the same [digest catalog](../terraform/fleet/catalog.json) as
Terraform. It pulls each public image by digest for the native architecture,
runs a network-disabled smoke test and creates a stopped container to retain
the layers. The hourly cleanup preserves those containers. Jenkins still
authenticates and pulls through ECR on each build. Matching local layers can
be reused across registries. A changed digest can require new layers.

## Build with GitHub Actions

Use the [packer workflow](../.github/workflows/packer_build.yml) in `tlc-pack/ci`.
It runs on Sundays at 00:00 UTC and on pushes to main that change Packer files (excluding this README)
or `terraform/fleet/catalog.json`. Check for an active or completed run for
your revision before starting one manually.

Stock and GPU builders allow up to two hours for each AMI to become available.
Large Docker caches can make the first snapshot slow. If Packer times out in
`ImageAvailable`, record the AMI ID and check its state and tags in EC2.
An ID alone does not confirm that Packer finished tagging the image. If any
worker family is missing or incomplete, run a fresh build with
`existing_build` blank. Use the automatic main build if one is already running.

1. For a manual build, select **Actions → packer → Run workflow → main**.
   Leave **existing_build** blank. The workflow uses the existing
   `PACKER_AWS_ACCESS_KEY_ID` and `PACKER_AWS_SECRET_ACCESS_KEY` secrets.
   Packer and the AWS CLI use the same AWS environment variables.
   A build creates billable EC2 instances, volumes, snapshots and private AMIs
   in us-west-2. The summary records the 14-digit UTC build ID.
2. The workflow builds base, stock and GPU images in order. It checks the
   three worker AMIs against the catalog and produces a Terraform patch in
   the summary and as an artifact. If image creation succeeded but the
   lookup failed, enter that build ID in **existing_build** to regenerate
   the patch without another build. Already pinned images need no patch.
3. Download and unpack the artifact. From the repository root, run
   `git apply --check /path/to/fleet-amis-ID.patch` and then
   `git apply /path/to/fleet-amis-ID.patch` with the actual filename.
   Review the three AMI IDs in `terraform/vars/tvm-ci-prod.auto.tfvars`
   in a separate PR. Building images leaves running groups unchanged.
4. Follow the [live worker rollout](../terraform/README.md#refresh-worker-amis-with-the-installed-controller).
   Run **terraform apply** with scope **worker-amis** for both plan and apply.
   Leave the Jenkins controller running. Running builds finish on their original images.

For local template and cache tests run `packer/scripts/validate.sh` from
the repository root with Packer 1.16.3, Bash and Python 3.9+. This installs
the Amazon plugin without launching EC2 instances. Check the first fresh
worker's ECR pull logs and elapsed time to measure actual layer reuse.
