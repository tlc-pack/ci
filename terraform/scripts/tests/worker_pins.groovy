// Run from the repository root with Groovy 2.4 and Java 21. No network.
import groovy.json.JsonOutput
import groovy.json.JsonSlurperClassic

def loader = new GroovyClassLoader(this.class.classLoader)
loader.parseClass('''package hudson.model.queue
class QueueTaskDispatcher { static def gates; static def all() { gates } }''')
loader.parseClass('''package hudson.slaves
class ComputerListener { static def boots; static def all() { boots } }''')
loader.parseClass('''package jenkins.util
class Timer {
    static def ticks = []
    static def get() { new Timer() }
    def scheduleWithFixedDelay(def t, def a, def b, def u) { ticks << t }
}''')
loader.parseClass('''package jenkins.model
class Jenkins {
    static def ADMINISTER = 'admin'
    static def get() { new Jenkins() }
    void checkPermission(def p) { assert p == 'admin' }
}''')
def factory = loader.parseClass('''package com.amazonaws.services.s3
class AmazonS3ClientBuilder {
    static def mock
    static def standard() { new AmazonS3ClientBuilder() }
    def withRegion(String region) { assert region == 'us-west-2'; this }
    def build() { mock }
}''')
def storage = [:]
def prefix = 'jenkins/tvm-ci-prod/worker-ami/'
factory.mock = new Expando(
    getObject: { bucket, key ->
        assert bucket == 'tvm-ci-terraform-state-new'
        if (!storage[key]) { throw new IOException() }
        [objectContent:new ByteArrayInputStream(storage[key].bytes)]
    },
    putObject: { bucket, key, value ->
        assert bucket == 'tvm-ci-terraform-state-new' && key == prefix + 'ack.json'
        storage[key] = value
    })
def fixture = loader.parseClass('''
class FleetBoot3020 { def check, groups }
class FleetGate3020 { def groups, leases }
def cfg = [groups:[:]]
['CPU','GPU','ARM-Graviton3'].each { family ->
    ['', '-SPOT'].each { suffix ->
        cfg.groups['Prod-Autoscaler-Jenkins-' + family + suffix] = [
            label:(family + suffix).toUpperCase(), template:'lt-' + 'a'*17,
            ami:'ami-' + '1'*17, version:3]
    }
}
def groups = cfg.groups.keySet() as Set
def boot = new FleetBoot3020(groups:groups,check:{ c,n ->
    def group=cfg.groups[n.cloudName]
    group
})
hudson.slaves.ComputerListener.boots = [boot]
hudson.model.queue.QueueTaskDispatcher.gates = [new FleetGate3020(groups:groups, leases:[busy:1])]
return boot
''')
def hook = loader.parseClass(new File('terraform/scripts/tvm_worker_pins.groovy'))
def ticks = loader.loadClass('jenkins.util.Timer').ticks
def boot = fixture.newInstance().run()
def group = 'Prod-Autoscaler-Jenkins-CPU'
def active = { boot.check(null, [cloudName:group]) }
def probe = { id, phase -> storage[prefix+'probe.json'] = JsonOutput.toJson([id:id*32,phase:phase]) }
def save = { id, rows -> storage[prefix+'pins.json'] = JsonOutput.toJson([id:id*32,phase:'load',groups:rows]) }
def ack = { new JsonSlurperClassic().parseText(storage[prefix+'ack.json']) }
hook.newInstance().run()
hook.newInstance().run()
assert ticks.size() == 1
probe('a','check')
ticks[0].run()
assert !storage.containsKey(prefix + 'ack.json')
storage[prefix+'pins.json'] = JsonOutput.toJson([phase:'initial'])
ticks[0].run()
assert ack().id == 'a'*32
def next = ack().groups
def before = active()
next.values().each { it.version++; it.ami = 'ami-' + '2'*17 }
probe('b','load')
save('c', next)
ticks[0].run()
assert active() == before && ack().id == 'a'*32
save('b', next)
ticks[0].run()
assert ack().groups == next && ack().id == 'b'*32
assert active().version == 4 && before.version == 3
assert loader.loadClass('hudson.model.queue.QueueTaskDispatcher').gates[0].leases == [busy:1]
probe('c','load')
for (def bad in [[version:3], [ami:'ami-'+'3'*17], [template:'lt-wrong'], [label:'gpu'], [policy:'new']]) {
    save('c', next + [(group):next[group] + bad])
    ticks[0].run()
    assert ack().id == 'b'*32 && active() == next[group]
}
save('c', next - [(group):next[group]])
ticks[0].run()
assert ack().id == 'b'*32 && active() == next[group]
// Simulate a restart after a preflight but before apply.
save('b', next)
probe('d','check')
boot = fixture.newInstance().run()
hook.newInstance().run()
def saved = storage.remove(prefix+'pins.json')
ticks.last().run()
assert ack().id == 'b'*32 && active() == before
storage[prefix+'pins.json'] = saved
ticks.last().run()
assert ack().id == 'd'*32 && active() == next[group]

// A later full deployment installed v5. A stale S3 v4 must neither roll
// back the controller nor leave fresh preflight requests unanswered.
boot = fixture.newInstance().run()
def check = boot.check
def config = check.getClass().getMethod('getCfg').invoke(check)
config.groups.values().each { it.version = 5; it.ami = 'ami-' + '5'*17 }
hook.newInstance().run()
probe('b','load')
ticks.last().run()
assert ack().id == 'd'*32 && active().version == 5
probe('e','check')
ticks.last().run()
assert ack().id == 'e'*32 && ack().groups == config.groups.snapshot()
assert active().version == 5
probe('f','check')
save('b', next + [(group):next[group] + [version:6]])
ticks.last().run()
assert ack().id == 'e'*32 && active().version == 5
next.values().each { it.version = 6; it.ami = 'ami-' + '6'*17 }
save('f', next)
probe('f','load')
ticks.last().run()
assert ack().id == 'f'*32 && ack().groups == next && active().version == 6
println 'PASS live worker pin exchange, rejection and restart'
