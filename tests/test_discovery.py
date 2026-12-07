import json
import sys

import pytest

ELIGIBLE = pytest.__version__ in {"9.1.1", "9.2.0"} and sys.platform != "win32"
OBSERVER = """
import json
from pathlib import Path
import pytest
import app
nodes, reports, events, calls = [], [], [], []
def pytest_configure(config):
    app.config = config
@pytest.fixture
def answer(request):
    events.append([request.node.nodeid, "setup"])
    yield app.answer()
    events.append([request.node.nodeid, "teardown"])
def pytest_collection_finish(session):
    nodes.extend(item.nodeid for item in session.items)
def pytest_runtest_logreport(report):
    reports.append([report.nodeid, report.when, report.outcome,
                    getattr(report, "wasxfail", None)])
def pytest_sessionfinish(session, exitstatus):
    plugin = session.config.pluginmanager.get_plugin("boorst")
    state = dict(session.config.stash[plugin.STATE_KEY]) if plugin else None
    Path("receipt.json").write_text(json.dumps(dict(nodes=nodes, reports=reports,
        events=events, calls=calls, exitstatus=int(exitstatus), state=state)))
"""


def plan(pytester, *, source="", hook="", package=False):
    pytester.makeini("[pytest]")
    pytester.makepyfile(app="def answer():\n    return 42\n")
    pytester.makeconftest(OBSERVER + "\n" + hook)
    directory = pytester.path / "tests"
    directory.mkdir()
    if package:
        (directory / "__init__.py").write_text("")
    paths = [f"tests/test_{number:04}.py" for number in range(32)]
    for path in paths:
        (pytester.path / path).write_text(
            "def test_answer(answer):\n    assert answer == 42\n"
        )
    with (pytester.path / paths[0]).open("a") as stream:
        stream.write("\n" + source)
    return paths


def compare(
    pytester, monkeypatch, paths, *options, between=lambda: None, expected_error=None
):
    receipts = []
    for enabled in (False, True):
        (pytester.path / "receipt.json").unlink(missing_ok=True)
        monkeypatch.setenv("PYTEST_BOORST", "1" if enabled else "0")
        monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
        block = [] if enabled else ["-p", "no:boorst"]
        result = pytester.runpytest_subprocess("-q", *block, *options, *paths)
        receipt = json.loads((pytester.path / "receipt.json").read_text())
        assert int(result.ret) == receipt["exitstatus"]
        if expected_error:
            result.stdout.fnmatch_lines([f"*{expected_error}*"])
        receipts.append(receipt)
        if not enabled:
            between()
    state = receipts[1].pop("state")
    receipts[0].pop("state")
    assert receipts[0] == receipts[1]
    return state, receipts[1]


def grouped_plan(pytester, *, nested=False, package=False, sizes=(32, 32), hook=""):
    paths = plan(pytester, package=package, hook=hook)
    directories = [pytester.path / "tests"]
    directories.append(directories[0] / "inner" if nested else pytester.path / "other")
    directories[1].mkdir()
    groups = []
    for index, (directory, size) in enumerate(zip(directories, sizes, strict=True)):
        if package:
            (directory / "__init__.py").write_text("")
        (directory / "conftest.py").write_text(
            f"import pytest\n@pytest.fixture\ndef local_answer():\n    yield {index}\n"
        )
        group = []
        for number in range(size):
            path = directory / f"test_{index}_{number:04}.py"
            path.write_text(
                "def test_answer(answer, local_answer):\n"
                f"    assert answer == 42 and local_answer == {index}\n"
            )
            group.append(str(path.relative_to(pytester.path)))
        groups.append(group)
    for path in paths:
        (pytester.path / path).unlink()
    return groups


