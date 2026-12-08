import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
import httpx

from backend import main
from backend.compiler.lexer import MAX_SOURCE_LENGTH
from backend.main import app, create_app
from backend.vm.virtual_machine import ExecutionLimits


def documented_factorial():
    path = Path(__file__).resolve().parents[2] / "README.md"
    fence = chr(96) * 3
    return path.read_text(encoding="utf-8").split(fence + "python\n", 1)[1].split(fence, 1)[0]


def request(method, path, *, application=app, **options):
    async def send():
        transport = httpx.ASGITransport(app=application)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            return await client.request(method, path, **options)

    return asyncio.run(send())


def post(action, source, *, application=app, **options):
    response = request("POST", f"/api/{action}", application=application, json={"source": source, **options})
    assert response.status_code == 200, response.text
    return response.json()


def test_compile_returns_all_artifacts_and_stable_ast_reference_ids():
    result = post("compile", 'x = 9007199254740993\nprint(x)')
    assert result["status"] == "succeeded"
    assert result["completed_phases"] == ["lexer", "parser", "semantic", "ir", "optimizer", "codegen"]
    assert result["diagnostics"] == []
    artifacts = result["artifacts"]
    assert all(value is not None for value in artifacts.values())
    literal = next(token["value"] for token in artifacts["tokens"] if token["kind"] == "INTEGER")
    assert literal == {"kind": "integer", "value": "9007199254740993"}
    tree = artifacts["ast"]
    root = tree["nodes"][tree["root_id"]]
    first_statement = tree["nodes"][root["fields"]["items"][0]["node_id"]]
    assert first_statement["kind"] == "Assign"
    references = artifacts["symbols"]["references"]
    assert tree["nodes"][references[-1]["node_id"]]["kind"] == "Name"
    assert "store_global x" in artifacts["ir"]["text"]
    assert artifacts["optimized_ir"]["optimization"]["enabled"] is True
    assert any(value == literal for value in artifacts["bytecode"]["program"]["constants"])
    assert "CALL_BUILTIN" in artifacts["bytecode"]["text"]
    bytecode = artifacts["bytecode"]["program"]["entry"]["instructions"]
    assert bytecode[0]["origin"]["block"]["kind"] == "label"
    assert bytecode[0]["span"]["start"] == {"line": 1, "column": 5}


@pytest.mark.parametrize("public", ["0", "1"])
def test_factorial_through_api_with_and_without_optimization(monkeypatch, public):
    monkeypatch.setenv("PYFORGE_PUBLIC", public)
    application = create_app()
    source = documented_factorial()
    enabled = post("run", source, application=application, optimize=True)
    disabled = post("run", source, application=application, optimize=False)
    assert enabled["execution"] == disabled["execution"]
    assert enabled["execution"] == {
        "status": "completed", "stdout": "6\n24\n120\n", "diagnostics": [],
        "instructions_executed": 145, "work_used": 93, "return_value": None,
    }
    assert enabled["compilation"]["optimization_enabled"] is True
    assert disabled["compilation"]["optimization_enabled"] is False
    assert "optimizer" not in disabled["compilation"]["completed_phases"]
    enabled_ir = enabled["compilation"]["artifacts"]
    disabled_ir = disabled["compilation"]["artifacts"]
    assert enabled_ir["ir"] == disabled_ir["ir"]
    assert enabled_ir["optimized_ir"]["text"] != enabled_ir["ir"]["text"]
    assert disabled_ir["optimized_ir"]["text"] == disabled_ir["ir"]["text"]


@pytest.mark.parametrize(
    ("source", "phase", "completed", "code", "start"),
    [
        ("@", "lexer", [], "LEX_UNEXPECTED_CHARACTER", (1, 1)),
        ("x = 1e+", "parser", ["lexer"], "SYN_EXPECTED_TOKEN", (1, 6)),
        ("print(nope)", "semantic", ["lexer", "parser"], "SEM_UNDEFINED_NAME", (1, 7)),
    ],
)
def test_compiler_failure_keeps_earlier_artifacts_and_does_not_run(source, phase, completed, code, start):
    result = post("run", source)
    assert result["execution"] is None
    compilation = result["compilation"]
    assert compilation["status"] == "failed"
    assert compilation["completed_phases"] == completed
    artifacts = compilation["artifacts"]
    assert (artifacts["tokens"] is not None) == ("lexer" in completed)
    assert (artifacts["ast"] is not None) == ("parser" in completed)
    assert artifacts["bytecode"] is None
    error, = compilation["diagnostics"]
    assert (error["phase"], error["code"]) == (phase, code)
    assert error["span"]["start"] == {"line": start[0], "column": start[1]}


