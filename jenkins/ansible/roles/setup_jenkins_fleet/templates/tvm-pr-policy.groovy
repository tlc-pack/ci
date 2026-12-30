// Also runnable in the Script Console during containment. Leaves quiet mode unchanged.
import hudson.model.Action
import hudson.model.Job
import hudson.model.Node
import hudson.model.Queue
import hudson.model.queue.CauseOfBlockage
import hudson.model.queue.QueueTaskDispatcher
import jenkins.scm.api.SCMRevisionAction
import jenkins.scm.api.mixin.ChangeRequestSCMHead

class TvmPrTargets extends Queue.QueueDecisionHandler {
    static final Set JOBS = [
        'tvm', 'tvm-arm', 'tvm-cortexm', 'tvm-cpu', 'tvm-docker', 'tvm-gpu',
        'tvm-lint', 'tvm-minimal', 'tvm-minimal-cross-isa', 'tvm-riscv',
        'tvm-unity', 'tvm-wasm'
    ].toSet().asImmutable()
    static final Set BLOCKED = ['PR-21219', 'PR-21397', 'PR-21398'].toSet().asImmutable()

    static boolean matches(String name, def head) {
        if (!head || head.name != name) {
            return false
        }
        if (!ChangeRequestSCMHead.class.isInstance(head)) {
            return name == 'main'
        }
        return head.id ==~ /[1-9][0-9]*/ && name == 'PR-' + head.id &&
            !BLOCKED.contains(name) && head.target?.name == 'main'
    }

    // Read controller metadata only. Never contact GitHub under the queue lock.
    static boolean allows(Queue.Task task) {
        boolean step = task.class.name ==
            'org.jenkinsci.plugins.workflow.support.steps.ExecutorStepExecution$PlaceholderTask'
        if (!Job.class.isInstance(task) && !step) {
            return true
        }
        try {
            def job = step ? task.getOwnerTask() : task
            if (!Job.class.isInstance(job)) {
                return false
            }
            if (!JOBS.contains(job.parent.fullName)) {
                return true
            }
            def branch = job.parent.projectFactory.getBranch(job)
            if (!matches(job.name, branch?.head)) {
                return false
            }
            if (!step) {
                return true
            }
            // A queued or resumed run can predate a retarget of the same PR.
            def run = task.getOwnerExecutable()
            return run?.parent?.is(job) &&
                matches(job.name, run.getAction(SCMRevisionAction.class)?.revision?.head)
        } catch (Exception ignored) {
            return false
        }
    }

    @Override boolean shouldSchedule(Queue.Task task, List<Action> actions) {
        return allows(task)
    }
}

class TvmTargetBlocked extends CauseOfBlockage {
    @Override String getShortDescription() { 'TVM requires main or an eligible pull request targeting main' }
}

// Also check tasks already queued when the policy was installed or restored.
class TvmTargetDispatcher extends QueueTaskDispatcher {
    @Override CauseOfBlockage canRun(Queue.Item item) {
        return TvmPrTargets.allows(item.task) ? null : new TvmTargetBlocked()
    }
    @Override CauseOfBlockage canTake(Node node, Queue.BuildableItem item) {
        return canRun(item)
    }
}

def decisions = Queue.QueueDecisionHandler.all()
def dispatchers = QueueTaskDispatcher.all()
if (!decisions.any { it.class.simpleName == 'TvmPrTargets' }) {
    decisions.add(new TvmPrTargets())
}
if (!dispatchers.any { it.class.simpleName == 'TvmTargetDispatcher' }) {
    dispatchers.add(new TvmTargetDispatcher())
}
assert decisions.count { it.class.simpleName == 'TvmPrTargets' } == 1
assert dispatchers.count { it.class.simpleName == 'TvmTargetDispatcher' } == 1
println 'TVM main target checks registered for scheduling and worker allocation'
