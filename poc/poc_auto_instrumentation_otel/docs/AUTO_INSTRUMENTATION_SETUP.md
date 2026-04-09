# OpenTelemetry Auto-Instrumentation Setup Guide

**Quick guide to understanding how OpenTelemetry auto-instrumentation works in our microservices**

---

## Overview

OpenTelemetry auto-instrumentation automatically captures traces, metrics, and logs from your Python application **without code changes**. It works by wrapping your application at startup.

---

## Architecture Flow

```
┌─────────────────────────────────────────────────────────────────┐
│                    Your Python Application                       │
│  ┌────────────────────────────────────────────────────────────┐ │
│  │  OpenTelemetry Auto-Instrumentation Wrapper                │ │
│  │  (Automatically captures HTTP, DB, Redis, etc.)            │ │
│  │  ┌──────────────────────────────────────────────────────┐  │ │
│  │  │           Your FastAPI Application                    │  │ │
│  │  │  @app.get("/health")                                  │  │ │
│  │  │  def health(): return {"status": "ok"}                │  │ │
│  │  └──────────────────────────────────────────────────────┘  │ │
│  └────────────────────────────────────────────────────────────┘ │
└──────────────────────────┬──────────────────────────────────────┘
                           │ Telemetry Data (OTLP/gRPC)
                           ↓
        ┌──────────────────────────────────────┐
        │   OpenTelemetry Collector (Edge)     │
        │   - Receives: Traces, Metrics, Logs  │
        │   - Batches and forwards             │
        └────────────┬─────────────────────────┘
                     │
                     ↓
        ┌──────────────────────────────────────┐
        │  OpenTelemetry Collector (Central)   │
        │  - Routes to appropriate backends     │
        └────┬────────┬────────┬────────────────┘
             │        │        │
      ┌──────┘        │        └────────┐
      ↓               ↓                 ↓
  ┌────────┐    ┌─────────┐      ┌──────────┐
  │ Jaeger │    │  Loki   │      │Prometheus│
  │(Traces)│    │ (Logs)  │      │(Metrics) │
  └───┬────┘    └────┬────┘      └────┬─────┘
      │              │                 │
      └──────────────┴─────────────────┘
                     │
                     ↓
            ┌─────────────────┐
            │     Grafana     │
            │  (Visualization)│
            └─────────────────┘
```

**Note:** You can also send directly from a single collector to backends (Jaeger, Loki, Prometheus) without the two-tier setup. The two-tier approach provides better resilience and scalability for production environments.

---

## Required Packages

Install these packages in your Python environment:

```bash
pip install opentelemetry-distro opentelemetry-exporter-otlp
```

Then auto-install instrumentation libraries:

```bash
opentelemetry-bootstrap -a install
```

This will install all necessary instrumentation packages based on your dependencies (FastAPI, SQLAlchemy, Redis, httpx, etc.)

---

## How to Launch Python Service with Auto-Instrumentation

**Dockerfile:**

```dockerfile
FROM python:3.12-slim

# Install your application dependencies
COPY requirements.txt .
RUN pip install -r requirements.txt

# Install OpenTelemetry auto-instrumentation
RUN pip install opentelemetry-distro opentelemetry-exporter-otlp

# Auto-install instrumentation libraries
RUN opentelemetry-bootstrap -a install

# Copy application code
COPY . /app
WORKDIR /app

# Launch with auto-instrumentation
CMD ["opentelemetry-instrument", "uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
```

---

## Required Environment Variables

**docker-compose.yml:**

