"""Externum v4 — Stack-based Virtual Machine (EXBC runtime).

Executes compiled BytecodeModule objects.  Supports:
  - All arithmetic, comparison, logical and bitwise operators
  - Local/global variable scoping
  - Function calls with keyword arguments and defaults
  - Closures with upvalue capture
  - Classes, inheritance, method dispatch
  - Pattern matching (match/case)
  - try/except/finally with exception propagation
  - Manual memory management (alloc/free/@)
  - Concurrency (spawn/chan/send/recv)
  - Pipe operator (|>)
  - defer blocks
  - Intrinsic builtins (print, len, range, etc.)
  - Generators / yield
  - Structs and enums (algebraic data types)
"""

import builtins as _builtins
import itertools as _itertools
import queue
import sys
import threading
from typing import Any

from .bytecode import (
    ADD,
    ALLOC,
    AND,
    ASSERT_EQ,
    AWAIT_OP,
    BASH_EXEC,
    BITAND,
    BITNOT,
    BITOR,
    BITXOR,
    CALL,
    CALL_EX,
    DBG_OP,
    DEFER_PUSH,
    DEL_ATTR,
    DEL_INDEX,
    DEL_NAME,
    DICT_SET,
    DICT_UPDATE,
    DIV,
    DUP,
    ENUM_IS,
    ENUM_UNWRAP,
    ENUM_VARIANT,
    EQ,
    FLOOR_DIV,
    FOR_ITER,
    FREE,
    GET_ATTR,
    GET_INDEX,
    GT,
    GTE,
    HALT,
    IMPORT,
    IN_OP,
    INTRINSIC,
    INTRINSIC_EX,
    IS_OP,
    JUMP,
    JUMP_IF,
    JUMP_IF_NOT,
    JUMP_IF_POP,
    LIST_APPEND,
    LIST_EXTEND,
    LIST_TO_TUPLE,
    LOAD_CONST,
    LOAD_DEREF,
    LOAD_GLOBAL,
    LOAD_VAR,
    LOOP_BREAK,
    LSHIFT,
    LT,
    LTE,
    MAKE_CLASS,
    MAKE_DICT,
    MAKE_ENUM,
    MAKE_FN,
    MAKE_LIST,
    MAKE_SET,
    MAKE_STRUCT,
    MAKE_TUPLE,
    MOD,
    MUL,
    NEG,
    NEQ,
    NOP,
    NOT,
    OPTION_NONE,
    OPTION_SOME,
    OR,
    PANIC,
    PIPE_CALL,
    POP,
    POP_EXCEPT,
    POW,
    RAISE_OP,
    RESULT_ERR,
    RESULT_OK,
    RETURN,
    RSHIFT,
    SET_ADD,
    SET_ATTR,
    SET_INDEX,
    SET_SLICE,
    SLICE,
    STORE_DEREF,
    STORE_GLOBAL,
    STORE_MUT,
    STORE_VAR,
    SUB,
    SWAP,
    TRACE_OP,
    TRY_BEGIN,
    TRY_END,
    UNPACK,
    UNREACHABLE,
    YIELD_VAL,
    BytecodeFunction,
    BytecodeModule,
)

# ── objects ──────────────────────────────────────────────────────────


class _TypeName(str):
    """`type(x)` result: a string that also exposes `.__name__`."""

    @property
    def __name__(self):
        return str(self)


class ExternumObject:
    """Base class for Externum heap objects."""


class _Env:
    """Lexical scope chain for VM frames.

    Writes go to this frame's own locals.  Reads fall through to the parent
    scope (the enclosing function's live locals dict), which lets closures
    see later updates to outer variables and lets `nonlocal` write back.
    """

    __slots__ = ("own", "parent")

    def __init__(self, own: dict = None, parent=None):
        self.own = own if own is not None else {}
        self.parent = parent

    def __contains__(self, name):
        if name in self.own:
            return True
        p = self.parent
        if p is None:
            return False
        return name in p

    def __getitem__(self, name):
        if name in self.own:
            return self.own[name]
        p = self.parent
        if p is not None and name in p:
            return p[name]
        raise KeyError(name)

    def __setitem__(self, name, value):
        self.own[name] = value

    def __delitem__(self, name):
        if name in self.own:
            del self.own[name]
            return
        p = self.parent
        if p is not None:
            del p[name]
            return
        raise KeyError(name)

    def get(self, name, default=None):
        try:
            return self[name]
        except KeyError:
            return default

    def __iter__(self):
        seen = set()
        p = self
        while p is not None:
            if isinstance(p, _Env):
                for k in p.own:
                    if k not in seen:
                        seen.add(k)
                        yield k
                p = p.parent
            else:
                for k in p:
                    if k not in seen:
                        seen.add(k)
                        yield k
                break

    def __len__(self):
        return sum(1 for _ in self)

    def keys(self):
        return list(self)

    def items(self):
        return [(k, self[k]) for k in self]

    def update(self, mapping=None, **kwargs):
        if mapping:
            for k in mapping:
                self.own[k] = mapping[k]
        self.own.update(kwargs)

    def set_nonlocal(self, name, value):
        p = self.parent
        while p is not None:
            if isinstance(p, _Env):
                if name in p.own:
                    p.own[name] = value
                    return True
                p = p.parent
            else:
                if name in p:
                    p[name] = value
                    return True
                return False
        return False


class ExternumProperty(ExternumObject):
    """A `@property` descriptor: runs the getter/setter closure on access."""

    __slots__ = ("getter", "setter")

    def __init__(self, getter, setter=None):
        object.__setattr__(self, "getter", getter)
        object.__setattr__(self, "setter", setter)

    def get(self, instance):
        getter = object.__getattribute__(self, "getter")
        vm = object.__getattribute__(getter, "_vm") if isinstance(getter, ExternumClosure) else None
        if vm is None:
            raise ExternumError("property getter is not attached to a VM")
        return vm._call_value(getter, [instance])

    def set(self, instance, value):
        setter = object.__getattribute__(self, "setter")
        if setter is None:
            raise AttributeError("property has no setter")
        vm = object.__getattribute__(setter, "_vm") if isinstance(setter, ExternumClosure) else None
        if vm is None:
            raise ExternumError("property setter is not attached to a VM")
        vm._call_value(setter, [instance, value])


class ExternumStruct(ExternumObject):
    __slots__ = ("__fields", "__typename")
    _struct_methods: dict = {}

    def __init__(self, typename: str, fields: dict):
        object.__setattr__(self, "__typename", typename)
        object.__setattr__(self, "__fields", fields)

    def __getattr__(self, name):
        fields = object.__getattribute__(self, "__fields")
        if name in fields:
            return fields[name]
        tn = object.__getattribute__(self, "__typename")
        methods = ExternumStruct._struct_methods.get(tn, {})
        if name in methods:
            method = methods[name]
            if isinstance(method, ExternumClosure):
                return ExternumBoundMethod(self, method)
            return method
        raise AttributeError(f"struct `{tn}` has no field `{name}`")

    def __setattr__(self, name, value):
        fields = object.__getattribute__(self, "__fields")
        fields[name] = value

    def __repr__(self):
        tn = object.__getattribute__(self, "__typename")
        fields = object.__getattribute__(self, "__fields")
        fs = ", ".join(f"{k}={v!r}" for k, v in fields.items())
        return f"{tn}({fs})"


class ExternumEnum(ExternumObject):
    __slots__ = ("__data", "__typename", "__variant", "__fields")

    def __init__(self, typename: str, variant: str, data: Any = None, fields: tuple = ()):
        object.__setattr__(self, "__typename", typename)
        object.__setattr__(self, "__variant", variant)
        object.__setattr__(self, "__data", data)
        object.__setattr__(self, "__fields", tuple(fields or ()))

    @property
    def typename(self):
        return object.__getattribute__(self, "__typename")

    @property
    def variant(self):
        return object.__getattribute__(self, "__variant")

    @property
    def data(self):
        return object.__getattribute__(self, "__data")

    def __getattr__(self, name):
        fields = object.__getattribute__(self, "__fields")
        data = object.__getattribute__(self, "__data")
        variant = object.__getattribute__(self, "__variant")
        names = list(fields)
        if not names:
            # Unnamed single payload: allow `s.r` for variant `R` as well as `.data`.
            if variant and name == variant.lower():
                return data
            raise AttributeError(f"enum variant `{variant}` has no field `{name}`")
        if name in names:
            idx = names.index(name)
            if len(names) == 1:
                return data
            try:
                return data[idx]
            except (TypeError, IndexError, KeyError):
                raise AttributeError(f"enum variant `{variant}` has no value for field `{name}`")
        if len(names) == 1 and fields[0] == "" and name == variant.lower():
            return data
        raise AttributeError(f"enum variant `{variant}` has no field `{name}`")

    def __call__(self, *args, **kwargs):
        """Variants are both values and constructors: `Color.RED` / `Some(x)`.

        Named payload fields accept positional and keyword arguments:
        `Rect(3, 4)` and `Rect(w=3, h=4)` both bind `s.w` and `s.h`.
        """
        fields = object.__getattribute__(self, "__fields")
        variant = object.__getattribute__(self, "__variant")
        typename = object.__getattribute__(self, "__typename")
        if not fields:
            data = args[0] if args else kwargs.get("data", None)
            return ExternumEnum(typename, variant, data)
        names = [(f or variant.lower()) for f in fields]
        values = [None] * len(names)
        for i, val in enumerate(args[: len(names)]):
            values[i] = val
        for key, val in kwargs.items():
            if key not in names:
                raise TypeError(f"variant `{variant}` has no field `{key}`")
            values[names.index(key)] = val
        data = values[0] if len(values) == 1 else tuple(values)
        return ExternumEnum(typename, variant, data, fields)

    def __eq__(self, other):
        if not isinstance(other, ExternumEnum):
            return NotImplemented
        return (
            object.__getattribute__(self, "__typename") == object.__getattribute__(other, "__typename")
            and object.__getattribute__(self, "__variant") == object.__getattribute__(other, "__variant")
            and object.__getattribute__(self, "__data") == object.__getattribute__(other, "__data")
        )

    def __hash__(self):
        return hash((object.__getattribute__(self, "__typename"), object.__getattribute__(self, "__variant")))

    def __repr__(self):
        tn = object.__getattribute__(self, "__typename")
        v = object.__getattribute__(self, "__variant")
        d = object.__getattribute__(self, "__data")
        if d is not None:
            return f"{tn}.{v}({d!r})"
        return f"{tn}.{v}"


