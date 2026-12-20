# Changelog

All notable changes to Externum will be documented in this file.

## [4.4.1] - 2026-11-15 — "Titan"

Feature-tour hardening release. `examples/titan_tour.ext` exercises the whole
language on the Python transpiler, the EXBC VM and a compiled `.exbc`
artifact; all three now print identical output. The codename stays "Titan".

### Added
- **`examples/titan_tour.ext`** — end-to-end language tour covering literals,
  operators, control flow, functions, closures, generators, OOP, traits,
  structs, enums, pattern matching, exceptions, `with`, `defer`, pointers,
  concurrency, modules, stdlib and inline/block Bash.
- **Enum constructor patterns** — `case Shape.Circle(r)` now parses, binds the
  payload and supports guards on both backends.
- **Bundled `.exbc` imports** — `compile --target bytecode` embeds locally
  resolvable `.ext` modules, so the artifact runs after being moved away from
  the source tree.
- **Native `.ext` imports on the VM** — imported modules are compiled to EXBC
  and executed in an isolated namespace on the VM, not through the Python
  transpiler; their functions keep access to module globals through closure
  upvalues.
- **VM `impl` dispatch** — `impl Trait for Class` now installs methods on the
  class instead of being a no-op.
- **VM `isinstance` for Externum classes** — inheritance chains are walked
  instead of passing `ExternumClass` to Python's `isinstance`.
- **Bash blocks on the VM** — inline `` `cmd` `` and `%%` blocks execute through
  the new `BASH_EXEC` opcode.

### Fixed
- **Enum patterns dropped their payload** — the parser kept only `Shape` from
  `Shape.Circle(r)`, producing `name 'r' is not defined` in generated Python.
- **VM local imports** — `_vm_import` now searches the script/artifact
  directory before `lib/` and the working directory, so sibling `.ext` modules
  resolve; the old error line pointed at the wrong source line.
- **Variadic parameters on the VM** — `*args` / `**kwargs` names include their
  annotation in the AST; both are now stripped and bound correctly.
- **`super()` on the VM** — `super().__init__(...)` resolved Python's own
  `ExternumSuper.__init__`; dunder lookup now goes through base classes.
- **`static` on the VM** printed the type object (`<class 'str'>`) instead of
  the declared value; the `TYPE` child is now skipped.
- **`.exbc` compilation skipped `preprocess`**, so macros such as `SQUARE(x)`
  were undefined when running the artifact.
- **Class methods leaked as module globals**, so a method named `total`
  shadowed a local `total` inside another method; methods now exist only as
  class attributes.
- **Dotted and subscripted receivers** in simple expressions (`self.counts`,
  `self.counts[k]`, `c.most_common()[0]`) were compiled as a single name.
- **Lambdas/functions created inside imported modules** used the importer's
  function table, causing an `IndexError`; each closure now carries its own
  module function table.
- 7 new regressions in `tests/test_v441_tour.py` (459 total).

## [4.5.0] - 2026-12-20

Core-language fixes across the lexer, parser, Python backend and VM, plus the
generic-type work below.

### Fixed
- **Newlines inside brackets** — a newline inside `(...)`, `[...]` or `{...}`
  is whitespace again, so multi-line expressions and calls parse.
- **Numeric underscores** — `1_000`, `0xF_F`, `0b1010_1010`, `0o1_7` lex as
  one number.
- **Unary precedence** — `-7 // 2` is `(-7) // 2` (`-4`) and `-2 ** 2` is
  `-4` on both backends.
- **Tuple expressions** — `return 1, 2`, `a = 1, 2` and `(1,)` work on both
  backends; chained assignment `a = b = 5` is supported.
- **Unpacking** — typed targets (`a: Int, b: Int = 1, 2`), nested targets
  (`a, (b, c) = ...`) and star targets (`a, *b, c = xs`) work.
- **Star literals** — `{**d, 'b': 2}`, `(*xs, 3)` and `[*xs]` parse and run.
- **`raise ... from`** — the exception cause is preserved.
- **Macros** — `macro NAME(x) = expr` and zero-argument macros expand; the
  `{ ... }` form still works.
- **Structs** — default field values and methods work on both backends.
- **Trait defaults** — default method bodies are inherited by `impl` blocks
  on both backends.
- **Python backend** — `struct` methods/defaults and trait default methods
  no longer produce broken code.
