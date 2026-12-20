"""Parser for Externum v3 — builds an AST from the token stream.

The grammar is a Python-flavoured superset (indentation based) with native
bash integration. Statements: assignments, functions, classes, if/elif/else,
while, for-in, try/except/else/finally, with, import, raise, assert, del,
yield, global, nonlocal, return, break, continue, pass, bash blocks and
expressions. Expressions support full operator precedence, unary operators,
ternary conditionals, lambdas, literals (list/dict/set/tuple), indexing and
slicing, member access, method calls, keyword/star args and comprehensions.
"""

import re
from dataclasses import dataclass, field

from .lexer import Token


@dataclass
class ASTNode:
    type: str
    value: any = None
    children: list["ASTNode"] = field(default_factory=list)
    line: int = 0  # 1-based source line (stamped by _parse_statement)
    decorators: list[str] = field(default_factory=list)


# Operator precedence — higher binds tighter (mirrors Python).
_PRECEDENCE = {
    "||": 1,
    "OR": 1,
    "&&": 2,
    "AND": 2,
    "==": 4,
    "!=": 4,
    "<": 4,
    ">": 4,
    "<=": 4,
    ">=": 4,
    "IS": 4,
    "IN": 4,
    "EQ": 4,
    "NEQ": 4,
    "|": 5,
    "^": 6,
    "&": 7,
    "<<": 8,
    ">>": 8,
    "+": 9,
    "-": 9,
    "*": 10,
    "/": 10,
    "//": 10,
    "%": 10,
    "**": 11,
}

# Token type names produced by the lexer -> operator symbol.
_OP_TYPES = {
    "PLUS": "+",
    "MINUS": "-",
    "TIMES": "*",
    "DIVIDE": "/",
    "POWER": "**",
    "MOD": "%",
}

# Token values/types that are not valid Python operators.
_OP_TO_PY = {
    "&&": "and",
    "||": "or",
    "AND": "and",
    "OR": "or",
    "IS": "is",
    "IN": "in",
    "EQ": "==",
    "NEQ": "!=",
    "PIPE": "|>",
}

# Pipe operator has the lowest precedence
_PRECEDENCE["PIPE"] = 0

# Type names usable in annotations.
KNOWN_TYPES = {"Int", "Float", "Str", "Bool", "Void", "Any", "Ptr", "List", "Dict", "Optional"}

# Strip type annotations from parameter lists: `n: Int` -> `n`,
# `xs: List[Int]` -> `xs` (tolerates spaces around the brackets).
_PARAM_ANNOTATION = re.compile(
    r":\s*[A-Za-z_][A-Za-z0-9_]*\s*(?:\[\s*[^\]]*\s*\])?"
    r"(?:\s*\|\s*[A-Za-z_][A-Za-z0-9_]*\s*(?:\[\s*[^\]]*\s*\])?)*"
)

# Unary prefix binds tighter than `* / // %` but looser than `**`:
# `-7 // 2` is `(-7) // 2` and `-2 ** 2` is `-(2 ** 2)` (Python).
_UNARY_BIND = 11