```yaml
services:
  api:
    build: .
    environment:
      # Core
      - OTEL_SERVICE_NAME=connectors
      - OTEL_TRACES_EXPORTER=otlp
      - OTEL_METRICS_EXPORTER=otlp
      - OTEL_LOGS_EXPORTER=otlp
      
      # Exporter
      - OTEL_EXPORTER_OTLP_ENDPOINT=http://otel-collector:4317
      - OTEL_EXPORTER_OTLP_PROTOCOL=grpc
      
      # Resource Attributes (metadata)
      - OTEL_RESOURCE_ATTRIBUTES=service.namespace=reinvention-ai,deployment.environment=production
      
      # Logging
      - OTEL_LOG_LEVEL=info
      - OTEL_PYTHON_LOGGING_AUTO_INSTRUMENTATION_ENABLED=true
      - OTEL_PYTHON_LOG_LEVEL=info
      
      # Python Instrumentations
      - OTEL_PYTHON_INSTRUMENTATIONS=httpx,fastapi,sqlalchemy,redis
      - OTEL_PYTHON_INSTRUMENTATION_HTTPX_CAPTURE_HEADERS_SANITIZE_FIELDS=authorization,cookie,x-api-key,x-auth-token
```

**→ See `OTEL_ENV_VARIABLES.md` for detailed explanations of each variable**

---

## How to Run

### Step 1: Build Docker Image

```bash
docker-compose build
```

### Step 2: Start Services

```bash
docker-compose up -d
```

The `opentelemetry-instrument` command in your Dockerfile will automatically:

1. Detect your Python libraries (FastAPI, SQLAlchemy, Redis, httpx, etc.)
2. Wrap them with instrumentation
3. Start capturing traces, metrics, and logs
4. Send telemetry to the OTEL Collector

### Step 3: Verify It's Working

```bash
# Test your API
curl http://localhost:8004/health

# Check Jaeger UI
open http://localhost:16686

# Check Grafana
open http://localhost:3000
```

### Logs Configuration (Important)

For logs to be captured, configure logging in your Python code:

```python
# main.py
import logging

# Configure root logger
logging.getLogger().setLevel(logging.INFO)

# Create logger for your module
logger = logging.getLogger(__name__)

@app.get("/health")
def health():
    logger.info("Health check called")  # This will be captured
    return {"status": "ok"}
```

---

## What Gets Automatically Captured

When auto-instrumentation is enabled, it automatically captures:

### HTTP Requests (FastAPI)

- Request method, path, status code
- Request/response headers (sanitized)
- Response time
- Request body size

### Database Queries (SQLAlchemy)

- SQL statements
- Query duration
- Database name
- Connection details

### Redis Operations

- Commands (GET, SET, etc.)
- Keys accessed
- Operation duration

### Outbound HTTP Calls (httpx)

- Target URL
- Method, status code
- Request/response time
- Headers (sanitized)

### Application Logs

- Log messages with levels (INFO, ERROR, etc.)
- Automatic correlation with trace_id and span_id
- Log context and metadata

---

## Troubleshooting

### No traces appearing?

**Check 1:** Verify environment variables are set

```bash
docker exec your-service env | grep OTEL
```

**Check 2:** Ensure collector endpoint is correct

```yaml
OTEL_EXPORTER_OTLP_ENDPOINT=http://otel-collector:4317  # Use service name, not localhost
```

**Check 3:** Check service logs for OTEL errors

```bash
docker logs your-service | grep -i otel
```

---

### Logs not appearing?

**Make sure logging is configured in your code:**

```python
import logging

# Must be at module level, before creating logger
logging.getLogger().setLevel(logging.INFO)

logger = logging.getLogger(__name__)

@app.get("/health")
def health():
    logger.info("Health check called")
    return {"status": "ok"}
```

**Check environment variable:**

```yaml
OTEL_PYTHON_LOGGING_AUTO_INSTRUMENTATION_ENABLED=true  # Must be true
```

---

### High CPU/Memory usage?

Reduce instrumentation scope to only essential libraries:

```yaml
OTEL_PYTHON_INSTRUMENTATIONS=fastapi,sqlalchemy  # Remove unused ones
```

---

## Complete Example

See working examples in POC folders:

- `312826_Connectors/poc/`
- `312826_Tools/poc/`

---

## Next Steps

1. **Environment variables explained** → `OTEL_ENV_VARIABLES.md`
2. **Grafana & datasources setup** → `GRAFANA_DATASOURCES_SETUP.md`
3. **Extract trace IDs in code** → `TRACE_ID_EXTRACTION.md`
4. **Collector configuration** → `OTEL_COLLECTOR_CONFIG.md`

---

