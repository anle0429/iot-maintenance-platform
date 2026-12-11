# Architecture

Start with a technician who sends pump ID `P-001` for a next-hour failure risk score. The Feature API reads eight values from Redis and checks a snapshot of the pump's operating state. KServe scores the inputs when those checks pass. The API verifies the model version before returning the score.

Spark prepares historical features and labels for training. Airflow launches the data jobs, Kubeflow runs training and Jenkins deploys the selected model. The maintenance assistant uses the same prediction API alongside document search and cohort drift tools. [Current platform diagrams](../diagrams/README.md#current-platform-diagrams) · [Agent walkthrough](../edai-2/llm_platform.md) · [Demo guide](operations.md)

## Monitoring and prediction inputs

| Path | What it produces and who reads it |
|---|---|
| Kafka → Flink → retained windows → Airflow publication | Flink finalizes ten-minute windows with reading count, temperature sum, temperature mean and maximum vibration. The offline and online jobs publish monitoring history to Parquet and the latest monitoring values to Redis. [Flink aggregation](../../pipelines/stream_job.py#L102) · [Publication and replay evidence](ci_stream_push.md) |
| Silver → Spark rolling batch → Parquet → Feast → serving Redis → Feature API → KServe | Spark computes the eight model inputs from readings available at each cutoff and from machine and prior-failure history. Feast also reads the historical Parquet for training, where next-hour failure labels are joined separately. The Feature API checks a separate operating context from Silver before it sends the rolling inputs to the model. [Batch feature SQL](../../pipelines/bounded_features.py#L31) · [Serving preparation](../../feature_store/serving.py#L39) · [KServe call](../../services/feature_api/runtime.py#L92) |

## Scope and runtime

The control and data lab runs on an 8-vCPU/64-GiB Google Cloud VM. A separate private 4-vCPU/15-GiB worker with one 16-GiB V100 serves the agent model. The CPU VM hosts the K3s server and the GPU VM joins the same cluster as a worker. Docker containers and host services provide the remaining components. Shared data and scratch volumes hold datasets, model artifacts and service state. Administration uses loopback ports and IAP.

Three workloads have different boundaries:

| Workload | Recorded scope | Evidence |
|---|---|---|
| Large-source processing | 102,447,847,856 bytes of uncompressed JSONL through Spark Bronze/Silver | [Full-scale ingest](full_scale_ingest.md) |
| Feature engineering and ML | A separate 60-day dataset, 3,456,000 snapshots and 3,132,184 training rows | [Feature dataset](medium_feature_dataset.md), [training protocol](ml_evaluation_protocol.md) |
| Streaming store checks | Retained Kafka/Flink output: 5,760 finalized windows across 20 machines; separate small CI/Airflow fixtures | [Window cohort](window_cohort.md), [stream CI](ci_stream_push.md) |

The 100 GB result does not cover feature engineering or model training at that scale. Diagrams summarize recorded workflows; they do not assert that all jobs run concurrently or that endpoints are currently ready.

The recorded [system architecture](../images/architecture-system.svg) connects applications and data stores for the earlier review. Five detail views expand batch, streaming, training, prediction and agent workflows. The deployment view maps workloads to their hosts. [Deployment view](../images/deployment-runtime.svg) · [Earlier views and source files](../diagrams/README.md#three-layers)

<picture>
  <source media="(prefers-reduced-motion: reduce)" srcset="../images/architecture-system.png">
  <img alt="Connected data, ML, serving, agent and operating subsystems" src="../images/architecture-system.gif">
</picture>

[Excalidraw source](../diagrams/architecture-system.excalidraw) · [SVG](../images/architecture-system.svg) · [Animated viewer](../diagrams/architecture.html#view=architecture-system) · [Layer guide and legend](../diagrams/README.md)

## Inference request

The API accepts a machine ID, retrieves its features through Feast, checks whether they can support the prediction, and calls the pinned KServe model. Failed or maintenance-state machines can still have monitoring features, but the one-hour failure target is undefined for them.

<picture>
  <source media="(prefers-reduced-motion: reduce)" srcset="../images/flow-prediction.png">
  <img alt="Authenticated request, native feature lookup, eligibility checks, model inference and checked return" src="../images/flow-prediction.gif">
</picture>

[Excalidraw source](../diagrams/flow-prediction.excalidraw) · [SVG](../images/flow-prediction.svg) · U1–U11 follow the incoming request, lookup, rejection, model call and checked return through the gateway. Lookup and result checks execute inside the Feature API.

Feast runs inside the Feature API and retrieves the eight inputs from the serving Redis project. A preparation job derives the operating-state snapshot from Silver telemetry at the simulated cutoff. The API checks that both inputs are recent enough for that simulated time and that the prepared snapshot is less than one real hour old. The model pin records the expected model version, training run, data version and threshold. The API checks these on the response from KServe. [Preparation job](../../feature_store/serving.py) · [API runtime](../../services/feature_api/runtime.py)

### Follow the request in code

| Step | Entry point | What to inspect |
|---|---|---|
| HTTP routing | [feature API app](../../services/feature_api/app.py) | Machine-ID validation, readiness, async dispatch and HTTP error mapping |
| Feature eligibility | [FeatureRuntime](../../services/feature_api/runtime.py) | `features()` checks both clocks and native feature timestamps; `predict()` checks operating state |
| Store and model calls | [FeastKServeBackend](../../services/feature_api/runtime.py) | Read the sealed serving state, use Feast online retrieval and call the fixed KServe endpoint |
| Model identity | [binding](../../services/predictor/binding.py) | Validate the model pin and required lineage fields |
| Numeric inference | [PumpPredictor](../../services/predictor/runtime.py) | Validate the portable model, compute a score and apply the recorded threshold |
| Independent HTTP check | [demo CLI](../../scripts/demo-feature-api.py) | Recompute the score, compare repeated responses and check rejected requests |

With a valid runtime and an unexpired lease, the demonstration covers:

| Request | Expected result | Reason |
|---|---|---|
| `GET /health/live` | 200 | The process is running |
| `GET /health/ready` | 200 | A real online lookup passes the eligibility checks |
| `POST /v1/machines/P-001:predict` | 200 | An operating machine has eligible features |
| `POST /v1/machines/P-006:predict` | 409 | The machine is stopped |
| `GET /v1/machines/P-9999/features` | 404 | The ID is valid but absent |
| `GET /v1/machines/invalid/features` | 422 | The ID does not match the API contract |
| Feature lookup with an expired lease or invalid upstream data | 503 | Inference cannot safely proceed |

The response retains feature timestamps, source/protocol hashes and model provenance. The risk score is not a calibrated real-world failure probability. See [API validation](api_validation.md), [serving CI](ci_serving.md) and the [after-restart checks](final_audit.md).

Follow the [two prediction cases](feature_api.md#two-prediction-cases) for a recorded score and a Day2 replay where the operating-state update arrived after the cutoff.

## Batch data and feature stores

Airflow coordinates DP1 ingestion, DP2 cleaning/aggregation and DP3 feature/label preparation. Each stage validates outputs and publishes metadata before the next stage proceeds. A publisher job sends schemas, lineage and assertions to DataHub.

Spark writes persisted Parquet datasets; downstream jobs read those files from shared volumes. File transfers in the overview diagram are not direct network calls between Spark and the consumer jobs. The full-source Bronze/Silver run and the smaller Airflow DP1-DP3 runs have separate receipts.

The two feature views serve different purposes:

| View | Contents | Use |
|---|---|---|
| `machine_rolling_10m` | Six sensor summaries over ten minutes, machine age and failures in the past 24 hours | Historical training and online failure-risk inference |
| `machine_tumbling_final_10m` | Four aggregates from finalized non-overlapping Flink windows | Streaming monitoring and replay checks |

The original batch materializer and stream fixture share Docker Redis `online:6379`. The selected Feature API reads Kubernetes `online-serve-jenkins-8`; the staged stream CI experiment wrote to the same release's Redis under a separate Feast project. The main system map shows the latter release. The [C4 feature-access view](../images/feature-containers.png) separates applications and data stores without drawing the SDK as a service. Four stream aggregates stay separate from the predictor's eight inputs.

Redis holds online values. The KFP load Pod embeds Feast and DuckDB and mounts historical Parquet and its registry. See [storage and feature access](data_storage.md) and [Pod inputs and handoff](training_notebook.md#how-features-reach-kubeflow).

There are also separate time limits: a feature's event-time age, Redis key expiry and the demo's wall-clock lease. A Redis key can exist while its event-time data is too old. Offline Parquet history does not expire with the Redis key. See [Feast](feast_feature_store.md), [materialization](feast_materialization.md) and [TTL policy](feature_jobs_and_ttl.md).

## Streaming writes and replay

Kafka receives telemetry replayed in arrival order. Flink performs event-time aggregation and retains finalized windows. Separate offline and online jobs consume that retained output:

- The offline job writes validated history to Parquet and registers the feature source.
- The online job reads the verified windows and pushes the latest eligible monitoring vectors through Feast.
- Both paths retain state so an acknowledged replay does not increase counts or renew Redis keys.

These are bounded replay checks of real retained Kafka/Flink output. The native 5,760-window run is separate from the three-window CI/Airflow demonstration. They do not establish exactly-once behavior under every crash or a new continuous live source. See [stream pipeline](streaming.md), [CI deployment](ci_stream_push.md) and [full window cohort](window_cohort.md).

## Training and model lifecycle

The notebook and Kubernetes pipeline execute five ML steps. The pipeline is defined in [kfp_notebook.py](../../ml/kfp_notebook.py); the executed notebook and parity checks are linked from [training-notebook.md](training_notebook.md).

| Step | Responsibility |
|---|---|
| 1. Load cohort | Read labels separately and retrieve historical features through Feast |
| 2. Split by time | Apply the fixed train/validation/test boundaries and label-window guards |
| 3. Train | Fit using two Spark executor Pods on the same VM; select using validation data |
| 4. Validate saved model | Reload the saved weights and reproduce validation behavior |
| 5. Evaluate holdout | Evaluate the selected model under the unchanged protocol |

Dataset changes are stored incrementally and linked to MLflow runs and model versions. A trained candidate is distinct from a serving release: the recorded retraining run created model 7 as a candidate, while the demonstrated serving pin remains model 6.

Jenkins serving CI retrieves the selected model bundle, runs gates, builds images and deploys with Helm. The recorded A/B experiment compared versions1 and6; controlled rollback restored the previous version before returning to6. This is separate from model 7 training. See [distributed training](distributed_training.md), [automatic versioning](automatic_ml_versioning.md), [serving CI](ci_serving.md) and [A/B deployment](ci_ab_deployment.md).

## Monitoring and retraining

Offline drift monitoring reads a bounded cohort through Feast, compares eight feature distributions with a fixed training reference using PSI, and publishes metrics through Pushgateway. Prometheus scrapes these metrics and Grafana displays them alongside the age of the last successful comparison.

<picture>
  <source media="(prefers-reduced-motion: reduce)" srcset="../images/platform-monitoring.png">
  <img alt="Separate telemetry paths and guarded retraining integration" src="../images/platform-monitoring.gif">
</picture>

[Excalidraw source](../diagrams/platform-monitoring.excalidraw) · [SVG](../images/platform-monitoring.svg) · H/M/L/O labels distinguish host metrics, API/job metrics, logs and traces; R1–R4 expand the drift-to-candidate integration. Arrows show signal/artifact flow, including query responses, rather than every underlying HTTP request.

The recorded offline run used a fixed reference from model 3's training data. The default interactive Drift MCP path uses the reference that matches the served model. Both paths report changes in the input distributions. The recorded manual probe with `drift=false` ran Kubeflow and registered model 7 as a candidate. Serving promotion is a separate Jenkins release. [Offline and interactive drift inputs](../architecture/ml-llm-platform-v21-notes.md#drift-and-scaling) · [Manual probe](drift_retraining.md)

The deployment also has API metrics and OTLP traces, host/Pod logs, and a separate Knative Eventing-to-KServe drift receiver. Those have their own workloads and evidence. MMD is an additional offline diagnostic for joint sensor-distribution changes. See [offline drift](offline_drift_monitoring.md), [retraining](drift_retraining.md), [API observability](api_observability.md), [logs](log_discovery.md), [Eventing](drift_eventing.md) and [MMD](joint_cohort.md).

## Deployment and security

The [deployment view](../images/deployment-runtime.svg) ([Excalidraw source](../diagrams/deployment-runtime.excalidraw)) groups the selected resources by physical host and runtime. The [deployment crosswalk](../diagrams/README.md#deployment-groups) maps all 42 earlier client/workload roles into these named groups; a group is not one Deployment. The CPU disk group adds the shared persistence boundary. WorkerPools own worker Pods; the observer Deployment contains the observation/turn adapter and model-control containers. Feast executes inside jobs/APIs. The operator's loopback/IAP hop, bounded CPU viewer and CA/SNI-verified HTTPS hop remain separate. G1/G2 show CPU control and GPU response traffic; the GPU worker belongs to the same K3s cluster. Jaeger has bounded in-memory storage. Framework controllers and supporting databases remain in source manifests; this is a selected recorded inventory, not a live status check.

| Runtime | Components and state | Configuration or report |
|---|---|---|
| Google Cloud VM | One 8-vCPU/64-GiB host; separate boot, data and scratch disks | [Terraform](../../infra/gcp/vm/), [IaC verification](iac_verification.md) |
| K3s | APIs, KServe, Kubeflow Pipelines, ingress and selected security/Eventing workloads | [Helm charts](../../infra/charts/), [KServe config](../../infra/kserve/pump-failure.yaml) |
| Docker | Spark jobs, Kafka/Flink, Airflow, DataHub, MLflow and Jenkins | [Orchestration Compose](../../infra/orchestration.compose.yaml), [MLflow Compose](../../infra/mlflow.compose.yaml) |
| Host services | Prometheus, Grafana, Loki, Alloy, Pushgateway, exporter and Vault processes | [Host metrics](host_monitoring.md), [recovery](operations.md) |

The gateway provides authentication, rate limiting and private-CA HTTPS. Vault supplies scoped credentials to Jenkins and gateway synchronization. The [agent gateway milestone](../edai-2/agent_gateway.md) adds two dedicated AppRoles for the agent gateway and MCP/model-client Secret synchronization, preserving existing credential bytes. Mesh authorization was tested with workload identities in a separate namespace. OPA checks a deployment plan in CI; it is a policy gate, not a cluster admission webhook.

Database, artifact and registry state stays on VM volumes. A Git clone does not reproduce that state or credentials. The lab has not been validated as a multi-host HA deployment. See [agent gateway](../edai-2/agent_gateway.md), [ML gateway](private_gateway.md), [Vault](vault.md), [mesh](private_mesh.md) and [OPA](deployment_policy.md).

## Review and reproduce

1. Follow [one inference request](#inference-request) from the route to the model and inspect its trace.
2. Use the [demo guide](operations.md) for actual service access, feature refresh and expected HTTP results.
3. Open the [final audit](final_audit.md) and [rubric matrix](implementation_map.md) to locate the relevant code, reports and screenshots.
4. Run `python -S scripts/audit-final-coursework.py --output outputs/<new-run>` from the repository root to verify recorded artifacts without starting the platform.

Earlier design sketches and model versions are retained in [Git history](https://github.com/anle0429/iot-maintenance-platform/blob/6fe5cff9217a9e470170a0c12fc0398670d492ad/docs/architecture.md). They describe earlier milestones, not the current lab design.

The [diagram index](../diagrams/README.md#current-platform-diagrams) opens the current Data Platform and ML + LLM Platform views.

## Selected LLM workstream

<picture>
  <source media="(prefers-reduced-motion: reduce)" srcset="../images/platform-llm-plan.png">
  <img alt="Recorded GPU routing, MCP tools and verified agent delegation" src="../images/platform-llm-plan.gif">
</picture>

The llm-d router and CPU backend have [native inference evidence](../edai-2/llm_inference_platform.md). The [RAG pipeline](../edai-2/rag_orchestration.md), [source-cited generation](../edai-2/llm_grounding.md) and [authenticated MCP services](../edai-2/mcp_tools.md) are separately verified; the [native controller/catalog and gVisor templates](../edai-2/agent_platform.md) are recorded, and [complete specialist/coordinator conversations on the GPU route](../edai-2/gpu_agent_routing.md) are verified. [Worker-level direct MCP isolation](../edai-2/agent_network_isolation.md) is verified with reversible native controls. [Automatic worker scaling](../edai-2/agent_scaling.md) is verified for all three roles. The [executed notebook](../edai-2/agent_notebook.md) demonstrates Feast-backed features, RAG and drift. The [matched startup experiment](../edai-2/agent_warmup.md) records mixed snapshot timings and the single-host HA limit. [RAG delivery](../edai-2/ci_rag.md) and [three MCP/agent pipelines](../edai-2/ci_agents.md) have native CI proof. [Private gateways](../edai-2/agent_gateway.md), [native telemetry](../edai-2/llm_monitoring_demo.md), [model A/B](../edai-2/llm_model_ab.md), [agent A/B](../edai-2/agent_configuration_ab.md) and the [fresh rehearsal](../edai-2/agent_runtime_validation.md) have separate recorded proofs. See the [documentation index](../README.md), [workstream](../edai-2/llm_platform.md), [source rubric](rubric_source.md) and [LLM tracker](../edai-2/rubric_tracker.md). The drawing itself is not runtime evidence.
