# Trace ID Extraction

**How to get the current trace ID from OpenTelemetry**

---

## Get Current Trace ID

```python
from opentelemetry import trace
from typing import Optional

def get_trace_id() -> Optional[str]:
    """
    Get the current trace ID as a hex string.
    
    Returns:
        str: 32-character hex trace ID if a valid span exists
        None: If no active span or span context is invalid
    """
    span = trace.get_current_span()
    if span and span.get_span_context().is_valid:
        trace_id = span.get_span_context().trace_id
        return format(trace_id, '032x')  # Convert to 32-char hex
    return None
```

---

## Usage Example

```python
from opentelemetry import trace
from typing import Optional
from fastapi import FastAPI

app = FastAPI()

def get_trace_id() -> Optional[str]:
    """
    Get the current trace ID as a hex string.
    
    Returns:
        str: 32-character hex trace ID if a valid span exists
        None: If no active span or span context is invalid
    """
    span = trace.get_current_span()
    if span and span.get_span_context().is_valid:
        trace_id = span.get_span_context().trace_id
        return format(trace_id, '032x')
    return None

@app.post("/api/invoke")
async def invoke_connector(request: InvokeRequest):
    # Get trace ID
    trace_id = get_trace_id()
    
    if trace_id:
        # Use in logging
        logger.info(f"Processing request", extra={"trace_id": trace_id})
        
        # Include in Kafka event
        event = {
            "type": "connector.invoked",
            "trace_id": trace_id,
            "data": {...}
        }
        await kafka_producer.send(event)
        
        return {"status": "success", "trace_id": trace_id}
    else:
        # Handle case where no trace is active
        logger.warning("No active trace context")
        return {"status": "success", "trace_id": None}
```

---

**That's it!** Copy the function and use it anywhere you need the trace ID.
