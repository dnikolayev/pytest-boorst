import ast
import builtins
import collections
import importlib.util
import json
import sys
import threading
import warnings
from contextlib import contextmanager
from pathlib import Path
from types import CodeType, FunctionType

import pytest
from _pytest.assertion import rewrite
from pytest_boorst import _assertions, _native

NATIVE_RUNTIME = (
    sys.implementation.name == "cpython"
    and sys.version_info[:2] == (3, 14)
    and getattr(sys, "_is_gil_enabled", lambda: True)()
)
SUPPORTED = NATIVE_RUNTIME and pytest.__version__ in {"9.1.1", "9.2.0"}
LOCATIONS = ("lineno", "col_offset", "end_lineno", "end_col_offset")
STOCK_REWRITE = rewrite._rewrite_test
SOURCE = b'''"""Example module."""
from __future__ import annotations

def check(value):
    assert value != 0, f"value={value}"
    assert (seen := value) == 2
    assert value == (rebound := seen)
    def inner(other):
        assert other and other + 1 == value
        assert seen == other and rebound == seen
    class Nested:
        async def check(self, expected):
            assert await compute(expected) == expected, "async"
            assert expected > 0
    return inner, Nested

assert 1 + 1 == 2
'''


@contextmanager
def activated(*, required=True, config=None):
    controller = _assertions.install_native(_native, config=config)
    try:
        if required:
            assert controller.active, controller.stats()
        yield controller
    finally:
        controller.restore()


@pytest.fixture
def native_plan():
    if not NATIVE_RUNTIME:
        pytest.skip("native assertion schema requires supported CPython 3.14")
    return _assertions.make_plan(_native)


def forest(line=17):
    roots = [
        ast.Assign(
            [ast.Name("output", ast.Store())],
            ast.Call(
                ast.Name("work", ast.Load()),
                [ast.BinOp(ast.Name("value", ast.Load()), ast.Add(), ast.Constant(1))],
                [],
            ),
        )
    ]
    source = ast.Assert(ast.Constant(True), None)
    for name, value in zip(LOCATIONS, (line, 3, 19, 12), strict=True):
        setattr(source, name, value)
    return roots, source


def fill_stock(batches):
    for roots, source in batches:
        for root in roots:
            for node in rewrite.traverse_node(root):
                if getattr(node, "lineno", None) is None:
                    ast.copy_location(node, source)


def snapshot(value):
    """Inspect dictionary contents without invoking custom AST accessors."""
    seen, records = {}, []

    def freeze(item):
        kind = type(item)
        if issubclass(kind, (ast.AST, list)):
            pointer = id(item)
            if pointer not in seen:
                seen[pointer] = len(records)
                records.append(None)
                if issubclass(kind, ast.AST):
                    contents = tuple(
                        (freeze(k), freeze(v))
                        for k, v in dict.items(
                            object.__getattribute__(item, "__dict__")
                        )
                    )
                else:
                    contents = tuple(freeze(v) for v in list.__iter__(item))
                records[seen[pointer]] = (kind, contents)
            return ("reference", seen[pointer])
        if kind is tuple:
            return tuple(freeze(v) for v in item)
        if kind in (str, bytes, int, float, complex, bool, type(None)):
            return kind, item
        return kind, id(item)

    result = freeze(value)
    return result, records


@pytest.mark.parametrize(
    "shared,first_none", [(False, False), (True, False), (True, True)]
)
def test_batch_locations_preserve_source_order_and_shared_children(
    native_plan, shared, first_none
):
    def batches():
        first, second = forest(None if first_none else 11), forest(37)
        if shared:
            second[0][0].value = first[0][0].value
            second[0].append(first[0][0])
        return [first, second]

    expected, actual = batches(), batches()
    fill_stock(expected)
    assert native_plan.fill_batches(actual) is True
    assert snapshot(actual) == snapshot(expected)


@pytest.mark.parametrize("case", ["partial", "none", "zero", "missing"])
def test_batch_preserves_partial_and_missing_coordinates(native_plan, case):
    def batch():
        roots, source = forest()
        if case == "partial":
            roots[0].lineno = 0
            roots[0].col_offset = None
            roots[0].value.end_lineno = 8
        elif case == "none":
            source.__dict__.update(dict.fromkeys(LOCATIONS))
            roots[0].col_offset = 0
        elif case == "zero":
            source.__dict__.update(dict.fromkeys(LOCATIONS, 0))
        else:
            for name in LOCATIONS:
                del source.__dict__[name]
        return [(roots, source)]

    expected, actual = batch(), batch()
    fill_stock(expected)
    assert native_plan.fill_batches(actual) is True
    assert snapshot(actual) == snapshot(expected)


@pytest.mark.parametrize(
    "case",
    [
        "subclass",
        "list",
        "fields",
        "attributes",
        "key",
        "scalar",
        "collision",
        "coordinate",
        "deep",
    ],
)
def test_late_unsupported_batch_does_not_write_earlier_trees(native_plan, case):
    first, second = forest(), forest(37)
    roots, _ = second
    callbacks = []
    if case == "subclass":

        class Name(ast.Name):
            def __getattribute__(self, name):
                callbacks.append(name)
                return super().__getattribute__(name)

        roots.append(ast.Expr(Name("custom", ast.Load())))
    elif case == "list":

        class Arguments(list):
            def __iter__(self):
                callbacks.append("iteration")
                return super().__iter__()

        roots[0].value.args = Arguments(roots[0].value.args)
    elif case == "fields":
        roots[0]._fields = ("value",)
    elif case == "attributes":
        roots[0]._attributes = ("lineno",)
    elif case == "key":
        roots[0].__dict__["\ud800"] = 1
    elif case == "scalar":

        class Scalar:
            @property
            def __class__(self):
                callbacks.append("scalar type")
                return int

        roots[0].value.args.append(ast.Constant(Scalar()))
    elif case == "collision":

        class Key:
            def __hash__(self):
                return hash("lineno")

            def __eq__(self, other):
                callbacks.append("key comparison")
                raise RuntimeError("custom key comparison")

        roots[0].__dict__[Key()] = None
    elif case == "coordinate":

        class Coordinate:
            def __del__(self):
                callbacks.append("coordinate finalized")

        roots[0].value.col_offset = Coordinate()
    else:
        node = ast.Name("bottom", ast.Load())
        for _ in range(66):
            node = ast.UnaryOp(ast.Not(), node)
        roots.append(ast.Expr(node))
    batches = [first, second]
    before = snapshot(batches)
    assert native_plan.fill_batches(batches) is False
    assert snapshot(batches) == before
    assert callbacks == []


