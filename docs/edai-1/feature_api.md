# Feature API: eligibility, inference and provenance

| Boundary | Implementation / execution |
|---|---|
| Code | [FastAPI app](../../services/feature_api/app.py), [runtime/backend](../../services/feature_api/runtime.py) |
| Runs on | K3s `iot-features`; Feast SDK reads the native online store and calls the pinned KServe model |
| Input → output | Machine ID → validated eight-feature trace or version-attributed prediction |
| Validation | [Native serving](model_serving.md), [current serving CI](ci_serving.md), [post-restart agent path](../edai-2/agent_runtime_validation.md) |

The FastAPI service reads eight native Feast features by machine ID, validates their event timestamps and arrival context, then calls a fixed private KServe endpoint. Async routes offload synchronous SDK/network work and bound in-flight backend operations.

The runtime separately checks the simulated event clock and the real preparation lease. It rejects stale/future/incomplete features, mismatched model pins and stopped-machine inference. Native cohort checks cover 200 machines:195 valid predictions and five stopped-machine 409 responses, plus malformed/unknown IDs and unavailable upstream state.

The first native API evidence belongs to its original model/source version; subsequent serving CI and fresh demo checks establish the model 6 pin. A generated manifest or an old successful receipt does not prove current readiness. The current architecture links the route, runtime, backend, binding and numeric model code so a reviewer can follow one request.

## Two prediction cases

