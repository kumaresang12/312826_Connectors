# cf-http

Shared HTTP primitives for the connector framework services.

Purpose
-------

Every service in the connector framework exposes a FastAPI app and needs
the same handful of building blocks:

- a stable `ProblemDetail` (RFC 7807-ish) DTO for every non-2xx response,
- a global `HTTPException` handler that rewrites FastAPI's default
  `{"detail": ...}` shape into `ProblemDetail` so what we ship on the
  wire matches what we publish in OpenAPI,
- the `application/problem+json` media type constant.

Duplicating these across nine services (as the codebase originally did)
guarantees drift; this package is the single source of truth.

Usage
-----

```python
from cf_http import ProblemDetail, install_problem_detail_handler

app = FastAPI(...)
install_problem_detail_handler(app)
```

Any `HTTPException(status_code, detail=...)` raised anywhere in the app
is then serialised as a `ProblemDetail`-shaped body with the correct
`application/problem+json` media type and the original headers preserved.
