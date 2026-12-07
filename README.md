# pytest-boorst

Guarded Rust-powered acceleration for pytest, targeting:

- **Cold-cache AST assertion rewriting** — single-pass native Rust assertion AST rewriting and inline location stamping on verified CPython 3.14 (`pytest 9.1.1` / `9.2.0`), including `coverage.py` (`sys.monitoring`) branch-coverage runs.
- **Multi-worker `PYTHONDONTWRITEBYTECODE=1` runs** — worker-sharded ephemeral rewritten-bytecode caching across local `pytest-xdist` workers on Linux and macOS without writing `.pyc` files into the project tree.
- **Explicit file selection & large directories** — sibling directory-report reuse (including `pytest-xdist` workers and `--junitxml`) and pre-indexed `--ignore` / virtualenv filtering on Linux and macOS.
- **Large duplicate parameter-ID batches** — linear ASCII parameter-ID deduplication in Rust across `pytest 7/8/9` on CPython `3.10–3.14`.

Suites with warm bytecode caches, unique IDs, small batches, ordinary small-directory
arguments, or time spent mainly importing heavy third-party dependencies and running
fixtures/tests can see little gain or slight overhead. See the [measured results](#performance-evidence).

Pytest keeps control of test collection, fixtures, execution, and reporting.
Acceleration is opt-in and requires a recognized pytest implementation.

## Install and run

From your project directory, with its test dependencies already installed in its
virtual environment, install from PyPI and run with uv:

```sh
uv pip install --upgrade --no-deps pytest-boorst
uv run --no-sync pytest --boorst -q tests/
```

Or, with your project's virtual environment activated, use pip:

```sh
python -m pip install --upgrade --no-deps pytest-boorst
pytest --boorst -q tests/
```

Both work in POSIX shells and PowerShell. Use your usual pytest arguments in place
of `-q tests/`, or omit them to use your project's configured test selection.
`--no-deps` preserves your installed pytest and other dependencies. `--boorst`
enables guarded acceleration for that pytest run, using your existing configuration
and leaving your lockfile unchanged.

Native wheels cover macOS Intel/ARM64, Windows x86-64/x86/ARM64, and Linux
glibc/musl on x86-64/x86/ARM64. See the [platform matrix](CONTRIBUTING.md#platform-wheels).
Other platforms can install the universal Python wheel: it retains the guarded
directory optimization on supported Linux/macOS environments and uses stock IDs.

ID, directory and assertion-rewriting acceleration stay disabled when `--boorst` is omitted and `PYTEST_BOORST=1` is unset. Use
`-p no:boorst` to prevent plugin loading; uninstalling the package restores ordinary
pytest behavior. If plugin autoload is disabled, load it explicitly with
`pytest -p boorst --boorst -q tests/`.

The environment variable `PYTEST_BOORST=1` and the portable module command
`python -m pytest_boorst` also enable acceleration for existing integrations.

[GitHub releases](https://github.com/dnikolayev/pytest-boorst/releases) trigger the full CI
matrix, then publish its tested distributions to PyPI using Trusted Publishing.
Release assets contain the same wheels, source distribution and SHA-256 manifest.

## Compatibility boundary

The parameter-ID adapter is explicitly tested on **pytest 7.4.4, 8.4.2, 9.0.2, 9.0.3,
9.1.1, and 9.2.0 on CPython 3.10–3.14 with the GIL enabled**. Other pytest 7/8/9 releases
can activate only when the original method's source matches a verified implementation
from the same major version and its runtime code matches that source. Unknown or
modified implementations and missing or unloadable native extensions use stock
parameter IDs. Replacing the original method's code between batches stops ID
acceleration. The adapter restores its owned patch at session cleanup.
Installation does not require changing an already-installed pytest version.
On older releases without pytest's Stash API, the plugin falls back quietly.

Only duplicate batches of at least 64 resolved, exact ASCII strings enter Rust.
The 64-ID and 32-file cutoffs are conservative eligibility bounds; measurements
have not established them as universal performance crossover points.
Small batches, unique IDs, Unicode, string subclasses, hidden IDs, and strict-ID
errors use pytest behavior. Pytest still resolves custom IDs and calls user hooks
exactly once. Unexpected native computation errors propagate rather than rerunning
callbacks or hiding a bug.

Pytest 7 uses its original suffix rules, including collisions with existing IDs;
pytest 8 and 9 retain their collision-avoidance rules. Strict-ID errors are
preserved on pytest 9, and hidden parameter IDs stay with pytest on releases
that provide them. Pytest 7 already has linear duplicate bookkeeping, so its
native helper may provide little full-run improvement.

On **pytest 9.1.1 and 9.2.0, CPython 3.10–3.14, Linux and macOS**, directory discovery can
reuse successful reports for directories with at least 32 distinct `.py` files
passed as plain arguments, or at least 2 distinct `.py` files inside a large parent
directory (`>= 128` entries with `(count - 1) * entries >= 512`). Groups may be
interleaved across several directories; smaller groups retain stock discovery.
Selected parent directories must not contain one another. On the same supported
POSIX environments, Boorst also indexes repeated `--ignore` paths as a set and skips
redundant virtualenv directory probes on regular files inside verified stock
`pytest_ignore_collect`. These Python optimizations avoid recreating sibling
collectors or re-normalizing ignore lists for every entry. They need no native
extension and do not change the arguments, import unrequested tests, or replace file
collection.

Directory reuse requires verified stock directory methods and discovery/report
hooks (including verified stock JUnit XML and `pytest-xdist` worker `pytest_collectreport`
hooks). Custom discovery/report hooks, modified methods, selectors, duplicate paths, symlinks,
overlapping parent directories, doctest-module mode, last-failed/failed-first modes, and debug
tracing use stock discovery. Changed hooks, plugins, or collection options stop
reuse; changed directory metadata invalidates the report. Windows currently uses
stock discovery because directory reuse has not been validated there; this does
not establish a Windows-specific defect. Plugins inspecting discarded collectors or pytest's private
collection-cache layout are outside this guarded compatibility boundary.

On **pytest 9.1.1 and 9.2.0 and GIL-enabled CPython 3.14**, `--boorst` also executes
the cold-cache AST assertion rewrite pass and stamps generated assertion-node locations
directly in Rust at module boundaries, falling back to module-batched location updates
or stock rewriting when needed.
Plugin installation stays on lightweight standby until a module actually needs
rewriting, avoiding source-compilation overhead when bytecode caches are warm.
On Linux and macOS under `PYTHONDONTWRITEBYTECODE=1` with local `popen` `pytest-xdist`
workers (`>= 2` workers and `>= 16` cold candidate test files), workers shard
pre-warming through the same native Rust rewriter and share rewritten module code
through a session-scoped `0700` temporary directory cleaned up when the session ends,
without writing `.pyc` files to the project tree; modules that raise syntax errors or
emit rewrite/parse warnings bypass the ephemeral cache so every worker executes stock
diagnostics.
Pytest's global rewriter class and direct `rewrite_asserts` calls retain
their usual behavior.

Modified source/runtime code, custom AST classes or metadata, `sys.settrace` or
`sys.setprofile` instrumentation, non-coverage `sys.monitoring` tools, local
monitoring events on rewriter/AST helpers, unsupported configuration and
unavailable native helpers use stock assertion rewriting. Standard `coverage.py`
execution on CPython 3.14 (`sys.monitoring` `PY_START` without tracing pytest or
stdlib AST internals) remains eligible for native rewriting and preserves line and
branch coverage arcs. The assertion-pass hook uses stock rewriting; tuple-assertion
warnings decline atomic native module rewriting before mutation so stock warning
diagnostics execute unchanged. Native declines fall back to stock locations. Other
pytest/Python versions retain their existing ID/discovery paths and stock assertion
rewriting. The summary reports the assertion adapter's status and reason, native
batches, assertions, fallback batches, and any ephemeral cross-worker cache hits.
This native rewriting path has no universal speedup guarantee.

These paths use narrowly guarded private pytest methods. The tested compatibility
boundary does not establish compatibility with every possible third-party plugin
or modification of pytest internals. Tests cover ordered IDs, phase outcomes,
coverage, asyncio, xdist, callbacks, errors, and repeated invocation.

On releases with the Stash API, the header reports activation or fallback.
The summary reports native ID batches, stock batches, and reused directory reports.
An `active` header means the adapter is installed; it does not prove that any batch
qualified or that the run became faster. Stock batches observed by the adapter are
attributed to cutoff, non-ASCII/unsupported IDs, already unique IDs, strict IDs,
resolution errors, or a method change. Unsupported activation reports its reason
without patching pytest merely to count stock batches.

With `-v`, the summary lists up to 10 largest observed ID batches, including their
nodeids, sizes, and native/stock reasons. Under xdist, the controller sums worker
counters and labels verbose batch entries by worker. These counters describe actual
work across workers: each worker normally collects the suite, so the same batch can
be counted more than once. Worker totals exclude controller-local counters. A worker
that crashes before publishing its output cannot contribute its missing counters.

## Experimental duration scheduling

With pytest-xdist 3.x installed (verified across 3.0.2–3.8.0, plus unchanged 3.x patch releases), enable cached duration ordering explicitly:

```sh
pytest -n auto --dist=loadscope --boorst-schedule -q tests/
```

The first successful complete run learns setup/call/teardown durations in pytest's
cache. Later runs prioritize scope groups with larger estimated totals. Xdist still
owns collection, worker dispatch, group membership, within-group order and fixture
setup/teardown. Group execution order and worker assignment can change, including
how often session/module fixtures are instantiated across workers. Cache persistence
between CI runs is needed to use previously learned durations.

This option works independently of `--boorst`; neither option enables the other.
It requires CPython 3.10–3.14 with the GIL, pytest 7/8/9, and verified stock
`pytest-xdist` 3.x `LoadScopeScheduling` and `DSession` scheduler code. Other scheduler plugins, unknown or modified implementations,
serial runs, another distribution mode, a disabled cache provider, or
`--no-loadscope-reorder` retain stock scheduling. Missing history uses stock order;
new tests use the median known duration. Failed, interrupted, incomplete or crashed
runs do not replace the cached history. A cache write failure does not change test
outcomes; unreadable history makes the next run learn again. Both the session header
(at default or verbose output) and the terminal summary report activation or the
specific fallback reason, including the detected `pytest-xdist` version when
scheduler verification declines.

Suites with skewed module/class durations tend to benefit more from longest-first
scope ordering than suites with uniform group durations. The guarded four-worker comparison on a 1,413-test workload measured **0.61% less
time** across five pairs; an earlier 10.72% result did not reproduce. This is a Python scheduling
policy, not a Rust speedup or an established 5% improvement. Measure it on your own
suite before adopting it. See the [experiment results](RESULTS.md#non-daemon-acceleration-experiments).

## Inspect a run

Use the optional profiler with the same pytest arguments:

```sh
uv run --no-sync pytest --boorst --boorst-profile -q tests/
```

`--boorst-profile` also works without `--boorst` to observe stock collection and
execution. It reports:

- Wall time since `pytest_sessionstart`, collection wall time, and test-loop wall time.
- Reported `setup`, `call`, and `teardown` duration sums, plus exclusive `Fixture setup seconds (sum)` from `pytest_fixture_setup`.
- The 10 largest module collection totals (exclusive collect-report work per module, including its class collectors).
- The 10 largest fixture setup totals (exclusive `pytest_fixture_setup` seconds across workers, annotated with fixture scope, defining module/directory when non-root, and setup execution count `[N setups]`).

Comparing these numbers separates collection bottlenecks from fixture and test-body
bottlenecks:

- **Collection-bound suites** (`Collection wall` or `Worker collection seconds` large relative to `Test loop wall`): check `Top module collection seconds` for modules importing heavy dependencies at top level, or enable `--boorst` on Python 3.14 / `pytest 9.1.1+` when cold assertion rewriting, `PYTHONDONTWRITEBYTECODE=1` multi-worker runs, or large explicit file lists dominate.
- **Fixture-bound suites** (`Reported setup` / `Fixture setup seconds` or `Reported teardown` large relative to `Reported call`): check `Top fixture setup seconds` and each fixture's `[N setups]` count. A high `[N setups]` count on a `function`-scoped fixture highlights candidates for broader scoping (`module` / `session`) or lighter test resets. Under `pytest -n auto` (default `--dist=load`), compare `module`-scoped fixture counts with the number of modules using the fixture and `class`-scoped fixture counts with the number of test classes using the fixture: counts above those baselines indicate cross-worker splitting. `--dist=loadscope` (optionally paired with `--boorst-schedule`) keeps each class or non-class module scope group on one worker—note that separate test classes in the same module form distinct `loadscope` groups and can still duplicate a `module`-scoped fixture across workers, so use `--dist=loadfile` when all tests in a module must stay on one worker. For a non-parametrized `session` fixture, `[N setups]` reflects one setup per active `xdist` worker that requests it (parametrized session fixtures execute once per parameter value on each requesting worker). Yield-fixture finalizers appear in `Reported teardown seconds (sum)`.

Collection and test-loop wall times cover the observed hook spans; outer
third-party wrappers can perform additional work outside them. Setup and teardown
phase sums also include non-fixture `pytest_runtest_setup` / `pytest_runtest_teardown`
hooks, which explains any gap between `Reported setup seconds (sum)` and
`Fixture setup seconds (sum)`. Under xdist, worker collection time and phase/fixture
totals are sums across workers and can exceed elapsed wall time. Crashed workers may
leave missing worker-local observations.

Interpreter, plugin and early conftest imports precede these hooks. Use Python's
separate tracing when investigating startup:

```sh
python -X importtime -m pytest --boorst-profile --collect-only
```

Profiling adds observation overhead, so compare stock/enabled timing without the
profiler and inspect phases in a separate run. See [optimization decisions and
collection controls](RESULTS.md) for the current evidence and limits.

## Experimental batched profiling

```sh
pytest --boorst-batch-reporting -q tests/
```

This enables the profiler and batches only Boorst's setup/call/teardown duration
totals through Rust. It buffers at most 256 phase records, preserves addition order,
and flushes before snapshots and session completion. Pytest's ordinary report hooks,
terminal output and JUnit reports still receive every test report normally.

It works independently of `--boorst` and `--boorst-profile`. The summary identifies
native aggregation or Python fallback. Unsupported runtimes, unavailable native
helpers, custom report values and native errors use Python accumulation. The
universal wheel therefore remains usable without Rust. Existing profiler behavior
is unchanged when this option is omitted.

Batching has **no demonstrated overall speedup**. A three-trial, 300,000-record
component comparison measured 39.7 ms for direct Python aggregation, 60.4 ms for
Python batching and 58.9 ms for Rust batching. These are aggregation timings, not
full pytest run times. See [measurements and limits](RESULTS.md#bounded-reporting-implementation).

To combine the existing acceleration, duration scheduling and batched profiling:

```sh
pytest --boorst -n auto --dist=loadscope --boorst-schedule --boorst-batch-reporting -q tests/
```

## Development

Install uv and Rust, then:

```sh
uv sync --locked --python 3.14
uv run --no-sync maturin develop --release --locked
uv run --no-sync ruff check .
uv run --no-sync ruff format --check .
uv run --no-sync pytest
cargo fmt --check
cargo clippy --locked --all-targets -- -D warnings
cargo test --locked --lib
```

`uv.lock` and `Cargo.lock` pin the development environments. Maturin builds the
PyO3 extension (compatible with Rust `1.85+`, verified in CI). GitHub CI installs built
wheels and tests Python 3.10–3.14 on Linux, plus macOS and Windows smoke coverage, and
rebuilds the source distribution against `pytest 9.2.0`.
The Linux Python 3.10–3.14 wheel lanes also run ID, plugin-integration, profiler, scheduling and installed-wheel
smoke checks with pytest 7.4.4, 8.4.2, and 9.1.1 in separate environments (including the full suite on 9.1.1). The Python 3.12
lane also runs the complete suite with pytest 9.0.2 and 9.0.3, plus `pytest-xdist 3.6.1` compatibility checks across pytest 7.4.4 and 9.2.0.
Normal wheel-installation checks preserve pytest 6.2.5 in a separate environment
and compare fallback IDs and phase outcomes against stock pytest.
An independent benchmark job retains raw timings and CPU/memory observations.

## Performance evidence

All timings below measure **complete fresh-process pytest runs** (interpreter startup,
collection, fixtures, execution, and reporting), never isolated microbenchmarks alone.
Percentages are computed from unrounded medians, and every comparison verifies matching
test outcomes, exit codes, and—when coverage is enabled—exact `CoverageData` line and
branch-arc sets. Synthetic results isolate specific pytest bottlenecks and do not
predict overall application CI duration.

| Optimization | Supported scope | Why it helps |
| --- | --- | --- |
| Native AST assertion rewriting (`0.1.5`) | `pytest 9.1.1` / `9.2.0`, CPython 3.14 (GIL) | Replaces Python `AssertionRewriter` AST visitor churn and second-pass location walks with a single preflighted Rust pass using `Py_tp_new` and inline 4-tuple coordinate stamping. |
| Ephemeral `xdist` bytecode cache (`0.1.3`) | `pytest 9.1.1` / `9.2.0`, CPython 3.14, POSIX, `xdist >= 2` | Under `PYTHONDONTWRITEBYTECODE=1`, workers pre-warm disjoint file shards in Rust and share rewritten bytecode via a session-scoped `0700` temp directory. |
| Directory-report reuse & `--ignore` indexing (`0.1.0`–`0.1.3`) | `pytest 9.1.1` / `9.2.0`, CPython 3.10–3.14, POSIX | Reuses sibling collector listings across explicit file arguments (including `xdist` workers and `--junitxml`) and pre-indexes `--ignore` paths as a set. |
| Duplicate-ID bookkeeping (`0.1.0`) | `pytest 7` / `8` / `9`, CPython 3.10–3.14 (GIL) | Avoids quadratic occupied-ID set reconstruction on colliding ASCII `@pytest.mark.parametrize` IDs (`>= 64` parameters). |

### Native AST assertion rewriting (version 0.1.5)

Five rotating three-way fresh-process trials (`stock`, `0.1.3`, and `0.1.5`) ran on
macOS ARM64, CPython 3.14.7, `pytest 9.2.0`, `coverage 7.18.0`, `pytest-cov 7.1.0`, and
`pytest-xdist 3.8.0` with `PYTHONDONTWRITEBYTECODE=1` and isolated caches. The rich
suite exercises boolean short-circuiting (`and` / `or`), calls with `*args` and keyword
arguments, chained comparisons, walrus (`:=`) operands, attribute and subscript loads,
unary/binary operators, and formatted assertion messages:

| Cold `PYTHONDONTWRITEBYTECODE=1` workload | Stock `pytest` | Boorst `0.1.3` | Boorst `0.1.5` | Change vs Stock (vs `0.1.3`) |
| --- | ---: | ---: | ---: | ---: |
| Simple 32 modules (4,096 assertions), serial | 1.8689 s | 1.7682 s | **0.9349 s** | **49.98% less** (47.13% less) |
| Simple 32 modules (4,096 assertions), serial `--cov --cov-branch` | 2.0158 s | 2.0484 s | **1.1545 s** | **42.73% less** (43.64% less) |
| Rich 32 modules (4,096 assertions), serial | 2.9590 s | 2.5743 s | **1.4074 s** | **52.44% less** (45.33% less) |
| Rich 32 modules (4,096 assertions), serial `--cov --cov-branch` | 3.1529 s | 3.4119 s | **2.3562 s** | **25.27% less** (30.94% less) |
| Rich 64 modules (8,192 assertions), serial | 5.5289 s | 4.6359 s | **2.3606 s** | **57.30% less** (49.08% less) |
| Rich 64 modules (8,192 assertions), `xdist -n 4` | 10.3739 s | 3.7732 s | **1.7772 s** | **82.87% less** (52.90% less) |

In the standard two-way `benchmarks/assertions.py --repeats 5` cold/warm control (32
modules, 256 tests, 4,096 assertions), cold plain runs measured **1.8350 s** stock
versus **0.8186 s** enabled (**55.39% less**, 32 native batches), cold `--cov --cov-branch`
runs measured **2.0047 s** stock versus **0.9868 s** enabled (**50.78% less**, 32 native
batches), and warm `--cov --cov-branch` runs with lazy standby measured **0.3799 s**
stock versus **0.3818 s** enabled (`1.9 ms` difference, zero native batches).

### Multi-worker caching and large-directory discovery (version 0.1.3)

Measured on macOS ARM64, CPython 3.14.7, `pytest 9.2.0`, `pytest-xdist 3.8.0`, and
`pytest-cov 7.1.0` with `PYTHONDONTWRITEBYTECODE=1` across five alternating fresh-process
pairs (three pairs for the 3,943-file application-layout directory slices):

| Cold `PYTHONDONTWRITEBYTECODE=1` workload | Stock `pytest` | Boorst `0.1.3` | Time change |
| --- | ---: | ---: | ---: |
| 64 modules, 8,192 simple assertions, `-n 8` | 15.3361 s | 3.1698 s | 79.33% less |
| 64 modules, 8,192 simple assertions, `-n 8 --cov --cov-branch` | 19.9630 s | 8.5770 s | 57.04% less |
| 64 explicit files in 1,024-file dir, `-n 4 --junitxml` | 10.5001 s | 1.9877 s | 81.07% less |
| 8 explicit files in 1,024-file dir, serial `--junitxml` | 0.6949 s | 0.3356 s | 51.71% less |
| Directory `tests/` (1,024 files, 160 `--ignore`), `-n 4` | 13.9991 s | 4.3077 s | 69.23% less |
| 8 explicit modules in 3,943-file dir + 160 `--ignore`, serial `--junitxml` | 134.1467 s | 8.1111 s | 93.95% less |
| 43 explicit modules in 3,943-file dir, `-n 4 --junitxml` | 43.5131 s | 13.9073 s | 68.04% less |

See [detailed evidence, historical 0.1.0/0.1.2 progression, and rejected experiments](RESULTS.md).

### Parameter-ID and sibling-directory baselines

The CI baseline measurements below used Ubuntu 24.04, CPython 3.14.8, `pytest 9.1.1`,
and Boorst `0.1.0a2` (three fresh full pytest runs per workload):

| Synthetic workload | Stock pytest | Boorst enabled | Time change |
| --- | ---: | ---: | ---: |
| 10,000 duplicate parameter IDs | 8.491 s | 6.685 s | 21.3% less |
| 10,000 colliding numeric-suffix IDs | 8.291 s | 6.495 s | 21.7% less |
| 384 explicit sibling test files | 7.755 s | 1.003 s | 87.1% less |
| 384 files across four directories (`0.1.0a4`, macOS ARM64 / 3.14.7) | 1.963 s | 0.973 s | 50.4% less |
| 10,000 unique IDs (control) | 6.526 s | 6.511 s | 0.2% less |
| 8 IDs (control) | 0.244 s | 0.248 s | 1.7% more |

Most ID savings come from the linear algorithm: the optimized Python comparison took
6.739 s for duplicate IDs, versus 6.685 s with Rust (the isolated helper took 6.40 ms
in Python and 4.34 ms in Rust). Unique and small controls made zero native ID calls.

Both CI harnesses verify exact ordered node IDs, setup/call/teardown outcomes and
exit codes. CI requires at least 10% duplicate-workload improvement and 5%
directory-workload improvement on CPython 3.14.8.
Sources: [ID measurements](https://github.com/dnikolayev/pytest-boorst/blob/v0.1.0a10/benchmarks/results/alpha2-python314-ids-ci.json),
[directory measurements](https://github.com/dnikolayev/pytest-boorst/blob/v0.1.0a10/benchmarks/results/alpha2-python314-discovery-ci.json),
[multi-directory measurements](https://github.com/dnikolayev/pytest-boorst/blob/v0.1.0a10/benchmarks/results/alpha4-multiple-directories-local.json), and the
[successful CI run](https://github.com/dnikolayev/pytest-boorst/actions/runs/37696156274).

Reproduce locally with Python 3.14 and a release build:

```sh
uv sync --locked --python 3.14
uv run --no-sync maturin develop --release --locked
uv run --no-sync python benchmarks/assertions.py --repeats 5
uv run --no-sync python benchmarks/assertions.py --repeats 5 --coverage
uv run --no-sync python benchmarks/run.py --size 10000 --repeats 3
uv run --no-sync python benchmarks/discovery.py --repeats 3
uv run --no-sync python benchmarks/discovery.py --directories 4 --repeats 3 --output benchmark-results-multiple-directories.json
```

See [benchmark methodology](benchmarks/README.md) for detailed compatibility
controls and historical synthetic measurements.
