"""Regression tests for v4.5.1 core-language fixes.

Covers both backends (Python transpiler and EXBC VM) for the defects fixed
after the v4.5 generic-types work:

  * lexer: numeric underscores, newlines inside brackets
  * parser: tuple returns/assignments, `(1,)`, chained assignment, `a = b = c`,
    typed/star/nested unpacking, `raise ... from`, star literals, unary
    precedence (`-7 // 2`), macros with `=` and zero-argument macros
  * Python backend: struct defaults/methods, trait default methods
  * VM: dict methods, `with` protocol, short-circuit `and`/`or`, chained
    calls, class attributes, dunder methods, `type().__name__`, `tuple()`,
    builtins (`any`/`all`/`map`/`filter`/`divmod`/`pow`/`iter`), `import as`,
    slice assignment, nested assignment targets, trait defaults
"""

import contextlib
import io
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from externum import Runtime
from externum.analysis import preprocess
from externum.bytecode import BytecodeCompiler
from externum.lexer import Lexer
from externum.parser import Parser
from externum.vm import VM

RT = Runtime()


def run_python(src: str) -> str:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        RT.run(src)
    return buf.getvalue().strip()


def run_vm(src: str) -> str:
    processed, _ = preprocess(src)
    ast = list(Parser(Lexer(processed).tokenize()).parse())
    module = BytecodeCompiler(ast).compile()
    vm = VM()
    buf = io.StringIO()
    vm._stdout = buf
    vm.run_module(module)
    return buf.getvalue().strip()


class BackendParityMixin:
    def assert_both(self, src: str, expected: str):
        got_py = run_python(src)
        got_vm = run_vm(src)
        self.assertEqual(got_py, expected, f"python backend: {got_py!r}")
        self.assertEqual(got_vm, expected, f"vm backend: {got_vm!r}")


class TestLexerParser(BackendParityMixin, unittest.TestCase):
    def test_numeric_underscores(self):
        self.assert_both("print(1_000, 0xF_F)", "1000 255")

    def test_multiline_parenthesized_expression(self):
        self.assert_both("x = (1 +\n     2)\nprint(x)", "3")

    def test_tuple_return_and_assignment(self):
        src = "def f():\n    return 1, 2\na, b = f()\nprint(a, b)\n"
        self.assert_both(src, "1 2")

    def test_single_element_tuple(self):
        self.assert_both("t = (1,)\nprint(len(t), t[0])", "1 1")

    def test_chained_assignment(self):
        self.assert_both("a = b = 5\nprint(a, b)", "5 5")

    def test_unary_precedence_floor_division(self):
        self.assert_both("print(-7 // 2, -2 ** 2)", "-4 -4")

    def test_typed_tuple_unpack(self):
        self.assert_both("a: Int, b: Int = 1, 2\nprint(a, b)", "1 2")

    def test_nested_and_star_unpack(self):
        src = "a, (b, c) = 1, (2, 3)\nprint(a, b, c)\n"
        self.assert_both(src, "1 2 3")
        src2 = "a, *b, c = [1, 2, 3, 4]\nprint(a, b, c)\n"
        self.assert_both(src2, "1 [2, 3] 4")

    def test_star_literals(self):
        src = "d = {'a': 1}\nxs = [1, 2]\nprint({**d, 'b': 2})\nprint((*xs, 3))\n"
        self.assert_both(src, "{'a': 1, 'b': 2}\n(1, 2, 3)")

    def test_raise_from(self):
        src = (
            "try:\n"
            "    try:\n"
            "        raise ValueError('x')\n"
            "    except ValueError as e:\n"
            "        raise RuntimeError('y') from e\n"
            "except RuntimeError:\n"
            "    print('ok')\n"
        )
        self.assert_both(src, "ok")

    def test_macro_equals_and_zero_arg(self):
        self.assert_both("macro SQ(x) = x * x\nprint(SQ(4))", "16")
        self.assert_both("macro TWO = 2\nprint(TWO, TWO())", "2 2")


