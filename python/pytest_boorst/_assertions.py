"""Guarded native AST assertion rewriting and location batching for pytest."""

import _imp
import ast
import builtins
import collections
import fnmatch
import gc
import hashlib
import importlib
import importlib.util
import inspect
import itertools
import marshal
import os
import stat
import struct
import sys
import textwrap
import threading
import warnings
from collections import defaultdict, deque
from pathlib import Path

try:
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None
from types import (
    BuiltinFunctionType,
    CodeType,
    FunctionType,
    GetSetDescriptorType,
    MethodDescriptorType,
    WrapperDescriptorType,
)

import _pytest.config as config_module
import pytest
from _pytest.assertion import rewrite
from _pytest.config import Config
from _pytest.config.argparsing import Parser

from . import _assertion_fingerprints as fingerprints
from ._assertion_schema import MISSING, SPECIALS, schemas
from .plugin import _same_code

_COVERAGE_ID = getattr(getattr(sys, "monitoring", None), "COVERAGE_ID", 1)
_PY_START = getattr(
    getattr(getattr(sys, "monitoring", None), "events", None), "PY_START", 1
)
MIN_EPHEMERAL_COLD_FILES = 16
MAX_PREWARM_FILES = 4096


def _valid_ephemeral_dir(path):
    if (
        fcntl is None
        or not sys.dont_write_bytecode
        or type(path) is not str
        or not hasattr(os, "getuid")
    ):
        return False
    try:
        info = os.lstat(path)
    except OSError:
        return False
    return (
        stat.S_ISDIR(info.st_mode)
        and (info.st_mode & 0o077) == 0
        and info.st_uid == os.getuid()
    )


def make_plan(native):
    rows, assert_type, field_maps = schemas()
    return native.location_plan(
        rows,
        (
            str,
            bytes,
            int,
            float,
            complex,
            bool,
            tuple,
            frozenset,
            type(None),
            type(Ellipsis),
        ),
        assert_type,
        field_maps,
    )


def _child_code(code, name):
    return next(
        value
        for value in code.co_consts
        if type(value) is CodeType and value.co_name == name
    )


def _compiled_module(module, digest):
    source = inspect.getsource(module)
    if hashlib.sha256(source.encode()).hexdigest() != digest:
        raise ValueError("unrecognized assertion implementation")
    return source, compile(
        source,
        "<verified assertion source>",
        "exec",
        dont_inherit=True,
        optimize=sys.flags.optimize,
    )


def _plain_builtin(value, name):
    return (
        type(value) is BuiltinFunctionType
        and value.__module__ == "builtins"
        and value.__name__ == name
    ) or (
        type(value) is type
        and value.__module__ == "builtins"
        and value.__name__ == name
    )


def _native_counter(value):
    if (
        type(value) is not type
        or value.__module__ != "itertools"
        or value.__name__ != "count"
    ):
        return False
    next_method = vars(value).get("__next__")
    return (
        type(next_method) is WrapperDescriptorType
        and next_method.__objclass__ is value
        and next_method.__name__ == "__next__"
    )


def _native_defaultdict(value):
    if (
        type(value) is not type
        or value.__module__ != "collections"
        or value.__name__ != "defaultdict"
    ):
        return False
    missing = vars(value).get("__missing__")
    return (
        type(missing) is MethodDescriptorType
        and missing.__objclass__ is value
        and missing.__name__ == "__missing__"
    )


def _native_deque(value):
    if (
        type(value) is not type
        or value.__module__ != "collections"
        or value.__name__ != "deque"
    ):
        return False
    for method_name in ("popleft", "extend"):
        descriptor = vars(value).get(method_name)
        if (
            type(descriptor) is not MethodDescriptorType
            or descriptor.__objclass__ is not value
            or descriptor.__name__ != method_name
        ):
            return False
    return True


def _initial_monitored_codes():
    rewriter_type = getattr(rewrite, "AssertionRewriter", object)
    candidates = (
        vars(rewrite).get("_rewrite_test"),
        vars(getattr(rewrite, "AssertionRewritingHook", object)).get("exec_module"),
        vars(ast).get("parse"),
        vars(ast).get("copy_location"),
        vars(rewrite).get("traverse_node"),
        vars(rewriter_type).get("visit_Assert"),
        vars(rewriter_type).get("run"),
    )
    return tuple(
        code
        for fn in candidates
        if type(fn) is FunctionType and type(code := fn.__code__) is CodeType
    )


def _unobserved_monitoring(codes=()):
    for tool in range(6):
        name = sys.monitoring.get_tool(tool)
        if name is None:
            continue
        if tool != _COVERAGE_ID or name != "coverage.py":
            return False
        if sys.monitoring.get_events(tool) & ~_PY_START:
            return False
        if any(sys.monitoring.get_local_events(tool, code) != 0 for code in codes):
            return False
    return True