@pytest.mark.parametrize("field,value", [("_fields", ("id",)), ("end_lineno", 123)])
def test_native_plan_rechecks_ast_class_metadata(
    native_plan, monkeypatch, field, value
):
    assert native_plan.valid_classes() is True
    assert native_plan.fill_batches([forest()]) is True
    batches = [forest()]
    before = snapshot(batches)
    with monkeypatch.context() as changed:
        changed.setattr(ast.Name, field, value)
        assert native_plan.valid_classes() is False
        assert native_plan.fill_batches(batches) is False
        assert snapshot(batches) == before
    assert native_plan.fill_batches([forest()]) is True
    assert native_plan.valid_classes() is True


def test_source_assertion_alias_declines_without_writes(native_plan):
    first, second = forest(), forest(37)
    second[0].append(first[1])
    batches = [first, second]
    before = snapshot(batches)
    assert native_plan.fill_batches(batches) is False
    assert snapshot(batches) == before


def test_native_plan_rechecks_constructor_mapping_contents(native_plan, monkeypatch):
    batches = [forest()]
    before = snapshot(batches)
    with monkeypatch.context() as changed:
        changed.setitem(ast.Constant._field_types, "kind", int)
        assert native_plan.valid_classes() is False
        assert native_plan.fill_batches(batches) is False
        assert snapshot(batches) == before
    assert native_plan.valid_classes() is True


def test_initial_ast_descriptor_is_rejected_without_calling_it(
    native_plan, monkeypatch
):
    calls = []

    def read_name(self):
        calls.append("read")
        return "custom"

    with monkeypatch.context() as changed:
        changed.setattr(ast.AST, "id", property(read_name), raising=False)
        with pytest.raises(ValueError):
            _assertions.make_plan(_native)
        assert calls == []
    assert native_plan.fill_batches([forest()]) is True


def rewritten_file(path, function=STOCK_REWRITE, config=None):
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        _, code = function(path, config)
    return code, [(type(w.message).__name__, str(w.message), w.lineno) for w in caught]


def bytecode(code):
    # Marshal reference flags vary even between two identical stock compilations.
    fields = (
        "co_argcount",
        "co_posonlyargcount",
        "co_kwonlyargcount",
        "co_nlocals",
        "co_stacksize",
        "co_flags",
        "co_code",
        "co_names",
        "co_varnames",
        "co_filename",
        "co_name",
        "co_qualname",
        "co_firstlineno",
        "co_linetable",
        "co_exceptiontable",
        "co_freevars",
        "co_cellvars",
    )
    return (
        tuple(getattr(code, field, None) for field in fields),
        tuple(
            bytecode(value) if type(value) is CodeType else value
            for value in code.co_consts
        ),
        tuple(code.co_positions()),
    )


@pytest.mark.skipif(not SUPPORTED, reason="native assertion adapter boundary")
def test_fresh_modules_match_bytecode_and_failure_diagnostics(tmp_path):
    path = tmp_path / "test_example.py"
    path.write_bytes(SOURCE)
    expected, expected_warnings = rewritten_file(path)
    with activated() as controller:
        actual, actual_warnings = rewritten_file(path, rewrite._rewrite_test)
        assert bytecode(actual) == bytecode(expected)
        assert actual_warnings == expected_warnings
        assert controller.counts["accepted"] == 1
        assert controller.counts["assertions"] >= 6
    errors = []
    for code in (expected, actual):
        namespace = {}
        exec(code, namespace)
        with pytest.raises(AssertionError) as error:
            namespace["check"](0)
        errors.append(str(error.value))
    assert errors[0] == errors[1]


@pytest.mark.skipif(not SUPPORTED, reason="native assertion adapter boundary")
@pytest.mark.parametrize(
    "source",
    [
        b"def check(x):\n    assert (x, 'message')\n",
        b"def check(x):\n    assert \\\n        (x, 'message')\n",
    ],
)
def test_tuple_assertion_warning_keeps_stock_location(tmp_path, source):
    path = tmp_path / "test_warning.py"
    path.write_bytes(source)
    expected, messages = rewritten_file(path)
    with activated() as controller:
        actual, actual_messages = rewritten_file(path, rewrite._rewrite_test)
        assert actual_messages == messages
        assert bytecode(actual) == bytecode(expected)
        assert controller.counts["accepted"] == 0


@pytest.mark.skipif(not SUPPORTED, reason="native assertion adapter boundary")
def test_direct_rewriter_calls_and_shared_input_keep_stock_behavior():
    def run():
        tree = ast.parse("def check(x):\n    assert x\n    assert x\n")
        tree.body[0].body[1].test = tree.body[0].body[0].test
        rewrite.rewrite_asserts(tree, b"def check(x):\n    assert x\n    assert x\n")
        writer = rewrite.AssertionRewriter("example.py", None, b"assert value\n")
        direct = writer.visit_Assert(ast.parse("assert value").body[0])
        return ast.dump(tree, include_attributes=True), ast.dump(
            ast.Module(direct, []), include_attributes=True
        )

    expected = run()
    with activated() as controller:
        assert run() == expected
        assert controller.counts["attempted"] == 0


@pytest.mark.skipif(not SUPPORTED, reason="native assertion adapter boundary")
@pytest.mark.parametrize(
    "change", ["helper", "constructor", "mapping", "global", "code", "defaults"]
)
def test_runtime_changes_use_current_stock_implementation(
    tmp_path, monkeypatch, change
):
    path = tmp_path / "test_changed.py"
    path.write_bytes(
        b"def check(value):\n    assert value + 1 == 2\n    assert value\n"
    )
    with activated() as controller, monkeypatch.context() as altered:
        if change == "helper":
            original = ast.copy_location
            altered.setattr(
                ast, "copy_location", lambda target, source: original(target, source)
            )
        elif change == "constructor":
            original = ast.Name.__init__

            def initialize(self, *args, **kwargs):
                original(self, *args, **kwargs)

            altered.setattr(ast.Name, "__init__", initialize)
        elif change == "mapping":
            altered.setitem(rewrite.BINOP_MAP, ast.Add, "added")
        elif change == "global":
            altered.setitem(
                vars(rewrite), "getattr", lambda *args: builtins.getattr(*args)
            )
        elif change == "code":
            original = ast.copy_location
            altered.setattr(
                original,
                "__code__",
                original.__code__.replace(co_name="copy_location_changed"),
            )
        else:
            altered.setattr(ast.copy_location, "__defaults__", (None,))
        expected, messages = rewritten_file(path)
        actual, actual_messages = rewritten_file(path, rewrite._rewrite_test)
        assert actual_messages == messages
        assert bytecode(actual) == bytecode(expected)
        assert controller.counts["accepted"] == 0


