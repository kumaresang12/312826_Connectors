# Grafana Setup & Datasources Configuration

**Complete guide to setting up Grafana with Loki, Prometheus, and Jaeger, including trace-log correlation**

---

## Access Grafana

**URL:** [http://localhost:3000](http://localhost:3000)  
**Default credentials:**

- Username: `admin`
- Password: `admin` (you'll be asked to change on first login)

---

## Add Data Sources

### 1. Loki (Logs)

**Step 1:** Navigate to **Configuration** → **Data Sources** → **Add data source**

**Step 2:** Select **Loki**

**Step 3:** Configure:

```
Name: Loki
URL: http://loki:3100
Access: Server (default)
```

**Step 4:** Click **Save & Test**

✅ Success: "Data source connected and labels found"

---

### 2. Prometheus (Metrics)

**Step 1:** **Configuration** → **Data Sources** → **Add data source**

**Step 2:** Select **Prometheus**

**Step 3:** Configure:

```
Name: Prometheus
URL: http://prometheus:9090
Access: Server (default)
Scrape interval: 15s
```

**Step 4:** Click **Save & Test**

✅ Success: "Data source is working"

---

### 3. Jaeger (Traces)

**Step 1:** **Configuration** → **Data Sources** → **Add data source**

**Step 2:** Select **Jaeger**

**Step 3:** Configure:

```
Name: Jaeger
URL: http://jaeger:16686
Access: Server (default)
```

**Step 4:** Click **Save & Test**

✅ Success: "Data source connected"

---

## Connect Traces from Logs Using Derived Fields

**Purpose:** Click on trace ID in logs to jump directly to that trace in Jaeger

### Configure Loki Derived Field with Label

**Step 1:** Go to Loki Data Source Settings

```
Grafana → ☰ Menu → Connections → Data sources → Click on "Loki"
```

**Step 2:** Scroll to "Derived fields" section

**Step 3:** Click "Add" (or edit existing)

**Step 4:** Configure with these exact values:

```
┌─────────────────────────────────────────────────────────────┐
│ Name:                                                        │
│ ┌─────────────────────────────────────────────────────────┐ │
│ │ TraceID                                                  │ │
│ └─────────────────────────────────────────────────────────┘ │
│                                                              │
│ Type: ⦿ Label   (NOT Regex!)                                │
│       ○ Regex                                                │
│                                                              │
│ Label matcher regex:                                         │
│ ┌─────────────────────────────────────────────────────────┐ │
│ │ otelTraceID                                              │ │
│ └─────────────────────────────────────────────────────────┘ │
│                                                              │
│ URL/query:                                                   │
│ ┌─────────────────────────────────────────────────────────┐ │
│ │ ${__value.raw}                                           │ │
│ └─────────────────────────────────────────────────────────┘ │
│                                                              │
│ URL Label:                                                   │
│ ┌─────────────────────────────────────────────────────────┐ │
│ │ View Trace                                               │ │
│ └─────────────────────────────────────────────────────────┘ │
│                                                              │
│ ☑ Internal link  (CHECKED!)                                │
│                                                              │
│ Data source:                                                 │
│ ┌─────────────────────────────────────────────────────────┐ │
│ │ Jaeger                                             ▼     │ │
│ └─────────────────────────────────────────────────────────┘ │
│                                                              │
│ ☐ Open in new tab (optional)                                │
└─────────────────────────────────────────────────────────────┘
```

**Step 5:** Click "Save & Test"

