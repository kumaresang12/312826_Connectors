# Welcome to the Connectors Module of ReInvention.AI Platform

Connectors is a standalone connector execution boundary product that provides:
•	Safe, repeatable connectivity to external systems and partner MCP servers.
•	Safe, repeatable connectivity to internal tool servers when they are onboarded and governed as if they were external systems.
•	A connector gateway that enforces authentication, authorization, audit, and policy controls at the boundary.
  - connector capabilities
  - supported operations/resources
  - schema contracts and versioning
•	Request/response filtering and data minimization to prevent exfiltration and leakage.
This product is independently marketable as:
•	“Enterprise integration gateway for AI workflows”
•	“Governed connector plane with audit and compliance evidence”
•	“Partner MCP connectivity boundary”

## Repository Overview
This repository is structured to ensure efficient navigation and quick access to relevant production code. It is maintained with a focus on clarity, organization, and adherence to best practices.

### Key Features:
- **Source Code Only**: This repository is strictly for source code. Please avoid committing any artifacts.
- **Branching Strategy**: We follow a structured branching model with the following branches ([DevOps principles](https://acn-reinvention-ai.atlassian.net/wiki/spaces/RIAI/pages/51183640/DevOps+principles)):
  - `dev`: For ongoing development.
  - `release`: For preparing production-ready releases.
  - `main`: The stable branch for production.
  - Additional version-related branches may be introduced post-General Availability (GA).
- **Code Ownership**: The `CODEOWNERS` file defines the responsible individuals or teams for maintaining the repository and ensuring compliance with established rules.
- **Dynamic Application Scans**: Bruno collections are maintained in a dedicated folder to support dynamic application scanning needs.

## Development Guidelines
- Follow the [DevOps principles of the ReInvention.AI platform](DevOps principles - Reinvention_AI - Confluence).
- Keep the repository clean and organized for efficient collaboration.
- Leverage templates and actions from the following resources:
  - [Architecture Blueprints](https://github.com/Accenture-NEU/312826_architecture_blueprints)
  - [CI/CD Actions](https://github.com/Accenture-NEU/312826_ci-cd)

## Continuous Integration (CI) Pipeline
As a contributor, you are responsible for the CI pipeline. Ensure that all changes are matching the guidelines in each static branch. Inform the `neu.riai.devops` team about any newly added artifacts that require deployment pipelines into environments.

## Features

- 🔌 **Pre-Built Connectors** - Ready-to-use integrations
- 🔐 **Secure Auth** - Built-in credential management
- ♻️ **Connection Pooling** - Efficient resource management
- 🏥 **Health Checks** - Built-in connection monitoring
- 🔄 **Retry Logic** - Automatic retry with backoff

## Installation

```bash
# Base package
uv add reinvention-ai-connectors

# With specific service support
uv add "reinvention-ai-connectors[slack,github,notion]"
```

## Available Connectors

| Connector | Package | Status |
|-----------|---------|--------|
| HTTP/REST | built-in | ✅ Stable |
| Slack | `[slack]` | 🚧 Coming Soon |
| GitHub | `[github]` | 🚧 Coming Soon |
| Notion | `[notion]` | 🚧 Coming Soon |
| Google | `[google]` | 🚧 Coming Soon |
| AWS | `[aws]` | 🚧 Coming Soon |
| Azure | `[azure]` | 🚧 Coming Soon |

## Quick Start

Invoke a registered connector operation via the REST API:

```python
import httpx
import uuid

payload = {
    "idempotency_key": f"{uuid.uuid4()}-step1-1",
    "tenant_id": "my-tenant",
    "region": "US-EAST",
    "classification": "Internal",
    "trace_id": str(uuid.uuid4()),
    "invocation_id": str(uuid.uuid4()),
    "connector_id": "my-api-connector",
    "operation": "get_users",
    "input": {},
    "token_ref": "my-tenant:my-api-connector:prod",
}

async with httpx.AsyncClient(base_url="http://localhost:8000") as client:
    response = await client.post(
        "/v1/invoke",
        json=payload,
        headers={"Authorization": "Bearer <token>"},
    )
    print(response.json())
```

Or build and validate the request using the package's Pydantic schemas:

```python
from reinvention_ai_connectors.schemas.invoke import InvokeRequest, InvokeResponse, Region, Classification
import uuid

request = InvokeRequest(
    idempotency_key=f"{uuid.uuid4()}-step1-1",
    tenant_id="my-tenant",
    region=Region.US_EAST,
    classification=Classification.INTERNAL,
    trace_id=str(uuid.uuid4()),
    invocation_id=str(uuid.uuid4()),
    connector_id="my-api-connector",
    operation="get_users",
    input={},
    token_ref="my-tenant:my-api-connector:prod",
)
```

## Registering a Connector

Use the catalog API to register a new connector:

```python
import httpx
from reinvention_ai_connectors.schemas.catalog import ConnectorDescriptor, OperationDescriptor

descriptor = ConnectorDescriptor(
    name="my-api-connector",
    version="1.0.0",
    provider_type="api",
    auth_type="api_key",
    transport_type="https",
    base_url="https://api.example.com",
    pii_handling="not_supported",
    operations=[
        OperationDescriptor(
            name="get_users",
            operation_type="read",
            path="/users",
            method="GET",
        )
    ],
)

async with httpx.AsyncClient(base_url="http://localhost:8000") as client:
    response = await client.post(
        "/v1/catalog/register",
        json=descriptor.dict(),
        headers={"Authorization": "Bearer <token>"},
    )
    print(response.json())
```

## License

UNLICENSED - Proprietary software of Reinvention.AI

---