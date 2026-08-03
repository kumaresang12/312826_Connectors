# cf-connector-intune

**Microsoft Intune (Endpoint)** connector — Wave 2 *Endpoint / EUC* lane
(R / Action). Endpoint management over Microsoft Graph `deviceManagement`.

> **Safety guardrail:** the action lane is `sync_device` only — no `wipe` /
> `retire` (destructive remote actions are out of scope).

## Capabilities

| Capability | Mode | Notes |
|---|---|---|
| `list_managed_devices` | BATCH (pagination) | Bounded `$select`, follows `@odata.nextLink`. |
| `list_compliance_policies` | BATCH (pagination) | Follows `@odata.nextLink`. |
| `get_managed_device` | REQUEST_RESPONSE | Fetch one device by id. |
| `sync_device` | REQUEST_RESPONSE | Trigger a device check-in/policy sync (action lane). |

## Auth

**Microsoft Entra client-credentials** (application permissions:
`DeviceManagementManagedDevices.Read.All`,
`DeviceManagementConfiguration.Read.All`, plus
`DeviceManagementManagedDevices.PrivilegedOperations.All` for sync). Same
app-only flow as `entra-id` / `sharepoint`: the Vault-held `client_secret` is
exchanged at `{login}/{tenant_id}/oauth2/v2.0/token` for a Graph token.

## Config

| Field | Required | Description |
|---|---|---|
| `tenant_id` | yes | Entra tenant id (GUID or verified domain). |
| `client_id` | yes | Entra app registration id. |
| `graph_base_url` / `login_base_url` | no | Graph / login base URLs. |
| `device_select` | no | `$select` projection for device reads. |
| `page_size` | no | Items per page, `1..1000` (default 100). |
| `client_secret` | yes (secret) | Vault ref for the Entra app secret. |

## Inputs

```jsonc
// list_managed_devices / list_compliance_policies
{"max_events": 500}
// get_managed_device / sync_device
{"device_id": "a1b2c3…"}
```

## Tests

```bash
pytest connectors/intune
```

Tests inject a fake `HTTPClient`, so they never touch Graph.
