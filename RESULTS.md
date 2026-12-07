# Evidence and optimization decisions

Boorst targets duplicate ASCII parameter-ID bookkeeping, a narrow explicit-file
directory-discovery plan, and guarded native AST assertion rewriting and location
batching. Enabling it is not evidence of a speedup.
See [README measurements](README.md#performance-evidence) for three-run full-pytest
synthetic results. These results do not predict application CI duration.

## Optimization decisions

| Proposal | Decision and evidence |
| --- | --- |
| Python-first package with a native extra | Deferred. The universal wheel already installs without Rust and retains Python directory reuse. An extra cannot select another wheel of the same distribution; splitting the native distribution needs installation and full-run evidence. |
| Linear IDs and directory reuse upstream | Algorithms are relevant. The ID helper already avoids rebuilding the occupied-ID set per collision. Broader directory changes must preserve collector identity and fixture visibility. No upstream change is included. |
| Replace implementation fingerprints with sample probes | Rejected. A few examples cannot establish arbitrary callback, hidden-ID, strict-ID, or large-batch equivalence. Source verification is retained and runtime code is checked too. Unchanged recognized implementations within pytest 7/8/9 can activate across patch releases. |
| Explain or retune the 64-ID / 32-file cutoffs | Explained as conservative eligibility bounds. Sparse and dense collisions have different costs; no universal crossover or new cutoff is claimed. Version 0.1.3 keeps 32 files for small directories and allows `2..31` explicit sibling files when a bounded directory scan (`<= 512` entries) observes at least 128 entries and `(count - 1) * entries >= 512`. |
| Attribute stock fallbacks and show largest batches | Implemented. Reasons are counted without repeating ID callbacks; `-v` reports a bounded list of the 10 largest observed batches. Unsupported activation stays unpatched. |
| Aggregate xdist counters | Implemented. Worker snapshots replace prior snapshots, and totals exclude controller counters. Counts represent actual repeated worker collection. Missing output from crashed workers cannot be counted. |
| Check discovery guards once per epoch | Rejected. A plugin or collector method can change within the same collection epoch. Live checks preserve stock fallback for those changes. |
| Enable Windows directory reuse | Deferred pending parity validation. Windows native-ID wheels remain supported; there is no established Windows-specific discovery defect. |
| Borrow Rust keys and reduce allocations | Deferred. Borrowing immutable input keys can reduce allocations, but changes must preserve the evolving occupied-ID set. No additional whole-run gain of at least 5% is demonstrated. |
| Add phase, module, and fixture-setup profiling | Implemented as `--boorst-profile` (extended with exclusive `pytest_fixture_setup` attribution and setup counts in 0.1.6). Reports collection, test loop, setup/call/teardown sums, exclusive fixture setup sums, and the 10 largest module collection and fixture setup totals across workers. Reported wall times cover observed hook spans, and module/fixture totals subtract nested collect-report and fixture-setup calls. Outer plugin wrappers may add work outside those spans. Startup imports require Python's separate import-time tracing. |
| Collection parity controls | A prepared-checkout harness alternates three stock/enabled collection pairs and verifies exact ordered IDs, collection errors and exit status. Existing full-run synthetic CI gates remain; collection checks alone do not establish a speedup. |
| Collect once / partition files under xdist | Deferred. Stock xdist relies on matching worker inventories and numeric item indices. Partitioning would require a scheduler and change collection-hook inputs, rather than being a transparent adapter. |
| Rewrite `--lf` to failing files | Rejected. Stock already skips unrelated imports in supported cases; stale cached node IDs can make unconditional file narrowing select a different set of tests. |
| Lazy-load third-party plugins by option use | Rejected as a default. Plugins may supply autouse fixtures or hooks without any command-line flag. Option use cannot establish that a plugin is unnecessary. |
| Directory reuse in xdist workers and JUnit XML runs | Implemented in 0.1.3 (extended across verified `pytest-xdist 3.0.2–3.8.0` worker hooks in 0.1.6). Verifies stock `LogXML.pytest_collectreport` and worker `__channelexec__.WorkerInteractor.pytest_collectreport` (matched by source hash and compiled bytecode against `xdist.remote`), both of which ignore passing collector reports. |
| Support `pytest-xdist 3.x` range and header/fallback diagnostics in `--boorst-schedule` | Implemented in 0.1.6. Replaces the single `pytest-xdist == 3.8.0` gate with verified source and runtime-bytecode fingerprints across `pytest-xdist 3.0.2–3.8.0` (and unchanged `3.x` patch releases), preserving module `__future__` compiler flags across Python 3.10–3.14 and reporting enabled/fallback status (including detected `pytest-xdist` version) in both `pytest_report_header` and `pytest_terminal_summary`. |
| Pre-index `--ignore` paths and gate `_in_venv` on directories | Implemented in 0.1.3. Verified stock `pytest_ignore_collect` caches `frozenset(absolutepath(x) for x in excludeopt)` keyed live by `(os.getcwd(), tuple(excludeopt))` and skips `_in_venv` file probes on non-directories. |
| Ephemeral cross-worker rewritten-bytecode cache under `PYTHONDONTWRITEBYTECODE=1` | Implemented in 0.1.3 for POSIX CPython 3.14 (`pytest 9.1.1` / `9.2.0`) with local `popen` xdist (`>= 2` workers, `>= 16` cold files). Workers pre-warm disjoint shards into a controller-owned `0700` temp directory removed at session teardown; syntax errors and warning-emitting modules bypass caching. |
| Move cold-cache AST assertion rewrite pass into single-pass native Rust | Implemented in 0.1.5 for GIL-enabled CPython 3.14 (`pytest 9.1.1` / `9.2.0`). Replaces Python `AssertionRewriter.run` and second-pass location filling with an atomic preflighted Rust AST rewriter that stamps coordinates at node allocation via `Py_tp_new`, preserving `ast.dump(..., include_attributes=True)`, bytecode, `co_positions()`, and `CoverageData` branch-arc equivalence while declining atomically to stock on tuple-assertion warnings or modified AST/runtime state. |
| Cache `FixtureManager.getfixtureinfo` or `inspect.signature` | Rejected. Profiling measured `getfixtureinfo` and `_signature_from_callable` at `0.45%–0.48%` of synthetic full runs (`10–11 ms`) and `0.72%–1.21%` of a 2,415-test production-style full run (`177–297 ms`), below the 5% full-run gate. |
| Further defer or cache `install_native` cold verification | Rejected. Lazy standby in 0.1.2 already avoids verification on warm `.pyc` caches, and cold first-module verification takes `24.53 ms` median (`< 0.5%` of cold multi-module runs). |

The callback-mutation regressions cover both native ASCII and stock Unicode
paths: the current batch preserves the code a stock frame entered, while the
next batch observes the replacement and restores stock dispatch. Worker reporting,
errors, repeated invocation, and profiler cleanup have focused compatibility
coverage. GitHub CI supplies the full interpreter/platform validation gate.

## Assertion-location batching

Version 0.1.0 adds module-batched location updates to verified fresh-file assertion
rewriting on pytest 9.1.1 and GIL-enabled CPython 3.14, and version 0.1.2 extends
this path to pytest 9.2.0 (including checked-hash `.pyc` headers and operand walrus
rewriting), defers full source/schema verification until the first rewritten module,
and permits `coverage.py` on `sys.monitoring.COVERAGE_ID` when only `PY_START` is
enabled globally and rewriter/AST code objects have no local monitoring events.
A private rewriter subclass retains pytest's generated assertion code and batches
location updates at module boundaries. The native helper validates supported AST types,
metadata and coordinates before applying writes. A decline replays stock updates.

Other pytest/Python versions retain existing ID/discovery behavior and stock
assertion rewriting. Modified methods or AST metadata, `sys.settrace` or
`sys.setprofile` instrumentation, non-coverage `sys.monitoring` tools, local
monitoring events on rewriter/AST helpers, unsupported configuration, missing native
helpers and the assertion-pass hook use stock rewriting. Tuple-assertion warnings flush pending locations before continuing
with stock updates. Direct `rewrite_asserts` calls retain stock behavior.

Five alternating fresh-process pairs on macOS ARM64, CPython 3.14.7 and pytest
9.1.1 used 32 modules, 256 tests and 4,096 assertions. Times cover complete pytest
runs. Separate observation runs confirmed exact ordered IDs, phase outcomes and
exit codes.

| Synthetic workload | Stock | Enabled | Change in wall time |
| --- | ---: | ---: | ---: |
| Cold rewritten-bytecode cache | 1.1090 s | 0.9177 s | 17.25% less |
| Warm rewritten-bytecode cache | 0.2231 s | 0.2537 s | 13.74% more (31 ms) |

The cold run used 32 native module batches; the warm run used none. Adapter
verification has a startup cost even when cached bytecode avoids rewriting.
[Raw samples and candidate source hashes](benchmarks/results/assertion-batches-local.json)
identify the measured 0.1.0 candidate implementation. In 0.1.2 on macOS ARM64,
CPython 3.14.7 and pytest 9.2.0 across five alternating pairs of the same 32-module,
4,096-assertion workload, cold plain runs measured 1.3511 s stock versus 1.1450 s
enabled (15.26% less, 32 native batches), cold `--cov --cov-branch` runs measured
1.8581 s stock versus 1.4706 s enabled (20.86% less, 32 native batches, with exact
line and branch coverage parity), and warm plain runs with lazy standby measured
0.3121 s stock versus 0.3238 s enabled (11.8 ms difference, zero native batches).
These short synthetic runs do not predict real-project or CI gains. The
historical ID/discovery receipts below predate this implementation.

## Version 0.1.3 multi-worker and discovery measurements

Measurements below ran on macOS ARM64, CPython 3.14.7, `pytest 9.2.0`, `pytest-xdist 3.8.0`
and `pytest-cov 7.1.0` with `PYTHONDONTWRITEBYTECODE=1` and isolated caches. Synthetic
workloads used five alternating fresh-process pairs; large-directory application-suite
slices (43 non-database unit modules with 1,252 tests, and an 8-module 231-test slice,
inside a 3,943-file `tests/` directory) used three alternating fresh-process pairs.
All comparisons verified matching pass counts, exit codes, and—where coverage was
enabled—exact `CoverageData` line and branch arc sets.

| Workload (`PYTHONDONTWRITEBYTECODE=1`) | Stock | Boorst 0.1.2 | Boorst 0.1.3 | Change vs Stock (vs 0.1.2) |
| --- | ---: | ---: | ---: | ---: |
| 64 modules, 8,192 assertions, `-n 4` (ephemeral sharded cache) | 9.4512 s | 8.1216 s | 2.9730 s | 68.54% less (63.39% less) |
| 64 modules, 8,192 assertions, `-n 8` (ephemeral sharded cache) | 15.3361 s | 12.9355 s | 3.1698 s | 79.33% less (75.50% less) |
| 64 modules, 8,192 assertions, `-n 8 --cov --cov-branch` | 19.9630 s | 15.7342 s | 8.5770 s | 57.04% less (45.49% less) |
| 64 explicit files in 1,024-file dir, `-n 4 --junitxml` | 10.5001 s | 10.8638 s | 1.9877 s | 81.07% less (81.70% less) |
| 8 explicit files in 1,024-file dir, serial `--junitxml` | 0.6949 s | 0.7360 s | 0.3356 s | 51.71% less (54.40% less) |
| 8 explicit files in 1,024-file dir, `-n 4 --junitxml` | 1.7107 s | 1.8670 s | 0.8285 s | 51.57% less (55.62% less) |
| Directory `tests/` (1,024 files, 160 `--ignore`), serial | 9.1712 s | 8.3544 s | 5.4049 s | 41.07% less (35.30% less) |
| Directory `tests/` (1,024 files, 160 `--ignore`), `-n 4` | 13.9991 s | 14.5337 s | 4.3077 s | 69.23% less (70.36% less) |
| 8 explicit modules in 3,943-file dir + 160 `--ignore`, serial `--junitxml` | 134.1467 s | 139.3632 s | 8.1111 s | 93.95% less (94.18% less) |
| 43 explicit modules in 3,943-file dir, `-n 4 --junitxml` | 43.5131 s | 48.2668 s | 13.9073 s | 68.04% less (71.19% less) |

When those same 43 application modules (3,490 assertions) ran in an isolated 43-file
directory where directory discovery was already small and non-test dependency imports
dominated collection, `-n 8` measured 27.7753 s stock, 24.3365 s on 0.1.2, and
24.0497 s on 0.1.3 (13.41% less than stock, 1.18% less than 0.1.2). Ephemeral caching
accelerates test-module assertion rewriting and compilation; it does not cache
ordinary application imports when `PYTHONDONTWRITEBYTECODE=1` is set.

## Version 0.1.5 native AST assertion-rewriting measurements

In 0.1.3, stage profiling of cold-cache `_rewrite_test` across 32 modules (4,096
assertions) on macOS ARM64, CPython 3.14.7 and `pytest 9.2.0` showed that irreducible
C file reads, `ast.parse`, and `compile` accounted for only 28.0%–35.4% of rewrite
time, while 64.6%–72.0% remained in Python `AssertionRewriter.run` visitor object
construction plus the second-pass `LocationPlan.fill_batches` dictionary walk and
repeated per-file AST class checks. Version 0.1.5 moves the module AST rewrite pass
and inline 4-tuple coordinate stamping into a single preflighted Rust pass
(`LocationPlan.rewrite_module`), used by both single-worker `_rewrite_test` and xdist
ephemeral shard pre-warming.

Five rotating three-way fresh-process trials (`stock`, `0.1.3`, and `0.1.5`) ran on
macOS ARM64, CPython 3.14.7, `pytest 9.2.0`, `coverage 7.18.0`, `pytest-cov 7.1.0`,
and `pytest-xdist 3.8.0` with `PYTHONDONTWRITEBYTECODE=1` and isolated caches. The
rich realistic suite exercises boolean short-circuiting (`and` / `or`), calls with
varargs and keyword arguments, chained comparisons, walrus (`:=`) operands, attribute
and subscript loads, unary/binary operators, and formatted assertion messages. All
trials verified matching pass counts, exit status, and—for `--cov --cov-branch`
workloads—exact `CoverageData` line and branch arc equality.

| Cold `PYTHONDONTWRITEBYTECODE=1` workload | Stock | Boorst 0.1.3 | Boorst 0.1.5 | Change vs Stock (vs 0.1.3) |
| --- | ---: | ---: | ---: | ---: |
| Simple 32 modules (4,096 assertions), serial | 1.8689 s | 1.7682 s | 0.9349 s | 49.98% less (47.13% less) |
| Simple 32 modules (4,096 assertions), serial `--cov --cov-branch` | 2.0158 s | 2.0484 s | 1.1545 s | 42.73% less (43.64% less) |
| Rich 32 modules (4,096 assertions), serial | 2.9590 s | 2.5743 s | 1.4074 s | 52.44% less (45.33% less) |
| Rich 32 modules (4,096 assertions), serial `--cov --cov-branch` | 3.1529 s | 3.4119 s | 2.3562 s | 25.27% less (30.94% less) |
| Rich 64 modules (8,192 assertions), serial | 5.5289 s | 4.6359 s | 2.3606 s | 57.30% less (49.08% less) |
| Rich 64 modules (8,192 assertions), `xdist -n 4` | 10.3739 s | 3.7732 s | 1.7772 s | 82.87% less (52.90% less) |

In the standard two-way `benchmarks/assertions.py --repeats 5` cold/warm harness (32
modules, 256 tests, 4,096 assertions), cold plain runs measured 1.8350 s stock versus
0.8186 s enabled (55.39% less, 32 native batches), cold `--cov --cov-branch` runs
measured 2.0047 s stock versus 0.9868 s enabled (50.78% less, 32 native batches), and
warm `--cov --cov-branch` runs with lazy standby measured 0.3799 s stock versus
0.3818 s enabled (1.9 ms difference, zero native batches). Suites whose runtime is
dominated by importing large third-party packages or executing fixtures and I/O will
see smaller proportional full-run changes.

## Non-daemon acceleration experiments

Filtering, reporting and scheduling measurements below used isolated prototypes.
**None passed their final 5% full-run improvement gate.** The preliminary 10.72%
scheduling result was excluded from acceptance because the guarded five-pair
comparison did not reproduce it. These measurements do not establish speedups
available with `--boorst`. Duration ordering and bounded phase aggregation are now
available separately as `--boorst-schedule` and `--boorst-batch-reporting`;
the original measurements remain unchanged.
The linked JSON retains the original prototype decision at measurement time.

All full runs used the same 1,413-test workload on macOS ARM64, CPython 3.14.7
and pytest 9.1.1. Timings include fresh interpreter
startup. Runs used a fixed random seed and isolated caches; comparisons were
run sequentially. Positive improvement means a lower candidate median.

| Experiment | Baseline | Candidate | Improvement | Decision |
| --- | ---: | ---: | ---: | --- |
| Rust batch `-k 'not pickle'` matching | 7.067 s | 7.208 s | -1.99% | Reject: matching itself was only 0.11% of baseline time. |
| Rust batch `-m 'not slow'` matching | 7.231 s | 7.480 s | -3.44% | Reject: matching itself was only 0.04% of baseline time. |
| Rust batched phase totals | 7.223 s | 7.177 s | +0.63% | Prototype only; bounded implementation is a separate experimental opt-in below. |
| Cached duration ordering of xdist scope groups | 4.098 s | 4.073 s | +0.61% | Experimental opt-in only; five pairs did not reproduce the preliminary gain. |

Filtering used two runs per mode and selector. The keyword case selected 1,302
tests; the marker case selected all 1,413. All measured selected IDs, deselection
batches, phase outcomes and exit codes matched. An additional 84,588 expression
comparisons and 60 fresh-process pairs covered pytest 7.4.4, 8.4.1 and 9.1.1.
These checks do not establish compatibility with arbitrary plugins or custom
items: those production guards were incomplete. Stock matching took about 8 ms
for keywords and 3 ms for markers. Eliminating it entirely would still fall far
short of the full-run target on this corpus. Two samples cannot reliably attribute
the observed whole-process slowdowns to the matching implementation.

Phase aggregation kept pytest's regular reporting hooks and compared two Python
runs around one batched Rust run. All 1,413 test IDs and 4,235 phase records
matched, including outcomes and xfail status. A separate 300,000-record component
test, with five trials per variant, took 46 ms in Python, 49 ms with one Rust call
per record and 60 ms with Rust batching. Existing Boorst aggregation already uses
simple Python additions; allocating and converting a batch adds work.

Scheduling used four workers with xdist 3.8.0 and preserved `loadscope` grouping,
worker inventories and within-group ordering. It intentionally changed group
execution order, so it uses a separate opt-in. A preliminary three-pair
screen suggested 10.72%, but five alternating pairs with the guarded installed
wheel measured only 0.61%. Every candidate run confirmed activation; all runs
matched ordered collections and sorted node/phase/outcome/xfail records, with
successful exits. The learning run took another 4.490 s and is excluded from the
comparison. Duration history was frozen for the comparison; the receipt retains
its hash, not its values or per-worker timing. This Python scheduling policy did
not demonstrate a qualifying gain, and it is not a Rust acceleration claim.

[Samples, parity hashes and prototype identities](benchmarks/results/acceleration-ideas-local.json)
retain the preliminary result alongside the longer comparison. The summary is
evidence for these local decisions, not a standalone reproduction package or a
prediction for another project's CI. Native AST-only collection and cross-run
fixture reuse remain outside the transparent-plugin scope: they would need to
preserve dynamic collectors, hooks, fixture visibility and teardown behavior.

## Bounded reporting implementation

`--boorst-batch-reporting` is an explicit experimental profiler option. Its bounded
256-record buffer replaces the unbounded feasibility prototype measured above.
It retains pytest's normal reporting and uses Python when the native helper is
unavailable or cannot handle the values.

Three rotating trials on macOS ARM64, CPython 3.14.7 and pytest 9.1.1 fed 300,000
prebuilt synthetic report objects through the profiler and its final snapshot:

| Aggregation implementation | Median |
| --- | ---: |
| Existing direct Python accumulation | 39.698 ms |
| Bounded batching with an equivalent Python helper | 60.447 ms |
| Bounded batching with the Rust helper | 58.863 ms |

All totals matched exactly. The Rust variant processed 300,000 records in 1,172
batches. The Python batching comparison substitutes an equivalent Python helper
behind the same dispatcher; its counters count helper calls, not Rust calls.
Rust batching was slower than existing direct Python accumulation in this test.
This component result does not establish an end-to-end benefit.
[Samples and source identities](benchmarks/results/batched-reporting-component.json)
record this comparison; the earlier full-run result belongs to the prototype.

A combined installed-wheel check used the same 1,413-test workload with four xdist
workers and `loadscope`. Stock profiling, first-run learning and warm duration
ordering collected the same 1,413 items and produced identical outcomes for all
4,235 phase reports. Both enabled runs confirmed native aggregation of every
report, with totals matching an independent observer. This was a compatibility
check, not a speed measurement. A universal-wheel smoke check also confirmed
Python reporting fallback and learning followed by warm duration ordering.

## Reproduce collection controls

Prepare the project's own test dependencies in an isolated environment and keep
its pytest version and configuration. From a Boorst checkout, pass that environment's
Python and store the raw receipt outside the project checkout:

```sh
python benchmarks/corpus.py path/to/public-project --python path/to/environment/python --output path/to/private-receipt.json -- tests/
```

Receipts contain commands, dependency versions, source commit and dirty status,
raw timings, Boorst counters, ordered IDs and hashes. They can include local paths
and exception text; review and sanitize a summary before sharing it. A failed
collection is retained explicitly and never presented as a successful benchmark.
