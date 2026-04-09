# OpenTelemetry Collector Latency Guide

**Quick reference for identifying and fixing latency issues in OTEL Collector**

---

## Overview

This guide covers the 7 most common latency causes in OpenTelemetry Collector, how to detect them using Prometheus metrics, and their solutions.

---

## 1. High Batch Timeout Configuration

### Problem
Batches wait too long before being sent, causing delayed observability.

### How to Detect
```promql
# Check if most batches triggered by timeout (not size)
otelcol_processor_batch_timeout_trigger_send
otelcol_processor_batch_batch_size_trigger_send

# If timeout_trigger / (timeout_trigger + size_trigger) > 0.8 → Problem
```

### Solution
```yaml
processors:
  batch:
    timeout: 5s              # Reduce from 10s or 30s
    send_batch_size: 1024
```

**Trade-off:** Lower timeout = Better latency but more backend requests

---

## 2. Export Queue Saturation

### Problem
Queue fills up when backend is slow, causing backpressure and data loss.

### How to Detect
```promql
# Queue utilization
otelcol_exporter_queue_size / otelcol_exporter_queue_capacity

# Alert if > 0.8 (80% full)

# Failed exports
rate(otelcol_exporter_send_failed_spans[5m])

# Refused spans (CRITICAL!)
otelcol_receiver_refused_spans
```

### Solutions

**Option 1: Increase queue size**
```yaml
exporters:
  otlp:
    sending_queue:
      queue_size: 10000       # Increase from 5000
      num_consumers: 20       # More parallel workers
```

**Option 2: Enable persistent queue (disk buffering)**
```yaml
extensions:
  file_storage:
    directory: /var/lib/otelcol/queue

exporters:
  otlp:
    sending_queue:
      storage: file_storage   # Overflow to disk
```

**Option 3: Add sampling**
```yaml
processors:
  probabilistic_sampler:
    sampling_percentage: 10   # Keep 10%, drop 90%
```

---

## 3. Slow Backend Performance

### Problem
Backend (Jaeger/Loki) can't keep up with data volume.

### How to Detect
```promql
# Failed exports increasing
rate(otelcol_exporter_send_failed_spans[5m]) > 0

# Export duration high
histogram_quantile(0.99, rate(otelcol_exporter_send_duration_milliseconds_bucket[5m])) > 500
```

### Solutions

**Option 1: Scale backend horizontally**
```yaml
exporters:
  loadbalancing:
    protocol:
      otlp:
        endpoint: jaeger:4317
    resolver:
      dns:
        hostname: jaeger-headless  # Multiple instances
```

**Option 2: Increase retry intervals**
```yaml
exporters:
  otlp:
    retry_on_failure:
      initial_interval: 5s
      max_interval: 60s
```

**Option 3: Optimize backend resources**
- Increase CPU/memory
- Scale database
- Add caching

---

## 4. Network Latency

### Problem
High round-trip times between components.

### How to Detect
```promql
# Export duration
histogram_quantile(0.99, rate(otelcol_exporter_send_duration_milliseconds_bucket[5m]))

# If > 100ms for local network → Problem
```

### Solutions

**Option 1: Reduce network hops**
```
Bad:  App → Edge → Central → Gateway → Backend (4 hops)
Good: App → Edge → Backend (2 hops)
```

**Option 2: Use gRPC instead of HTTP/JSON**
```yaml
exporters:
  otlp:
    endpoint: jaeger:4317
    protocol: grpc           # Faster than http
    compression: gzip
```

**Option 3: Co-locate collector with apps**
- Run as sidecar or DaemonSet
- Use localhost (< 1ms latency)

---

## 5. Complex Processor Logic

### Problem
Heavy transformations consume CPU and add latency.

### How to Detect
```promql
# CPU usage
rate(otelcol_process_cpu_seconds_total[5m]) > 0.8  # 80%+ CPU

# Memory usage
otelcol_process_memory_rss
```

### Solutions

**Option 1: Simplify processors**
```yaml
# Remove heavy processors
processors:
  # tail_sampling:         # REMOVE if not needed (memory intensive)
  # transform:             # REMOVE complex transformations
  # spanmetrics:           # REMOVE if not needed
  
  batch:                   # Keep only essential
    timeout: 5s
```

**Option 2: Move processing to central collector**
- Edge: Fast forwarding only
- Central: Heavy processing

**Option 3: Scale horizontally**
- Run multiple collector instances
- Load balance traffic

---

## 6. Memory Pressure and GC Pauses

### Problem
Out of memory causes garbage collection pauses and slowdowns.

### How to Detect
```promql
# Memory usage
otelcol_process_memory_rss

# GC frequency
rate(go_gc_duration_seconds_count[5m]) > 10  # > 10 GC per minute

# GC duration
go_gc_duration_seconds
```

### Solutions

**Option 1: Add memory limiter**
```yaml
processors:
  memory_limiter:
    check_interval: 1s
    limit_mib: 512          # Set based on container limit
    spike_limit_mib: 128
```

**Option 2: Increase container memory**
```yaml
# docker-compose.yml
services:
  otel-collector:
    deploy:
      resources:
        limits:
          memory: 2G
```

**Option 3: Reduce batch sizes**
```yaml
processors:
  batch:
    send_batch_size: 512    # Smaller batches = less memory
```

---

## 7. Backpressure from Downstream