@pytest.mark.skipif(not SUPPORTED, reason="native assertion adapter boundary")
def test_helper_modified_before_install_keeps_current_behavior(tmp_path, monkeypatch):
    path = tmp_path / "test_modified.py"
    path.write_bytes(b"assert 1 == 1\nassert 2 == 2\n")
    original = ast.copy_location
    calls = []

    def copy_location(target, source):
        calls.append(type(target).__name__)
        return original(target, source)

    monkeypatch.setattr(ast, "copy_location", copy_location)
    expected, messages = rewritten_file(path)
    expected_calls = calls[:]
    calls.clear()
    with activated(required=False) as controller:
        actual, actual_messages = rewritten_file(path, rewrite._rewrite_test)
        assert bytecode(actual) == bytecode(expected)
        assert actual_messages == messages
        assert calls == expected_calls
        assert controller.counts["accepted"] == 0


@pytest.mark.skipif(not SUPPORTED, reason="native assertion adapter boundary")
@pytest.mark.parametrize("when", ["before", "after"])
@pytest.mark.parametrize("name", ["count", "secondary"])
def test_modified_iteration_dependencies_keep_current_behavior(
    tmp_path, monkeypatch, when, name
):
    path = tmp_path / "test_dependencies.py"
    path.write_bytes(b"assert (x := 1) == 1\nassert x + (y := 2) == 3\n")
    if name == "count":
        owner, attr = rewrite.itertools, "count"
    elif pytest.__version__ == "9.1.1":
        owner, attr = rewrite, "defaultdict"
    else:
        owner, attr = collections, "deque"
    original = getattr(owner, attr)
    calls = []

    def replacement(*args, **kwargs):
        calls.append((len(args), tuple(sorted(kwargs))))
        return original(*args, **kwargs)

    with monkeypatch.context() as changed:
        if when == "before":
            changed.setattr(owner, attr, replacement)
        with activated(required=when == "after") as controller:
            if when == "after":
                changed.setattr(owner, attr, replacement)
            calls.clear()
            expected, messages = rewritten_file(path)
            expected_calls = calls[:]
            assert expected_calls
            calls.clear()
            actual, actual_messages = rewritten_file(path, rewrite._rewrite_test)
            assert bytecode(actual) == bytecode(expected)
            assert actual_messages == messages
            assert calls == expected_calls
            assert controller.counts["accepted"] == 0


@pytest.mark.skipif(
    not (NATIVE_RUNTIME and pytest.__version__ == "9.2.0"),
    reason="source-hash pyc headers require pytest 9.2.0 on CPython 3.14",
)
@pytest.mark.parametrize("when", ["before", "after"])
def test_modified_source_hash_helper_keeps_current_behavior(
    tmp_path, monkeypatch, when
):
    path = tmp_path / "test_source_hash.py"
    path.write_bytes(b"assert 1 == 1\nassert 2 == 2\n")
    original = importlib.util.source_hash
    calls = []

    def replacement(source_bytes):
        calls.append(len(source_bytes))
        return original(source_bytes)

    with monkeypatch.context() as changed:
        if when == "before":
            changed.setattr(importlib.util, "source_hash", replacement)
        with activated(required=when == "after") as controller:
            if when == "after":
                changed.setattr(importlib.util, "source_hash", replacement)
            calls.clear()
            expected, messages = rewritten_file(path)
            expected_calls = calls[:]
            assert expected_calls
            calls.clear()
            actual, actual_messages = rewritten_file(path, rewrite._rewrite_test)
            assert bytecode(actual) == bytecode(expected)
            assert actual_messages == messages
            assert calls == expected_calls
            assert controller.counts["accepted"] == 0


@pytest.mark.skipif(not SUPPORTED, reason="native assertion adapter boundary")
def test_cloned_helper_globals_keep_stock_rewriter(tmp_path, monkeypatch):
    path = tmp_path / "test_cloned_globals.py"
    path.write_bytes(b"assert 1 == 1\nassert 2 == 2\n")
    original = ast.copy_location
    cloned = FunctionType(
        original.__code__,
        dict(original.__globals__),
        original.__name__,
        original.__defaults__,
        original.__closure__,
    )
    monkeypatch.setattr(ast, "copy_location", cloned)
    expected, messages = rewritten_file(path)
    with activated(required=False) as controller:
        actual, actual_messages = rewritten_file(path, rewrite._rewrite_test)
        assert bytecode(actual) == bytecode(expected)
        assert actual_messages == messages
        assert controller.counts["accepted"] == 0


@pytest.mark.skipif(not SUPPORTED, reason="native assertion adapter boundary")
def test_deeply_modified_field_metadata_declines_without_error(monkeypatch):
    field_type = int
    for _ in range(sys.getrecursionlimit() + 10):
        field_type = list[field_type]
    monkeypatch.setitem(ast.Constant._field_types, "kind", field_type)
    original = rewrite._rewrite_test
    with activated(required=False) as controller:
        assert not controller.active
        assert rewrite._rewrite_test is original


@pytest.mark.skipif(not SUPPORTED, reason="native assertion adapter boundary")
def test_modified_thread_guard_code_keeps_stock_rewriter(monkeypatch):
    original = rewrite._rewrite_test
    active_count = threading.active_count
    monkeypatch.setattr(
        active_count,
        "__code__",
        active_count.__code__.replace(co_name="modified_count"),
    )
    with activated(required=False) as controller:
        assert not controller.active
        assert rewrite._rewrite_test is original


@pytest.mark.skipif(not SUPPORTED, reason="native assertion adapter boundary")
@pytest.mark.parametrize("when", ["before", "after"])
def test_constructor_field_type_mutation_preserves_stock_warnings(
    tmp_path, monkeypatch, when
):
    path = tmp_path / "test_field_types.py"
    path.write_bytes(b"assert 1 == 1\nassert 2 == 2\n")
    with monkeypatch.context() as changed:
        if when == "before":
            changed.setitem(ast.Constant._field_types, "kind", int)
        with activated(required=when == "after") as controller:
            if when == "after":
                changed.setitem(ast.Constant._field_types, "kind", int)
            expected, messages = rewritten_file(path)
            actual, actual_messages = rewritten_file(path, rewrite._rewrite_test)
            assert bytecode(actual) == bytecode(expected)
            assert actual_messages == messages
            assert controller.counts["accepted"] == 0


@pytest.mark.skipif(not SUPPORTED, reason="native assertion adapter boundary")
@pytest.mark.parametrize("instrument", ["trace", "profile"])
def test_instrumentation_enabled_after_install_uses_stock(tmp_path, instrument):
    path = tmp_path / "test_traced.py"
    path.write_bytes(b"assert 1 == 1\nassert 2 == 2\n")
    expected, messages = rewritten_file(path)
    set_instrument = sys.settrace if instrument == "trace" else sys.setprofile
    get_instrument = sys.gettrace if instrument == "trace" else sys.getprofile
    previous = get_instrument()

    def observe(frame, event, arg):
        return observe

    with activated() as controller:
        try:
            set_instrument(observe)
            actual, actual_messages = rewritten_file(path, rewrite._rewrite_test)
        finally:
            set_instrument(previous)
        assert actual_messages == messages
        assert bytecode(actual) == bytecode(expected)
        assert controller.counts["accepted"] == 0


