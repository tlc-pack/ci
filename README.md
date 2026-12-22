# TVM Upstream CI

This repository holds the configuration as code for the CI of the upstream TVM project hosted on [GitHub](https://github.com/apache/tvm). Specifically, this repository currently handles configuration of a public Jenkins instance, as well as a dedicated set of worker nodes--this Jenkins instance is located at [https://ci.tlcpack.ai](https://ci.tlcpack.ai)

For issues and bug reports, please send them to https://github.com/apache/tvm/issues instead of this repo.

See the [TVM and TIRX fleet runbook](terraform/README.md) to verify a checkout, adopt
existing AWS resources, deploy Jenkins, and troubleshoot worker provisioning.

## CI Diagram

This details the individual parts that interact in TVM's CI. For details on operations, see https://github.com/tlc-pack/ci.

```mermaid
graph TD
    Commit --> GitHub
    GitHub --> |`push` webhook| WebhookServer(Webhook Server)
    JobExecutor(Job Executor)
    WebhookServer --> JobExecutor
    JobExecutor -->  EC2Fleet(EC2 Fleet Plugin)
    EC2Fleet --> |capacity request| EC2(EC2 Autoscaler)
    JobExecutor --> WorkerEC2Instance
    Docker --> |build cache, artifacts| S3
    WorkerEC2Instance --> Docker
    Docker --> |docker pull| G(Docker Hub)
    Docker --> |docker push / pull| ECR
    Docker --> |Execute jobs| CIScripts(CI Scripts)
    RepoCITerraform(ci-terraform repo) --> |terraform| ECR
    RepoCITerraform(ci-terraform repo) --> |terraform| EC2
    RepoCITerraform(ci-terraform repo) --> |terraform| S3
    RepoCI(ci repo) --> |configuration via Ansible| WorkerEC2Instance
    RepoCIPacker(ci-packer) --> |AMIs| EC2
    Monitoring_Scrapers(Jenkins Scraper) --> Monitoring_DB(Postrgres)
    Grafana --> Monitoring_DB
    GitHub --> Windows
    GitHub --> MacOS

    Developers --> |check PR status|JenkinsUI(Jenkins Web UI)
    Monitoring_Scrapers --> |fetch job data| JenkinsUI
    Developers --> |git push| Commit
    Developers --> |create PR| GitHub

    subgraph Jenkins Head Node
        WebhookServer
        JobExecutor
        EC2Fleet
        JenkinsUI
    end

    subgraph GitHub Actions
        Windows
        MacOS
    end

    subgraph Configuration / Terraform
        RepoCITerraform
        RepoCI
        RepoCIPacker
    end

    subgraph Monitoring
        Monitoring_DB
        Grafana
        Monitoring_Scrapers
    end

    subgraph AWS
        subgraph Jenkins Workers
            WorkerEC2Instance(Worker EC2 Instance)
            subgraph "Worker EC2 Instance"
                Docker
                CIScripts
            end
        end
        EC2
        ECR
        S3
    end

```

## Repository Layout

* [`jenkins`](./jenkins) - configuration for the Jenkins head node
* [`terraform`](./terraform) - Terraform code to provision CI resources in AWS
* [`packer`](./packer) - Packer configurations for AWS AMIs


## Updating CI

| Change | Procedure | Controller impact |
| --- | --- | --- |
| Worker AMIs or cached layers | [Build images](packer/README.md), merge the AMI IDs, then [plan and apply with `worker-amis`](terraform/README.md#refresh-worker-amis-with-the-installed-controller) | Live update |
| Fleet hook or trusted stage configuration | [Apply fleet configuration](terraform/README.md#full-fleet-configuration-changes) | Restart if the configuration changes |
| Jenkins core, plugins or controller image | [Deploy the controller](terraform/README.md#deploy-a-controller-image) | Scheduled maintenance |

Announce controller maintenance in advance. Record in-flight builds and queue
holds, let builds finish, and check for missed triggers or duplicate jobs after
startup. Reconcile affected jobs individually before retrying them.

## Working on Jenkins

The [production jobs](jenkins/jenkins-jobs/prod) use trusted base-branch
pipeline files for fork PRs. Keep fork trust set to `nobody`. For a trusted
pipeline or helper change, review the [stage catalog](terraform/fleet/catalog.json)
alongside the source and [verify the fleet](terraform/README.md#verify-changes)
before deployment.

## Monitoring

Dashboards of CI data can be found:
* within Jenkins at https://ci.tlcpack.ai/monitoring (HTTP / JVM stats)
* at https://monitoring.tlcpack.ai (job status, worker status)

## Troubleshooting Jenkins

- For long waits in the Jenkins build queue, [check fleet demand, holds and stage assignment](terraform/README.md#if-a-job-waits) before changing capacity.

- If Jenkins is slow or unresponsive, SSH into the head node and restart Jenkins manually via:

    ```bash
    sudo systemctl restart jenkins
    ```
- If Jenkins nodes are running out of disk, SSH into the node and check what is taking up disk space. The limits in Terraform may need to be changed but should be kept as low as possible.
