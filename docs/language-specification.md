# PyForge v1.0 language specification

PyForge accepts a subset of Python. This document defines the behavior that the lexer, parser, semantic checker, optimizer, and virtual machine must implement. See [the grammar](grammar.ebnf) for the source syntax.

## Source layout and literals

- Source positions count Unicode code points. Identifiers use ASCII letters, digits, and underscores, with a letter or underscore first. Names are case sensitive.
- Use four leading spaces per block level. Tabs are forbidden even in comments and strings. The escape sequence `\t` may represent a tab in a string value. The lexer ignores blank lines and comment-only lines for indentation. A comment starts at a hash outside a string and ends at the line break.
- LF, CRLF, and CR are accepted. Each simple statement or compound header occupies one physical line. Each suite starts on a new line and contains at least one statement. An increase is exactly four spaces and a decrease must match an enclosing level.
- Integer literals are decimal and can have leading zeroes. Floats support decimal points and exponents. Float values use binary64 and must be finite. Overflow to a nonfinite result is an error. Unary signs are operators. Numeric separators, alternate bases, imaginary literals, and adjacent string literal concatenation are excluded.
- Strings use single or double quotes and the escapes shown in the grammar. Strings are immutable. Length and indexing count Unicode code points. List literals can be empty, nested, and heterogeneous.

The lexer accepts up to 256,000 source code points and 50,000 tokens, including layout and EOF tokens. An integer literal may have up to 512 significant decimal digits. Leading zeroes count toward source length only. Exceeding a limit produces a lexical diagnostic.

A float exponent requires at least one digit after its optional sign. The lexer scans the longest valid tokens, so an incomplete exponent such as `1e+` is scanned as `1`, `e`, and `+`. In a numeric expression, the parser rejects this token sequence at `e`.

## Names and functions

There are module and function scopes. An assignment to a name or use of a name as a loop target binds that name in the current scope. Index assignment mutates an existing list and creates no binding. Blocks share their enclosing scope.

Every parameter or name bound anywhere in a function is local throughout that function. Parameters are initialized at entry. A read of a local or a module-level variable must be definitely initialized. At a branch join, initialization must hold on each incoming path that reaches the join. For this analysis loops are treated as possibly running zero times, and conditions are treated as potentially true or false. A function may read a name bound at module level. PFVM checks at the time of the read whether the global slot has been initialized. A name with no declaration in an applicable scope is a semantic error.

Top-level function signatures are registered before module execution. Calls before a textual definition, direct recursion, and calls between functions are permitted. Duplicate function definitions and duplicate parameter names are errors. Function and builtin names cannot be parameters, assignment targets, or loop targets, and they cannot be used as values. Calls use a name and positional arguments with exact declared arity. Each call has fresh locals. Arguments are passed by sharing, so a list parameter refers to the same object as the corresponding argument.

### The internal no-value result

A bare return, falling off the end of a function, and a successful print call yield the same immutable internal value. Printed output and the display of this value inside a list use the spelling `None`. The spelling is reserved in source and cannot be written as a literal.

- The result can be assigned, passed as an argument, returned, and stored in a list. Using it as an expression statement discards it.
- It is false in a condition. In a logical expression it follows the ordinary short-circuit rules. For example, a no-value result on the left of `or` causes the right operand to be evaluated.
- It compares equal to another no-value result and unequal to every other value. It has no ordering.
- Arithmetic, unary numeric signs, indexing, use as an index, iteration, and passing it to len or range as a value are errors. Print accepts it and displays `None`.

~~~python
def finish():
    return

result = finish()
print(result, [result], result == finish(), result or "fallback")
~~~

The output is `None [None] True fallback`.

## Expressions and control flow

Expressions and call arguments evaluate left to right. In an indexed assignment, the right-hand side is evaluated first, then the target and its indexes are evaluated left to right. An expression statement evaluates its expression and discards the result. A return is legal only in a function.