The cutoff is the simulated time at which the API decides whether it can score a pump. `event_ts` records when a reading occurred. `received_ts` records when the system received it. The serving preparation job selects the latest status reading where both clocks are at or before the cutoff. The Feature API checks the context and its timestamps, reads the eight rolling inputs and calls KServe only if the status is `operating`. [Status selection](../../feature_store/serving.py#L39) · [Context and feature checks](../../services/feature_api/runtime.py#L45) · [Prediction gate](../../services/feature_api/runtime.py#L92) · [HTTP status mapping](../../services/feature_api/app.py#L28)

| Pump | What was known at the cutoff | Evidence and result |
|---|---|---|
| `P-001` | At **2026-11-29 23:50:00 UTC**, the latest known reading showed `operating`. Its event time was 23:49:00 and it arrived at 23:49:02 UTC. | **Recorded serving demo.** `POST /v1/machines/P-001:predict` returned **HTTP 200** from model version 6. The risk score was `0.10318092377929837`, yielding class `0` at the recorded threshold of `0.7`. [Original HTTP responses](../evidence/final-demo-linux/http-all-machines.json) · [Demo verification](../evidence/final-demo-linux/verification.json) |
| `P-014` | At **2026-10-01 10:50:00 UTC**, the API could see `failed` from 10:49:00, received at 10:49:01. The machine was recorded as `operating` at 10:50:00 but that update arrived at **10:50:02**. | **Local replay of Day2 data.** Feature lookup returned **HTTP 200** with eight inputs. Prediction returned **HTTP 409** with **zero model calls**. The replay used the original hash-checked Parquet to supply the status and feature values to the real API with a test backend for Feast/Redis. [Replay receipt](../evidence/pump-prediction-cases/day2-p014.json) · [Original Day2 input hashes](../evidence/data-platform-review/schema/input-files.json) · [Regression test](../../tests/api/test_feature_api.py#L128) |

The Day2 training cohort used the physical status at 10:50:00 retrospectively and kept that snapshot with target `0`. Only nine readings available by that cutoff contributed to its rolling telemetry summaries. The status gate used what serving knew at the cutoff. [Offline label and cohort](../../pipelines/batch_job.py#L98) · [Feature window](../../pipelines/features.py#L49)

## Commands and recorded examples

Run commands from the repository root unless the example explicitly changes the working directory. Use a fresh output/run name and check the linked runbook before starting platform services. Examples belong to the recorded workload on this page.

```bash
sudo k3s kubectl get pods,svc -n iot-features
sudo k3s kubectl port-forward -n iot-features svc/iot-feature-api --address=127.0.0.1 18082:80
```

## Implementation and evidence

- [Source: services/feature_api/runtime.py](../../services/feature_api/runtime.py)
- [Source: services/feature_api/app.py](../../services/feature_api/app.py)
- [Recorded artifact: feature-api/deployment/verification.json](../evidence/feature-api/deployment/verification.json)
- [Recorded artifact: feature-api/deployment/offline-comparison.json](../evidence/feature-api/deployment/offline-comparison.json)
- [Recorded artifact: feature-api/capture/selected-http-probes.json](../evidence/feature-api/capture/selected-http-probes.json)
- [Recorded artifact: feature-api/capture/capture-state.json](../evidence/feature-api/capture/capture-state.json)
- [Source: infra/feature-api/Dockerfile](../../infra/feature-api/Dockerfile)
- [Recorded artifact: feature-api/capture/current-pods.json](../evidence/feature-api/capture/current-pods.json)
- [Recorded artifact: feature-api/capture/capture-repair.json](../evidence/feature-api/capture/capture-repair.json)
- [Source: feature_store/serving.py](../../feature_store/serving.py)
- [Recorded artifact: feature-api/preparation-rejected/console.txt](../evidence/feature-api/preparation-rejected/console.txt)
- [Source: tests/fixtures/feature-api-native-online.json](../../tests/fixtures/feature-api-native-online.json)
- [Recorded artifact: feature-api/pc/tests-console.txt](../evidence/feature-api/pc/tests-console.txt)
- [Recorded artifact: feature-api/pc/coverage.json](../evidence/feature-api/pc/coverage.json)
- [Source: tests/api/test_feature_api.py](../../tests/api/test_feature_api.py)
- [Recorded artifact: feature-api/mutation-initial/verification.json](../evidence/feature-api/mutation-initial/verification.json)
- [Recorded artifact: feature-api/mutation/verification.json](../evidence/feature-api/mutation/verification.json)
- [docs.locust.io / installation.html](https://docs.locust.io/en/stable/installation.html)
- [Source: tests/load/feature_api.py](../../tests/load/feature_api.py)
- [Recorded artifact: feature-api/load/users-1.html](../evidence/feature-api/load/users-1.html)
- [Recorded artifact: feature-api/load/users-10.html](../evidence/feature-api/load/users-10.html)
- [Recorded artifact: feature-api/load/verification.json](../evidence/feature-api/load/verification.json)
- [Source: infra/feature-api/redis.yaml](../../infra/feature-api/redis.yaml)
- [Source: infra/feature-api/deployment.yaml](../../infra/feature-api/deployment.yaml)
- [Source: infra/feature-api/requirements-test.txt](../../infra/feature-api/requirements-test.txt)
- [Source: scripts/verify-feature-api-offline.py](../../scripts/verify-feature-api-offline.py)
- [Recorded artifact: feature-api/capture/manifest.json](../evidence/feature-api/capture/manifest.json)
- [Recorded artifact: feature-api/capture/evidence-map.json](../evidence/feature-api/capture/evidence-map.json)
- [Recorded artifact: feature-api/screenshots/locust-capture.json](../evidence/feature-api/screenshots/locust-capture.json)

## Recorded interface views

These are original captures from the runs described above. Their timestamps, model identities and visible states belong to those runs.

![Recorded machine prediction http200](../evidence/feature-api/screenshots/machine-prediction-http200.jpg)

![Recorded arrival aware feature trace](../evidence/feature-api/screenshots/arrival-aware-feature-trace.jpg)

![Recorded api coverage](../evidence/feature-api/screenshots/api-coverage.jpg)

![Recorded locust 10 users html](../evidence/feature-api/screenshots/locust-10-users-html.jpg)

![Recorded locust 1 user html](../evidence/feature-api/screenshots/locust-1-user-html.jpg)


## Related documentation

[Current architecture](architecture.md) · [Demo and recovery](operations.md) · [Rubric index](rubric_overview.md)

[Original run notes](https://github.com/anle0429/iot-maintenance-platform/blob/a395c4ea47b8f8e235556ab93de3d699ed9df18b/docs/feature-api.md) retain the full historical narrative. Raw evidence files have not been translated or rewritten.
