packer {
  required_plugins {
    amazon = {
      version = "= 1.8.4"
      source  = "github.com/hashicorp/amazon"
    }
  }
}

# The workflow supplies the same timestamp for all three builds. For standalone
# builds, retain family lookup unless an exact parent build was specified.
variable "source_buildtime" {
  type    = string
  default = "*"
}

locals {
  catalog = jsondecode(file("../../../terraform/fleet/catalog.json"))
  cache_id = sha256(jsonencode(local.catalog.images))
  cache_images = distinct([
    for stage in local.catalog.stages :
    "${replace(stage.repository, "docker-hub/", "")}@${local.catalog.images[stage.repository]}"
    if stage.label != "ARM-GRAVITON3"
  ])
}

variable "buildtime" {
    default = "{{isotime \"200601021504\"}}"
}

source "amazon-ebs" "jenkins_gpu_image" {
  # Allow the same snapshot time as the stock image with its Docker cache.
  aws_polling {
    delay_seconds = 15
    max_attempts  = 480
  }
  instance_type        = "g4dn.xlarge"
  communicator        = "ssh"
  temporary_security_group_source_public_ip = true
  ami_name          = "${var.image_prefix}-x64-v${var.buildtime}"
  tags = {
    image_family = "${var.image_prefix}-x64"
    tvm_cache = local.cache_id
  }
  launch_block_device_mappings {
    device_name = "/dev/sda1"
    # Match the stock AMI root volume.
    volume_size = 100
    volume_type = "gp3"
    encrypted             = true
    delete_on_termination = true
  }
  source_ami_filter {
    filters = {
    virtualization-type = "hvm"
    "tag:image_family" = "${var.source_image_family}-x64"
    name = "${var.source_image_family}-x64-v${var.source_buildtime}"
    "tag:tvm_cache" = local.cache_id
    root-device-type = "ebs"
    }
    owners = ["self"]
    most_recent = true
  }
  ssh_username = "ubuntu"
  region = "us-west-2"
}

build {
  sources = ["source.amazon-ebs.jenkins_gpu_image"]

  provisioner "shell" {
    execute_command = "echo 'ubuntu' | {{.Vars}} sudo -S -E bash '{{.Path}}'"
    inline = [
      "while [ ! -f /var/lib/cloud/instance/boot-finished ]; do echo 'Waiting for cloud-init...'; sleep 1; done"
    ]
  }

  provisioner "shell" {
    environment_vars = [
      "NVIDIA_DRIVER_VERSION=${var.nvidia_driver_version}"
    ]
    execute_command = "echo 'ubuntu' | {{.Vars}} sudo -S -E bash '{{.Path}}'"
    scripts = ["${path.root}/../../scripts/nvidia-drivers.sh", "${path.root}/vulkan-setup.sh"]
  }

  provisioner "shell" {
    execute_command = "echo 'ubuntu' | {{.Vars}} sudo -S -E bash '{{.Path}}'"
    inline = [
      "set -eu",
      "systemctl restart docker"
    ]
  }

  provisioner "shell" {
    environment_vars = ["DOCKER_CACHE_IMAGES=${join(" ", local.cache_images)}"]
    execute_command = "{{.Vars}} sudo -E bash '{{.Path}}'"
    scripts = ["${path.root}/../../scripts/verify-docker-cache.sh"]
  }
}
