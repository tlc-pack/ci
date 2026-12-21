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
  # x86 stock also supplies the GPU AMI. Pull from the public origin by the
  # same OCI digest that Jenkins uses through the private ECR cache.
  cache_images = {
    for arch in ["arm64", "amd64"] : arch => distinct([
      for stage in local.catalog.stages :
      "${replace(stage.repository, "docker-hub/", "")}@${local.catalog.images[stage.repository]}"
      if (stage.label == "ARM-GRAVITON3") == (arch == "arm64")
    ])
  }
}

variable "buildtime" {
    default = "{{isotime \"200601021504\"}}"
}

source "amazon-ebs" "jenkins_stock_image" {
  # Snapshotting the preloaded Docker layers can exceed the 30-minute AMI wait.
  aws_polling {
    delay_seconds = 15
    max_attempts  = 480
  }
  communicator        = "ssh"
  temporary_security_group_source_public_ip = true
  ami_name          = "${var.image_prefix}-x64-v${var.buildtime}"
  tags = {
    image_family = "${var.image_prefix}-x64"
    tvm_cache = local.cache_id
  }
  # Allow room for CUDA image extraction.
  instance_type        = "t3.large"
  launch_block_device_mappings {
    device_name           = "/dev/sda1"
    volume_size           = 100
    volume_type           = "gp3"
    encrypted             = true
    delete_on_termination = true
  }
  source_ami_filter {
    filters = {
    virtualization-type = "hvm"
    "tag:image_family" = "${var.source_image_family}-x64"
    name = "${var.source_image_family}-x64-v${var.source_buildtime}"
    root-device-type = "ebs"
    }
    owners = ["self"]
    most_recent = true
  }
  ssh_username = "ubuntu"
  region = "us-west-2"
}

source "amazon-ebs" "jenkins_stock_image_arm" {
  aws_polling {
    delay_seconds = 15
    max_attempts  = 480
  }
  communicator        = "ssh"
  temporary_security_group_source_public_ip = true
  ami_name          = "${var.image_prefix}-arm-v${var.buildtime}"
  tags = {
    image_family = "${var.image_prefix}-arm"
    tvm_cache = local.cache_id
  }
  instance_type        = "m6g.medium"
  launch_block_device_mappings {
    device_name           = "/dev/sda1"
    volume_size           = 100
    volume_type           = "gp3"
    encrypted             = true
    delete_on_termination = true
  }
  source_ami_filter {
    filters = {
    virtualization-type = "hvm"
    "tag:image_family" = "${var.source_image_family}-arm"
    name = "${var.source_image_family}-arm-v${var.source_buildtime}"
    root-device-type = "ebs"
    }
    owners = ["self"]
    most_recent = true
  }
  ssh_username = "ubuntu"
  region = "us-west-2"
}

build {
  sources = ["source.amazon-ebs.jenkins_stock_image", "source.amazon-ebs.jenkins_stock_image_arm"]

  provisioner "file" {
    source      = "${path.root}/../../scripts/jenkins-docker-cleanup.sh"
    destination = "/tmp/jenkins-docker-cleanup.sh"
  }

  provisioner "shell" {
    execute_command = "echo 'ubuntu' | {{.Vars}} sudo -S -E bash '{{.Path}}'"
    inline = [
      "while [ ! -f /var/lib/cloud/instance/boot-finished ]; do echo 'Waiting for cloud-init...'; sleep 1; done"
    ]
  }

  provisioner "shell" {
    only = ["amazon-ebs.jenkins_stock_image"]
    execute_command = "echo 'ubuntu' | {{.Vars}} sudo -S -E bash '{{.Path}}'"

    environment_vars = [
      "DEBIAN_FRONTEND=noninteractive"
    ]

    scripts = [
      "${path.root}/install-docker.sh",
    ]
  }

  provisioner "shell" {
    only = ["amazon-ebs.jenkins_stock_image_arm"]
    execute_command = "echo 'ubuntu' | {{.Vars}} sudo -S -E bash '{{.Path}}'"

    environment_vars = [
      "DEBIAN_FRONTEND=noninteractive"
    ]

    scripts = [
      "${path.root}/install-docker-arm.sh",
    ]
  }

  provisioner "shell" {
    execute_command = "echo 'ubuntu' | {{.Vars}} sudo -S -E bash '{{.Path}}'"

    environment_vars = [
      "DEBIAN_FRONTEND=noninteractive"
    ]

    scripts = [
      "${path.root}/configure-jenkins.sh",
    ]
  }

  provisioner "shell" {
    execute_command = "echo 'ubuntu' | {{.Vars}} sudo -S -E bash '{{.Path}}'"
    environment_vars = [
      "DOCKER_CACHE_IMAGES=${join(" ", local.cache_images[source.name == "jenkins_stock_image_arm" ? "arm64" : "amd64"])}"
    ]
    scripts = [
      "${path.root}/../../scripts/preload-docker-images.sh",
      "${path.root}/../../scripts/verify-docker-cache.sh"
    ]
  }
}