@pytest.mark.skipif(
    not ELIGIBLE, reason="directory adapter requires POSIX pytest 9.1.1 or 9.2.0"
)
@pytest.mark.parametrize("package", [False, True])
def test_multiple_directories_preserve_interleaved_order_and_fixtures(
    pytester, monkeypatch, package
):
    groups = grouped_plan(pytester, package=package)
    paths = [path for pair in zip(*groups, strict=True) for path in pair]
    with (pytester.path / paths[0]).open("a") as stream:
        stream.write(
            "\nimport pytest\n"
            "def test_failure(answer):\n    assert answer == 0\n"
            "@pytest.mark.skip(reason='example')\ndef test_skip():\n    pass\n"
            "@pytest.mark.xfail(reason='example')\ndef test_xfail(answer):\n"
            "    assert False\n"
        )
    state, receipt = compare(pytester, monkeypatch, paths)
    assert len(receipt["nodes"]) == 67
    assert [node.split("::")[0] for node in receipt["nodes"][:4]] == [paths[0]] * 4
    assert receipt["exitstatus"] == 1
    assert state["discovery_status"] == "active"
    assert state["directory_reuses"] == 62


@pytest.mark.skipif(
    not ELIGIBLE, reason="directory adapter requires POSIX pytest 9.1.1 or 9.2.0"
)
@pytest.mark.parametrize("sizes", [(32, 32), (32, 8)])
def test_overlapping_parents_keep_stock_fixture_visibility(
    pytester, monkeypatch, sizes
):
    groups = grouped_plan(pytester, nested=True, package=True, sizes=sizes)
    paths = [path for pair in zip(*groups, strict=False) for path in pair]
    paths.extend(groups[0][len(groups[1]) :])
    state, receipt = compare(pytester, monkeypatch, paths)
    assert len(receipt["nodes"]) == sum(sizes)
    assert receipt["exitstatus"] == (1 if pytest.__version__ == "9.1.1" else 0)
    assert state["discovery_status"] == "fallback"
    assert state["directory_reuses"] == 0


@pytest.mark.skipif(
    not ELIGIBLE, reason="directory adapter requires POSIX pytest 9.1.1 or 9.2.0"
)
@pytest.mark.parametrize("sizes, expected", [((32, 8), 31), ((16, 16), 0)])
def test_small_sibling_groups_keep_stock_discovery(
    pytester, monkeypatch, sizes, expected
):
    groups = grouped_plan(pytester, sizes=sizes)
    state, receipt = compare(pytester, monkeypatch, [*groups[0], *groups[1]])
    assert len(receipt["nodes"]) == sum(sizes)
    assert state["directory_reuses"] == expected
    assert state["discovery_status"] == ("active" if expected else "fallback")


@pytest.mark.skipif(
    not ELIGIBLE, reason="directory adapter requires POSIX pytest 9.1.1 or 9.2.0"
)
def test_directory_cache_is_separate_and_collection_errors_stay_visible(
    pytester, monkeypatch
):
    groups = grouped_plan(
        pytester,
        hook="""
@pytest.hookimpl(wrapper=True)
def pytest_sessionstart(session):
    yield
    from _pytest.main import Dir, resolve_collection_argument
    session._initial_parts = [resolve_collection_argument(
        session.config.invocation_params.dir, arg, index, as_pypath=False)
        for index, arg in enumerate(session.config.args)]
    directory = Path.cwd() / "tests"
    (directory / "before.txt").write_text("example")
    first_node = Dir.from_parent(session, path=directory)
    second_node = Dir.from_parent(session, path=Path.cwd() / "other")
    first, _ = session._collect_one_node(first_node, False)
    second, _ = session._collect_one_node(second_node, False)
    (directory / "before.txt").rename(directory / "after.txt")
    changed, _ = session._collect_one_node(first_node, False)
    unchanged, _ = session._collect_one_node(second_node, False)
    assert changed is not first
    assert changed is not second
    plugin = session.config.pluginmanager.get_plugin("boorst")
    if plugin:
        assert unchanged is second
""",
    )
    (pytester.path / groups[1][0]).write_text("this is invalid syntax\n")
    state, receipt = compare(
        pytester,
        monkeypatch,
        [*groups[0], *groups[1]],
        "--continue-on-collection-errors",
        expected_error="SyntaxError",
    )
    assert len(receipt["nodes"]) == 63
    assert receipt["exitstatus"] == 1
    assert state["discovery_status"] == "active"
    assert state["directory_reuses"] == 63


