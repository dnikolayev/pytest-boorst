"""Reuse stock directory reports for a narrow, session-local file plan."""

from __future__ import annotations
import __future__

import fnmatch
import hashlib
import importlib
import inspect
import itertools
import os
import sys
from collections import Counter
from pathlib import Path
from types import CodeType

import _pytest.main as main_module
import pytest
from _pytest.config import Config
from _pytest.main import Dir, Session
from _pytest.python import Package

from .plugin import RUNTIME_KEY, _same_code

MIN_FILES = 32
MIN_LARGE_DIR_ENTRIES = 128
MIN_SAVED_SCANS = 512
_PATH_TYPE = type(Path())
_IGNORE_COLLECT_SHA256 = (
    "7329f1c31d9a480829163bd7d1a3083b3ffe434553edbc2c3ff7a3636b41cf08"
)
_IN_VENV_SHA256 = "e1f959b5e1be9d659b417d1f1660379ede69068652436a7508ea594c558d66d0"
_XDIST_COLLECTREPORT_SHA256S = frozenset(
    {
        "9b5cb7d4c95be175e5a6b07181a09eba3060496fe8e45fa157eb66d858d1a309",
        "e42fafa57b80b214be0c7693dbfc5d78f0f2da0caf68faa461984277eec868e8",
    }
)
_METHODS = (Session.collect, Session._collect_one_node, Dir.collect, Package.collect)
_METHOD_HASHES = {
    "9.1.1": (
        "059b4635fb9e56688b817887ea750616b10738cb6d29571f5b7721f401dc32d6",
        "41c0b9cb38ec89c9157f5df1c6d6af9b3986f45de538c02366c5887e63065225",
        "f314ca1c43aa632c04b5570c9b273419aa848c3dcf9275aa58d6091a8bd36848",
        "2dc823bfc8facccd8af8e0b2c61363202832efd0feee92d7ebacc8c70e9f1ff8",
    ),
    "9.2.0": (
        "059b4635fb9e56688b817887ea750616b10738cb6d29571f5b7721f401dc32d6",
        "31abbc635e55bea60278897dccf66c3ee524c6b9c0dc3d9c8577442c6c1b629c",
        "f314ca1c43aa632c04b5570c9b273419aa848c3dcf9275aa58d6091a8bd36848",
        "2dc823bfc8facccd8af8e0b2c61363202832efd0feee92d7ebacc8c70e9f1ff8",
    ),
}
_HOOKS = (
    "pytest_collect_directory",
    "pytest_collect_file",
    "pytest_pycollect_makemodule",
    "pytest_ignore_collect",
    "pytest_collectstart",
    "pytest_make_collect_report",
    "pytest_collectreport",
)
_COMMON_HOOK_HASHES = {
    "pytest_boorst._profile.Profiler.pytest_make_collect_report": "ca71a57916d0318e17b29858abf8bbf9ce40f9344f7a037e56e610677f83f9e9",
    "_pytest.python.pytest_pycollect_makemodule": "942b7cdbbcf74ea989b5b373f8429c1b0570f26c31c3d084330e0c3f6fe83f15",
    "_pytest.main.Session.pytest_collectstart": "bcd2d6b3082c4a77f602a5453a9e551669491ef8a505ee9f8efab75710de15ac",
    "_pytest.main.Session.pytest_runtest_logreport": "d3003ff2a48eccec1ec963a0786c4619b1775d95e78dd081a31ccbbe0d5e7473",
    "_pytest.main.pytest_collect_directory": "681454321faaf96bc7fd65e5eceb0e55b4f4825e63e4bc7c9a4ec971f850d0a6",
    "_pytest.python.pytest_collect_directory": "7d337767579e97d39cf47b6abe040675a80a967bf39e27e1aa309c3fc4c7372a",
    "_pytest.python.pytest_collect_file": "8812fc7a1632f71df0f2aaea1e61b011e8293b41166135b9e8561088a7ff22f3",
    "_pytest.doctest.pytest_collect_file": "674f6e18c5e7e3596fbadd8c77f6f6e78f409fa931e48e3bc113b340ed0596ba",
    "_pytest.main.pytest_ignore_collect": "7329f1c31d9a480829163bd7d1a3083b3ffe434553edbc2c3ff7a3636b41cf08",
    "_pytest.capture.CaptureManager.pytest_make_collect_report": "d2f4f10b82e12a841c41bd07310902cd727c044ac502611f99afd6b8f81de122",
    "_pytest.terminal.TerminalReporter.pytest_collectreport": "1e4d932bbc21fa9f4b68e25bdbd0cf5dce6ff8d6c508a19463083dc532e8e946",
}
_HOOK_HASHES = {
    "9.1.1": {
        **_COMMON_HOOK_HASHES,
        "_pytest.runner.pytest_make_collect_report": "dd5756e160df76070b1cdbabf033ce39b5a5392320106eb42409b2bd82022d08",
        "_pytest.fixtures.FixtureManager.pytest_make_collect_report": "29629dfaf02a19320d591003af61b89743f472fb2e370dc23067ee71f0b786d3",
        "_pytest.cacheprovider.LFPlugin.pytest_collectreport": "52a840fb38a24163aa35e4adea902fe4e1206c19d4b8b51a2984b27c71129bc9",
        "_pytest.junitxml.LogXML.pytest_collectreport": "a6e2a28d17f0451198c7403519336b38c2952b8ef2804d4f9a8206b4b6d73d2b",
        "xdist.remote.WorkerInteractor.pytest_collectreport": _XDIST_COLLECTREPORT_SHA256S,
    },
    "9.2.0": {
        **_COMMON_HOOK_HASHES,
        "_pytest.runner.pytest_make_collect_report": "c77fb7fd1e18c912bcdcc98721427702ace6f974883bc5fb58540a1b1d2c670e",
        "_pytest.fixtures.FixtureManager.pytest_make_collect_report": "e892d6afc45832a3cc2c590003b1ad48f21ff353dbdd414dbbf0869bf4cb70a8",
        "_pytest.cacheprovider.LFPlugin.pytest_collectreport": "9e434c0e34f67a81790dc16e645184865fd588e18dd1dfd3de3efc448b425435",
        "_pytest.junitxml.LogXML.pytest_collectreport": "6c682ef55cc744046521f5a570996a0add9a15376b4f9f83b1f35b9134506ecc",
        "xdist.remote.WorkerInteractor.pytest_collectreport": _XDIST_COLLECTREPORT_SHA256S,
    },
}