def _observed_runtime(codes=()):
    return (
        bool(sys.gettrace())
        or bool(sys.getprofile())
        or bool(gc.callbacks)
        or not _unobserved_monitoring(codes)
    )


def _plain_defaults(actual, expected):
    if actual is expected:
        return True
    if type(actual) is not type(expected) or type(actual) not in (tuple, dict):
        return False
    if type(actual) is dict:
        if (
            any(type(key) is not str for key in actual)
            or actual.keys() != expected.keys()
        ):
            return False
        pairs = ((actual[key], expected[key]) for key in expected)
    else:
        if len(actual) != len(expected):
            return False
        pairs = zip(actual, expected, strict=True)
    return all(
        type(value) is type(pristine)
        and type(value) in (str, int, bool, type(None))
        and value == pristine
        for value, pristine in pairs
    )


def _function_guard(function, expected_code, defaults=None, kwdefaults=None):
    if (
        type(function) is not FunctionType
        or hasattr(function, "__wrapped__")
        or not _same_code(function.__code__, expected_code)
        or not _plain_defaults(function.__defaults__, defaults)
        or not _plain_defaults(function.__kwdefaults__, kwdefaults)
    ):
        raise ValueError("modified assertion function")
    if function.__closure__:
        if (
            function.__code__.co_freevars != ("__class__",)
            or function.__closure__[0].cell_contents is not rewrite.AssertionRewriter
        ):
            raise ValueError("modified assertion closure")
    globals_checks = []
    for name in function.__code__.co_names:
        namespace = function.__globals__
        builtin_namespace = function.__builtins__
        if name in vars(builtins) and not name.startswith("__"):
            value = vars(builtins)[name]
            if not _plain_builtin(value, name):
                raise ValueError("modified assertion builtin")
            if (
                namespace.get(name, value) is not value
                or builtin_namespace.get(name) is not value
            ):
                raise ValueError("shadowed assertion builtin")
            globals_checks.append((builtin_namespace, name, True, value))
        globals_checks.append((namespace, name, name in namespace, namespace.get(name)))
    return (
        function,
        function.__code__,
        function.__defaults__,
        dict(function.__kwdefaults__) if function.__kwdefaults__ else None,
        function.__globals__,
        function.__builtins__,
        tuple(globals_checks),
    )


def _unchanged_function(check):
    (
        function,
        code,
        defaults,
        kwdefaults,
        namespace,
        builtin_namespace,
        globals_checks,
    ) = check
    if (
        function.__code__ is not code
        or function.__defaults__ is not defaults
        or not _plain_defaults(function.__kwdefaults__, kwdefaults)
        or function.__globals__ is not namespace
        or function.__builtins__ is not builtin_namespace
    ):
        return False
    return all(
        (name in owner) == present and owner.get(name) is value
        for owner, name, present, value in globals_checks
    )


def _operator_map(value, expected):
    if type(value) is not dict or len(value) != len(expected):
        return False
    return all(
        type(symbol) is str and key is vars(ast).get(name) and symbol == expected_symbol
        for (key, symbol), (name, expected_symbol) in zip(
            value.items(), expected, strict=True
        )
    )


def _class_guard(cls, keys):
    if type(cls) is not type or tuple(vars(cls)) != keys:
        raise ValueError("modified assertion class")
    return cls, cls.__mro__, tuple(vars(cls).items())


def _unchanged_class(check):
    cls, mro, items = check
    return (
        cls.__mro__ is mro
        and len(vars(cls)) == len(items)
        and all(vars(cls).get(name, MISSING) is value for name, value in items)
    )


def _lookup_checks(cls, fields):
    if type(cls) is not type or cls.__bases__ != (object,):
        raise ValueError("modified config inheritance")
    checks = []
    for owner in cls.__mro__:
        own = vars(owner)
        for key in (
            "__getattribute__",
            "__getattr__",
            "__dict__",
            "__class__",
        ) + fields:
            value = own.get(key, MISSING)
            if value is not MISSING:
                descriptor_type = (
                    WrapperDescriptorType
                    if key == "__getattribute__"
                    else GetSetDescriptorType
                )
                if (
                    key not in ("__getattribute__", "__dict__", "__class__")
                    or type(value) is not descriptor_type
                    or value.__objclass__ is not owner
                    or value.__name__ != key
                ):
                    raise ValueError("modified config lookup")
            checks.append((own, key, value))
    return checks