class Parser:
    def __init__(self, tokens: list[Token]):
        self.tokens = tokens
        self.pos = 0
        self.ast: list[ASTNode] = []
        self._comp_depth = 0  # inside a comprehension -> no ternary

        self.annotations: dict = {}  # variable name -> type string
        self.mutable: set = set()  # variable names declared `mut` (reassignable)
        self.signatures: dict = {}  # function name -> {params: [(name, type)], ret: type}
        self.classes: dict = {}  # class name -> {methods: [(name, ret)]}
        self.traits: dict = {}  # trait name -> {methods: [(name, params, ret)]}
        self.impls: dict = {}  # (trait, class) -> methods
        self.unsafe_depth = 0

    # ------------------------------------------------------------- top level
    def parse(self) -> list[ASTNode]:
        while self.pos < len(self.tokens):
            tok = self.tokens[self.pos]
            if tok.type in ("NEWLINE", "INDENT", "DEDENT"):
                self.pos += 1
                continue
            self.ast.append(self._parse_statement())
        return self.ast

    # -------------------------------------------------------------- statements
    def _parse_statement(self) -> ASTNode:
        start_tok = self.tokens[self.pos]
        node = self._parse_statement_inner()
        if node is not None and not getattr(node, "line", 0):
            node.line = start_tok.pos[0] if start_tok.pos else 0
        return node

    def _parse_decorators(self) -> list[str]:
        """Parse one or more `@decorator` lines; leaves pos at the def line."""
        decorators = []
        while self.pos < len(self.tokens) and self.tokens[self.pos].type == "@":
            self.pos += 1
            parts = []
            while self.pos < len(self.tokens) and self.tokens[self.pos].type != "NEWLINE":
                parts.append(str(self.tokens[self.pos].value))
                self.pos += 1
            decorators.append("".join(parts).strip() or "identity")
            while self.pos < len(self.tokens) and self.tokens[self.pos].type == "NEWLINE":
                self.pos += 1
        return decorators

    def _looks_like_decorator(self) -> bool:
        """`@name` alone on a line before def/fn/class — not `@p = 42`."""
        if self.pos >= len(self.tokens) or self.tokens[self.pos].type != "@":
            return False
        j = self.pos + 1
        while j < len(self.tokens) and self.tokens[j].type != "NEWLINE":
            if self.tokens[j].type == "ASSIGN":
                return False
            j += 1
        while j < len(self.tokens) and self.tokens[j].type in ("NEWLINE", "INDENT", "DEDENT"):
            j += 1
        return j < len(self.tokens) and self.tokens[j].type in ("@", "DEF", "FN", "CLASS")

    def _parse_statement_inner(self) -> ASTNode:
        tok = self.tokens[self.pos]
        t = tok.type
        if t == "@" and self._looks_like_decorator():
            decorators = self._parse_decorators()
            node = self._parse_statement_inner()
            if node is not None:
                node.decorators = decorators + list(getattr(node, "decorators", []) or [])
            return node
        if t == "STRUCT":
            return self._parse_struct_def()
        if t == "ENUM":
            return self._parse_enum_def()
        if t == "MOD":
            # Distinguish 'mod name:' (module def) from 'mod: Any = ...' (annotated var)
            if self.pos + 1 < len(self.tokens) and self.tokens[self.pos + 1].type == "COLON":
                pass  # fall through to expression/assignment handling
            else:
                return self._parse_mod_def()
        if t == "CONST":
            return self._parse_const_def()
        if t == "STATIC":
            return self._parse_static_def()
        if t == "LOOP":
            return self._parse_loop_stmt()
        if t == "DEFER":
            return self._parse_defer_stmt()
        if t == "TYPE":
            return self._parse_type_alias()
        if t == "BASH_BLOCK":
            self.pos += 1
            return ASTNode("BASH_BLOCK", value=tok.value)
        if t == "BASH_COMMAND":
            return self._parse_bash_command()
        if t in ("DEF", "FN"):
            # `fn` is an alias for `def` (v4.2): fn name(params) -> T: body
            return self._parse_function_def()
        if t == "CLASS":
            return self._parse_class_def()
        if t == "MATCH":
            return self._parse_match_stmt()
        if t == "TRAIT":
            return self._parse_trait_def()
        if t == "IMPL":
            return self._parse_impl_def()
        if t == "UNSAFE":
            return self._parse_unsafe_block()
        if t == "CASE":
            return self._parse_case_branch()
        if t == "IF":
            return self._parse_if_stmt()
        if t == "FOR":
            return self._parse_for_stmt()
        if t == "WHILE":
            return self._parse_while_stmt()
        if t == "TRY":
            return self._parse_try_stmt()
        if t == "WITH":
            return self._parse_with_stmt()
        if t in ("IMPORT", "FROM"):
            return self._parse_import_stmt()
        if t == "RETURN":
            self.pos += 1
            node = ASTNode("RETURN")
            if self.pos < len(self.tokens) and self.tokens[self.pos].type != "NEWLINE":
                node.children.append(self._parse_rhs())
            return node
        if t == "YIELD":
            self.pos += 1
            if self.pos < len(self.tokens) and self.tokens[self.pos].type == "FROM":
                self.pos += 1
                # `yield from xs` → `for __yf in xs: yield __yf` (both backends)
                iterable = self._parse_expression()
                return ASTNode(
                    "FOR",
                    value="__yield_from",
                    children=[
                        ASTNode("ITERABLE", children=[iterable]),
                        ASTNode("YIELD", children=[ASTNode("IDENTIFIER", value="__yield_from")]),
                    ],
                )
            node = ASTNode("YIELD")
            if self.pos < len(self.tokens) and self.tokens[self.pos].type != "NEWLINE":
                node.children.append(self._parse_rhs())
            return node
        if t == "RAISE":
            self.pos += 1
            node = ASTNode("RAISE")
            if self.pos < len(self.tokens) and self.tokens[self.pos].type != "NEWLINE":
                node.children.append(self._parse_expression())
                if self.pos < len(self.tokens) and self.tokens[self.pos].type == "FROM":
                    self.pos += 1
                    node.children.append(self._parse_expression())
            return node
        if t == "ASSERT":
            self.pos += 1
            node = ASTNode("ASSERT", children=[self._parse_expression()])
            if self.pos < len(self.tokens) and self.tokens[self.pos].type == "COMMA":
                self.pos += 1
                node.children.append(self._parse_expression())
            return node
        if t == "DEL":
            self.pos += 1
            return ASTNode("DEL", children=[self._parse_expression()])
        if t in ("GLOBAL", "NONLOCAL"):
            self.pos += 1
            names = []
            while self.pos < len(self.tokens) and self.tokens[self.pos].type != "NEWLINE":
                if self.tokens[self.pos].type == "COMMA":
                    names.append(", ")
                else:
                    names.append(self.tokens[self.pos].value)
                self.pos += 1
            return ASTNode(t, value="".join(names))
        if t in ("BREAK", "CONTINUE", "PASS"):
            self.pos += 1
            return ASTNode(t, value=tok.value)
        return self._parse_assignment_or_expr()

    def _parse_assignment_or_expr(self) -> ASTNode:
        # `let name[: Type] = expr` — inferred, reassignable binding (used by
        # the self-hosted compiler and the TUI IDE).
        if (
            self.pos < len(self.tokens)
            and self.tokens[self.pos].type == "LET"
            and self.pos + 1 < len(self.tokens)
            and self.tokens[self.pos + 1].type in ("IDENTIFIER", "BUILTIN")
        ):
            self.pos += 1  # LET
            name = self.tokens[self.pos].value
            self.pos += 1
            ann = None
            if self.pos < len(self.tokens) and self.tokens[self.pos].type == "COLON":
                self.pos += 1
                ann = self._parse_type_annotation()
            # `let` is a declaration: untyped bindings are `Any` (inferred or
            # dynamic), so the strict checker accepts them as declared.
            self.annotations.setdefault(name, ann or "Any")
            self.mutable.add(name)
            if self.pos < len(self.tokens) and self.tokens[self.pos].type == "ASSIGN":
                self.pos += 1
                val = self._parse_expression()
                kids = [ASTNode("IDENTIFIER", value=name), val]
                if ann:
                    kids.append(ASTNode("TYPE", value=ann))
                return ASTNode("ASSIGN", children=kids)
            return ASTNode("DECLARE", value=name, children=[ASTNode("TYPE", value=ann or "Any")])

        if (
            self.pos < len(self.tokens)
            and self.tokens[self.pos].type == "MUT"
            and self.pos + 1 < len(self.tokens)
            and self.tokens[self.pos + 1].type in ("IDENTIFIER", "BUILTIN")
        ):
            self.pos += 1  # MUT
            name = self.tokens[self.pos].value
            self.pos += 1
            if self.pos < len(self.tokens) and self.tokens[self.pos].type == "COLON":
                self.pos += 1
                ann = self._parse_type_annotation()
                self.mutable.add(name)
                if ann:
                    self.annotations[name] = ann
                if self.pos < len(self.tokens) and self.tokens[self.pos].type == "ASSIGN":
                    self.pos += 1
                    val = self._parse_expression()
                    # the declared type rides along with the assignment: a local
                    # `mut s: Int` must not inherit a same-named global's type
                    kids = [ASTNode("IDENTIFIER", value=name), val]
                    if ann:
                        kids.append(ASTNode("TYPE", value=ann))
                    return ASTNode("ASSIGN", children=kids)
                return ASTNode("DECLARE", value=name, children=[ASTNode("TYPE", value=ann or "Any")])
            elif self.pos < len(self.tokens) and self.tokens[self.pos].type == "ASSIGN":
                # untyped declaration with initializer:  mut x = <expr>
                # (issue #23: this branch was missing, so the name was never
                # bound and every backend failed with an undefined-variable
                # error on first use)
                self.pos += 1
                val = self._parse_expression()
                self.mutable.add(name)
                return ASTNode("ASSIGN", children=[ASTNode("IDENTIFIER", value=name), val])
            else:
                # bare untyped declaration:  mut x
                self.mutable.add(name)
                return ASTNode("DECLARE", value=name, children=[ASTNode("TYPE", value="Any")])
        expr = self._parse_expression()
        if self.pos < len(self.tokens):
            # Typed tuple unpack: `a: Int, b: Int = 1, 2`
            if expr.type == "IDENTIFIER" and self.tokens[self.pos].type == "COLON":
                save = self.pos
                self.pos += 1
                self._parse_type_annotation()
                if self.pos < len(self.tokens) and self.tokens[self.pos].type == "COMMA":
                    targets = [expr.value]
                    while self.pos < len(self.tokens) and self.tokens[self.pos].type == "COMMA":
                        self.pos += 1
                        self._skip_newlines()
                        if self.pos < len(self.tokens) and self.tokens[self.pos].type == "TIMES":
                            self.pos += 1
                            targets.append("*" + self._node_to_str(self._parse_expression()))
                            continue
                        t = self._parse_expression()
                        if self.pos < len(self.tokens) and self.tokens[self.pos].type == "COLON":
                            self.pos += 1
                            self._parse_type_annotation()
                        targets.append(self._node_to_str(t))
                    if self.pos < len(self.tokens) and self.tokens[self.pos].type == "ASSIGN":
                        self.pos += 1
                        val = self._parse_rhs()
                        return ASTNode("ASSIGN", value=", ".join(targets), children=[val])
                    return ASTNode("EXPRESSION", value="(" + ", ".join(targets) + ")")
                self.pos = save
            if expr.type == "IDENTIFIER" and self.tokens[self.pos].type == "COLON":
                self.pos += 1
                ann = self._parse_type_annotation()
                if ann:
                    self.annotations[expr.value] = ann
                if self.pos < len(self.tokens) and self.tokens[self.pos].type == "ASSIGN":
                    self.pos += 1
                    val = self._parse_rhs()
                    kids = [expr, val]
                    if ann:
                        kids.append(ASTNode("TYPE", value=ann))
                    return ASTNode("ASSIGN", children=kids)
                return ASTNode("DECLARE", value=expr.value, children=[ASTNode("TYPE", value=ann or "Any")])
            if expr.type in ("DOT", "INDEX") and self.tokens[self.pos].type == "COLON":
                # Annotated field / element declaration: `self.ctx: List[Int] = []`,
                # `board[i]: Int = 0`. The annotation is a type, not a subscript:
                # the target has to survive into the AST with its declared type.
                self.pos += 1
                ann = self._parse_type_annotation()
                target_name = self._node_to_str(expr)
                if ann:
                    self.annotations[target_name] = ann
                if self.pos < len(self.tokens) and self.tokens[self.pos].type == "ASSIGN":
                    self.pos += 1
                    val = self._parse_rhs()
                    kids = [expr, val]
                    if ann:
                        kids.append(ASTNode("TYPE", value=ann))
                    return ASTNode("ASSIGN", children=kids)
                # declared without an initializer — same as assigning None
                return ASTNode("ASSIGN", children=[expr, ASTNode("EXPRESSION", value="None")])
            nxt = self.tokens[self.pos]
            # tuple unpacking target:  a, b = 1, 2  /  a, *b = xs
            if nxt.type == "COMMA" and expr.type in ("IDENTIFIER", "INDEX", "DOT"):
                targets = [self._node_to_str(expr)]
                while self.pos < len(self.tokens) and self.tokens[self.pos].type == "COMMA":
                    self.pos += 1
                    self._skip_newlines()
                    if self.pos < len(self.tokens) and self.tokens[self.pos].type == "TIMES":
                        self.pos += 1
                        targets.append("*" + self._node_to_str(self._parse_expression()))
                        continue
                    t = self._parse_expression()
                    if self.pos < len(self.tokens) and self.tokens[self.pos].type == "COLON":
                        self.pos += 1
                        self._parse_type_annotation()
                    targets.append(self._node_to_str(t))
                if self.pos < len(self.tokens) and self.tokens[self.pos].type == "ASSIGN":
                    self.pos += 1
                    val = self._parse_rhs()
                    tgt = ", ".join(targets)
                    return ASTNode("ASSIGN", value=tgt, children=[val])
                return ASTNode("EXPRESSION", value="(" + ", ".join(targets) + ")")
            if nxt.type == "ASSIGN" and expr.type in ("IDENTIFIER", "INDEX", "DOT", "DEREF"):
                self.pos += 1
                return self._parse_assignment_value(expr)
            if nxt.type in ("+=", "-=", "*=", "/=", "%=", "//=", "**=", "&=", "|=", "^=", "<<=", ">>="):
                op = nxt.value
                self.pos += 1
                val = self._parse_expression()
                return ASTNode("AUG_ASSIGN", children=[expr, val, ASTNode("OP", value=op)])
        return expr

    def _parse_rhs(self) -> ASTNode:
        """Parse an assignment/return RHS, including tuple form `1, 2`."""
        return self._extend_tuple(self._parse_expression())

    def _extend_tuple(self, first: ASTNode) -> ASTNode:
        if self.pos >= len(self.tokens) or self.tokens[self.pos].type != "COMMA":
            return first
        items = [self._node_to_str(first)]
        while self.pos < len(self.tokens) and self.tokens[self.pos].type == "COMMA":
            self.pos += 1
            self._skip_newlines()
            if self.pos >= len(self.tokens) or self.tokens[self.pos].type in (
                "NEWLINE",
                "RPAREN",
                "RBRACKET",
                "RBRACE",
                "COLON",
            ):
                break
            items.append(self._node_to_str(self._parse_expression()))
            self._skip_newlines()
        return ASTNode("TUPLE", value="(" + ", ".join(items) + ")")

    def _parse_assignment_value(self, target: ASTNode) -> ASTNode:
        """Parse the right side of `target = ...`, including `a = b = 5`."""
        first = self._parse_expression()
        targets = [target]
        current = first
        while (
            self.pos < len(self.tokens)
            and self.tokens[self.pos].type == "ASSIGN"
            and current.type in ("IDENTIFIER", "DOT", "INDEX")
        ):
            targets.append(current)
            self.pos += 1
            current = self._parse_expression()
        val = self._extend_tuple(current)
        if len(targets) == 1:
            return ASTNode("ASSIGN", children=[target, val])
        return ASTNode("MULTI", children=[ASTNode("ASSIGN", children=[t, val]) for t in targets])

    # --------------------------------------------------------- compound stmts
    def _parse_function_def(self) -> ASTNode:
        self.pos += 1  # DEF
        name = self.tokens[self.pos].value
        self.pos += 1
        # Generic parameters: `def map[T](xs: List[T]) -> List[T]` — the VM
        # and transpiler are dynamically typed, so [T] only documents intent.
        if self.pos < len(self.tokens) and self.tokens[self.pos].type == "LBRACKET":
            depth = 0
            while self.pos < len(self.tokens):
                if self.tokens[self.pos].type == "LBRACKET":
                    depth += 1
                elif self.tokens[self.pos].type == "RBRACKET":
                    depth -= 1
                    if depth == 0:
                        self.pos += 1
                        break
                self.pos += 1
        params = ""
        param_types = []
        if self.pos < len(self.tokens) and self.tokens[self.pos].type == "LPAREN":
            params, param_types = self._parse_params()
        ret = self._capture_return_type()
        self._skip_to_colon()
        body = self._parse_block()
        if self.unsafe_depth == 0:
            self.signatures[name] = {"params": param_types, "ret": ret}
        # Attach the (name, type) pairs to the PARAMS node itself. Method
        # signatures are keyed by bare method name, so when two classes
        # define `__init__` the later one overwrites the earlier — attaching
        # the types here keeps every function's own parameter annotations.
        ptype_children = []
        for pname, ptype in param_types:
            ptype_children.append(ASTNode("PTYPE", value=pname, children=[ASTNode("PT", value=ptype or "")]))
        return ASTNode(
            "FUNCTION", value=name, children=[ASTNode("PARAMS", value=params, children=ptype_children)] + body
        )

    def _parse_class_def(self) -> ASTNode:
        self.pos += 1  # CLASS
        name = self.tokens[self.pos].value
        self.pos += 1
        bases = ""
        if self.pos < len(self.tokens) and self.tokens[self.pos].type == "LPAREN":
            bases, _ = self._parse_params()
        self._skip_to_colon()
        body = self._parse_block()
        methods = []
        for child in body:
            if child.type == "FUNCTION" and self.unsafe_depth == 0:
                sig = self.signatures.get(child.value, {})
                methods.append((child.value, sig.get("ret")))
        self.classes[name] = {"methods": methods}
        return ASTNode("CLASS", value=name, children=[ASTNode("PARAMS", value=bases)] + body)

    # strict statements
    def _parse_match_stmt(self) -> ASTNode:
        """match EXPR:  case PATTERN [if GUARD]: BODY ..."""
        self.pos += 1  # MATCH
        subject = self._parse_expression()
        self._skip_to_colon()
        body = self._parse_block()
        return ASTNode("MATCH", children=[subject] + body)

    def _parse_case_branch(self) -> ASTNode:
        self.pos += 1  # CASE
        pattern = self._parse_case_pattern()
        guard = None
        if self.pos < len(self.tokens) and self.tokens[self.pos].type == "IF":
            self.pos += 1
            guard = self._parse_expression()
        self._skip_to_colon()
        body = self._parse_block()
        children = [ASTNode("PATTERN", value=pattern)]
        if guard is not None:
            children.append(ASTNode("GUARD", children=[guard]))
        children += body
        return ASTNode("CASE", children=children)

    def _parse_case_pattern(self) -> str:
        """Parse a case pattern: literal, ident (bind), `_` wildcard,
        list destructure `[a, b]`, tuple `(a, b)`, or an enum constructor
        such as `Shape.Circle(r)` / `Some(value)`."""
        tok = self.tokens[self.pos]
        if tok.type == "LBRACKET":
            self.pos += 1
            items = []
            while self.pos < len(self.tokens) and self.tokens[self.pos].type != "RBRACKET":
                if self.tokens[self.pos].type == "COMMA":
                    self.pos += 1
                    continue
                items.append(self._parse_case_pattern())
            self._expect("RBRACKET")
            return "[" + ", ".join(items) + "]"
        if tok.type == "LPAREN":
            self.pos += 1
            items = []
            while self.pos < len(self.tokens) and self.tokens[self.pos].type != "RPAREN":
                if self.tokens[self.pos].type == "COMMA":
                    self.pos += 1
                    continue
                items.append(self._parse_case_pattern())
            self._expect("RPAREN")
            return "(" + ", ".join(items) + ")"
        if tok.type in ("NUMBER", "BINARY_NUMBER"):
            self.pos += 1
            return str(tok.value)
        if tok.type == "STRING":
            self.pos += 1
            return tok.value
        if tok.type in ("TRUE", "FALSE", "NONE"):
            self.pos += 1
            return {"TRUE": "True", "FALSE": "False", "NONE": "None"}[tok.type]
        if tok.type == "MINUS":
            self.pos += 1
            val = self.tokens[self.pos]
            self.pos += 1
            return f"-{val.value}"
        if tok.type in ("IDENTIFIER", "BUILTIN"):
            self.pos += 1
            name = tok.value  # bind name or `_` wildcard
            # Qualified enum pattern: `Shape.Circle(r)`, `Color.RED`.
            while self.pos < len(self.tokens) and self.tokens[self.pos].type == "DOT":
                self.pos += 1
                if self.pos >= len(self.tokens) or self.tokens[self.pos].type not in ("IDENTIFIER", "BUILTIN"):
                    return name
                name += "." + self.tokens[self.pos].value
                self.pos += 1
            # Constructor payload: `Some(x)` or `Shape.Circle(r)`.
            if self.pos < len(self.tokens) and self.tokens[self.pos].type == "LPAREN":
                self.pos += 1
                items = []
                while self.pos < len(self.tokens) and self.tokens[self.pos].type != "RPAREN":
                    if self.tokens[self.pos].type == "COMMA":
                        self.pos += 1
                        continue
                    items.append(self._parse_case_pattern())
                self._expect("RPAREN")
                return name + "(" + ", ".join(items) + ")"
            return name
        self.pos += 1
        return tok.value

    def _parse_trait_def(self) -> ASTNode:
        """trait NAME:  def m(a: Int) -> Int: ...stub..."""
        self.pos += 1  # TRAIT
        name = self.tokens[self.pos].value
        self.pos += 1
        self._skip_to_colon()
        body = self._parse_block()
        methods = []
        for child in body:
            if child.type == "FUNCTION":
                sig = self.signatures.pop(child.value, {"params": [], "ret": None})
                methods.append((child.value, sig.get("params", []), sig.get("ret")))
        self.traits[name] = {"methods": methods}
        return ASTNode("TRAIT", value=name, children=body)

    def _parse_impl_def(self) -> ASTNode:
        """impl TRAIT for CLASS:  def m(...): ..."""
        self.pos += 1  # IMPL
        trait = self.tokens[self.pos].value
        self.pos += 1
        if self.tokens[self.pos].type == "FOR":
            self.pos += 1
        cls = self.tokens[self.pos].value
        self.pos += 1
        self._skip_to_colon()
        body = self._parse_block()
        methods = []
        for child in body:
            if child.type == "FUNCTION":
                sig = self.signatures.get(child.value, {"params": [], "ret": None})
                methods.append((child.value, sig.get("params", []), sig.get("ret")))
        self.impls[(trait, cls)] = methods
        return ASTNode("IMPL", value=f"{trait} for {cls}", children=body)

    def _parse_unsafe_block(self) -> ASTNode:
        """unsafe: BODY — ownership/type checks are skipped inside."""
        self.pos += 1  # UNSAFE
        self._skip_to_colon()
        self.unsafe_depth += 1
        try:
            body = self._parse_block()
        finally:
            self.unsafe_depth -= 1
        return ASTNode("UNSAFE", children=body)

    def _capture_return_type(self) -> str:
        """Capture `-> Type` annotation after a parameter list."""
        if self.pos < len(self.tokens) and self.tokens[self.pos].value == "->":
            self.pos += 1
            parts = []
            while self.pos < len(self.tokens) and self.tokens[self.pos].type not in ("COLON", "NEWLINE"):
                parts.append(str(self.tokens[self.pos].value))
                self.pos += 1
            return "".join(parts)
        return None

    def _parse_type_annotation(self) -> str:
        """Parse a type expression: `Int`, `List[Int]`, `Dict[Str, Int]`."""
        parts = []
        depth = 0
        while self.pos < len(self.tokens):
            tok = self.tokens[self.pos]
            t = tok.type
            if t == "LBRACKET":
                depth += 1
                parts.append("[")
                self.pos += 1
            elif t == "RBRACKET":
                if depth == 0:
                    break
                depth -= 1
                parts.append("]")
                self.pos += 1
            elif t == "COMMA":
                if depth == 0:
                    break
                parts.append(",")
                self.pos += 1
            elif t == "DOT":
                # module-qualified type: `corpus.Vocab`, `iskra.Model`
                parts.append(".")
                self.pos += 1
            elif t in ("IDENTIFIER", "BUILTIN"):
                parts.append(str(tok.value))
                self.pos += 1
            else:
                break
        return "".join(parts) or None

    def _parse_if_stmt(self) -> ASTNode:
        self.pos += 1  # IF
        cond = self._parse_expression()
        self._skip_to_colon()
        body = self._parse_block()
        node = ASTNode("IF", children=[cond] + body)
        last = node
        while self.pos < len(self.tokens):
            tok = self.tokens[self.pos]
            if tok.type == "ELIF":
                self.pos += 1
                c = self._parse_expression()
                self._skip_to_colon()
                b = self._parse_block()
                branch = ASTNode("ELIF", children=[c] + b)
                last.children.append(branch)
                last = branch
            elif tok.type == "ELSE":
                self.pos += 1
                self._skip_to_colon()
                b = self._parse_block()
                last.children.append(ASTNode("ELSE", children=b))
                break
            else:
                break
        return node

    def _parse_for_stmt(self) -> ASTNode:
        self.pos += 1  # FOR
        vars_ = []
        iterable = None
        while self.pos < len(self.tokens):
            tok = self.tokens[self.pos]
            if (tok.type == "IDENTIFIER" and not vars_) or (
                vars_ and tok.type == "IDENTIFIER" and self.tokens[self.pos - 1].type == "COMMA"
            ):
                vars_.append(tok.value)
                self.pos += 1
            elif tok.type == "COMMA":
                self.pos += 1
            elif tok.type == "IN":
                self.pos += 1
                iterable = self._parse_expression()
                break
            else:
                self.pos += 1
        self._skip_to_colon()
        body = self._parse_block()
        children = [ASTNode("ITERABLE", children=[iterable])] if iterable is not None else []
        children += body
        return ASTNode("FOR", value=", ".join(vars_) if vars_ else None, children=children)

    def _parse_while_stmt(self) -> ASTNode:
        self.pos += 1  # WHILE
        cond = self._parse_expression()
        self._skip_to_colon()
        body = self._parse_block()
        return ASTNode("WHILE", children=[cond] + body)

    def _parse_try_stmt(self) -> ASTNode:
        self.pos += 1  # TRY
        self._skip_to_colon()
        node = ASTNode("TRY", children=self._parse_block())
        while self.pos < len(self.tokens):
            tok = self.tokens[self.pos]
            if tok.type == "EXCEPT":
                self.pos += 1
                branch = []
                if self.tokens[self.pos].type != "COLON":
                    cond = self._parse_expression()
                    branch.append(ASTNode("COND", children=[cond]))
                    if self.pos < len(self.tokens) and self.tokens[self.pos].type == "AS":
                        self.pos += 1
                        branch.append(ASTNode("AS_VAR", value=self.tokens[self.pos].value))
                        self.pos += 1
                self._skip_to_colon()
                branch += self._parse_block()
                node.children.append(ASTNode("EXCEPT", children=branch))
            elif tok.type == "ELSE":
                self.pos += 1
                self._skip_to_colon()
                node.children.append(ASTNode("TRY_ELSE", children=self._parse_block()))
            elif tok.type == "FINALLY":
                self.pos += 1
                self._skip_to_colon()
                node.children.append(ASTNode("FINALLY", children=self._parse_block()))
                break
            else:
                break
        return node

    def _parse_with_stmt(self) -> ASTNode:
        self.pos += 1  # WITH
        items = []
        while self.pos < len(self.tokens):
            expr = self._parse_expression()
            var = None
            if self.pos < len(self.tokens) and self.tokens[self.pos].type == "AS":
                self.pos += 1
                var = self.tokens[self.pos].value
                self.pos += 1
            items.append(f"{self._node_to_str(expr)}" + (f" as {var}" if var else ""))
            if self.pos < len(self.tokens) and self.tokens[self.pos].type == "COMMA":
                self.pos += 1
                continue
            break
        self._skip_to_colon()
        body = self._parse_block()
        return ASTNode("WITH", value=", ".join(items), children=body)

    def _parse_import_stmt(self) -> ASTNode:
        toks = []
        while self.pos < len(self.tokens) and self.tokens[self.pos].type != "NEWLINE":
            toks.append(self.tokens[self.pos])
            self.pos += 1
        parts = []
        for i, t in enumerate(toks):
            if t.type == "DOT":
                if i + 1 < len(toks) and toks[i + 1].type in ("IDENTIFIER", "BUILTIN"):
                    parts.append(".")  # dotted name: os.path
                else:
                    parts.append(" . ")  # relative: from . import x
            elif t.type == "COMMA":
                parts.append(", ")
            else:
                if parts and parts[-1].endswith("."):
                    parts.append(t.value)  # no space after a dot
                else:
                    parts.append(f" {t.value}")
        raw = re.sub(r"\s+", " ", "".join(parts)).strip()
        return ASTNode("IMPORT", value=raw)

    # v4 statements
    def _parse_struct_def(self) -> ASTNode:
        """struct NAME { field: Type, ... } or struct NAME: field = val, ..."""
        self.pos += 1  # STRUCT
        name = self.tokens[self.pos].value
        self.pos += 1
        fields = []
        if self.pos < len(self.tokens) and self.tokens[self.pos].type == "LBRACE":
            self.pos += 1
            while self.pos < len(self.tokens) and self.tokens[self.pos].type != "RBRACE":
                tok = self.tokens[self.pos]
                if tok.type in ("IDENTIFIER", "BUILTIN"):
                    field_name = tok.value
                    self.pos += 1
                    field_type = "Any"
                    if self.pos < len(self.tokens) and self.tokens[self.pos].type == "COLON":
                        self.pos += 1
                        field_type = self._parse_type_annotation() or "Any"
                    fields.append(ASTNode("FIELD", value=field_name, children=[ASTNode("TYPE", value=field_type)]))
                elif tok.type == "COMMA" or tok.type == "NEWLINE":
                    self.pos += 1
                else:
                    self.pos += 1
            if self.pos < len(self.tokens) and self.tokens[self.pos].type == "RBRACE":
                self.pos += 1
        elif self.pos < len(self.tokens) and self.tokens[self.pos].type == "COLON":
            self.pos += 1
            if self.pos < len(self.tokens) and self.tokens[self.pos].type == "NEWLINE":
                self.pos += 1
            if self.pos < len(self.tokens) and self.tokens[self.pos].type == "INDENT":
                self.pos += 1
            # Read fields directly from the token stream. The body cannot go
            # through the general statement parser: untyped fields that happen
            # to be keyword tokens (`type`, `enum`, …) would be misparsed.
            while self.pos < len(self.tokens) and self.tokens[self.pos].type not in ("DEDENT", "EOF"):
                tok = self.tokens[self.pos]
                if tok.type in ("NEWLINE", "INDENT"):
                    self.pos += 1
                    continue
                if tok.type == "@":
                    decorators = self._parse_decorators()
                    if self.pos < len(self.tokens) and self.tokens[self.pos].type in ("DEF", "FN"):
                        method = self._parse_function_def()
                        method.decorators = decorators + method.decorators
                        fields.append(method)
                    continue
                if tok.type in ("DEF", "FN"):
                    # struct methods: `def get(self): return self.x`
                    fields.append(self._parse_function_def())
                    continue
                if tok.type in ("IDENTIFIER", "BUILTIN", "TYPE", "MOD", "STRUCT", "ENUM", "LET", "MUT"):
                    fname = tok.value
                    self.pos += 1
                    ftype = "Any"
                    default = None
                    if self.pos < len(self.tokens) and self.tokens[self.pos].type == "COLON":
                        self.pos += 1
                        ftype = self._parse_type_annotation() or "Any"
                    if self.pos < len(self.tokens) and self.tokens[self.pos].type == "ASSIGN":
                        self.pos += 1
                        default = self._parse_expression()
                    children = [ASTNode("TYPE", value=ftype)]
                    if default is not None:
                        children.append(default)
                    fields.append(ASTNode("FIELD", value=fname, children=children))
                else:
                    self.pos += 1
            if self.pos < len(self.tokens) and self.tokens[self.pos].type == "DEDENT":
                self.pos += 1
        return ASTNode("STRUCT", value=name, children=fields)

    def _parse_variant_fields(self) -> list:
        """Parse `(Int)`, `(r: Int)` or `(w: Int, h: Int)` after a variant name."""
        self.pos += 1  # LPAREN
        parts = []
        cur = []
        depth = 1
        bracket = 0
        while self.pos < len(self.tokens):
            tok = self.tokens[self.pos]
            if tok.type == "LPAREN":
                depth += 1
                cur.append("(")
            elif tok.type == "RPAREN":
                depth -= 1
                if depth == 0:
                    self.pos += 1
                    break
                cur.append(")")
            elif tok.type == "LBRACKET":
                bracket += 1
                cur.append("[")
            elif tok.type == "RBRACKET":
                bracket = max(0, bracket - 1)
                cur.append("]")
            elif tok.type == "COMMA" and depth == 1 and bracket == 0:
                parts.append("".join(cur).strip())
                cur = []
            elif tok.type == "NEWLINE":
                pass
            elif tok.type == "COLON":
                cur.append(":")
            else:
                cur.append(str(tok.value))
            self.pos += 1
        if "".join(cur).strip():
            parts.append("".join(cur).strip())
        fields = []
        for part in parts:
            part = part.strip()
            if not part:
                continue
            if ":" in part:
                fname, _, ftype = part.partition(":")
                fields.append(ASTNode("VARIANT_FIELD", value=fname.strip(), children=[ASTNode("TYPE", value=(ftype.strip() or "Any"))]))
            else:
                fields.append(ASTNode("VARIANT_FIELD", value="", children=[ASTNode("TYPE", value=part)]))
        return fields

    def _parse_enum_def(self) -> ASTNode:
        """enum NAME: Variant or enum NAME { Variant(T), ... }

        Variant payloads may name their fields: `Rect(w: Int, h: Int)`.
        """
        self.pos += 1  # ENUM
        name = self.tokens[self.pos].value
        self.pos += 1
        variants = []
        if self.pos < len(self.tokens) and self.tokens[self.pos].type == "LBRACE":
            # brace-style: enum Name { Variant, Variant2(T) }
            self.pos += 1
            while self.pos < len(self.tokens) and self.tokens[self.pos].type != "RBRACE":
                tok = self.tokens[self.pos]
                if tok.type in ("IDENTIFIER", "BUILTIN", "TYPE", "NONE", "TRUE", "FALSE"):
                    vname = tok.value
                    self.pos += 1
                    fields = []
                    if self.pos < len(self.tokens) and self.tokens[self.pos].type == "LPAREN":
                        fields = self._parse_variant_fields()
                    variants.append(ASTNode("VARIANT", value=vname, children=fields))
                elif tok.type == "COMMA" or tok.type == "NEWLINE":
                    self.pos += 1
                else:
                    self.pos += 1
            if self.pos < len(self.tokens) and self.tokens[self.pos].type == "RBRACE":
                self.pos += 1
        elif self.pos < len(self.tokens) and self.tokens[self.pos].type == "COLON":
            # indent-style: enum Name: Variant \n Variant2(T)
            self.pos += 1
            if self.pos < len(self.tokens) and self.tokens[self.pos].type == "NEWLINE":
                self.pos += 1
            if self.pos < len(self.tokens) and self.tokens[self.pos].type == "INDENT":
                self.pos += 1
            while self.pos < len(self.tokens) and self.tokens[self.pos].type not in ("DEDENT", "EOF"):
                tok = self.tokens[self.pos]
                if tok.type in ("NEWLINE", "INDENT", "COMMA"):
                    self.pos += 1
                    continue
                if tok.type in ("IDENTIFIER", "BUILTIN", "TYPE", "NONE", "TRUE", "FALSE"):
                    vname = tok.value
                    self.pos += 1
                    fields = []
                    if self.pos < len(self.tokens) and self.tokens[self.pos].type == "LPAREN":
                        fields = self._parse_variant_fields()
                    elif self.pos < len(self.tokens) and self.tokens[self.pos].type == "ASSIGN":
                        # `A = 1` — explicit variant value; keep the name.
                        while self.pos < len(self.tokens) and self.tokens[self.pos].type != "NEWLINE":
                            self.pos += 1
                    variants.append(ASTNode("VARIANT", value=vname, children=fields))
                    while self.pos < len(self.tokens) and self.tokens[self.pos].type not in ("NEWLINE", "DEDENT", "EOF"):
                        self.pos += 1
                else:
                    self.pos += 1
            if self.pos < len(self.tokens) and self.tokens[self.pos].type == "DEDENT":
                self.pos += 1
        return ASTNode("ENUM", value=name, children=variants)

    def _parse_mod_def(self) -> ASTNode:
        """mod NAME: body"""
        self.pos += 1  # MOD
        name = self.tokens[self.pos].value
        self.pos += 1
        self._skip_to_colon()
        body = self._parse_block()
        return ASTNode("MOD", value=name, children=body)

    def _parse_const_def(self) -> ASTNode:
        """const NAME = expr"""
        self.pos += 1  # CONST
        name = self.tokens[self.pos].value
        self.pos += 1
        if self.pos < len(self.tokens) and self.tokens[self.pos].type == "ASSIGN":
            self.pos += 1
            val = self._parse_expression()
            return ASTNode("CONST", value=name, children=[val])
        return ASTNode("CONST", value=name)

    def _parse_static_def(self) -> ASTNode:
        """static NAME: Type = expr"""
        self.pos += 1  # STATIC
        name = self.tokens[self.pos].value
        self.pos += 1
        ann = None
        if self.pos < len(self.tokens) and self.tokens[self.pos].type == "COLON":
            self.pos += 1
            ann = self._parse_type_annotation()
        val = None
        if self.pos < len(self.tokens) and self.tokens[self.pos].type == "ASSIGN":
            self.pos += 1
            val = self._parse_expression()
        children = []
        if ann:
            children.append(ASTNode("TYPE", value=ann))
        if val:
            children.append(val)
        return ASTNode("STATIC", value=name, children=children)

    def _parse_loop_stmt(self) -> ASTNode:
        """loop: body — infinite loop with optional break val."""
        self.pos += 1  # LOOP
        self._skip_to_colon()
        body = self._parse_block()
        return ASTNode("LOOP", children=body)

    def _parse_defer_stmt(self) -> ASTNode:
        """defer: body — execute at scope exit (also accepts `defer stmt`)."""
        self.pos += 1  # DEFER
        if self.pos < len(self.tokens) and self.tokens[self.pos].type not in ("COLON", "NEWLINE"):
            return ASTNode("DEFER", children=[self._parse_statement_inner()])
        self._skip_to_colon()
        body = self._parse_block()
        return ASTNode("DEFER", children=body)

    def _parse_type_alias(self) -> ASTNode:
        """type Name[T] = expr"""
        self.pos += 1  # TYPE
        name = self.tokens[self.pos].value
        self.pos += 1
        # optional generic params: [T, U]
        type_params = []
        if self.pos < len(self.tokens) and self.tokens[self.pos].type == "LBRACKET":
            self.pos += 1
            while self.pos < len(self.tokens) and self.tokens[self.pos].type != "RBRACKET":
                if self.tokens[self.pos].type in ("IDENTIFIER", "BUILTIN"):
                    type_params.append(self.tokens[self.pos].value)
                self.pos += 1
            if self.pos < len(self.tokens) and self.tokens[self.pos].type == "RBRACKET":
                self.pos += 1
        # = expr
        val = None
        if self.pos < len(self.tokens) and self.tokens[self.pos].type == "ASSIGN":
            self.pos += 1
            val = self._parse_expression()
        return ASTNode(
            "TYPE_ALIAS", value=name, children=[ASTNode("TYPE_PARAMS", value=type_params)] + ([val] if val else [])
        )

    # ---------------------------------------------------------------- blocks
    def _parse_block(self) -> list[ASTNode]:
        nodes = []
        while self.pos < len(self.tokens):
            tok = self.tokens[self.pos]
            if tok.type == "NEWLINE":
                self.pos += 1
            elif tok.type == "DEDENT":
                self.pos += 1
                break
            elif tok.type == "INDENT":
                self.pos += 1
            else:
                nodes.append(self._parse_statement())
        return nodes

    def _skip_to_colon(self) -> None:
        while self.pos < len(self.tokens):
            tok = self.tokens[self.pos]
            if tok.type == "COLON":
                self.pos += 1
                return
            if tok.type == "NEWLINE":
                self.pos += 1
                continue
            self.pos += 1  # stray tokens (e.g. `-> Int` annotations)

    # ------------------------------------------------------------- parameters
    def _parse_params(self) -> tuple[str, list]:
        """Parse a parenthesised parameter/bases list and render it cleanly.
        Returns (clean_params, [(name, type_or_None)]) — the second element
        feeds the type checker."""
        self.pos += 1  # LPAREN
        parts: list[str] = []
        cur: list[str] = []
        depth = 1
        bracket = 0  # depth inside a generic annotation: `Dict[Str, Int]`
        while self.pos < len(self.tokens):
            tok = self.tokens[self.pos]
            if tok.type == "LPAREN":
                depth += 1
                cur.append("(")
            elif tok.type == "RPAREN":
                depth -= 1
                if depth == 0:
                    self.pos += 1
                    break
                cur.append(")")
            elif tok.type == "LBRACKET":
                bracket += 1
                cur.append("[")
            elif tok.type == "RBRACKET":
                bracket = max(0, bracket - 1)
                cur.append("]")
            elif tok.type == "COMMA" and depth == 1 and bracket == 0:
                parts.append("".join(cur).strip())
                cur = []
            elif tok.type == "NEWLINE":
                pass
            elif tok.type == "COLON":
                cur.append(": ")
            elif tok.type == "ASSIGN":
                cur.append("=")
            else:
                cur.append(str(tok.value))
            self.pos += 1
        if "".join(cur).strip():
            parts.append("".join(cur).strip())

        raw = ", ".join(p for p in parts if p)
        raw = re.sub(r"\s*,\s*", ", ", raw.strip())

        # Capture `name: Type` annotations for the type checker BEFORE the
        # annotations are stripped from the emitted parameter list. Star
        # params keep their `*` marker so the checker can exempt them from
        # the mandatory-annotation rule.
        param_types = []
        for part in parts:
            part = part.strip()
            if not part:
                continue
            if part.startswith("**") or part.startswith("*"):
                # normalize `* args` / `** kwargs` spacing for the checker
                param_types.append((part.replace("** ", "**").replace("* ", "*"), None))
                continue
            if ":" in part:
                name, _, ann = part.partition(":")
                # strip a default value: `b: Int = 10` -> annotation `Int`
                ann = ann.split("=")[0].strip()
                param_types.append((name.strip(), ann))
            else:
                base = part.split("=")[0].strip()
                param_types.append((base, None))

        raw = _PARAM_ANNOTATION.sub("", raw)
        raw = re.sub(r"\s*=\s*", "=", raw)
        raw = re.sub(r"\*\*\s*", "**", raw)
        raw = re.sub(r"\*\s*", "*", raw)
        raw = raw.strip().strip(",")
        return raw, param_types

    # ------------------------------------------------------------ expressions
    def _parse_expression(self, min_prec: int = 0) -> ASTNode:
        left = self._parse_unary()
        while self.pos < len(self.tokens):
            tok = self.tokens[self.pos]
            # Compound comparison operators: `x not in y` / `x is not y`.
            if tok.type == "NOT" and self.pos + 1 < len(self.tokens) and self.tokens[self.pos + 1].type == "IN":
                prec = _PRECEDENCE.get("in", 4)
                if prec < min_prec:
                    break
                self.pos += 2
                right = self._parse_expression(prec + 1)
                left = ASTNode(
                    "BINOP",
                    value=f"{self._node_to_str(left)} not in {self._node_to_str(right)}",
                    children=[left, ASTNode("OP", value="not in"), right],
                )
                continue
            if tok.type == "IS" and self.pos + 1 < len(self.tokens) and self.tokens[self.pos + 1].type == "NOT":
                prec = _PRECEDENCE.get("is", 4)
                if prec < min_prec:
                    break
                self.pos += 2
                right = self._parse_expression(prec + 1)
                left = ASTNode(
                    "BINOP",
                    value=f"{self._node_to_str(left)} is not {self._node_to_str(right)}",
                    children=[left, ASTNode("OP", value="is not"), right],
                )
                continue
            # Walrus: `(n := expr)` — bind and yield the value.
            if tok.type == ":=":
                self.pos += 1
                right = self._parse_expression(1)
                left = ASTNode(
                    "WALRUS",
                    value=f"{self._node_to_str(left)} := {self._node_to_str(right)}",
                    children=[left, right],
                )
                continue
            op_type = _OP_TYPES.get(tok.type, tok.type)
            prec = _PRECEDENCE.get(op_type)
            if prec is None or prec < min_prec:
                break
            self.pos += 1
            right = self._parse_expression(prec + 1)
            op = _OP_TO_PY.get(op_type, op_type)
            # BINOP: value=stringified (backward compat), children=[left, op_str, right]
            left = ASTNode(
                "BINOP",
                value=f"{self._node_to_str(left)} {op} {self._node_to_str(right)}",
                children=[left, ASTNode("OP", value=op), right],
            )
        # ternary:  a if cond else b   (lowest precedence)
        if self._comp_depth == 0 and self.pos < len(self.tokens) and self.tokens[self.pos].type == "IF":
            self.pos += 1
            cond = self._parse_expression()
            else_expr = ASTNode("IDENTIFIER", value="None")
            if self.pos < len(self.tokens) and self.tokens[self.pos].type == "ELSE":
                self.pos += 1
                else_expr = self._parse_expression()
            left = ASTNode(
                "BINOP",
                value=f"{self._node_to_str(left)} if {self._node_to_str(cond)} else {self._node_to_str(else_expr)}",
                children=[left, ASTNode("OP", value="if_else"), cond, else_expr],
            )
        return left

    def _parse_unary(self) -> ASTNode:
        tok = self.tokens[self.pos]
        if tok.type == "@":
            self.pos += 1
            return ASTNode("DEREF", children=[self._parse_unary()])
        if tok.type == "NOT":
            self.pos += 1
            operand = self._parse_unary()
            return ASTNode(
                "UNARYOP", value=f"not {self._node_to_str(operand)}", children=[ASTNode("OP", value="not"), operand]
            )
        if tok.type in ("MINUS", "-") and tok.value == "-":
            self.pos += 1
            operand = self._parse_expression(_UNARY_BIND)
            return ASTNode(
                "UNARYOP", value=f"-{self._node_to_str(operand)}", children=[ASTNode("OP", value="-"), operand]
            )
        if tok.type in ("PLUS", "+") and tok.value == "+":
            self.pos += 1
            operand = self._parse_expression(_UNARY_BIND)
            return ASTNode(
                "UNARYOP", value=f"+{self._node_to_str(operand)}", children=[ASTNode("OP", value="+"), operand]
            )
        if tok.type == "~":
            self.pos += 1
            operand = self._parse_expression(_UNARY_BIND)
            return ASTNode(
                "UNARYOP", value=f"~{self._node_to_str(operand)}", children=[ASTNode("OP", value="~"), operand]
            )
        return self._parse_primary()

    def _parse_primary(self) -> ASTNode:
        tok = self.tokens[self.pos]
        t = tok.type
        if t in ("NUMBER", "BINARY_NUMBER", "HEX_NUMBER", "OCTAL_NUMBER"):
            self.pos += 1
            return ASTNode("NUMBER", value=tok.value)
        if t in ("STRING", "CHAR"):
            self.pos += 1
            return self._parse_postfix(ASTNode("STRING", value=tok.value))
        if t == "INTERP_STRING":
            self.pos += 1
            return self._parse_postfix(self._parse_interp_string(tok.value))
        if t in (
            "IDENTIFIER",
            "BUILTIN",
            "TYPE",
            "OPEN",
            "MOD",
            "STRUCT",
            "ENUM",
            "TRAIT",
            "IMPL",
            "UNSAFE",
            "MACRO",
            "MUT",
            "REF",
            "DEREF",
            "LOOP",
            "CONST",
            "STATIC",
            "COMPTIME",
            "LET",
            "MATCH",
            "CASE",
        ):
            name = tok.value
            self.pos += 1
            return self._parse_postfix(ASTNode("IDENTIFIER", value=name))
        if t in ("TRUE", "FALSE", "NONE"):
            self.pos += 1
            return ASTNode("IDENTIFIER", value={"TRUE": "True", "FALSE": "False", "NONE": "None"}[t])
        if t == "SELF":
            self.pos += 1
            return self._parse_postfix(ASTNode("IDENTIFIER", value="self"))
        if t == "LPAREN":
            return self._parse_paren()
        if t == "LBRACKET":
            return self._parse_list_literal()
        if t == "LBRACE":
            return self._parse_dict_or_set()
        if t == "LAMBDA":
            return self._parse_lambda()
        if t == "BASH_START":
            return self._parse_bash_command()
        self.pos += 1
        return ASTNode("UNKNOWN", value=tok.value)

    # --------------------------------------------------------- interpolation
    _INTERP_PARTS = re.compile(r"(\{[^{}]*\})", re.DOTALL)

    def _parse_interp_string(self, raw: str) -> ASTNode:
        """Parse ``$"text {expr} more"`` into an INTERP node.

        Children alternate: literal STRING nodes and EXPRESSION nodes holding
        the un-braced expression source (compiled by the targets). ``{{`` and
        ``}}`` stay in literals as escapes (Python f-string semantics: they
        render as ``{`` / ``}``).
        """
        if len(raw) >= 2 and raw[1] == '"':
            inner = raw[2:-1] if raw.endswith('"') else raw[2:]
        elif len(raw) >= 2 and raw[1] == "'":
            inner = raw[2:-1] if raw.endswith("'") else raw[2:]
        else:
            inner = raw
        children: list[ASTNode] = []
        buf: list[str] = []
        i = 0
        while i < len(inner):
            ch = inner[i]
            if ch == "{" and i + 1 < len(inner) and inner[i + 1] == "{":
                buf.append("{{")  # escaped literal brace
                i += 2
                continue
            if ch == "}" and i + 1 < len(inner) and inner[i + 1] == "}":
                buf.append("}}")
                i += 2
                continue
            if ch == "{":
                j = inner.find("}", i + 1)
                if j == -1:
                    buf.append(ch)
                    i += 1
                    continue
                if buf:
                    children.append(ASTNode("STRING", value='"' + "".join(buf) + '"'))
                    buf = []
                expr = inner[i + 1 : j].strip() or "None"
                children.append(ASTNode("EXPRESSION", value=expr))
                i = j + 1
                continue
            buf.append(ch)
            i += 1
        if buf:
            children.append(ASTNode("STRING", value='"' + "".join(buf) + '"'))
        return ASTNode("INTERP", children=children)

    def _parse_postfix(self, left: ASTNode) -> ASTNode:
        while self.pos < len(self.tokens):
            tok = self.tokens[self.pos]
            if tok.type == "DOT":
                self.pos += 1
                if self.pos < len(self.tokens) and self.tokens[self.pos].type in (
                    "IDENTIFIER",
                    "BUILTIN",
                    "NONE",
                    "TRUE",
                    "FALSE",
                    "TYPE",
                ):
                    attr = self.tokens[self.pos].value
                    self.pos += 1
                    left = ASTNode("DOT", value=f"{self._node_to_str(left)}.{attr}")
                else:
                    break
            elif tok.type == "LBRACKET":
                self.pos += 1
                left = self._parse_subscript(left)
            elif tok.type == "LPAREN":
                self.pos += 1  # LPAREN
                receiver = self._node_to_str(left)
                args = self._parse_call_args()
                left = ASTNode("CALL", value=receiver, children=args)
            else:
                break
        return left

    def _parse_paren(self) -> ASTNode:
        self.pos += 1  # LPAREN
        if self.pos < len(self.tokens) and self.tokens[self.pos].type == "RPAREN":
            self.pos += 1
            return self._parse_postfix(ASTNode("TUPLE", value="()"))
        if self.pos < len(self.tokens) and self.tokens[self.pos].type == "TIMES":
            self.pos += 1
            items = ["*" + self._node_to_str(self._parse_expression())]
            self._skip_newlines()
            while self.pos < len(self.tokens) and self.tokens[self.pos].type == "COMMA":
                self.pos += 1
                self._skip_newlines()
                if self.pos < len(self.tokens) and self.tokens[self.pos].type == "RPAREN":
                    break
                if self.pos < len(self.tokens) and self.tokens[self.pos].type == "TIMES":
                    self.pos += 1
                    items.append("*" + self._node_to_str(self._parse_expression()))
                else:
                    items.append(self._node_to_str(self._parse_expression()))
                self._skip_newlines()
            self._expect("RPAREN")
            return self._parse_postfix(ASTNode("TUPLE", value=f"({', '.join(items)})"))
        first = self._parse_expression()
        self._skip_newlines()
        if self.pos < len(self.tokens) and self.tokens[self.pos].type == "COMMA":
            items = [self._node_to_str(first)]
            trailing = False
            while self.pos < len(self.tokens) and self.tokens[self.pos].type == "COMMA":
                self.pos += 1
                self._skip_newlines()
                if self.pos < len(self.tokens) and self.tokens[self.pos].type == "RPAREN":
                    trailing = True
                    break
                if self.pos < len(self.tokens) and self.tokens[self.pos].type == "TIMES":
                    self.pos += 1
                    items.append("*" + self._node_to_str(self._parse_expression()))
                else:
                    items.append(self._node_to_str(self._parse_expression()))
                self._skip_newlines()
            self._expect("RPAREN")
            if len(items) == 1 and trailing:
                return self._parse_postfix(ASTNode("TUPLE", value=f"({items[0]},)"))
            return self._parse_postfix(ASTNode("TUPLE", value=f"({', '.join(items)})"))
        self._expect("RPAREN")
        # allow postfix chaining on parenthesised expressions: (a + b).foo()
        return self._parse_postfix(ASTNode("EXPRESSION", value=f"({self._node_to_str(first)})"))

    def _parse_list_literal(self) -> ASTNode:
        self.pos += 1  # LBRACKET
        self._skip_newlines()
        if self.pos < len(self.tokens) and self.tokens[self.pos].type == "RBRACKET":
            self.pos += 1
            return self._parse_postfix(ASTNode("LIST", value="[]"))
        if self.pos < len(self.tokens) and self.tokens[self.pos].type == "TIMES":
            self.pos += 1
            items = ["*" + self._node_to_str(self._parse_expression())]
            self._skip_newlines()
            while self.pos < len(self.tokens) and self.tokens[self.pos].type == "COMMA":
                self.pos += 1
                self._skip_newlines()
                if self.pos < len(self.tokens) and self.tokens[self.pos].type == "RBRACKET":
                    break
                if self.pos < len(self.tokens) and self.tokens[self.pos].type == "TIMES":
                    self.pos += 1
                    items.append("*" + self._node_to_str(self._parse_expression()))
                else:
                    items.append(self._node_to_str(self._parse_expression()))
                self._skip_newlines()
            self._expect("RBRACKET")
            return self._parse_postfix(ASTNode("LIST", value=f"[{', '.join(items)}]"))
        first = self._parse_expression()
        self._skip_newlines()
        if self.pos < len(self.tokens) and self.tokens[self.pos].type in ("FOR", "IF"):
            comp = self._parse_comprehension_clauses(first)
            self._expect("RBRACKET")
            return self._parse_postfix(ASTNode("LIST", value=f"[{comp}]"))
        items = [self._node_to_str(first)]
        while self.pos < len(self.tokens) and self.tokens[self.pos].type == "COMMA":
            self.pos += 1
            self._skip_newlines()
            if self.pos < len(self.tokens) and self.tokens[self.pos].type == "RBRACKET":
                break
            if self.pos < len(self.tokens) and self.tokens[self.pos].type == "TIMES":
                self.pos += 1
                items.append("*" + self._node_to_str(self._parse_expression()))
            else:
                items.append(self._node_to_str(self._parse_expression()))
            self._skip_newlines()
        self._expect("RBRACKET")
        return self._parse_postfix(ASTNode("LIST", value=f"[{', '.join(items)}]"))

    def _parse_dict_or_set(self) -> ASTNode:
        self.pos += 1  # LBRACE
        self._skip_newlines()
        if self.pos < len(self.tokens) and self.tokens[self.pos].type == "RBRACE":
            self.pos += 1
            return self._parse_postfix(ASTNode("DICT", value="{}"))
        # `{**d, 'k': v}` / `{*xs}` — unpacking entries.
        if self.pos < len(self.tokens) and self.tokens[self.pos].type in ("POWER", "TIMES"):
            is_dict = self.tokens[self.pos].type == "POWER"
            entries = []
            while self.pos < len(self.tokens) and self.tokens[self.pos].type != "RBRACE":
                tok = self.tokens[self.pos]
                if tok.type == "COMMA" or tok.type == "NEWLINE":
                    self.pos += 1
                    continue
                if tok.type == "POWER":
                    self.pos += 1
                    entries.append("**" + self._node_to_str(self._parse_expression()))
                elif tok.type == "TIMES":
                    self.pos += 1
                    entries.append("*" + self._node_to_str(self._parse_expression()))
                else:
                    k = self._parse_expression()
                    if self.pos < len(self.tokens) and self.tokens[self.pos].type == "COLON":
                        self.pos += 1
                        v = self._parse_expression()
                        entries.append(f"{self._node_to_str(k)}: {self._node_to_str(v)}")
                    else:
                        entries.append(self._node_to_str(k))
            self._expect("RBRACE")
            kind = "DICT" if is_dict else "SET"
            return self._parse_postfix(ASTNode(kind, value="{" + ", ".join(entries) + "}"))
        first = self._parse_expression()
        if self.pos < len(self.tokens) and self.tokens[self.pos].type == "COLON":
            self.pos += 1
            first_val = self._parse_expression()
            self._skip_newlines()
            if self.pos < len(self.tokens) and self.tokens[self.pos].type in ("FOR", "IF"):
                pair = ASTNode("EXPRESSION", value=f"{self._node_to_str(first)}: {self._node_to_str(first_val)}")
                comp = self._parse_comprehension_clauses(pair)
                self._skip_newlines()
                self._expect("RBRACE")
                return self._parse_postfix(ASTNode("DICT", value=f"{{{comp}}}"))
            pairs = [f"{self._node_to_str(first)}: {self._node_to_str(first_val)}"]
            while self.pos < len(self.tokens) and self.tokens[self.pos].type == "COMMA":
                self.pos += 1
                self._skip_newlines()
                if self.pos < len(self.tokens) and self.tokens[self.pos].type == "RBRACE":
                    break
                if self.pos < len(self.tokens) and self.tokens[self.pos].type == "POWER":
                    self.pos += 1
                    pairs.append("**" + self._node_to_str(self._parse_expression()))
                    continue
                k = self._parse_expression()
                self._expect_token("COLON")
                v = self._parse_expression()
                pairs.append(f"{self._node_to_str(k)}: {self._node_to_str(v)}")
            self._expect("RBRACE")
            return self._parse_postfix(ASTNode("DICT", value=f"{{{', '.join(pairs)}}}"))
        if self.pos < len(self.tokens) and self.tokens[self.pos].type in ("FOR", "IF"):
            # set comprehension: {expr for x in xs if cond}
            comp = self._parse_comprehension_clauses(first)
            self._skip_newlines()
            self._expect("RBRACE")
            return self._parse_postfix(ASTNode("SET", value=f"{{{comp}}}"))
        items = [self._node_to_str(first)]
        self._skip_newlines()
        while self.pos < len(self.tokens) and self.tokens[self.pos].type == "COMMA":
            self.pos += 1
            self._skip_newlines()
            if self.pos < len(self.tokens) and self.tokens[self.pos].type == "RBRACE":
                break
            if self.pos < len(self.tokens) and self.tokens[self.pos].type == "TIMES":
                self.pos += 1
                items.append("*" + self._node_to_str(self._parse_expression()))
            else:
                items.append(self._node_to_str(self._parse_expression()))
            self._skip_newlines()
        self._expect("RBRACE")
        return self._parse_postfix(ASTNode("SET", value=f"{{{', '.join(items)}}}"))

    def _parse_comprehension_clauses(self, body: ASTNode) -> str:
        parts = [self._node_to_str(body)]
        self._comp_depth += 1
        try:
            while self.pos < len(self.tokens):
                tok = self.tokens[self.pos]
                if tok.type == "FOR":
                    self.pos += 1
                    # Target may be a tuple: `for k, v in items`
                    var_parts = []
                    while self.pos < len(self.tokens) and self.tokens[self.pos].type not in ("IN", "NEWLINE"):
                        item_tok = self.tokens[self.pos]
                        if item_tok.type == "COMMA":
                            var_parts.append(",")
                        elif item_tok.type not in ("LPAREN", "RPAREN", "LBRACKET", "RBRACKET"):
                            var_parts.append(str(item_tok.value))
                        self.pos += 1
                    var = " ".join(var_parts).replace(" ,", ",").strip()
                    if self.pos < len(self.tokens) and self.tokens[self.pos].type == "IN":
                        self.pos += 1
                    it = self._parse_expression()
                    parts.append(f"for {var} in {self._node_to_str(it)}")
                elif tok.type == "IF":
                    self.pos += 1
                    cond = self._parse_expression()
                    parts.append(f"if {self._node_to_str(cond)}")
                else:
                    break
        finally:
            self._comp_depth -= 1
        return " ".join(parts)

    def _parse_subscript(self, left: ASTNode) -> ASTNode:
        # self.pos is just after LBRACKET
        items = []
        first = None
        if self.pos < len(self.tokens) and self.tokens[self.pos].type not in ("COLON", "COLON_COLON"):
            first = self._parse_expression()
        if self.pos < len(self.tokens) and self.tokens[self.pos].type in ("COLON", "COLON_COLON"):
            # Handle :: (COLON_COLON) vs :
            if self.tokens[self.pos].type == "COLON_COLON":
                self.pos += 1
                stop = None
                step = None
                if self.pos < len(self.tokens) and self.tokens[self.pos].type not in ("RBRACKET", "COMMA"):
                    step = self._parse_expression()
                items.append(self._render_slice(first, stop, step))
            else:
                self.pos += 1
                stop = None
                if self.pos < len(self.tokens) and self.tokens[self.pos].type not in (
                    "RBRACKET",
                    "COLON",
                    "COLON_COLON",
                    "COMMA",
                ):
                    stop = self._parse_expression()
                step = None
                if self.pos < len(self.tokens) and self.tokens[self.pos].type in ("COLON", "COLON_COLON"):
                    if self.tokens[self.pos].type == "COLON_COLON":
                        self.pos += 1
                        if self.pos < len(self.tokens) and self.tokens[self.pos].type != "RBRACKET":
                            step = self._parse_expression()
                    else:
                        self.pos += 1
                        if self.pos < len(self.tokens) and self.tokens[self.pos].type != "RBRACKET":
                            step = self._parse_expression()
                items.append(self._render_slice(first, stop, step))
        else:
            if first is not None:
                items.append(self._node_to_str(first))
        while self.pos < len(self.tokens) and self.tokens[self.pos].type == "COMMA":
            self.pos += 1
            if self.pos < len(self.tokens) and self.tokens[self.pos].type == "RBRACKET":
                break
            items.append(self._node_to_str(self._parse_expression()))
        self._expect("RBRACKET")
        return ASTNode("INDEX", value=f"{self._node_to_str(left)}[{', '.join(items)}]")

    def _render_slice(self, start, stop, step) -> str:
        s = self._node_to_str(start) if start else ""
        if step:
            return f"{s}:{self._node_to_str(stop) if stop else ''}:{self._node_to_str(step)}"
        return f"{s}:{self._node_to_str(stop) if stop else ''}"

    def _parse_call_args(self) -> list[ASTNode]:
        # self.pos is just after LPAREN
        args = []
        while self.pos < len(self.tokens):
            self._skip_newlines()
            tok = self.tokens[self.pos]
            if tok.type == "RPAREN":
                self.pos += 1
                break
            if tok.type == "COMMA":
                self.pos += 1
                continue
            if tok.type == "TIMES":
                self.pos += 1
                args.append(ASTNode("STAR", children=[self._parse_expression()]))
                continue
            if tok.type == "POWER":
                self.pos += 1
                args.append(ASTNode("DSTAR", children=[self._parse_expression()]))
                continue
            arg = self._parse_expression()
            # bare generator expression: `sum(x for x in xs)` (v4.2.3).
            # Without this, the FOR token after the first expression leaked
            # into the next argument and codegen produced invalid Python
            # like `sum(x, for, x in xs)`.
            if self.pos < len(self.tokens) and self.tokens[self.pos].type == "FOR" and arg.type != "CALL":
                self.report_genexpr = True
                comp = self._parse_comprehension_clauses(arg)
                self._skip_newlines()
                self._expect("RPAREN")
                args.append(ASTNode("LIST", value=f"[{comp}]"))
                break
            if self.pos < len(self.tokens) and self.tokens[self.pos].type == "ASSIGN" and arg.type == "IDENTIFIER":
                self.pos += 1
                val = self._parse_expression()
                args.append(ASTNode("KWARG", value=arg.value, children=[val]))
            else:
                args.append(arg)
        return args

    def _parse_lambda(self) -> ASTNode:
        self.pos += 1  # LAMBDA
        params = []
        while self.pos < len(self.tokens) and self.tokens[self.pos].type != "COLON":
            tok = self.tokens[self.pos]
            if tok.type == "COMMA":
                params.append(",")
            elif tok.type in ("NEWLINE", "INDENT", "DEDENT"):
                pass
            else:
                params.append(str(tok.value))
            self.pos += 1
        if self.pos < len(self.tokens):
            self.pos += 1  # COLON
        body = self._parse_expression()
        raw = " ".join(params)
        raw = re.sub(r"\s*,\s*", ", ", raw.strip())
        raw = _PARAM_ANNOTATION.sub("", raw)
        raw = re.sub(r"\s*=\s*", "=", raw)
        raw = re.sub(r"\*\*\s*", "**", raw)
        raw = re.sub(r"\*\s*", "*", raw)
        return ASTNode("LAMBDA", value=raw.strip(), children=[body])

    def _parse_bash_command(self) -> ASTNode:
        parts = []
        while self.pos < len(self.tokens):
            tok = self.tokens[self.pos]
            if tok.type == "BASH_END":
                self.pos += 1
                break
            if tok.type in ("BASH_ARG", "BASH_FLAG"):
                parts.append(ASTNode(tok.type, value=tok.value))
            self.pos += 1
        return ASTNode("BASH_COMMAND", children=parts)

    # ---------------------------------------------------------------- helpers
    def _expect(self, tok_type: str) -> None:
        if self.pos < len(self.tokens) and self.tokens[self.pos].type == tok_type:
            self.pos += 1
        # tolerate missing terminator (EOF etc.) — codegen will surface it

    def _skip_newlines(self) -> None:
        while self.pos < len(self.tokens) and self.tokens[self.pos].type == "NEWLINE":
            self.pos += 1

    def _expect_token(self, tok_type: str) -> None:
        self._expect(tok_type)

    def _node_to_str(self, node: ASTNode) -> str:
        if node is None:
            return "None"
        t = node.type
        if t in ("NUMBER", "BINARY_NUMBER", "HEX_NUMBER", "OCTAL_NUMBER"):
            return str(node.value)
        if t == "STRING":
            return node.value
        if t == "INTERP":
            return "f" + self._interp_to_fstring(node)
        if t == "CHAR":
            return node.value
        if t == "IDENTIFIER":
            return node.value
        if t in ("EXPRESSION", "BINOP", "UNARYOP"):
            return str(node.value)
        if t == "OP":
            return str(node.value)
        if t == "DEREF":
            return f"@{self._node_to_str(node.children[0]) if node.children else ''}"
        if t == "CALL":
            args = ", ".join(self._node_to_str(c) for c in node.children)
            if node.value == "copy":
                # copy() is a no-op at runtime (values are reference-based).
                # DOT/INDEX nodes keep this rendered text, so emitting `copy(x)`
                # here produced Python that called an undefined `copy` name.
                return f"({args})" if args else "None"
            return f"{node.value}({args})"
        if t == "KWARG":
            return f"{node.value}={self._node_to_str(node.children[0]) if node.children else 'None'}"
        if t == "STAR":
            return f"*{self._node_to_str(node.children[0]) if node.children else ''}"
        if t == "DSTAR":
            return f"**{self._node_to_str(node.children[0]) if node.children else ''}"
        if t == "LAMBDA":
            body = self._node_to_str(node.children[0]) if node.children else "None"
            return f"lambda {node.value}: {body}"
        return str(node.value)

    def _interp_to_fstring(self, node: ASTNode) -> str:
        """Render an INTERP node as a Python f-string literal.

        Literals keep ``{{`` / ``}}`` escapes — the f-string resolves them.
        """
        parts = []
        for child in node.children:
            if child.type == "EXPRESSION":
                parts.append("{" + str(child.value) + "}")
            else:
                lit = child.value
                if len(lit) >= 2 and lit[0] == lit[-1] and lit[0] in ('"', "'"):
                    lit = lit[1:-1]
                parts.append(lit)
        return "f" + repr("".join(parts))
