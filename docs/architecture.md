# PyForge architecture

PyForge has six compiler phases and a separate interpreter for the resulting bytecode. The compiler reads source as data. Neither the compiler nor the PFVM invokes Python's source execution facilities, a shell, or an external language interpreter. The frontend renders artifacts produced by the backend.

## Phase interfaces

The interfaces below are the Python entry points for the compiler and PFVM.

| Phase and module | Interface | Result |
| --- | --- | --- |
| 1. Lexing, lexer.py | lex(source: str) → PhaseResult[TokenStream] | Ordered tokens and decoded literal values, ending with EOF |
| 2. Parsing, parser.py | parse(tokens: TokenStream) → PhaseResult[Module] | A module AST with source spans |
| 3. Semantic analysis, semantic.py | analyze(module: Module) → PhaseResult[SemanticModel] | Module and function symbol tables, resolved references, assignment checks, and available type facts |
| 4. IR generation, ir_generator.py | generate_ir(module: Module, model: SemanticModel) → PhaseResult[IRProgram] | Three-address code for the module entry point and each function |
| 5. Optimization, optimizer.py | optimize(program: IRProgram, *, enabled: bool = True) → PhaseResult[IRProgram] | A separate IR program and transformation counts |
| 6. Target generation, code_generator.py | generate_bytecode(program: IRProgram) → PhaseResult[BytecodeProgram] | A constant pool and addressed PFVM instructions per code unit |
| PFVM, virtual_machine.py | execute(program: BytecodeProgram, limits: ExecutionLimits \| None = None) → ExecutionResult | Captured output, completion status, counters, and runtime diagnostics |

PhaseResult contains artifact (an optional phase value) and diagnostics (an ordered list). A successful phase returns a complete artifact, possibly with warnings. A failed phase returns an error diagnostic and no artifact. Later phases do not start after an error. An empty program still produces the normal phase artifacts.

The pipeline exposes compile_source(source, *, optimize_ir=True) → CompilationResult and run_source(source, limits=None, *, optimize_ir=True) → RunResult. CompilationResult contains status, artifacts from every completed phase, and a combined diagnostic list. RunResult pairs the compilation with an ExecutionResult when execution starts. ExecutionResult carries status, stdout, diagnostics, execution counters, and the module's no-value result. stdout retains output committed before a runtime failure.

### Artifact formats

- A token contains kind, lexeme, span, and value. Value is null for a token without a literal payload. Layout and EOF tokens have an empty lexeme when synthesized. The AST contains node kinds, named fields, and spans. Stable traversal order supplies IDs for cross-references within an artifact.
- A symbol entry contains an ID, name, kind (variable, parameter, function, or builtin), scope ID, and a declaration span when applicable. Function and builtin entries carry parameter or arity information. Resolved references identify their AST node and symbol IDs.
- An IR artifact contains the module entry and the function units. Each unit has a name, ordered parameters, and ordered blocks. A block has a label and instructions. An instruction contains op, optional destination, ordered operands, and span. Operands distinguish constants, temporary IDs, binding IDs, function IDs, and block labels.
- A bytecode artifact contains the entry unit, constant pool, and code units. Each unit has an ID, name, arity, local slot count, and instructions. An instruction contains a zero-based address local to its unit, an opcode, ordered operands, and a span. Jump addresses refer to instructions in the current unit.
- JSON representations of integer and float literals use typed decimal strings to avoid rounding large integers in JavaScript. An internal no-value constant uses an explicit kind and a null payload. Strings and booleans use native JSON values inside their typed literal records.

## Diagnostics

All compiler phases and the VM use the same diagnostic format. Code is a stable identifier for tests and frontend behavior. Message is plain text suitable for display. The span identifies the failing source construct. Related locations give optional context such as an earlier declaration or a call site.

~~~json
{
  "phase": "runtime",
  "severity": "error",
  "code": "RUN_DIVISION_BY_ZERO",
  "message": "Division by zero.",
  "span": {
    "start": { "line": 1, "column": 7 },
    "end": { "line": 1, "column": 12 }
  },
  "related": []
}
~~~

This span covers the expression inside the parentheses of `print(8 / 0)`. Lines and columns are one-based. Columns count Unicode code points. Start is inclusive and end is exclusive. CRLF is one line break. Zero-width spans identify insertion points such as EOF. INDENT and DEDENT are anchored at the first code character of the applicable line, or at EOF for final dedents. A diagnostic without a source location uses a null span. Each related entry has a message and span. The frontend converts columns to Monaco's UTF-16 coordinates before highlighting.