def _cached_config(config):
    if config is None:
        return True
    if type(config) is not Config:
        return False
    contents = vars(config)
    if "getini" in contents:
        return False
    cache, parser = contents.get("_inicache"), contents.get("_parser")
    if (
        type(cache) is not dict
        or any(type(key) is not str for key in cache)
        or type(parser) is not Parser
    ):
        return False
    aliases = vars(parser).get("_ini_aliases")
    if type(aliases) is not dict or any(
        type(key) is not str or type(value) is not str for key, value in aliases.items()
    ):
        return False
    name = "enable_assertion_pass_hook"
    return aliases.get(name, name) == name and cache.get(name) is False


class Controller:
    def __init__(self, state=None):
        self.active = False
        self.reason = "unsupported assertion runtime"
        self.original = self.replacement = None
        self.counts = dict(
            attempted=0,
            accepted=0,
            guard_fallback=0,
            native_fallback=0,
            assertions=0,
            cache_hits=0,
        )
        self.state = state
        self.prewarm = None

    def stats(self):
        return dict(active=self.active, reason=self.reason, **self.counts)

    def _report(self):
        if self.state is not None:
            self.state.update(
                status="active" if self.active else "fallback",
                reason=self.reason,
                native_batches=self.counts["accepted"],
                assertions=self.counts["assertions"],
                fallback_batches=self.counts["guard_fallback"]
                + self.counts["native_fallback"],
                cache_hits=self.counts["cache_hits"],
            )

    def restore(self):
        if (
            self.replacement is not None
            and vars(rewrite).get("_rewrite_test") is self.replacement
        ):
            rewrite._rewrite_test = self.original
        self.active = False