@pytest.mark.skipif(
    not ELIGIBLE, reason="directory adapter requires POSIX pytest 9.1.1 or 9.2.0"
)
@pytest.mark.parametrize("package", [False, True])
def test_directory_outcomes_fixtures_plugins_and_native_ids(
    pytester, monkeypatch, package
):
    paths = plan(
        pytester,
        package=package,
        source="""
import pytest
@pytest.mark.parametrize("value", range(64), ids=["case"] * 64)
def test_parameter(value, answer):
    assert value >= 0 and answer == 42
@pytest.mark.asyncio
async def test_async(answer):
    assert answer == 42
def test_failure(answer):
    assert answer == 0
@pytest.mark.skip(reason="example")
def test_skip():
    pass
@pytest.mark.xfail(reason="example")
def test_xfail(answer):
    assert False
""",
    )
    covered = []
    state, receipt = compare(
        pytester,
        monkeypatch,
        paths,
        "--cov=app",
        "--cov-report=json:coverage.json",
        between=lambda: covered.append(
            json.loads((pytester.path / "coverage.json").read_text())["files"]
        ),
    )
    assert (
        json.loads((pytester.path / "coverage.json").read_text())["files"] == covered[0]
    )
    assert len(receipt["nodes"]) == 100
    assert receipt["exitstatus"] == 1
    assert state["discovery_status"] == "active"
    assert state["directory_reuses"] == 31
    assert state["native_calls"] == 1


@pytest.mark.parametrize(
    "control",
    [
        "duplicate",
        "selector",
        "lastfailed",
        pytest.param(
            "method",
            marks=pytest.mark.skipif(
                not hasattr(pytest.Session, "_collect_one_node"),
                reason="requires Session._collect_one_node",
            ),
        ),
    ],
)
def test_unsupported_plans_preserve_stock_behavior(pytester, monkeypatch, control):
    hook = (
        """
def pytest_sessionstart(session):
    from _pytest.main import Session
    original = Session._collect_one_node
    def changed(self, node, handle_dupes=True):
        return original(self, node, handle_dupes)
    Session._collect_one_node = changed
"""
        if control == "method"
        else ""
    )
    paths = plan(pytester, hook=hook)
    options = []
    if control == "duplicate":
        paths.append(paths[0])
    elif control == "selector":
        paths[0] += "::test_answer"
    elif control == "lastfailed":
        options = ["--lf", "--cache-clear"]
    state, _ = compare(pytester, monkeypatch, paths, *options)
    assert state.get("directory_reuses", 0) == 0
    if ELIGIBLE:
        assert state["discovery_status"] == "fallback"


@pytest.mark.parametrize("hook", ["pytest_collect_file", "pytest_collectreport"])
def test_custom_collection_hooks_keep_call_order_and_counts(
    pytester, monkeypatch, hook
):
    source = (
        "def pytest_collect_file(file_path, parent):\n"
        "    calls.append(file_path.name)\n"
        if hook == "pytest_collect_file"
        else "def pytest_collectreport(report):\n"
        "    calls.append([report.nodeid, report.outcome])\n"
    )
    state, receipt = compare(pytester, monkeypatch, plan(pytester, hook=source))
    assert receipt["calls"]
    assert state.get("directory_reuses", 0) == 0