class ExternumResult(ExternumObject):
    __slots__ = ("_ok", "_value")

    def __init__(self, ok: bool, value: Any):
        object.__setattr__(self, "_ok", ok)
        object.__setattr__(self, "_value", value)

    @property
    def is_ok(self):
        return object.__getattribute__(self, "_ok")

    @property
    def value(self):
        return object.__getattribute__(self, "_value")

    def unwrap(self):
        if not object.__getattribute__(self, "_ok"):
            raise RuntimeError(f"unwrap on Err: {object.__getattribute__(self, '_value')!r}")
        return object.__getattribute__(self, "_value")

    def __repr__(self):
        if object.__getattribute__(self, "_ok"):
            return f"Ok({object.__getattribute__(self, '_value')!r})"
        return f"Err({object.__getattribute__(self, '_value')!r})"


class ExternumOption(ExternumObject):
    __slots__ = ("_some", "_value")

    def __init__(self, some: bool, value: Any = None):
        object.__setattr__(self, "_some", some)
        object.__setattr__(self, "_value", value)

    @property
    def is_some(self):
        return object.__getattribute__(self, "_some")

    @property
    def value(self):
        return object.__getattribute__(self, "_value")

    def unwrap(self):
        if not object.__getattribute__(self, "_some"):
            raise RuntimeError("unwrap on None")
        return object.__getattribute__(self, "_value")

    def __repr__(self):
        if object.__getattribute__(self, "_some"):
            return f"Some({object.__getattribute__(self, '_value')!r})"
        return "None"


class ExternumClosure(ExternumObject):
    """A closure wrapping a function with captured upvalues."""

    __slots__ = ("_all_fns", "_fn", "_upvalues", "_vm")

    def __init__(self, fn: BytecodeFunction, upvalues: dict, vm=None, all_fns=None):
        object.__setattr__(self, "_fn", fn)
        object.__setattr__(self, "_upvalues", upvalues)
        object.__setattr__(self, "_vm", vm)
        object.__setattr__(self, "_all_fns", all_fns)

    def __call__(self, *args, **kwargs):
        """Let host code (sorted/min/max `key=`) call an Externum lambda."""
        vm = object.__getattribute__(self, "_vm")
        if vm is None:
            raise ExternumError("closure is not attached to a VM")
        return vm._call_value(self, list(args), kwargs)

    @property
    def fn(self):
        return object.__getattribute__(self, "_fn")

    @property
    def upvalues(self):
        return object.__getattribute__(self, "_upvalues")

    @property
    def all_fns(self):
        return object.__getattribute__(self, "_all_fns")


class ExternumBoundMethod(ExternumObject):
    """A bound method wrapping an instance and a closure."""

    __slots__ = ("_closure", "_instance")

    def __init__(self, instance, closure):
        object.__setattr__(self, "_instance", instance)
        object.__setattr__(self, "_closure", closure)

    def __call__(self, *args, **kwargs):
        closure = object.__getattribute__(self, "_closure")
        vm = object.__getattribute__(closure, "_vm")
        if vm is None:
            raise ExternumError("bound method is not attached to a VM")
        return vm._call_value(self, list(args), kwargs)

    @property
    def instance(self):
        return object.__getattribute__(self, "_instance")

    @property
    def closure(self):
        return object.__getattribute__(self, "_closure")


class ExternumClass:
    def __init__(self, name: str, methods: dict, bases: list = None):
        self.name = name
        self.methods = methods
        self.bases = list(bases or [])

    def lookup(self, name: str):
        """Depth-first method resolution across the base classes."""
        if name in self.methods:
            return self.methods[name]
        for base in self.bases:
            if isinstance(base, ExternumClass):
                found = base.lookup(name)
                if found is not None:
                    return found
        return None

    def __repr__(self):
        return f"<class {self.name}>"


class ExternumSuper(ExternumObject):
    """`super()` proxy: resolves attributes on the base classes of an instance."""

    def __init__(self, instance):
        object.__setattr__(self, "_instance", instance)

    def __getattribute__(self, name):
        # Dunder methods such as `__init__` resolve on ExternumSuper itself
        # under normal attribute lookup, so intercept them here as well.
        if name == "_instance":
            return object.__getattribute__(self, name)
        inst = object.__getattribute__(self, "_instance")
        if inst is None:
            raise AttributeError("super() used outside a method")
        cls = object.__getattribute__(inst, "_cls")
        for base in getattr(cls, "bases", []):
            if isinstance(base, ExternumClass):
                found = base.lookup(name)
                if found is not None:
                    if isinstance(found, ExternumClosure):
                        return ExternumBoundMethod(inst, found)
                    return found
        return object.__getattribute__(self, name)


def _ext_dunder(inst, name):
    """Look up an Externum dunder method on an instance's class."""
    cls = object.__getattribute__(inst, "_cls")
    lookup = getattr(cls, "lookup", None)
    method = lookup(name) if lookup is not None else None
    if method is None:
        return None
    if isinstance(method, ExternumClosure):
        return ExternumBoundMethod(inst, method)
    return method


class ExternumInstance:
    def __init__(self, cls, attrs: dict = None):
        object.__setattr__(self, "_cls", cls)
        object.__setattr__(self, "attrs", attrs or {})

    @property
    def __class__(self):
        return object.__getattribute__(self, "_cls")

    def __getattr__(self, name):
        a = object.__getattribute__(self, "attrs")
        if name in a:
            return a[name]
        cls = object.__getattribute__(self, "_cls")
        method = cls.lookup(name) if hasattr(cls, "lookup") else None
        if isinstance(method, ExternumProperty):
            return method.get(self)
        if method is not None:
            if hasattr(method, "__get__") and not isinstance(method, ExternumClosure):
                return method.__get__(self, type(self))
            if isinstance(method, ExternumClosure):
                return ExternumBoundMethod(self, method)
            return method
        if name != "__getattr__":
            hook = _ext_dunder(self, "__getattr__")
            if hook is not None:
                return hook(name)
        raise AttributeError(f"'{cls.name}' has no attribute '{name}'")

    def __setattr__(self, name, value):
        cls = object.__getattribute__(self, "_cls")
        found = cls.lookup(name) if hasattr(cls, "lookup") else None
        if isinstance(found, ExternumProperty):
            found.set(self, value)
            return
        a = object.__getattribute__(self, "attrs")
        a[name] = value

    # ── Python protocol methods delegated to Externum dunders ──
    def __str__(self):
        m = _ext_dunder(self, "__str__")
        if m is not None:
            return str(m())
        return self.__repr__()

    def __repr__(self):
        m = _ext_dunder(self, "__repr__")
        if m is not None:
            return str(m())
        cls = object.__getattribute__(self, "_cls")
        a = object.__getattribute__(self, "attrs")
        return f"{cls.name}({a!r})"

    def __eq__(self, other):
        m = _ext_dunder(self, "__eq__")
        if m is not None:
            return bool(m(other))
        return self is other

    def __ne__(self, other):
        m = _ext_dunder(self, "__ne__")
        if m is not None:
            return bool(m(other))
        return not self.__eq__(other)

    def __hash__(self):
        m = _ext_dunder(self, "__hash__")
        if m is not None:
            return int(m())
        return object.__hash__(self)

    def __bool__(self):
        m = _ext_dunder(self, "__bool__")
        if m is not None:
            return bool(m())
        return True

    def __len__(self):
        m = _ext_dunder(self, "__len__")
        if m is not None:
            return int(m())
        raise TypeError("object has no len()")

    def __getitem__(self, key):
        m = _ext_dunder(self, "__getitem__")
        if m is not None:
            return m(key)
        raise TypeError("object is not subscriptable")

    def __setitem__(self, key, value):
        m = _ext_dunder(self, "__setitem__")
        if m is not None:
            m(key, value)
            return
        raise TypeError("object does not support item assignment")

    def __delitem__(self, key):
        m = _ext_dunder(self, "__delitem__")
        if m is not None:
            m(key)
            return
        raise TypeError("object does not support item deletion")

    def __iter__(self):
        m = _ext_dunder(self, "__iter__")
        if m is not None:
            return iter(m())
        raise TypeError("object is not iterable")

    def __contains__(self, item):
        m = _ext_dunder(self, "__contains__")
        if m is not None:
            return bool(m(item))
        raise TypeError("argument is not a container")

    def __call__(self, *args, **kwargs):
        m = _ext_dunder(self, "__call__")
        if m is not None:
            return m(*args, **kwargs)
        raise TypeError("object is not callable")

    def __add__(self, other):
        m = _ext_dunder(self, "__add__")
        return m(other) if m is not None else NotImplemented

    def __radd__(self, other):
        m = _ext_dunder(self, "__radd__")
        return m(other) if m is not None else NotImplemented

    def __sub__(self, other):
        m = _ext_dunder(self, "__sub__")
        return m(other) if m is not None else NotImplemented

    def __mul__(self, other):
        m = _ext_dunder(self, "__mul__")
        return m(other) if m is not None else NotImplemented

    def __truediv__(self, other):
        m = _ext_dunder(self, "__truediv__")
        return m(other) if m is not None else NotImplemented

    def __floordiv__(self, other):
        m = _ext_dunder(self, "__floordiv__")
        return m(other) if m is not None else NotImplemented

    def __mod__(self, other):
        m = _ext_dunder(self, "__mod__")
        return m(other) if m is not None else NotImplemented

    def __pow__(self, other):
        m = _ext_dunder(self, "__pow__")
        return m(other) if m is not None else NotImplemented

    def __iadd__(self, other):
        m = _ext_dunder(self, "__iadd__")
        if m is not None:
            return m(other)
        return self.__add__(other)

    def __neg__(self):
        m = _ext_dunder(self, "__neg__")
        return m() if m is not None else NotImplemented

    def __abs__(self):
        m = _ext_dunder(self, "__abs__")
        return m() if m is not None else NotImplemented

    def __lt__(self, other):
        m = _ext_dunder(self, "__lt__")
        return m(other) if m is not None else NotImplemented

    def __gt__(self, other):
        m = _ext_dunder(self, "__gt__")
        return m(other) if m is not None else NotImplemented

    def __le__(self, other):
        m = _ext_dunder(self, "__le__")
        return m(other) if m is not None else NotImplemented

    def __ge__(self, other):
        m = _ext_dunder(self, "__ge__")
        return m(other) if m is not None else NotImplemented