def install_native(native, config=None, *, state=None):
    controller = Controller(state)
    spec = (
        fingerprints.VERSIONS.get(pytest.__version__)
        if sys.implementation.name == "cpython" and sys.version_info[:2] == (3, 14)
        else None
    )
    if (
        spec is None
        or not sys._is_gil_enabled()
        or _observed_runtime(_initial_monitored_codes())
    ):
        controller._report()
        return controller
    try:
        if not _plain_builtin(builtins.compile, "compile"):
            raise ValueError("modified parser compiler")
        plan = make_plan(native)
        if (
            not callable(getattr(plan, "valid_classes", None))
            or not callable(getattr(plan, "fill_batches", None))
            or not callable(getattr(plan, "rewrite_module", None))
        ):
            raise ValueError("assertion native helper unavailable")
        rewrite_source, rewrite_code = _compiled_module(rewrite, spec["rewrite_sha256"])
        _, ast_code = _compiled_module(ast, fingerprints.AST_SHA256)
        rewriter_type = rewrite.AssertionRewriter
        class_code = _child_code(rewrite_code, "AssertionRewriter")
        visitor_code = _child_code(ast_code, "NodeVisitor")
        class_checks = [
            _class_guard(rewriter_type, spec["rewriter_keys"]),
            _class_guard(ast.NodeVisitor, fingerprints.VISITOR_KEYS),
        ]
        if rewriter_type.__bases__ != (
            ast.NodeVisitor,
        ) or ast.NodeVisitor.__bases__ != (object,):
            raise ValueError("modified assertion inheritance")
        if spec["sentinel"]:
            class_checks.append(
                _class_guard(rewrite.Sentinel, fingerprints.SENTINEL_KEYS)
            )
            if type(rewrite._SCOPE_END_MARKER) is not rewrite.Sentinel or vars(
                rewrite._SCOPE_END_MARKER
            ):
                raise ValueError("modified assertion sentinel")
        elif "Sentinel" in vars(rewrite) or "_SCOPE_END_MARKER" in vars(rewrite):
            raise ValueError("modified assertion sentinel")
        functions = []
        bindings = []

        def bind(owner, name, code, defaults=None, kwdefaults=None):
            value = vars(owner)[name]
            function = value.__func__ if type(value) is staticmethod else value
            namespace = vars(
                ast
                if owner is ast or owner is ast.NodeVisitor
                else config_module
                if owner is Config
                else importlib.util
                if owner is importlib.util
                else rewrite
            )
            if (
                type(function) is not FunctionType
                or function.__globals__ is not namespace
                or function.__builtins__ is not vars(builtins)
            ):
                raise ValueError("modified assertion namespace")
            functions.append(_function_guard(function, code, defaults, kwdefaults))
            bindings.append((owner, name, value))

        for name, value in vars(rewriter_type).items():
            if type(value) in (FunctionType, staticmethod):
                bind(rewriter_type, name, _child_code(class_code, name))
        for name in ("visit", "generic_visit"):
            bind(ast.NodeVisitor, name, _child_code(visitor_code, name))
        ast_helpers = ("iter_fields", "iter_child_nodes", "copy_location") + (
            ("walk",) if spec["source_hash"] else ()
        )
        for name in ast_helpers:
            bind(ast, name, _child_code(ast_code, name))
        bind(
            ast,
            "parse",
            _child_code(ast_code, "parse"),
            ("<unknown>", "exec"),
            dict(type_comments=False, feature_version=None, optimize=-1),
        )
        rewrite_helpers = ("_rewrite_test", "traverse_node") + (
            ("_walrus_targets",) if spec["source_hash"] else ()
        )
        for name in rewrite_helpers:
            bind(rewrite, name, _child_code(rewrite_code, name))
        bind(
            rewrite,
            "rewrite_asserts",
            _child_code(rewrite_code, "rewrite_asserts"),
            (None, None),
        )
        config_checks = []
        if config is not None:
            config_source = inspect.getsource(config_module)
            if (
                hashlib.sha256(config_source.encode()).hexdigest()
                != spec["config_sha256"]
            ):
                raise ValueError("unrecognized config implementation")
            getini_source = inspect.getsource(Config.getini)
            if getini_source not in config_source:
                raise ValueError("unrecognized config method")
            config_code = compile(
                "from __future__ import annotations\nclass Config:\n" + getini_source,
                "<verified config source>",
                "exec",
                dont_inherit=True,
                optimize=sys.flags.optimize,
            )
            config_class_code = _child_code(config_code, "Config")
            bind(Config, "getini", _child_code(config_class_code, "getini"))
            config_checks.extend(_lookup_checks(Config, ("_parser", "_inicache")))
            config_checks.extend(_lookup_checks(Parser, ("_ini_aliases",)))
            if any(
                name in vars(Config)
                for name in SPECIALS
                if name not in ("__dict__", "__init__")
            ):
                raise ValueError("modified config lookup")
        modules = [
            (rewrite, "ast", ast),
            (rewrite, "itertools", itertools),
            (rewrite, "Config", Config),
            (itertools, "count", itertools.count),
        ]
        if not _native_counter(itertools.count):
            raise ValueError("modified assertion constructor")
        if spec["defaultdict"]:
            if not _native_defaultdict(defaultdict):
                raise ValueError("modified assertion constructor")
            modules.append((rewrite, "defaultdict", defaultdict))
        if spec["source_hash"]:
            if not _native_deque(deque):
                raise ValueError("modified assertion constructor")
            source_hash_fn = importlib.util.source_hash
            source_hash_source = inspect.getsource(source_hash_fn)
            if (
                hashlib.sha256(source_hash_source.encode()).hexdigest()
                != fingerprints.SOURCE_HASH_SHA256
                or type(_imp.source_hash) is not BuiltinFunctionType
                or _imp.source_hash.__module__ != "_imp"
                or _imp.source_hash.__name__ != "source_hash"
                or type(_imp.pyc_magic_number_token) is not int
            ):
                raise ValueError("modified source hash helper")
            source_hash_code = compile(
                "import _imp\n" + source_hash_source,
                "<verified source hash>",
                "exec",
                dont_inherit=True,
                optimize=sys.flags.optimize,
            )
            bind(
                importlib.util,
                "source_hash",
                _child_code(source_hash_code, "source_hash"),
            )
            modules.extend(
                (
                    (collections, "deque", deque),
                    (rewrite, "importlib", importlib),
                    (importlib, "util", importlib.util),
                    (_imp, "source_hash", _imp.source_hash),
                    (_imp, "pyc_magic_number_token", _imp.pyc_magic_number_token),
                )
            )
        modules = tuple(modules)
        if any(
            vars(owner).get(name) is not expected for owner, name, expected in modules
        ):
            raise ValueError("modified assertion dependency")
        parser_flags = fingerprints.PARSER_FLAGS
        if any(
            type(vars(ast).get(name)) is not int or vars(ast)[name] != value
            for name, value in parser_flags
        ):
            raise ValueError("modified parser flags")
        if not _operator_map(
            rewrite.BINOP_MAP, fingerprints.BINOPS
        ) or not _operator_map(rewrite.UNARY_MAP, fingerprints.UNARYOPS):
            raise ValueError("modified assertion operator map")
        binops, unaryops = rewrite.BINOP_MAP, rewrite.UNARY_MAP
        thread_count = threading.active_count
        thread_source = inspect.getsource(thread_count)
        if (
            type(thread_count) is not FunctionType
            or thread_count.__globals__ is not vars(threading)
            or thread_count.__builtins__ is not vars(builtins)
            or hashlib.sha256(thread_source.encode()).hexdigest()
            != fingerprints.THREAD_COUNT_SHA256
        ):
            raise ValueError("modified thread guard")
        thread_module = compile(
            thread_source,
            "<verified thread guard>",
            "exec",
            dont_inherit=True,
            optimize=sys.flags.optimize,
        )
        functions.append(
            _function_guard(thread_count, _child_code(thread_module, "active_count"))
        )
        thread_code = thread_count.__code__
        callbacks = gc.callbacks
        if type(callbacks) is not list:
            raise ValueError("modified collection callbacks")
        original = rewrite._rewrite_test
        original_visit = rewriter_type.visit_Assert
        original_run = rewriter_type.run
        exec_module = vars(rewrite.AssertionRewritingHook).get("exec_module")
        if type(exec_module) is not FunctionType:
            raise ValueError("modified assertion hook")
        monitored_codes = (
            original.__code__,
            exec_module.__code__,
            ast.parse.__code__,
            ast.copy_location.__code__,
            rewrite.traverse_node.__code__,
            original_visit.__code__,
            original_run.__code__,
        )
        use_source_hash = spec["source_hash"]

        def eligible(*, cached=True, check_classes=True):
            return (
                threading.active_count is thread_count
                and thread_count.__code__ is thread_code
                and thread_count() == 1
                and gc.callbacks is callbacks
                and not callbacks
                and not sys.gettrace()
                and not sys.getprofile()
                and sys._is_gil_enabled()
                and _unobserved_monitoring(monitored_codes)
                and all(
                    vars(owner).get(name) is value for owner, name, value in bindings
                )
                and all(_unchanged_function(check) for check in functions)
                and all(_unchanged_class(check) for check in class_checks)
                and all(
                    owner.get(key, MISSING) is value
                    for owner, key, value in config_checks
                )
                and all(
                    vars(owner).get(name) is value for owner, name, value in modules
                )
                and all(
                    type(vars(ast).get(name)) is int and vars(ast)[name] == value
                    for name, value in parser_flags
                )
                and rewrite.BINOP_MAP is binops
                and rewrite.UNARY_MAP is unaryops
                and _operator_map(binops, fingerprints.BINOPS)
                and _operator_map(unaryops, fingerprints.UNARYOPS)
                and (not cached or _cached_config(config))
                and (not check_classes or plan.valid_classes())
            )

        def flush(writer):
            batches = writer._boorst_location_batches
            writer._boorst_location_batches = []
            if not batches:
                return
            controller.counts["attempted"] += 1
            controller.counts["assertions"] += len(batches)
            if plan.fill_batches(batches):
                controller.counts["accepted"] += 1
            else:
                controller.counts["native_fallback"] += 1
                for statements, assertion in batches:
                    for statement in statements:
                        for node in rewrite.traverse_node(statement):
                            if getattr(node, "lineno", None) is None:
                                ast.copy_location(node, assertion)
            controller._report()

        visit_source = textwrap.dedent(inspect.getsource(original_visit))
        start = visit_source.index(
            "    # Fix locations (line numbers/column offsets).\n"
        )
        end = visit_source.index("    return self.statements\n", start)
        queued_source = (
            visit_source[:start]
            + "    self._boorst_location_batches.append((self.statements, assert_))\n"
            + visit_source[end:]
        )
        candidate_source = rewrite_source.replace(
            inspect.getsource(original_visit), textwrap.indent(queued_source, "    "), 1
        )
        candidate_code = compile(
            candidate_source,
            "<batched assertion locations>",
            "exec",
            dont_inherit=True,
            optimize=sys.flags.optimize,
        )
        candidate_visit = FunctionType(
            _child_code(
                _child_code(candidate_code, "AssertionRewriter"), "visit_Assert"
            ),
            original_visit.__globals__,
            "visit_Assert",
        )

        def visit_assert(writer, assertion):
            if type(assertion.test) is ast.Tuple and assertion.test.elts:
                # Warnings can call user code; finish earlier forests first.
                flush(writer)
                writer.__class__ = rewriter_type
                return original_visit(writer, assertion)
            return candidate_visit(writer, assertion)

        class BatchedRewriter(rewriter_type):
            __slots__ = ()
            visit_Assert = visit_assert

        def current_builtin(namespace, builtin_namespace, name):
            return namespace[name] if name in namespace else builtin_namespace[name]

        from .plugin import RUNTIME_KEY

        runtime = (
            config.stash.setdefault(RUNTIME_KEY, {})
            if config is not None and RUNTIME_KEY is not None
            else {}
        )
        workerinput = getattr(config, "workerinput", None)
        raw_ephemeral = (
            workerinput.get("boorst_ephemeral_pyc_dir")
            if type(workerinput) is dict
            else None
        )
        ephemeral_dir = raw_ephemeral if _valid_ephemeral_dir(raw_ephemeral) else None

        def cache_key(filename, source):
            digest = hashlib.sha256()
            digest.update(importlib.util.MAGIC_NUMBER)
            digest.update(b"\0")
            digest.update(pytest.__version__.encode())
            digest.update(b"\0")
            digest.update(bytes([sys.flags.optimize]))
            digest.update(b"\0")
            digest.update(os.fsencode(filename))
            digest.update(b"\0")
            digest.update(hashlib.sha256(source).digest())
            return digest.hexdigest()

        def read_cached_code(cache_path):
            try:
                info = os.lstat(cache_path)
                if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
                    return None
                with open(cache_path, "rb") as fp:
                    data = fp.read()
                code = marshal.loads(data)
            except Exception:
                return None
            return code if type(code) is CodeType else None

        def write_cached_code(cache_path, code):
            tmp_path = f"{cache_path}.{os.getpid()}.tmp"
            try:
                fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                try:
                    with os.fdopen(fd, "wb") as fp:
                        fp.write(marshal.dumps(code))
                except BaseException:
                    try:
                        os.unlink(tmp_path)
                    except OSError:
                        pass
                    raise
                os.replace(tmp_path, cache_path)
            except OSError:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

        def rewrite_test(fn, current_config):
            scoped = current_config is config
            if not scoped or not eligible(check_classes=False):
                controller.counts["guard_fallback"] += 1
                controller._report()
                return original(fn, current_config)
            namespace, builtin_namespace = original.__globals__, original.__builtins__
            if use_source_hash:
                source = fn.read_bytes()
                stamp = namespace["importlib"].util.source_hash(source)
                stamp_trusted = type(stamp) is bytes
            else:
                stamp = namespace["os"].stat(fn)
                source = fn.read_bytes()
                stamp_trusted = True
            filename = current_builtin(namespace, builtin_namespace, "str")(fn)
            trusted = (
                stamp_trusted
                and type(source) is bytes
                and type(filename) is str
                and eligible(check_classes=False)
            )
            if (
                ephemeral_dir is not None
                and runtime.get("ephemeral_enabled", False)
                and trusted
                and plan.valid_classes()
            ):
                key = cache_key(filename, source)
                cache_path = os.path.join(ephemeral_dir, f"{key}.pyc")
                cached_code = read_cached_code(cache_path)
                if cached_code is None:
                    lock_path = os.path.join(ephemeral_dir, f"{key}.lock")
                    lock_fd = None
                    try:
                        lock_fd = os.open(
                            lock_path,
                            os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0),
                        )
                        fcntl.flock(lock_fd, fcntl.LOCK_SH)
                        cached_code = read_cached_code(cache_path)
                    except OSError:
                        cached_code = None
                    finally:
                        if lock_fd is not None:
                            try:
                                fcntl.flock(lock_fd, fcntl.LOCK_UN)
                            except OSError:
                                pass
                            os.close(lock_fd)
                if cached_code is not None:
                    controller.counts["cache_hits"] += 1
                    controller._report()
                    return stamp, cached_code
            tree = namespace["ast"].parse(source, filename=filename)
            if not trusted:
                controller.counts["guard_fallback"] += 1
                controller._report()
                namespace["rewrite_asserts"](tree, source, filename, current_config)
            else:
                rewritten = plan.rewrite_module(tree, use_source_hash)
                if rewritten is not None:
                    if rewritten:
                        controller.counts["attempted"] += 1
                        controller.counts["accepted"] += 1
                        controller.counts["assertions"] += rewritten
                        controller._report()
                elif not plan.valid_classes():
                    controller.counts["guard_fallback"] += 1
                    controller._report()
                    namespace["rewrite_asserts"](tree, source, filename, current_config)
                else:
                    writer = rewriter_type(filename, current_config, source)
                    if (
                        type(writer.enable_assertion_pass_hook) is not bool
                        or writer.enable_assertion_pass_hook
                        or not eligible()
                    ):
                        controller.counts["guard_fallback"] += 1
                        controller._report()
                        writer.run(tree)
                    else:
                        writer.__class__ = BatchedRewriter
                        writer._boorst_location_batches = []
                        try:
                            original_run(writer, tree)
                        finally:
                            flush(writer)
                            del writer._boorst_location_batches
            code = current_builtin(namespace, builtin_namespace, "compile")(
                tree, filename, "exec", dont_inherit=True
            )
            return stamp, code

        def prewarm_file(fn):
            if ephemeral_dir is None or not eligible(check_classes=False):
                return
            try:
                if not stat.S_ISREG(os.stat(fn).st_mode):
                    return
                source = fn.read_bytes()
            except OSError:
                return
            namespace, builtin_namespace = original.__globals__, original.__builtins__
            filename = current_builtin(namespace, builtin_namespace, "str")(fn)
            if type(source) is not bytes or type(filename) is not str:
                return
            key = cache_key(filename, source)
            cache_path = os.path.join(ephemeral_dir, f"{key}.pyc")
            if os.path.exists(cache_path):
                return
            lock_path = os.path.join(ephemeral_dir, f"{key}.lock")
            lock_fd = None
            try:
                lock_fd = os.open(
                    lock_path,
                    os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0),
                    0o600,
                )
                try:
                    fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    return
                if os.path.exists(cache_path) or not eligible(check_classes=False):
                    return
                with warnings.catch_warnings(record=True) as caught:
                    warnings.simplefilter("always")
                    tree = namespace["ast"].parse(source, filename=filename)
                    rewritten = plan.rewrite_module(tree, use_source_hash)
                    if caught or rewritten is None:
                        return
                    code = current_builtin(namespace, builtin_namespace, "compile")(
                        tree, filename, "exec", dont_inherit=True
                    )
                if caught or not eligible(check_classes=False):
                    return
                if rewritten:
                    controller.counts["attempted"] += 1
                    controller.counts["accepted"] += 1
                    controller.counts["assertions"] += rewritten
                    controller._report()
                write_cached_code(cache_path, code)
            except Exception:
                return
            finally:
                if lock_fd is not None:
                    try:
                        fcntl.flock(lock_fd, fcntl.LOCK_UN)
                    except OSError:
                        pass
                    os.close(lock_fd)

        controller.prewarm = prewarm_file

        # Keep the verified stock entry binding in its guard; our wrapper owns it now.
        bindings.remove((rewrite, "_rewrite_test", original))
        if not eligible(cached=False):
            raise ValueError("assertion runtime guard declined")
        controller.original, controller.replacement = original, rewrite_test
        rewrite._rewrite_test = rewrite_test
        controller.active = True
        controller.reason = "verified native assertion rewriting"
    except (
        AttributeError,
        ImportError,
        OSError,
        ValueError,
        TypeError,
        SyntaxError,
        StopIteration,
        RecursionError,
    ):
        controller.reason = (
            "assertion implementation or native helper could not be verified"
        )
    controller._report()
    return controller


