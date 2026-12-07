# Mutation testing in Jenkins

A mutation test changes one expression in a disposable copy, then reruns the original tests. For example, replacing `failure_start_ts <= end` with `failure_start_ts < end` drops a failure exactly one hour after the prediction time. A test that checks that boundary kills the mutant. A surviving mutant needs a counterexample or a reason the two expressions are equivalent for the supported inputs.

## Existing release checks

At `b75e70bfe9adfb3492c818c1205b208afab166ce`, mutation testing was already part of release CI. Serving ran mutmut or authenticated the original completed result from an earlier build against the source, tests, selected model, installed dependencies and artifact hashes. Agent CI verified source-sealed Cosmic Ray receipts for MCP and RAG Search. Drift Eventing and API Observability ran fresh checks for their own scopes. The repository had no PR discovery job or nightly mutation timer. Runtime Jenkins settings require inspection of the controller. [Serving CI](../../docs/edai-1/ci_serving.md) · [MCP quality](../../docs/edai-2/mcp_quality.md) · [Go adapter quality](../../docs/edai-2/gpu_agent_routing.md)

## PR and nightly jobs

| Job | Trigger | Scope |
|---|---|---|
| `iot-mutation-pr/PR-<id>` | GitHub Branch Source discovers origin PRs on a 15-minute periodic scan. Jenkins builds newly detected PR revisions. | Selects changed files and coupled campaign profiles. Temporal and training changes mutate the touched target files and run the full campaign baseline. |
| `iot-mutation-nightly` | Jenkins timer at **08:15 UTC** daily, which is **02:15 CST** or **03:15 CDT** in Chicago. **Build Now** runs the same job on demand. | Checks out the current `origin/main` and runs every campaign. |

The PR job checks out the PR head and fetches `CHANGE_TARGET` from `origin`. It records the target SHA and uses the unique `git merge-base --all <head> <base>` to run `git diff --name-only --no-renames -z <merge-base> <head>`. This keeps target-only commits out of the PR change list and retains both paths for a rename. Missing or ambiguous ancestry, shallow history, tests, fixtures, dependencies, CI configuration and unclassified inputs select all campaigns. README and ordinary documentation-only changes produce a report with no selected modules. The branch ruleset can require the head to be current with the target if the team requires that before merge.

A Feature API change also selects Drift, Drift Eventing and MCP/RAG Search because those campaigns cover coupled prediction, drift and tool contracts. A training-contract change includes the serving and MCP campaigns because the predictor consumes the portable scoring contract. New dependencies outside this map take the full path.

## Nightly scope

| Campaign | Engine and targets |
|---|---|
| Temporal and training | Cosmic Ray on `pipelines/temporal.py`, `feature_store/training_samples.py`, `ml/training_contract.py` and `ml/evaluation.py`. |
| Serving | mutmut on the seven Feature API, predictor and A/B modules in [pyproject.toml](../../pyproject.toml). |
| Drift | mutmut on the [drift API package](../drift-api/mutation.toml) with the comparison API, binary CloudEvent and release/retention tests. |
| Drift Eventing | mutmut on the [HTTP and CloudEvent modules](../eventing/mutmut.toml) with the eventing tests. The HTTP module also runs in the Drift campaign. |
| API Observability | mutmut on the [shared API wrapper](../observability/mutmut.toml). |
| LLM Observer | mutmut on the [five observer modules](../llm-observability/mutmut.toml). |
| MCP and RAG Search | Cosmic Ray on the seven modules in the [current release receipt scope](../../agents/mutation_quality.py), including decorated validators. The earlier MCP mutmut profile remains part of the historical evidence. |
| Agent Security | Cosmic Ray on `agents/admission.py` and `agents/answer_acceptance.py`. |
| Model Control | go-mutesting on `tools/model-control/main.go` with the [original strict Go harness](../../scripts/go-mutation-exec.py). |

