"""Regression tests for v4.5: strict checker by default + checker gaps.

Covers:
  * checker accepts varargs, tuple unpacking, `comptime`, walrus, `let`,
    `isinstance(x, Class)` and `type`/untyped struct fields
  * `examples/titan_tour.ext` passes the strict checker
  * VM: nested subscripts (`xs[i][0]`) and chained `elif`
  * CLI: strict check is on by default, `--no-check` opts out
"""

import io
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from externum.analysis import check_or_raise, preprocess
from externum.lexer import Lexer
from externum.parser import Parser
from externum.runtime import Runtime
from externum.vm import VM


def check_src(src: str) -> list[str]:
    processed, _ = preprocess(src)
    parser = Parser(Lexer(processed).tokenize())
    ast = list(parser.parse())
    errors = []
    try:
        check_or_raise(ast, parser.annotations, parser.signatures, parser.traits, parser.impls, parser.mutable)
    except Exception as exc:  # ExternumTypeError
        errors.append(str(exc))
    return errors


def run_vm(src: str) -> str:
    out = io.StringIO()
    with redirect_stdout(out):
        VM(stdout=out).run_source(src)
    return out.getvalue()


class TestCheckerGaps(unittest.TestCase):
    def test_titan_tour_passes_check(self):
        with open(os.path.join(ROOT, "examples", "titan_tour.ext"), encoding="utf-8") as fh:
            src = fh.read()
        self.assertEqual(check_src(src), [])

    def test_varargs_and_kwargs(self):
        src = (
            "def f(name: Str, *args: Any, **kwargs: Any) -> Str:\n"
            "    return name\n"
            "print(f('a', 1, k=2))\n"
        )
        self.assertEqual(check_src(src), [])

    def test_tuple_unpacking(self):
        src = "left, right = 1, 2\nprint(left + right)\n"
        self.assertEqual(check_src(src), [])

    def test_comptime_declaration(self):
        src = "def f() -> Int:\n    comptime C = 2 + 3\n    return C\nprint(f())\n"
        self.assertEqual(check_src(src), [])

    def test_walrus_declaration(self):
        src = "def f() -> Int:\n    if (n := 7) > 5:\n        return n\n    return 0\nprint(f())\n"
        self.assertEqual(check_src(src), [])

    def test_isinstance_with_class(self):
        src = (
            "class Animal:\n"
            "    def __init__(self, name: Str) -> Void:\n"
            "        self.name = name\n"
            "def f(a: Any) -> Bool:\n"
            "    return isinstance(a, Animal)\n"
            "print(f(Animal('x')))\n"
        )
        self.assertEqual(check_src(src), [])

    def test_let_is_a_declaration(self):
        src = "def f() -> Int:\n    let x = 2\n    return x\nprint(f())\n"
        self.assertEqual(check_src(src), [])

    def test_untyped_and_type_struct_fields(self):
        src = (
            "struct Token:\n"
            "    type\n"
            "    value\n"
            "t: Token = Token('IDENT', 'x')\n"
            "print(t.type, t.value)\n"
        )
        self.assertEqual(check_src(src), [])


class TestVmFixes(unittest.TestCase):
    def test_nested_subscript(self):
        src = "let pairs = [['b', 'B']]\nlet i = 0\nprint(pairs[i][0])\n"
        self.assertEqual(run_vm(src).strip(), "b")

    def test_chained_elif(self):
        src = (
            "def classify(n):\n"
            "    if n == 1:\n"
            "        return 'one'\n"
            "    elif n == 2:\n"
            "        return 'two'\n"
            "    elif n == 3:\n"
            "        return 'three'\n"
            "    else:\n"
            "        return 'other'\n"
            "print(classify(3))\n"
            "print(classify(9))\n"
        )
        self.assertEqual(run_vm(src).splitlines(), ["three", "other"])

    def test_let_runs_on_both_backends(self):
        src = "let x = 40\nlet y = 2\nprint(x + y)\n"
        self.assertEqual(run_vm(src).strip(), "42")
        out = io.StringIO()
        with redirect_stdout(out):
            Runtime().run(src)
        self.assertEqual(out.getvalue().strip(), "42")


class TestCliStrictByDefault(unittest.TestCase):
    def _run_cli(self, *args):
        return subprocess.run(
            [sys.executable, "-m", "externum", *args],
            capture_output=True,
            text=True,
            cwd=ROOT,
        )

    def test_untyped_program_rejected_by_default(self):
        fd, path = tempfile.mkstemp(suffix=".ext")
        os.close(fd)
        try:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("x = 1\nprint(x)\n")
            r = self._run_cli("run", path)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("not declared", r.stderr + r.stdout)
            r2 = self._run_cli("run", path, "--no-check")
            self.assertEqual(r2.returncode, 0, r2.stderr)
            self.assertIn("1", r2.stdout)
            r3 = self._run_cli("run", path, "--backend", "vm", "--no-check")
            self.assertEqual(r3.returncode, 0, r3.stderr)
            r4 = self._run_cli("vm", path)
            self.assertNotEqual(r4.returncode, 0)
        finally:
            os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
            os.remove(path)


