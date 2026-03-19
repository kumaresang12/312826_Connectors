# OpenTelemetry Collector Configuration Guide

**Understanding OTEL Collector configuration**

---

## Overview

The OpenTelemetry Collector is a vendor-agnostic agent that receives, processes, and exports telemetry data. It's configured via YAML.

---

## Configuration Structure

```yaml
receivers:     # How data enters the collector
processors:    # How data is transformed
exporters:     # Where data goes
extensions:    # Additional features (health checks, etc.)
service:       # Ties everything together in pipelines
```

---

## Receivers

**Purpose:** Define how the collector receives telemetry data

### OTLP Receiver (Most Common)

```yaml
receivers:
  otlp:
    protocols:
      grpc:
        endpoint: 0.0.0.0:4317  # Listen on all interfaces, port 4317
      http:
        endpoint: 0.0.0.0:4318  # Alternative HTTP endpoint
```

**Explanation:**
- `0.0.0.0` - Listen on all network interfaces
- `4317` - Standard gRPC port for OTLP
- `4318` - Standard HTTP port for OTLP

**When to use:**
- gRPC (4317): Internal services, high throughput
- HTTP (4318): Internet-facing, firewall restrictions

---

## Processors

**Purpose:** Transform, filter, or enrich data before export

### Common Processors

#### 1. Batch Processor (Essential)
```yaml
processors:
  batch:
    timeout: 10s              # Send batch every 10 seconds
    send_batch_size: 1024     # Or when batch reaches 1024 items
    send_batch_max_size: 2048 # Maximum batch size
```

**Why needed:** Reduces network calls, improves throughput

**Tuning:**
- **High throughput:** Larger batch sizes (1024-2048)
- **Low latency:** Smaller timeout (1-5s)

---

#### 2. Resource Processor
```yaml
processors:
  resource:
    attributes:
      - key: deployment.environment
        value: production
        action: upsert
      - key: service.namespace
        value: reinvention-ai
        action: upsert
```

**Purpose:** Add metadata to all telemetry

**Actions:**
- `upsert` - Add or update
- `insert` - Add only if doesn't exist
- `delete` - Remove attribute

---

#### 3. Memory Limiter (Important)
```yaml
processors:
  memory_limiter:
    check_interval: 1s      # Check memory every second
    limit_mib: 512          # Hard limit: 512 MB
    spike_limit_mib: 128    # Allow 128 MB spike
```

**Purpose:** Prevent OOM (Out of Memory) crashes

**When limit reached:** Drops data to stay within bounds

---

## Exporters

**Purpose:** Send data to backends (Jaeger, Loki, Prometheus)

### OTLP Exporter (Forward to another collector)

```yaml
exporters:
  otlp/control-tower:
    endpoint: control-tower-otel-collector:4317
    tls:
      insecure: true  # No TLS (internal network)
    retry_on_failure:
      enabled: true
      initial_interval: 5s
      max_interval: 30s
```

**Use case:** Edge collector → Central collector

---

### Jaeger Exporter (Traces)

```yaml
exporters:
  otlp/jaeger:
    endpoint: jaeger:4317
    tls:
      insecure: true
```

**Note:** Modern Jaeger accepts OTLP directly (no need for legacy Jaeger exporter)

---

### Loki Exporter (Logs)

```yaml
exporters:
  otlphttp/loki:
    endpoint: http://loki:3100/otlp
    tls:
      insecure: true
```

**Note:** Loki 3.x supports OTLP format natively

---

### Prometheus Remote Write (Metrics)

```yaml
exporters:
  prometheusremotewrite:
    endpoint: http://prometheus:9090/api/v1/write
    tls:
      insecure: true
    resource_to_telemetry_conversion:
      enabled: true  # Convert resource attributes to labels
```

**Requirement:** Prometheus must be started with `--web.enable-remote-write-receiver`

---

### Debug Exporter (Development)

```yaml
exporters:
  debug:
    verbosity: detailed  # Print all data to console
    sampling_initial: 5  # Print first 5 items
    sampling_thereafter: 100  # Then print every 100th
```

**Use case:** Development, troubleshooting

---

## Extensions

**Purpose:** Add-on features

```yaml
extensions:
  health_check:
    endpoint: 0.0.0.0:13133  # Health check endpoint
  
  pprof:
    endpoint: 0.0.0.0:1777   # Go profiling
  
  zpages:
    endpoint: 0.0.0.0:55679  # Debug pages
```

**Health check URL:** `http://localhost:13133/`

---

## Service (Pipelines)

**Purpose:** Connect receivers → processors → exporters

### Complete Example

```yaml
service:
  extensions: [health_check, pprof]
  
  pipelines:
    # Trace pipeline
    traces:
      receivers: [otlp]
      processors: [memory_limiter, batch, resource]
      exporters: [debug, otlp/jaeger]
    
    # Metrics pipeline
    metrics:
      receivers: [otlp]
      processors: [memory_limiter, batch, resource]
      exporters: [debug, prometheusremotewrite]
    
    # Logs pipeline
    logs:
      receivers: [otlp]
      processors: [memory_limiter, batch, resource]
      exporters: [debug, otlphttp/loki]
```

