"""HTTP schemas and JSON adapters for compiler artifacts."""

from dataclasses import fields, is_dataclass
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, field_validator

from .compiler import ir
from .compiler.ast_nodes import Node, iter_ast_nodes
from .compiler.diagnostics import Diagnostic, Span
from .compiler.pipeline import CompilationResult, RunResult
from .compiler.symbol_table import SemanticModel
from .vm.bytecode import format_bytecode
from .vm.virtual_machine import ExecutionResult


class SourceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    source: str
    optimize: bool = True

    @field_validator("source")
    @classmethod
    def valid_unicode(cls, text: str) -> str:
        try:
            text.encode("utf-8")
        except UnicodeEncodeError:
            raise ValueError("Source must be valid Unicode.") from None
        return text


class ErrorResponse(BaseModel):
    detail: str


class LiteralValue(BaseModel):
    kind: Literal["integer", "float", "boolean", "string", "no-value"]
    value: str | bool | None


class TokenView(BaseModel):
    kind: str
    lexeme: str
    span: Span
    value: LiteralValue | None


class AstNodeView(BaseModel):
    id: int
    kind: str
    span: Span
    fields: dict[str, Any]


class AstView(BaseModel):
    root_id: int
    nodes: list[AstNodeView]


class IrView(BaseModel):
    text: str
    program: dict[str, Any]
    optimization: ir.OptimizationSummary | None = None


class BytecodeView(BaseModel):
    text: str
    program: dict[str, Any]


class CompilerArtifacts(BaseModel):
    tokens: list[TokenView] | None = None
    ast: AstView | None = None
    symbols: SemanticModel | None = None
    ir: IrView | None = None
    optimized_ir: IrView | None = None
    bytecode: BytecodeView | None = None


class CompileResponse(BaseModel):
    status: Literal["succeeded", "failed"]
    optimization_enabled: bool
    completed_phases: list[Literal["lexer", "parser", "semantic", "ir", "optimizer", "codegen"]]
    artifacts: CompilerArtifacts
    diagnostics: tuple[Diagnostic, ...]


class RunResponse(BaseModel):
    compilation: CompileResponse
    execution: ExecutionResult | None


def _literal(constant: ir.Constant) -> dict:
    value = constant.value
    if type(value) in (int, float):
        value = repr(value)
    return {"kind": constant.value_type.value, "value": value}


_OPERAND_KINDS = {
    ir.Temporary: "temporary",
    ir.Label: "label",
    ir.Binding: "binding",
    ir.Callee: "callee",
}


def _wire(value: Any) -> Any:
    if isinstance(value, ir.Constant):
        return _literal(value)
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, tuple):
        return [_wire(item) for item in value]
    if is_dataclass(value):
        record = {member.name: _wire(getattr(value, member.name)) for member in fields(value)}
        kind = _OPERAND_KINDS.get(type(value))
        if kind is not None:
            record["kind"] = kind
        return record
    return value


def _ast_view(root: Node) -> AstView:
    # Serialize an ID-linked table since valid flat expressions can be
    # thousands of AST levels deep.
    nodes = tuple(iter_ast_nodes(root))
    ids = {id(node): index for index, node in enumerate(nodes)}

    def field_value(value: Any) -> Any:
        if isinstance(value, Node):
            return {"node_id": ids[id(value)]}
        if isinstance(value, tuple):
            return [field_value(child) for child in value]
        return value

    return AstView(root_id=0, nodes=[
        AstNodeView(
            id=index, kind=type(node).__name__, span=node.span,
            fields={
                member.name: (
                    _literal(ir.Constant(getattr(node, member.name)))
                    if type(node).__name__ == "Literal" and member.name == "value"
                    else field_value(getattr(node, member.name))
                )
                for member in fields(node) if member.name != "span"
            },
        )
        for index, node in enumerate(nodes)
    ])


def compile_response(result: CompilationResult) -> CompileResponse:
    artifacts = CompilerArtifacts()
    completed = []
    if result.tokens is not None:
        completed.append("lexer")
        artifacts.tokens = [
            TokenView(
                kind=token.kind, lexeme=token.lexeme, span=token.span,
                value=_literal(ir.Constant(token.value)) if token.value is not None else None,
            ) for token in result.tokens
        ]
    if result.ast is not None:
        completed.append("parser")
        artifacts.ast = _ast_view(result.ast)
    if result.symbols is not None:
        completed.append("semantic")
        artifacts.symbols = result.symbols
    if result.ir is not None:
        completed.append("ir")
        artifacts.ir = IrView(text=ir.format_ir(result.ir), program=_wire(result.ir))
    if result.optimized_ir is not None:
        if result.optimization_enabled:
            completed.append("optimizer")
        artifacts.optimized_ir = IrView(
            text=ir.format_ir(result.optimized_ir), program=_wire(result.optimized_ir),
            optimization=result.optimized_ir.optimization,
        )
    if result.bytecode is not None:
        completed.append("codegen")
        artifacts.bytecode = BytecodeView(text=format_bytecode(result.bytecode), program=_wire(result.bytecode))
    return CompileResponse(
        status=result.status, optimization_enabled=result.optimization_enabled,
        completed_phases=completed, artifacts=artifacts, diagnostics=result.diagnostics,
    )


def run_response(result: RunResult) -> RunResponse:
    return RunResponse(compilation=compile_response(result.compilation), execution=result.execution)