if __name__ == "__main__":
    unittest.main()


class TestSelfHostedCompiler(unittest.TestCase):
    def _load_bootstrap(self):
        import importlib.machinery
        import importlib.util

        loader = importlib.machinery.SourceFileLoader(
            "externum_bootstrap", os.path.join(ROOT, "bin", "externum")
        )
        spec = importlib.util.spec_from_loader("externum_bootstrap", loader)
        module = importlib.util.module_from_spec(spec)
        loader.exec_module(module)
        return module

    def test_selfhosted_compiles_and_runs(self):
        boot = self._load_bootstrap()
        src = (
            "x: Int = 42\n"
            "def add(a: Int, b: Int) -> Int:\n"
            "    return a + b\n"
            "print(add(x, 8))\n"
            "mut i: Int = 0\n"
            "while i < 2:\n"
            "    if i == 0:\n"
            "        print('zero')\n"
            "    else:\n"
            "        print(i)\n"
            "    i = i + 1\n"
        )
        module = boot._compile_selfhosted(src, "<test>")
        self.assertEqual(module.name, "<test>")
        self.assertEqual(len(module.functions), 1)
        self.assertEqual(module.functions[0].name, "add")
        out = io.StringIO()
        VM(stdout=out).run_module(module)
        self.assertEqual(out.getvalue().split(), ["50", "zero", "1"])

    def test_selfhosted_is_used_for_supported_code(self):
        boot = self._load_bootstrap()
        module, native = boot._compile_module("x: Int = 1\nprint(x + 2)\n", "<t>")
        self.assertTrue(native)
        out = io.StringIO()
        VM(stdout=out).run_module(module)
        self.assertEqual(out.getvalue().strip(), "3")

    def test_fallback_for_unsupported_code(self):
        boot = self._load_bootstrap()
        module, native = boot._compile_module("print([x for x in [1, 2, 3]])\n", "<t>")
        self.assertFalse(native)
        out = io.StringIO()
        VM(stdout=out).run_module(module)
        self.assertEqual(out.getvalue().strip(), "[1, 2, 3]")


class TestSelfHostedCore(unittest.TestCase):
    def _load_bootstrap(self):
        import importlib.machinery
        import importlib.util

        loader = importlib.machinery.SourceFileLoader(
            "externum_bootstrap2", os.path.join(ROOT, "bin", "externum")
        )
        spec = importlib.util.spec_from_loader("externum_bootstrap2", loader)
        module = importlib.util.module_from_spec(spec)
        loader.exec_module(module)
        return module

    def _run(self, src):
        boot = self._load_bootstrap()
        module = boot._compile_selfhosted(src, "<t>")
        out = io.StringIO()
        VM(stdout=out).run_module(module)
        return out.getvalue().split(), module

    def test_collections_and_for(self):
        src = (
            "xs: List[Int] = [1, 2]\n"
            "xs[0] = 5\n"
            "d: Any = {'a': xs[0]}\n"
            "mut s: Int = 0\n"
            "for i in [1, 2, 3, 4, 5]:\n"
            "    if i == 2:\n"
            "        continue\n"
            "    if i == 5:\n"
            "        break\n"
            "    s = s + i\n"
            "print(xs[0] + xs[1])\n"
            "print(d['a'])\n"
            "print(s)\n"
        )
        out, mod = self._run(src)
        self.assertEqual(out, ["7", "5", "8"])
        self.assertEqual(mod.functions, [])

    def test_class_methods(self):
        src = (
            "class A:\n"
            "    def __init__(self):\n"
            "        self.v = 1\n"
            "    def add(self, n: Int) -> Int:\n"
            "        return self.v + n\n"
            "a: A = A()\n"
            "print(a.add(4))\n"
        )
        out, mod = self._run(src)
        self.assertEqual(out, ["5"])
        self.assertEqual(sorted(f.name for f in mod.functions), ["__init__", "add"])

    def test_hello_example_is_native_selfhosted(self):
        boot = self._load_bootstrap()
        with open(os.path.join(ROOT, "examples", "hello.ext"), encoding="utf-8") as fh:
            src = fh.read()
        module, native = boot._compile_module(src, "<hello>")
        self.assertTrue(native)
        out = io.StringIO()
        VM(stdout=out).run_module(module)
        self.assertIn("Hello from Externum!", out.getvalue())
        self.assertIn("52", out.getvalue())

    def test_augmented_assignment_and_while(self):
        src = (
            "mut x: Int = 1\n"
            "x += 2\n"
            "x *= 3\n"
            "mut i: Int = 0\n"
            "while i < 5:\n"
            "    i += 1\n"
            "    if i == 2:\n"
            "        continue\n"
            "    if i == 4:\n"
            "        break\n"
            "    print(i)\n"
            "print(x)\n"
        )
        out, _ = self._run(src)
        self.assertEqual(out, ["1", "3", "9"])
