# PyForge HTTP API

The local FastAPI server exposes interactive OpenAPI documentation at http://127.0.0.1:8000/docs and the schema at http://127.0.0.1:8000/openapi.json.

Both endpoints accept a JSON body with a required source string and an optional optimize boolean. Optimization defaults to true. The backend controls execution limits.

~~~json
{"source": "print(2 + 3)\n", "optimize": true}
~~~

## Endpoints

| Endpoint | Response |
| --- | --- |
| POST /api/compile | A compilation result with completed phases, artifacts, and diagnostics. |
| POST /api/run | An object with compilation and execution fields. The execution field is null when compilation fails. |

A compilation result contains status (succeeded or failed), optimization_enabled, completed_phases in execution order, artifacts, and diagnostics. Each completed stage keeps its artifact, even if a later stage fails. The optimizer is omitted from completed_phases when disabled. Its artifact shows the unchanged listing and a disabled summary.

| Artifact field | Shape |
| --- | --- |
| tokens | Ordered token objects with kind, lexeme, span, and a typed value where applicable. |
| ast | A root_id and a flat nodes array. Each node has id, kind, span, and fields. Child objects contain node_id references. |
| symbols | Module and function scopes, symbols, resolved references to AST and symbol IDs, and available type facts. |
| ir and optimized_ir | A readable text listing and a structured program. The optimized artifact also carries the optimization summary. |
| bytecode | A readable text listing and a structured program with the typed constant pool, code units, resolved addresses, source spans, and IR origins. |

Artifact fields use null until their phase produces a result. Literal records contain kind and value fields. Integer and float payloads use decimal strings to preserve precision across the JavaScript boundary.

An execution result contains status (completed or failed), stdout, diagnostics, instructions_executed, work_used, and return_value. The module ends without a return value, so return_value is null. Runtime failure retains output committed before the fault.

## Diagnostics and transport errors

A diagnostic has phase, severity, code, message, span, and related fields. Source spans use one-based line and Unicode code-point columns with an exclusive end. A span can be null for a diagnostic without a source position.

- HTTP 200 carries compiler and runtime outcomes. Use the structured status and diagnostics to distinguish a program error from success.
- HTTP 413 means the JSON request exceeded the transport cap of 3,073,024 bytes. Source admitted by the transport still passes through the compiler's 256,000-code-point limit.
- HTTP 422 means the request could not be decoded or validated. Fields other than source and optimize are rejected.
- HTTP 500 returns a generic internal error. Logs record the exception type.

The Vite development and preview servers proxy /api to the local backend. Direct local requests are permitted from localhost and 127.0.0.1 on ports 5173 and 4173 through CORS. Compilation and execution state are created per request.
