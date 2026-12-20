"""Compiler for Externum v3: AST -> Python / Bash / binary targets."""

import ast as _ast
import re

from .parser import ASTNode


def _node_text(node) -> str:
    """Cheap whole-node text dump for 'does top level reference main?' checks."""
    parts = [str(node.value or "")]
    for c in node.children:
        parts.append(_node_text(c))
    return " ".join(parts)


class Compiler:
    def __init__(self, ast: list[ASTNode]):
        self.ast = ast
        self.output = {"python": [], "binary": [], "bash": []}
        self.indent = 0

    def compile(self, target: str = "all"):
        # v4.2: the bash target comes from the real BashCodegen (loops,
        # arithmetic, if/for/while, print, embedded bash blocks verbatim).
        # The old pass-through emitted nothing for Externum logic — that is
        # how `--target bash` produced empty scripts (#19 follow-up).
        from .bash_backend import BashCodegen

        bash_gen = BashCodegen(self.ast)
        bash_src, bash_warnings = bash_gen.generate()
        self.warnings = bash_warnings

        for node in self.ast:
            self._compile_node(node)

        if self._has_bash():
            self.output["python"].insert(0, "import subprocess")

        # v4.3: entrypoint — a module that defines main() but never calls it
        # would exec silently (rc=0, zero output). If main is defined and the
        # top level does not reference it, append an explicit `main()` call
        # so `externum run` actually runs the program.
        has_main = any(n.type == "FUNCTION" and n.value == "main" for n in self.ast)
        if has_main and not any(n.type != "FUNCTION" and "main" in _node_text(n) for n in self.ast):
            self.output["python"].append("if __name__ == '__main__':")
            self.output["python"].append("    main()")

        parts = {
            "python": "\n".join(self.output["python"]),
            "bash": bash_src,
            "binary": "\n".join(self.output["binary"]),
        }
        if target == "all":
            return parts
        if target not in parts:
            raise ValueError(f"unknown target: {target!r} (expected python|bash|binary|all)")
        # Single targets keep the dict shape so callers can index result[target]
        # uniformly (regression: --target bash crashed on list indexing).
        return {target: parts[target]}

    def _has_bash(self) -> bool:
        return self._has_bash_in(self.ast)

    def _has_bash_in(self, nodes: list[ASTNode]) -> bool:
        for node in nodes:
            if node.type in ("BASH_BLOCK", "BASH_COMMAND"):
                return True
            if node.children and self._has_bash_in(node.children):
                return True
        return False

    def _i(self) -> str:
        return "    " * self.indent

    # ---------------------------------------------------------------- dispatch
    def _compile_node(self, node: ASTNode):
        method = getattr(self, f"_compile_{node.type}", None)
        if method:
            method(node)

    def _compile_OP(self, node: ASTNode):
        pass

    def _compile_ITERABLE(self, node: ASTNode):
        pass

    def _compile_PARAMS(self, node: ASTNode):
        pass

    def _compile_COND(self, node: ASTNode):
        pass

    def _compile_AS_VAR(self, node: ASTNode):
        pass

    def _compile_DECLARE(self, node: ASTNode):

        pass

    # advanced statements
    def _compile_STRUCT(self, node: ASTNode):
        """struct Name { field: Type, ... } → Python @dataclass-like class."""
        name = node.value
        fields = []
        methods = []
        for child in node.children:
            if child.type == "FIELD":
                fname = child.value
                ftype = child.children[0].value if child.children and child.children[0].type == "TYPE" else "Any"
                default = child.children[1] if len(child.children) > 1 else None
                fields.append((fname, ftype, default))
            elif child.type == "FUNCTION":
                methods.append(child)
        self.output["python"].append(f"{self._i()}class {name}:")
        self.indent += 1
        params = ", ".join(
            f"{fn}: {ft}" + (f" = {self._value_to_str(d)}" if d is not None else "") for fn, ft, d in fields
        )
        self.output["python"].append(f"{self._i()}def __init__(self{', ' + params if params else ''}):")
        self.indent += 1
        for fn, ft, _ in fields:
            self.output["python"].append(f"{self._i()}self.{fn} = {fn}")
        self.indent -= 1
        for method in methods:
            self._compile_node(method)
        self.output["python"].append(f"{self._i()}def __repr__(self):")
        self.indent += 1
        field_reprs = ", ".join(f"{fn}={{self.{fn}!r}}" for fn, _, _ in fields)
        self.output["python"].append(f"{self._i()}return f'{name}({field_reprs})'")
        self.indent -= 1
        self.indent -= 1

    def _compile_ENUM(self, node: ASTNode):
        """enum Name: Variant(T), Variant2 → Python class whose variants are
        values *and* constructors (`Color.Red` / `Color.Red()`).

        Payload fields may be named (`Rect(w: Int, h: Int)`) and are exposed
        as attributes (`r.w`); `.data` remains available.
        """
        name = node.value
        out = self.output["python"]
        i = self._i
        out.append(f"{i()}class {name}:")
        self.indent += 1
        out.append(f"{i()}class _Variant:")
        self.indent += 1
        out.append(f"{i()}def __init__(self, name, data=None, fields=()):")
        self.indent += 1
        out.append(f"{i()}self.name = name")
        out.append(f"{i()}self.data = data")
        out.append(f"{i()}self.fields = fields")
        self.indent -= 1
        out.append(f"{i()}def __call__(self, *args, **kwargs):")
        self.indent += 1
        out.append(f"{i()}fields = self.fields")
        out.append(f"{i()}if not fields:")
        self.indent += 1
        out.append(f"{i()}data = args[0] if args else kwargs.get('data', None)")
        out.append(f"{i()}return {name}._Variant(self.name, data)")
        self.indent -= 1
        out.append(f"{i()}names = [(f or self.name.lower()) for f in fields]")
        out.append(f"{i()}values = [None] * len(names)")
        out.append(f"{i()}for idx, val in enumerate(args[:len(names)]):")
        self.indent += 1
        out.append(f"{i()}values[idx] = val")
        self.indent -= 1
        out.append(f"{i()}for key, val in kwargs.items():")
        self.indent += 1
        out.append(f"{i()}if key not in names:")
        self.indent += 1
        out.append(
            f"{i()}raise TypeError(f'variant {{self.name!r}} has no field {{key!r}}')"
        )
        self.indent -= 1
        out.append(f"{i()}values[names.index(key)] = val")
        self.indent -= 1
        out.append(f"{i()}data = values[0] if len(values) == 1 else tuple(values)")
        out.append(f"{i()}return {name}._Variant(self.name, data, fields)")
        self.indent -= 1
        out.append(f"{i()}def __getattr__(self, name):")
        self.indent += 1
        out.append(f"{i()}fields = self.fields")
        out.append(f"{i()}if name in fields:")
        self.indent += 1
        out.append(f"{i()}idx = fields.index(name)")
        out.append(f"{i()}return self.data if len(fields) == 1 else self.data[idx]")
        self.indent -= 1
        out.append(f"{i()}if len(fields) == 1 and fields[0] == '' and name == self.name.lower():")
        self.indent += 1
        out.append(f"{i()}return self.data")
        self.indent -= 1
        out.append(f"{i()}if not fields and name == self.name.lower():")
        self.indent += 1
        out.append(f"{i()}return self.data")
        self.indent -= 1
        out.append(
            f"{i()}raise AttributeError(f'enum variant {{self.name!r}} has no field {{name!r}}')"
        )
        self.indent -= 1
        out.append(f"{i()}def __eq__(self, other):")
        self.indent += 1
        out.append(
            f"{i()}return isinstance(other, {name}._Variant) and (self.name, self.data) == (other.name, other.data)"
        )
        self.indent -= 1
        out.append(f"{i()}def __hash__(self):")
        self.indent += 1
        out.append(f"{i()}return hash((self.name, repr(self.data)))")
        self.indent -= 1
        out.append(f"{i()}def __repr__(self):")
        self.indent += 1
        out.append(
            f"{i()}return f'{name}.{{self.name}}({{self.data!r}})' if self.data is not None else f'{name}.{{self.name}}'"
        )
        self.indent -= 1
        self.indent -= 1
        for child in node.children:
            if child.type == "VARIANT":
                vname = child.value
                fields = []
                for fc in child.children or []:
                    if fc.type == "VARIANT_FIELD":
                        fields.append(str(fc.value or ""))
                    elif fc.type == "TYPE":
                        fields.append("")
                out.append(f"{i()}{vname} = _Variant('{vname}', fields={tuple(fields)!r})")
        self.indent -= 1

    def _compile_MOD(self, node: ASTNode):
        """mod name: body — compile body with name prefix."""
        for child in node.children:
            self._compile_node(child)

    def _compile_CONST(self, node: ASTNode):
        """const NAME = expr → Python NAME = expr (module-level constant)."""
        if node.children:
            val = self._value_to_str(node.children[0])
            self.output["python"].append(f"{self._i()}{node.value} = {val}")

    def _compile_STATIC(self, node: ASTNode):
        """static NAME: Type = expr → Python NAME = expr."""
        if node.children:
            # last child is the value (skip TYPE children)
            val_child = node.children[-1]
            if val_child.type != "TYPE":
                val = self._value_to_str(val_child)
                self.output["python"].append(f"{self._i()}{node.value} = {val}")

    def _compile_LOOP(self, node: ASTNode):
        """loop: body → Python while True: body."""
        self.output["python"].append(f"{self._i()}while True:")
        self.indent += 1
        for child in node.children:
            self._compile_node(child)
        self.indent -= 1

    def _compile_DEFER(self, node: ASTNode):
        """defer at module scope: run the body once, at the end of the module."""
        for child in node.children:
            self._compile_node(child)

    def _compile_TYPE_ALIAS(self, node: ASTNode):
        """type Name[T] = expr → Python Name = expr (type alias)."""
        if node.children:
            for child in node.children:
                if child.type != "TYPE_PARAMS":
                    val = self._value_to_str(child)
                    self.output["python"].append(f"{self._i()}{node.value} = {val}")
                    break

    def _compile_VARIANT(self, node: ASTNode):
        # Handled by ENUM
        pass

    def _compile_FIELD(self, node: ASTNode):
        # Handled by STRUCT
        pass

    def _compile_TYPE_PARAMS(self, node: ASTNode):
        # Handled by TYPE_ALIAS
        pass

    def _compile_TYPE(self, node: ASTNode):
        pass

    def _compile_UNSAFE(self, node: ASTNode):

        for child in node.children:
            self._compile_node(child)

    def _compile_TRAIT(self, node: ASTNode):
        name = node.value
        self.output["python"].append(f"{self._i()}class {name}:")
        self.indent += 1
        self.output["python"].append(f"{self._i()}def __init__(self):")
        self.indent += 1
        self.output["python"].append(f'{self._i()}raise NotImplementedError("trait cannot be instantiated")')
        self.indent -= 1
        for child in node.children:
            if child.type == "FUNCTION":
                params = ""
                if child.children and child.children[0].type == "PARAMS":
                    params = child.children[0].value
                body = child.children[1:]
                has_body = any(c.type != "PASS" for c in body)
                self.output["python"].append(f"{self._i()}def {child.value}({params}):")
                self.indent += 1
                if has_body:
                    for stmt in body:
                        self._compile_node(stmt)
                else:
                    self.output["python"].append(f'{self._i()}raise NotImplementedError("trait method {child.value}")')
                self.indent -= 1
        self.indent -= 1
        self.output["python"].append(f'{self._i()}_ext_traits["{name}"] = {name}')

    def _compile_IMPL(self, node: ASTNode):
        value = node.value  # "Trait for Class"
        trait, _, cls = value.partition(" for ")
        for child in node.children:
            if child.type == "FUNCTION":
                self._compile_node(child)
                self.output["python"].append(f"{self._i()}{cls}.{child.value} = {child.value}")
        # Inherit trait default methods the impl does not override.
        self.output["python"].append(
            f"{self._i()}for _m in [m for m in dir({trait}) if not m.startswith('__')]:"
        )
        self.indent += 1
        self.output["python"].append(f"{self._i()}if not hasattr({cls}, _m): setattr({cls}, _m, getattr({trait}, _m))")
        self.indent -= 1
        self.output["python"].append(f'{self._i()}_ext_impls[("{trait}", "{cls}")] = True')

    def _compile_MATCH(self, node: ASTNode):
        subject = self._value_to_str(node.children[0]) if node.children else "None"
        tmp = "_ext_m_subject"
        done = "_ext_m_done"
        self.output["python"].append(f"{self._i()}{tmp} = {subject}")
        self.output["python"].append(f"{self._i()}{done} = False")
        cases = [c for c in node.children[1:] if c.type == "CASE"]
        for case in cases:
            pattern = case.children[0].value if case.children else "_"
            guard = None
            body = []
            for child in case.children[1:]:
                if child.type == "GUARD":
                    guard = child.children[0] if child.children else None
                else:
                    body.append(child)
            cond, binds = self._pattern_guard(pattern, tmp)
            self.output["python"].append(f"{self._i()}if not {done} and ({cond}):")
            self.indent += 1
            for bind, expr in binds:
                # bind before the guard so guards can reference the binding
                self.output["python"].append(f"{self._i()}{bind} = {expr}")
            if guard is not None:
                self.output["python"].append(f"{self._i()}if ({self._value_to_str(guard)}):")
                self.indent += 1
                self.output["python"].append(f"{self._i()}{done} = True")
                for child in body:
                    self._compile_node(child)
                self.indent -= 1
            else:
                self.output["python"].append(f"{self._i()}{done} = True")
                for child in body:
                    self._compile_node(child)
            self.indent -= 1
        self.output["python"].append(f"{self._i()}if not {done}:")
        self.indent += 1
        self.output["python"].append(f"{self._i()}raise _ext_match_error({tmp})")
        self.indent -= 1

    def _compile_CASE(self, node: ASTNode):
        # Handled inline by _compile_MATCH.
        pass

    @staticmethod
    def _split_pattern_items(inner: str) -> list[str]:
        """Split pattern arguments on top-level commas only."""
        items, buf, depth = [], [], 0
        for ch in inner:
            if ch in "([{":
                depth += 1
            elif ch in ")]}":
                depth -= 1
            if ch == "," and depth == 0:
                items.append("".join(buf).strip())
                buf = []
            else:
                buf.append(ch)
        if "".join(buf).strip():
            items.append("".join(buf).strip())
        return items

    def _pattern_guard(self, pattern: str, tmp: str):
        """Compile a case pattern into (condition, [(bind, source)])."""
        pattern = pattern.strip()
        if pattern == "_":
            return "True", []
        enum_match = re.match(r"^([A-Z][A-Za-z0-9_]*)\.([A-Za-z_][A-Za-z0-9_]*)\s*(?:\((.*)\))?$", pattern, re.DOTALL)
        if enum_match:
            enum_name, variant, payload = enum_match.groups()
            cond = f"isinstance({tmp}, {enum_name}._Variant) and {tmp}.name == {variant!r}"
            if payload is None or not payload.strip():
                return cond, []
            args = self._split_pattern_items(payload)
            data = f"{tmp}.data"
            binds = []
            for i, arg in enumerate(args):
                source = data if len(args) == 1 else f"{data}[{i}]"
                c, b = self._pattern_guard(arg, source)
                cond += f" and ({c})"
                binds.extend(b)
            return cond, binds
        if pattern.startswith("[") and pattern.endswith("]"):
            inner = pattern[1:-1]
            items = self._split_pattern_items(inner)
            cond = f"type({tmp}) is list and len({tmp}) == {len(items)}"
            binds = []
            for i, item in enumerate(items):
                c, b = self._pattern_guard(item, f"{tmp}[{i}]")
                cond += f" and ({c})"
                binds.extend(b)
            return cond, binds
        if pattern.startswith("(") and pattern.endswith(")"):
            inner = pattern[1:-1]
            items = self._split_pattern_items(inner)
            cond = f"type({tmp}) is tuple and len({tmp}) == {len(items)}"
            binds = []
            for i, item in enumerate(items):
                c, b = self._pattern_guard(item, f"{tmp}[{i}]")
                cond += f" and ({c})"
                binds.extend(b)
            return cond, binds
        if pattern in ("True", "False"):
            return f"{tmp} == {pattern}", []
        if pattern == "None":
            return f"{tmp} is None", []
        if pattern.startswith(('"', "'", 'f"', "f'")) or pattern.lstrip("-").replace(".", "", 1).isdigit():
            return f"{tmp} == {pattern}", []
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", pattern):
            return "True", [(pattern, tmp)]
        return f"{tmp} == ({pattern})", []

    # -------------------------------------------------------------- statements
    def _compile_ASSIGN(self, node: ASTNode):
        if node.value:
            target = node.value
            val = self._value_to_str(node.children[0]) if node.children else "None"
        else:
            tgt = node.children[0] if node.children else None
            val = self._value_to_str(node.children[1]) if len(node.children) > 1 else "None"
            if tgt is not None and tgt.type == "DEREF":
                ptr = self._value_to_str(tgt.children[0]) if tgt.children else "None"
                self.output["python"].append(f"{self._i()}_ext_store({ptr}, {val})")
                return
            target = self._value_to_str(tgt) if tgt else "None"
        self.output["python"].append(f"{self._i()}{target} = {val}")

    def _compile_AUG_ASSIGN(self, node: ASTNode):
        target = self._value_to_str(node.children[0]) if node.children else "x"
        op = node.children[2].value if len(node.children) > 2 else "+"
        val = self._value_to_str(node.children[1]) if len(node.children) > 1 else "0"
        self.output["python"].append(f"{self._i()}{target} {op} {val}")

    def _compile_FUNCTION(self, node: ASTNode):
        params = ""
        if node.children and node.children[0].type == "PARAMS":
            params = node.children[0].value
        for dec in getattr(node, "decorators", []) or []:
            self.output["python"].append(f"{self._i()}@{dec}")
        self.output["python"].append(f"{self._i()}def {node.value}({params}):")
        self.indent += 1
        body = node.children[1:]
        defers = [c for c in body if c.type == "DEFER"]
        rest = [c for c in body if c.type != "DEFER"]
        if not defers:
            for child in body:
                self._compile_node(child)
            self.indent -= 1
            return
        # `defer` runs on every exit path → real try/finally.
        self.output["python"].append(f"{self._i()}try:")
        self.indent += 1
        if rest:
            for child in rest:
                self._compile_node(child)
        else:
            self.output["python"].append(f"{self._i()}pass")
        self.indent -= 1
        self.output["python"].append(f"{self._i()}finally:")
        self.indent += 1
        if not any(d.children for d in defers):
            self.output["python"].append(f"{self._i()}pass")
        for deferred in reversed(defers):
            for child in deferred.children:
                self._compile_node(child)
        self.indent -= 1
        self.indent -= 1

    def _compile_CLASS(self, node: ASTNode):
        bases = ""
        if node.children and node.children[0].type == "PARAMS":
            bases = node.children[0].value
        if bases:
            header = f"class {node.value}({bases}):"
        else:
            header = f"class {node.value}:"
        self.output["python"].append(f"{self._i()}{header}")
        self.indent += 1
        for child in node.children[1:]:
            self._compile_node(child)
        self.indent -= 1

    def _compile_IF(self, node: ASTNode):
        cond = self._value_to_str(node.children[0]) if node.children else "True"
        self.output["python"].append(f"{self._i()}if {cond}:")
        self.indent += 1
        for child in node.children[1:]:
            if child.type in ("ELIF", "ELSE"):
                continue
            self._compile_node(child)
        self.indent -= 1
        for child in node.children[1:]:
            if child.type == "ELIF":
                self._compile_ELIF(child)
            elif child.type == "ELSE":
                self._compile_ELSE(child)

    def _compile_ELIF(self, node: ASTNode):
        cond = self._value_to_str(node.children[0]) if node.children else "True"
        self.output["python"].append(f"{self._i()}elif {cond}:")
        self.indent += 1
        for child in node.children[1:]:
            if child.type in ("ELIF", "ELSE"):
                continue
            self._compile_node(child)
        self.indent -= 1
        for child in node.children[1:]:
            if child.type == "ELIF":
                self._compile_ELIF(child)
            elif child.type == "ELSE":
                self._compile_ELSE(child)

    def _compile_ELSE(self, node: ASTNode):
        self.output["python"].append(f"{self._i()}else:")
        self.indent += 1
        for child in node.children:
            self._compile_node(child)
        self.indent -= 1

    def _compile_FOR(self, node: ASTNode):
        var = node.value or "_"
        body = node.children
        if node.children and node.children[0].type == "ITERABLE":
            iterable = self._value_to_str(node.children[0].children[0])
            body = node.children[1:]
        else:
            iterable = "range(10)"
        self.output["python"].append(f"{self._i()}for {var} in {iterable}:")
        self.indent += 1
        for child in body:
            self._compile_node(child)
        self.indent -= 1

    def _compile_WHILE(self, node: ASTNode):
        cond = self._value_to_str(node.children[0]) if node.children else "True"
        self.output["python"].append(f"{self._i()}while {cond}:")
        self.indent += 1
        for child in node.children[1:]:
            self._compile_node(child)
        self.indent -= 1

    def _compile_TRY(self, node: ASTNode):
        self.output["python"].append(f"{self._i()}try:")
        self.indent += 1
        for child in node.children:
            if child.type in ("EXCEPT", "TRY_ELSE", "FINALLY"):
                continue
            self._compile_node(child)
        self.indent -= 1
        for child in node.children:
            if child.type == "EXCEPT":
                self._compile_EXCEPT(child)
        for child in node.children:
            if child.type == "TRY_ELSE":
                self._compile_TRY_ELSE(child)
        for child in node.children:
            if child.type == "FINALLY":
                self._compile_FINALLY(child)

    def _compile_EXCEPT(self, node: ASTNode):
        cond = None
        var = None
        body = []
        for child in node.children:
            if child.type == "COND":
                cond = child.children[0] if child.children else None
            elif child.type == "AS_VAR":
                var = child.value
            else:
                body.append(child)
        header = "except"
        if cond is not None:
            header += f" {self._value_to_str(cond)}"
        if var:
            header += f" as {var}"
        self.output["python"].append(f"{self._i()}{header}:")
        self.indent += 1
        for child in body:
            self._compile_node(child)
        self.indent -= 1

    def _compile_TRY_ELSE(self, node: ASTNode):
        self.output["python"].append(f"{self._i()}else:")
        self.indent += 1
        for child in node.children:
            self._compile_node(child)
        self.indent -= 1

    def _compile_FINALLY(self, node: ASTNode):
        self.output["python"].append(f"{self._i()}finally:")
        self.indent += 1
        for child in node.children:
            self._compile_node(child)
        self.indent -= 1

    def _compile_WITH(self, node: ASTNode):
        self.output["python"].append(f"{self._i()}with {node.value}:")
        self.indent += 1
        for child in node.children:
            self._compile_node(child)
        self.indent -= 1

    def _compile_IMPORT(self, node: ASTNode):
        self.output["python"].append(f"{self._i()}{node.value}")

    def _compile_RETURN(self, node: ASTNode):
        if node.children:
            self.output["python"].append(f"{self._i()}return {self._value_to_str(node.children[0])}")
        else:
            self.output["python"].append(f"{self._i()}return")

    def _compile_WALRUS(self, node: ASTNode):
        """`n := expr` as a statement — assign, discard nothing."""
        if len(node.children) >= 2:
            name = self._value_to_str(node.children[0])
            val = self._value_to_str(node.children[1])
            self.output["python"].append(f"{self._i()}{name} := {val}")

    def _compile_YIELD(self, node: ASTNode):
        if node.children:
            self.output["python"].append(f"{self._i()}yield {self._value_to_str(node.children[0])}")
        else:
            self.output["python"].append(f"{self._i()}yield")

    def _compile_RAISE(self, node: ASTNode):
        if len(node.children) > 1:
            self.output["python"].append(
                f"{self._i()}raise {self._value_to_str(node.children[0])} from {self._value_to_str(node.children[1])}"
            )
        elif node.children:
            self.output["python"].append(f"{self._i()}raise {self._value_to_str(node.children[0])}")
        else:
            self.output["python"].append(f"{self._i()}raise")

    def _compile_MULTI(self, node: ASTNode):
        """Chained assignment `a = b = 5` — one statement per target."""
        for child in node.children:
            self._compile_node(child)

    def _compile_ASSERT(self, node: ASTNode):
        if len(node.children) > 1:
            self.output["python"].append(
                f"{self._i()}assert {self._value_to_str(node.children[0])}, {self._value_to_str(node.children[1])}"
            )
        else:
            self.output["python"].append(f"{self._i()}assert {self._value_to_str(node.children[0])}")

    def _compile_DEL(self, node: ASTNode):
        if node.children:
            self.output["python"].append(f"{self._i()}del {self._value_to_str(node.children[0])}")

    def _compile_GLOBAL(self, node: ASTNode):
        self.output["python"].append(f"{self._i()}global {node.value}")

    def _compile_NONLOCAL(self, node: ASTNode):
        self.output["python"].append(f"{self._i()}nonlocal {node.value}")

    def _compile_BREAK(self, node: ASTNode):
        self.output["python"].append(f"{self._i()}break")

    def _compile_CONTINUE(self, node: ASTNode):
        self.output["python"].append(f"{self._i()}continue")

    def _compile_PASS(self, node: ASTNode):
        self.output["python"].append(f"{self._i()}pass")

    # ------------------------------------------------------------- expressions
    def _compile_NUMBER(self, node: ASTNode):
        self.output["python"].append(f"{self._i()}{node.value}")

    def _compile_BINARY_NUMBER(self, node: ASTNode):
        bs = bin(node.value)[2:]
        self.output["python"].append(f'{self._i()}int("{bs}", 2)')
        self.output["binary"].append(bs)

    def _compile_IDENTIFIER(self, node: ASTNode):
        self.output["python"].append(f"{self._i()}{node.value}")

    def _compile_STRING(self, node: ASTNode):
        self.output["python"].append(f"{self._i()}{self._string_repr(node.value)}")

    def _compile_INTERP(self, node: ASTNode):
        """$"text {expr} more" → f-string passthrough (Python-native)."""
        self.output["python"].append(f"{self._i()}f{self._interp_parts_to_str(node)}")

    def _interp_parts_to_str(self, node: ASTNode) -> str:
        """Render INTERP children as an f-string body (escapes preserved)."""
        parts = []
        for child in node.children:
            if child.type == "EXPRESSION":
                parts.append("{" + str(child.value) + "}")
            else:
                lit = child.value
                if len(lit) >= 2 and lit[0] == lit[-1] and lit[0] in ('"', "'"):
                    lit = lit[1:-1]
                parts.append(lit)
        return repr("".join(parts))

    def _compile_EXPRESSION(self, node: ASTNode):
        val = node.value
        if isinstance(val, str):
            self.output["python"].append(f"{self._i()}{val}")
            for m in re.findall(r'int\("([01]+)", 2\)', val):
                self.output["binary"].append(m)

    def _compile_CALL(self, node: ASTNode):
        self.output["python"].append(f"{self._i()}{self._call_to_str(node)}")

    # ------------------------------------------------------------- bash targets
    def _compile_BASH_BLOCK(self, node: ASTNode):
        code = node.value.strip()
        self.output["bash"].append(code)
        # emit one subprocess call per line - embedding raw newlines inside a
        # double-quoted python string produces an unterminated literal
        for line in code.splitlines():
            escaped = line.replace("\\", "\\\\").replace('"', '\\"')
            self.output["python"].append(f'{self._i()}subprocess.run("{escaped}", shell=True)')

    def _compile_BASH_COMMAND(self, node: ASTNode):
        cmd = " ".join(c.value for c in node.children if hasattr(c, "value"))
        self.output["bash"].append(cmd)
        escaped = cmd.replace("\\", "\\\\").replace('"', '\\"')
        self.output["python"].append(f'{self._i()}subprocess.run("{escaped}", shell=True)')

    # ---------------------------------------------------------------- helpers
    def _call_to_str(self, node: ASTNode) -> str:
        """Render a call, mapping builtins to runtime helpers."""
        fn = node.value
        args = ", ".join(self._value_to_str(c) for c in node.children)
        if fn == "alloc":
            type_str = "Any"
            extra = ""
            if node.children:
                first = node.children[0]
                type_str = first.value if first.type == "IDENTIFIER" else self._value_to_str(first)
                if len(node.children) > 1:
                    extra = ", " + ", ".join(self._value_to_str(c) for c in node.children[1:])
            return f"_ext_alloc('{type_str}'{extra})"
        if fn == "free":
            return f"_ext_free({args})"
        if fn == "addr":
            return f"_ext_addr({args})"
        if fn == "sizeof":
            type_str = "Any"
            if node.children:
                first = node.children[0]
                type_str = first.value if first.type == "IDENTIFIER" else self._value_to_str(first)
            return f"_ext_sizeof('{type_str}')"
        if fn == "copy":
            # `copy(x)` restores a moved value. Python values are reference-
            # based, so a plain re-read is the correct semantic.
            return args
        if fn == "chan":
            return "_ext_chan()"
        if fn == "send":
            return f"_ext_send({args})"
        if fn == "recv":
            return f"_ext_recv({args})"
        if fn == "spawn":
            inner = self._value_to_str(node.children[0]) if node.children else "None"
            return f"_ext_spawn(lambda: {inner})"
        return f"{fn}({args})"

    def _string_repr(self, value) -> str:
        """Emit a string literal. f-strings pass through as-is."""
        if isinstance(value, str):
            s = value.strip()
            if len(s) > 1 and s[0] in "fFrRbBuU" and s[1] in ('"', "'"):
                return value  # keep prefix + quotes raw (valid Python)
            if s.startswith(('"""', "'''")):
                return value  # triple-quoted raw
            try:
                return repr(_ast.literal_eval(value))
            except (ValueError, SyntaxError):
                return repr(value)
        return repr(value)

    def _value_to_str(self, node: ASTNode) -> str:
        if not node:
            return "None"
        t = node.type
        if t == "BINOP":
            # `x |> f(a, b)` desugars to `f(x, a, b)` (v4.2). Other BINOPs
            # carry verbatim Python source in .value (incl. the ternary),
            # which is valid as-is.
            op_node = node.children[1] if len(node.children) > 1 else None
            if op_node is not None and op_node.value == "|>":
                left = self._value_to_str(node.children[0]) if node.children else "None"
                right = node.children[2] if len(node.children) > 2 else None
                if right is None:
                    return left
                if right.type == "CALL":
                    fn_name = right.value
                    piped_args = ", ".join([left] + [self._value_to_str(c) for c in right.children])
                else:
                    fn_name = self._value_to_str(right)
                    piped_args = left
                helper = {
                    "alloc": f"_ext_alloc({piped_args})",
                    "free": f"_ext_free({piped_args})",
                    "addr": f"_ext_addr({piped_args})",
                    "sizeof": f"_ext_sizeof({piped_args})",
                    "copy": piped_args,
                    "chan": f"_ext_chan({piped_args})",
                    "send": f"_ext_send({piped_args})",
                    "recv": f"_ext_recv({piped_args})",
                }
                return helper.get(fn_name, f"{fn_name}({piped_args})")
            return str(node.value)
        if t == "NUMBER":
            return str(node.value)
        if t == "BINARY_NUMBER":
            return f'int("{bin(node.value)[2:]}", 2)'
        if t == "STRING":
            return self._string_repr(node.value)
        if t == "INTERP":
            return "f" + self._interp_parts_to_str(node)
        if t == "IDENTIFIER":
            return node.value
        if t in ("EXPRESSION", "INDEX", "DOT", "LIST", "DICT", "SET", "TUPLE", "UNKNOWN"):
            return str(node.value)
        if t == "CALL":
            return self._call_to_str(node)
        if t == "DEREF":
            inner = self._value_to_str(node.children[0]) if node.children else "None"
            return f"_ext_load({inner})"
        if t == "WALRUS":
            return f"({node.value})"
        if t == "KWARG":
            return f"{node.value}={self._value_to_str(node.children[0]) if node.children else 'None'}"
        if t == "STAR":
            return f"*{self._value_to_str(node.children[0]) if node.children else ''}"
        if t == "DSTAR":
            return f"**{self._value_to_str(node.children[0]) if node.children else ''}"
        if t == "LAMBDA":
            body = self._value_to_str(node.children[0]) if node.children else "None"
            return f"lambda {node.value}: {body}"
        return str(node.value)
