// Load after tvm-stage-3020.groovy. S3 supplies data only. Never replace the
// launch listener, queue dispatcher, active leases or trusted stage catalog.
import com.amazonaws.services.s3.AmazonS3ClientBuilder
import groovy.json.JsonOutput
import groovy.json.JsonSlurperClassic
import hudson.model.queue.QueueTaskDispatcher
import hudson.slaves.ComputerListener
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicReference
import java.util.logging.Logger
import jenkins.model.Jenkins
import jenkins.util.Timer

// Each preLaunch reads one complete immutable row through cfg.groups[cloudName].
class TvmWorkerPins extends AbstractMap {
    private final AtomicReference<Map> current = new AtomicReference<Map>()

    TvmWorkerPins(Map initial) {
        def names = ['CPU', 'GPU', 'ARM-Graviton3'].collectMany { family ->
            def name = 'Prod-Autoscaler-Jenkins-' + family
            [name, name + '-SPOT']
        }
        assert initial.keySet() == names.toSet()
        current.set(initial)
        replacePins(initial)
    }

    @Override Object get(Object name) { current.get().get(name) }
    @Override Set entrySet() { current.get().entrySet() }
    Map snapshot() { current.get() }

    void replacePins(Map candidate) {
        Map previous = current.get()
        assert candidate.keySet() == previous.keySet()
        Map next = candidate.collectEntries { name, row ->
            def old = previous[name]
            assert Map.isInstance(row) && row.keySet() == ['ami','version','template','label'].toSet()
            assert row.template == old.template && row.label == old.label
            assert String.isInstance(row.ami) && row.ami ==~ /ami-[0-9a-f]{17}/
            assert Integer.isInstance(row.version) && row.version > 0
            assert row.version > old.version || row == old
            [(name):new LinkedHashMap(row).asImmutable()]
        }
        current.set(next.asImmutable())
    }
}

Jenkins.get().checkPermission(Jenkins.ADMINISTER)
def boots = ComputerListener.all().findAll { it.class.name == 'FleetBoot3020' }
def gates = QueueTaskDispatcher.all().findAll { it.class.name == 'FleetGate3020' }
assert boots.size() == 1 && gates.size() == 1
def boot = boots.first()
// Both the recovery hook and the Ansible hook capture cfg in this closure.
// Require its public Groovy getter. Do not guess if a later hook changes shape.
def check = boot.check
def cfg = check.getClass().getMethod('getCfg').invoke(check)
assert cfg.groups.keySet() == boot.groups && boot.groups == gates.first().groups
def log = Logger.getLogger('tvm.ci.worker-pins')
def bucket = 'tvm-ci-terraform-state-new'
def prefix = 'jenkins/tvm-ci-prod/worker-ami/'

synchronized (boot) {
    if (cfg.groups.getClass().name == TvmWorkerPins.name) {
        return 'Worker reload already installed'
    }
    def pins = new TvmWorkerPins(cfg.groups)
    def s3 = AmazonS3ClientBuilder.standard().withRegion('us-west-2').build()
    def read = { key ->
        s3.getObject(bucket, prefix + key + '.json').objectContent.withCloseable { stream ->
            byte[] bytes = stream.readNBytes(8193)
            assert bytes.length <= 8192
            new JsonSlurperClassic().parseText(new String(bytes, 'UTF-8'))
        }
    }
    def loadSaved = { phase ->
        def saved
        try {
            saved = read('pins')
        } catch (Exception missing) {
            // Before the first apply only the locally installed pins exist.
            // A preflight can report those, but keep retrying restoration.
            if (phase != 'check') { throw missing }
        }
        saved
    }
    def last = null
    def restored = false
    def warned = false
    def poll = {
        try {
            def probe = read('probe')
            assert Map.isInstance(probe) && probe.keySet() == ['id','phase'].toSet()
            assert probe.id ==~ /[a-f0-9]{32}/ && probe.phase in ['check','load']
            if (probe == last && restored) { return }
            // Restore on boot even if the last request was a preflight.
            if (!restored || probe.phase == 'load') {
                def saved = loadSaved(probe.phase)
                if (probe.phase == 'load' || saved != null) {
                    assert Map.isInstance(saved) && saved.keySet() == ['id','phase','groups'].toSet()
                    assert saved.phase == 'load' && saved.id ==~ /[a-f0-9]{32}/
                    assert probe.phase == 'check' || probe.id == saved.id
                    pins.replacePins(saved.groups)
                    restored = true
                }
            }
            if (probe == last) { return }
            assert cfg.groups.is(pins) && ComputerListener.all().contains(boot)
            def reply = [id:probe.id, phase:probe.phase, groups:pins.snapshot()]
            s3.putObject(bucket, prefix + 'ack.json', JsonOutput.toJson(reply))
            last = probe
            warned = false
            log.info('Acknowledged worker pin ' + probe.phase)
        } catch (Exception | AssertionError failure) {
            if (!warned) { log.warning('Worker pins pending. ' + failure.getClass().simpleName) }
            warned = true
        }
    } as Runnable
    def original = cfg.groups
    cfg.groups = pins
    try {
        Timer.get().scheduleWithFixedDelay(poll, 0L, 10L, TimeUnit.SECONDS)
    } catch (Exception failure) {
        cfg.groups = original
        s3.shutdown()
        throw failure
    }
}
return 'Worker reload installed for six guarded fleets'