class ExternumGenerator:
    def __init__(self, vm: "VM", fn: BytecodeFunction, args: list, upvalues: dict = None):
        self._vm = vm
        self._fn = fn
        self._args = args
        self._ip = 0
        self._upvalues = upvalues or {}
        self._done = False

    def __iter__(self):
        return self

    def __next__(self):
        if self._done:
            raise StopIteration
        result = self._vm.run_function(self._fn, self._args, upvalues=self._upvalues)
        if result is _GeneratorSentinel:
            return self._vm._stack[-1] if self._vm._stack else None
        self._done = True
        raise StopIteration


_GeneratorSentinel = object()


# ── memory heap ──────────────────────────────────────────────────────


class ExternumHeap:
    def __init__(self):
        self._slots: dict[int, Any] = {}
        self._next_id = _itertools.count(1)

    def alloc(self, value=None, count=1):
        pid = next(self._next_id)
        self._slots[pid] = [value] * count
        return pid

    def free(self, pid):
        if pid not in self._slots:
            raise RuntimeError(f"free: invalid or already-freed pointer {pid}")
        del self._slots[pid]

    def load(self, pid, index=0):
        if pid not in self._slots:
            raise RuntimeError(f"deref: invalid or freed pointer {pid}")
        return self._slots[pid][index]

    def store(self, pid, value, index=0):
        if pid not in self._slots:
            raise RuntimeError(f"store: invalid or freed pointer {pid}")
        self._slots[pid][index] = value

    def addr(self, value):
        pid = next(self._next_id)
        self._slots[pid] = [value]
        return pid


# ── VM ───────────────────────────────────────────────────────────────


class ExternumError(Exception):
    """Runtime error in the Externum VM."""


class _BreakSignal(Exception):
    pass


class _ContinueSignal(Exception):
    pass


class _ReturnSignal(Exception):
    def __init__(self, value):
        self.value = value