- **VM dict methods** — `d.get`, `d.items`, `d.keys`, `d.values`, `d.update`,
  `d.pop` and `d.setdefault` resolve as attributes instead of failing with a
  `KeyError`.
- **VM `with` statement** — calls `__enter__` / `__exit__` instead of a
  non-existent `close`.
- **VM short-circuit** — `and` / `or` no longer evaluate the right side when
  the left side decides the result.
- **VM chained calls** — `mk(10)(5)`, `A().f().g()`, `d['f'](2)` and
  `(lambda x: x)(1)` compile the callee as an expression.
- **VM class attributes** — `class A: v = 10` stores `A.v`.
- **VM dunder methods** — `__str__`, `__repr__`, `__len__`, `__eq__`,
  `__hash__`, `__bool__`, `__getitem__`, `__setitem__`, `__delitem__`,
  `__iter__`, `__contains__`, `__call__`, arithmetic/comparison dunders and
  `__getattr__` are dispatched to Externum methods.
- **VM builtins** — `type(x).__name__` works, `tuple([1, 2])` returns
  `(1, 2)`, and `any`, `all`, `map`, `filter`, `divmod`, `pow`, `iter` are
  available.
- **VM imports** — `import X as Y` is supported.
- **VM assignment** — slice assignment (`xs[1:3] = ...`), nested index
  assignment (`d['a']['b'] = 1`, `m[0][1] = 5`) and nested/star unpacking
  work.
- **VM closures and `nonlocal`** — closures capture the live enclosing
  scope, so later updates to outer variables are visible and `nonlocal`
  writes persist through nested closures.
- **`@property`** — getter and setter decorators work on classes on both
  backends (`a.x` calls the getter, `a.x = v` calls the setter).
- **Enum named payload fields** — `enum Shape: Rect(w: Int, h: Int)` exposes
  `s.w` / `s.h`; a single unnamed payload also exposes the lowercase variant
  name (`S.R(3).r`). Positional and keyword construction work.
- **VM `with` on exceptions** — `__exit__` runs when the body raises, gets
  `(type, value, None)`, a truthy return suppresses the exception, and
  multiple managers exit in reverse order on both normal and error paths.
- **Self-hosted compiler** — handles macros through the shared preprocess
  pass, inline backtick and `%%` bash blocks, and compiles `examples/hello.ext`
  natively (`self-hosted` instead of `bootstrap-fallback`).
- 7 new regression tests in `tests/test_v451_fixes.py` and 1 self-hosted
  test in `tests/test_v450_checker.py` (531 total).

Generic type arguments become usable end to end, and the three defects behind
them are fixed.

### Added
- **`List[T]` / `Dict[K, V]` are enforced by the checker** — `List[Int][i]`
  has type `Int`, `Dict[Str, Int]["k"]` has type `Int`, and violating the
  declared element type is a compile error (no new leniency).
- **Typed loop bindings** — `for x in xs` binds the element type of
  `List[T]`, `for k in d` the key type of `Dict[K, V]`, `for k, v in d` both,
  and `for i in range(n)` binds `Int`.
- **Annotated fields** — `self.ctx: List[Int] = []` (and `arr[i]: T = v`) are
  supported; the annotation is recorded for the checker and never emitted.
- **Module-qualified annotations** — `v: corpus.Vocab = ...` and
  `def f(m: iskra.Model)` parse as one type; the annotation parser used to
  stop at the dot and report "`Vocab` is not declared".

### Fixed
- **Annotated attribute assignment was destroyed by the parser** — the target
  was dropped and the annotation emitted as code, so `self.ctx: List[Int] = []`
  became `List[Int] = []` (Python backend) or `Int = 0` (VM). Annotated
  fields now work on both backends.
- **`Dict[Str, Int]` in a parameter list was split at its inner comma**, which
  produced bogus parameters such as `Int ]` and "needs a type annotation"
  errors. Parameter parsing is now bracket-aware.
- **A local annotation inherited a same-named global's type** — the parser's
  name→type table was global, so `mut s: Int` inside a function took the type
  of a module-level `s`. An annotation on the assignment now wins.
- **VM: a write inside a function clobbered a module-level variable** — the
  VM resolved any name that existed at module scope to the global slot, so
  `mut s: Int` in a function overwrote the module's `s`. Writes now create a
  local binding unless the function declares `global name`.