The recurring scope covers the existing native mutation profiles and the additional temporal, training and security contracts above. The campaigns use CPU fixtures and do not require cluster services. Spark and Flink runtime transformations, Airflow orchestration, deployment manifests, the sandbox probe, live OPA and GPU inference have separate runtime checks outside this mutation inventory. Each run reports the selected campaigns, planned target files, and changed files outside its mutation scope. The engine's original inventory is scored without per-mutant exclusions.

## Reports and merge gate

- The runner extracts the declared Git tree into a fresh directory per campaign, runs the original selected test suite, and rejects a failed, skipped or empty baseline. The Go baseline also requires statement coverage above 90%.
- The agent security campaign restores the verified receipt bundle in its disposable directory before running the answer acceptance tests that consume archived fixtures.
- Every build starts a fresh mutation session. Release-job result reuse stays in the existing release jobs. The worker hashes the checked-out test environment inputs and compares them with its provisioned manifest. A lock change requires a matching environment before a score is accepted. Outputs include the Git tree, engine and interpreter versions, installed dependencies, target source digests, and the arguments, elapsed time and exit code of each phase.
- Each campaign must score **strictly above 80%** using actual kills divided by the complete native inventory. Cosmic Ray's killed label must include pytest exit 1. Timeout or worker failures contribute to the denominator. Pending and skipped work fail the campaign. mutmut additionally requires all mutants to finish as killed or survived based on the raw pytest exits. Go uses named test failures from the native harness.
- A failed campaign fails the build. The pipeline archives `mutation-report/` on success or failure. The original native inventories, survivor records and baseline outputs remain available for 90 days. Existing release coverage and deployment gates still apply. In the controller's GitHub Branch Source settings for `iot-mutation-pr`, select a credential scoped to this repository. It needs read access to contents and pull requests and write access to commit statuses. Keep it in Jenkins credentials and out of the Jenkinsfile and test commands. On GitHub, make the status context published by a real PR build a required check on `main`. Verify it on a deliberately failing PR before relying on it. [Jenkins Multibranch](https://www.jenkins.io/doc/book/pipeline/multibranch/) · [GitHub Branch Source](https://plugins.jenkins.io/github-branch-source/)

## Setup and operation

1. Use [the controller image definition](Jenkins.Dockerfile) and [the job initializer](jenkins-mutation-jobs.groovy) to create the two jobs. Existing job definitions are preserved. Origin PR discovery is for trusted contributors with access to branches in this repository.
2. Provision an unprivileged Linux agent labelled `iot-mutation` with one executor, Git, Python 3.12 with `venv`, and Go 1.27.3 as used by the adapter campaign. Start with **2 vCPU, 8 GiB RAM and 15 GiB free disk**. From the reviewed commit, run `sh infra/ci/install-mutation-tools.sh /opt/iot-mutation`. Keep the provisioned directory readable and executable by the agent. Give the agent a test-only account and workspace without deployment credentials, the Docker socket, lab data mounts or kubeconfig.
3. [Mutation.Jenkinsfile](Mutation.Jenkinsfile) bounds queue plus run time to nine hours. Campaigns run serially, with two mutmut workers, one Cosmic Ray worker and a per-campaign limit of one to three hours. The test workspaces are disposable. If the private controller is offline at the scheduled time, the run may be missed. An offline agent leaves the job waiting until the pipeline timeout. Record missed runs and use **Build Now** when the service comes back.
4. Demonstrate the requirement with an origin PR that touches a high-risk file, then push a test-only change to that PR. Compare `selection.json` across the two builds. Run the nightly job manually and inspect the logged SHA, baseline, full scope and archived survivors. A local plan or a historical deployment receipt cannot establish that the timer fired.

Run the planner and its contract tests from the root of a checkout:

```bash
python -B scripts/ci-mutation.py --mode pr --base <target-sha> --plan-only --output outputs/mutation-pr-plan
python -B scripts/ci-mutation.py --mode nightly --plan-only --output outputs/mutation-nightly-plan
python -B -m pytest tests/test_ci_mutation.py -q
```

The [runner](../../scripts/ci-mutation.py) implements selection, baseline execution, inventory accounting and the gate. The [contract tests](../../tests/test_ci_mutation.py) cover target-branch advancement, shared-input changes, full scope and incorrect kill classifications.