def _hash(function):
    return hashlib.sha256(inspect.getsource(function).encode()).hexdigest()


def _hooks(config):
    return tuple(
        (
            impl.function,
            getattr(impl.function, "__code__", None),
            impl.wrapper,
            impl.hookwrapper,
        )
        for name in _HOOKS
        for impl in getattr(config.hook, name).get_hookimpls()
    )


def _options(config):
    return (
        tuple(config.args),
        tuple(config.getini("python_files")),
        tuple(config.option.ignore or ()),
        tuple(config.option.ignore_glob or ()),
        config.option.collect_in_virtualenv,
        getattr(config.option, "doctestmodules", False),
        tuple(getattr(config.option, "doctestglob", ()) or ()),
        tuple(
            getattr(config.option, name, False)
            for name in ("pyargs", "keepduplicates", "lf", "failedfirst", "debug")
        ),
    )


def _verified_module_function(function, expected_sha256, preamble=""):
    if hasattr(function, "__wrapped__"):
        return False
    source = inspect.getsource(function)
    if hashlib.sha256(source.encode()).hexdigest() != expected_sha256:
        return False
    code = function.__code__
    flags = sum(
        getattr(__future__, name).compiler_flag
        for name in __future__.all_feature_names
        if code.co_flags & getattr(__future__, name).compiler_flag
    )
    module_code = compile(
        preamble + source,
        "<verified discovery helper>",
        "exec",
        flags=flags,
        dont_inherit=True,
        optimize=sys.flags.optimize,
    )
    compiled = next(
        value
        for value in module_code.co_consts
        if type(value) is CodeType and value.co_name == function.__name__
    )
    return _same_code(code, compiled)


def _verified_xdist_worker_hook(function):
    if (
        function.__module__ != "__channelexec__"
        or function.__qualname__ != "WorkerInteractor.pytest_collectreport"
        or hasattr(function, "__wrapped__")
        or function.__defaults__ is not None
        or function.__kwdefaults__ is not None
        or function.__closure__ is not None
    ):
        return False
    try:
        remote = importlib.import_module("xdist.remote")
        reference = remote.WorkerInteractor.pytest_collectreport
        if (
            hasattr(reference, "__wrapped__")
            or _hash(reference) not in _XDIST_COLLECTREPORT_SHA256S
        ):
            return False
        return _same_code(function.__code__, reference.__code__)
    except (ImportError, OSError, TypeError, AttributeError, ValueError):
        return False


def _qualifies_parent(parent: Path, count: int) -> bool:
    if count >= MIN_FILES:
        return True
    if count < 2:
        return False
    try:
        with os.scandir(parent) as entries_iter:
            entry_count = sum(
                1 for _ in itertools.islice(entries_iter, MIN_SAVED_SCANS)
            )
    except OSError:
        return False
    return (
        entry_count >= MIN_LARGE_DIR_ENTRIES
        and (count - 1) * entry_count >= MIN_SAVED_SCANS
    )


