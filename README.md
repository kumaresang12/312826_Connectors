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

---

Thank you for contributing to the Connectors Module! Your efforts help us build a connected and efficient ecosystem.