def test_compile_stops_before_execution_and_runtime_error_keeps_output():
    source = "print(5)\nprint(8 / 0)"
    compiled = post("compile", source)
    assert compiled["status"] == "succeeded" and compiled["diagnostics"] == []
    assert "execution" not in compiled
    result = post("run", source)
    assert result["compilation"]["status"] == "succeeded"
    run = result["execution"]
    assert run["status"] == "failed" and run["stdout"] == "5\n"
    error, = run["diagnostics"]
    assert error["code"] == "RUN_DIVISION_BY_ZERO"
    assert error["span"] == {
        "start": {"line": 2, "column": 7}, "end": {"line": 2, "column": 12},
    }


@pytest.mark.parametrize(
    ("source", "limits", "code"),
    [
        ("while True:\n    1 + 2", ExecutionLimits(instruction_budget=12), "RUN_BUDGET_EXCEEDED"),
        ("def f():\n    return f()\nf()", ExecutionLimits(call_depth=2), "RUN_CALL_DEPTH"),
        ("print('hello')", ExecutionLimits(output_bytes=2), "RUN_OUTPUT_LIMIT"),
        ("print(7 * 7)", ExecutionLimits(max_integer_bits=4), "RUN_VALUE_LIMIT"),
    ],
)
def test_server_limits_match_across_optimization_modes(source, limits, code):
    application = create_app(limits)
    on = post("run", source, application=application, optimize=True)["execution"]
    off = post("run", source, application=application, optimize=False)["execution"]
    assert on == off
    assert on["diagnostics"][0]["code"] == code


def test_source_limit_and_transport_body_limit_are_distinct():
    source_result = post("compile", " " * (MAX_SOURCE_LENGTH + 1))
    assert source_result["diagnostics"][0]["code"] == "LEX_SOURCE_LIMIT"
    transport_result = request("POST", "/api/run", json={"source": " " * main.MAX_REQUEST_BYTES})
    assert transport_result.status_code == 413
    assert transport_result.json() == {"detail": "Request body is too large."}


def test_transport_limit_also_applies_to_streamed_requests():
    async def chunks():
        yield b'{"source":"'
        yield b" " * main.MAX_REQUEST_BYTES
        yield b'"}'

    response = request("POST", "/api/compile", content=chunks(), headers={"Content-Type": "application/json"})
    assert response.status_code == 413


@pytest.mark.parametrize(
    "body",
    [
        "{",
        '{"source": false}',
        '{"source": "print(1)", "optimize": "false"}',
        '{"source": "", "limits": {"instruction_budget": 999999999}}',
        r'{"source": "\ud800"}',
        "[" * 3000 + "]" * 3000,
    ],
)
def test_invalid_payloads_return_a_safe_422_response(body):
    result = request("POST", "/api/run", content=body, headers={"Content-Type": "application/json"})
    assert result.status_code == 422
    assert set(result.json()) == {"detail"}


def test_unexpected_error_is_redacted_and_server_remains_available(monkeypatch, caplog):
    original = main.compile_source

    def fail(*_args, **_kwargs):
        raise RuntimeError("private editor content")

    monkeypatch.setattr(main, "compile_source", fail)
    failure = request("POST", "/api/compile", json={"source": "print(1)"})
    assert failure.status_code == 500
    assert "private editor content" not in failure.text
    assert "private editor content" not in caplog.text
    monkeypatch.setattr(main, "compile_source", original)
    assert post("compile", "print(1)")["status"] == "succeeded"


