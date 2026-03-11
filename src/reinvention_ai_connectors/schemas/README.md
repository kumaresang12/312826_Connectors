# JSON Schemas for Validation

This folder contains JSON Schema files for validating connector operation inputs
and outputs.

## Structure

- `operations/` - Operation-specific schemas
  - `{connector_id}/{operation}.json` - Input/output schemas for operations

## Example Schema Format

```json
{
  "$schema": "http://json-schema.org/draft-07/schema#",
  "type": "object",
  "properties": {
    "account_id": {
      "type": "string",
      "description": "Salesforce account ID"
    }
  },
  "required": ["account_id"]
}
```