def test_unsupported_runtime_does_not_replace_pytest(monkeypatch):
    original = rewrite._rewrite_test
    monkeypatch.setattr(sys, "version_info", (3, 13, 0, "final", 0))
    with activated(required=False) as controller:
        assert not controller.active
        assert rewrite._rewrite_test is original


def test_missing_native_api_keeps_stock_rewriter(monkeypatch):
    original = rewrite._rewrite_test
    monkeypatch.delattr(_native, "location_plan")
    with activated(required=False) as controller:
        assert not controller.active
        assert rewrite._rewrite_test is original


@pytest.mark.skipif(not SUPPORTED, reason="native assertion adapter boundary")
def test_cleanup_preserves_other_replacement_and_allows_reinstallation(monkeypatch):
    original = rewrite._rewrite_test
    with activated():
        assert rewrite._rewrite_test is not original
    assert rewrite._rewrite_test is original
    with monkeypatch.context() as scoped:
        scoped.setattr(rewrite, "_rewrite_test", original)
        with activated():

            def replacement(*args):
                return None

            scoped.setattr(rewrite, "_rewrite_test", replacement)
        assert rewrite._rewrite_test is replacement
    assert rewrite._rewrite_test is original


@pytest.mark.parametrize("pass_hook", [False, True])
def test_plugin_activation_and_assertion_pass_hook(pytester, monkeypatch, pass_hook):
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    monkeypatch.delenv("PYTEST_BOORST", raising=False)
    pytester.makeini(f"[pytest]\nenable_assertion_pass_hook = {str(pass_hook).lower()}")
    pytester.makeconftest("""
        import json
        from pathlib import Path
        import pytest
        from pytest_boorst import plugin
        events = []
        def pytest_assertion_pass(item, lineno, orig, expl):
            events.append((lineno, orig))
        def pytest_sessionfinish(session):
            Path("assertion_receipt.json").write_text(json.dumps({
                "state": session.config.stash[plugin.STATE_KEY]["assertions"],
                "events": events,
            }))
    """)
    source = """
        def test_example():
            assert 1 == 1
            assert 2 == 2
    """
    pytester.makepyfile(test_first=source, test_second=source)
    result = pytester.runpytest_subprocess(
        "-q", "-p", "pytest_boorst.plugin", "--boorst"
    )
    result.assert_outcomes(passed=2)
    receipt = json.loads((pytester.path / "assertion_receipt.json").read_text())
    assert len(receipt["events"]) == (4 if pass_hook else 0)
    state = receipt["state"]
    if SUPPORTED and not pass_hook:
        assert state["native_batches"] > 0
        assert state["assertions"] >= 2
    else:
        assert state["native_batches"] == 0


def test_repeated_pytest_main_restores_original_rewriter(pytester, monkeypatch):
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    pytester.makepyfile(test_example="def test_example():\n    assert 2 + 2 == 4\n")
    script = pytester.makepyfile(
        runner="""
        import pytest
        from _pytest.assertion import rewrite
        original = rewrite._rewrite_test
        for unused in range(2):
            assert pytest.main(["-q", "-p", "pytest_boorst.plugin", "--boorst",
                                "test_example.py"]) == 0
            assert rewrite._rewrite_test is original
    """
    )
    result = pytester.runpython(script)
    assert result.ret == 0


def test_coverage_reports_match_stock(pytester, monkeypatch):
    pytest.importorskip("pytest_cov")
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    monkeypatch.delenv("PYTEST_BOORST", raising=False)
    pytester.makepyfile(
        example="""
        def choose(value):
            if value:
                return 1
            return 0
    """
    )
    pytester.makepyfile(
        test_example="""
        from example import choose
        def test_example():
            assert choose(True) == 1
            assert choose(False) == 0
    """
    )
    receipts = []
    states = []
    pytester.makeconftest("""
        import json
        from pathlib import Path
        import pytest
        from pytest_boorst import plugin
        def pytest_sessionfinish(session):
            state = dict(session.config.stash.get(plugin.STATE_KEY, {}))
            Path("boorst_cov_state.json").write_text(json.dumps(state))
    """)
    pytester.makepyfile(
        test_second="""
        from example import choose
        def test_second():
            assert choose(True) == 1
            assert choose(False) == 0
    """
    )
    for enabled in (False, True):
        options = ["--boorst"] if enabled else []
        result = pytester.runpytest_subprocess(
            "-q",
            "-p",
            "pytest_boorst.plugin",
            "-p",
            "pytest_cov.plugin",
            "--cov=example",
            "--cov=test_example",
            "--cov=test_second",
            "--cov-branch",
            "--cov-report=json",
            *options,
        )
        result.assert_outcomes(passed=2)
        receipts.append(
            json.loads((pytester.path / "coverage.json").read_text())["files"]
        )
        states.append(json.loads((pytester.path / "boorst_cov_state.json").read_text()))
    assert receipts[0] == receipts[1]
    if SUPPORTED:
        assertions = states[1]["assertions"]
        assert assertions["status"] == "active"
        assert assertions["native_batches"] >= 1
        assert assertions["assertions"] >= 2


@pytest.mark.skipif(not SUPPORTED, reason="native assertion adapter boundary")
def test_branch_coverage_data_lines_and_arcs_match_stock_with_active_batches(
    pytester, monkeypatch
):
    coverage_mod = pytest.importorskip("coverage")
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    monkeypatch.delenv("PYTEST_BOORST", raising=False)
    pytester.makepyfile(
        subject="""
        def classify(value):
            if value > 0:
                return "positive"
            if value < 0:
                return "negative"
            return "zero"
    """,
        test_alpha="""
        from subject import classify
        def test_alpha():
            assert classify(3) == "positive"
            assert (neg := classify(-2)) == "negative"
            assert neg != classify(0)
    """,
        test_beta="""
        from subject import classify
        def test_beta():
            assert classify(0) == "zero"
            assert classify(1) == "positive"
    """,
    )
    pytester.makeconftest("""
        import json
        from pathlib import Path
        import pytest
        from pytest_boorst import plugin
        def pytest_sessionfinish(session):
            state = dict(session.config.stash.get(plugin.STATE_KEY, {}))
            Path("cov_arc_state.json").write_text(json.dumps(state))
    """)
    driver = pytester.makepyfile(
        run_cov="""
        import sys
        import coverage
        import pytest
        mode = sys.argv[1]
        data_file = f".coverage.{mode}"
        cov = coverage.Coverage(
            data_file=data_file,
            branch=True,
            source=["subject", "test_alpha", "test_beta"],
        )
        cov.start()
        try:
            args = ["-q", "test_alpha.py", "test_beta.py"]
            if mode == "enabled":
                args = ["-p", "pytest_boorst.plugin", "--boorst", *args]
            else:
                args = ["-p", "no:boorst", *args]
            code = pytest.main(args)
        finally:
            cov.stop()
            cov.save()
        raise SystemExit(code)
    """
    )
    snapshots = {}
    for mode in ("stock", "enabled"):
        res = pytester.run(sys.executable, str(driver), mode)
        assert res.ret == 0, res.stdout.str() + res.stderr.str()
        data = coverage_mod.CoverageData(
            basename=str(pytester.path / f".coverage.{mode}")
        )
        data.read()
        measured = sorted(data.measured_files())
        assert len(measured) == 3
        snapshots[mode] = {
            filename: (
                sorted(data.lines(filename) or ()),
                sorted(data.arcs(filename) or ()),
            )
            for filename in measured
        }
    assert snapshots["enabled"] == snapshots["stock"]
    state = json.loads((pytester.path / "cov_arc_state.json").read_text())
    assert state["assertions"]["status"] == "active"
    assert state["assertions"]["native_batches"] >= 1
    assert state["assertions"]["assertions"] >= 2


