// Offline mock of a complete boot, assignment and consumption. No network calls.
def cl = new GroovyClassLoader(this.class.classLoader)
def add = { cl.parseClass(it) }
add('''package hudson.model
class Node {enum Mode {EXCLUSIVE}}
class Queue { static class BuildableItem {long id;def task,assignedLabel} }
class Computer {def node,delegatedLauncher,channel,online=true,idle=true,acceptingTasks=true}
class TaskListener {}
''')
add('''package hudson.model.queue
abstract class CauseOfBlockage {abstract String getShortDescription()}
class QueueTaskDispatcher {
    static def list=[]
    static def all(){list}
    CauseOfBlockage canTake(hudson.model.Node n,hudson.model.Queue.BuildableItem i){null}
}''')
add('''package hudson.slaves
class ComputerListener {
    static def hook
    void preLaunch(hudson.model.Computer c,hudson.model.TaskListener t){}
    void register(){hook=this}
}''')
add('''package hudson
class AbortException extends IOException {AbortException(String reason){super(reason)}}
class FilePath {
    String path
    def channel
    FilePath(def c,String p){channel=c;path=p}
    boolean isDirectory(){path=='/run/tvm-stage'}
    String readLink(){null}
    boolean exists(){channel.containsKey(path)}
    void chmod(int mode){assert mode==384}
    void renameTo(def p){channel[p.path]=channel.remove(path)}
    def child(String n){new FilePath(channel,path+'/'+n)}
    void write(String text,String encoding){assert encoding=='UTF-8';channel[path]=text}
}
''')
add('''package hudson.plugins.sshslaves.verifiers
class ManuallyProvidedKeyVerificationStrategy {
    ManuallyProvidedKeyVerificationStrategy(String k) { assert k.startsWith("ssh-ed25519 ") }
}''')
add('''package hudson.plugins.sshslaves
class SSHLauncher {
    def credentialsId="jenkins", port=22, host="10.100.1.4"
    def prefixStartSlaveCmd="exit 73 && ", sshHostKeyVerificationStrategy
}''')
add('package jenkins.model; class Jenkins {static def instance; static def get(){instance}}')
add('package jenkins.scm.api; class SCMRevisionAction {}')
add('package org.jenkinsci.plugins.workflow.actions; class LabelAction {}; class ThreadNameAction {}')
add('''package org.jenkinsci.plugins.workflow.support.steps
class ExecutorStepExecution {
    static class PlaceholderTask { def node; def ownerExecutable }
}''')
add('''package jenkins.util
class Timer {
    static def tick
    static def get(){new Timer()}
    def scheduleWithFixedDelay(def t,def a,def b,def u){tick=t}
}''')
add('''package com.amazon.jenkins.ec2fleet
class EC2FleetNode extends hudson.model.Node {
    def cloudName,nodeName,labelString,comp
    def mode=hudson.model.Node.Mode.EXCLUSIVE,maxTotalUses=1,numExecutors=1,usesRemaining=1
    def toComputer(){comp}
}''')
add('''package com.amazonaws.services.ec2.model
class DescribeInstancesRequest {def withInstanceIds(String id){this}}
class GetConsoleOutputRequest {def withInstanceId(String id){this};def withLatest(boolean v){assert v;this}}
''')
add('''package com.amazonaws.services.securitytoken.model
class AssumeRoleRequest {
    def withRoleArn(String r){assert r.endsWith('role/tvm-ci-stage-3020');this}
    def withRoleSessionName(String r){assert r.startsWith('tvm-476-');this}
    def withDurationSeconds(int t){assert t==3600;this}
    def withPolicy(String p){assert p.contains('tvm/PR-22222/4/cpu/dist/');this}
    def withTags(def tags){assert tags.size()==2;this}
}
class Tag {def withKey(String v){this};def withValue(String v){this}}
''')
def service = { pkg, name->
    add('package com.amazonaws.services.'+pkg+'; class '+name+''' {
      static def mock
      static def standard(){new '''+name+'''()}
      def withRegion(String v){assert v=='us-west-2';this}
      def build(){mock}
    }''')
    cl.loadClass('com.amazonaws.services.' + pkg + '.' + name)
}
def ec2 = service('ec2', 'AmazonEC2ClientBuilder')
def sts = service('securitytoken', 'AWSSecurityTokenServiceClientBuilder')
def count = 0
sts.mock = new Expando(assumeRole: { req ->
    count++
    [credentials:[accessKeyId:'test', secretAccessKey:'fixture', sessionToken:'example']]
})
// Substitute fixture hashes only in the in-memory test copy of the rendered hook.
def script = new File(args[0]).text
def encoded = (script =~ /new String\('([A-Za-z0-9+\/=]+)'\.decodeBase64/)[0][1]
def cfg = new groovy.json.JsonSlurperClassic().parseText(new String(encoded.decodeBase64(), 'UTF-8'))
def sha = { String v->java.security.MessageDigest.getInstance('SHA-256').digest(v.bytes).encodeHex().toString() }
cfg.files.keySet().each { cfg.files[it] = sha(it) }
cfg.helpers.keySet().each { cfg.helpers[it] = sha(it + '-helper') }
script = script.replace(encoded, groovy.json.JsonOutput.toJson(cfg).bytes.encodeBase64().toString())
def cause = cl.parseClass('package jenkins.branch; class BranchEventCause {}').newInstance()
def taskClass = cl.loadClass('org.jenkinsci.plugins.workflow.support.steps.ExecutorStepExecution$PlaceholderTask')
def itemClass = cl.loadClass('hudson.model.Queue$BuildableItem')
def make = { row, branch, suffix, number->
    def repo = row.job == 'tvm-tirx' ? 'tvm-tirx' : 'tvm'
    def scm = new Expando(id:'gh', repoOwner:'apache', repository:repo, apiUri:'https://api.github.com')
    def rev = new Expando(head:new Expando(name:branch, target:[name:'main'], isMerge: { false }),
        pullHash:'b' * 40,baseHash:'a' * 40,hash:cfg.docsFirstRevision)
    def run = new Expando(
        parent:[fullName:row.job + '/' + branch, lastBuild:[number:number], parent:[sources:[[source:scm]]]],
        causes:[cause],number:number,result:null,isBuilding: { true },startTimeInMillis:13000L,
        getAction: { c->[revision:rev, sourceId:'gh'] },
        execution:[script:row.job, loadedScripts:[helper:repo + '-helper']])
    def blocks = row.threads.collect { t ->
        new Expando(getAction: { c ->
            c.simpleName == 'ThreadNameAction' ? [threadName:t] : [displayName:'Branch']
        })
    }
    blocks.add(new Expando(getAction: { c->c.simpleName == 'ThreadNameAction' ? null : [displayName:row.stage] }))
    def item = itemClass.newInstance(id:476L, task:taskClass.newInstance(), assignedLabel:[name:row.label + suffix])
    item.task.node = new Expando(execution:[owner:[executable:run]], enclosingBlocks:blocks)
    item.task.ownerExecutable = run
    item
}

def iid = 'i-123456789abcdef01'
def cloud = cfg.groups.find { n, g->g.label == 'CPU-SPOT' }.key
def group = cfg.groups[cloud]
def inst = new Expando(instanceId:iid, imageId:group.ami, state:[name:'running'],
    tags:[[key:'aws:autoscaling:groupName', value:cloud], [key:'aws:ec2launchtemplate:id', value:group.template],
          [key:'aws:ec2launchtemplate:version', value:group.version.toString()]],
    privateIpAddress:'10.100.1.4',vpcId:cfg.vpc,subnetId:cfg.subnets[0],
    securityGroups:[[groupId:cfg.sg]],iamInstanceProfile:[arn:cfg.profile],
    metadataOptions:[httpTokens:'required', httpPutResponseHopLimit:1, httpProtocolIpv6:'disabled'])
def console = 'TVM-FLEET-3020 READY-AAAAC3NzaC1lZDI1NTE5AAAAI' + 'a' * 43
ec2.mock = new Expando(describeInstances: { r->[reservations:[[ownerId:'477529581014', instances:[inst]]]] },
    getConsoleOutput: { r->[output:console.bytes.encodeBase64().toString()] })
def node = cl.loadClass('com.amazon.jenkins.ec2fleet.EC2FleetNode').newInstance(
    cloudName:cloud, nodeName:iid, labelString:'CPU-SPOT')
def ssh = cl.loadClass('hudson.plugins.sshslaves.SSHLauncher').newInstance()
def channel = [mock:true]
def comp = cl.loadClass('hudson.model.Computer').newInstance(node:node, delegatedLauncher:ssh, channel:channel)
node.comp = comp
def item = make(cfg.catalog['cpu.build'], 'PR-22222', '-SPOT', 4)
item.task.ownerExecutable.result = 'SUCCESS'
def queue = new Expando(items:[item], scheduleMaintenance: { })
cl.loadClass('jenkins.model.Jenkins').instance = new Expando(
    getNode: { id -> node }, queue:queue, isQuietingDown: { false })
cl.parseClass(script).newInstance().run()
def boot = cl.loadClass('hudson.slaves.ComputerListener').hook
def gate = cl.loadClass('hudson.model.queue.QueueTaskDispatcher').list.first()
def tick = cl.loadClass('jenkins.util.Timer').tick
assert gate.canTake(node, item)
inst.publicIpAddress = '192.0.2.10'
try {
    boot.preLaunch(comp, null)
    assert false
} catch (IOException expected) {
    // Public workers must be rejected before a session is issued.
    assert count == 0
}
tick.run()
assert count == 0 && channel.size() == 1
inst.publicIpAddress = null
boot.preLaunch(comp, null)
assert ssh.sshHostKeyVerificationStrategy && ssh.prefixStartSlaveCmd.contains('AWS_SHARED_CREDENTIALS_FILE')
tick.run()
assert !gate.canTake(node, item) && count == 1 && channel.size() == 4
assert channel['/run/tvm-stage/credentials'].contains('aws_session_token=example')
item.id = 477L
assert gate.canTake(node, item)
item.id = 476L
node.usesRemaining = 0
assert gate.canTake(node, item)
tick.run()
assert count == 1
println 'PASS boot, key pin, single assignment and reuse rejection'

def router = cl.loadClass('FleetRoutes3020')
cfg.acceptAfter = 12345L
int total = 0
cfg.catalog.each { kind, row->
    ['main', 'PR-9999'].each { branch->
        ['', '-SPOT'].each { suffix->
            def entry = make(row, branch, suffix, 12)
            def run = entry.task.ownerExecutable
            def route = router.identify(entry, cfg)
            assert route && route.kind == kind && route.label == row.label + suffix
            assert route.root == (row.job == 'tvm-tirx' ? 'tvm/tvm-tirx/' : 'tvm/') + branch + '/12'
            assert route.policy.size() <= 2048 && !route.policy.contains('__ROOT__')
            run.result = 'SUCCESS'
            assert route == router.identify(entry, cfg)
            run.result = 'FAILURE'
            assert !router.identify(entry, cfg)
            run.result = null
            run.startTimeInMillis = 0
            assert !router.identify(entry, cfg)
            run.startTimeInMillis = 13000L
            run.execution.script = 'modified'
            assert !router.identify(entry, cfg)
            run.execution.script = row.job
            run.execution.loadedScripts.helper = 'modified'
            assert !router.identify(entry, cfg)
            assert !router.identify(make(row, 'PR-21219', suffix, 12), cfg)
            total++
        }
    }
}
assert total == 52
def docs = [job:'tvm-tirx', label:'CPU', stage:'Deploy Docs', threads:[]]
def deploy = { branch, n->make(docs, branch, '', n) }
def first = cfg.docsFirstBuild
def current = deploy('main', first)
def route = router.identify(current, cfg)
assert route.kind == 'tirx.deploy' && route.root == 'tvm/tvm-tirx/main/' + first
def policy = new groovy.json.JsonSlurperClassic().parseText(route.policy)
def allows = policy.Statement.findAll { it.Effect == 'Allow' }
assert allows*.Action == ['s3:ListBucket', 's3:GetObject']
assert allows[1].Resource == cfg.bucket + '/' + route.root + '/docs/docs.tgz'
assert !router.identify(deploy('PR-290', first), cfg)
assert !router.identify(deploy('main', first - 1), cfg)
assert router.identify(deploy('main', first + 1), cfg)
current.task.ownerExecutable.getAction(null).revision.hash = 'f' * 40
assert !router.identify(current, cfg)
current = deploy('main', first)
current.task.ownerExecutable.causes = []
assert !router.identify(current, cfg)
def tvmDocs = [job:'tvm-gpu', label:'CPU', stage:'Deploy', threads:['Deploy Docs']]
current = make(tvmDocs, 'main', '', 5387)
route = router.identify(current, cfg)
assert route.kind == 'tvm.deploy' && route.root == 'tvm/main/5387'
policy = new groovy.json.JsonSlurperClassic().parseText(route.policy)
allows = policy.Statement.findAll { it.Effect == 'Allow' }
assert allows*.Action == ['s3:GetObject']
assert allows[0].Resource == cfg.bucket + '/tvm/main/5387/docs/docs.tgz'
assert !router.identify(make(tvmDocs, 'PR-21263', '', 5387), cfg)
assert !router.identify(make(tvmDocs, 'main', '-SPOT', 5387), cfg)
assert !router.identify(make(tvmDocs + [threads:['other']], 'main', '', 5387), cfg)
assert !router.identify(make(tvmDocs + [job:'tvm-tirx'], 'main', '', 5387), cfg)
current.task.ownerExecutable.causes = []
assert !router.identify(current, cfg)
println "PASS $total build and test routes, retries, main-only TVM and TIRX docs and negative cases"
