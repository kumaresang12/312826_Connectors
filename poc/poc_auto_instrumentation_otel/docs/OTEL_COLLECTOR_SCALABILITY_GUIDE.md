# OpenTelemetry Collector Scalability Guide

**Quick reference for when and how to scale OpenTelemetry Collector**

---

## Overview

This guide covers metrics to watch, causes that require scaling, and practical scaling strategies for OpenTelemetry Collector.

### Component Types and Scaling Complexity

| Component Type | Examples | Scaling Difficulty | Strategy |
|----------------|----------|-------------------|----------|
| **Stateless** | OTLP receiver, Batch processor | ✅ Easy | Add replicas + load balancer |
| **Scrapers** | Prometheus receiver | ⚠️ Medium | Target Allocator (shard targets) |
| **Stateful** | Tail sampling, Span-to-metrics | 🔥 Hard | Load-balancing layer required |

---

## Metrics to Identify Scaling Need

### 1. Refused Spans (CRITICAL - Scale Immediately 🚨)

**Metrics:**
```promql
otelcol_receiver_refused_spans
otelcol_receiver_refused_metrics
otelcol_receiver_refused_log_records
```

**Meaning:**
- Collector is rejecting incoming data due to overload
- Memory limiter triggered or receiver saturated

**Threshold:**
```promql
# Any value > 0 for more than 1 minute = SCALE NOW
otelcol_receiver_refused_spans > 0
```

**Action:**
```
Value > 0 → SCALE UP IMMEDIATELY (add replicas)
```

**Why it matters:**
- Data loss happening
- Applications may be blocking
- User-facing latency impact

---

### 2. Queue Utilization (Early Warning ⚠️)

**Metrics:**
```promql
otelcol_exporter_queue_size
otelcol_exporter_queue_capacity
```

**Calculation:**
```promql
# Queue utilization percentage
(otelcol_exporter_queue_size / otelcol_exporter_queue_capacity) * 100
```

**Thresholds:**

| Utilization | Status | Action |
|-------------|--------|--------|
| 0-60% | ✅ Healthy | None |
| 60-70% | ⚠️ Warning | Plan scaling |
| 70-80% | 🔥 Critical | Scale up |
| 80-100% | 💥 Emergency | Scale immediately |

**Prometheus Alert:**
```yaml
- alert: HighQueueUtilization
  expr: (otelcol_exporter_queue_size / otelcol_exporter_queue_capacity) > 0.7
  for: 5m
  labels:
    severity: warning
  annotations:
    summary: "Collector queue 70%+ full - consider scaling"
```

---

### 3. CPU Utilization

**Metric:**
```promql
rate(otelcol_process_cpu_seconds_total[5m])
```

**Thresholds:**

| CPU Usage | Status | Action |
|-----------|--------|--------|
| < 60% | ✅ Healthy | None |
| 60-80% | ⚠️ Warning | Consider scaling |
| 80-100% | 🔥 Critical | Scale up now |

**Prometheus Alert:**
```yaml
- alert: HighCPUUsage
  expr: rate(otelcol_process_cpu_seconds_total[5m]) > 0.8
  for: 5m
  labels:
    severity: warning
  annotations:
    summary: "Collector CPU > 80% - scale up"
```

**Notes:**
- Sustained high CPU = Processing bottleneck
- Spiky CPU = Traffic bursts (may not need scaling)
- Check if complex processors are enabled

---

### 4. Memory Usage

**Metric:**
```promql
otelcol_process_memory_rss
```

**Thresholds:**

| Memory Usage | Status | Action |
|--------------|--------|--------|
| < 70% of limit | ✅ Healthy | None |
| 70-85% | ⚠️ Warning | Monitor closely |
| 85-95% | 🔥 Critical | Scale up or increase limit |
| > 95% | 💥 Emergency | Scale immediately (OOM risk) |

**Example:**
```bash
# Container limit: 2GB (2e9 bytes)
# Current usage: 1.7GB (1.7e9 bytes)
# Utilization: 1.7/2 = 85% → Warning

curl http://localhost:8888/metrics | grep "process_memory_rss"
# otelcol_process_memory_rss 1.7e9
```

**Prometheus Alert:**
```yaml
- alert: HighMemoryUsage
  expr: otelcol_process_memory_rss > 1.7e9  # 85% of 2GB
  for: 5m
  labels:
    severity: warning
  annotations:
    summary: "Collector memory > 85% - risk of OOM"
```

---

### 5. Export Failures (Don't Scale Collector - Fix Backend!)

