# OpenTelemetry Environment Variables - Quick Guide

**Concise reference for OTEL environment variables**

---

## Core Variables (Required)

### OTEL_SERVICE_NAME
**Purpose:** Identifies your service in traces/metrics/logs

**Example:**
```yaml
OTEL_SERVICE_NAME=connectors
```

**Best Practice:** Use kebab-case, be descriptive

---

### OTEL_TRACES_EXPORTER
**Purpose:** Where to send traces

**Options:** `otlp`, `jaeger`, `zipkin`, `console`, `none`

**Example:**
```yaml
OTEL_TRACES_EXPORTER=otlp  # Recommended
```

---

### OTEL_METRICS_EXPORTER
**Purpose:** Where to send metrics

**Options:** `otlp`, `prometheus`, `console`, `none`

**Example:**
```yaml
OTEL_METRICS_EXPORTER=otlp
```

---

### OTEL_LOGS_EXPORTER
**Purpose:** Where to send logs

**Options:** `otlp`, `console`, `none`

**Example:**
```yaml
OTEL_LOGS_EXPORTER=otlp
```

---

## Exporter Configuration

### OTEL_EXPORTER_OTLP_ENDPOINT
**Purpose:** Collector URL

**Format:** `http://hostname:port`

**Example:**
```yaml
# Inside Docker network
OTEL_EXPORTER_OTLP_ENDPOINT=http://otel-collector:4317

# External
OTEL_EXPORTER_OTLP_ENDPOINT=https://otel.example.com:4317
```

**Common Mistake:** Using external port (6317) instead of internal (4317) from inside Docker

---

### OTEL_EXPORTER_OTLP_PROTOCOL
**Purpose:** Transport protocol

**Options:** `grpc` (fast), `http/protobuf` (firewall-friendly)

**Example:**
```yaml
OTEL_EXPORTER_OTLP_PROTOCOL=grpc  # Recommended
```

**When to use HTTP:** Internet-facing services, firewall restrictions

---

### OTEL_RESOURCE_ATTRIBUTES
**Purpose:** Metadata added to all telemetry

**Format:** Comma-separated `key=value` pairs

**Example:**
```yaml
OTEL_RESOURCE_ATTRIBUTES=service.namespace=reinvention-ai,deployment.environment=production,service.product=connectors,service.version=1.0.0
```

**Common Attributes:**
- `service.namespace` - Group related services
- `deployment.environment` - prod, staging, dev
- `service.product` - Product/module name
- `service.version` - Release version

---

## Python-Specific Variables

### OTEL_PYTHON_INSTRUMENTATIONS
**Purpose:** List libraries to auto-instrument

**Format:** Comma-separated (no spaces)

**Example:**
```yaml
OTEL_PYTHON_INSTRUMENTATIONS=httpx,fastapi,sqlalchemy,redis
```

**Available:**
- `fastapi` - HTTP server
- `httpx` - HTTP client
- `sqlalchemy` - Database
- `redis` - Redis cache
- `kafka-python` - Kafka
- `celery` - Background tasks

**Why explicit?** Faster startup, predictable behavior

---

### OTEL_PYTHON_INSTRUMENTATION_HTTPX_CAPTURE_HEADERS_SANITIZE_FIELDS
**Purpose:** Hide sensitive headers in traces

**Format:** Comma-separated header names

**Example:**
```yaml
# Recommended (security)
OTEL_PYTHON_INSTRUMENTATION_HTTPX_CAPTURE_HEADERS_SANITIZE_FIELDS=authorization,cookie,x-api-key,x-auth-token

# Insecure (debugging only)
OTEL_PYTHON_INSTRUMENTATION_HTTPX_CAPTURE_HEADERS_SANITIZE_FIELDS=
```

**Always sanitize:** `authorization`, `cookie`, `x-api-key`, `x-auth-token`, `x-csrf-token`

---

### OTEL_PYTHON_LOGGING_AUTO_INSTRUMENTATION_ENABLED
**Purpose:** Capture application logs

**Options:** `true`, `false`

