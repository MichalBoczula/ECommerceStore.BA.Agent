# ECommerceStore.BA.Agent

Python runtime for the ECommerce Store business analyst, packaged for Microsoft Foundry Hosted Agents. It takes the BA API's `knowledgeEvidence` and optional `jiraRequirements`, calls the model once, and validates the resulting `ProcessDraft` and its citations. BA API owns snapshots, draft persistence, approvals and publication. The agent reads its instructions from `src/ecommerce_store_ba_agent/process-agent.md`.

## Run locally

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) `0.12.18` and log in with `az login` to call a real Foundry model. The repository pins Python `3.14.7`.

| Environment variable | Purpose |
| --- | --- |
| `FOUNDRY_PROJECT_ENDPOINT` | Project URL ending in `/api/projects/<project>`. Foundry injects this when hosted. |
| `MODEL_DEPLOYMENT_NAME` | Project model deployment. Defaults to `gpt-6-luna` and can be overridden per environment. |
| `BA_MAX_OUTPUT_TOKENS` | Model output budget. Defaults to `6000`. |
| `APPLICATIONINSIGHTS_CONNECTION_STRING` | Enables the SDK telemetry exporter. Foundry injects it when Application Insights is connected. |

```sh
uv sync --locked
export FOUNDRY_PROJECT_ENDPOINT='https://<account>.services.ai.azure.com/api/projects/<project>'
uv run --locked python -m ecommerce_store_ba_agent.main
```

Check the Foundry readiness probe and Responses endpoint in a second shell.

```sh
curl --fail http://localhost:8088/readiness
uv run --locked python -c 'import json; from pathlib import Path; print(json.dumps({"input": Path("tests/fixtures/create-mobile-phone-evidence.json").read_text(encoding="utf-8"), "store": False}))' \
  | curl --fail http://localhost:8088/responses \
      -H 'Content-Type: application/json' \
      -H 'x-client-run-id: 2c07fb75-43c7-4cae-8a2f-d5ea18425903' \
      --data-binary @-
```

Read the draft JSON from the `output_text` when the response status is `completed`. A model that stops early produces `incomplete`. Other draft failures produce `failed` with a short `ba_error_code` in response metadata.

## Tracing

The agent joins an incoming W3C `traceparent` and records the BA UUID from `x-client-run-id` as `ba.run_id`. It emits `ba.generate_draft`, `ba.model_call`, and `ba.validate_draft` spans. Model spans include latency, the deployment name, provider status and request ID, and token counts when available. Draft validation records a result or a stable error code. The runtime disables SDK message-content capture and emits neither prompt, evidence nor draft text in its spans.

When deploying, connect the Foundry project to Application Insights backed by `law-ecommercestore-dev`. In workspace Logs, find a run by `tostring(Properties["ba.run_id"])` and use its `OperationId` to find the other spans. Exporter and caller correlation are part of the DEV smoke test.

## Check the project

```sh
bash scripts/ci.sh
```

The tests use a simulated Foundry response and an in-memory span exporter, so they run without Azure credentials.

## CI and Docker Hub

GitHub Actions runs four jobs in order.

1. **Test and package** runs Ruff, pytest, and the wheel build.
2. **Build image** builds the `linux/amd64` image and uploads its archive.
3. **Smoke test and scan** verifies the archive checksum, smoke-tests the image offline, and scans it with Trivy. Fixable high or critical vulnerabilities block publication.
4. **Publish to Docker Hub** verifies the archive checksum and the scanned image ID, then publishes the image to `docker.io/<DOCKER_USER>/ecommerce-store-ba-agent` with the commit SHA as its tag. This job runs for pushes and manual runs on `main`. Pushes also update `latest`.

Set `DOCKER_USER` and `DOCKER_TOKEN` as GitHub Actions secrets for this repository to enable publication. Use the `imageReference` value in the `image-reference` workflow artifact to deploy the immutable Docker Hub digest.

## Run the container

Build for the `linux/amd64` platform used by [Foundry Hosted Agents](https://learn.microsoft.com/en-us/azure/foundry/agents/how-to/deploy-hosted-agent).

```sh
docker build --platform linux/amd64 -t ecommerce-store-ba-agent:local .
docker run --rm --platform linux/amd64 -p 8088:8088 \
  -e FOUNDRY_PROJECT_ENDPOINT -e MODEL_DEPLOYMENT_NAME \
  ecommerce-store-ba-agent:local
```

The container can serve readiness with the project configuration. Live model calls also require an Azure credential available inside the container.

### Diagnose a rejected draft

For `invalid_schema`, inspect `ba.generate_draft` or `ba.validate_draft`. The attributes
`ba.validation.path`, `ba.validation.kind` and `ba.validation.count` describe the first
failure and the total number of validation errors. The Responses failure metadata
carries the same values as strings in `ba_validation_path`, `ba_validation_kind`
and `ba_validation_count`. Paths use zero-based indexes. For example, `steps.0.label`
with `missing` means the first step lacks a label. Graph checks use `root` and a
rule code such as `transition_endpoint`. Unknown keys are masked. Never log the
model output, validation messages, or the evidence to investigate these failures.
