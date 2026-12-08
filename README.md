# PyForge

**PyForge: Design and Implementation of a Web-Based Compiler for a Subset of Python** is an advanced undergraduate Compiler Construction project (Option B).

PyForge translates a Python subset into three-address code, optimizes it, and executes custom stack instructions in the PyForge Virtual Machine (PFVM). The web workbench shows the artifacts of all six compiler phases alongside program output and diagnostics.

## Project status

The custom compiler, PFVM, local FastAPI service, and React workbench are implemented.

## Supported features

| Area | Support |
| --- | --- |
| Source | Four-space blocks, comments, decimal integers and floats, quoted strings, booleans, and lists |
| Expressions | Arithmetic, comparison chains, short-circuit `and` and `or`, `not`, calls, and indexing |
| Statements | Assignment, `if` / `elif` / `else`, `while`, `for`, expression statements, and function returns |
| Functions | Top-level definitions, positional arguments, local variables, module reads, and recursion |
| Collections and built-ins | Mutable lists with shared references, indexed assignment, iteration, `print()`, lazy `range()`, and `len()` |
| Compiler and VM | Six inspectable compiler phases, optional optimization, stack bytecode, source diagnostics, and bounded execution |
| Workbench | Monaco editor, examples, reset, phase status, six artifact views, IR comparison, and an output console |

The [language specification](docs/language-specification.md) is the full contract. The subset excludes imports, classes, dictionaries, slices, `break`, and `continue`.

## Project architecture

Source passes through the lexer, parser, semantic analyzer, IR generator, optional optimizer, and bytecode generator. The PFVM executes verified bytecode. FastAPI connects those components to the React workbench and keeps compilation and execution state separate per submission.

```text
PyForge/
├── backend/
│   ├── main.py and api_models.py      HTTP endpoints and artifact serialization
│   ├── compiler/                     Six phases, AST, symbols, diagnostics, and pipeline
│   └── vm/                           Stack bytecode, verifier, and PFVM
├── frontend/
│   ├── index.html and vite.config.js  Entry page, development proxy, and build
│   ├── package.json and lockfile      Frontend dependencies
│   └── src/                          Workbench, components, examples, and UI tests
├── docs/                             Language specification, grammar, architecture, and API
├── tests/                            Compiler, VM, and integration tests
├── requirements.txt                 Python runtime dependencies
├── requirements-dev.txt             Python test dependencies
└── pyproject.toml                    Python project metadata and test configuration
```

## Design documents

- [Language specification](docs/language-specification.md) defines the supported features, the internal no-value result, and deliberate differences from Python.
- [Grammar](docs/grammar.ebnf) describes the shapes of valid tokens, expressions, statements, and blocks.
- [Architecture](docs/architecture.md) defines what each phase receives and returns, how errors are reported, and how the virtual machine will run the resulting instructions.
- [HTTP API](docs/api.md) documents the compile and run endpoints, artifact schemas, and error responses.

The backend uses Python, FastAPI, and Pytest. The frontend uses React, Vite, Tailwind CSS, Monaco Editor, Vitest, and React Testing Library. Monaco and its worker are bundled locally.

## Run the web application on Windows

Install Python 3.11 or newer and Node.js 24 LTS with npm. Start two PowerShell terminals from the PyForge project root.

In the backend terminal:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

In the frontend terminal:

```powershell
Set-Location frontend
npm.cmd ci
npm.cmd run dev
```

Open `http://127.0.0.1:5173` in your browser. The editor starts with recursive factorial. Click **Run** to execute it or **Compile** to inspect artifacts before execution. Change the Optimize switch and submit again to compare modes. **Reset** restores the selected example. FastAPI's interactive docs are at `http://127.0.0.1:8000/docs`.

To check the API independently from PowerShell:

```powershell
$body = @{ source = 'print(2 + 3)'; optimize = $true } | ConvertTo-Json
$result = Invoke-RestMethod -Uri http://127.0.0.1:8000/api/run -Method Post -ContentType 'application/json' -Body $body
$result.execution.stdout
```

## Tests and build

```powershell
# From the repository root
.\.venv\Scripts\python.exe -m pytest -q

# From frontend after npm.cmd ci
npm.cmd test
npm.cmd run build
```

The frontend build goes to `frontend/dist`. For a local production preview, keep FastAPI running and run `npm.cmd run preview` from `frontend`.

## Deploy to Render and Vercel

Connect both services to the PyForge GitHub repository. Use the stable production domains so the frontend and API can be configured in two steps. Render can start with only localhost CORS while Vercel builds. After Vercel assigns its production URL, set the Render CORS variable and restart the service.

### Render backend

| Setting | Value |
| --- | --- |
| Service type and runtime | Web Service, Python 3 |
| Branch and root directory | `main`, repository root (leave Root Directory blank) |
| Python version | Latest available 3.12 patch, selected by `.python-version` |
| Build command | `pip install -r requirements.txt` |
| Start command | `uvicorn backend.main:app --host 0.0.0.0 --port $PORT --workers 1 --timeout-keep-alive 5` |
| Health check path | `/health` |
| `PYFORGE_PUBLIC` | `1` |
| `CORS_ALLOWED_ORIGINS` | `https://<frontend>.vercel.app` or the actual production frontend origin |