@pytest.mark.skipif(not SUPPORTED, reason="native assertion adapter boundary")
@pytest.mark.parametrize("when", ["before", "after"])
@pytest.mark.parametrize(
    "kind",
    [
        "debugger",
        "profiler",
        "custom_name",
        "global_line",
        "local_rewrite_events",
        "local_visit_assert_events",
        "local_run_events",
    ],
)
def test_non_coverage_monitoring_falls_back_to_stock(tmp_path, when, kind):
    monitoring = sys.monitoring
    events = monitoring.events
    tool_id = {
        "debugger": monitoring.DEBUGGER_ID,
        "profiler": monitoring.PROFILER_ID,
    }.get(kind, monitoring.COVERAGE_ID)
    if monitoring.get_tool(tool_id) is not None:
        pytest.skip(f"monitoring tool {tool_id} already active in test runner")
    tool_name = "custom-monitor" if kind == "custom_name" else "coverage.py"
    path = tmp_path / "test_monitored.py"
    path.write_bytes(b"assert 1 == 1\nassert 2 == 2\n")
    expected, messages = rewritten_file(path)
    local_target = {
        "local_rewrite_events": STOCK_REWRITE.__code__,
        "local_visit_assert_events": rewrite.AssertionRewriter.visit_Assert.__code__,
        "local_run_events": rewrite.AssertionRewriter.run.__code__,
    }.get(kind)

    def start_tool():
        monitoring.use_tool_id(tool_id, tool_name)
        if kind == "global_line":
            monitoring.set_events(tool_id, events.PY_START | events.LINE)
        else:
            monitoring.set_events(tool_id, events.PY_START)
        if local_target is not None:
            monitoring.set_local_events(tool_id, local_target, events.LINE)

    def stop_tool():
        if monitoring.get_tool(tool_id) == tool_name:
            if local_target is not None:
                monitoring.set_local_events(tool_id, local_target, 0)
            monitoring.set_events(tool_id, 0)
            monitoring.free_tool_id(tool_id)

    try:
        if when == "before":
            start_tool()
        with activated(required=when == "after") as controller:
            if when == "before":
                assert not controller.active
                assert rewrite._rewrite_test is STOCK_REWRITE
            else:
                start_tool()
            actual, actual_messages = rewritten_file(path, rewrite._rewrite_test)
            assert actual_messages == messages
            assert bytecode(actual) == bytecode(expected)
            assert controller.counts["accepted"] == 0
    finally:
        stop_tool()


@pytest.mark.skipif(not SUPPORTED, reason="native assertion adapter boundary")
def test_lazy_plugin_install_skips_plan_when_bytecode_cache_is_warm(
    pytester, monkeypatch
):
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    monkeypatch.delenv("PYTHONDONTWRITEBYTECODE", raising=False)
    pytester.makepyfile(test_warm="def test_warm():\n    assert 3 + 4 == 7\n")
    warmup = pytester.runpytest_subprocess("-q", "test_warm.py")
    warmup.assert_outcomes(passed=1)
    script = pytester.makepyfile(
        check_warm="""
        import pytest
        from pytest_boorst import _assertions, plugin

        calls = []
        original_make_plan = _assertions.make_plan
        def fail_if_called(native):
            calls.append(True)
            return original_make_plan(native)
        _assertions.make_plan = fail_if_called

        observed = {}
        class Observe:
            def pytest_sessionfinish(self, session):
                observed.update(session.config.stash[plugin.STATE_KEY]["assertions"])

        assert pytest.main(
            ["-q", "-p", "pytest_boorst.plugin", "--boorst", "test_warm.py"],
            plugins=[Observe()],
        ) == 0
        assert calls == []
        assert observed["status"] == "active"
        assert observed["native_batches"] == 0
    """
    )
    result = pytester.runpython(script)
    assert result.ret == 0, result.stdout.str() + result.stderr.str()


