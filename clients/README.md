# Connector test clients

Standalone Python clients for exercising connectors over their two
northbound surfaces. They are deliberately dependency-light (only
`httpx`) so you can run them against a local stack without installing the
workspace packages.

```
clients/
  requirements.txt
  connectors/
    s3/          mcp_client.py + rest_client.py   (aws-s3)
    github/      mcp_client.py + rest_client.py   (github)
    servicenow/  mcp_client.py + rest_client.py   (servicenow)
```

Every `mcp_client.py` speaks JSON-RPC over `POST /mcp` (the agent
surface); every `rest_client.py` runs the execute + poll loop (the REST
surface). All three connectors are seeded under tenant **`acme-eu`**.

## Setup

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r clients/requirements.txt
```

Bring up the local stack via `deploy/local/up.sh` (this is the keycloak
override — auth is enforced). The demo S3 connections
(`acme-s3-accenture`, `s3-karthik`) are seeded under tenant **`acme-eu`**.

## Auth — this is handled for you

`up.sh` runs `northbound-mcp` and `control-plane-api` in **keycloak**
mode, so every call needs a bearer token. Both clients **auto-mint** one
via the realm's password grant (client `cf-console`, user `acme-user`,
password `acme123`) — that token carries `cf_tenant=acme-eu`, which is the
tenant the S3 tools are exposed under. You don't need to do anything.

- Supply your own token: `--token "$JWT"` (or `CF_MCP_TOKEN` /
  `CF_CONTROL_TOKEN`).
- Talk to a dev-mode server instead: `--no-login --tenant dev`.
- Different realm user: `--kc-user beta-user --kc-pass beta123`.

## MCP client — `connectors/s3/mcp_client.py`

Talks JSON-RPC to `northbound-mcp` (`:8084`), the same surface an LLM
agent uses: `initialize` → `tools/list` → `tools/call`.

```bash
python clients/connectors/s3/mcp_client.py --list-tools
python clients/connectors/s3/mcp_client.py --tool aws-s3__list_objects \
    --arg connection=acme-s3-accenture
python clients/connectors/s3/mcp_client.py --tool aws-s3__get_object \
    --arg "key=ingest/S3 Billing.docx" --arg connection=acme-s3-accenture
```

> When more than one connection is exposed for a connector, the server
> replies `ConnectionHandleRequired` and lists the valid handles — pass
> one with `--arg connection=<name-or-handle>`.

**About polling:** `tools/call` is *synchronous* — you send one request
and block until records come back. The poll loop is hidden server-side:
`northbound-mcp` runs `POST /v1/connectors/{id}:execute` then polls
`GET /v1/runs/{run_id}` until terminal, then returns the records in a
single JSON-RPC response. To watch that loop happen, use the REST client.

## REST client — `connectors/s3/rest_client.py`

Drives an asynchronous run and **runs the poll loop itself**, printing
each `GET /v1/runs/{run_id}` attempt so you can see the run progress from
`pending` to `succeeded`:

```
    [poll # 1] status='pending'   records=0
    [poll # 2] status='pending'   records=0
    [poll # 3] status='succeeded' records=1
```

```bash
# control-plane mode (default, :8080) — auto-resolves the tenant's
# instance id, executes, then polls. Records are observable here.
python clients/connectors/s3/rest_client.py --capability list_objects
python clients/connectors/s3/rest_client.py --capability get_object \
    --input "key=ingest/S3 Billing.docx"

# choose a specific instance when >1 is registered (use the instance id,
# NOT the cxn_ handle):
python clients/connectors/s3/rest_client.py --capability get_object \
    --input "key=ingest/S3 Billing.docx" --instance-id <uuid>

# public REST surface (:8081) — same 202-then-poll shape, keyed by
# connection_id (records may stay pending; see the note in the script).
python clients/connectors/s3/rest_client.py --mode northbound \
    --connection-id acme-s3-accenture --capability list_objects
```

## GitHub client — `connectors/github/`


Tools: `list_issues`, `list_pull_requests`, `list_commits`, `get_issue`,
`get_repo`. Two connections are exposed (`acme-github-eu`,
`acme-github-bmadx`), so MCP calls need a `connection` handle.

```bash
python clients/connectors/github/mcp_client.py --tool github__get_repo \
    --arg connection=acme-github-eu
python clients/connectors/github/mcp_client.py --tool github__list_issues \
    --arg state=open --arg connection=acme-github-eu

python clients/connectors/github/rest_client.py --capability get_repo
python clients/connectors/github/rest_client.py --capability get_issue \
    --input number=1
```

## ServiceNow client — `connectors/servicenow/`

Tools: `list_incidents`, `list_changes`, `get_record`. A single connection
(`acme-servicenow-dev`) is exposed, so no handle is needed.

```bash
python clients/connectors/servicenow/mcp_client.py --tool servicenow__list_incidents
python clients/connectors/servicenow/mcp_client.py --tool servicenow__get_record \
    --arg sys_id=<sys_id> --arg table=incident

python clients/connectors/servicenow/rest_client.py --capability list_incidents
python clients/connectors/servicenow/rest_client.py --capability list_changes
```

## The path both clients drive

```
Agent / caller
  │  MCP tools/call            │  REST :execute
  ▼                            ▼
northbound-mcp (8084)        control-plane-api (8080)
  │  server-side poll  ───────┤  POST /v1/connectors/{id}:execute
  ▼                            ▼
control-plane → scheduler → Kafka cf.runs.aws-s3
  ▼
runtime-worker → S3Connector.execute() → boto3 → AWS S3
  ▼
records → cf.results.aws-s3 → control-plane run store
  ▲
GET /v1/runs/{run_id} polled until terminal → records
```

## Config (env vars, all overridable by flags)

| Var | Default | Used by |
| --- | --- | --- |
| `MCP_BASE_URL` | `http://localhost:8084` | mcp_client |
| `CONTROL_PLANE_URL` | `http://localhost:8080` | rest_client (control-plane) |
| `NORTHBOUND_REST_URL` | `http://localhost:8081` | rest_client (northbound) |
| `CF_TENANT` | `acme-eu` | both (overridden by the token's `cf_tenant`) |
| `CF_PRINCIPAL` | `spiffe://local/s3-rest-client` | rest_client |
| `CF_MCP_TOKEN` / `CF_CONTROL_TOKEN` | _(empty)_ | pre-minted bearer; skips auto-login |
| `KC_URL` | `http://localhost:8380` | both (Keycloak base) |
| `KC_REALM` / `KC_CLIENT` / `KC_SECRET` | `cf` / `cf-console` / `cf-console-secret` | both |
| `KC_USER` / `KC_PASS` | `acme-user` / `acme123` | both |