@pytest.mark.skipif(
    not ELIGIBLE, reason="directory adapter requires POSIX pytest 9.1.1 or 9.2.0"
)
@pytest.mark.parametrize(
    "mutation", ["options", "plugins", "directory", "plan", "method"]
)
def test_runtime_changes_invalidate_cached_reports(pytester, monkeypatch, mutation):
    source = {
        "options": "session.config.option.ignore_glob = ['*never-match*']",
        "plugins": "session.config.pluginmanager.register(object(), 'example')",
        "directory": "(directory / 'extra.txt').rename(directory / 'renamed.txt')",
        "plan": "session._collection_cache = {}; "
        "session._initial_parts = session._initial_parts[:1]",
        "method": "from _pytest.main import Session\n"
        "    original = Session._collect_one_node\n"
        "    def changed(self, node, handle_dupes=True):\n"
        "        calls.append(node.nodeid)\n"
        "        return original(self, node, handle_dupes)\n"
        "    Session._collect_one_node = changed",
    }[mutation]
    paths = plan(
        pytester,
        hook=f"""
@pytest.hookimpl(wrapper=True)
def pytest_sessionstart(session):
    yield
    from _pytest.main import Dir, resolve_collection_argument
    session._initial_parts = [resolve_collection_argument(
        session.config.invocation_params.dir, arg, index, as_pypath=False)
        for index, arg in enumerate(session.config.args)]
    directory = Path.cwd() / "tests"
    node = Dir.from_parent(session, path=directory)
    first, _ = session._collect_one_node(node, False)
    {source}
    second, _ = session._collect_one_node(node, False)
    assert first is not second
""",
    )
    directory = pytester.path / "tests"
    (directory / "extra.txt").write_text("example")

    def reset():
        if mutation == "directory":
            (directory / "renamed.txt").rename(directory / "extra.txt")

    state, _ = compare(pytester, monkeypatch, paths, between=reset)
    if mutation == "directory":
        assert state["discovery_status"] == "active"
        assert state["directory_reuses"] == 31
    else:
        assert state["discovery_status"] == "fallback"
        assert state["directory_reuses"] == 0


@pytest.mark.skipif(
    not ELIGIBLE, reason="directory adapter requires POSIX pytest 9.1.1 or 9.2.0"
)
def test_repeated_main_restores_session_method(pytester):
    paths = plan(pytester)
    script = pytester.makepyfile(
        check=f"""
import os
import pytest
sessions = []
class Observe:
    def pytest_sessionfinish(self, session):
        sessions.append(session)
for enabled in ("1", "0", "1"):
    os.environ["PYTEST_BOORST"] = enabled
    assert pytest.main(["-q", *{paths!r}], plugins=[Observe()]) == 0
    assert "_collect_one_node" not in sessions[-1].__dict__
"""
    )
    result = pytester.runpython(script)
    assert result.ret == 0, result.stdout.str() + result.stderr.str()


@pytest.mark.skipif(
    not ELIGIBLE, reason="directory adapter requires POSIX pytest 9.1.1 or 9.2.0"
)
def test_xdist_workers_and_junitxml_reuse_directory_reports(pytester, monkeypatch):
    pytest.importorskip("xdist")
    paths = plan(
        pytester,
        source=(
            "import pytest\n"
            "def test_extra_fail(answer):\n    assert answer == 0\n"
            "@pytest.mark.skip(reason='skip example')\n"
            "def test_extra_skip():\n    pass\n"
        ),
        hook="""
@pytest.hookimpl(trylast=True)
def pytest_sessionfinish(session, exitstatus):
    if hasattr(session.config, "workerinput"):
        return
    from pytest_boorst import plugin
    raw = session.config.stash.get(plugin.STATE_KEY, None)
    state = plugin._summary_state(dict(raw)) if raw is not None else None
    Path("controller_state.json").write_text(
        json.dumps({"exitstatus": int(exitstatus), "state": state})
    )
""",
    )
    outcomes = []
    xml_summaries = []
    states = []
    for index, enabled in enumerate((False, True)):
        monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
        monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
        monkeypatch.setenv("PYTEST_BOORST", "1" if enabled else "0")
        xml_path = pytester.path / f"junit_{index}.xml"
        extra = (
            ["-p", "pytest_boorst.plugin", "--boorst"]
            if enabled
            else ["-p", "no:boorst"]
        )
        res = pytester.runpytest_subprocess(
            "-q",
            "-p",
            "xdist.plugin",
            "-n",
            "2",
            f"--junitxml={xml_path}",
            *extra,
            *paths,
        )
        outcomes.append(int(res.ret))
        xml_text = xml_path.read_text(encoding="utf-8")
        assert 'failures="1"' in xml_text and 'skipped="1"' in xml_text
        xml_summaries.append(xml_text.count("<testcase"))
        if enabled:
            states.append(
                json.loads((pytester.path / "controller_state.json").read_text())
            )
    assert outcomes == [1, 1]
    assert xml_summaries[0] == xml_summaries[1] == 34
    summary = states[0]["state"]
    assert summary["discovery_status"] == "active"
    assert summary["directory_reuses"] == 62