### Problem
Slow backend causes entire pipeline to block, affecting applications.

### How to Detect
```promql
# Refused spans (CRITICAL - collector rejecting data!)
otelcol_receiver_refused_spans > 0

# Queue at capacity
otelcol_exporter_queue_size == otelcol_exporter_queue_capacity
```

### Solutions

**Option 1: Fix root cause (slow backend)**
- Scale backend
- Optimize database
- Add caching

**Option 2: Increase queue size (temporary relief)**
```yaml
exporters:
  otlp:
    sending_queue:
      queue_size: 10000     # Bigger buffer
```

**Option 3: Add sampling to reduce volume**
```yaml
processors:
  tail_sampling:
    policies:
      - name: keep-errors
        type: status_code
        status_code: {status_codes: [ERROR]}
      - name: sample-normal
        type: probabilistic
        probabilistic: {sampling_percentage: 1}
```

---

## Quick Health Check Commands

### Check Collector Metrics
```bash
# Queue depth
curl http://localhost:8888/metrics | grep "otelcol_exporter_queue_size"

# Failed exports
curl http://localhost:8888/metrics | grep "send_failed_spans"

# Refused spans (CRITICAL)
curl http://localhost:8888/metrics | grep "refused_spans"

# Memory usage
curl http://localhost:8888/metrics | grep "process_memory_rss"

# CPU usage
curl http://localhost:8888/metrics | grep "process_cpu_seconds_total"
```

### For Your Setup (Two Collectors)

**Edge Collector (Connectors):**
```bash
curl http://localhost:9888/metrics | grep -E "(queue_size|send_failed|refused)"
```

**Central Collector (Control Tower):**
```bash
# Find container name
docker ps | grep otel-collector

# Check metrics
docker exec <central-collector-name> wget -qO- http://localhost:8888/metrics | grep -E "(queue_size|send_failed|refused)"
```

---

## Prometheus Alerts

```yaml
groups:
  - name: otel-collector
    rules:
      # Queue saturation
      - alert: HighQueueDepth
        expr: (otelcol_exporter_queue_size / otelcol_exporter_queue_capacity) > 0.8
        for: 5m
        labels:
          severity: warning
        annotations:
          summary: "Collector export queue is 80%+ full"

      # Backpressure (CRITICAL)
      - alert: RefusedSpans
        expr: otelcol_receiver_refused_spans > 0
        for: 1m
        labels:
          severity: critical
        annotations:
          summary: "Collector is refusing spans - backpressure detected!"

      # Export failures
      - alert: ExportFailures
        expr: rate(otelcol_exporter_send_failed_spans[5m]) > 0
        for: 5m
        labels:
          severity: warning
        annotations:
          summary: "Collector failing to export data to backend"

      # High memory
      - alert: HighMemory
        expr: otelcol_process_memory_rss > 1.5e9  # 1.5GB
        for: 5m
        labels:
          severity: warning
        annotations:
          summary: "Collector memory usage is high"
```

---

## Typical Latency Budget

| Component | Expected Latency | Alert Threshold |
|-----------|-----------------|-----------------|
| SDK Batching | 5s | - |
| Edge Collector Batch | 1-5s | - |
| Central Collector Batch | 5-10s | - |
| Export Queue Wait | 0-5s | > 10s |
| Network (total) | 10-50ms | > 200ms |
| **TOTAL END-TO-END** | **16-30s** | **> 60s** |

---

## Configuration Best Practices

### Edge Collector (Fast Forwarding)
```yaml
processors:
  batch:
    timeout: 1s              # Low latency
    send_batch_size: 512

exporters:
  otlp:
    endpoint: central-collector:4317
    sending_queue:
      queue_size: 5000
      num_consumers: 10
```

### Central Collector (Processing & Aggregation)
```yaml
processors:
  memory_limiter:
    limit_mib: 512
    
  batch:
    timeout: 5s              # Balance latency/efficiency
    send_batch_size: 2048

exporters:
  otlp/jaeger:
    endpoint: jaeger:4317
    sending_queue:
      queue_size: 10000
      num_consumers: 20
    retry_on_failure:
      initial_interval: 5s
```

---

## Troubleshooting Decision Tree

```
High Latency Detected
    ↓
Check Queue Depth
    ↓
├─ Queue > 80% full?
│   ├─ YES → Backend slow (See Cause 3)
│   └─ NO → Continue
    ↓
Check Batch Metrics
    ↓
├─ Timeout triggers > 80%?
│   ├─ YES → High batch timeout (See Cause 1)
│   └─ NO → Continue
    ↓
Check CPU/Memory
    ↓
├─ CPU > 80%?
│   ├─ YES → Complex processors (See Cause 5)
│   └─ NO → Continue
    ↓
├─ Memory high + GC frequent?
│   ├─ YES → Memory pressure (See Cause 6)
│   └─ NO → Continue
    ↓
Check Export Duration
    ↓
├─ Duration > 500ms?
│   ├─ YES → Network latency (See Cause 4)
│   └─ NO → Check backend performance
```

---

## Reference

- **Collector Metrics Endpoint:** `http://localhost:8888/metrics`
- **Your Edge Collector:** `http://localhost:9888/metrics`
- **Official Docs:** https://opentelemetry.io/docs/collector/
- **Performance Guide:** https://opentelemetry.io/docs/collector/performance/

---
