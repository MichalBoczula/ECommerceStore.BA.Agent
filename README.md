# ECommerceStore.BA.Agent

Python runtime for the ECommerce Store business analyst, packaged for Microsoft Foundry Hosted Agents. The starter returns a fixed response for local smoke tests and runs with SDK observability disabled. The BA workflow, prompt and model configuration are the next change. Docker Hub publishing, Foundry deployment and telemetry follow separately.

## Run locally

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) `0.12.18`. The repository pins Python `3.14.7`.

```sh
uv sync --locked
uv run --locked python -m ecommerce_store_ba_agent.main
```

Check the Foundry readiness probe and Responses endpoint in a second shell.

```sh
curl --fail http://localhost:8088/readiness
curl --fail http://localhost:8088/responses \
  -H 'Content-Type: application/json' \
  -d '{"input":"Smoke test","store":false}'
```

The response contains the output text `BA agent runtime is ready.`

## Check the project

```sh
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked pytest
```

## Run the container

Build for the `linux/amd64` platform used by [Foundry Hosted Agents](https://learn.microsoft.com/en-us/azure/foundry/agents/how-to/deploy-hosted-agent).

```sh
docker build --platform linux/amd64 -t ecommerce-store-ba-agent:local .
docker run --rm --platform linux/amd64 -p 8088:8088 ecommerce-store-ba-agent:local
```

Use the same readiness and Responses checks against the running container.
