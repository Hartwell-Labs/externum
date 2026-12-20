"""Main entry point for the Externum v4 compiler, runtime and REPL."""

import argparse
import sys

from . import __version__
from .bytecode import BytecodeCompiler
from .compiler import Compiler
from .lexer import Lexer
from .parser import Parser
from .vm import VM


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="externum",
        description="Externum - Python + Binary + Bash Language",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  externum run program.ext [args...]   # execute a program
  externum run app.exbc [args...]      # run a precompiled .exbc artifact
  externum repl                        # interactive shell
  externum program.ext --target python # compile to Python
  externum program.ext --target bytecode -o app.exbc  # compile to a runnable artifact
  externum program.ext -o out.py       # compile to a file
        """,
    )
    p.add_argument("--version", action="version", version=f"Externum {__version__}")
    sub = p.add_subparsers(dest="command")

    run_p = sub.add_parser("run", help="Execute an .ext program")
    run_p.add_argument("file", help="Source file to run")
    run_p.add_argument("args", nargs="*", help="Arguments passed to the program")
    run_p.add_argument(
        "--backend",
        choices=["vm", "python"],
        default="python",
        help="Execution backend: python (default, transpile) or vm (native EXBC)",
    )
    run_p.add_argument("--no-check", action="store_true", help="Skip the strict static checker (strict checks are on by default)")
    run_p.add_argument("--protect", action="store_true", help="Apply the DRM stack to the program before running")
    run_p.add_argument("--app-id", default=None, help="Application id for DRM")
    run_p.add_argument("--author", default=None, help="Author name for DRM")
    run_p.add_argument("--secret", default=None, help="DRM signing secret (compile-time only)")
    run_p.add_argument("--build-id", default=None, help="Build id baked into the DRM watermark")

    sub.add_parser("repl", help="Start the interactive Externum shell")

    comp = sub.add_parser("compile", help="Compile an .ext program (default)")
    comp.add_argument("file", help="Source file to compile")
    comp.add_argument(
        "--target", choices=["python", "binary", "bash", "all", "bytecode"], default="all", help="Output target"
    )
    comp.add_argument("--output", "-o", help="Output file")
    comp.add_argument("--no-check", action="store_true", help="Skip the strict static checker (strict checks are on by default)")
    comp.add_argument(
        "--protect",
        action="store_true",
        help="Embed the full DRM stack (license, watermark, tamper check, obfuscation)",
    )
    comp.add_argument("--app-id", default=None, help="Application id for DRM")
    comp.add_argument("--author", default=None, help="Author name for DRM")
    comp.add_argument("--secret", default=None, help="DRM signing secret (compile-time only)")
    comp.add_argument("--build-id", default=None, help="Build id baked into the DRM watermark")

    key = sub.add_parser("keygen", help="Generate DRM license keys")
    key.add_argument("--app-id", required=True, help="Application id")
    key.add_argument("--author", default="", help="Author name")
    key.add_argument("--secret", required=True, help="Signing secret")
    key.add_argument("--expires", type=int, default=None, help="Unix timestamp expiry (0/absent = never)")
    key.add_argument("--count", type=int, default=1, help="How many keys")

    # v4 commands
    check_p = sub.add_parser("check", help="Run static analysis on an .ext program")
    check_p.add_argument("file", help="Source file to check")

    vm_p = sub.add_parser("vm", help="Run an .ext program via the EXBC VM (alias for run --backend vm)")
    vm_p.add_argument("file", help="Source file to run")
    vm_p.add_argument("args", nargs="*", help="Arguments passed to the program")
    vm_p.add_argument("--no-check", action="store_true", help="Skip the strict static checker (strict checks are on by default)")

    ide_p = sub.add_parser("ide", help="Launch the Externum TUI IDE")
    ide_p.add_argument("file", nargs="?", default=None, help="File to open (optional)")

    tr_p = sub.add_parser(
        "translate",
        help="Translate Python or Rust source into Externum (.ext)",
        description="Translate an existing Python or Rust file into Externum source (best-effort, warnings reported).",
    )
    tr_p.add_argument("file", help="Source file (.py or .rs)")
    tr_p.add_argument("-o", "--output", default=None, help="Output .ext file (default: stdout)")
    tr_p.add_argument(
        "--lang",
        choices=["python", "rust", "auto"],
        default="auto",
        help="Source language (default: detected from the extension)",
    )
    tr_p.add_argument(
        "--report",
        action="store_true",
        help="Print the warning/coverage report to stderr",
    )

    return p


def _read_source(path: str) -> str:
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read()
    except FileNotFoundError:
        print(f"Error: File '{path}' not found", file=sys.stderr)
        sys.exit(1)
    except OSError as exc:
        print(f"Error reading file: {exc}", file=sys.stderr)
        sys.exit(1)


# Last-read source text, so error handlers can render snippets without
# re-reading the file (and work even if the file changed mid-run).
_last_source: list[str] = [""]


def cmd_translate(args) -> None:
    """Translate Python/Rust source into Externum (.ext)."""
    import os

    from .translate import translate_python, translate_rust

    lang = args.lang
    if lang == "auto":
        ext = os.path.splitext(args.file)[1].lower()
        lang = {".py": "python", ".pyw": "python", ".rs": "rust"}.get(ext)
        if lang is None:
            print(f"Error: cannot detect language from extension '{ext}' — pass --lang python|rust", file=sys.stderr)
            sys.exit(1)

    source = _read_source(args.file)
    try:
        if lang == "python":
            result, report = translate_python(source, filename=args.file)
        else:
            result, report = translate_rust(source, filename=args.file)
    except SyntaxError as exc:
        from .diagnostics import format_syntax_error

        if lang == "python":
            print(format_syntax_error(exc, source, filename=args.file), file=sys.stderr)
        else:
            print(f"SyntaxError: {exc}", file=sys.stderr)
        sys.exit(1)

    if args.output:
        with open(args.output, "w", encoding="utf-8") as fh:
            fh.write(result)
        print(f"Output written to {args.output}")
    else:
        sys.stdout.write(result)
    if args.report:
        print(f"translation report for {args.file}:", file=sys.stderr)
        print(report.summary(), file=sys.stderr)


def cmd_run(args) -> None:
    backend = getattr(args, "backend", "vm")
    if args.file.endswith(".exbc"):
        cmd_vm(args)
        return
    if backend == "vm":
        cmd_vm(args)
        return
    _last_source[0] = _read_source(args.file)
    try:
        from .runtime import Runtime

        protect = None
        if args.protect:
            protect = {
                "app_id": args.app_id or "externum-app",
                "author": args.author or "unknown",
                "secret": args.secret or "externum-drm",
                "build_id": args.build_id,
            }
        Runtime().run_file(args.file, argv=args.args, protect=protect, check=not getattr(args, "no_check", False))
    except SyntaxError as exc:
        from .diagnostics import format_syntax_error

        print(format_syntax_error(exc, _last_source[0], filename=args.file), file=sys.stderr)
        sys.exit(1)
    except SystemExit:
        raise
    except Exception as exc:
        from .diagnostics import format_runtime_error

        line = _source_line_from_traceback(exc, args.file)
        print(format_runtime_error(exc, _last_source[0], filename=args.file, line_no=line), file=sys.stderr)
        sys.exit(1)


def _source_line_from_traceback(exc: BaseException, filename: str) -> int | None:
    """Innermost traceback frame belonging to the .ex source file.

    The python backend exec()s the transpiled code with filename=<script>,
    so tracebacks carry real Externum line numbers — we just dig them out.
    Returns None when the failure happened outside the program's code.
    """
    import traceback as _tb

    try:
        frames = _tb.extract_tb(exc.__traceback__)
    except Exception:
        return None
    import os as _os

    target = _os.path.abspath(filename)
    for frame in reversed(frames):
        if _os.path.abspath(frame.filename or "") == target and frame.lineno:
            return frame.lineno
    return None


def cmd_keygen(args) -> None:
    from . import __version__
    from .drm import make_license

    print(f"Externum {__version__} — DRM keygen (secret is never stored)")
    for _ in range(args.count):
        print(make_license(args.secret, args.app_id, args.author, args.expires))


def cmd_repl(args) -> None:
    try:
        from .runtime import Runtime

        Runtime().repl()
    except KeyboardInterrupt:
        print()
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)


def _collect_ext_sources(source: str, source_dir: str, seen: dict | None = None) -> dict[str, str]:
    """Find local `.ext` modules imported by `source` and bundle their text.

    The artifact can then run after being moved away from the source tree;
    the VM resolves embedded modules before searching the filesystem.
    """
    import os
    import re

    seen = seen if seen is not None else {}
    try:
        ast = list(Parser(Lexer(source).tokenize()).parse())
    except Exception:
        return seen

    imports: list[str] = []

    def walk(nodes):
        for node in nodes:
            if node.type == "IMPORT" and node.value:
                raw = str(node.value)
                if raw.startswith("import "):
                    imports.extend(p.strip() for p in raw[7:].split(",") if p.strip())
                elif raw.startswith("from "):
                    module = raw[5:].split(" import ", 1)[0].strip()
                    if module:
                        imports.append(module)
            for child in getattr(node, "children", []) or []:
                walk([child])

    walk(ast)
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    search_dirs = [source_dir, os.path.join(repo_root, "lib"), os.getcwd()]
    for name in imports:
        name = name.split(" as ", 1)[0].strip()
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]*", name) or name in seen:
            continue
        ext_path = name.replace(".", os.sep) + ".ext"
        for directory in search_dirs:
            candidate = os.path.join(directory, ext_path)
            if not os.path.isfile(candidate):
                continue
            with open(candidate, encoding="utf-8") as fh:
                module_source = fh.read()
            seen[name] = module_source
            _collect_ext_sources(module_source, os.path.dirname(candidate), seen)
            break
    return seen


def cmd_compile(args) -> None:
    source = _read_source(args.file)
    try:
        from .runtime import Runtime

        protect = None
        if args.protect:
            protect = {
                "app_id": args.app_id or "externum-app",
                "author": args.author or "unknown",
                "secret": args.secret or "externum-drm",
                "build_id": args.build_id,
            }
        if not getattr(args, "no_check", False):
            from .analysis import check_or_raise, preprocess

            processed, _ = preprocess(source)
            _parser = Parser(Lexer(processed).tokenize())
            _ast = list(_parser.parse())
            check_or_raise(
                _ast, _parser.annotations, _parser.signatures, _parser.traits, _parser.impls, _parser.mutable
            )
        if args.target == "bytecode":
            # Compile to a self-contained .exbc artifact: magic header +
            # serialized EXBC module. Runnable via `externum run app.exbc`
            # without lexing/parsing/compiling (and without the source).
            import os

            from .analysis import preprocess
            from .bytecode import save_module

            processed, _ = preprocess(source)
            tokens = Lexer(processed).tokenize()
            ast = list(Parser(tokens).parse())
            module = BytecodeCompiler(ast, module_name=args.file).compile()
            module.embedded_sources = _collect_ext_sources(
                source, os.path.dirname(os.path.abspath(args.file)) or os.getcwd()
            )
            out_path = args.output or os.path.splitext(args.file)[0] + ".exbc"
            save_module(module, out_path)
            print(f"Output written to {out_path}")
            return
        rt = Runtime()
        py = rt.compile_to_python(source, protect=protect)
        if args.target == "all":
            # DRM-protected Python plus the raw bash/binary targets
            tokens = Lexer(source).tokenize()
            ast = list(Parser(tokens).parse())
            compiled = Compiler(ast).compile("all")
            result = {
                "python": py,
                "bash": compiled["bash"],
                "binary": compiled["binary"],
            }
        elif args.target == "python":
            result = py
        else:
            tokens = Lexer(source).tokenize()
            ast = list(Parser(tokens).parse())
            comp = Compiler(ast)
            result = comp.compile(args.target)
            if args.target == "bash":
                result = result["bash"]
                for w in comp.warnings:
                    print(f"warning: {w}", file=sys.stderr)
            elif args.target == "binary":
                result = result["binary"]
    except SyntaxError as exc:
        print(f"Syntax Error: {exc}", file=sys.stderr)
        sys.exit(1)
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)

    if args.target == "all":
        # bash/binary sections are embedded as comments so the combined
        # artifact stays a valid, runnable Python file
        def _comment(lines: str) -> str:
            return "\n".join("# " + ln for ln in lines.splitlines())

        output = (
            "# Externum Generated Code\n"
            "# Python target:\n"
            f"{result['python']}\n\n"
            "# Bash target (commentary — not Python):\n"
            f"{_comment(result['bash'])}\n\n"
            "# Binary target (commentary — not Python):\n"
            f"{_comment(result['binary'])}\n"
        )
    else:
        output = result if isinstance(result, str) else "\n".join(result)

    if args.output:
        with open(args.output, "w", encoding="utf-8") as fh:
            fh.write(output)
        print(f"Output written to {args.output}")
    else:
        print(output)


def cmd_vm(args) -> None:
    """Run via the native EXBC virtual machine."""
    import os

    search_roots = [os.path.dirname(os.path.abspath(args.file)) or os.getcwd()]
    if args.file.endswith(".exbc"):
        # Precompiled artifact — skip lexer/parser/compiler entirely.
        from .bytecode import load_module

        module = load_module(args.file)
        vm = VM(argv=list(getattr(args, "args", []) or []), search_roots=search_roots)
        vm.run_module(module)
        return
    source = _read_source(args.file)
    _last_source[0] = source
    vm = None
    try:
        from .analysis import check_or_raise, preprocess

        processed, _ = preprocess(source)
        tokens = Lexer(processed).tokenize()
        parser = Parser(tokens)
        ast = list(parser.parse())
        if not getattr(args, "no_check", False):
            check_or_raise(
                ast, parser.annotations, parser.signatures, parser.traits, parser.impls, parser.mutable
            )
        compiler = BytecodeCompiler(ast, module_name=args.file)
        module = compiler.compile()
        vm = VM(argv=getattr(args, "args", []), search_roots=search_roots)
        result = vm.run_module(module)
    except SyntaxError as exc:
        from .diagnostics import format_syntax_error

        print(format_syntax_error(exc, source, filename=args.file), file=sys.stderr)
        sys.exit(1)
    except Exception as exc:
        from .diagnostics import format_runtime_error

        line, col = vm.error_location() if vm is not None else (0, 0)
        print(
            format_runtime_error(exc, source, filename=args.file, line_no=line or None, col_no=col),
            file=sys.stderr,
        )
        sys.exit(1)


def cmd_ide(args) -> None:
    """Launch the Externum TUI IDE — written in Externum itself."""
    import os

    # Find ide.ext in lib/
    lib_path = os.path.join(os.path.dirname(__file__), "..", "lib", "ide.ext")
    if not os.path.isfile(lib_path):
        lib_path = os.path.join(os.getcwd(), "lib", "ide.ext")
    if not os.path.isfile(lib_path):
        # Try from project root
        lib_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "lib", "ide.ext")
    if not os.path.isfile(lib_path):
        print("Error: lib/ide.ext not found", file=sys.stderr)
        sys.exit(1)

    source = _read_source(lib_path)
    try:
        from .analysis import preprocess

        processed, _ = preprocess(source)
        tokens = Lexer(processed).tokenize()
        ast = list(Parser(tokens).parse())
        compiler = BytecodeCompiler(ast, module_name="ide.ext")
        module = compiler.compile()
        argv_list = [args.file] if getattr(args, "file", None) else []
        vm = VM(argv=argv_list)
        vm.run_module(module)
    except KeyboardInterrupt:
        pass
    except SystemExit:
        pass
    except Exception as exc:
        # If the IDE exited cleanly, don't show error
        print(f"IDE error: {exc}", file=sys.stderr)
        sys.exit(1)


def cmd_check(args) -> None:
    """Run static analysis on a source file."""
    source = _read_source(args.file)
    try:
        from .analysis import check_or_raise, preprocess

        processed, _ = preprocess(source)
        tokens = Lexer(processed).tokenize()
        parser = Parser(tokens)
        ast = parser.parse()
        ast_list = list(ast)
        check_or_raise(ast_list, parser.annotations, parser.signatures, parser.traits, parser.impls, parser.mutable)
        print(f"{args.file}: all checks passed ✓")
    except Exception as exc:
        print(f"Check failed: {exc}", file=sys.stderr)
        sys.exit(1)


def main(argv=None) -> None:
    argv = list(sys.argv[1:] if argv is None else argv)

    # Backwards compatible form: `externum file.ext [--target ...]`
    if (
        argv
        and argv[0] not in ("run", "repl", "compile", "keygen", "check", "vm", "ide", "translate")
        and not argv[0].startswith("-")
    ):
        argv = ["compile"] + argv

    args = _build_parser().parse_args(argv)
    if args.command == "run":
        cmd_run(args)
    elif args.command == "repl":
        cmd_repl(args)
    elif args.command == "keygen":
        cmd_keygen(args)
    elif args.command == "vm":
        cmd_vm(args)
    elif args.command == "ide":
        cmd_ide(args)
    elif args.command == "check":
        cmd_check(args)
    elif args.command == "translate":
        cmd_translate(args)
    else:
        cmd_compile(args)


if __name__ == "__main__":
    main()