- Numeric addition, subtraction, multiplication, true division, floor division, remainder, and unary signs accept integers, floats, and booleans. Booleans act as 0 and 1. A numeric operation uses integer arithmetic for integer and boolean operands unless it is true division. True division and arithmetic with a float produce a float. Floor division rounds toward negative infinity, and a nonzero remainder has the sign of the divisor. All division and remainder operations reject a zero divisor. Two strings or two lists can be concatenated with plus. List concatenation creates a shallow copy of the elements. Other combinations are errors.
- Equality compares numeric values across numeric types, string contents, list contents in order, ranges by their represented integer sequences, and the no-value result by the rule above. Other pairs compare unequal. Inequality negates equality. Ordering accepts two numbers or two strings. String ordering is lexicographic by code point.
- List equality handles cycles by tracking ordered pairs of lists during traversal. A pair already under comparison is treated as equal for that recursive comparison, while remaining elements are still checked. Formatting an already active list in a traversal uses `[...]`. Both operations count toward resource limits.
- False values are False, numeric zero, empty strings, empty lists, empty ranges, and the internal no-value result. The remaining values are true. Logical not returns a boolean. And returns its first false operand or the last operand. Or returns its first true operand or the last operand. Operands after the deciding value are skipped.
- Arithmetic operators at the same precedence associate left to right. A comparison chain evaluates the first operand, then each next operand only if needed. It reuses the previous right operand as the next left operand. The result is a boolean.
- If and elif test their conditions in order and run the first matching suite. Else runs when none matches. While tests its condition before each iteration. For evaluates its iterable once and iterates in order. A for target receives each yielded element and retains its latest value. If the loop has zero iterations, the target's prior state is unchanged.

## Lists and builtins

Lists are mutable and may be shared. Assigning a list to a second name does not copy it. Reads of lists, strings, and ranges use nonnegative, zero-based integer indexes. Boolean indexes, slices, and out-of-bounds accesses are errors. Indexed assignment is permitted only for a list. Iterating over a list reads each element when its turn arrives, so writes to future positions are visible. The language provides no operation that resizes an existing list.

- Print accepts any number of arguments, formats them with single spaces between arguments, and appends a newline. It evaluates arguments before writing. A formatting or output-limit failure contributes no partial line. Direct strings print their contents. Strings inside lists appear in single quotes with escapes for backslash, single quote, tab, carriage return, and newline. Booleans print as True or False. Integers use decimal notation and finite floats use Python's shortest round-trip float representation. Lists use brackets and comma-space separators. Ranges use the form `range(start, stop, step)`. The call returns the internal no-value result.
- Range accepts one, two, or three integer arguments. One argument sets stop and defaults start to zero. Two arguments set start and stop. Step defaults to one. Stop is exclusive, a negative step is valid, and a zero step or a boolean argument is an error. Ranges are immutable and lazy. They can be assigned, passed, indexed, and iterated without creating a list.
- Len accepts one list, string, or range and returns its length as an integer.

## Deliberate differences and scope exclusions

The preceding rules are authoritative. In particular, PyForge requires exact indentation and one physical line per statement or header. It uses ASCII identifiers, restricted literal forms and escapes, and finite floating-point values. It rejects negative and boolean indexes, boolean range arguments, sequence repetition, and list ordering. It uses explicit cycle handling for list equality and a fixed range display format. The internal no-value result has no source literal. Functions are registered before module execution and are callable only by name. Definite assignment rejects some programs Python would accept, and selected provably invalid type combinations can be diagnosed during compilation. PyForge applies compile-time and runtime resource limits.

The grammar excludes imports, classes, dictionaries, tuples, sets, comprehensions, generators, exceptions, decorators, nested functions, lambdas, annotations, default arguments, keyword arguments, variable argument lists, unpacking, chained and augmented assignment, attributes, slices, identity and membership comparisons, exponentiation, bitwise operators, pass, and loop else clauses. Assignment targets must start with an identifier and may have indexes. Empty suites and inline suites are excluded. A source identifier may use a soft keyword such as match, case, or type, while the corresponding Python constructs are outside the grammar.

Break and continue are reserved and rejected in v1.0. They are optional future enhancements.

The parser permits up to 40 simultaneously active expressions and indented suites. Parentheses, nested list elements, call arguments, and indexes consume a level when they start another expression. Flat operator chains are parsed iteratively.