**Order matters:**
1. `memory_limiter` - First, to prevent OOM
2. `batch` - Then batch for efficiency
3. `resource` - Finally add metadata

---

## Complete Configuration Examples

### Edge Collector (Per Service)

```yaml
receivers:
  otlp:
    protocols:
      grpc:
        endpoint: 0.0.0.0:4317
      http:
        endpoint: 0.0.0.0:4318

processors:
  batch:
    timeout: 10s
    send_batch_size: 1024
  
  resource:
    attributes:
      - key: service.product
        value: connectors
        action: upsert
  
  memory_limiter:
    check_interval: 1s
    limit_mib: 512
    spike_limit_mib: 128

exporters:
  debug:
    verbosity: detailed
    sampling_initial: 5
  
  # Forward to central collector
  otlp/control-tower:
    endpoint: control-tower-otel-collector:4317
    tls:
      insecure: true

extensions:
  health_check:
    endpoint: 0.0.0.0:13133

service:
  extensions: [health_check]
  pipelines:
    traces:
      receivers: [otlp]
      processors: [memory_limiter, batch, resource]
      exporters: [debug, otlp/control-tower]
    
    metrics:
      receivers: [otlp]
      processors: [memory_limiter, batch, resource]
      exporters: [debug, otlp/control-tower]
    
    logs:
      receivers: [otlp]
      processors: [memory_limiter, batch, resource]
      exporters: [debug, otlp/control-tower]
```

---

### Central Collector (Control Tower)

```yaml
receivers:
  otlp:
    protocols:
      grpc:
        endpoint: 0.0.0.0:4317

processors:
  batch:
    timeout: 30s
    send_batch_size: 5000  # Larger batches
  
  memory_limiter:
    check_interval: 1s
    limit_mib: 1024  # More memory
    spike_limit_mib: 256

exporters:
  # Traces to Jaeger
  otlp/jaeger:
    endpoint: jaeger:4317
    tls:
      insecure: true
  
  # Logs to Loki
  otlphttp/loki:
    endpoint: http://loki:3100/otlp
    tls:
      insecure: true
  
  # Metrics to Prometheus
  prometheusremotewrite:
    endpoint: http://prometheus:9090/api/v1/write
    tls:
      insecure: true
    resource_to_telemetry_conversion:
      enabled: true

service:
  pipelines:
    traces:
      receivers: [otlp]
      processors: [memory_limiter, batch]
      exporters: [otlp/jaeger]
    
    metrics:
      receivers: [otlp]
      processors: [memory_limiter, batch]
      exporters: [prometheusremotewrite]
    
    logs:
      receivers: [otlp]
      processors: [memory_limiter, batch]
      exporters: [otlphttp/loki]
```

---

## Collector Telemetry (Self-Monitoring)

Monitor the collector itself:

```yaml
service:
  telemetry:
    logs:
      level: info  # Collector's own logs
    
    metrics:
      level: detailed
      readers:
        - pull:
            exporter:
              prometheus:
                host: 0.0.0.0
                port: 8888  # Expose collector metrics
```

**Access:** `http://localhost:8888/metrics`

**Key metrics:**
- `otelcol_receiver_accepted_spans` - Spans received
- `otelcol_exporter_sent_spans` - Spans exported
- `otelcol_processor_batch_batch_send_size` - Batch sizes
- `otelcol_exporter_queue_size` - Queue depth

---

## Common Patterns

### Pattern 1: Fan-Out (One receiver, multiple exporters)

```yaml
service:
  pipelines:
    traces:
      receivers: [otlp]
      processors: [batch]
      exporters: [otlp/jaeger, otlp/backend2, debug]  # Send to multiple
```

---

### Pattern 2: Filtering

```yaml
processors:
  filter:
    traces:
      span:
        - 'attributes["http.status_code"] > 399'  # Only errors
```

---

### Pattern 3: Sampling

```yaml
processors:
  probabilistic_sampler:
    sampling_percentage: 10  # Sample 10% of traces
```

---

## Troubleshooting

### Collector not receiving data?

Check health endpoint:
```bash
curl http://localhost:13133/
```

Check if port is listening:
```bash
docker exec otel-collector netstat -tlnp | grep 4317
```

---

### Data not reaching backend?

Check exporter configuration:
```bash
docker logs otel-collector | grep -i error
```

Common issues:
- Wrong endpoint URL
- Network not connected
- Backend not running
- TLS mismatch

---

### High memory usage?

Reduce batch size or add memory limiter:
```yaml
processors:
  memory_limiter:
    limit_mib: 256  # Lower limit
  
  batch:
    send_batch_size: 512  # Smaller batches
```

---

## Best Practices

1. **Always use `memory_limiter`** - Prevents OOM crashes
2. **Enable `batch` processor** - Improves performance
3. **Use `debug` exporter in dev** - Easy troubleshooting
4. **Monitor collector metrics** - Port 8888
5. **Order processors correctly** - `memory_limiter` → `batch` → `resource`
6. **Use health checks** - For load balancers/orchestration

---

**For full examples, see:** `/poc/otel-collector-config.yaml` in Connectors and Tools folders