def install_ignore_collect(session, state):
    config = session.config
    state["ignore_collect_reuses"] = 0
    if type(config) is not Config:
        return
    try:
        orig_ignore = main_module.pytest_ignore_collect
        orig_in_venv = main_module._in_venv
        orig_absolutepath = main_module.absolutepath
        orig_fnmatch_ex = main_module.fnmatch_ex
        orig_fnmatch = fnmatch.fnmatch
        orig_getoption = Config.getoption
        orig_getini = Config.getini
        orig_getconftest_pathlist = Config._getconftest_pathlist
        if not _verified_module_function(
            orig_ignore, _IGNORE_COLLECT_SHA256, "import fnmatch\n"
        ) or not _verified_module_function(orig_in_venv, _IN_VENV_SHA256):
            return
        matching_impls = [
            impl
            for impl in config.hook.pytest_ignore_collect.get_hookimpls()
            if impl.function is orig_ignore
            and not impl.wrapper
            and not impl.hookwrapper
        ]
        if len(matching_impls) != 1:
            return
        target_impl = matching_impls[0]
    except (
        OSError,
        TypeError,
        AttributeError,
        ValueError,
        SyntaxError,
        StopIteration,
    ):
        return

    cached_ignore_key = None
    cached_ignore_set = frozenset()
    cached_glob_key = None
    cached_glob_tuple = ()

    def fast_ignore_collect(collection_path: Path, current_config: Config):
        nonlocal \
            cached_ignore_key, \
            cached_ignore_set, \
            cached_glob_key, \
            cached_glob_tuple
        if (
            current_config is not config
            or type(collection_path) is not _PATH_TYPE
            or main_module.pytest_ignore_collect is not orig_ignore
            or main_module._in_venv is not orig_in_venv
            or main_module.absolutepath is not orig_absolutepath
            or main_module.fnmatch_ex is not orig_fnmatch_ex
            or fnmatch.fnmatch is not orig_fnmatch
            or Config.getoption is not orig_getoption
            or Config.getini is not orig_getini
            or Config._getconftest_pathlist is not orig_getconftest_pathlist
            or "getoption" in vars(config)
            or "getini" in vars(config)
            or "_getconftest_pathlist" in vars(config)
        ):
            restore_ignore()
            return orig_ignore(collection_path, current_config)

        if collection_path.name == "__pycache__":
            return True

        conftest_ignores = config._getconftest_pathlist(
            "collect_ignore", path=collection_path.parent
        )
        excludeopt = config.getoption("ignore")
        if excludeopt:
            cwd = os.getcwd()
            key = (cwd, tuple(excludeopt))
            if key != cached_ignore_key:
                cached_ignore_set = frozenset(orig_absolutepath(x) for x in excludeopt)
                cached_ignore_key = key
            else:
                state["ignore_collect_reuses"] += 1
            if (conftest_ignores and collection_path in conftest_ignores) or (
                collection_path in cached_ignore_set
            ):
                return True
        elif conftest_ignores and collection_path in conftest_ignores:
            return True

        conftest_globs = config._getconftest_pathlist(
            "collect_ignore_glob", path=collection_path.parent
        )
        excludeglobopt = config.getoption("ignore_glob")
        if conftest_globs or excludeglobopt:
            path_str = str(collection_path)
            if conftest_globs and any(
                orig_fnmatch(path_str, str(glob)) for glob in conftest_globs
            ):
                return True
            if excludeglobopt:
                cwd = os.getcwd()
                gkey = (cwd, tuple(excludeglobopt))
                if gkey != cached_glob_key:
                    cached_glob_tuple = tuple(
                        str(orig_absolutepath(x)) for x in excludeglobopt
                    )
                    cached_glob_key = gkey
                if any(orig_fnmatch(path_str, glob) for glob in cached_glob_tuple):
                    return True

        allow_in_venv = config.getoption("collect_in_virtualenv")
        is_dir = collection_path.is_dir()
        if is_dir:
            if not allow_in_venv and orig_in_venv(collection_path):
                return True
            norecursepatterns = config.getini("norecursedirs")
            if any(orig_fnmatch_ex(pat, collection_path) for pat in norecursepatterns):
                return True

        return None

    def restore_ignore():
        if target_impl.function is fast_ignore_collect:
            target_impl.function = orig_ignore

    target_impl.function = fast_ignore_collect
    if RUNTIME_KEY is not None:
        config.stash.setdefault(RUNTIME_KEY, {})["fast_ignore_collect"] = (
            fast_ignore_collect
        )
    config.add_cleanup(restore_ignore)