**Metric:**
```promql
rate(otelcol_exporter_send_failed_spans[5m])
```

**Meaning:**
- Backend (Jaeger/Loki) rejecting/timing out
- NOT a collector scaling issue

**Action:**
```
If send_failed_spans is increasing:
  ❌ DON'T scale collector (won't help)
  ✅ Scale or optimize backend
  ✅ Or add sampling to reduce volume
```

**Prometheus Alert:**
```yaml
- alert: BackendExportFailures
  expr: rate(otelcol_exporter_send_failed_spans[5m]) > 0
  for: 5m
  labels:
    severity: critical
  annotations:
    summary: "Backend failing - DON'T scale collector, fix backend!"
```

---

### 6. Scraping Metrics (Prometheus Receiver)

**When to scale scrapers:**
```
Scrape time approaching scrape interval
```

**Example:**
```
Scrape interval: 30 seconds
Time to complete all scrapes: 28 seconds
Buffer: 2 seconds (too close!)

If scrape_time / scrape_interval > 0.8 → SCALE UP
```

**Solution:**
- Use Target Allocator to distribute scrape targets
- Add more collector replicas
- Each collector scrapes subset of targets

---

## Scaling Decision Matrix

| Metric | Threshold | Root Cause | Action |
|--------|-----------|------------|--------|
| `refused_spans > 0` | Any | Collector overload | **Scale collector** (add replicas) |
| `queue_size / capacity > 0.7` | 70%+ | Slow export or high traffic | **Scale collector** or increase queue |
| `send_failed_spans` increasing | Rising | Backend slow/down | **Scale backend** (NOT collector) |
| CPU > 80% | Sustained | Processing bottleneck | **Scale collector** (horizontal) |
| Memory > 85% | Sustained | Large batches/tail sampling | **Scale collector** or tune config |
| Scrape time / interval > 0.8 | 80%+ | Too many targets | **Scale scrapers** (Target Allocator) |

---

## Causes That Require Scaling

### Cause 1: Increased Traffic Volume

**Symptoms:**
```promql
# Accepted spans increasing
rate(otelcol_receiver_accepted_spans[5m])

# Queue filling up
otelcol_exporter_queue_size trending up

# CPU/Memory increasing
```

**When it happens:**
- Application deployed to more instances
- Traffic growth (more users)
- New services added

**Solution:**
```yaml
# Scale horizontally (add replicas)
# Kubernetes
kubectl scale deployment otel-collector --replicas=5

# Docker Compose (manual)
docker-compose up -d --scale otel-collector=3
```

---

### Cause 2: Complex Processing Pipeline

**Symptoms:**
```promql
# High CPU with moderate traffic
rate(otelcol_process_cpu_seconds_total[5m]) > 0.8

# Processing takes long time
```

**Common culprits:**
```yaml
processors:
  tail_sampling:        # Very CPU/memory intensive
  transform:            # Complex transformations
  spanmetrics:          # Generates metrics from spans
  attributes:           # With regex patterns
```

**Solutions:**

**Option 1: Simplify processors**
```yaml
# Remove heavy processors
processors:
  batch:
    timeout: 5s
  # Remove tail_sampling, transform, etc.
```

**Option 2: Split processing across tiers**
```yaml
# Edge Collector (minimal processing)
processors:
  batch:              # Only batching

# Central Collector (heavy processing)
processors:
  tail_sampling:      # Complex logic here
  transform:
  spanmetrics:
```

**Option 3: Scale horizontally**
```bash
# Add more collectors to distribute CPU load
kubectl scale deployment otel-collector --replicas=10
```

---

### Cause 3: Backend Cannot Keep Up

**Symptoms:**
```promql
# Export failures increasing
rate(otelcol_exporter_send_failed_spans[5m]) > 0

# Queue constantly full
otelcol_exporter_queue_size == otelcol_exporter_queue_capacity
```

**Solutions:**

**DON'T scale collector - won't help!**

**Option 1: Scale backend**
```yaml
# Example: Scale Jaeger
kubectl scale deployment jaeger-collector --replicas=5
```

**Option 2: Add sampling**
```yaml
processors:
  probabilistic_sampler:
    sampling_percentage: 10    # Reduce volume by 90%
```

**Option 3: Increase queue size (temporary relief)**
```yaml
exporters:
  otlp:
    sending_queue:
      queue_size: 20000       # Increase from 5000
      num_consumers: 30       # More workers
```

---

### Cause 4: Memory Pressure (Tail Sampling)

**Symptoms:**
```promql
# High memory usage
otelcol_process_memory_rss > 1.5e9

# Frequent GC
rate(go_gc_duration_seconds_count[5m]) > 10
```