- **VM expression splitter ignored bitwise operators** — `| ^ & << >>` were
  missing from the precedence table and unary `~` was unparsed, so
  `c ^ self.ctx[0]` never split and the whole text became a name lookup
  ("undefined global `c ^ self`"). Added with Python's precedence.
- **VM: a subscript hijacked the whole expression** — the `xs[i]` branch ran
  before operator splitting, so `c ^ xs[0]` compiled its receiver as `c ^ xs`
  ("unsupported operand type(s) for ^: 'int' and 'list'"). It now only claims
  expressions where the subscript is the outermost construct, and attribute
  receivers are compiled recursively instead of as bare names.

## [4.4.0] - 2026-11-12 — "Titan"

Language and VM parity release: the bytecode VM (the default `externum run`
backend) now implements the features that previously only worked through the
Python transpiler, and a batch of long-standing defects is fixed in both.
The same program now prints byte-identical output on `--backend vm` and
`--backend python`.

### Added
- **Comprehensions on the VM** — list, set and dict comprehensions with
  filters, nested `for` clauses and tuple targets; the old
  "the bytecode VM does not support comprehensions yet" error is gone.
- **Class inheritance + `super()` on the VM** — base classes are linked at
  `MAKE_CLASS`, method lookup walks the MRO depth-first, and `super()`
  resolves through a new `ExternumSuper` proxy.
- **`with ... as` on the VM** — binds each context and closes it on exit.
- **Enums as values and constructors** — `Color.RED` is a value, `Color.RED(x)`
  constructs a payload variant; equality, hashing and `repr` are defined.
  The Python backend generates the same shape.
- **Generators on the VM** — `yield`, `yield from` and `for` over generator
  functions work; `yield from` is desugared by the parser for both backends.
- **Walrus operator `:=`** — lexer, parser and both backends.
- **Star unpacking everywhere** — `f(*args)`, `f(**kwargs)`, `[*xs]`, `(*xs,)`
  via new `CALL_EX`, `LIST_APPEND/EXTEND`, `SET_ADD`, `DICT_SET/UPDATE` and
  `LIST_TO_TUPLE` opcodes.
- **Function-level `defer`** — real `try/finally` in the Python backend and
  deferred execution on every `return`/`break`/`continue` in the VM.
- **`comptime` declarations** — accepted by the transpiler (evaluated at load).
- **`Ok`/`Err`/`Some` and type names** (`Int`, `Str`, `List`, `Dict`,
  `Optional`, `Union`, ...) in the runtime globals, plus union and generic
  annotations (`Int | None`, `def f[T](x: T)`).
- **f-string format specs and conversions** on the VM (`f"{x:.2f}"`, `{x!r}`),
  triple-quoted strings, and `print(sep=..., end=...)` keyword arguments.
- **`except ... as e` binding, exception-type filters and `finally`** on the
  VM (exceptions are now passed as objects, not strings).
- **`del obj[i]`, `del obj.attr`, `del name`** on the VM.
- 33 new regression tests in `tests/test_v440_features.py` (452 total).

### Fixed
- **Index assignment on the VM** wrote into the wrong slot (`d["k"] = 1`
  produced `{1: "k"}`); `SET_INDEX` now receives `(obj, index, value)`.
- **`d[k] += v`** on the VM (double `SWAP` left the stack in the wrong order).
- **Tuple assignment `a, b = 1, 2`** on the VM (RHS was compiled as a name).
- **`match` with alternation** (`case "a" | "b"`) on the VM.
- **`not in` / `is not`** were split into unary `not` + unknown token; both
  backends emit the correct operator now.
- **Method calls on a list literal** (`[].count(1)`) — the parser dropped the
  postfix chain after a list literal.
- **Struct fields** — the VM used synthetic `field0..fieldN` names instead of
  the declared ones; structs also accept keyword arguments and pre-fill
  missing fields with `None`.
- **`try/finally` with `return` on the VM** — the `finally` block now runs on
  early exits.
- **`print("a", end="")`** printed an extra space/newline on the VM.
- **Macros were not expanded on the VM** (`VM.run_source` skipped
  `preprocess`), so `macro SQUARE(x)` failed with `undefined global SQUARE`.
- **String escapes** (`"\n"`) stayed literal on the VM; literals are now
  decoded with `ast.literal_eval` (also covers raw/triple-quoted strings).
