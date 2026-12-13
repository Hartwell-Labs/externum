"""Regression tests for generic type annotations (v4.5.0).

Three defects shared one root cause — annotations were treated as expressions
and as a global name->type table:

1. `self.ctx: List[Int] = []` dropped the attribute target and emitted
   `List[Int] = []` (Python backend) / `Int = 0` (VM), so annotated fields
   were unusable.
2. `Dict[Str, Int]` in a parameter list was split at its inner comma
   ("parameter `Int ]` needs a type annotation").
3. The checker keyed annotations by bare name, so `mut s: Int` inside a
   function inherited the type of a module-level `s`, and the VM resolved a
   first write inside a function to the global slot.

The language stays strict: generic arguments are enforced, not ignored.
"""

import contextlib
import io
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from externum import Compiler, Lexer, Parser, Runtime
from externum.bytecode import BytecodeCompiler
from externum.typesys import ExternumTypeError
from externum.vm import VM

RT = Runtime()


def run_strict(src: str) -> dict:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        ns = RT.run(src, check=True)
    ns['_printed'] = buf.getvalue().splitlines()
    return ns


def run_vm(src: str) -> str:
    tokens = Lexer(src).tokenize()
    ast = list(Parser(tokens).parse())
    module = BytecodeCompiler(ast).compile()
    vm = VM()
    out = io.StringIO()
    vm._stdout = out
    vm.run_module(module)
    return out.getvalue().strip()


def python_of(src: str) -> str:
    tokens = Lexer(src).tokenize()
    ast = list(Parser(tokens).parse())
    return Compiler(ast).compile("all")["python"]


PROGRAM = """
class Store:
    def __init__(self):
        self.ctx: List[Int] = []
        self.tags: Dict[Str, Int] = {}

    def add(self, v: Int) -> Int:
        self.ctx.append(v)
        return len(self.ctx)

    def tag(self, k: Str, v: Int) -> Int:
        self.tags[k] = v
        return v

def total(xs: List[Int]) -> Int:
    mut acc: Int = 0
    for x in xs:
        acc += x
    return acc

def first(d: Dict[Str, Int]) -> Int:
    for k in d:
        return d[k]
    return 0

st: Any = Store()
st.add(3)
st.tag("a", 7)
print(total([1, 2, 3]), st.add(5), first(st.tags))
"""


class TestAnnotatedFields(unittest.TestCase):
    def test_attribute_target_survives_annotation(self):
        src = 'class A:\n    def __init__(self):\n        self.x: List[Int] = []\n'
        code = python_of(src)
        self.assertIn("self.x = []", code)
        self.assertNotIn("List[Int] =", code)

    def test_annotated_field_without_initializer_is_none(self):
        src = 'class A:\n    def __init__(self):\n        self.x: List[Int]\n'
        self.assertIn("self.x = None", python_of(src))

    def test_element_annotation_on_index_target(self):
        src = 'xs: List[Int] = [0, 0]\nxs[0]: Int = 5\nprint(xs[0])\n'
        ns = run_strict(src)
        self.assertIn('5', ns['_printed'])


class TestGenericParams(unittest.TestCase):
    def test_dict_parameter_keeps_inner_comma(self):
        # `Dict[Str, Int]` must stay one parameter named `d`
        src = 'def f(d: Dict[Str, Int]) -> Int:\n    return 0\nprint(f({}))\n'
        self.assertIn('0', run_strict(src)['_printed'])

    def test_typed_loop_variable_accepted(self):
        src = 'def f(xs: List[Int]) -> Int:\n    mut t: Int = 0\n    for x in xs:\n        t += x\n    return t\nprint(f([1, 2]))\n'
        self.assertIn('3', run_strict(src)['_printed'])

    def test_typed_key_loop_variable_accepted(self):
        src = (
            'def f(d: Dict[Str, Int]) -> Str:\n'
            '    mut out: Str = ""\n'
            '    for k in d:\n'
            '        out += k\n'
            '    return out\n'
            'print(f({"ab": 1}))\n'
        )
        self.assertIn('ab', run_strict(src)['_printed'])


class TestStrictnessIsKept(unittest.TestCase):
    """Generics narrow types — they must not turn the checker permissive."""

    def test_dict_value_type_enforced(self):
        src = 'def f(d: Dict[Str, Int]) -> Str:\n    v: Str = d["a"]\n    return v\n'
        with self.assertRaises(ExternumTypeError) as ctx:
            run_strict(src)
        self.assertIn('cannot assign', str(ctx.exception))

    def test_list_element_type_enforced(self):
        src = 'def f(xs: List[Int]) -> Str:\n    for x in xs:\n        y: Str = x\n        return y\n    return ""\n'
        with self.assertRaises(ExternumTypeError) as ctx:
            run_strict(src)
        self.assertIn('cannot assign', str(ctx.exception))

    def test_loop_variable_type_enforced(self):
        src = 'def f(xs: List[Int]) -> Str:\n    for x in xs:\n        y: Str = x\n    return ""\n'
        with self.assertRaises(ExternumTypeError):
            run_strict(src)

    def test_local_annotation_wins_over_global_name(self):
        # `mut s: Int` inside a function must not inherit the global `s: Any`
        src = (
            'def f() -> Int:\n'
            '    mut s: Int = 1\n'
            '    return s\n'
            's: Any = "global"\n'
            'print(f(), s)\n'
        )
        self.assertIn('1 global', run_strict(src)['_printed'])


