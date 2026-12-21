jenkins:
  clouds: 
  
  %{~ for name,attributes in fleet_attributes  ~}
  - ec2Fleet:
      addNodeOnlyIfRunning: false
      alwaysReconnect: false
      cloudStatusIntervalSec: 10
      computerConnector:
        sSHConnector:
          credentialsId: "jenkins"
          launchTimeoutSeconds: 60
          maxNumRetries: 10
          port: 22
%{ if contains(keys(stage_groups), name) ~}
          prefixStartSlaveCmd: "exit 73 && "
%{ endif ~}
          retryWaitTime: 15
          sshHostKeyVerificationStrategy: "nonVerifyingKeyVerificationStrategy"
      disableTaskResubmit: ${length(regexall("(?i)spot", name)) > 0 ? "true" : "false"}
      fleet: ${name}
      idleMinutes: 1
      initOnlineCheckIntervalSec: 15
      initOnlineTimeoutSec: 180
      labelString: "${attributes.labels}"
      maxSize: ${attributes.max_size}
      maxTotalUses: ${contains(keys(stage_groups), name) ? 1 : 10}
      minSize: ${attributes.min_size}
      name: "${name}"
      noDelayProvision: true
      numExecutors: 1
      oldId: "803939ae-c6f8-4c7a-8386-0d1a9af631ad"
      privateIpUsed: true
      region: "us-west-2"
      restrictUsage: ${contains(keys(stage_groups), name)}
      scaleExecutorsByWeight: false
  
  %{~ endfor ~}
