# POC - OpenTelemetry Auto-Instrumentation

**This directory contains working POC files for OpenTelemetry auto-instrumentation setup**

> **Note:** This POC requires the following repositories:
> - **Tools Repository:** https://github.com/Accenture-NEU/312826_Tools
> - **Control Tower Repository:** https://github.com/Accenture-NEU/312826_Control-Tower

---

## Directory Structure

```
poc_auto_instrumentation_otel/
├── connectors_changes/       # Connectors service changes
├── tools_changes/            # Tools service changes
└── control_tower_changes/    # Control Tower changes
```

---

## How to Use These Files

### Replace Original Files with POC Files

Copy these POC files to their original locations to test the setup:

#### **Connectors Service**

```bash
# From: poc_auto_instrumentation_otel/connectors_changes/
# To: 312826_Connectors/

cp Dockerfile                  ../../Dockerfile
cp docker-compose.yml          ../../docker-compose.yml
cp otel-collector-config.yaml  ../../otel-collector-config.yaml
cp requirements.txt            ../../requirements.txt
cp config.py                   ../../src/reinvention_ai_connectors/config.py
cp tracing_test.py             ../../src/reinvention_ai_connectors/api_endpoints/tracing_test.py
```

#### **Tools Service**

```bash
# From: poc_auto_instrumentation_otel/tools_changes/
# To: 312826_Tools/

cp Dockerfile.api              ../../Tools/docker/Dockerfile.api
cp docker-compose.yml          ../../Tools/docker-compose.yml
cp otel-collector-config.yaml  ../../Tools/otel-collector-config.yaml
cp requirements.txt            ../../Tools/requirements.txt
cp main.py                     ../../Tools/src/reinvention_ai_tools/main.py
```

#### **Control Tower**

```bash
# From: poc_auto_instrumentation_otel/control_tower_changes/
# To: 312826_Control-Tower/

cp docker-compose.yml          ../../Control-Tower/docker-compose.yml
cp otel-collector-config.yaml  ../../Control-Tower/otel-collector-config.yaml
```

---

## File Mapping Reference

### Connectors Changes

| POC File | Original Location |
|----------|-------------------|
| `Dockerfile` | `312826_Connectors/Dockerfile` |
| `docker-compose.yml` | `312826_Connectors/docker-compose.yml` |
| `otel-collector-config.yaml` | `312826_Connectors/otel-collector-config.yaml` |
| `requirements.txt` | `312826_Connectors/requirements.txt` |
| `config.py` | `312826_Connectors/src/reinvention_ai_connectors/config.py` |
| `tracing_test.py` | `312826_Connectors/src/reinvention_ai_connectors/api_endpoints/tracing_test.py` |

### Tools Changes

| POC File | Original Location |
|----------|-------------------|
| `Dockerfile.api` | `312826_Tools/docker/Dockerfile.api` |
| `docker-compose.yml` | `312826_Tools/docker-compose.yml` |
| `otel-collector-config.yaml` | `312826_Tools/otel-collector-config.yaml` |
| `requirements.txt` | `312826_Tools/requirements.txt` |
| `main.py` | `312826_Tools/src/reinvention_ai_tools/main.py` |

### Control Tower Changes

| POC File | Original Location |
|----------|-------------------|
| `docker-compose.yml` | `312826_Control-Tower/docker-compose.yml` |
| `otel-collector-config.yaml` | `312826_Control-Tower/otel-collector-config.yaml` |

---

## Testing the POC

### Step 1: Start Control Tower (Required)

```bash
cd 312826_Control-Tower
docker-compose up -d
```

**Wait for services to be healthy:**
```bash
docker-compose ps
```

### Step 2: Start Connectors

```bash
cd 312826_Connectors
docker-compose up -d
```

### Step 3: Start Tools

```bash
cd 312826_Tools
docker-compose up -d
```

### Step 4: Test Distributed Tracing

```bash
# Test distributed tracing between Connectors and Tools
curl http://localhost:8004/v1/test/tools-trace
```

**Expected response:**
```json
{
  "status": "success",
  "message": "Successfully called Tools API - check Jaeger for distributed trace",
  "tracing_info": {
    "trace_context_propagated": true
  }
}
```

### Step 5: Verify in Observability Tools

**Jaeger (Traces):**
```
http://localhost:16686
```
- Search for service: `connectors` or `tools-api`
- You should see the distributed trace with both services

**Grafana (Logs & Metrics):**
```
http://localhost:3000
```
- Default credentials: `admin` / `admin`
- Add Loki, Prometheus, Jaeger datasources
- Query logs: `{service_name="connectors"}`
- Check for trace correlation (clickable trace IDs)

**Prometheus (Metrics):**
```
http://localhost:9090
```
- Query: `http_server_duration_milliseconds_count{service_name="connectors"}`

**Loki (Logs):**
```
http://localhost:3100
```
- Query: `{service_name="connectors"}`

---

## What Changed in POC

### Key Changes:

1. **OpenTelemetry Auto-Instrumentation:**
   - Added `opentelemetry-distro` and `opentelemetry-exporter-otlp`
   - Wrapped application with `opentelemetry-instrument`

2. **Environment Variables:**
   - 12 OTEL variables for configuration
   - Header sanitization for security
   - Logging auto-instrumentation enabled

3. **Collector Configuration:**
   - Edge collectors per service (Connectors, Tools)
   - Central collector (Control Tower)
   - Routes: Traces → Jaeger, Logs → Loki, Metrics → Prometheus

4. **Prometheus Configuration:**
   - Added `--web.enable-remote-write-receiver` flag
   - Enables OTEL collector to push metrics

5. **Logging Setup:**
   - Added `logging.getLogger().setLevel(logging.INFO)` in code
   - Enables log capture by OpenTelemetry

---

## Troubleshooting

### Services not starting?

```bash
# Check logs
docker-compose logs -f [service-name]

# Check if ports are already in use
docker ps
```

### No traces appearing?

```bash
# Check OTEL environment variables
docker-compose exec connectors env | grep OTEL

# Check collector is running
docker-compose ps | grep otel
```

### No logs in Loki?

```bash
# Verify logging is enabled
docker-compose exec connectors env | grep OTEL_PYTHON_LOGGING

# Check collector logs
docker-compose logs otel-collector
```

---

## Documentation

For detailed explanations, see:
- `AUTO_INSTRUMENTATION_SETUP.md` - Main setup guide
- `OTEL_ENV_VARIABLES.md` - Environment variables explained
- `OTEL_COLLECTOR_CONFIG.md` - Collector configuration
- `GRAFANA_DATASOURCES_SETUP.md` - Grafana setup
- `TRACE_ID_EXTRACTION.md` - Extract trace IDs

---

**Status:** ✅ Tested and working  
**Last Updated:** March 19, 2026