class VM:
    """Stack-based virtual machine for EXBC bytecode."""

    def __init__(self, stdout=None, stderr=None, argv=None, search_roots=None):
        self._stack: list[Any] = []
        self._globals: dict[str, Any] = {}
        self._heap = ExternumHeap()
        self._stdout = stdout or sys.stdout
        self._stderr = stderr or sys.stderr
        self._argv = argv or []
        self._modules: dict[str, BytecodeModule] = {}
        self._module_namespaces: dict[str, dict] = {}
        self._capture_closures: list | None = None
        # Directories searched for local `.ext` imports, nearest first.
        # The CLI seeds this with the script/artifact directory.
        self._search_roots: list[str] = [str(p) for p in (search_roots or [])]
        self._embedded_sources: dict[str, str] = {}
        self._defer_stack: list[list] = []
        self._channels: dict[int, queue.Queue] = {}
        # Instance currently executing a bound method (for `super()`).
        self._instance_stack: list[Any] = []
        # Error context: last (module, function, ip) seen by the interpreter,
        # used to map exceptions back to source lines for diagnostics.
        self._current_module: BytecodeModule | None = None
        self._current_fn: BytecodeFunction | None = None
        self._current_ip = 0
        self._call_stack: list[tuple] = []  # frames of (module, fn, ip)
        self._fns_by_name: dict[str, BytecodeFunction] = {}  # name -> fn, for error mapping
        self._thread_counter = _itertools.count(1)
        self._builtin_keys = set()  # track builtins for import filtering
        # Pre-populate builtins
        # Exception types are first-class values in the VM (raise/catch).
        for _exc_name in (
            "Exception",
            "BaseException",
            "ValueError",
            "TypeError",
            "KeyError",
            "IndexError",
            "AttributeError",
            "NameError",
            "RuntimeError",
            "ZeroDivisionError",
            "AssertionError",
            "StopIteration",
            "NotImplementedError",
            "OSError",
            "IOError",
            "OverflowError",
        ):
            self._globals[_exc_name] = getattr(_builtins, _exc_name)
        # Type names are values in the VM too (`alloc(Int)`, annotations).
        for _tname, _tval in (
            ("Int", int),
            ("Float", float),
            ("Str", str),
            ("Bool", bool),
            ("Any", object),
            ("Void", type(None)),
            ("List", list),
            ("Dict", dict),
            ("Ptr", int),
            ("Optional", object),
        ):
            self._globals[_tname] = _tval
        self._globals["print"] = self._builtin_print
        self._globals["input"] = self._builtin_input
        self._globals["len"] = self._builtin_len
        self._globals["str"] = self._builtin_str
        self._globals["int"] = self._builtin_int
        self._globals["float"] = self._builtin_float
        self._globals["bool"] = self._builtin_bool
        self._globals["list"] = self._builtin_list
        self._globals["dict"] = self._builtin_dict
        self._globals["tuple"] = self._builtin_tuple
        self._globals["set"] = self._builtin_set
        self._globals["range"] = self._builtin_range
        self._globals["type"] = self._builtin_type
        self._globals["isinstance"] = self._builtin_isinstance
        self._globals["repr"] = self._builtin_repr
        self._globals["id"] = self._builtin_id
        self._globals["hash"] = self._builtin_hash
        self._globals["min"] = self._builtin_min
        self._globals["max"] = self._builtin_max
        self._globals["sum"] = self._builtin_sum
        self._globals["abs"] = self._builtin_abs
        self._globals["round"] = self._builtin_round
        self._globals["sorted"] = self._builtin_sorted
        self._globals["enumerate"] = self._builtin_enumerate
        self._globals["zip"] = self._builtin_zip
        self._globals["reversed"] = self._builtin_reversed
        self._globals["chr"] = self._builtin_chr
        self._globals["ord"] = self._builtin_ord
        self._globals["hex"] = self._builtin_hex
        self._globals["oct"] = self._builtin_oct
        self._globals["bin"] = self._builtin_bin
        self._globals["open"] = self._builtin_open
        self._globals["format"] = self._builtin_format
        self._globals["any"] = self._builtin_any
        self._globals["all"] = self._builtin_all
        self._globals["map"] = self._builtin_map
        self._globals["filter"] = self._builtin_filter
        self._globals["divmod"] = self._builtin_divmod
        self._globals["pow"] = self._builtin_pow
        self._globals["iter"] = self._builtin_iter
        self._globals["True"] = True
        self._globals["False"] = False
        self._globals["None"] = None

        self._globals["alloc"] = self._builtin_alloc
        self._globals["free"] = self._builtin_free
        self._globals["addr"] = self._builtin_addr
        self._globals["sizeof"] = self._builtin_sizeof
        self._globals["chan"] = self._builtin_chan
        self._globals["send"] = self._builtin_send
        self._globals["recv"] = self._builtin_recv
        self._globals["spawn"] = self._builtin_spawn

        self._globals["Ok"] = lambda v: ExternumResult(True, v)
        self._globals["Err"] = lambda v: ExternumResult(False, v)
        self._globals["Some"] = lambda v: ExternumOption(True, v)
        self._globals["Result"] = type(
            "Result",
            (),
            {
                "Ok": staticmethod(lambda v: ExternumResult(True, v)),
                "Err": staticmethod(lambda v: ExternumResult(False, v)),
            },
        )
        self._globals["Option"] = type(
            "Option",
            (),
            {
                "Some": staticmethod(lambda v: ExternumOption(True, v)),
                "None": staticmethod(lambda: ExternumOption(False, None)),
            },
        )
        self._globals["panic"] = self._builtin_panic
        self._globals["dbg"] = self._builtin_dbg
        self._globals["trace"] = self._builtin_trace
        self._globals["unreachable"] = lambda: (_ for _ in ()).throw(RuntimeError("unreachable"))
        self._globals["argv"] = self._argv
        self._globals["assert_eq"] = self._builtin_assert_eq

        # Terminal (curses) builtins for TUI apps
        self._globals["term_init"] = self._builtin_term_init
        self._globals["term_cleanup"] = self._builtin_term_cleanup
        self._globals["term_clear"] = self._builtin_term_clear
        self._globals["term_refresh"] = self._builtin_term_refresh
        self._globals["term_size"] = self._builtin_term_size
        self._globals["term_move"] = self._builtin_term_move
        self._globals["term_write"] = self._builtin_term_write
        self._globals["term_color"] = self._builtin_term_color
        self._globals["term_getkey"] = self._builtin_term_getkey
        self._globals["term_addstr"] = self._builtin_term_addstr
        self._globals["term_border"] = self._builtin_term_border
        self._globals["term_hline"] = self._builtin_term_hline
        self._globals["term_vline"] = self._builtin_term_vline
        self._globals["term_getstr"] = self._builtin_term_getstr
        self._globals["term_attr"] = self._builtin_term_attr
        self._globals["KEY_ENTER"] = 10
        self._globals["KEY_BACKSPACE"] = 127
        self._globals["KEY_ESCAPE"] = 27
        self._globals["KEY_UP"] = -1
        self._globals["KEY_DOWN"] = -2
        self._globals["KEY_LEFT"] = -3
        self._globals["KEY_RIGHT"] = -4
        self._globals["KEY_HOME"] = -5
        self._globals["KEY_END"] = -6
        self._globals["KEY_PGUP"] = -7
        self._globals["KEY_PGDOWN"] = -8
        self._globals["KEY_DELETE"] = -9
        self._globals["COLOR_BLACK"] = 0
        self._globals["COLOR_RED"] = 1
        self._globals["COLOR_GREEN"] = 2
        self._globals["COLOR_YELLOW"] = 3
        self._globals["COLOR_BLUE"] = 4
        self._globals["COLOR_MAGENTA"] = 5
        self._globals["COLOR_CYAN"] = 6
        self._globals["COLOR_WHITE"] = 7
        self._globals["A_BOLD"] = 2097152
        self._globals["A_UNDERLINE"] = 131072
        self._globals["A_REVERSE"] = 262144
        self._builtin_keys = set(self._globals.keys())

    # ── main entry ────────────────────────────────────────────────
    def run_module(self, module: BytecodeModule) -> Any:
        self._modules[module.name] = module
        self._embedded_sources.update(getattr(module, "embedded_sources", {}) or {})
        self._current_module = module
        self._current_fn = None
        self._defer_stack.append([])
        try:
            result = self._execute(module.bytecode, module.constants, {}, module.functions)
        finally:
            self._run_deferred(self._defer_stack.pop())
        # v4.3 entrypoint: a module that defines main() but never calls it
        # (no top-level reference) would exit silently after definition-only
        # execution. Match the python backend: define everything, then call
        # main() if it exists and wasn't referenced at the top level.
        main_fn = next((f for f in module.functions if f.name == "main"), None)
        if main_fn is not None and not self._main_was_called:
            result = self.run_function(main_fn, [], fn_obj=main_fn)
        return result

    #: set by _execute when the top-level bytecode actually references main
    _main_was_called: bool = False

    def _execute_imported_module(self, module: BytecodeModule) -> dict:
        """Execute an imported module in its own namespace on the VM.

        The module's top-level names must not leak into the importer, but its
        functions must still see them when called later. We therefore run the
        module against a fresh globals mapping and then attach a snapshot of
        that mapping as upvalues to every closure it created.
        """
        saved_globals = self._globals
        saved_module = self._current_module
        saved_fn = self._current_fn
        saved_capture = self._capture_closures
        saved_main_called = self._main_was_called

        self._globals = {k: v for k, v in saved_globals.items() if k in self._builtin_keys}
        self._current_module = module
        self._current_fn = None
        self._capture_closures = []
        self._main_was_called = False
        self._defer_stack.append([])
        try:
            self._execute(module.bytecode, module.constants, {}, module.functions)
        finally:
            try:
                self._run_deferred(self._defer_stack.pop())
            finally:
                namespace = dict(self._globals)
                closures = self._capture_closures or []
                self._globals = saved_globals
                self._current_module = saved_module
                self._current_fn = saved_fn
                self._capture_closures = saved_capture
                self._main_was_called = saved_main_called

        # Functions defined by the module resolve their module globals through
        # closure upvalues when they are called from the importer.
        for closure in closures:
            merged = dict(closure.upvalues)
            merged.update(namespace)
            object.__setattr__(closure, "_upvalues", merged)

        self._modules[module.name] = module
        self._module_namespaces[module.name] = namespace
        return namespace

    def run_function(
        self,
        fn: BytecodeFunction,
        args: list,
        kwargs: dict = None,
        upvalues: dict = None,
        fn_obj: "BytecodeFunction | None" = None,
        yield_sink: list = None,
        all_fns: list | None = None,
    ) -> Any:
        # Save and restore the stack to avoid corruption during nested calls
        saved_stack = self._stack
        self._stack = []
        saved_fn = self._current_fn
        saved_ip = self._current_ip
        self._call_stack.append((saved_fn, saved_ip))
        self._defer_stack.append([])
        try:
            # Build this frame's own locals; the closure upvalues become the
            # parent scope so outer variables stay shared and mutable.
            local_vars = {}
            # Set defaults first
            for name, default_val in fn.kw_defaults.items():
                local_vars[name] = default_val
            # Set provided args
            for name, val in zip(fn.arg_names, args):
                local_vars[name] = val
            vararg = getattr(fn, "vararg", None)
            kwarg = getattr(fn, "kwarg", None)
            if vararg:
                local_vars[vararg] = list(args[len(fn.arg_names) :])
            if kwarg:
                local_vars[kwarg] = {k: v for k, v in (kwargs or {}).items() if k not in fn.arg_names}
            else:
                local_vars.update(kwargs or {})
            return self._execute(
                fn.bytecode,
                fn.constants,
                local_vars,
                all_fns or (self._modules[list(self._modules.keys())[0]].functions if self._modules else []),
                fn_name=fn.name,
                fn_obj=fn_obj or fn,
                yield_sink=yield_sink,
                parent=upvalues or None,
            )
        finally:
            self._run_deferred(self._defer_stack.pop())
            self._stack = saved_stack
            self._current_fn, self._current_ip = self._call_stack.pop()

    def _run_deferred(self, deferred: list) -> None:
        for fn in reversed(deferred or []):
            try:
                self.run_function(fn, [])
            except Exception:
                pass

    def run_source(self, source: str) -> Any:
        """Compile source and run it (macros expanded, `comptime` stripped)."""
        from .analysis import preprocess
        from .bytecode import BytecodeCompiler
        from .lexer import Lexer
        from .parser import Parser

        source, _macros = preprocess(source)
        tokens = Lexer(source).tokenize()
        ast = list(Parser(tokens).parse())
        compiler = BytecodeCompiler(ast)
        module = compiler.compile()
        return self.run_module(module)

    def _vm_import(self, name: str):
        """Import an Externum module by name and run it on the VM."""
        import os

        if name in self._module_namespaces:
            ns = self._module_namespaces[name]
            mod_obj = type("Module", (), {})()
            mod_obj.__dict__.update(ns)
            return mod_obj

        def _module_obj(ns):
            # Build an empty object and copy the namespace in. Passing the
            # namespace as class-body dict would make a leaked `__init__`
            # method from an imported class run as the module's constructor.
            mod_obj = type("Module", (), {})()
            mod_obj.__dict__.update(ns)
            return mod_obj

        def _run_ext_source(source, module_name, module_dir=None):
            from .analysis import preprocess
            from .bytecode import BytecodeCompiler
            from .lexer import Lexer
            from .parser import Parser

            source, _ = preprocess(source)
            ast = list(Parser(Lexer(source).tokenize()).parse())
            module = BytecodeCompiler(ast, module_name=module_name).compile()
            saved_roots = list(self._search_roots)
            if module_dir:
                self._search_roots.insert(0, module_dir)
            try:
                ns = self._execute_imported_module(module)
            finally:
                self._search_roots = saved_roots
            return _module_obj(ns)

        if name in self._embedded_sources:
            return _run_ext_source(self._embedded_sources[name], name)

        # Search the script/artifact directory first, then the project lib/
        # and finally the working directory.
        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        search_dirs = list(self._search_roots) + [
            os.path.join(repo_root, "lib"),
            os.getcwd(),
        ]
        seen = set()
        search_dirs = [d for d in search_dirs if not (d in seen or seen.add(d))]
        ext_path = name.replace(".", os.sep) + ".ext"
        for d in search_dirs:
            candidate = os.path.join(d, ext_path)
            if os.path.isfile(candidate):
                with open(candidate, encoding="utf-8") as fh:
                    source = fh.read()
                return _run_ext_source(source, name, os.path.dirname(candidate))
        # Fallback: try Python import
        try:
            return __import__(name)
        except ImportError:
            raise ExternumError(f"Cannot import {name!r}")

    def _call_value(self, fn, args, kwargs=None):
        """Invoke any callable VM value with positional and keyword args."""
        kwargs = kwargs or {}
        if isinstance(fn, ExternumBoundMethod):
            self._instance_stack.append(fn.instance)
            try:
                return self.run_function(
                    fn.closure.fn,
                    [fn.instance] + list(args),
                    kwargs=kwargs,
                    upvalues=fn.closure.upvalues,
                    all_fns=fn.closure.all_fns,
                )
            finally:
                self._instance_stack.pop()
        if isinstance(fn, ExternumClosure):
            if getattr(fn.fn, "is_generator", False):
                sink: list = []
                self.run_function(
                    fn.fn,
                    list(args),
                    kwargs=kwargs,
                    upvalues=fn.upvalues,
                    yield_sink=sink,
                    all_fns=fn.all_fns,
                )
                return iter(sink)
            return self.run_function(fn.fn, list(args), kwargs=kwargs, upvalues=fn.upvalues, all_fns=fn.all_fns)
        if isinstance(fn, BytecodeFunction):
            if getattr(fn, "is_generator", False):
                sink = []
                self.run_function(fn, list(args), kwargs=kwargs, fn_obj=fn, yield_sink=sink)
                return iter(sink)
            return self.run_function(fn, list(args), kwargs=kwargs, fn_obj=fn)
        if isinstance(fn, ExternumClass):
            instance = ExternumInstance(fn)
            init_fn = fn.lookup("__init__")
            if init_fn is not None:
                self._instance_stack.append(instance)
                try:
                    if isinstance(init_fn, ExternumClosure):
                        self.run_function(
                            init_fn.fn,
                            [instance] + list(args),
                            kwargs=kwargs,
                            upvalues=init_fn.upvalues,
                        )
                    elif isinstance(init_fn, BytecodeFunction):
                        self.run_function(init_fn, [instance] + list(args), kwargs=kwargs)
                    elif callable(init_fn):
                        init_fn(instance, *args, **kwargs)
                finally:
                    self._instance_stack.pop()
            return instance
        if isinstance(fn, ExternumStruct):
            return fn
        if callable(fn):
            return fn(*args, **kwargs)
        raise ExternumError(f"cannot call {fn!r}")

    # ── bytecode executor ─────────────────────────────────────────
    def _execute(
        self,
        bytecode: bytearray,
        constants: list,
        local_vars: dict,
        all_fns: list,
        fn_name: str = "<module>",
        fn_obj: "BytecodeFunction | None" = None,
        yield_sink: list = None,
        parent=None,
    ) -> Any:
        ip = 0
        stack = self._stack
        locals_ = _Env(dict(local_vars), parent)
        try_depth = 0
        catch_ip = None
        # stack of (catch_ip) for nested try blocks — innermost last
        catch_stack: list[int] = []
        # Publish interpreter position for diagnostics (line mapping).
        outer_fn = self._current_fn
        outer_ip = self._current_ip
        self._current_fn = fn_obj
        self._current_ip = 0

        def _read_u16():
            nonlocal ip
            val = (bytecode[ip] << 8) | bytecode[ip + 1]
            ip += 2
            return val

        def _read_u8():
            nonlocal ip
            val = bytecode[ip]
            ip += 1
            return val

        while ip < len(bytecode):
            try:
                op = bytecode[ip]
                ip += 1

                if op == NOP:
                    continue
                elif op == HALT:
                    break
                elif op == RETURN:
                    if stack:
                        return stack.pop()
                    return None
                elif op == YIELD_VAL:
                    if yield_sink is not None:
                        yield_sink.append(stack.pop() if stack else None)
                        continue
                    return _GeneratorSentinel

                # ── load/store ──
                elif op == LOAD_CONST:
                    idx = _read_u16()
                    stack.append(constants[idx])
                elif op == LOAD_VAR:
                    idx = _read_u16()
                    name = constants[idx]
                    if name in locals_:
                        stack.append(locals_[name])
                    elif name in self._globals:
                        stack.append(self._globals[name])
                    else:
                        raise ExternumError(f"undefined variable `{name}`")
                elif op == STORE_VAR or op == STORE_MUT:
                    idx = _read_u16()
                    name = constants[idx]
                    locals_[name] = stack.pop()
                elif op == LOAD_GLOBAL:
                    idx = _read_u16()
                    name = constants[idx]
                    if name == "main" and self._current_fn is None:
                        self._main_was_called = True
                    if name in locals_:
                        stack.append(locals_[name])
                    elif name in self._globals:
                        stack.append(self._globals[name])
                    else:
                        raise ExternumError(f"undefined global `{name}`")
                elif op == STORE_GLOBAL:
                    idx = _read_u16()
                    name = constants[idx]
                    value = stack.pop()
                    if fn_obj is not None and name in getattr(fn_obj, "nonlocal_names", ()):
                        if not locals_.set_nonlocal(name, value):
                            self._globals[name] = value
                    else:
                        self._globals[name] = value

                # ── stack manipulation ──
                elif op == POP:
                    stack.pop()
                elif op == DUP:
                    stack.append(stack[-1])
                elif op == SWAP:
                    a, b = stack.pop(), stack.pop()
                    stack.append(a)
                    stack.append(b)

                # ── arithmetic ──
                elif op == ADD:
                    b, a = stack.pop(), stack.pop()
                    stack.append(a + b)
                elif op == SUB:
                    b, a = stack.pop(), stack.pop()
                    stack.append(a - b)
                elif op == MUL:
                    b, a = stack.pop(), stack.pop()
                    stack.append(a * b)
                elif op == DIV:
                    b, a = stack.pop(), stack.pop()
                    stack.append(a / b)
                elif op == MOD:
                    b, a = stack.pop(), stack.pop()
                    stack.append(a % b)
                elif op == POW:
                    b, a = stack.pop(), stack.pop()
                    stack.append(a**b)
                elif op == FLOOR_DIV:
                    b, a = stack.pop(), stack.pop()
                    stack.append(a // b)
                elif op == NEG:
                    a = stack.pop()
                    stack.append(-a)
                elif op == NOT:
                    a = stack.pop()
                    stack.append(not a)
                elif op == BITAND:
                    b, a = stack.pop(), stack.pop()
                    stack.append(a & b)
                elif op == BITOR:
                    b, a = stack.pop(), stack.pop()
                    stack.append(a | b)
                elif op == BITXOR:
                    b, a = stack.pop(), stack.pop()
                    stack.append(a ^ b)
                elif op == BITNOT:
                    a = stack.pop()
                    stack.append(~a)
                elif op == LSHIFT:
                    b, a = stack.pop(), stack.pop()
                    stack.append(a << b)
                elif op == RSHIFT:
                    b, a = stack.pop(), stack.pop()
                    stack.append(a >> b)

                # ── comparison ──
                elif op == EQ:
                    b, a = stack.pop(), stack.pop()
                    stack.append(a == b)
                elif op == NEQ:
                    b, a = stack.pop(), stack.pop()
                    stack.append(a != b)
                elif op == LT:
                    b, a = stack.pop(), stack.pop()
                    stack.append(a < b)
                elif op == GT:
                    b, a = stack.pop(), stack.pop()
                    stack.append(a > b)
                elif op == LTE:
                    b, a = stack.pop(), stack.pop()
                    stack.append(a <= b)
                elif op == GTE:
                    b, a = stack.pop(), stack.pop()
                    stack.append(a >= b)
                elif op == AND:
                    b, a = stack.pop(), stack.pop()
                    stack.append(a and b)
                elif op == OR:
                    b, a = stack.pop(), stack.pop()
                    stack.append(a or b)
                elif op == IN_OP:
                    b, a = stack.pop(), stack.pop()
                    stack.append(a in b)
                elif op == IS_OP:
                    b, a = stack.pop(), stack.pop()
                    stack.append(a is b)

                # ── jumps ──
                elif op == JUMP:
                    ip = _read_u16()
                elif op == JUMP_IF:
                    cond = stack.pop()
                    if cond:
                        ip = _read_u16()
                    else:
                        ip += 2
                elif op == JUMP_IF_NOT:
                    cond = stack.pop()
                    if not cond:
                        ip = _read_u16()
                    else:
                        ip += 2
                elif op == JUMP_IF_POP:
                    cond = stack[-1]
                    if not cond:
                        ip = _read_u16()
                        stack.pop()
                    else:
                        ip += 2

                # ── calls ──
                elif op == CALL:
                    argc = _read_u8()
                    args = []
                    for _ in range(argc):
                        args.insert(0, stack.pop())
                    fn = stack.pop()
                    stack.append(self._call_value(fn, args))

                elif op == CALL_EX:
                    # fn, args-list, kwargs-dict (star/kwargs aware call)
                    kwargs = dict(stack.pop() or {})
                    args = list(stack.pop() or [])
                    fn = stack.pop()
                    stack.append(self._call_value(fn, args, kwargs))

                elif op == MAKE_FN:
                    idx = _read_u16()
                    fn = all_fns[idx]
                    closure = ExternumClosure(fn, locals_, self, all_fns)
                    stack.append(closure)
                    if self._capture_closures is not None:
                        self._capture_closures.append(closure)
                    self._fns_by_name[fn.name] = fn  # diagnostics: line lookup

                elif op == MAKE_CLASS:
                    idx = _read_u16()
                    base_count = _read_u8()
                    name = constants[idx]
                    bases = [stack.pop() for _ in range(base_count)][::-1]
                    stack.append(ExternumClass(name, {}, bases))

                # ── containers ──
                elif op == MAKE_LIST:
                    count = _read_u16()
                    items = []
                    for _ in range(count):
                        items.insert(0, stack.pop())
                    stack.append(items)
                elif op == MAKE_DICT:
                    count = _read_u16()
                    items = {}
                    for _ in range(count):
                        v, k = stack.pop(), stack.pop()
                        items[k] = v
                    stack.append(items)
                elif op == MAKE_TUPLE:
                    count = _read_u16()
                    items = []
                    for _ in range(count):
                        items.insert(0, stack.pop())
                    stack.append(tuple(items))
                elif op == MAKE_SET:
                    count = _read_u16()
                    items = set()
                    for _ in range(count):
                        items.add(stack.pop())
                    stack.append(items)
                elif op == LIST_APPEND:
                    value = stack.pop()
                    container = stack.pop()
                    container.append(value)
                    stack.append(container)
                elif op == LIST_EXTEND:
                    iterable = stack.pop()
                    container = stack.pop()
                    container.extend(iterable)
                    stack.append(container)
                elif op == SET_ADD:
                    value = stack.pop()
                    container = stack.pop()
                    container.add(value)
                    stack.append(container)
                elif op == DICT_SET:
                    value = stack.pop()
                    key = stack.pop()
                    container = stack.pop()
                    container[key] = value
                    stack.append(container)
                elif op == DICT_UPDATE:
                    mapping = stack.pop()
                    container = stack.pop()
                    container.update(mapping)
                    stack.append(container)
                elif op == LIST_TO_TUPLE:
                    stack.append(tuple(stack.pop()))
                elif op == UNPACK:
                    count = _read_u16()
                    val = stack.pop()
                    for i in range(count):
                        stack.append(val[i] if i < len(val) else None)

                # ── attribute/index access ──
                elif op == GET_ATTR:
                    idx = _read_u16()
                    name = constants[idx]
                    obj = stack.pop()
                    if isinstance(obj, ExternumStruct):
                        stack.append(obj.__getattr__(name))
                    elif isinstance(obj, ExternumEnum):
                        stack.append(getattr(obj, name))
                    elif isinstance(obj, ExternumClass):
                        # `Pokemon.__init__` must resolve to the Externum method,
                        # not Python's own ExternumClass.__init__.
                        found = obj.lookup(name)
                        if found is not None:
                            stack.append(found)
                        elif name == "__name__":
                            stack.append(obj.name)
                        else:
                            stack.append(getattr(obj, name))
                    elif isinstance(obj, dict):
                        # `d['k']` is a subscript; `d.get(...)` / `d.items()`
                        # are attributes. Fall back to getattr for methods.
                        if name in obj:
                            stack.append(obj[name])
                        else:
                            stack.append(getattr(obj, name))
                    else:
                        stack.append(getattr(obj, name))
                elif op == SET_ATTR:
                    idx = _read_u16()
                    name = constants[idx]
                    val = stack.pop()
                    obj = stack.pop()
                    if isinstance(obj, ExternumStruct):
                        obj.__setattr__(name, val)
                    elif isinstance(obj, ExternumInstance):
                        obj.__setattr__(name, val)
                    elif isinstance(obj, ExternumClass):
                        decorators = []
                        if isinstance(val, ExternumClosure):
                            decorators = list(getattr(val.fn, "decorators", []) or [])
                        if any(d == "property" for d in decorators):
                            obj.methods[name] = ExternumProperty(val)
                        elif any(d.endswith(".setter") for d in decorators):
                            prop_name = next(d[: -len(".setter")] for d in decorators if d.endswith(".setter"))
                            prop = obj.lookup(prop_name)
                            if isinstance(prop, ExternumProperty):
                                object.__setattr__(prop, "setter", val)
                            else:
                                obj.methods[name] = val
                        else:
                            obj.methods[name] = val
                    elif isinstance(obj, dict):
                        obj[name] = val
                    else:
                        setattr(obj, name, val)
                elif op == GET_INDEX:
                    idx = stack.pop()
                    obj = stack.pop()
                    stack.append(obj[idx])
                elif op == SLICE:
                    # compiler pushes: obj, start, stop[, step]; None = missing.
                    # operand (u16) = number of pushed values: 3 (no step) or 4.
                    n = _read_u16()
                    if n == 4:
                        step = stack.pop()
                        stop = stack.pop()
                        start = stack.pop()
                        obj = stack.pop()
                        stack.append(obj[start:stop:step])
                    else:
                        stop = stack.pop()
                        start = stack.pop()
                        obj = stack.pop()
                        stack.append(obj[start:stop])
                elif op == SET_INDEX:
                    # compiler pushes (obj, index, value)
                    val = stack.pop()
                    idx = stack.pop()
                    obj = stack.pop()
                    obj[idx] = val
                elif op == DEL_INDEX:
                    idx = stack.pop()
                    obj = stack.pop()
                    del obj[idx]
                elif op == SET_SLICE:
                    # compiler pushes (obj, start, stop, step, value)
                    val = stack.pop()
                    step = stack.pop()
                    stop = stack.pop()
                    start = stack.pop()
                    obj = stack.pop()
                    obj[start:stop:step] = val
                elif op == DEL_ATTR:
                    name = constants[_read_u16()]
                    obj = stack.pop()
                    if isinstance(obj, ExternumInstance):
                        obj.attrs.pop(name, None)
                    elif isinstance(obj, dict):
                        obj.pop(name, None)
                    else:
                        delattr(obj, name)
                elif op == DEL_NAME:
                    name = constants[_read_u16()]
                    if name in locals_:
                        del locals_[name]
                    else:
                        self._globals.pop(name, None)

                # ── loops ──
                elif op == FOR_ITER:
                    target = _read_u16()
                    iterator = stack[-1]
                    if not hasattr(iterator, "__next__"):
                        iterator = iter(iterator)
                        stack[-1] = iterator
                    try:
                        val = next(iterator)
                        stack.append(val)
                    except StopIteration:
                        stack.pop()
                        ip = target
                elif op == LOOP_BREAK:
                    ip = _read_u16()

                # ── exceptions ──
                elif op == TRY_BEGIN:
                    catch_target = _read_u16()
                    catch_stack.append(catch_target)
                    try_depth += 1
                elif op == TRY_END:
                    try_depth = max(0, try_depth - 1)
                    if catch_stack:
                        catch_stack.pop()
                    if try_depth == 0:
                        catch_ip = None
                elif op == RAISE_OP:
                    exc = stack.pop() if stack else RuntimeError("raise")
                    if isinstance(exc, str):
                        exc = RuntimeError(exc)
                    raise exc
                elif op == POP_EXCEPT:
                    try_depth = max(0, try_depth - 1)
                    if catch_stack:
                        catch_stack.pop()
                    if try_depth == 0:
                        catch_ip = None

                # ── basic ──
                elif op == ALLOC:
                    value = stack.pop() if stack else None
                    stack.append(self._heap.alloc(value))
                elif op == FREE:
                    pid = stack.pop()
                    self._heap.free(pid)
                elif op == LOAD_DEREF:
                    pid = stack.pop()
                    stack.append(self._heap.load(pid, 0))
                elif op == STORE_DEREF:
                    # compiler pushes (value, pointer) — pop the pointer first
                    pid = stack.pop()
                    value = stack.pop()
                    self._heap.store(pid, value, 0)

                # ── advanced ──
                elif op == MAKE_STRUCT:
                    name_idx = _read_u16()
                    _field_count = _read_u8()
                    descriptor = constants[name_idx]
                    defaults = ()
                    if isinstance(descriptor, tuple) and len(descriptor) >= 2:
                        name, field_names = descriptor[0], list(descriptor[1])
                        if len(descriptor) >= 3:
                            defaults = tuple(descriptor[2])
                    else:
                        name = descriptor
                        field_names = [f"field{i}" for i in range(_field_count)]

                    def _make_struct_factory(_n=name, _fn=tuple(field_names), _defs=defaults):
                        def _factory(*args, **kwargs):
                            fields = dict(zip(_fn, args))
                            for k, v in kwargs.items():
                                if k not in _fn:
                                    raise ExternumError(f"struct `{_n}` has no field `{k}`")
                                fields[k] = v
                            for i, f in enumerate(_fn):
                                if f not in fields:
                                    fields[f] = _defs[i] if i < len(_defs) else None
                            methods = {k: v for k, v in vars(_factory).items() if not k.startswith("__")}
                            if methods:
                                ExternumStruct._struct_methods[_n] = methods
                            return ExternumStruct(_n, fields)

                        return _factory

                    stack.append(_make_struct_factory())
                elif op == MAKE_ENUM:
                    name_idx = _read_u16()
                    variant_count = _read_u8()
                    descriptor = constants[name_idx]
                    variant_fields = {}
                    if isinstance(descriptor, tuple) and len(descriptor) >= 2:
                        name, variant_names = descriptor[0], list(descriptor[1])
                        if len(descriptor) >= 3 and isinstance(descriptor[2], dict):
                            variant_fields = descriptor[2]
                    else:
                        name, variant_names = descriptor, []
                    # Each variant is a value *and* a constructor (ExternumEnum.__call__).
                    attrs = {
                        v: ExternumEnum(name, v, fields=tuple(variant_fields.get(v, ())))
                        for v in variant_names
                    }
                    attrs["__qualname__"] = name
                    stack.append(type(name, (), attrs))
                elif op == ENUM_VARIANT:
                    variant_idx = _read_u16()
                    variant = constants[variant_idx]
                    data = stack.pop() if stack else None
                    stack.append(ExternumEnum("<enum>", variant, data))
                elif op == ENUM_IS:
                    variant_idx = _read_u16()
                    variant = constants[variant_idx]
                    obj = stack.pop()
                    stack.append(isinstance(obj, ExternumEnum) and obj.variant == variant)
                elif op == ENUM_UNWRAP:
                    obj = stack.pop()
                    stack.append(obj.data if isinstance(obj, ExternumEnum) else obj)

                elif op == PIPE_CALL:
                    # pipe: a |> f  → stack has [a, f], call f(a)
                    # (v4.2: user-defined functions and closures route through the
                    # same dispatch as CALL instead of raising "cannot call".)
                    fn = stack.pop()
                    arg = stack.pop()
                    if isinstance(fn, ExternumClosure):
                        stack.append(self.run_function(fn.fn, [arg], upvalues=fn.upvalues))
                    elif isinstance(fn, BytecodeFunction):
                        stack.append(self.run_function(fn, [arg], fn_obj=fn))
                    elif callable(fn):
                        stack.append(fn(arg))
                    else:
                        raise ExternumError(f"pipe: cannot call {fn!r}")
                elif op == AWAIT_OP:
                    # Simplified: just return the value
                    pass
                elif op == DEFER_PUSH:
                    fn_idx = _read_u16()
                    fn = all_fns[fn_idx]
                    if not self._defer_stack:
                        self._defer_stack.append([])
                    self._defer_stack[-1].append(fn)

                elif op == OPTION_SOME:
                    val = stack.pop()
                    stack.append(ExternumOption(True, val))
                elif op == OPTION_NONE:
                    stack.append(ExternumOption(False, None))
                elif op == RESULT_OK:
                    val = stack.pop()
                    stack.append(ExternumResult(True, val))
                elif op == RESULT_ERR:
                    val = stack.pop()
                    stack.append(ExternumResult(False, val))

                # ── intrinsics ──
                elif op == INTRINSIC:
                    code = _read_u16()
                    argc = _read_u8()
                    args = []
                    for _ in range(argc):
                        args.insert(0, stack.pop())
                    stack.append(self._call_intrinsic(code, args))

                elif op == INTRINSIC_EX:
                    code = _read_u16()
                    argc = _read_u8()
                    nkw = _read_u8()
                    kwargs = {}
                    for _ in range(nkw):
                        value = stack.pop()
                        key = stack.pop()
                        kwargs[key] = value
                    args = []
                    for _ in range(argc):
                        args.insert(0, stack.pop())
                    stack.append(self._call_intrinsic(code, args, kwargs))

                elif op == ASSERT_EQ:
                    val = stack.pop()
                    if not val:
                        raise AssertionError(f"assertion failed: {val!r}")

                elif op == BASH_EXEC:
                    import subprocess

                    code_idx = _read_u16()
                    code = constants[code_idx]
                    # Keep the child's output in source order relative to the
                    # VM's buffered print output.
                    try:
                        self._stdout.flush()
                    except Exception:
                        pass
                    # Externum's Bash blocks are an intentional language
                    # feature; the command is authored source, not user input.
                    subprocess.run(code, shell=True)  # noqa: S602  # nosec B602
                elif op == PANIC:
                    msg = stack.pop() if stack else "panic"
                    raise ExternumError(f"panic: {msg}")
                elif op == UNREACHABLE:
                    raise ExternumError("reached unreachable code")
                elif op == TRACE_OP:
                    val = stack.pop()
                    self._stderr.write(f"[TRACE] {val!r}\n")
                elif op == DBG_OP:
                    val = stack.pop()
                    self._stderr.write(f"[DBG] {val!r} = {val!r}\n")
                    stack.append(val)

                elif op == IMPORT:
                    name_idx = _read_u16()
                    import_str = constants[name_idx]

                    # Parse: 'import X', 'import X, Y, Z', 'from X import Y', 'from X import Y as Z'
                    def _import_to_target(mod_name):
                        """Import a module and return (short_name, module_object)."""
                        mod_obj = self._vm_import(mod_name.strip())
                        return mod_name.strip().split(".")[0], mod_obj

                    def _store(name, val):
                        if fn_name != "<module>":
                            locals_[name] = val
                        else:
                            self._globals[name] = val

                    if import_str.startswith("import "):
                        raw = import_str[7:].strip()
                        # Handle comma-separated: import os, sys, json
                        for item in raw.split(","):
                            item = item.strip()
                            if not item:
                                continue
                            alias = None
                            if " as " in item:
                                item, alias = item.split(" as ", 1)
                                item, alias = item.strip(), alias.strip()
                            short, mod_obj = _import_to_target(item)
                            _store(alias or short, mod_obj)
                    elif import_str.startswith("from "):
                        rest = import_str[5:].strip()
                        parts = rest.split(" import ")
                        mod_name = parts[0].strip()
                        imports = parts[1].strip() if len(parts) > 1 else ""
                        mod_obj = self._vm_import(mod_name)
                        for imp in imports.split(","):
                            imp = imp.strip()
                            if " as " in imp:
                                real, alias = imp.split(" as ")
                                _store(alias.strip(), getattr(mod_obj, real.strip()))
                            else:
                                _store(imp, getattr(mod_obj, imp))

                else:
                    self._current_ip = ip
                    raise ExternumError(f"unknown opcode: 0x{op:02x} at ip={ip}")

                self._current_ip = ip
            except Exception as exc:
                # try/except support: a Python-level error (arithmetic, index,
                # attribute, ...) inside a TRY_BEGIN block must unwind to the
                # handler instead of killing the VM. Matches Externum-level
                # RAISE_OP semantics (which raised straight through before).
                if catch_stack:
                    stack.clear()
                    try_depth -= 1
                    target = catch_stack.pop()
                    self._current_ip = target
                    ip = target
                    # Push the exception object so `except ... as e` can bind it
                    # and type filters (`except ValueError:`) can match on it.
                    stack.append(exc)
                    continue
                raise
        return stack.pop() if stack else None

    # ── intrinsics ──────────────────────────────────────────────────
    def error_location(self) -> tuple[int, int]:
        """Best-known (line, col) of the failure, from line tables.
        Returns (0, 0) when no mapping is available.

        After an exception unwinds nested run_function() calls, _current_fn
        is the outermost frame; the failing function is usually the *last*
        closure called from that frame. We map the failing call site's line
        first; if the call itself is at that line, we're done — otherwise we
        fall back to the module table.
        """
        from .diagnostics import SourceMap

        ip = self._current_ip
        # 1) Innermost function frame still recorded (error in top-level fn).
        if self._current_fn is not None and self._current_fn.line_table:
            return SourceMap(self._current_fn.line_table).line_at(max(0, ip - 4)), 1
        # 2) Error unwound from a called function: report the call site line.
        if self._current_module is not None and self._current_module.line_table:
            call_line = SourceMap(self._current_module.line_table).line_at(max(0, ip - 4))
            if call_line:
                return call_line, 1
        return 0, 0

    def _call_intrinsic(self, code: int, args: list, kwargs: dict = None) -> Any:
        kwargs = kwargs or {}
        if code == 0:
            return self._builtin_print(*args, **kwargs)
        elif code == 1:
            return self._builtin_len(*args)
        elif code == 2:
            return self._builtin_str(*args)
        elif code == 3:
            return self._builtin_int(*args)
        elif code == 4:
            return self._builtin_float(*args)
        elif code == 5:
            return self._builtin_range(*args)
        elif code == 6:
            return self._builtin_type(*args)
        elif code == 7:
            return self._builtin_input(*args)
        elif code == 8:
            return self._builtin_open(*args)
        elif code == 10:
            return self._builtin_alloc(*args)
        elif code == 11:
            return self._builtin_free(*args)
        elif code == 12:
            return self._builtin_addr(*args)
        elif code == 13:
            return self._builtin_sizeof(*args)
        elif code == 14:
            return self._builtin_chan(*args)
        elif code == 15:
            return self._builtin_send(*args)
        elif code == 16:
            return self._builtin_recv(*args)
        elif code == 17:
            return self._builtin_spawn(*args)
        elif code == 20:
            return self._builtin_panic(*args)
        elif code == 21:
            return self._builtin_dbg(*args)
        elif code == 22:
            return self._builtin_trace(*args)
        elif code == 23:
            return self._builtin_assert_eq(*args)
        # Algebraic type intrinsics
        elif code == 30:  # Result
            return type(
                "Result",
                (),
                {
                    "Ok": staticmethod(lambda v: ExternumResult(True, v)),
                    "Err": staticmethod(lambda v: ExternumResult(False, v)),
                },
            )
        elif code == 31:  # Option
            return type(
                "Option",
                (),
                {
                    "Some": staticmethod(lambda v: ExternumOption(True, v)),
                    "None": staticmethod(lambda: ExternumOption(False, None)),
                },
            )
        elif code == 32:  # Ok
            return ExternumResult(True, args[0] if args else None)
        elif code == 33:  # Err
            return ExternumResult(False, args[0] if args else None)
        elif code == 34:  # Some
            return ExternumOption(True, args[0] if args else None)
        elif code == 35:  # Option.None
            return ExternumOption(False, None)
        elif code == 40:
            return self._builtin_sorted(*args, **kwargs)
        elif code == 41:
            return self._builtin_enumerate(*args)
        elif code == 42:
            return self._builtin_zip(*args)
        elif code == 43:
            return self._builtin_reversed(*args)
        elif code == 44:
            return self._builtin_min(*args, **kwargs)
        elif code == 45:
            return self._builtin_max(*args, **kwargs)
        elif code == 46:
            return self._builtin_sum(*args, **kwargs)
        elif code == 47:
            return self._builtin_abs(*args)
        elif code == 48:
            return self._builtin_round(*args)
        elif code == 49:
            return self._builtin_chr(*args)
        elif code == 50:
            return self._builtin_ord(*args)
        elif code == 51:
            return self._builtin_hex(*args)
        elif code == 52:
            return self._builtin_oct(*args)
        elif code == 53:
            return self._builtin_bin(*args)
        elif code == 54:
            return self._builtin_hash(*args)
        elif code == 55:
            return self._builtin_isinstance(*args)
        elif code == 56:
            return self._builtin_repr(*args)
        elif code == 57:
            return self._builtin_id(*args)
        elif code == 58:  # super()
            inst = self._instance_stack[-1] if self._instance_stack else None
            return ExternumSuper(inst)
        # Terminal intrinsics (codes 60-74)
        elif code == 60:
            return self._builtin_term_init(*args)
        elif code == 61:
            return self._builtin_term_cleanup(*args)
        elif code == 62:
            return self._builtin_term_clear(*args)
        elif code == 63:
            return self._builtin_term_refresh(*args)
        elif code == 64:
            return self._builtin_term_size(*args)
        elif code == 65:
            return self._builtin_term_move(*args)
        elif code == 66:
            return self._builtin_term_write(*args)
        elif code == 67:
            return self._builtin_term_color(*args)
        elif code == 68:
            return self._builtin_term_getkey(*args)
        elif code == 69:
            return self._builtin_term_addstr(*args)
        elif code == 70:
            return self._builtin_term_border(*args)
        elif code == 71:
            return self._builtin_term_hline(*args)
        elif code == 72:
            return self._builtin_term_vline(*args)
        elif code == 73:
            return self._builtin_term_getstr(*args)
        elif code == 74:
            return self._builtin_term_attr(*args)
        elif code == 75:
            return self._builtin_any(*args)
        elif code == 76:
            return self._builtin_all(*args)
        elif code == 77:
            return self._builtin_map(*args)
        elif code == 78:
            return self._builtin_filter(*args)
        elif code == 79:
            return self._builtin_divmod(*args)
        elif code == 80:
            return self._builtin_pow(*args)
        elif code == 81:
            return self._builtin_iter(*args)
        raise ExternumError(f"unknown intrinsic: {code}")

    # ── builtins ────────────────────────────────────────────────────
    def _builtin_print(self, *args, **kwargs):
        sep = kwargs.get("sep", " ")
        end = kwargs.get("end", "\n")
        text = sep.join(str(a) for a in args) + end
        self._stdout.write(text)

    def _builtin_input(self, prompt=""):
        self._stdout.write(str(prompt))
        self._stdout.flush()
        return self._stdout.readline().rstrip("\n")

    def _builtin_len(self, obj):
        return len(obj)

    def _builtin_str(self, obj=""):
        return str(obj)

    def _builtin_int(self, obj=0, base=10):
        if isinstance(obj, str):
            return int(obj, base)
        return int(obj)

    def _builtin_float(self, obj=0.0):
        return float(obj)

    def _builtin_bool(self, obj=False):
        return bool(obj)

    def _builtin_list(self, *args):
        if args and hasattr(args[0], "__iter__"):
            return list(args[0])
        return list(args)

    def _builtin_dict(self, *args, **kwargs):
        return dict(*args, **kwargs) if args else {}

    def _builtin_tuple(self, *args):
        if len(args) == 1 and hasattr(args[0], "__iter__"):
            return tuple(args[0])
        return tuple(args)

    def _builtin_set(self, *args):
        if args and hasattr(args[0], "__iter__"):
            return set(args[0])
        return set(args)

    def _builtin_range(self, *args):
        return iter(range(*args))

    def _builtin_type(self, obj):
        return _TypeName(type(obj).__name__)

    def _builtin_any(self, iterable):
        return any(iterable)

    def _builtin_all(self, iterable):
        return all(iterable)

    def _builtin_map(self, fn, *iterables):
        return list(map(fn, *iterables))

    def _builtin_filter(self, fn, iterable):
        return list(filter(fn, iterable))

    def _builtin_divmod(self, a, b):
        return divmod(a, b)

    def _builtin_pow(self, a, b, mod=None):
        return pow(a, b) if mod is None else pow(a, b, mod)

    def _builtin_iter(self, obj, sentinel=None):
        return iter(obj) if sentinel is None else iter(obj, sentinel)

    def _builtin_isinstance(self, obj, cls):
        if isinstance(cls, ExternumClass):
            if not isinstance(obj, ExternumInstance):
                return False
            current = object.__getattribute__(obj, "_cls")
            seen = set()
            while isinstance(current, ExternumClass) and id(current) not in seen:
                if current is cls:
                    return True
                seen.add(id(current))
                bases = getattr(current, "bases", [])
                current = bases[0] if bases else None
            return False
        type_map = {
            "int": int,
            "float": float,
            "str": str,
            "bool": bool,
            "list": list,
            "dict": dict,
            "tuple": tuple,
            "set": set,
            self._builtin_int: int,
            self._builtin_float: float,
            self._builtin_str: str,
            self._builtin_bool: bool,
            self._builtin_list: list,
            self._builtin_dict: dict,
            self._builtin_tuple: tuple,
            self._builtin_set: set,
        }
        if isinstance(cls, str):
            cls = type_map.get(cls, object)
        elif callable(cls):
            cls = type_map.get(cls, cls)
        return isinstance(obj, cls)

    def _builtin_repr(self, obj):
        return repr(obj)

    def _builtin_id(self, obj):
        return id(obj)

    def _builtin_hash(self, obj):
        return hash(obj)

    def _builtin_min(self, *args, **kwargs):
        return min(*args, **kwargs) if args else 0

    def _builtin_max(self, *args, **kwargs):
        return max(*args, **kwargs) if args else 0

    def _builtin_sum(self, *args, **kwargs):
        if len(args) == 1 and hasattr(args[0], "__iter__"):
            return sum(args[0], **kwargs)
        return sum(args)

    def _builtin_abs(self, obj):
        return abs(obj)

    def _builtin_round(self, obj, ndigits=None):
        if ndigits is not None:
            return round(obj, ndigits)
        return round(obj)

    def _builtin_sorted(self, *args, **kwargs):
        if args and hasattr(args[0], "__iter__"):
            return sorted(args[0], **kwargs)
        return sorted(args, **kwargs)

    def _builtin_enumerate(self, *args):
        return iter(enumerate(*args))

    def _builtin_zip(self, *args):
        return iter(zip(*args))

    def _builtin_reversed(self, seq):
        return iter(reversed(seq))

    def _builtin_chr(self, code):
        return chr(code)

    def _builtin_ord(self, char):
        return ord(char)

    def _builtin_hex(self, obj):
        return hex(obj)

    def _builtin_oct(self, obj):
        return oct(obj)

    def _builtin_bin(self, obj):
        return bin(obj)

    def _builtin_open(self, *args, **kwargs):
        return open(*args, **kwargs)

    def _builtin_format(self, value, fmt=""):
        return format(value, fmt)

    def _builtin_alloc(self, value=None, count=1):
        return self._heap.alloc(value, count)

    def _builtin_free(self, pid):
        self._heap.free(pid)

    def _builtin_addr(self, value):
        return self._heap.addr(value)

    def _builtin_sizeof(self, type_name):
        sizes = {"Int": 8, "Float": 8, "Str": 16, "Bool": 1, "Ptr": 8}
        return sizes.get(str(type_name), 8)

    def _builtin_chan(self):
        ch_id = next(self._thread_counter)
        self._channels[ch_id] = queue.Queue()
        return ch_id

    def _builtin_send(self, ch, value):
        if ch in self._channels:
            self._channels[ch].put(value)

    def _builtin_recv(self, ch):
        if ch in self._channels:
            return self._channels[ch].get()
        return None

    def _builtin_spawn(self, fn):
        if callable(fn):
            t = threading.Thread(target=fn, daemon=True)
            t.start()
            return t
        return None

    def _builtin_panic(self, msg="panic"):
        raise ExternumError(f"panic: {msg}")

    def _builtin_dbg(self, value):
        self._stderr.write(f"[DBG] {value!r}\n")
        return value

    def _builtin_trace(self, value):
        self._stderr.write(f"[TRACE] {value!r}\n")
        return value

    def _builtin_assert_eq(self, a, b):
        if a != b:
            raise AssertionError(f"assert_eq failed: {a!r} != {b!r}")
        return True

    # ── terminal builtins (curses wrapper) ────────────────────────
    _curses_screen = None

    def _get_curses(self):
        """Lazy import of curses module."""
        try:
            import curses

            return curses
        except ImportError:
            raise ExternumError("curses module not available")

    def _builtin_term_init(self):
        """Initialize curses and return screen."""
        curses = self._get_curses()
        screen = curses.initscr()
        curses.noecho()
        curses.cbreak()
        curses.start_color()
        curses.use_default_colors()
        screen.keypad(True)
        screen.nodelay(False)
        screen.scrollok(True)
        # Default color pairs
        curses.init_pair(1, curses.COLOR_WHITE, curses.COLOR_BLUE)  # status bar
        curses.init_pair(2, curses.COLOR_GREEN, -1)  # syntax: keyword
        curses.init_pair(3, curses.COLOR_CYAN, -1)  # syntax: string
        curses.init_pair(4, curses.COLOR_YELLOW, -1)  # syntax: comment
        curses.init_pair(5, curses.COLOR_RED, -1)  # syntax: error
        curses.init_pair(6, curses.COLOR_MAGENTA, -1)  # syntax: number
        curses.init_pair(7, curses.COLOR_BLACK, curses.COLOR_GREEN)  # mode indicator
        curses.init_pair(8, curses.COLOR_WHITE, curses.COLOR_RED)  # error bar
        curses.init_pair(9, curses.COLOR_BLACK, curses.COLOR_YELLOW)  # warning
        curses.init_pair(10, curses.COLOR_BLACK, curses.COLOR_CYAN)  # info
        self._curses_screen = screen
        return screen

    def _builtin_term_cleanup(self):
        """Restore terminal."""
        curses = self._get_curses()
        if self._curses_screen:
            self._curses_screen.keypad(False)
            curses.nocbreak()
            curses.echo()
            curses.endwin()
            self._curses_screen = None

    def _builtin_term_clear(self):
        """Clear the screen."""
        if self._curses_screen:
            self._curses_screen.clear()

    def _builtin_term_refresh(self):
        """Refresh the screen."""
        if self._curses_screen:
            self._curses_screen.refresh()

    def _builtin_term_size(self):
        """Return [rows, cols]."""
        curses = self._get_curses()
        if self._curses_screen:
            h, w = self._curses_screen.getmaxyx()
            return [h, w]
        return [24, 80]

    def _builtin_term_move(self, row, col):
        """Move cursor to (row, col)."""
        curses = self._get_curses()
        if self._curses_screen:
            h, w = self._curses_screen.getmaxyx()
            row = max(0, min(row, h - 1))
            col = max(0, min(col, w - 1))
            self._curses_screen.move(row, col)

    def _builtin_term_write(self, text):
        """Write text at current cursor position."""
        if self._curses_screen:
            try:
                self._curses_screen.addstr(str(text))
            except Exception:
                pass  # write at bottom-right corner

    def _builtin_term_addstr(self, row, col, text, attr=0):
        """Write text at specific position with optional attribute."""
        curses = self._get_curses()
        if self._curses_screen:
            h, w = self._curses_screen.getmaxyx()
            row = max(0, min(row, h - 1))
            col = max(0, min(col, w - 1))
            try:
                if attr:
                    self._curses_screen.addstr(row, col, str(text), attr)
                else:
                    self._curses_screen.addstr(row, col, str(text))
            except Exception:
                pass

    def _builtin_term_color(self, fg, bg=-1):
        """Return curses attribute for color pair."""
        curses = self._get_curses()
        curses.init_pair(100, fg, bg)
        return curses.color_pair(100)

    def _builtin_term_attr(self, pair_id, bold=False, underline=False, reverse=False):
        """Build a combined attribute from pair + flags."""
        curses = self._get_curses()
        attr = curses.color_pair(pair_id)
        if bold:
            attr |= curses.A_BOLD
        if underline:
            attr |= curses.A_UNDERLINE
        if reverse:
            attr |= curses.A_REVERSE
        return attr

    def _builtin_term_getkey(self):
        """Blocking key read. Returns int keycode."""
        curses = self._get_curses()
        if self._curses_screen:
            key = self._curses_screen.getch()
            # Map curses special keys to Externum key constants
            key_map = {
                curses.KEY_UP: -1,
                curses.KEY_DOWN: -2,
                curses.KEY_LEFT: -3,
                curses.KEY_RIGHT: -4,
                curses.KEY_HOME: -5,
                curses.KEY_END: -6,
                curses.KEY_PPAGE: -7,
                curses.KEY_NPAGE: -8,
                curses.KEY_DC: -9,
                curses.KEY_BACKSPACE: 127,
            }
            return key_map.get(key, key)
        return -1

    def _builtin_term_border(self, chars=None):
        """Draw a border around the screen."""
        curses = self._get_curses()
        if self._curses_screen:
            if chars:
                self._curses_screen.border(*chars) if isinstance(chars, (list, tuple)) and len(
                    chars
                ) >= 8 else self._curses_screen.border()
            else:
                self._curses_screen.border()

    def _builtin_term_hline(self, row, col, char, length):
        """Draw horizontal line."""
        curses = self._get_curses()
        if self._curses_screen:
            try:
                self._curses_screen.hline(row, col, ord(char) if isinstance(char, str) else char, length)
            except Exception:
                pass

    def _builtin_term_vline(self, row, col, char, length):
        """Draw vertical line."""
        curses = self._get_curses()
        if self._curses_screen:
            try:
                self._curses_screen.vline(row, col, ord(char) if isinstance(char, str) else char, length)
            except Exception:
                pass

    def _builtin_term_getstr(self, prompt=""):
        """Read a string with prompt (line input)."""
        curses = self._get_curses()
        if self._curses_screen:
            curses.echo()
            self._curses_screen.addstr(prompt)
            try:
                result = self._curses_screen.getstr().decode("utf-8", errors="replace")
            except Exception:
                result = ""
            curses.noecho()
            return result
        return ""
