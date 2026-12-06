# IoT Maintenance Platform

A predictive maintenance platform for industrial pumps, developed as coursework using synthetic telemetry. It estimates the risk that an operating pump will fail in the next hour using data available at the prediction time. A maintenance assistant can retrieve feature summaries, predictions, drift assessments, and relevant maintenance documents.

## Architecture

### Data Platform

Airflow launches Spark batch jobs. Kafka and Flink replay deliveries and build monitoring windows. Airflow publishes retained windows to Parquet and the latest aggregates to Redis.

[![Data Platform architecture showing the Spark batch pipeline and the Kafka and Flink replay path, with Airflow publishing monitoring data to Parquet and Redis.](docs/architecture/data-platform-v16.png)](docs/architecture/data-platform-v16.png)

[Interactive viewer](https://htmlpreview.github.io/?https://github.com/anle0429/iot-maintenance-platform/blob/main/docs/architecture/data-platform-v16.html) · [Excalidraw](docs/architecture/data-platform-v16.excalidraw)

### ML + LLM Platform

Kubeflow trains on separate features and labels. Jenkins packages the selected MLflow model for KServe and switches the Feature API after release checks. Before scoring, the Feature API checks data freshness and pump operating status. Agents reach their tools through Agentgateway and share a private GPU inference route.

[![ML and LLM Platform architecture showing Kubeflow training, MLflow and Jenkins releases, KServe prediction, and maintenance agents using dedicated APIs and a shared GPU.](docs/architecture/ml-llm-platform-v21.png)](docs/architecture/ml-llm-platform-v21.png)

[Interactive viewer](https://htmlpreview.github.io/?https://github.com/anle0429/iot-maintenance-platform/blob/main/docs/architecture/ml-llm-platform-v21.html) · [Excalidraw](docs/architecture/ml-llm-platform-v21.excalidraw)

[Architecture guide and detailed diagrams](docs/diagrams/README.md)

## Generate data locally

The [generator guide](generator/README.md) documents Python 3.12 and 3.13. The generator uses the standard library, and the PowerShell commands below were tested with CPython 3.13.14.

From the repository root, generate 48 hours of data for 20 simulated pumps, then inspect the output:

```powershell
$run = "local-$(Get-Date -Format 'yyyyMMdd-HHmmss')"
python -S -m generator generate --config generator/configs/dev.json --output "data/source/$run"
python -S -m generator inspect --source "data/source/$run" --report "outputs/$run/quality.json"
```

The first command writes source tables, stream deliveries, and a manifest. The second checks the saved data and writes a JSON quality report.

## Run the platform

The full pipelines, prediction API, and assistant run in a private Google Cloud lab. Live requests require access to the lab, deployed services, credentials, and fresh serving data. [Deployment and operations guide](docs/edai-1/operations.md)

## Recorded results

Each row describes a separate run on simulated pump data.

| Workload | Recorded result | Evidence |
|---|---|---|
| Spark ingest through Bronze and Silver | **102.45 GB** of offline JSONL and **316.8M** unique Silver readings | [Ingest receipt](docs/evidence/full-ingest/controller/ingest-report.json) |
| Spark logistic regression on the 60-day simulation | **F1 0.551** on the holdout at the validation-selected threshold of **0.7**. **PR-AUC 0.615** summarizes the holdout precision–recall curve across score thresholds. | [Evaluation receipt](docs/evidence/notebook-parity/dataset/evaluation.json) |
| Feature API serving demo | **195** predictions and **five** HTTP 409 responses for stopped pumps, from 200 requests | [Serving receipt](docs/evidence/final-demo-linux/verification.json) |
| Agent investigation | One recorded conversation completed both specialist tasks with four successful MCP calls | [Agent run and original captures](docs/edai-2/agent_runtime_validation.md) |

## Verify the evidence

The table links to tracked receipts and reports. Some reports link to raw files in the receipt bundle. To restore those files locally, run `python -B -S scripts/unpack-evidence.py` from the repository root.

The full offline audit restores the bundle automatically and uses Git history to verify the recorded evidence and source revisions. Run it from a clone with full history. [Evidence guide](docs/edai-1/evidence_guide.md)

```powershell
$tag = Get-Date -Format 'yyyyMMdd-HHmmss'
python -B -S scripts/audit-final-coursework.py --output "outputs/audit-$tag"
```

## Documentation

- [Understand model training and evaluation](docs/edai-1/ml_evaluation_protocol.md)
- [Look up telemetry and API contracts](docs/edai-1/data_contract.md) · [Feature API](docs/edai-1/feature_api.md)
- [Follow an agent investigation](docs/edai-2/llm_platform.md)
- [Browse all documentation](docs/README.md)

## Limitations

Model evaluation uses a later time period on the same simulated pumps. Performance on real equipment and unseen machines remains unmeasured. The full-scale ingest covers Bronze and Silver processing. Training uses a separate 60-day dataset. The offline audit covers recorded evidence, while live availability depends on the lab's state.

## Contributors

- [An Le](https://github.com/anle0429) — project owner.

## License

This repository has no declared project-wide license. Bundled third-party materials have their own notices where provided.