Render supplies `PORT`. Use comma-separated exact origins if you have multiple frontend domains. Include the scheme and host, and omit paths. Local Vite development and preview origins are allowed by default. [Render FastAPI guide](https://render.com/docs/deploy-fastapi) · [Python version selection](https://render.com/docs/python-version)

### Vercel frontend

| Setting | Value |
| --- | --- |
| Production branch | `main` |
| Framework preset | Vite |
| Root directory | `frontend` |
| Node.js version | `24.x` |
| Install command | `npm ci` |
| Build command | `npm run build` |
| Output directory | `dist` |
| `VITE_API_BASE_URL` | `https://<backend>.onrender.com`, set for Production |

Use the actual API origin without an `/api` suffix. Vite embeds this variable during the build, so redeploy the frontend after changing it. The variable can be left unset locally to use the Vite proxy. For a preview deployment, configure its API base URL in Vercel and add its exact frontend origin in Render. [Vercel Vite guide](https://vercel.com/docs/frameworks/frontend/vite) · [Vercel Node.js versions](https://vercel.com/docs/functions/runtimes/node-js/node-js-versions)

### Public execution limits

Both submission endpoints share a 16 KiB JSON body limit, a 10-second upload limit, and an allowance of 30 admitted requests per rolling minute in public mode. One submission at a time is admitted per process. Over-limit and busy responses include `Retry-After`. The HTTP limit includes JSON overhead and applies before the usual 256,000-code-point lexer limit. The VM retains its existing limits, including 100,000 operations, 1,000,000 work units, 128 call frames, 64,000 bytes of output, and 10,000 elements per list. The compiler produces bytecode, and only the custom PFVM executes it.

The browser waits up to 120 seconds and shows a waiting message during slow requests. A Render free instance can take about a minute to wake after inactivity. The browser deadline only ends the browser request, and the server upload timeout only covers receiving the body. Compilation and execution have no hard wall-clock deadline or separate process isolation. The API is unauthenticated, and CORS applies to browsers. Direct clients can consume the shared allowance, which resets on restart and is tracked separately for each worker or replica. Compiler artifacts can also produce large responses. This setup is intended for a low-traffic demonstration. [Render free instances](https://render.com/docs/free)

### Verify after deployment

- Open `https://<backend>.onrender.com/health` and confirm HTTP 200 with `{"status":"ok"}`.
- Open the Vercel production URL. Confirm its API preflight allows that origin and omits permission for an unrelated origin.
- Compile and run the recursive factorial example with optimization enabled and disabled. Confirm `6`, `24`, and `120` each appear on their own line, with a final newline in API stdout. Check all six inspector views.
- Confirm lexer, semantic, and runtime errors show source locations. Check that an oversized submission returns `413` and a rate-limited submission returns `429` with `Retry-After`.
- After a free instance goes idle, verify the frontend shows its waiting state and can recover from a failed request with a new submission.

## Python interfaces

To scan source directly, import `lex` from `backend.compiler.lexer`. The result contains a token tuple in `artifact` on success or a positioned error in `diagnostics` on failure. Newlines preserve their original spelling. Synthesized layout and end-of-file tokens have empty lexemes.

Pass the successful lexer artifact to `parse` from `backend.compiler.parser`. Its result contains a `Module` syntax tree or the first syntax diagnostic. Parsing the acceptance example lets you inspect the recursive call, list assignment, and loop without running the program.

Pass the successful parser artifact to `analyze` from `backend.compiler.semantic`. The result exposes module and function symbol tables, resolved references, and available type information. On failure it returns source-ordered semantic diagnostics. The factorial example passes semantic analysis.

Pass the AST and its successful semantic model to `generate_ir` from `backend.compiler.ir_generator`. Its artifact separates the module entry from function code units. Use `format_ir` from `backend.compiler.ir` to display the three-address code. The factorial example generates both a loop in the module and a recursive call in its function unit.

Pass the original IR to `optimize` from `backend.compiler.optimizer`. Keep the original artifact for the before view and use the returned artifact for the after view. `optimize(original, enabled=False)` selects the unoptimized instructions. Use `format_optimization_summary` with the returned artifact's `optimization` field for transformation counts. `format_ir(program, show_metering=True)` includes checks retained for the VM.

Pass either IR artifact to `generate_bytecode` from `backend.compiler.code_generator`. Use `format_bytecode` from `backend.vm.bytecode` to inspect its instructions. Pass successful bytecode to `execute` from `backend.vm.virtual_machine` to get the captured output, runtime diagnostics, and execution counters. An optional `ExecutionLimits` value configures the VM's limits.

## Acceptance example

```python
def factorial(n):
    if n <= 1:
        return 1
    return n * factorial(n - 1)

numbers = [3, 4, 5]

for num in numbers:
    print(factorial(num))
```

Both optimized and unoptimized runs through the compiler and PFVM produce this output, with a final newline.

```text
6
24
120
```

## Local scope and limitations

Editor text and results live in the current tab and reset on reload. Monaco highlights Python syntax while the compiler checks which constructs belong to the approved subset. The API returns every completed artifact, so large programs can produce large responses.

The production build loads Monaco and its worker separately from the main app. Vite may report that the Monaco JavaScript chunk exceeds its default size warning threshold. The chunk is bundled locally and needs no external editor service.

## Live demonstration

| Program | What to show |
| --- | --- |
| Recursive factorial | Run with optimization on and off. Compare IR and inspect the recursive call in bytecode. |
| Nested loops | Run the example and confirm `9`. Inspect the loop back edges and iterator instructions. |
| List mutation | Run the example and confirm `[3, 9, 5]`. Explain why mutating an alias updates the original list. |
| `print(2 + 3 * 4)` | Compile with optimization enabled and compare the arithmetic instructions with the folded result `14`. |
| `x = 1e+`, then `print(missing)` | Compile each separately to show a syntax error and a semantic error. |
| Runtime diagnostic | Run the example. The console keeps `Before the error`, and the diagnostic links to `8 / 0`. |
