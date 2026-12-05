# Infrastructure and delivery

Configuration is grouped by deployed responsibility. Dockerfiles and dependency pins describe runtime images; Helm describes workloads; Terraform and Ansible describe the retained cloud/host layers. The command entry points under [scripts](../scripts/README.md) apply and verify those boundaries.

| Directory | Responsibility |
|---|---|
| [gcp](gcp/), [ansible](ansible/) | CPU/GPU resource configuration, host storage/runtime and worker roles |
| [charts](charts/), [agents](agents/) | Helm workloads, agent/worker configuration and release values |
| [ci](ci/) | Jenkinsfiles, immutable release contracts and test/build/deploy images |
| [feature-api](feature-api/), [predictor](predictor/), [drift-api](drift-api/), [mcp](mcp/) | API/service image and deployment assets |
| [llm](llm/), [llm-ab](llm-ab/), [rag](rag/) | Model serving, bounded comparisons and reference-pipeline pins |
| [gateway](gateway/), [security](security/), [mesh](mesh/), [policy](policy/) | Private routes, Vault consumers, network controls and admission rules |
| [observability](observability/), [llm-observability](llm-observability/) | Metrics/logs/traces, dashboard assets and observer pipelines |
| [spark](spark/), [flink](flink/), [airflow](airflow/), [datahub](datahub/) | Data-processing, scheduling and governance runtime assets |

See [recorded infrastructure execution](../docs/edai-2/llm_infrastructure_evidence.md), [private gateway](../docs/edai-2/agent_gateway.md) and [operations](../docs/edai-1/operations.md). Resource templates do not establish deployment by themselves. Credentials, Terraform state, descriptors and bulk runtime outputs stay local.

The default Ansible bootstrap expects a 500 GiB data disk and a 150 GiB scratch disk. The Terraform `standard` and `accelerated` profiles define both disks. The `basic` profile defines the data disk only and cannot use the default disk list. Check the selected profile and approved lab configuration before provisioning. [Capacity profiles](gcp/capacity-profiles.json) · [Bootstrap disk requirements](ansible/bootstrap.yml)