class TestPythonBackend(BackendParityMixin, unittest.TestCase):
    def test_struct_defaults_and_methods(self):
        src = (
            "struct P:\n"
            "    x: Int\n"
            "    y: Int = 5\n"
            "    def get(self):\n"
            "        return self.x\n"
            "p = P(1)\n"
            "print(p.x, p.y, p.get())\n"
        )
        self.assert_both(src, "1 5 1")

    def test_trait_default_method(self):
        src = (
            "trait Show:\n"
            "    def show(self) -> Str:\n"
            "        return 'default'\n"
            "class A:\n"
            "    pass\n"
            "impl Show for A:\n"
            "    pass\n"
            "print(A().show())\n"
        )
        self.assert_both(src, "default")


class TestVmFixes(BackendParityMixin, unittest.TestCase):
    def test_dict_methods(self):
        src = "d = {'a': 1}\nprint(d.get('a'), d.get('b', 9))\n"
        self.assert_both(src, "1 9")

    def test_dict_items_loop(self):
        src = "for k, v in {'a': 1}.items():\n    print(k, v)\n"
        self.assert_both(src, "a 1")

    def test_with_protocol(self):
        src = (
            "class C:\n"
            "    def __enter__(self):\n"
            "        print('in')\n"
            "        return self\n"
            "    def __exit__(self, a, b, c):\n"
            "        print('out')\n"
            "with C() as c:\n"
            "    print('body')\n"
        )
        self.assert_both(src, "in\nbody\nout")

    def test_short_circuit(self):
        src = (
            "def f():\n"
            "    print('called')\n"
            "    return True\n"
            "print(False and f())\n"
            "print(True or f())\n"
            "print(0 or 5, 3 and 4)\n"
        )
        self.assert_both(src, "False\nTrue\n5 4")

    def test_chained_calls(self):
        src = (
            "def mk(n):\n"
            "    def f(x):\n"
            "        return x + n\n"
            "    return f\n"
            "print(mk(10)(5))\n"
            "print('  hi  '.strip().upper())\n"
            "print((lambda x: x + 1)(2))\n"
        )
        self.assert_both(src, "15\nHI\n3")

    def test_class_attributes_and_method_chains(self):
        src = (
            "class A:\n"
            "    v = 10\n"
            "    def f(self):\n"
            "        return self\n"
            "    def g(self):\n"
            "        return self.v\n"
            "print(A.v, A().f().g())\n"
        )
        self.assert_both(src, "10 10")

    def test_dunder_methods(self):
        src = (
            "class A:\n"
            "    def __str__(self):\n"
            "        return 'A!'\n"
            "    def __len__(self):\n"
            "        return 3\n"
            "    def __getitem__(self, i):\n"
            "        return i * 2\n"
            "    def __add__(self, o):\n"
            "        return 42\n"
            "    def __call__(self, x):\n"
            "        return x + 1\n"
            "a = A()\n"
            "print(a, len(a), a[3], a + a, a(1))\n"
        )
        self.assert_both(src, "A! 3 6 42 2")

    def test_type_name_and_tuple_builtin(self):
        self.assert_both("print(type(1).__name__, tuple([1, 2]))", "int (1, 2)")

    def test_extra_builtins(self):
        src = (
            "print(any([False, True]), all([True, True]))\n"
            "print(list(map(lambda x: x * 2, [1, 2, 3])))\n"
            "print(list(filter(lambda x: x > 1, [1, 2, 3])))\n"
            "print(divmod(7, 2), pow(2, 3))\n"
        )
        self.assert_both(src, "True True\n[2, 4, 6]\n[2, 3]\n(3, 1) 8")

    def test_import_as(self):
        self.assert_both("import mathx as m\nprint(m.gcd(12, 18))", "6")

    def test_slice_and_nested_assignment(self):
        src = (
            "xs = [1, 2, 3, 4]\n"
            "xs[1:3] = [9, 9, 9]\n"
            "d = {}\n"
            "d['a'] = {}\n"
            "d['a']['b'] = 1\n"
            "m = [[0, 0], [0, 0]]\n"
            "m[0][1] = 5\n"
            "print(xs, d['a']['b'], m)\n"
        )
        self.assert_both(src, "[1, 9, 9, 9, 4] 1 [[0, 5], [0, 0]]")

    def test_subscript_in_call_chain(self):
        src = "d = {'f': lambda x: x + 1}\nprint(d['f'](2))\nprint([1, 2, 3][::-1][0])\n"
        self.assert_both(src, "3\n3")

    def test_nonlocal_and_shared_closures(self):
        src = (
            "def outer():\n"
            "    mut x = 0\n"
            "    def inc():\n"
            "        nonlocal x\n"
            "        x = x + 1\n"
            "    def get():\n"
            "        return x\n"
            "    inc()\n"
            "    inc()\n"
            "    before = get()\n"
            "    x = 10\n"
            "    return before, get()\n"
            "a, b = outer()\n"
            "print(a, b)\n"
        )
        self.assert_both(src, "2 10")

    def test_nested_nonlocal(self):
        src = (
            "def outer():\n"
            "    mut x = 1\n"
            "    def mid():\n"
            "        nonlocal x\n"
            "        def inner():\n"
            "            nonlocal x\n"
            "            x = x + 10\n"
            "        inner()\n"
            "        x = x + 1\n"
            "    mid()\n"
            "    return x\n"
            "print(outer())\n"
        )
        self.assert_both(src, "12")

    def test_enum_named_payload_fields(self):
        src = (
            "enum S:\n"
            "    R(r: Int)\n"
            "    Rect(w: Int, h: Int)\n"
            "    Box(Int)\n"
            "s = S.R(3)\n"
            "t = S.Rect(4, 5)\n"
            "u = S.Rect(w=6, h=7)\n"
            "b = S.Box(8)\n"
            "print(s.r, t.w, t.h, u.w, u.h, b.box, b.data)\n"
        )
        self.assert_both(src, "3 4 5 6 7 8 8")

    def test_property_decorator(self):
        src = (
            "class A:\n"
            "    def __init__(self):\n"
            "        self._x = 1\n"
            "    @property\n"
            "    def x(self):\n"
            "        return self._x\n"
            "    @x.setter\n"
            "    def x(self, v):\n"
            "        self._x = v * 2\n"
            "a = A()\n"
            "print(a.x)\n"
            "a.x = 5\n"
            "print(a.x)\n"
        )
        self.assert_both(src, "1\n10")

    def test_with_exit_runs_on_exception(self):
        src = (
            "class C:\n"
            "    def __enter__(self):\n"
            "        return self\n"
            "    def __exit__(self, t, v, tb):\n"
            "        if t:\n"
            "            print('exit-exc')\n"
            "        else:\n"
            "            print('exit-ok')\n"
            "        return False\n"
            "try:\n"
            "    with C():\n"
            "        raise ValueError('boom')\n"
            "except ValueError:\n"
            "    print('caught')\n"
        )
        self.assert_both(src, "exit-exc\ncaught")

    def test_with_exit_suppresses_exception(self):
        src = (
            "class C:\n"
            "    def __enter__(self):\n"
            "        return self\n"
            "    def __exit__(self, t, v, tb):\n"
            "        print('exit-exc')\n"
            "        return True\n"
            "with C():\n"
            "    raise ValueError('boom')\n"
            "print('after')\n"
        )
        self.assert_both(src, "exit-exc\nafter")

    def test_with_multiple_managers_on_exception(self):
        src = (
            "class A:\n"
            "    def __enter__(self):\n"
            "        print('A in')\n"
            "        return self\n"
            "    def __exit__(self, t, v, tb):\n"
            "        if t:\n"
            "            print('A exc')\n"
            "        else:\n"
            "            print('A ok')\n"
            "class B:\n"
            "    def __enter__(self):\n"
            "        print('B in')\n"
            "        return self\n"
            "    def __exit__(self, t, v, tb):\n"
            "        if t:\n"
            "            print('B exc')\n"
            "        else:\n"
            "            print('B ok')\n"
            "try:\n"
            "    with A() as a, B() as b:\n"
            "        print('body')\n"
            "        raise ValueError('x')\n"
            "except ValueError:\n"
            "    print('caught')\n"
        )
        self.assert_both(src, "A in\nB in\nbody\nB exc\nA exc\ncaught")


if __name__ == "__main__":
    unittest.main()
