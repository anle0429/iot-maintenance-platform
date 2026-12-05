# ML and LLM Platform v21

## APIs and tool calls

Feature API and Drift API run as separate FastAPI services in the `iot-features` namespace. Retrieval MCP calls Feature API for readings and predictions. For document search it calls a separate RAG Search API in `iot-agents`. Drift MCP reads the cohort from the same Feature API, verifies the model reference and sends the cohort to Drift API for comparison. [MCP HTTP clients](../../services/mcp_tools/runtime.py) · [Drift endpoints](../../services/drift_api/app.py) · [Deployment](../../scripts/deploy-mcp-tools.py) · [RAG Search Deployment](../../infra/charts/iot-mcp/templates/search.yaml)

## Agents and inference

kagent declares three `SandboxAgent` resources. The coordinator delegates to the retrieval and drift specialists. An actor is a running instance serving an agent session on a worker. KEDA counts running actors for each role and scales that role’s WorkerPool. [Agent declarations](../../infra/charts/iot-agents/templates/agents.yaml) · [WorkerPool scaling](../edai-2/agent_scaling.md)

All three agents use the same ModelConfig. During a model call, the worker sends the request to Agentgateway on `:18080/v1`. Agentgateway forwards it to llm-d/EPP, then the CPU observer and model-control forward it to llama.cpp on the private GPU. On the same gateway, `:18083` carries A2A delegation and the selected MCP tool routes. [kagent configuration](../../infra/agentgateway/kagent-default.yaml) · [Listener backends](../../infra/agentgateway/candidate.py) · [Inference routing](../edai-2/global_model_config.md)

## Model storage and serving

1. Training logs the native Spark model and a portable copy to MLflow and registers the model version. MLflow stores the artifacts under `data/mlflow/artifacts/` on the CPU VM. Its SQLite database holds tracking and registry metadata. [Registration](../../ml/register_model.py) · [MLflow storage](../../infra/mlflow.compose.yaml)
2. Jenkins exports the pinned production version, verifies the artifact and builds the predictor image with `portable.json` and `lineage.json` in `/app/model`. It imports the image into K3s containerd and stages the KServe predictor. [Release export](../../ml/serving_release.py) · [Predictor image](../../infra/predictor/Dockerfile) · [Jenkins build and staging](../../scripts/ci-serving.py)
3. At startup the predictor reads those files from its image and checks the model hash. Jenkins switches Feature API to the matching release after the serving checks pass. [KServe configuration](../../infra/kserve/pump-failure.yaml) · [Predictor loader](../../services/predictor/runtime.py) · [Release stages](../../infra/ci/Serving.Jenkinsfile)

## Agent releases

Jenkins reapplies the shared agent chart for all three role jobs. Retrieval upgrades Retrieval MCP and RAG Search API in its Helm release. Drift upgrades Drift MCP in its own release. Coordinator reapplies only the agent chart. The verification step then checks the released role's actual requests and answers. [Jenkins role jobs](../../infra/ci/AgentsPolicy.Jenkinsfile) · [Helm release steps](../../scripts/ci-agents.py)

## Drift and scaling

Offline PSI compares a bounded window from `machine_rolling.parquet` (O16) with a saved reference from the training partition (O17). Airflow publishes the result to Pushgateway. An eligible result can start a candidate-training DAG. Serving the resulting model requires a separate release. [Offline drift DAG](../../airflow/dags/iot_offline_drift.py) · [Comparison job](../../feature_store/drift_monitor.py)

Prometheus scrapes Search API arrivals and queue metrics (O12), and MCP tool counters (O18). KEDA uses the 30-second rate of valid Search arrivals, including valid requests rejected with HTTP 429, to scale Search. A separate scaler selects successful `assess_feature_drift` calls to scale Drift MCP. The three agent WorkerPools use running actor counts per role (O1). [Search and MCP scaler queries](../../infra/charts/iot-mcp/templates/request-scaling.yaml) · [Agent scaler queries](../../infra/charts/iot-agent-scaling/templates/scaledobjects.yaml)

[Interactive viewer](https://htmlpreview.github.io/?https://github.com/anle0429/iot-maintenance-platform/blob/main/docs/architecture/ml-llm-platform-v21.html) · [Editable diagram](ml-llm-platform-v21.excalidraw)

[Earlier v20 notes](ml-llm-platform-v20-notes.md)