def test_cors_allows_local_dev_and_rejects_other_origins():
    headers = {"Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "content-type"}
    origin = "http://localhost:5173"
    accepted = request("OPTIONS", "/api/run", headers={**headers, "Origin": origin})
    assert accepted.status_code == 200
    assert accepted.headers["Access-Control-Allow-Origin"] == origin
    denied = request("OPTIONS", "/api/run", headers={**headers, "Origin": "https://example.invalid"})
    assert "Access-Control-Allow-Origin" not in denied.headers


def test_long_flat_ast_can_be_transmitted_without_recursive_json():
    source = "print(" + "+".join("1" for _ in range(1200)) + ")"
    compilation = post("compile", source)
    assert compilation["status"] == "succeeded"
    tree = compilation["artifacts"]["ast"]
    assert len(tree["nodes"]) > 2_000


def test_concurrent_requests_keep_state_and_output_separate():
    def run(number):
        source = f"xs = [{number}]\nxs[0] = xs[0] + 1\nprint(xs)"
        return post("run", source)["execution"]["stdout"]

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert list(pool.map(run, range(10))) == [f"[{value + 1}]\n" for value in range(10)]


def test_openapi_exposes_both_typed_endpoints():
    schema = request("GET", "/openapi.json").json()
    assert set(schema["paths"]) == {"/api/compile", "/api/run", "/health"}
    components = schema["components"]["schemas"]
    assert {"SourceRequest", "CompileResponse", "RunResponse", "Diagnostic"} <= components.keys()
    assert json.dumps(schema)


def test_health_does_not_invoke_the_compiler(monkeypatch):
    def fail(*_args, **_kwargs):
        pytest.fail("Health must not run the compiler")

    monkeypatch.setattr(main, "compile_source", fail)
    assert request("GET", "/health").json() == {"status": "ok"}


def test_configured_cors_preserves_local_origins_and_matches_production_exactly(monkeypatch):
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", " https://pyforge.example/ , https://preview.example ")
    application = create_app()
    for origin in ("http://localhost:5173", "https://pyforge.example", "https://preview.example"):
        headers = {"Origin": origin, "Access-Control-Request-Method": "POST"}
        response = request("OPTIONS", "/api/run", headers=headers, application=application)
        assert response.headers["Access-Control-Allow-Origin"] == origin
    denied = request("GET", "/health", headers={"Origin": "https://other.pyforge.example"}, application=application)
    assert "Access-Control-Allow-Origin" not in denied.headers


@pytest.mark.parametrize("origin", ["*", "https://*.example", "https://app.example/path", "https://user@app.example"])
def test_invalid_cors_configuration_fails_closed(monkeypatch, origin):
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", origin)
    with pytest.raises(ValueError, match="exact HTTP"):
        create_app()


def test_public_rate_and_body_limits_apply_before_compilation(monkeypatch):
    monkeypatch.setenv("PYFORGE_PUBLIC", "1")
    monkeypatch.setattr(main, "PUBLIC_REQUESTS_PER_MINUTE", 2)
    now = [100.0]
    monkeypatch.setattr(main, "monotonic", lambda: now[0])
    application = create_app()
    assert request("POST", "/api/compile", json={"source": " " * 16384}, application=application).status_code == 413
    assert post("run", "print(5)", application=application)["execution"]["stdout"] == "5\n"
    limited = request("POST", "/api/run", json={"source": "print(1)"}, application=application)
    assert (limited.status_code, limited.headers["Retry-After"]) == (429, "60")
    assert request("GET", "/health", application=application).status_code == 200
    now[0] += 60
    assert post("compile", "print(1)", application=application)["status"] == "succeeded"


def test_public_slow_upload_times_out_and_releases_the_compiler_slot(monkeypatch):
    monkeypatch.setenv("PYFORGE_PUBLIC", "1")
    monkeypatch.setattr(main, "PUBLIC_BODY_TIMEOUT", 0.1)

    async def exercise():
        transport = httpx.ASGITransport(app=create_app())
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            started = asyncio.Event()

            async def slow_body():
                started.set()
                yield b'{"source":'
                await asyncio.sleep(60)

            pending = asyncio.create_task(client.post("/api/run", content=slow_body()))
            await started.wait()
            busy = await client.post("/api/compile", json={"source": "print(1)"})
            assert (busy.status_code, busy.headers["Retry-After"]) == (503, "2")
            assert (await pending).status_code == 408
            assert (await client.post("/api/compile", json={"source": "print(1)"})).status_code == 200

    asyncio.run(exercise())