- **Index/call receivers** (`c.most_common()[0]`, `[].count(1)`) compiled the
  whole receiver text as a name; receivers now go through the expression
  compiler.
- **`@p = value` deref stores** had the pointer and value swapped on the VM.
- **`match` binding patterns and guards** (`case n if n > 1:`) on the VM —
  only literals were matched before. Destructuring (`case [a, b]:`) works too.
- **`sorted`/`min`/`max` `key=`** were dropped on the VM; lambdas are now
  callable from host code (`EXTERNUMClosure.__call__`).
- **Class attribute access** (`Pokemon.__init__`) returned Python's
  `ExternumClass.__init__` instead of the Externum method.
- **Type names in the VM globals** (`Int`, `Str`, `List`, ...) so
  `alloc(Int)` and annotations resolve.
- **`examples/hardcore.ext` and `examples/pokedex.ext` now produce identical
  output on both backends** (regression tests added). `examples/hello.ext`
  still differs by design: the VM does not execute inline Bash blocks.

## [4.3.1] - 2026-09-25

### Changed
- packaging: full PyPI `project_urls` (Repository, Issues, Changelog,
  Documentation, Organization) so registry pages link to the live docs site
  and the Hartwell Labs org; no code changes

## [4.3.0] - 2026-09-23

### Added
- **`externum translate`** — source-to-source translation into Externum:
  - `externum translate file.py` (py2ext): AST-based Python→Externum with type
    inference for the strict declaration syntax (`x: Int = ...`), f-strings →
    `"$"..."`, `if __name__ == "__main__"` hoisted into `main()` (auto-run),
    stdlib import warnings, `--report` for a warning/coverage summary
  - `externum translate file.rs` (rs2ext): heuristic Rust→Externum — `fn`/`let`,
    `struct`, `impl` → class, `match` arms → `case`, `println!`/`format!` →
    `print`/`$"..."`, `vec!`, type mapping (`Vec<f64>` → `List[Float]`, ...)
  - both are best-effort: anything unmapped is reported as a warning, never
    silently mangled; 28 new tests round-trip output through the real compiler

### Fixed
- **bare generator expressions in call arguments** — `sum(x for x in xs)` used
  to compile to invalid Python (`sum(x, for, x in xs)`); the parser now
  recognises the `FOR` clause in call args and emits a proper comprehension
- **classes used inside functions on the VM** — a module-level class was stored
  with `STORE_VAR`, which lands in the frame locals and is invisible to function
  bodies (`undefined global `X``); module-level classes now store via
  `STORE_GLOBAL`, matching the function path and the Python backend