def install(config, state):
    details = state["assertions"] = dict(
        status="fallback",
        reason="unsupported assertion runtime",
        native_batches=0,
        assertions=0,
        fallback_batches=0,
        cache_hits=0,
    )
    if (
        sys.implementation.name != "cpython"
        or sys.version_info[:2] != (3, 14)
        or pytest.__version__ not in fingerprints.VERSIONS
        or type(config) is not Config
        or not sys._is_gil_enabled()
        or _observed_runtime(_initial_monitored_codes())
    ):
        return None
    try:
        native = importlib.import_module("pytest_boorst._native")
    except (ImportError, OSError):
        details["reason"] = "assertion native helper unavailable"
        return None
    original = vars(rewrite).get("_rewrite_test")
    if (
        not callable(getattr(native, "location_plan", None))
        or type(original) is not FunctionType
        or hasattr(original, "__wrapped__")
        or original.__globals__ is not vars(rewrite)
        or original.__builtins__ is not vars(builtins)
    ):
        details["reason"] = (
            "assertion implementation or native helper could not be verified"
        )
        return None
    controller = None
    declined = False

    def ensure_controller():
        nonlocal controller, declined
        if declined:
            return None
        if controller is None:
            if vars(rewrite).get("_rewrite_test") is not lazy_rewrite:
                declined = True
                details.update(
                    status="fallback",
                    reason=(
                        "assertion implementation or native helper "
                        "could not be verified"
                    ),
                )
                return None
            rewrite._rewrite_test = original
            controller = install_native(native, config, state=details)
            if not controller.active:
                declined = True
                return None
        return controller

    def lazy_rewrite(fn, current_config):
        active = ensure_controller()
        if active is None:
            return original(fn, current_config)
        return active.replacement(fn, current_config)

    def restore():
        if controller is not None:
            controller.restore()
        elif vars(rewrite).get("_rewrite_test") is lazy_rewrite:
            rewrite._rewrite_test = original

    from .plugin import RUNTIME_KEY

    details.update(
        status="active",
        reason="native assertion rewriting standby",
    )
    if RUNTIME_KEY is not None:
        config.stash.setdefault(RUNTIME_KEY, {})["ensure_assertion_controller"] = (
            ensure_controller
        )
    rewrite._rewrite_test = lazy_rewrite
    config.add_cleanup(restore)
    return lazy_rewrite