**Cause:**
```yaml
processors:
  tail_sampling:
    num_traces: 100000        # Holds 100k traces in memory!
    decision_wait: 30s        # Long wait = more memory
```

**Solutions:**

**Option 1: Reduce tail sampling buffer**
```yaml
processors:
  tail_sampling:
    num_traces: 50000         # Reduce from 100k
    decision_wait: 10s        # Reduce from 30s
```

**Option 2: Scale horizontally with load balancing**
```yaml
# Add load balancing layer
exporters:
  loadbalancing:
    routing_key: "traceID"    # Route by trace ID
    resolver:
      dns:
        hostname: otel-collector-stateful

# Scale stateful collectors
kubectl scale statefulset otel-collector-stateful --replicas=5
```

**Option 3: Increase memory limit**
```yaml
resources:
  limits:
    memory: 4Gi              # Increase from 2Gi
```

---

### Cause 5: Large Scraping Workload (Prometheus)

**Symptoms:**
- Scrape duration approaching scrape interval
- Duplicate metrics in backend
- Out-of-order samples

**Solution: Target Allocator**

```yaml
apiVersion: opentelemetry.io/v1alpha1
kind: OpenTelemetryCollector
metadata:
  name: collector-with-ta
spec:
  mode: statefulset
  replicas: 5                   # ✅ Scale scrapers
  targetAllocator:
    enabled: true               # ✅ Distributes targets
  config: |
    receivers:
      prometheus:
        config:
          scrape_configs:
          - job_name: 'app-metrics'
            scrape_interval: 30s
            static_configs:
            - targets: ['app-1:8080', 'app-2:8080', 'app-3:8080']
```

**How it works:**
```
Target Allocator:
  → Collector 1: Scrape app-1, app-4, app-7
  → Collector 2: Scrape app-2, app-5, app-8
  → Collector 3: Scrape app-3, app-6, app-9

Each target scraped by only ONE collector ✅
```

---

## How to Scale

### Strategy 1: Horizontal Scaling (Stateless Collectors)

**Best for:** OTLP receivers, batch processors, most exporters

**Kubernetes Deployment:**
```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: otel-collector-edge
spec:
  replicas: 5                   # ✅ Scale from 1 to 5
  selector:
    matchLabels:
      app: otel-collector
  template:
    metadata:
      labels:
        app: otel-collector
    spec:
      containers:
      - name: otel-collector
        image: otel/opentelemetry-collector-contrib:latest
        resources:
          requests:
            cpu: 500m
            memory: 512Mi
          limits:
            cpu: 1000m
            memory: 1Gi
---
# Service (automatic load balancing)
apiVersion: v1
kind: Service
metadata:
  name: otel-collector
spec:
  selector:
    app: otel-collector
  ports:
  - port: 4317
    name: otlp-grpc
```

**Scaling commands:**
```bash
# Scale up
kubectl scale deployment otel-collector-edge --replicas=10

# Scale down
kubectl scale deployment otel-collector-edge --replicas=3

# Auto-scaling (HPA)
kubectl autoscale deployment otel-collector-edge \
  --min=3 --max=20 --cpu-percent=70
```

---

### Strategy 2: DaemonSet (One Collector Per Node)

**Best for:** Node-level collection, low latency

**When to use:**
- Collecting node metrics (hostmetrics)
- Want < 1ms latency (localhost)
- Auto-scale with cluster size

```yaml
apiVersion: apps/v1
kind: DaemonSet
metadata:
  name: otel-collector-agent
spec:
  selector:
    matchLabels:
      app: otel-collector-agent
  template:
    metadata:
      labels:
        app: otel-collector-agent
    spec:
      hostNetwork: true           # Use node network
      containers:
      - name: otel-collector
        image: otel/opentelemetry-collector-contrib:latest
        ports:
        - containerPort: 4317
          hostPort: 4317          # Expose on localhost
```

**Characteristics:**
```
3 nodes → 3 collectors (1 per node)
10 nodes → 10 collectors (1 per node)

Add node → Auto-adds collector ✅
Remove node → Auto-removes collector ✅
```

**App configuration:**
```yaml
environment:
  # Send to localhost (collector on same node)
  - OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4317
```

---

### Strategy 3: Sidecar Pattern

**Best for:** Pod-level isolation, independent scaling