Phase values are lexer, parser, semantic, ir, optimizer, codegen, and runtime. Severity values are error and warning. Example codes include LEX_TAB, SYN_EXPECTED_TOKEN, SEM_UNBOUND_LOCAL, and RUN_BUDGET_EXCEEDED. When several diagnostics are produced in a phase, use source order, with emission order for ties. The VM reports the first runtime error and stops.

## AST and name resolution

The recursive-descent parser builds a Module containing FunctionDef nodes and module statements. A FunctionDef contains Parameter nodes and a Block. Statements are Assign, If, While, For, Return, and ExprStmt. Expressions are Literal, Name, Unary, Binary, Logical, CompareChain, Call, ListLiteral, and Index. Assign has a NameTarget or IndexTarget. All nodes retain spans. If contains ordered condition and block pairs plus an optional else block. CompareChain stores its ordered operands and comparison operators.

The parser reads lexer tokens directly. It uses one routine per precedence level and consumes INDENT and DEDENT around each suite. Grouping parentheses expand the enclosed expression's span. Statement and block spans end at the last syntax token, excluding line endings and trailing comments. The parser returns the first syntax diagnostic and no partial tree on failure.

The semantic checker collects module bindings and function signatures first. For each function it collects local binding sites before resolving references. Definite assignment is tracked through control flow. At branches, intersect the initialized names from the branches that can reach the join. Returns terminate their paths. Loops can have zero iterations. Function reads of globals resolve to known module slots and can still fail at runtime if those slots have not been initialized.

The semantic result contains the module scope, per-function scopes, references, and available expression type facts. Scope and symbol IDs are assigned deterministically within a compilation. AST node IDs follow zero-based preorder in dataclass field and tuple order. Reference records give the access kind and span and flag reads of globals inside functions for a runtime initialization check.

The checker tracks possible types for initialized variables. Reaching branches contribute the union of their possible types for each definitely assigned variable. The checker forgets types that loop back edges could change while preserving which variables were initialized before the loop. It reports an operand type error when no possible type combination supports the operation. User-function return types, list element types, and function reads of globals remain unknown. Value checks such as division by zero, range step zero, and index bounds are reserved for execution. Name and type validation examines the full AST, including operands that may be skipped at runtime. Definite-assignment checks apply only where a control-flow path reaches the read.

## Three-address code and optimization

The IR uses separate units for module code and functions. Operations cover constant and slot loads, slot stores, copies, arithmetic, comparisons, list creation, indexing, indexed stores, iterator creation and advancement, function and builtin calls, jumps, branches, and returns. Calls and list construction take ordered sequences of previously evaluated temporary values. A for loop has a test block that advances the iterator and branches to an exhaustion target. Logical operators and comparison chains lower to control flow so skipped expressions have no effects.

Each code unit has an entry label, ordered blocks, and its local bindings. Function units also carry their function symbol ID and ordered parameter bindings. The program carries module variable bindings separately. The generator consumes the semantic model's symbol and reference IDs using the shared AST preorder traversal. This keeps shadowed names in distinct slots and resolves recursion to the same function ID as calls from other units.

Each block ends with an explicit terminator and branch labels refer to blocks in the same unit. Temporary and label IDs are unique across the program. The IR allows multiple writes to a result temporary where branches meet. For example, a logical expression initially copies its left operand to the result and overwrites it only on the right-operand path. A comparison chain reuses each middle operand and jumps to the join on the first false comparison. Statements after a terminator can be lowered in a disconnected block for inspection.

