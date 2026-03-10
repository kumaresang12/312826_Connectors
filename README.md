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

```python
from reinvention_ai_connectors import ConnectorConfig
from reinvention_ai_connectors.services.http import HttpConnector

config = ConnectorConfig(
    name="my-api",
    credentials={"api_key": "your-api-key"},
    options={"base_url": "https://api.example.com"},
)

async with HttpConnector(config) as connector:
    response = await connector.get("/users")
    print(response.json())
```

## Custom Connectors

```python
from reinvention_ai_connectors import BaseConnector, ConnectorConfig
from reinvention_ai_connectors.registry import register_connector

@register_connector("my-service")
class MyServiceConnector(BaseConnector):
    name = "my-service"

    async def connect(self):
        # Initialize your client
        self._client = MyClient()
        self._connected = True

    async def disconnect(self):
        await self._client.close()
        self._connected = False

    async def health_check(self):
        # Implement health check
        pass
```

## License

UNLICENSED - Proprietary software of Reinvention.AI

---