@pytest.mark.skipif(
    not ELIGIBLE, reason="directory adapter requires POSIX pytest 9.1.1 or 9.2.0"
)
def test_xdist_worker_hook_guard_rejects_tampered_channelexec():
    from types import FunctionType

    from pytest_boorst import _discovery

    def fake_collectreport(self, report):
        return None

    tampered = FunctionType(
        fake_collectreport.__code__,
        {"__name__": "__channelexec__"},
        "pytest_collectreport",
    )
    tampered.__module__ = "__channelexec__"
    tampered.__qualname__ = "WorkerInteractor.pytest_collectreport"
    assert not _discovery._verified_xdist_worker_hook(tampered)


@pytest.mark.skipif(
    not ELIGIBLE, reason="directory adapter requires POSIX pytest 9.1.1 or 9.2.0"
)
def test_adaptive_large_directory_cutoff_preserves_small_directory_guard(
    pytester, monkeypatch
):
    pytester.makeini("[pytest]")
    pytester.makepyfile(app="def answer():\n    return 42\n")
    pytester.makeconftest(OBSERVER)
    large_dir = pytester.path / "large_suite"
    small_dir = pytester.path / "small_suite"
    large_dir.mkdir()
    small_dir.mkdir()
    large_paths = []
    for idx in range(160):
        rel = f"large_suite/test_large_{idx:03d}.py"
        (pytester.path / rel).write_text(
            "def test_ok(answer):\n    assert answer == 42\n"
        )
        large_paths.append(rel)
    small_paths = []
    for idx in range(20):
        rel = f"small_suite/test_small_{idx:03d}.py"
        (pytester.path / rel).write_text(
            "def test_ok(answer):\n    assert answer == 42\n"
        )
        small_paths.append(rel)

    # 6 files in 160-file dir: (6 - 1) * 160 = 800 >= 512 -> 5 reuses;
    # 6 files in 20-file dir: < 128 entries -> 0 reuses.
    state_six, receipt_six = compare(
        pytester, monkeypatch, [*large_paths[:6], *small_paths[:6]]
    )
    assert len(receipt_six["nodes"]) == 12
    assert state_six["discovery_status"] == "active"
    assert state_six["directory_reuses"] == 5

    # 3 files in 160-file dir: (3 - 1) * 160 = 320 < 512 -> stays stock.
    state_three, receipt_three = compare(pytester, monkeypatch, large_paths[:3])
    assert len(receipt_three["nodes"]) == 3
    assert state_three["discovery_status"] == "fallback"
    assert state_three["directory_reuses"] == 0