| IR instruction | Contract |
| --- | --- |
| t = CONST literal, t = COPY source | Materialize a typed literal or copy the value of a temporary. A copy of a list value shares its reference. |
| t = LOAD_GLOBAL binding, t = LOAD_LOCAL binding | Read the indicated slot. A global load preserves the initialization check, including loads inside functions. |
| STORE_GLOBAL binding, t and STORE_LOCAL binding, t | Store the value from the temporary, sharing references to mutable values. |
| t = ADD a, b and other operator instructions | Apply PyForge's operand rules. Division, floor division, and remainder preserve the zero-divisor check. |
| t = BUILD_LIST values, t = GET_ITEM container, index, SET_ITEM container, index, value | Build a fresh list, read from an indexable value, or mutate a list in place. Index operations retain the type and bounds checks. The value for an indexed assignment is evaluated first. |
| t = GET_ITER iterable, item = ITER_NEXT iterator, body, exhausted | Capture the iterable once. Advance it and jump to the body with an item or to the exhausted block without defining one. List iterators read current elements from the original list. |
| t = CALL callee, args and t = CALL_BUILTIN callee, args | Call by resolved symbol ID with evaluated arguments in source order. The range builtin retains its zero-step check. |
| BRANCH test, true_label, false_label and JUMP label | Select a destination by truthiness or jump directly. |
| RETURN t and HALT | Return from the current function or finish the module. Bare and implicit returns use a typed no-value constant. |

Every instruction carries a source span, including the checks deferred to the PFVM. Synthetic control-flow endings and implicit returns can use a zero-width end span. The text formatter renders names and labels for display. Later phases consume the structured IR.

The optimizer propagates immutable constants through temporary operands within a basic block. Reassigning a temporary replaces or clears its known value. Facts start empty at each block entry. Slot loads, calls, and iterator results do not become constant facts. Optimized instructions accept immediate constants in value operand positions. The optimizer folds scalar arithmetic, comparisons, and logical not. It simplifies branches with known truthiness, including the branches that implement short-circuit expressions and comparison chains. Computations beyond the folding bounds or with a possible runtime error retain their original operation and span.

Reachability is calculated from each unit's entry using the simplified branch targets. Unreachable blocks are discarded, while every function unit is retained. Dead-code elimination uses temporary use counts across reachable blocks. It discards unused constant and copy producers while retaining calls, potentially failing instructions, mutable operations, and iterator state changes. Use counts are conservative when multiple instructions write the same temporary. The original IR remains available. The separate optimized artifact records transformation counts and maps surviving instruction sites to the original block label and instruction index.

Observable behavior includes committed output in order, mutations and other effects visible to subsequent source operations, termination, and the first runtime diagnostic with its source position. List access, arithmetic, calls, and formatting can fail. An unused result does not justify discarding an operation that might fail. Optimizations preserve evaluation order wherever effects or failures are possible.

Execution limits use a canonical meter derived from unoptimized lowering. An unchanged instruction has its normal operation charge. A rewritten instruction has a meter event that replaces the charge for the replacement opcode. The event retains the original operation and any known inputs and result needed for work and value-size checks. A deleted constant or copy becomes a charge-only instruction at its original position. A copy moves an existing value or reference, so its charge is independent of the value's size. Reaching a charge must perform the same budget and value-limit checks as the original instruction before using any folded result. Materializing an immediate or a folded result adds no separate logical charge. Unreachable paths carry no charges.

The text formatter hides charge-only instructions by default for side-by-side listings. It can display them and annotate rewritten instructions when inspecting metering. The PFVM implements the retained events. The differential tests compare complete results, including output, status, the first runtime diagnostic, and execution counters under the same limits.

## Bytecode and virtual machine

Instructions consume operands from the current frame's stack. A binary instruction pops the right operand and then the left operand. A stack-producing instruction leaves its result on top. Code generation keeps the stack empty between ordinary lowered IR statements and at ordinary block boundaries.

The generator pools typed constants and resolves labels to addresses within each code unit. Parameters occupy the first local slots in declared order. Local variables and temporaries use additional slots while module variables use separate global slots. The module has ID -1 and each function keeps its semantic symbol ID. Every instruction records its source span and the original IR block label and instruction index. The verifier checks the constant and slot operands, call targets and arities, jump targets, and stack heights at control-flow joins. Branches land on charged instructions, so loops cannot skip the instruction budget.