**Example:**
```yaml
OTEL_PYTHON_LOGGING_AUTO_INSTRUMENTATION_ENABLED=true
```

**Requirement:** Configure logging in code
```python
import logging
logging.getLogger().setLevel(logging.INFO)
```

---

### OTEL_LOG_LEVEL
**Purpose:** OTEL SDK verbosity (not app logs)

**Options:** `debug`, `info`, `warn`, `error`, `none`

**Example:**
```yaml
# Production
OTEL_LOG_LEVEL=info

# Debugging OTEL issues
OTEL_LOG_LEVEL=debug
```

---

### OTEL_PYTHON_LOG_LEVEL
**Purpose:** Minimum app log level to capture

**Options:** `debug`, `info`, `warn`, `error`

**Example:**
```yaml
# Production
OTEL_PYTHON_LOG_LEVEL=info

# Development
OTEL_PYTHON_LOG_LEVEL=debug
```

---

## Complete Examples

### Minimum (Development)
```yaml
OTEL_SERVICE_NAME=my-service
OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4317
OTEL_EXPORTER_OTLP_PROTOCOL=grpc
OTEL_TRACES_EXPORTER=otlp
OTEL_METRICS_EXPORTER=otlp
OTEL_LOGS_EXPORTER=otlp
```

### Production (Recommended)
```yaml
# Core
OTEL_SERVICE_NAME=connectors
OTEL_TRACES_EXPORTER=otlp
OTEL_METRICS_EXPORTER=otlp
OTEL_LOGS_EXPORTER=otlp

# Exporter
OTEL_EXPORTER_OTLP_ENDPOINT=http://otel-collector:4317
OTEL_EXPORTER_OTLP_PROTOCOL=grpc

# Metadata
OTEL_RESOURCE_ATTRIBUTES=service.namespace=reinvention-ai,deployment.environment=production,service.product=connectors

# Logging
OTEL_LOG_LEVEL=info
OTEL_PYTHON_LOGGING_AUTO_INSTRUMENTATION_ENABLED=true
OTEL_PYTHON_LOG_LEVEL=info

# Python Instrumentation
OTEL_PYTHON_INSTRUMENTATIONS=httpx,fastapi,sqlalchemy,redis
OTEL_PYTHON_INSTRUMENTATION_HTTPX_CAPTURE_HEADERS_SANITIZE_FIELDS=authorization,cookie,x-api-key,x-auth-token
```

---

## Variables You DON'T Need

### These are defaults (can remove):

```yaml
# ❌ Remove - it's the default
OTEL_PROPAGATORS=tracecontext,baggage

# ❌ Remove - redundant with OTEL_PYTHON_INSTRUMENTATIONS
OTEL_PYTHON_HTTPX_INSTRUMENT=true
OTEL_PYTHON_FASTAPI_INSTRUMENT=true
```

---

## Quick Troubleshooting

| Issue | Check Variable | Fix |
|-------|---------------|-----|
| No traces | `OTEL_TRACES_EXPORTER` | Set to `otlp` |
| Wrong endpoint | `OTEL_EXPORTER_OTLP_ENDPOINT` | Use `otel-collector:4317` (internal) |
| No logs | `OTEL_PYTHON_LOGGING_AUTO_INSTRUMENTATION_ENABLED` | Set to `true` |
| Secrets visible | `OTEL_PYTHON_INSTRUMENTATION_HTTPX_CAPTURE_HEADERS_SANITIZE_FIELDS` | Add sensitive headers |
| Wrong service name | `OTEL_SERVICE_NAME` | Set descriptive name |

---

## Port Reference

| Protocol | Port | Use |
|----------|------|-----|
| gRPC (internal) | 4317 | App → Collector |
| HTTP (internal) | 4318 | Alternative transport |
| Metrics | 8888 | Collector's own metrics |

**Inside Docker:** Always use `4317` (internal port)  
**From host:** Use mapped external port (e.g., `6317`)

---

**For detailed explanations, see:** `AUTO_INSTRUMENTATION_SETUP.md`