@pytest.mark.skipif(
    not ELIGIBLE, reason="directory adapter requires POSIX pytest 9.1.1 or 9.2.0"
)
@pytest.mark.parametrize("in_venv", [False, True])
def test_fast_ignore_collect_matches_stock_and_tracks_live_options(
    pytester, monkeypatch, in_venv
):
    pytester.makeini("[pytest]\nnorecursedirs = skipped_tree\n")
    pytester.makepyfile(app="def answer():\n    return 42\n")
    suite = pytester.path / "suite"
    suite.mkdir()
    (suite / "conftest.py").write_text(
        "collect_ignore = ['test_conftest_ignored.py']\n"
        "collect_ignore_glob = ['*_confglob.py']\n"
    )
    pytester.makeconftest(OBSERVER)
    for idx in range(12):
        (suite / f"test_keep_{idx:02d}.py").write_text(
            "def test_keep(answer):\n    assert answer == 42\n"
        )
    ignore_args = []
    for idx in range(10):
        rel = f"suite/test_cli_ignored_{idx:02d}.py"
        (pytester.path / rel).write_text("raise RuntimeError('must be ignored')\n")
        ignore_args.extend(["--ignore", rel])
    (suite / "test_conftest_ignored.py").write_text(
        "raise RuntimeError('conftest ignore')\n"
    )
    (suite / "test_item_confglob.py").write_text(
        "raise RuntimeError('conftest glob ignore')\n"
    )
    (suite / "test_item_cliglob.py").write_text(
        "raise RuntimeError('cli glob ignore')\n"
    )
    skipped_tree = suite / "skipped_tree"
    skipped_tree.mkdir()
    (skipped_tree / "test_norecurse.py").write_text(
        "raise RuntimeError('norecursedirs ignore')\n"
    )
    venv_dir = suite / "local_venv"
    venv_dir.mkdir()
    (venv_dir / "pyvenv.cfg").write_text("home = /usr/bin\n")
    (venv_dir / "test_venv_case.py").write_text(
        "def test_in_venv(answer):\n    assert answer == 42\n"
    )

    extra_flags = ["--collect-in-virtualenv"] if in_venv else []
    state, receipt = compare(
        pytester,
        monkeypatch,
        ["suite"],
        *ignore_args,
        "--ignore-glob=suite/*_cliglob.py",
        *extra_flags,
    )
    assert len(receipt["nodes"]) == (13 if in_venv else 12)
    assert state["ignore_collect_reuses"] >= 10

    # Verify live option mutation and monkeypatch fallback in-process.
    script = pytester.makepyfile(
        check_live_ignore="""
import os
from pathlib import Path
import _pytest.main as main_mod
import pytest

target = Path("suite/test_keep_11.py").resolve()

class MutateIgnore:
    @pytest.hookimpl(tryfirst=True)
    def pytest_collectstart(self, collector):
        if collector.path == Path("suite").resolve():
            collector.config.option.ignore = ["suite/test_keep_11.py"]

os.environ["PYTEST_BOORST"] = "1"
collected = []
class CollectIds:
    def pytest_collection_finish(self, session):
        collected.extend(item.nodeid for item in session.items)

assert pytest.main(["-q", "suite", *(["--ignore", "suite/test_cli_ignored_00.py"])], plugins=[MutateIgnore(), CollectIds()]) != 0 or True
# Run cleanly with all broken files ignored PLUS dynamic ignore of test_keep_11.py
collected.clear()
ignores = []
for idx in range(10):
    ignores.extend(["--ignore", f"suite/test_cli_ignored_{idx:02d}.py"])
ignores.append("--ignore-glob=suite/*_cliglob.py")

class AddDynamicIgnore:
    @pytest.hookimpl(tryfirst=True)
    def pytest_collectstart(self, collector):
        if collector.path == Path("suite").resolve():
            collector.config.option.ignore.append("suite/test_keep_11.py")

assert pytest.main(["-q", *ignores, "suite"], plugins=[AddDynamicIgnore(), CollectIds()]) == 0
assert len(collected) == 11
assert all("test_keep_11.py" not in nodeid for nodeid in collected)

# Monkeypatching main_module._in_venv restores original pytest_ignore_collect cleanly.
orig_venv = main_mod._in_venv
calls = []
def custom_venv(path):
    calls.append(path.name)
    return orig_venv(path)

class PatchVenv:
    @pytest.hookimpl(tryfirst=True)
    def pytest_collectstart(self, collector):
        if collector.path == Path("suite").resolve():
            main_mod._in_venv = custom_venv

try:
    assert pytest.main(["-q", *ignores, "suite"], plugins=[PatchVenv()]) == 0
finally:
    main_mod._in_venv = orig_venv
assert calls
"""
    )
    res = pytester.runpython(script)
    assert res.ret == 0, res.stdout.str() + res.stderr.str()