@pytest.mark.skipif(
    not SUPPORTED or sys.platform == "win32",
    reason="ephemeral POSIX assertion cache boundary",
)
def test_ephemeral_dir_validation_rejects_symlinks_and_open_permissions(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    private_dir = tmp_path / "private_cache"
    private_dir.mkdir(mode=0o700)
    private_dir.chmod(0o700)
    assert _assertions._valid_ephemeral_dir(str(private_dir))

    open_dir = tmp_path / "open_cache"
    open_dir.mkdir(mode=0o755)
    open_dir.chmod(0o755)
    assert not _assertions._valid_ephemeral_dir(str(open_dir))

    link_dir = tmp_path / "link_cache"
    link_dir.symlink_to(private_dir)
    assert not _assertions._valid_ephemeral_dir(str(link_dir))


@pytest.mark.skipif(
    not SUPPORTED or sys.platform == "win32",
    reason="ephemeral POSIX assertion cache boundary",
)
def test_xdist_ephemeral_bytecode_cache_preserves_coverage_and_cleans_up(
    pytester, monkeypatch
):
    pytest.importorskip("xdist")
    pytest.importorskip("pytest_cov")
    coverage_mod = pytest.importorskip("coverage")
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    monkeypatch.delenv("PYTEST_BOORST", raising=False)
    pytester.makepyfile(
        subject="""
        def evaluate(a, b):
            if a > b:
                return {"delta": a - b, "sign": 1}
            if a < b:
                return {"delta": b - a, "sign": -1}
            return {"delta": 0, "sign": 0}
    """
    )
    files = {}
    for idx in range(18):
        files[f"test_shard_{idx:02d}"] = f"""
        import pytest
        from subject import evaluate

        def test_branch_cases_{idx:02d}():
            pos = evaluate({idx + 5}, {idx + 2})
            neg = evaluate({idx + 1}, {idx + 4})
            zero = evaluate({idx}, {idx})
            assert pos["delta"] == 3 and pos["sign"] == 1
            assert neg["delta"] == 3 and neg["sign"] == -1
            assert zero["delta"] == 0 and zero["sign"] == 0
            with pytest.raises(AssertionError, match="assert -1 == 99"):
                assert neg["sign"] == 99
        """
    pytester.makepyfile(**files)
    pytester.makeconftest(
        """
        import json
        import os
        import stat
        from pathlib import Path
        import pytest
        from pytest_boorst import plugin

        @pytest.hookimpl(trylast=True)
        def pytest_sessionfinish(session):
            if hasattr(session.config, "workerinput"):
                cache_dir = session.config.workerinput.get("boorst_ephemeral_pyc_dir")
                if cache_dir:
                    info = os.lstat(cache_dir)
                    assert stat.S_ISDIR(info.st_mode)
                    assert (info.st_mode & 0o077) == 0
                return
            raw = session.config.stash.get(plugin.STATE_KEY, None)
            runtime = (
                session.config.stash.get(plugin.RUNTIME_KEY, {})
                if plugin.RUNTIME_KEY is not None
                else {}
            )
            summary = plugin._summary_state(dict(raw)) if raw is not None else None
            Path("xdist_summary.json").write_text(
                json.dumps(
                    {
                        "summary": summary,
                        "ephemeral_dir": runtime.get("ephemeral_pyc_dir"),
                    }
                )
            )
    """
    )
    cov_snapshots = {}
    for mode in ("stock", "enabled"):
        cov_file = pytester.path / f".coverage.{mode}"
        monkeypatch.setenv("COVERAGE_FILE", str(cov_file))
        extra = (
            ["-p", "pytest_boorst.plugin", "--boorst"]
            if mode == "enabled"
            else ["-p", "no:boorst"]
        )
        res = pytester.runpytest_subprocess(
            "-q",
            "-p",
            "xdist.plugin",
            "-p",
            "pytest_cov.plugin",
            "-n",
            "2",
            "--cov=subject",
            "--cov=.",
            "--cov-branch",
            *extra,
        )
        res.assert_outcomes(passed=18)
        assert not (pytester.path / "__pycache__").exists()
        data = coverage_mod.CoverageData(basename=str(cov_file))
        data.read()
        cov_snapshots[mode] = {
            Path(fname).name: (
                sorted(data.lines(fname) or ()),
                sorted(data.arcs(fname) or ()),
            )
            for fname in sorted(data.measured_files())
            if Path(fname).parent.resolve() == pytester.path.resolve()
            and Path(fname).name != "conftest.py"
        }
    assert len(cov_snapshots["stock"]) == 19
    assert cov_snapshots["enabled"] == cov_snapshots["stock"]

    payload = json.loads((pytester.path / "xdist_summary.json").read_text())
    ephemeral_dir = payload["ephemeral_dir"]
    assert ephemeral_dir is not None
    assert not Path(ephemeral_dir).exists()
    assertions = payload["summary"]["assertions"]
    assert assertions["status"] == "active"
    assert 18 <= assertions["native_batches"] < 36
    assert assertions["cache_hits"] >= 18
    assert assertions["fallback_batches"] == 0


@pytest.mark.skipif(
    not SUPPORTED or sys.platform == "win32",
    reason="ephemeral POSIX assertion cache boundary",
)
def test_xdist_ephemeral_cache_gates_small_suites_and_preserves_warnings_and_errors(
    pytester, monkeypatch
):
    pytest.importorskip("xdist")
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    monkeypatch.delenv("PYTEST_BOORST", raising=False)
    pytester.makeconftest(
        """
        import json
        from pathlib import Path
        import pytest
        from pytest_boorst import plugin

        worker_warnings = []

        @pytest.hookimpl
        def pytest_warning_recorded(warning_message):
            worker_warnings.append(str(warning_message.message))

        @pytest.hookimpl(trylast=True)
        def pytest_sessionfinish(session):
            if hasattr(session.config, "workerinput"):
                wid = session.config.workerinput["workerid"]
                Path(f"worker_warnings_{wid}.json").write_text(
                    json.dumps(worker_warnings)
                )
                return
            raw = session.config.stash.get(plugin.STATE_KEY, None)
            summary = plugin._summary_state(dict(raw)) if raw is not None else None
            Path("summary.json").write_text(json.dumps(summary))
    """
    )
    # 1. Small suite (< 16 cold files, even with 16 ignored vendor files): gate stays off.
    small_files = {
        f"test_small_{i:02d}": f"def test_s_{i}():\n    assert {i + 1} > 0\n"
        for i in range(4)
    }
    pytester.makepyfile(**small_files)
    vendor_dir = pytester.path / "vendor"
    vendor_dir.mkdir()
    for i in range(16):
        (vendor_dir / f"test_vendor_{i:02d}.py").write_text(
            "def test_v():\n    assert 1 == 1\n"
        )
    small_res = pytester.runpytest_subprocess(
        "-q",
        "-p",
        "xdist.plugin",
        "-p",
        "pytest_boorst.plugin",
        "-n",
        "2",
        "--ignore-glob=vendor/*",
        "--boorst",
    )
    small_res.assert_outcomes(passed=4)
    small_summary = json.loads((pytester.path / "summary.json").read_text())
    assert small_summary["assertions"]["cache_hits"] == 0

    # 2. >= 16 cold files including tuple-assert warning and syntax error:
    # clean files hit ephemeral cache while warning/broken files execute live on every worker.
    more_files = {
        f"test_bulk_{i:02d}": f"def test_b_{i}():\n    assert {i + 2} == {i} + 2\n"
        for i in range(16)
    }
    more_files["test_tuple_warn"] = "def test_tw():\n    assert (1, 2)\n"
    pytester.makepyfile(**more_files)
    (pytester.path / "test_broken_syntax.py").write_text("def broken(:\n    pass\n")

    codes = []
    worker_warning_sets = []
    for enabled in (False, True):
        for wid in ("gw0", "gw1"):
            (pytester.path / f"worker_warnings_{wid}.json").unlink(missing_ok=True)
        extra = (
            ["-p", "pytest_boorst.plugin", "--boorst"]
            if enabled
            else ["-p", "no:boorst"]
        )
        run = pytester.runpytest_subprocess(
            "-p",
            "xdist.plugin",
            "-n",
            "2",
            "--ignore-glob=vendor/*",
            "--continue-on-collection-errors",
            *extra,
        )
        codes.append(int(run.ret))
        out = run.stdout.str()
        assert "SyntaxError" in out
        per_worker = {}
        for wid in ("gw0", "gw1"):
            msgs = json.loads(
                (pytester.path / f"worker_warnings_{wid}.json").read_text()
            )
            per_worker[wid] = [m for m in msgs if "assertion is always true" in m]
            assert len(per_worker[wid]) == 1
        worker_warning_sets.append(per_worker)
    assert codes[0] == codes[1] != 0
    assert worker_warning_sets[0] == worker_warning_sets[1]
    large_summary = json.loads((pytester.path / "summary.json").read_text())
    assert large_summary["assertions"]["cache_hits"] >= 20


DIFFERENTIAL_REWRITE_CASES = {
    "empty": "",
    "docstring_only": '"""Module docstring."""\n',
    "future_only": "from __future__ import annotations\n",
    "doc_and_future_only": '"""Doc."""\nfrom __future__ import annotations\n',
    "future_then_doc": (
        'from __future__ import annotations\n"""Doc after future."""\nvalue = 1\n'
    ),
    "dont_rewrite": '"""Disable PYTEST_DONT_REWRITE here."""\nassert 1 == 2\n',
    "relative_import": "from . import helper\nassert helper(1) == 2\n",
    "decorated_func_first": "@dec1\n@dec2(1)\ndef test_dec():\n    assert 1 == 1\n",
    "decorated_async_first": (
        "@dec1\nasync def test_adec():\n    assert await f() == 1\n"
    ),
    "decorated_class_first": (
        "@dec1\nclass TestC:\n    def test_m(self):\n        assert self.x == 1\n"
    ),
    "zero_asserts": (
        '"""Conftest."""\nimport os\ndef fixture_a():\n    return {"a": [1, 2, 3]}\n'
    ),
    "all_operators": """
def check_ops(a, b, c, d):
    assert not a and ~b == -c + +d
    assert (a | b ^ c & d) == ((a << 1) >> 2)
    assert (a + b - c * d / 2 // 3 % 5) == (a ** 2 @ b)
    assert a == b != c < d <= a > b >= c
    assert a is b is not c in d not in [1, 2]
""",
    "nested_calls_and_messages": """
def check_complex(f, obj, items, kw, a, b, c, d, e, h):
    assert (a == 1) == (b != 2) and ((c and d) == (e or h))
    assert (a and b or c) and (d or (e and not h))
    assert f() and f(1, *items, 2, k=3, **kw, m=4) == obj.attr.sub[1:4:2]
    assert () or [1, 2] == [1, 2] and {"k": 1}["k"] == (lambda x: x + 1)(0)
    assert [x for x in items if x > 0] and (1 if obj.flag else 0) == 1
    assert False, ""
    assert False, None
    assert False, f"formatted {obj.attr}\\nnext %s"
""",
    "control_flow_containers": """
async def check_flow(xs, mgr, val):
    if val > 0:
        assert val > 0
    elif val < 0:
        assert val < 0
    else:
        assert val == 0
    for x in xs:
        assert x is not None
    else:
        assert len(xs) >= 0
    async for x in xs:
        assert await x()
    else:
        assert True
    while val:
        assert val != 99
        break
    else:
        assert not val
    with mgr as m:
        assert m.ok
    async with mgr as m:
        assert m.ok
    try:
        assert val == 1
    except ValueError as exc:
        assert str(exc) != ""
    else:
        assert val == 1
    finally:
        assert True
    try:
        assert val == 2
    except* RuntimeError as eg:
        assert eg.exceptions
    match val:
        case 0:
            assert val == 0
        case [first, *rest] if first > 0:
            assert len(rest) >= 0
        case _:
            assert val is not None
""",
    "walrus_expressions": """
def check_walrus(v, g, h):
    assert (x := v) == 1
    assert x == 1
    assert g(x, k=x) == 2
    assert x == (x := 2)
    assert x < (y := x + 1) < (x := 10)
    assert x + (x := 3) == 13
    assert g(x, (x := 5), k=x, m=(x := 9)) == 0
    assert (fn := g)(fn, (fn := h))
    assert (z := 0) or (z := 1)
    assert z == 1 or (z := 2) == 2
    assert z and (z := 0)
    assert z or [(z := 4)]
    def nested(v2):
        assert z == v2
        assert (z2 := v2) == 3 and z2 == 3
    return nested
""",
    "pool_overflow": (
        "def test_huge(x):\n    assert "
        + " and ".join(f"(x + {i} == {i})" for i in range(90))
        + "\n"
    ),
}


@pytest.mark.skipif(not SUPPORTED, reason="native assertion adapter boundary")
@pytest.mark.parametrize("case_name", tuple(DIFFERENTIAL_REWRITE_CASES))
def test_native_rewrite_module_matches_stock_ast_and_bytecode_matrix(
    tmp_path, native_plan, case_name
):
    source_text = DIFFERENTIAL_REWRITE_CASES[case_name]
    if pytest.__version__ == "9.1.1" and case_name == "walrus_expressions":
        source_text = """
def check_walrus(v, g):
    assert (x := v) == 1
    assert x == 1
    assert g(x, k=x) == 2
    assert x == (x := 2)
    assert x or (x := 3) == 3
    def nested(v2):
        assert x == v2
        assert (z2 := v2) == 3 and z2 == 3
    return nested
"""
    raw = source_text.encode("utf-8")
    filename = str(tmp_path / f"test_{case_name}.py")
    (tmp_path / f"test_{case_name}.py").write_bytes(raw)

    stock_tree = ast.parse(raw, filename=filename)
    rust_tree = ast.parse(raw, filename=filename)
    rewrite.AssertionRewriter(filename, None, raw).run(stock_tree)
    rewritten = native_plan.rewrite_module(rust_tree, pytest.__version__ == "9.2.0")
    assert rewritten is not None
    assert ast.dump(rust_tree, include_attributes=True) == ast.dump(
        stock_tree, include_attributes=True
    )

    expected_code, expected_warnings = rewritten_file(Path(filename))
    with activated() as controller:
        actual_code, actual_warnings = rewritten_file(
            Path(filename), rewrite._rewrite_test
        )
        assert actual_warnings == expected_warnings
        assert bytecode(actual_code) == bytecode(expected_code)
        assert controller.counts["assertions"] == rewritten


@pytest.mark.skipif(not SUPPORTED, reason="native assertion adapter boundary")
@pytest.mark.parametrize(
    "source",
    [
        b"def fail():\n    x, y = 3, 5\n    assert x + 1 == y and y < 2\n",
        b"def fail():\n    x = 4\n    assert x == (x := 9)\n",
        (
            b"def add(a, b, *, k=0):\n    return a + b + k\n"
            b"def fail():\n    x = 1\n"
            b"    assert add(x, (x := 7), k=x) == 99, f'msg={x}'\n"
        ),
        b"def fail():\n    x = 2\n    assert (x := 0) or (x := False)\n",
        b"def fail():\n    a = 17\n    assert a % 5 == 4 and 1 < a < 10\n",
        (
            b"class Box:\n    val = [10, 20, 30]\n"
            b"def tag(*items, **kw):\n    return len(items) + len(kw)\n"
            b"def fail():\n    b = Box()\n    extra = {'m': 1}\n"
            b"    assert tag(*b.val[1:], k=2, **extra) == 99\n"
        ),
    ],
)
def test_native_rewrite_module_matches_runtime_failure_explanations(tmp_path, source):
    path = tmp_path / "test_runtime_failures.py"
    path.write_bytes(source)
    expected_code, _ = rewritten_file(path)
    with activated() as controller:
        actual_code, _ = rewritten_file(path, rewrite._rewrite_test)
        assert controller.counts["accepted"] == 1
    messages = []
    for code in (expected_code, actual_code):
        namespace = {}
        exec(code, namespace)
        with pytest.raises(AssertionError) as err:
            namespace["fail"]()
        messages.append(str(err.value))
    assert messages[0] == messages[1]


@pytest.mark.skipif(not SUPPORTED, reason="native assertion adapter boundary")
@pytest.mark.parametrize(
    "case",
    [
        "tuple_warning",
        "subclass",
        "if_test_subclass",
        "list_subclass",
        "second_func_decorator_list",
        "bad_key",
        "deep",
        "deep_containers",
        "docstring_attr",
    ],
)
def test_native_rewrite_module_declines_atomically_without_partial_mutation(
    native_plan, case
):
    callbacks = []
    tree = ast.parse(
        "def check(x):\n    assert x == 1\n    assert x + 1 == 2\n"
        "def second(y):\n    return y\n"
    )
    fn_body = tree.body[0].body
    if case == "tuple_warning":
        fn_body.append(ast.parse("assert (x, 'always true')\n").body[0])
    elif case == "subclass":

        class CustomName(ast.Name):
            def __getattribute__(self, name):
                callbacks.append(name)
                return super().__getattribute__(name)

        custom = CustomName("x", ast.Load())
        ast.copy_location(custom, fn_body[1].test)
        fn_body[1].test = custom
    elif case == "if_test_subclass":

        class CustomConstant(ast.Constant):
            def __getattribute__(self, name):
                callbacks.append(name)
                return super().__getattribute__(name)

        if_stmt = ast.parse("if True:\n    assert False\n").body[0]
        replacement = CustomConstant(True)
        ast.copy_location(replacement, if_stmt.test)
        if_stmt.test = replacement
        fn_body.append(if_stmt)
    elif case == "list_subclass":

        class CustomList(list):
            def __iter__(self):
                callbacks.append("iter")
                return super().__iter__()

        call_assert = ast.parse("assert f(1, 2)\n").body[0]
        call_assert.test.args = CustomList(call_assert.test.args)
        fn_body.append(call_assert)
    elif case == "second_func_decorator_list":

        class CustomDecorators(list):
            def __iter__(self):
                callbacks.append("decorator_iter")
                return super().__iter__()

        tree.body[1].decorator_list = CustomDecorators()
    elif case == "bad_key":
        fn_body[1].test.__dict__["\ud800"] = 1
    elif case == "deep":
        expr = ast.parse("x").body[0].value
        for _ in range(66):
            expr = ast.copy_location(ast.UnaryOp(ast.Not(), expr), expr)
        deep_assert = ast.copy_location(ast.Assert(expr, None), expr)
        fn_body.append(deep_assert)
    elif case == "deep_containers":
        stmt = ast.parse("assert False\n").body[0]
        cond = ast.parse("True").body[0].value
        for _ in range(65):
            stmt = ast.copy_location(ast.If(cond, [stmt], []), stmt)
        fn_body.append(stmt)
    else:
        tree.__dict__["docstring"] = "custom"

    callbacks.clear()
    before = snapshot(tree)
    assert native_plan.rewrite_module(tree, pytest.__version__ == "9.2.0") is None
    assert snapshot(tree) == before
    assert callbacks == []


@pytest.mark.skipif(not SUPPORTED, reason="native assertion adapter boundary")
@pytest.mark.parametrize("when", ["before", "after"])
def test_class_level_module_docstring_attribute_declines_without_invoking_descriptor(
    tmp_path, monkeypatch, when
):
    path = tmp_path / "test_class_doc.py"
    path.write_bytes(b"def test_opt_out():\n    assert 1 == 2\n")
    calls = []

    class DocDescriptor:
        def __get__(self, instance, owner=None):
            calls.append(instance is not None)
            return "PYTEST_DONT_REWRITE"

    with monkeypatch.context() as changed:
        if when == "before":
            changed.setattr(ast.Module, "docstring", DocDescriptor(), raising=False)
        with activated(required=when == "after") as controller:
            if when == "after":
                changed.setattr(ast.Module, "docstring", DocDescriptor(), raising=False)
            assert calls == []
            expected, expected_warnings = rewritten_file(path)
            expected_calls = calls[:]
            calls.clear()
            actual, actual_warnings = rewritten_file(path, rewrite._rewrite_test)
            assert actual_warnings == expected_warnings
            assert bytecode(actual) == bytecode(expected)
            assert calls == expected_calls
            assert controller.counts["accepted"] == 0


@pytest.mark.skipif(not SUPPORTED, reason="native assertion adapter boundary")
def test_rewritten_markers_are_not_shared_across_modules_and_partial_plan_works():
    first = ast.parse("assert False\n")
    second = ast.parse("assert False\n")
    plan = _assertions.make_plan(_native)
    assert plan.rewrite_module(first, pytest.__version__ == "9.2.0") == 1
    first_not = first.body[3].test.op
    first_not.extra_tag = "mutated"
    assert plan.rewrite_module(second, pytest.__version__ == "9.2.0") == 1
    second_not = second.body[3].test.op
    assert first_not is not second_not
    assert not hasattr(second_not, "extra_tag")

    rows, assert_type, _ = _assertions.schemas()
    assert_only = tuple(row for row in rows if row[0] is assert_type)
    partial = _native.location_plan(assert_only, (int, type(None)), assert_type, ())
    assert partial.fill_batches([]) is True
    untouched = ast.parse("assert 1 == 1\n")
    before = snapshot(untouched)
    assert partial.rewrite_module(untouched, True) is None
    assert snapshot(untouched) == before


@pytest.mark.skipif(not NATIVE_RUNTIME, reason="requires CPython 3.14 native schema")
def test_shared_walrus_target_declines_pytest_911_mode(native_plan):
    tree = ast.parse(
        "def check():\n"
        "    x = 2\n"
        "    assert x == (x := 2)\n"
        "    assert (x := 3) == 3\n"
        "    assert x == 3\n"
    )
    first_walrus = tree.body[0].body[1].test.comparators[0]
    second_walrus = tree.body[0].body[2].test.left
    second_walrus.target = first_walrus.target
    before = snapshot(tree)
    assert native_plan.rewrite_module(tree, False) is None
    assert snapshot(tree) == before