- the VM raises a clear "the bytecode VM does not support comprehensions yet"
  error instead of a confusing `undefined global `(p`` for textual comprehensions

## [4.2.2] - 2026-09-22

### Changed
- Packaging: the PyPI long description now reflects the current README
  (includes the "Support the project" section with the Externum Pro Pack
  and launch-week pricing). No code changes.

## [4.2.1] - 2026-09-19

### Added
- **Functions in the bash target** (`--target bash`): `def`/`fn` compile to real bash
  functions — positional params bound with `local`, default params via
  `local p="${N:-default}"`, `return <expr>` emitted as `printf '%s\n'` + `return 0`
  and captured through command substitution `$( f args )`. **Recursion works**
  (every local is dynamic per invocation). String concatenation (`s + "!"`, including
  in `return`/`print`) renders as a single double-quoted word. Bare calls to
  value-returning functions discard the result (`> /dev/null`), matching the Python
  target's semantics. A compile-time warning fires when a function both prints and
  returns a value (the two streams share stdout in bash).
- 3 new end-to-end tests that execute the generated bash (recursion → 720, defaults +
  string concat, statement-call discards value). Suite: 379.

### Fixed
- f-string gotcha in codegen: `${i:-default}` inside an f-string was parsed as a
  format spec (`Unknown format code '!'`) — escaped braces now.

## [4.2.0] - 2026-09-19

### Added
- **`|>` pipeline operator**: `x |> f(a, b)` desugars to `f(x, a, b)`. Works in the
  Python target (transpiler desugar) and on the VM (`PIPE_CALL` now dispatches
  user functions and closures, not just callables). Left-associative, so
  `x |> f |> g` chains correctly.
- **`fn` keyword**: `fn name(args) -> T:` is an alias for `def` (lexer keyword +
  parser dispatch). Rust-flavored spelling of the same construct.
- **Real bash backend** (`externum/bash_backend.py`): `--target bash` now
  translates module-level Externum logic — integer/float-free arithmetic via
  `$(( ))`, `while`, `for`/`for range`, `if`/`elif`/`else` (including `[[ str == str ]]`),
  `break`/`continue`, `print`, and embedded `bash { ... }` blocks verbatim — into a
  standalone `set -euo pipefail` script. Unsupported statements emit warnings on
  stderr instead of silently vanishing (the old behavior produced empty scripts).
- 8 new tests (VM aug-assign at module level and inside functions, operator
  semantics for `-=`/`*=`/`%=`, parenthesized RHS, pipe in both backends,
  `fn` alias, bash backend loop + warning behavior). Suite: 376.

### Fixed
- **Issue #21** — augmented assignment at module top level stored into a local
  frame nothing ever read: loop counters never advanced and `externum vm` hung
  silently (the original benchmark hang). Store path now mirrors `_stmt_ASSIGN`
  (`STORE_GLOBAL` when not inside a function).
- **Issue #21 (related)** — the parser reports `"*="`-style operators with the
  `=` suffix, but the bytecode `op_map` was keyed on bare operators: every
  augmented op except `+=` silently degraded to addition. Also: `obj.attr += v`,
  `x[i] += v` and `*p += v` emitted no store at all — now desugared through the
  normal ASSIGN paths.
- **Issue #22** — parenthesized right-hand sides (`total + ((i*3+7) % 1000)`)
  reached the bytecode compiler as raw text and fell through to `_compile_name`
  (`undefined global (((...)))`). `_compile_simple_expr` now strips redundant
  outer parentheses before the literal/name dispatch.
- Lexer was missing `%=`, so `x %= 5` tokenized as `x % = 5` (parsed as a
  comparison against an unknown token); `%=` added to the lexer and to the
  parser's aug-assign dispatch.
- Issues #19 and #20 (empty bash/bytecode output for logic programs) are fully
  closed by the bash backend and the 4.1.0 artifact work respectively.

## [4.1.0] - 2026-09-19

### Added
- **Real bytecode artifacts**: `externum app.ext --target bytecode -o app.exbc`
  emits a self-contained `.exbc` file (magic header `EXBC` + version + payload).
  Run it with `externum run app.exbc` — the VM loads and executes it directly,
  skipping lexer/parser/compiler entirely. The source file never needs to ship.
- `module_to_bytes` / `module_from_bytes` / `save_module` / `load_module` in
  `externum.bytecode`, with magic/version/length validation.
- 2 new tests (artifact roundtrip executes identically; garbage rejection).

### Fixed
- (4.0.0) `--target bash` never worked; single-target `compile()` API now
  returns a dict — see 4.0.0 notes.

## [4.0.0] - 2026-09-19

### Fixed
- `externum file.ext --target bash` crashed with "list indices must be integers
  or slices, not str" — `Compiler.compile()` now returns a dict for single
  targets, matching what the CLI always expected. The bash target has never
  worked through the CLI before this release.
- Unknown `--target` values now raise a clear `ValueError` instead of
  returning an empty string.

### Changed
- Docs: test counts unified to the actual suite size (366), Why? section and a
  real end-to-end ASCII demo moved to the top of the README.

## [0.3.0] - 2026-09-15

### Added
- Native string interpolation: `$"Hello {name}, {a+b}!"` — lexer, parser, and both compilers (Python transpiler + bytecode VM)
- f-string-compatible escape semantics: `{{` and `}}` render as literal braces
- 8 new tests covering interpolation through both execution targets

## [0.2.0] - 2025-08-01

### Added
- Architecture documentation
- TUI IDE (terminal-based editor)
- Post-quantum crypto builtins
- Enhanced bytecode compiler
- 30+ instruction set
- Module system with imports
- Class/trait/impl system
- Pattern matching
- Generators and channels
- Macros
- Memory management (alloc/free)
- Full CI/CD pipeline

### Fixed
- Module import resolution
- Class instantiation
- Pattern matching with guards

## [0.1.0] - 2025-01-01

### Added
- Initial language design
- Lexer, parser, compiler
- VM execution engine
- Basic type system