| Family | Instruction contract |
| --- | --- |
| Constants and slots | PUSH_CONST pool_index and LOAD_LOCAL or LOAD_GLOBAL slot push a value. STORE_LOCAL or STORE_GLOBAL slot pop the value to store. POP discards a value. Loading an uninitialized slot raises a runtime error. |
| Operators | POS, NEG, and NOT pop one operand. ADD, SUB, MUL, DIV, FLOOR_DIV, MOD, EQ, NE, LT, LE, GT, and GE pop two. Each pushes one result. |
| Branches | JUMP address changes the instruction pointer. JUMP_IF_FALSE and JUMP_IF_TRUE pop a value and branch when its truthiness matches. |
| Lists | BUILD_LIST count consumes count elements and pushes a new list in source order. GET_ITEM pops index and container and pushes a value. SET_ITEM pops value, index, and container and stores the value. |
| Iteration | GET_ITER pops an iterable and pushes its iterator. ITER_NEXT slot, exhausted_address reads a local iterator. On success it pushes an element, which code generation immediately stores. On exhaustion it jumps without pushing. |
| Calls | CALL function, argc and CALL_BUILTIN name, argc consume arguments in source order and produce one result. RETURN pops and delivers a function's result. HALT ends the module. |
| Metering | CHARGE event checks the canonical execution budget and leaves the operand stack unchanged. |

The PFVM uses explicit frames. Each frame keeps its code unit, instruction pointer, local slots, and operand stack. The module frame has local slots for its temporaries and uses global slots for module bindings. A call creates a new frame and initializes its parameter slots. Returning restores the caller and pushes the result there. The module and all call frames share a run's global slots and captured output. Each run starts with fresh state.

There is one CHARGE per original IR operation reached. Bytecode steps used to load values and save temporary results have no additional logical charge. Retained events from optimization check the original operation's work and value limits at the same source span. Constant folding and the PFVM share scalar arithmetic and comparison rules. List comparison and display use explicit traversal frames and detect cycles. Printing commits only complete lines. Range values store their bounds and step and are iterated lazily.

The compiler bounds source size, token count, and syntax nesting. The VM defaults below are configurable by the Python execution caller. It checks costly operations before committing their effects. The HTTP server controls VM limits and accepts source with an optional optimization setting.

| Limit | Default | Scope |
| --- | ---: | --- |
| Instruction budget | 100,000 | Original IR operations reached, including retained charges |
| Work budget | 1,000,000 | Costly operations, including arithmetic, allocations, formatting, traversal, calls, and iterator advances |
| Call depth | 128 | Active function frames, excluding the module frame |
| Output size | 64,000 | UTF-8 bytes in captured output |
| Integer value size | 4,096 | Bits in an integer's magnitude |
| String value size | 256,000 | Unicode code points per string |
| List value size | 10,000 | Elements per list |
| List traversal depth | 128 | Active list levels during display or equality |

Module execution ends with HALT and has no return value. Function RETURN values are delivered to callers. A failed run returns the first diagnostic, output committed before that error, and the counters as of the fault.

## HTTP and frontend integration

POST /api/compile accepts a JSON object with a source string and optional optimize boolean. A valid request returns a status, completed phase names, diagnostics, and artifact fields named tokens, ast, symbols, ir, optimized_ir, and bytecode. Unproduced artifacts are null. POST /api/run accepts the same request and adds execution results. Run recompiles the submitted source before execution. Compiler and runtime diagnostics are returned in an HTTP 200 response. Invalid request bodies receive HTTP 422 or HTTP 413 for the transport size limit.

The React workbench uses a locally bundled Monaco editor and a Vite proxy for the FastAPI endpoints. Compile shows compiler artifacts. Run also shows output committed by the PFVM. Editing source, changing optimization, or submitting again invalidates older responses. A failed phase leaves earlier completed views available. Diagnostics navigate to the source and convert code-point columns to Monaco's UTF-16 columns. The HTTP adapter serializes a flat AST keyed by the same IDs as semantic references, which avoids recursive JSON encoding for large expression chains. Request schemas and transport errors are documented in [HTTP API](api.md).

## Verification plan

| Area | Acceptance checks |
| --- | --- |
| Lexer | Positions, token boundaries, blank lines, comments, exact indentation, and bad tabs or dedents |
| Parser | Precedence, comparison chains, nested suites, assignment target shape, and rejected syntax |
| Semantic analysis | Scope, arity, recursion resolution, local initialization, and top-level return errors |
| IR and code generation | Branch structure, evaluation order, label targets, calls, and stack balance |
| Optimizer | Results and errors match unoptimized execution, including pre-error output and resource exhaustion |
| PFVM and integration | Nested loops, aliasing, no-value behavior, recursion limits, invalid indexing, and the factorial example producing 6, 24, and 120 |
| Frontend and API | Separate Compile and Run paths, phase rendering, diagnostic highlighting, and runtime output with errors |