```yaml
apiVersion: v1
kind: Pod
metadata:
  name: my-app
spec:
  containers:
  # Main application
  - name: app
    image: my-app:v1.0.0
    env:
    - name: OTEL_EXPORTER_OTLP_ENDPOINT
      value: "http://localhost:4317"    # Sidecar on localhost
      
  # Sidecar collector
  - name: otel-collector
    image: otel/opentelemetry-collector-contrib:latest
    ports:
    - containerPort: 4317
    args:
    - --config=/conf/config.yaml
    volumeMounts:
    - name: collector-config
      mountPath: /conf
```

**Scaling:**
```
Scale app pods → Collectors scale automatically
Each pod gets its own collector instance
```

---

### Strategy 4: Stateful Scaling (Tail Sampling)

**Problem:**
```
Tail sampling needs ALL spans of a trace
Random load balancing breaks traces
```

**Solution: Load Balancing Layer**

```yaml
# Layer 1: Load Balancing Collectors (stateless)
apiVersion: apps/v1
kind: Deployment
metadata:
  name: otel-lb-collector
spec:
  replicas: 5
  template:
    spec:
      containers:
      - name: otel-collector
        image: otel/opentelemetry-collector-contrib:latest
        volumeMounts:
        - name: config
          mountPath: /conf
      volumes:
      - name: config
        configMap:
          name: otel-lb-config

---
# Config for load balancing layer
apiVersion: v1
kind: ConfigMap
metadata:
  name: otel-lb-config
data:
  config.yaml: |
    receivers:
      otlp:
        protocols:
          grpc:
            endpoint: 0.0.0.0:4317
    
    processors:
      batch:
        timeout: 1s
    
    exporters:
      loadbalancing:
        protocol:
          otlp:
        routing_key: "traceID"      # ✅ Hash by trace ID
        resolver:
          dns:
            hostname: otel-stateful.observability.svc.cluster.local
    
    service:
      pipelines:
        traces:
          receivers: [otlp]
          processors: [batch]
          exporters: [loadbalancing]

---
# Layer 2: Stateful Collectors (tail sampling)
apiVersion: apps/v1
kind: StatefulSet
metadata:
  name: otel-stateful
spec:
  replicas: 3                     # ✅ Scale stateful tier
  serviceName: otel-stateful
  selector:
    matchLabels:
      app: otel-stateful
  template:
    metadata:
      labels:
        app: otel-stateful
    spec:
      containers:
      - name: otel-collector
        image: otel/opentelemetry-collector-contrib:latest
        volumeMounts:
        - name: config
          mountPath: /conf
      volumes:
      - name: config
        configMap:
          name: otel-stateful-config

---
# Headless service for StatefulSet
apiVersion: v1
kind: Service
metadata:
  name: otel-stateful
spec:
  clusterIP: None                 # Headless
  selector:
    app: otel-stateful
  ports:
  - port: 4317

---
# Config for stateful collectors
apiVersion: v1
kind: ConfigMap
metadata:
  name: otel-stateful-config
data:
  config.yaml: |
    receivers:
      otlp:
        protocols:
          grpc:
            endpoint: 0.0.0.0:4317
    
    processors:
      tail_sampling:                # ✅ Stateful processor
        decision_wait: 10s
        num_traces: 50000
        policies:
          - name: errors
            type: status_code
            status_code: {status_codes: [ERROR]}
          - name: sample-normal
            type: probabilistic
            probabilistic: {sampling_percentage: 1}
      
      batch:
        timeout: 10s
    
    exporters:
      otlp:
        endpoint: jaeger:4317
    
    service:
      pipelines:
        traces:
          receivers: [otlp]
          processors: [tail_sampling, batch]
          exporters: [otlp]
```

**How it works:**
```
Apps → LB Collectors (hash by trace ID) → Stateful Collectors → Backend
       (Scale freely)                     (All spans of trace to same collector)
```

**Scaling:**
```bash
# Scale LB layer (easy)
kubectl scale deployment otel-lb-collector --replicas=10

# Scale stateful layer
kubectl scale statefulset otel-stateful --replicas=5
```

---

### Strategy 5: Vertical Scaling

**When to use:**
- Single collector
- Can't distribute load
- Processing is CPU/memory intensive

```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: otel-collector
spec:
  replicas: 1                     # Single instance
  template:
    spec:
      containers:
      - name: otel-collector
        image: otel/opentelemetry-collector-contrib:latest
        resources:
          requests:
            cpu: 2000m            # 2 CPUs (was 500m)
            memory: 4Gi           # 4GB (was 1Gi)
          limits:
            cpu: 4000m            # 4 CPUs
            memory: 8Gi           # 8GB
```

**Trade-offs:**

