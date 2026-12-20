# Externum Architecture

## Overview

Externum is a general-purpose programming language with its own lexer, parser,
bytecode compiler, and virtual machine. It supports both a **Python transpiler**
backend (for rapid development) and a **native bytecode VM** backend.

The reference implementation is pure Python 3.10+ with zero dependencies.
The standard library (`lib/*.ext`), the TUI IDE (`lib/ide.ext`) and the tools
(`tools/*.ext`) are written in Externum.

## Compilation Pipeline

```
Source Code (.ext)
       │
       ▼
┌─────────────┐
│    Lexer     │  Tokenization (keywords, strings, numbers, operators)
│  lexer.py    │
└──────┬──────┘
       │ tokens
       ▼
┌─────────────┐
│    Parser    │  Recursive descent with precedence climbing
│  parser.py   │  → AST
└──────┬──────┘
       │ AST
       ▼
┌─────────────┐
│ Preprocessor │  Macro expansion, `comptime` lowering
│ analysis.py  │
└──────┬──────┘
       │ AST
       ▼
┌─────────────────────────────────────────┐
│              Backend Switch              │
├───────────────────┬─────────────────────┤
│                   │                     │
│  Python Backend   │  Bytecode Backend   │
│  compiler.py      │  bytecode.py        │
│  Transpile AST →  │  Compile AST →      │
│  Python source    │  EXBC bytecode      │
│       │           │       │             │
│       ▼           │       ▼             │
│  exec() Python    │  VM (vm.py)         │
│                   │  Execute bytecode   │
└───────────────────┴─────────────────────┘
```

## Module Structure

```
externum/
├── lexer.py          # Tokenizer (indentation-aware, bash, f-strings)
├── parser.py         # Recursive descent parser → AST
├── bytecode.py       # Bytecode compiler (EXBC) + .exbc artifact I/O
├── vm.py             # Stack-based bytecode VM
├── compiler.py       # Python transpiler
├── bash_backend.py   # Standalone Bash backend
├── typesys.py        # Strict static checker + ownership analysis
├── analysis.py       # Macro expansion, `comptime`, check pipeline
├── drm.py            # License keys, watermark, tamper detection
├── translate.py      # Python/Rust → Externum translator
├── diagnostics.py    # Source snippets for errors
├── runtime/          # Runtime: exec, .ext module loader, REPL, rtlib
├── __main__.py       # CLI: run, repl, compile, keygen, check, vm, ide, translate
lib/
├── compiler/         # Work-in-progress self-hosted compiler prototype
├── drm.ext, fs.ext, geometry.ext, ide.ext, jsonx.ext,
├── mathx.ext, net.ext, strings.ext, structs.ext
bin/
└── externum          # Bootstrap script
tools/                # Externum-written tooling
examples/             # hello, calc, pokedex, hardcore, titan_tour
tests/                # 492 unit tests
docs/WIKI.md          # Language specification
```

## Key Components

### Lexer (`externum/lexer.py`)
- Bracket-aware indentation, keywords, identifiers, strings and f-strings,
  numbers (int/float/hex/binary/octal), operators, comments, inline Bash.

### Parser (`externum/parser.py`)
- Recursive descent with precedence climbing.
- Expressions, statements, classes, traits, structs, enums, match/case,
  comprehensions, f-strings, try/except, with, generators, macros,
  `let`/`mut`/`const` declarations, type annotations.

### Bytecode Compiler (`externum/bytecode.py`)
- Compiles AST to EXBC bytecode (stack-based, ~80 opcodes).
- Serializes/loads `.exbc` artifacts with embedded local modules.

### Virtual Machine (`externum/vm.py`)
- Stack-based bytecode interpreter: closures, classes, inheritance,
  pattern matching, exceptions, imports, generators, concurrency, `defer`.

### Type Checker (`externum/typesys.py`)
- Runs by default on `run` / `compile` / `vm`; `--no-check` opts out.
- Mandatory declarations, static types, immutability (`mut`), move semantics,
  ownership (`alloc`/`free`), trait conformance, `unsafe` escape hatch.

### Python Transpiler (`externum/compiler.py` + `externum/runtime/`)
- Transpiles the AST to Python source and executes it in-process.
- Default backend for `externum run`; `--backend vm` selects the bytecode VM.

## Data Flow

### Compilation (Bytecode Backend)
```
Preprocess → Tokenize → Parse → Check → Compile → Execute
```

### Execution (Python Backend)
```
Preprocess → Tokenize → Parse → Check → Transpile → exec()
```

## Self-Hosting

`lib/compiler/` is the Externum-written compiler (`types.ext`, `lexer.ext`,
`parser.ext`, `compiler.ext`). It targets the current EXBC bytecode format:

- lexer with INDENT/DEDENT, strings, numbers (dec/hex/bin/oct), operators;
- parser for declarations (`let`/`mut`/`const`/`x: Type = ...`), expressions,
  calls, `def`/`return`, `if`/`elif`/`else`, `while`, `for`/`break`/`continue`,
  classes/methods, lists/tuples/dicts, indexing, attributes, `+=`;
- bytecode emitter producing `ModuleCode` / `FunctionCode` plain data.

`bin/externum` is the minimal Python bootstrap:

1. The Python stage-0 compiler compiles the Externum compiler itself and runs it
   on the VM once.
2. `_compile_module()` calls the Externum compiler's `compile_source()` and
   adapts its output to `BytecodeModule` / `BytecodeFunction`.
3. If the program uses syntax outside the current self-hosted subset (imports,
   exceptions, f-strings, comprehensions, structs/enums, bash blocks, ...), the bootstrap falls
   back to the Python reference compiler. `externum compile` reports which path
   was used (`self-hosted` or `bootstrap-fallback`).

The same fallback keeps `externum run`, `vm`, `compile`, `repl` and `ide`
working for the full language. Expanding the self-hosted subset is ongoing work.

## Testing Strategy

- **unit tests**: lexer, parser, compiler, VM, runtime, DRM, translator
- **smoke tests**: language features (arithmetic → imports)
- **VM tests**: bytecode execution and backend parity
- **CI/CD**: lint, typecheck, unit tests, VM tests, self-hosted, integration,
  security, typos, build, Docker, docs, smoke test

Run locally: `python3 -m pytest -q` (492 tests).