class TestBackendParity(unittest.TestCase):
    def test_generics_program_python_and_vm_agree(self):
        expected = '6 2 7'
        py = run_strict(PROGRAM)['_printed'][0]
        self.assertEqual(py, expected)
        self.assertEqual(run_vm(PROGRAM), expected)

    def test_function_write_does_not_clobber_module_variable(self):
        src = (
            'def total(xs: List[Int]) -> Int:\n'
            '    mut s: Int = 0\n'
            '    for x in xs:\n'
            '        s += x\n'
            '    return s\n'
            's: Any = "global"\n'
            'print(total([1, 2, 3]), s)\n'
        )
        self.assertEqual(run_vm(src), '6 global')

    def test_explicit_global_still_writes_module_scope(self):
        src = (
            'counter: Int = 0\n'
            'def bump() -> Int:\n'
            '    global counter\n'
            '    counter += 1\n'
            '    return counter\n'
            'print(bump(), counter)\n'
        )
        self.assertEqual(run_vm(src), '1 1')


class TestModuleQualifiedTypes(unittest.TestCase):
    """`corpus.Vocab` must work as a type annotation (v4.5.0).

    The annotation parser only accepted IDENTIFIER/BUILTIN tokens, so a type
    imported from another module stopped at the dot and the checker reported
    "`Vocab` is not declared".
    """

    def test_dotted_type_annotation_is_recorded_whole(self):
        ast = list(Parser(Lexer("x: corpus.Vocab = make()\n").tokenize()).parse())
        types = [c for c in ast[0].children if c.type == "TYPE"]
        self.assertEqual(len(types), 1)
        self.assertEqual(types[0].value, "corpus.Vocab")

    def test_dotted_type_in_parameter(self):
        src = "def f(m: iskra.Model) -> Int:\n    return 1\n"
        ast = list(Parser(Lexer(src).tokenize()).parse())
        self.assertIn("iskra.Model", repr(ast[0].children))


class TestBitwiseExpressions(unittest.TestCase):
    """Bitwise operators were missing from the VM's expression splitter.

    `^` never split, so `c ^ self.ctx[0]` fell through to a plain name lookup
    ("undefined global `c ^ self`"), and an earlier subscript branch could
    grab `xs[0]` out of a larger expression ("unsupported operand type(s)
    for ^: 'int' and 'list'"). Both backends must agree.
    """

    def test_bitwise_operators_agree(self):
        src = "a: Int = 12\nb: Int = 10\nprint(a ^ b, a & b, a | b, a << 2, a >> 2, ~a)\n"
        expected = "6 8 14 48 3 -13"
        self.assertEqual(run_strict(src)['_printed'][0], expected)
        self.assertEqual(run_vm(src), expected)

    def test_precedence_matches_python(self):
        # `+` binds tighter than `^`: 1 + 2 -> 3, 3 ^ 3 -> 0
        src = "print(1 + 2 ^ 3)\n"
        self.assertEqual(run_vm(src), "0")
        self.assertEqual(run_strict(src)['_printed'][0], "0")

    def test_method_call_on_parenthesised_expression(self):
        src = (
            'class A:\n'
            '    def __init__(self):\n'
            '        self.ctx: List[Int] = [5]\n'
            '    def f(self, c: Int) -> Int:\n'
            '        return 512 - (c ^ self.ctx[0]).bit_count()\n'
            'a: A = A()\n'
            'print(a.f(1))\n'
        )
        # 1 ^ 5 == 4 -> one bit set -> 512 - 1 == 511
        self.assertEqual(run_vm(src), "511")
        self.assertEqual(run_strict(src)['_printed'][0], "511")

    def test_subscript_inside_larger_expression(self):
        src = "xs: List[Int] = [1, 2, 3]\nprint(xs[0] + xs[1] * xs[2])\n"
        self.assertEqual(run_vm(src), "7")
        self.assertEqual(run_strict(src)['_printed'][0], "7")

    def test_subscript_of_attribute(self):
        src = 'class A:\n    def __init__(self):\n        self.xs: List[Int] = [7, 8]\na: A = A()\nprint(a.xs[1])\n'
        self.assertEqual(run_vm(src), "8")
        self.assertEqual(run_strict(src)['_printed'][0], "8")


if __name__ == "__main__":
    unittest.main()
