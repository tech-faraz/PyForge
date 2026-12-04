"""Run the compiler phases in order and execute only successful bytecode."""

from dataclasses import dataclass
from typing import Literal

from backend.vm.bytecode import BytecodeProgram
from backend.vm.virtual_machine import ExecutionLimits, ExecutionResult, execute

from .ast_nodes import Module
from .code_generator import generate_bytecode
from .diagnostics import Diagnostic
from .ir import IRProgram
from .ir_generator import generate_ir
from .lexer import TokenStream, lex
from .optimizer import optimize
from .parser import parse
from .semantic import analyze
from .symbol_table import SemanticModel


@dataclass(slots=True)
class CompilationResult:
    optimization_enabled: bool
    tokens: TokenStream | None = None
    ast: Module | None = None
    symbols: SemanticModel | None = None
    ir: IRProgram | None = None
    optimized_ir: IRProgram | None = None
    bytecode: BytecodeProgram | None = None
    diagnostics: tuple[Diagnostic, ...] = ()

    @property
    def status(self) -> Literal["succeeded", "failed"]:
        return "succeeded" if self.bytecode is not None else "failed"


@dataclass(frozen=True, slots=True)
class RunResult:
    compilation: CompilationResult
    execution: ExecutionResult | None


def compile_source(source: str, *, optimize_ir: bool = True) -> CompilationResult:
    result = CompilationResult(optimize_ir)
    scanned = lex(source)
    result.diagnostics += scanned.diagnostics
    result.tokens = scanned.artifact
    if result.tokens is None:
        return result

    parsed = parse(result.tokens)
    result.diagnostics += parsed.diagnostics
    result.ast = parsed.artifact
    if result.ast is None:
        return result

    checked = analyze(result.ast)
    result.diagnostics += checked.diagnostics
    result.symbols = checked.artifact
    if result.symbols is None:
        return result

    lowered = generate_ir(result.ast, result.symbols)
    result.diagnostics += lowered.diagnostics
    result.ir = lowered.artifact
    if result.ir is None:
        return result

    optimized = optimize(result.ir, enabled=optimize_ir)
    result.diagnostics += optimized.diagnostics
    result.optimized_ir = optimized.artifact
    if result.optimized_ir is None:
        return result

    generated = generate_bytecode(result.optimized_ir)
    result.diagnostics += generated.diagnostics
    result.bytecode = generated.artifact
    return result


def run_source(
    source: str, limits: ExecutionLimits | None = None, *, optimize_ir: bool = True
) -> RunResult:
    compilation = compile_source(source, optimize_ir=optimize_ir)
    execution = execute(compilation.bytecode, limits) if compilation.bytecode is not None else None
    return RunResult(compilation, execution)