def _has_valid_pytest_pyc(fn: Path, *, use_source_hash: bool) -> bool:
    cache_dir = rewrite.get_cache_dir(fn)
    pyc = cache_dir / (fn.name[:-3] + rewrite.PYC_TAIL)
    try:
        with open(pyc, "rb") as fp:
            header = fp.read(16)
        if len(header) != 16 or header[:4] != importlib.util.MAGIC_NUMBER:
            return False
        if use_source_hash:
            if header[4:8] != b"\x03\x00\x00\x00":
                return False
            source_hash = importlib.util.source_hash(fn.read_bytes())
            return source_hash[:8] == header[8:16]
        if header[4:8] != b"\x00\x00\x00\x00":
            return False
        info = os.stat(fn)
        expected = struct.pack(
            "<II", int(info.st_mtime) & 0xFFFFFFFF, info.st_size & 0xFFFFFFFF
        )
        return header[8:16] == expected
    except OSError:
        return False


def prewarm_worker_shard(session) -> None:
    config = session.config
    spec = fingerprints.VERSIONS.get(pytest.__version__)
    if spec is None or not sys.dont_write_bytecode:
        return
    workerinput = getattr(config, "workerinput", None)
    if type(workerinput) is not dict:
        return
    ephemeral_dir = workerinput.get("boorst_ephemeral_pyc_dir")
    workerid = workerinput.get("workerid", "")
    workercount = workerinput.get("workercount", 1)
    if (
        not _valid_ephemeral_dir(ephemeral_dir)
        or type(workerid) is not str
        or not workerid.startswith("gw")
        or not workerid[2:].isdigit()
        or type(workercount) is not int
        or workercount < 2
    ):
        return
    from .plugin import RUNTIME_KEY

    if RUNTIME_KEY is None:
        return
    runtime = config.stash.setdefault(RUNTIME_KEY, {})
    ensure = runtime.get("ensure_assertion_controller")
    if ensure is None:
        return
    worker_index = int(workerid[2:])
    use_source_hash = spec["source_hash"]
    try:
        patterns = tuple(config.getini("python_files") or ("test_*.py", "*_test.py"))
        norecurse = frozenset(config.getini("norecursedirs") or ())
        ignored = frozenset(
            rewrite.absolutepath(p) for p in (config.getoption("ignore") or ())
        )
        ignore_globs = tuple(
            str(rewrite.absolutepath(p))
            for p in (config.getoption("ignore_glob") or ())
        )
        rootpath = getattr(config, "rootpath", None)
        candidates: list[Path] = []
        seen: set[Path] = set()

        def is_glob_ignored(path: Path) -> bool:
            if not ignore_globs:
                return False
            path_str = str(path)
            return any(fnmatch.fnmatch(path_str, pat) for pat in ignore_globs)

        def add_candidate(path: Path) -> None:
            if path not in ignored and path not in seen:
                seen.add(path)
                candidates.append(path)

        for raw_arg in config.args:
            target = rewrite.absolutepath(raw_arg.split("::", 1)[0])
            if target in ignored:
                continue
            if target.suffix == ".py" and target.is_file():
                ancestors = [target.parent]
                for anc in target.parent.parents:
                    if (
                        rootpath is not None
                        and anc != rootpath
                        and rootpath not in anc.parents
                    ):
                        break
                    ancestors.append(anc)
                for anc in reversed(ancestors):
                    conf = anc / "conftest.py"
                    if conf not in seen and conf.is_file():
                        add_candidate(conf)
                add_candidate(target)
            elif target.is_dir():
                for root, dirs, files in os.walk(target):
                    root_path = Path(root)
                    dirs[:] = sorted(
                        d
                        for d in dirs
                        if d != "__pycache__"
                        and d not in norecurse
                        and (root_path / d) not in ignored
                        and not is_glob_ignored(root_path / d)
                    )
                    for name in sorted(files):
                        candidate_path = root_path / name
                        if is_glob_ignored(candidate_path):
                            continue
                        if name == "conftest.py" or (
                            name.endswith(".py")
                            and any(
                                rewrite.fnmatch_ex(pat, candidate_path)
                                for pat in patterns
                            )
                        ):
                            if candidate_path.is_file():
                                add_candidate(candidate_path)
                            if len(candidates) >= MAX_PREWARM_FILES:
                                break
                    if len(candidates) >= MAX_PREWARM_FILES:
                        break
            if len(candidates) >= MAX_PREWARM_FILES:
                break
        cold_candidates = [
            fn
            for fn in candidates
            if not _has_valid_pytest_pyc(fn, use_source_hash=use_source_hash)
        ]
        if len(cold_candidates) < MIN_EPHEMERAL_COLD_FILES:
            runtime["ephemeral_enabled"] = False
            return
        controller = ensure()
        if (
            controller is None
            or not controller.active
            or controller.prewarm is None
            or type(config) is not Config
            or "getini" in vars(config)
            or config.getini("enable_assertion_pass_hook")
        ):
            runtime["ephemeral_enabled"] = False
            return
        runtime["ephemeral_enabled"] = True
        shard = cold_candidates[worker_index::workercount]
        for fn in shard:
            controller.prewarm(fn)
    except Exception:
        runtime["ephemeral_enabled"] = False
        return
