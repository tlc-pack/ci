// Offline mock of a complete boot, assignment and consumption. No network calls.
def cl = new GroovyClassLoader(this.class.classLoader)
def add = { cl.parseClass(it) }
add('''package hudson.model
class Node {enum Mode {EXCLUSIVE}}
interface Action {}
class Queue {
    interface Task {}
    static class Item { long id; def task,assignedLabel }
    static class BuildableItem extends Item {}
    abstract static class QueueDecisionHandler {
        static def list=[]
        static def all(){list}
        abstract boolean shouldSchedule(Task task, List<Action> actions)
    }
}
class Job implements Queue.Task { def name,parent }
class Computer {def node,delegatedLauncher,channel,online=true,idle=true,acceptingTasks=true,executors=[]}
class TaskListener {static def NULL=new TaskListener()}
''')
add('''package hudson.model.queue
abstract class CauseOfBlockage {abstract String getShortDescription()}
class QueueTaskDispatcher {
    static def list=[]
    static def all(){list}
    CauseOfBlockage canRun(hudson.model.Queue.Item i){null}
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
    static boolean failAfterDelivery
    static int sessionWrites
    String path
    def channel
    FilePath(def c,String p){channel=c;path=p}
    boolean isDirectory(){path=='/run/tvm-stage'}
    String readLink(){null}
    boolean exists(){channel.containsKey(path)}
    void chmod(int mode){assert mode==384}
    String getRemote(){path}
    String readToString(){channel[path]}
    void delete(){channel.remove(path)}
    def createTempFile(String p,String s){child(p+'fixture'+s)}
    void renameTo(def p){
        assert !p.exists()
        channel[p.path]=channel.remove(path)
        if(failAfterDelivery) throw new IOException("delivery interrupted")
    }
    def createLauncher(def listener){this}
    def launch(){this}
    def cmds(String... args){
        assert args.toList()==['/usr/bin/mv','-fT','--',path+'/session-fixture.tmp',path+'/credentials']
        assert channel[args[3]] && channel[args[4]]
        channel[args[4]]=channel.remove(args[3])
        this
    }
    def quiet(boolean value){assert value;this}
    int join(){0}
    def child(String n){new FilePath(channel,path+'/'+n)}
    void write(String text,String encoding){
        assert encoding=='UTF-8'
        if(path.endsWith('.tmp')) sessionWrites++
        channel[path]=text
    }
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
add('package jenkins.scm.api.mixin; class ChangeRequestSCMHead {String name,id; def target}')
add('package org.jenkinsci.plugins.workflow.actions; class LabelAction {}; class ThreadNameAction {}')
add('''package org.jenkinsci.plugins.workflow.support.steps
class ExecutorStepExecution {
    static class PlaceholderTask implements hudson.model.Queue.Task {
        def node, ownerExecutable
        def getOwnerTask() { ownerExecutable?.parent }
    }
}''')
add('''package jenkins.util
class Timer {
    static long now=1000000L
    static def tick
    static def get(){new Timer()}
    def scheduleWithFixedDelay(def t,def a,def b,def u){
        assert b==5L && tick==null
        tick=t
    }
}''')
add('''package com.amazon.jenkins.ec2fleet
class EC2FleetNode extends hudson.model.Node {
    def cloudName,nodeName,labelString,comp
    def mode=hudson.model.Node.Mode.EXCLUSIVE,maxTotalUses=1,numExecutors=1,usesRemaining=1
    def toComputer(){comp}
    void decrementUsesRemaining(){assert usesRemaining==1;usesRemaining--}
}''')
add('''package com.amazonaws.services.ec2.model
class DescribeInstancesRequest {def withInstanceIds(String id){this}}
class DescribeLaunchTemplateVersionsRequest {
    String template
    def version
    def withLaunchTemplateId(String id){template=id;this}
    def withVersions(Collection versions){assert versions.size()==1;version=versions.first();this}
}
class GetConsoleOutputRequest {def withInstanceId(String id){this};def withLatest(boolean v){assert v;this}}
''')
add('''package com.amazonaws.services.securitytoken.model
class AssumeRoleRequest {
    String policy
    Map tags
    def withRoleArn(String r){assert r.endsWith('role/tvm-ci-stage-3020');this}
    def withRoleSessionName(String r){assert r.startsWith('tvm-476-');this}
    def withDurationSeconds(int t){assert t==3600;this}
    def withPolicy(String p){assert p.contains('tvm/PR-22222/4/cpu/dist/');policy=p;this}
    def withTags(def t){tags=t.collectEntries{[(it.key):it.value]};this}
}
class Tag {String key,value;def withKey(String v){key=v;this};def withValue(String v){value=v;this}}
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
add('''package com.amazonaws.services.autoscaling.model
class DescribeAutoScalingGroupsRequest {
    def withAutoScalingGroupNames(Collection names){assert names.size()==6;this}
}''')
def scaling = service('autoscaling','AmazonAutoScalingClientBuilder')
def clock = cl.loadClass('jenkins.util.Timer')
def filePath = cl.loadClass('hudson.FilePath')
def count = 0
def failSts = true
def scope
def duringRequest = {}
sts.mock = new Expando(assumeRole: { req ->
    count++
    if (failSts) {
        throw new IOException('STS temporarily unavailable')
    }
    assert req.tags == [TvmStage:'cpu.build', TvmRun:'tvm/PR-22222/4']
    if (!scope) {
        scope = req.policy
    }
    assert req.policy == scope
    duringRequest()
    [credentials:[accessKeyId:'test', secretAccessKey:'fixture', sessionToken:'example'+count,
                  expiration:[time:clock.now + 3600000L]]]
})
// Use fixture hashes and a controllable clock only in the in-memory test copy.
def script = new File(args[0]).text.replace('System.currentTimeMillis()', 'jenkins.util.Timer.now')
def encoded = (script =~ /new String\('([A-Za-z0-9+\/=]+)'\.decodeBase64/)[0][1]
def cfg = new groovy.json.JsonSlurperClassic().parseText(new String(encoded.decodeBase64(), 'UTF-8'))
def sha = { String v->java.security.MessageDigest.getInstance('SHA-256').digest(v.bytes).encodeHex().toString() }
assert !cfg.containsKey('sourceSha256') && cfg.groups.values().every { it.keySet()==['template','label'].toSet() }
cfg.bootSha256 = sha('worker-startup')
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
def image = { version -> 'ami-' + version.toString().padLeft(17,'0') }
def inst = new Expando(instanceId:iid, imageId:image(12), state:[name:'running'],
    tags:[[key:'aws:autoscaling:groupName', value:cloud], [key:'aws:ec2launchtemplate:id', value:group.template],
          [key:'aws:ec2launchtemplate:version', value:'12']],
    privateIpAddress:'10.100.1.4',vpcId:cfg.vpc,subnetId:cfg.subnets[0],
    securityGroups:[[groupId:cfg.sg]],iamInstanceProfile:[arn:cfg.profile],
    metadataOptions:[httpTokens:'required', httpPutResponseHopLimit:1, httpProtocolIpv6:'disabled'])
def console = 'TVM-FLEET-3020 READY-AAAAC3NzaC1lZDI1NTE5AAAAI' + 'a' * 43
ec2.mock = new Expando(describeInstances: { r->[reservations:[[ownerId:'477529581014', instances:[inst]]]] },
    getConsoleOutput: { r->[output:console.bytes.encodeBase64().toString()] })
def node = cl.loadClass('com.amazon.jenkins.ec2fleet.EC2FleetNode').newInstance(
    cloudName:cloud, nodeName:iid, labelString:'CPU-SPOT')
def ssh = cl.loadClass('hudson.plugins.sshslaves.SSHLauncher').newInstance()
def newChannel = { [mock:true] }
def channel = newChannel()
def comp = cl.loadClass('hudson.model.Computer').newInstance(node:node, delegatedLauncher:ssh, channel:channel)
node.comp = comp
def item = make(cfg.catalog['cpu.build'], 'PR-22222', '-SPOT', 4)
item.task.ownerExecutable.result = 'SUCCESS'
def cancelled = []
def queue = new Expando(items:[item], scheduleMaintenance: { },cancel:{ i -> cancelled.add(i) })
def nodes = [(iid):node]
def groups = cfg.groups.collectEntries { name, expected ->
    def spec = [launchTemplateId:expected.template,version:'12']
    def launch = [launchTemplateSpecification:spec,overrides:[[instanceType:'g5.8xlarge']]]
    [(name):[autoScalingGroupName:name,mixedInstancesPolicy:[launchTemplate:launch]]]
}
def asgReads = 0
def unavailable = true
def missing = false
def status = [lifecycleState:'InService',healthStatus:'Healthy']
scaling.mock = new Expando(describeAutoScalingGroups: { request ->
    asgReads++
    if (unavailable) { throw new IOException('AWS unavailable') }
    groups.each { name, asg ->
        asg.instances = nodes.values().findAll { it.cloudName==name && !missing }
            .collect { status + [instanceId:it.nodeName] }
    }
    [autoScalingGroups:groups.values().toList()]
})
def startup = 'worker-startup'
def reads = 0
ec2.mock.describeLaunchTemplateVersions = { request ->
    reads++
    def data = [imageId:image(request.version),userData:startup.bytes.encodeBase64().toString()]
    def version = [launchTemplateId:request.template,versionNumber:request.version.toLong(),launchTemplateData:data]
    [launchTemplateVersions:[version]]
}
cl.loadClass('jenkins.model.Jenkins').instance = new Expando(
    getNode: { id -> nodes[id] }, queue:queue, isQuietingDown: { false })
cl.parseClass(script).newInstance().run()
def boot = cl.loadClass('hudson.slaves.ComputerListener').hook
def dispatchers = cl.loadClass('hudson.model.queue.QueueTaskDispatcher').list
def gate = dispatchers.find { it.class.simpleName == 'FleetWorkerDispatcher' }
def targets = dispatchers.find { it.class.simpleName == 'TvmTargetDispatcher' }
def decision = cl.loadClass('hudson.model.Queue$QueueDecisionHandler').list.first()
def change = { id, target ->
    cl.loadClass('jenkins.scm.api.mixin.ChangeRequestSCMHead').newInstance(
        name:'PR-' + id, id:id, target:[name:target])
}
def targetJob = { parent, name, head ->
    def factory = new Expando(getBranch:{ job -> [head:head] })
    cl.loadClass('hudson.model.Job').newInstance(name:name,parent:[fullName:parent,projectFactory:factory])
}
def eligible = { job, head, expected ->
    def run = new Expando(parent:job, getAction:{ c -> [revision:[head:head]] })
    def task = taskClass.newInstance(ownerExecutable:run)
    def entry = itemClass.newInstance(task:task)
    assert decision.shouldSchedule(task,[]) == expected
    assert (targets.canRun(entry) == null) == expected
    assert (targets.canTake(null,entry) == null) == expected
}
def approvedHead = change('22222','main')
def stale = change('22222','before-tirx-split-off')
def mainHead = approvedHead.target
// New TVM multibranch jobs must be covered by the controller policy.
def configuredJobs = new File(new File(args[0]).parentFile, 'tvm-jobs.txt').readLines()
assert decision.JOBS == configuredJobs.toSet()
decision.JOBS.each { parent ->
    def job = targetJob(parent,approvedHead.name,approvedHead)
    assert decision.shouldSchedule(job,[])
    eligible(job,approvedHead,true)
    eligible(job,stale,false)
    eligible(job,null,false)
    def main = targetJob(parent,'main',mainHead)
    assert decision.shouldSchedule(main,[])
    eligible(main,mainHead,true)
    [stale,change('22222',null),change('21219','main'),change('21397','main'),
     change('21398','main'),[name:'PR-22222'],[name:'release']].each { head ->
        def denied = targetJob(parent,head.name,head)
        assert !decision.shouldSchedule(denied,[])
        eligible(denied,head,false)
    }
    assert !decision.shouldSchedule(targetJob(parent,'PR-22222',null),[])
    assert !decision.shouldSchedule(targetJob(parent,'PR-21398',approvedHead),[])
}
assert decision.shouldSchedule(targetJob('unrelated',stale.name,stale),[])
println 'PASS main-only TVM scheduling, held queue, retrigger and PR retarget checks'
def tick = cl.loadClass('jenkins.util.Timer').tick
def fleet = gate.fleet
def launch = groups[cloud].mixedInstancesPolicy.launchTemplate
def spec = launch.launchTemplateSpecification
def rejectLaunch = {
    try {
        boot.preLaunch(comp, null)
        assert false
    } catch (IOException expected) {
        assert !ssh.sshHostKeyVerificationStrategy && count == 0
    }
}
rejectLaunch()
unavailable = false
tick.run()
assert fleet.initialized && fleet.current(cloud,iid).ami==image(12) && reads==6
fleet.refresh()
assert reads==6
def refreshAndReject = { fleet.refresh(); rejectLaunch() }
for (def bad in ['\$Latest','\$Default','0','-1']) {
    spec.version = bad
    refreshAndReject()
}
spec.version = '12'
spec.launchTemplateId = 'lt-other'
refreshAndReject()
spec.launchTemplateId = group.template
launch.overrides[0].launchTemplateSpecification = [version:'12']
refreshAndReject()
launch.overrides[0].remove('launchTemplateSpecification')
startup = 'wrong'
refreshAndReject()
startup = 'worker-startup'
missing = true
refreshAndReject()
missing = false
fleet.refresh()
inst.imageId = image(99)
rejectLaunch()
inst.imageId = image(12)
println 'PASS missing membership, wrong AMI, invalid versions, overrides and startup script rejection'
def newWorker = { id ->
    inst.instanceId = id
    def worker = node.class.newInstance(cloudName:cloud,nodeName:id,labelString:'CPU-SPOT')
    nodes[id] = worker
    worker.comp = comp.class.newInstance(node:worker, delegatedLauncher:ssh.class.newInstance(), channel:newChannel())
    worker
}
def candidate = { id ->
    def worker = newWorker(id)
    boot.preLaunch(worker.comp,null)
    worker
}
def warm = candidate('i-123456789abcdef00')
queue.items = []
def idleReads = asgReads
tick.run()
assert asgReads == idleReads
queue.items = [item]
inst.instanceId = iid
def consoleOutput = ec2.mock.getConsoleOutput
ec2.mock.getConsoleOutput = { request -> spec.version = '13'; consoleOutput(request) }
rejectLaunch()
ec2.mock.getConsoleOutput = consoleOutput
tick.run()
assert count == 0 && warm.usesRemaining == 0 && !warm.comp.acceptingTasks && warm.comp.channel.size() == 1
assert node.usesRemaining == 0 && gate.canTake(node, item)
println 'PASS cold start, in-flight SSH verification and idle worker retirement'

// Roll back from 13 to 12. A worker from 13 is now stale even though its version is higher.
spec.version = '12'
fleet.refresh()
node = newWorker('i-123456789abcdef05')
comp = node.comp
ssh = comp.delegatedLauncher
inst.tags.last().value = '13'
inst.imageId = image(13)
rejectLaunch()
assert node.usesRemaining == 0 && !comp.acceptingTasks
node = newWorker('i-123456789abcdef06')
comp = node.comp
ssh = comp.delegatedLauncher
channel = comp.channel
inst.tags.last().value = '12'
inst.imageId = image(12)
assert fleet.current(cloud,node.nodeName)==null
println 'PASS AWS rollback and rejection of a superseded higher version'
inst.publicIpAddress = '192.0.2.10'
rejectLaunch()
tick.run()
assert count == 0 && channel.size() == 1
inst.publicIpAddress = null
status.lifecycleState = 'Pending'
fleet.refresh()
boot.preLaunch(comp, null)
assert ssh.sshHostKeyVerificationStrategy && ssh.prefixStartSlaveCmd.contains('AWS_SHARED_CREDENTIALS_FILE')
for (def state in ['Pending','Terminating','Standby']) {
    status.lifecycleState = state
    tick.run()
    assert count == 0 && gate.canTake(node,item)
}
status.lifecycleState = 'InService'
status.healthStatus = 'Unhealthy'
tick.run()
assert count == 0 && channel.size() == 1 && gate.canTake(node,item)
status.healthStatus = 'Healthy'
println 'PASS new assignments require a healthy in-service worker'
tick.run()
assert count == 1 && channel.size() == 1 && gate.canTake(node,item)
failSts = false
tick.run()
assert count == 1
clock.now += 30000L
filePath.failAfterDelivery = true
tick.run()
assert count == 2 && gate.canTake(node,item) && !comp.acceptingTasks && node.usesRemaining == 0
assert channel['/run/tvm-stage/claimed'] == '476' && channel['/run/tvm-stage/credentials']
filePath.failAfterDelivery = false
def original = node
node = candidate('i-123456789abcdef02')
comp = node.comp
channel = comp.channel
clock.now += 30000L
tick.run()
assert gate.canTake(original,item) && !gate.canTake(node,item) && count == 3 && channel.size() == 4
def credentials = '/run/tvm-stage/credentials'
assert channel[credentials].contains('aws_session_token=example3')
println 'PASS STS backoff, failed delivery retirement and reassignment to a fresh worker'
item.id = 477L
assert gate.canTake(node, item)
item.id = 476L
node.usesRemaining = 0
assert gate.canTake(node, item)
queue.items = []
comp.idle = false
comp.acceptingTasks = false
def unit = [work:item.task,context:[item:item]]
def executor = [currentExecutable:[parent:item.task],currentWorkUnit:unit]
comp.executors = [executor]
// Jenkins changes the running task label to the agent name.
item.assignedLabel = [name:node.nodeName]
spec.version = '13'
fleet.refresh()
assert fleet.current(cloud,node.nodeName).ami == image(13)
assert gate.canTake(node,item) && count == 3
inst.imageId = image(13)
inst.tags.last().value = '13'
clock.now += 49*60000L
tick.run()
assert count == 3
clock.now += 60000L
unit.context.item = [id:999L]
tick.run()
unit.context.item = item
executor.currentExecutable = [parent:new Object()]
tick.run()
executor.currentExecutable = [parent:item.task]
item.task.ownerExecutable.execution.script = 'modified'
tick.run()
item.task.ownerExecutable.execution.script = 'tvm-cpu'
assert count == 3
failSts = true
tick.run()
assert count == 4 && channel[credentials].contains('example3')
failSts = false
clock.now += 30000L
tick.run()
assert count == 5 && channel[credentials].contains('example5') && channel.size()==4
unavailable = true
fleet.refresh()
assert !fleet.current(cloud,node.nodeName)
clock.now += 50*60000L
tick.run()
unavailable = false
assert count == 6 && channel[credentials].contains('example6')
clock.now += 50*60000L
tick.run()
assert count == 7 && channel[credentials].contains('example7')
clock.now += 50*60000L
def writesBeforeCompletion = filePath.sessionWrites
duringRequest = { comp.executors = [] }
tick.run()
assert count == 8 && filePath.sessionWrites == writesBeforeCompletion
assert channel[credentials].contains('example7') && channel.size()==4
clock.now += 30000L
tick.run()
assert count == 8
comp.executors = [executor]
comp.channel = newChannel()
tick.run()
assert count == 8 && comp.channel.size()==1
println 'PASS renewal scope, task and channel binding, transient outage and completion during renewal'
println 'PASS boot, key pin, single assignment and reuse rejection'

def router = cl.loadClass('FleetStageRoutes')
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
            run.parent.lastBuild.number = 13
            if(branch == 'main') {
                assert router.identify(entry,cfg) == route
            } else {
                assert !router.identify(entry,cfg)
            }
            run.parent.lastBuild.number = 12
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
            if (row.job != 'tvm-tirx') {
                assert !router.identify(make(row, 'PR-21397', suffix, 12), cfg)
                assert !router.identify(make(row, 'PR-21398', suffix, 12), cfg)
            }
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
def staleDocs = [deploy('main',first),make(tvmDocs,'main','',5387)]
staleDocs.each { it.task.ownerExecutable.parent.lastBuild.number++ }
queue.items = staleDocs + [deploy('main',first+1),make(tvmDocs,'main','',5388)]
queue.items.eachWithIndex { entry,idx -> entry.id = 500L+idx }
tick.run()
assert cancelled == staleDocs && count == 8
println 'PASS overlapping main builds, stale PR rejection and superseded docs cancellation'
current.task.ownerExecutable.causes = []
assert !router.identify(current, cfg)
println "PASS $total build and test routes, retries, main-only TVM and TIRX docs and negative cases"

// Recheck after STS and again at queue dispatch. Neither pending stage may start.
queue.items = [make(cfg.catalog['cpu.build'], 'PR-22222', '-SPOT', 4)]
def pending = candidate('i-123456789abcdef03')
duringRequest = { spec.version = '12' }
tick.run()
assert count == 9 && pending.comp.channel.size() == 1
tick.run()
assert !pending.comp.acceptingTasks && pending.usesRemaining == 0
duringRequest = {}
inst.tags.last().value = '12'
inst.imageId = image(12)
def ready = candidate('i-123456789abcdef04')
unavailable = true
tick.run()
assert count == 9 && ready.usesRemaining == 1 && ready.comp.acceptingTasks
unavailable = false
tick.run()
assert count == 10 && !gate.canTake(ready,queue.items.first())
clock.now += 16000L
assert gate.canTake(ready,queue.items.first())
fleet.refresh()
assert !gate.canTake(ready,queue.items.first())
spec.version = '13'
fleet.refresh()
assert gate.canTake(ready,queue.items.first())
tick.run()
assert ready.usesRemaining == 0 && !ready.comp.acceptingTasks
println 'PASS stale workers denied during STS and before dispatch, AWS failure and recovery'