| Horizontal (Add Replicas) | Vertical (Bigger Instance) |
|---------------------------|----------------------------|
| ✅ Better availability | ❌ Single point of failure |
| ✅ Load distribution | ✅ Simpler config |
| ✅ Incremental scaling | ❌ Limited by node size |
| ⚠️ Needs load balancer | ✅ No load balancer needed |

---

## Docker Compose Scaling

**Limitation:** Docker Compose doesn't have built-in load balancing

**Solution: Add Nginx**

```yaml
# docker-compose.yml
services:
  # Multiple collector instances
  otel-collector:
    image: otel/opentelemetry-collector-contrib:latest
    deploy:
      replicas: 3             # 3 collectors
    volumes:
      - ./otel-config.yaml:/etc/otel/config.yaml
    networks:
      - otel-network

  # Nginx load balancer
  nginx-lb:
    image: nginx:alpine
    ports:
      - '4317:4317'           # Apps connect here
    volumes:
      - ./nginx.conf:/etc/nginx/nginx.conf:ro
    depends_on:
      - otel-collector
    networks:
      - otel-network

networks:
  otel-network:
    driver: bridge
```

**nginx.conf:**
```nginx
stream {
    upstream otel_collectors {
        # Docker Compose creates these
        server otel-collector-1:4317;
        server otel-collector-2:4317;
        server otel-collector-3:4317;
    }

    server {
        listen 4317;
        proxy_pass otel_collectors;
    }
}
```

**App configuration:**
```yaml
environment:
  # Connect to nginx (load balances to collectors)
  - OTEL_EXPORTER_OTLP_ENDPOINT=http://nginx-lb:4317
```

---

## Monitoring Scaling Effectiveness

### Metrics to Track After Scaling

```promql
# 1. Refused spans should drop to zero
otelcol_receiver_refused_spans

# 2. Queue utilization should decrease
(otelcol_exporter_queue_size / otelcol_exporter_queue_capacity)

# 3. CPU per instance should be reasonable
rate(otelcol_process_cpu_seconds_total[5m])

# 4. Memory per instance should be stable
otelcol_process_memory_rss

# 5. Load distribution (check each instance)
otelcol_receiver_accepted_spans by (instance)
```

### Verification Steps

```bash
# 1. Check all instances are healthy
kubectl get pods -l app=otel-collector

# 2. Verify metrics per instance
for pod in $(kubectl get pods -l app=otel-collector -o name); do
  echo "=== $pod ==="
  kubectl exec $pod -- wget -qO- http://localhost:8888/metrics | grep "accepted_spans"
done

# 3. Check load distribution
# Should be roughly equal across instances
```

---

## Scaling Checklist

### Before Scaling

- [ ] Confirm which metric triggered scaling need
- [ ] Check if backend is the bottleneck (don't scale collector if backend failing)
- [ ] Identify component type (stateless/scraper/stateful)
- [ ] Verify current resource usage
- [ ] Review processor configuration (can we simplify?)

### During Scaling

- [ ] Scale gradually (double replicas, observe, then adjust)
- [ ] Monitor metrics during scale operation
- [ ] Check that load distributes evenly
- [ ] Verify no increase in failed exports

### After Scaling

- [ ] Verify refused_spans dropped to zero
- [ ] Check queue utilization decreased
- [ ] Monitor CPU/memory per instance
- [ ] Confirm application latency improved
- [ ] Document the scaling decision and results

---

## Quick Reference

### When to Scale Up

```
✅ refused_spans > 0
✅ queue_size / capacity > 0.7
✅ CPU > 80% (sustained)
✅ Memory > 85% of limit
✅ scrape_time / interval > 0.8
```

### When NOT to Scale

```
❌ send_failed_spans increasing (backend issue)
❌ Network saturated (need more bandwidth)
❌ Single backend instance at capacity
```

### Scaling Commands

```bash
# Kubernetes Deployment
kubectl scale deployment otel-collector --replicas=5

# Kubernetes StatefulSet
kubectl scale statefulset otel-collector --replicas=3

# Kubernetes HPA (auto-scaling)
kubectl autoscale deployment otel-collector --min=3 --max=10 --cpu-percent=70

# Docker Compose
docker-compose up -d --scale otel-collector=3
```

---

## Related Documents

- **Latency Guide:** `OTEL_COLLECTOR_LATENCY_GUIDE.md`
- **Configuration Guide:** `OTEL_COLLECTOR_CONFIG.md`
- **Auto-Instrumentation:** `AUTO_INSTRUMENTATION_SETUP.md`

---
