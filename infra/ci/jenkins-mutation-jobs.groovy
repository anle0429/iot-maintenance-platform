// Register test-only jobs without replacing existing private release definitions.
import com.cloudbees.hudson.plugins.folder.computed.PeriodicFolderTrigger
import hudson.plugins.git.GitSCM
import hudson.plugins.git.BranchSpec
import hudson.plugins.git.UserRemoteConfig
import hudson.triggers.TimerTrigger
import jenkins.branch.BranchSource
import jenkins.model.Jenkins
import jenkins.scm.api.mixin.ChangeRequestCheckoutStrategy
import org.jenkinsci.plugins.github_branch_source.GitHubSCMSource
import org.jenkinsci.plugins.github_branch_source.OriginPullRequestDiscoveryTrait
import org.jenkinsci.plugins.workflow.cps.CpsScmFlowDefinition
import org.jenkinsci.plugins.workflow.job.WorkflowJob
import org.jenkinsci.plugins.workflow.job.properties.PipelineTriggersJobProperty
import org.jenkinsci.plugins.workflow.multibranch.WorkflowMultiBranchProject

def controller = Jenkins.get()
def url = 'https://github.com/anle0429/iot-maintenance-platform.git'
def scriptPath = 'infra/ci/Mutation.Jenkinsfile'

if (controller.getItem('iot-mutation-pr') == null) {
  def job = controller.createProject(WorkflowMultiBranchProject, 'iot-mutation-pr')
  def origin = new GitHubSCMSource('anle0429', 'iot-maintenance-platform', url, false)
  origin.setId('iot-mutation-origin')
  origin.setTraits([new OriginPullRequestDiscoveryTrait([ChangeRequestCheckoutStrategy.HEAD] as Set)])
  job.getSourcesList().add(new BranchSource(origin))
  job.getProjectFactory().setScriptPath(scriptPath)
  job.addTrigger(new PeriodicFolderTrigger('15m'))
  job.save()
}

def nightly = controller.getItem('iot-mutation-nightly')
if (nightly == null || (nightly instanceof WorkflowJob && nightly.getDefinition() == null)) {
  def main = new GitSCM([new UserRemoteConfig(url, 'origin', null, null)], [new BranchSpec('*/main')], null, null, [])
  def definition = new CpsScmFlowDefinition(main, scriptPath)
  definition.setLightweight(true)
  def job = nightly ?: controller.createProject(WorkflowJob, 'iot-mutation-nightly')
  job.setDefinition(definition)
  job.addProperty(new PipelineTriggersJobProperty([new TimerTrigger('TZ=Etc/UTC\n15 8 * * *')]))
  job.save()
}