def install(session, state):
    config = session.config
    install_ignore_collect(session, state)
    state.update(discovery_status="fallback", directory_reuses=0)
    if len(config.args) < 2 or any(
        getattr(config.option, name, False)
        for name in (
            "pyargs",
            "keepduplicates",
            "lf",
            "failedfirst",
            "doctestmodules",
            "debug",
        )
    ):
        return
    try:
        paths = [Path(arg).absolute() for arg in config.args]
        groups = Counter(path.parent for path in paths)
        parents = {
            parent
            for parent, count in groups.items()
            if _qualifies_parent(parent, count)
        }
        # Overlapping parents rebuild child collectors and change fixture visibility.
        if not parents or any(
            parent in groups for child in groups for parent in child.parents
        ):
            return
        if len(set(paths)) != len(paths) or any(
            "::" in arg
            or path.suffix != ".py"
            or path.resolve() != path
            or not path.is_file()
            for arg, path in zip(config.args, paths, strict=True)
        ):
            return
        method_hashes = _METHOD_HASHES.get(pytest.__version__)
        hook_hashes = _HOOK_HASHES.get(pytest.__version__)
        if (
            method_hashes is None
            or hook_hashes is None
            or (
                Session.collect,
                Session._collect_one_node,
                Dir.collect,
                Package.collect,
            )
            != _METHODS
            or "_collect_one_node" in session.__dict__
            or tuple(map(_hash, _METHODS)) != method_hashes
        ):
            return
        fast_ignore = (
            config.stash.get(RUNTIME_KEY, {}).get("fast_ignore_collect")
            if RUNTIME_KEY is not None
            else None
        )
        hooks = _hooks(config)
        for function, _, _, _ in hooks:
            if fast_ignore is not None and function is fast_ignore:
                continue
            if _verified_xdist_worker_hook(function):
                continue
            name = f"{function.__module__}.{function.__qualname__}"
            expected = hook_hashes.get(name)
            digest = _hash(function)
            matched = (
                digest in expected
                if isinstance(expected, frozenset)
                else digest == expected
            )
            if hasattr(function, "__wrapped__") or not matched:
                return
        options = _options(config)
        plugins = frozenset(config.pluginmanager.get_plugins())
        codes = tuple(function.__code__ for function in _METHODS)
    except (OSError, TypeError, AttributeError, ValueError):
        return
    original = session._collect_one_node
    cached = {}
    validated_epoch = None

    def accelerated(node, handle_dupes=True):
        nonlocal validated_epoch
        if (
            state["discovery_status"] != "active"
            or Session._collect_one_node is not _METHODS[1]
        ):
            state["discovery_status"] = "fallback"
            restore()
            return session._collect_one_node(node, handle_dupes)
        if handle_dupes or type(node) not in (Dir, Package) or node.path not in parents:
            return original(node, handle_dupes)
        if session._collection_cache is not validated_epoch:
            cached.clear()
            parts = session._initial_parts
            if len(parts) != len(paths) or any(
                part.path != path
                or part.parts
                or part.parametrization
                or part.module_name
                for part, path in zip(parts, paths, strict=True)
            ):
                state["discovery_status"] = "fallback"
            validated_epoch = session._collection_cache
        if (
            state["discovery_status"] != "active"
            or _hooks(config) != hooks
            or _options(config) != options
            or frozenset(config.pluginmanager.get_plugins()) != plugins
            or tuple(function.__code__ for function in _METHODS) != codes
            or (
                Session.collect,
                Session._collect_one_node,
                Dir.collect,
                Package.collect,
            )
            != _METHODS
            or "collect" in node.__dict__
        ):
            cached.clear()
            state["discovery_status"] = "fallback"
            restore()
            return session._collect_one_node(node, handle_dupes)
        try:
            stat = node.path.stat()
            current = (stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns)
        except OSError:
            cached.pop(node, None)
            return original(node, handle_dupes)
        entry = cached.get(node)
        if (
            entry is not None
            and session._collection_cache is entry[1]
            and current == entry[2]
        ):
            node.ihook.pytest_collectstart(collector=node)
            state["directory_reuses"] += 1
            # This is still a new file argument, not a duplicate argument.
            return entry[0], False
        report, duplicate = original(node, handle_dupes)
        if report.passed:
            cached[node] = (report, session._collection_cache, current)
        else:
            cached.pop(node, None)
        return report, duplicate

    def restore():
        if session.__dict__.get("_collect_one_node") is accelerated:
            del session._collect_one_node

    config.add_cleanup(restore)
    session._collect_one_node = accelerated
    state["discovery_status"] = "active"
