# Native Intel macOS A/B synchronization plan

Status: local preparation and offline validation complete. The coordinating agent obtained authorization for one standard native Intel measurement job; this preparation did not dispatch or execute it.

## Question and scope

The historical 43h37m value is `17h * 13.326100 / 5.194917`, not a measured Mainnet completion time. The historical Intel GUI Regtest median was 13.326100 seconds. Its additional time was distributed across startup, headers, and body activation; a startup-only explanation is insufficient.

Compare the current En.12 baseline, source `12ed17dbb76b3d260aa24a1323ad43c91628eeb6`, against one minimal Intel-only candidate that selects the existing dedicated ValidationTaskRunner. Retain the current Intel drain=0 policy in the first candidate. Do not combine UI throttling, cache, peer-window, App Nap, build flags, or consensus changes in the same comparison.

Build baseline and candidate using the same chosen native Xcode compiler, SDK, dependencies, compiler/link flags, deployment target, and packaging procedure. The published En.12 cross-compiled runtime is the independently pinned fixed sender, not the scored receiver baseline. Each baseline and candidate has a CLI and native Cocoa GUI. Pin source/tree, archive and executable SHA-256 values. Do not substitute historical En.10 timing as the current baseline.

## Host and execution boundary

- Preferred minimum: one standard native `macos-15-intel` hosted measurement job, if the user authorizes it. Reuse that one host for every baseline/candidate trial. No product matrix, non-Intel jobs, instruction emulation, Larger Runner, or paid add-on.
- No dispatch, workflow mutation, remote launch, runner registration, or billable allocation until authorization. Public repository, runner class, billing allowance, and actual availability must be confirmed by the coordinating agent. No assumption of unlimited or free capacity is made here.
- Use prebuilt, pinned baseline/candidate binaries. A job executes measurements and evidence collection only. Product CI remains off unless the user separately changes that instruction.
- Record exact CPU, logical CPUs, RAM, macOS version, runner image, native architecture, translation state, disk free space and compiler/package provenance. Capture failed preflight and failed trials too.
- Use native Cocoa, not offscreen/Xvfb. Keep UI/window state and settings isolation identical. Set a fresh HOME/CFFIXED_USER_HOME and XDG settings for every trial. Record application/window state where observable; do not silently force QoS or disable App Nap in scored cases.

## Fixed scored protocol

Use the existing SHA256d Regtest 100,000-block fixture, raw SHA-256 `93dd96da0a4cefa7895639f8aa64e10daf04b6f57b01e7299fd76e7b7bb5e1a6`, with genuine PRESYNC and the same exact tip/chainwork. Fresh receiver data for every trial; one fixed baseline En.12 CLI sender executable for all variants. Sender import and correctness preparation remain outside the receiver clock.

Run four matched pairs per interface, 16 scored trials total, sequentially on the same host. Alternate A/B then B/A order; alternate CLI/GUI order between pairs. The full fixed order is in `schedule.json`. Preserve every scheduled trial, including cold first trials and failures. Do not repeat until a favorable median appears. Do not run CLI and GUI concurrently on the four-CPU host.

Keep debug disabled from launch (`-debug=0`). Use release-default workers, database cache, proof cache, XOR, and networking policies. Fixture-only isolation, `-assumevalid=0`, pinned minimum work, fixed mock time and `-checkblockindex=0` remain identical. The first candidate does not change Regtest policy via an extra sharedibd flag.

Timer: process creation immediately before Popen through first RPC confirming exact height=100000, tip and chainwork with initialblockdownload=false. Retain first RPC, first positive same-peer PRESYNC, first complete accepted header chain, endpoint and log IBD-latch timestamps. Derive startup, firstRPC-to-fullheaders, and fullheaders-to-endpoint durations without assuming non-overlapping header/body work.

After the endpoint, require independent tip proof, exact serialized UTXO commitment, stock full-depth VerifyDB level 4 and clean RPC shutdown/reaping for every owned sender and receiver. All checks retain the existing failure behavior. Preparation, profiling, VerifyDB, UTXO hashing and clean shutdown are excluded from scored duration. Never stop an unrelated process.

Report all trial durations, per-interface medians, paired percentage changes and phase breakdowns. A small, inconsistent change is inconclusive. Check correctness first and avoid claiming Mainnet hours from this fixture. Keep raw receipts even if a trial is invalid or a candidate regresses.

## Unscored attribution

After scored trials, run separate baseline and candidate GUI profile cases, optionally CLI controls. No profiled duration contributes to a speedup result. The prepared `sample-owned-macos.py` module starts `/usr/bin/sample` for the explicitly owned receiver PID when full headers are observed. It records a three-second, one-millisecond sample, plus the harness process CPU/I/O counters. It does not sample the whole machine or unrelated applications.

Inspect validation notification stacks, scheduler tasks, Qt main-thread work/queue pressure, mutex waits and CPU consumption. Identify a scheduler mechanism only when the stacks/counters and A/B behavior support it. App Nap or a Cocoa startup cause requires separate evidence; the historical logs do not prove either. If the short profile misses the activation interval, mark it inconclusive instead of modifying scoring or treating an empty sample as proof.

## Optional real Testnet7 check

A verified real-Yespower 4096-block fixture already exists at `/home/ak/.cache/codex-tmp/20261128T221732-6eda28770fb5/producer-4096/testnet7.dat`, with metadata at the same directory's `fixture.json`. The portable probe is `/home/ak/.cache/codex-tmp/20261128T221732-6eda28770fb5/testnet7_probe.py` and already accepts independent sender/receiver source pins.

If it can be added to the same authorized Intel host without another build or paid allocation, run a fixed A/B and B/A pair per interface (eight additional short trials). Reuse the exact fixture and one fixed baseline sender, native Cocoa, debug-off defaults and full correctness checks. It exercises real Yespower and shared Testnet policy. Keep this dataset separate from Regtest and do not scale either to total Mainnet duration. If unavailable, explicitly record not run; do not generate a new long chain or prolong the job indefinitely.

## Prepared local files

All files below are in `/home/ak/.cache/codex-tmp/20261129T082730-fae772874706/timing/`:

- `regtest-native-ab.py`: copied validated debug-off adapter, with explicit runtime label and independent sender source pin. No workload, scoring, correctness, flag or deadline changes.
- `en8-regtest-presync.py`: byte-identical original process/fixture harness, retaining its existing identity verification.
- `resource_metrics.py` and OS counter modules: byte-identical original owned-PID counter readers.
- `sample-owned-macos.py`: optional separate unscored receiver stack sampler.
- `schedule.json`: fixed 16-trial matched sequence; execution_authorized=false is a status marker, not permission.
- `pins.template.json`: fill actual immutable source/tree/archive/executable pins before any run; null fields block reproducible execution.
- `harness-provenance.json`: original/copy hashes and explicit adapter-only changes.

The copied adapter accepts `--runtime-label`, `--runtime-source`, `--runtime-tree`, `--sender-runtime-source`, independent sender/receiver executable hashes, and actual archive hash. Use one `--trials 1` invocation per schedule row with an unused absolute work directory; GUI rows add `--gui --gui-arg=-choosedatadir=0`. A profile invocation also adds `--profiler .../sample-owned-macos.py` and writes to an independent unscored directory.

The original adapter hardcoded En.10 metadata and checked the sender log against the receiver source. The copy fixes those provenance-only assumptions so a fixed En.12 sender can serve a different candidate receiver without weakening binary/log identity checks. Keep the entire bundle private to the measurement artifact until reviewed; it is not a product source change.


## Paired orchestrator and build reuse

The prepared `/home/ak/.cache/codex-tmp/20261129T082730-fae772874706/timing/native-intel-paired.py` accepts `--baseline-bin DIR --candidate-bin DIR --sender-bin FILE --pins JSON --fixture FILE --fixture-info JSON --output NEWDIR`. Without `--execute` it prints the fixed plan and starts no native process. `--execute` is a mechanical run switch; it does not replace the coordinating agent's obligation to obtain execution authorization.

The schema-2 pin template maps `variants.A/B.cli/gui.member` and archive paths relative to the corresponding binary root. Every executable and archive hash is checked. Both variant build-profile objects must match and include compiler, SDK/dependency digests, optimization/link flags, deployment target and Qt profile. The source-scope receipt and patch must be hash-pinned and refer to the same baseline/candidate commits. The candidate permits exactly eight existing Apple-ARM guard widenings across seven files: `src/init.cpp` (two), `src/scheduler.cpp`, `src/scheduler.h`, `src/util/task_runner.h`, `src/validationinterface.cpp`, `src/validationinterface.h`, and `src/test/scheduler_tests.cpp` (one each). Each exact `#if defined(__APPLE__) && defined(__aarch64__)` becomes `#if defined(__APPLE__) && (defined(__aarch64__) || defined(__x86_64__))`. This extends the existing worker class, construction, lifecycle declarations, shutdown, and its test to Intel. All implementation bodies remain identical; Apple ARM and non-Apple predicates retain their behavior. `src/validation.cpp` remains byte-identical, preserving Intel drain=0. Architecture scope is a source-review assertion, not something the benchmark infers from execution time.

The fixed sender is independently pinned to the published En.12 CLI executable. It is unchanged across all trials. Sender performance is excluded from the receiver startup clock but its CPU counters remain available to detect contention. A receiver drawn from the published En.12 release can be an additional unscored control; it must not replace the fresh same-toolchain baseline A.

The orchestrator retains every scored case, source identities, phases, process counters, tip/UTXO/VerifyDB qualification and clean-stop receipts. No profile timing enters its score array. A missing callback-backlog counter is reported as null, not guessed. Any unverified cleanup stops subsequent launches. It emits a bounded per-case JSON line and a final `INTEL_AB_RESULT_JSON` containing medians and all paired results. Separate `INTEL_AB_PROFILE_JSON` lines carry bounded stack excerpts. Keep complete local job logs and JSON receipts; do not upload executables, fixture/data directories or binary artifacts, and do not activate paid artifact storage.

Reuse `/home/ak/.cache/codex-tmp/20261128T223519-242dea74a051/MACOS-LOCAL-RELEASE.md` and the sealed `/home/ak/.cache/codex-tmp/20261128T223519-242dea74a051/frozen-v3/cross-macos-local.sh` recipe. The retained profile uses Clang/LLD 19.1.7, Xcode 26.1.1 SDK, static Qt 6.8.3, macOS 14.0 deployment, `-O3`, ThinLTO, BUILD_GUI=ON and two linker workers. It creates the existing native app bundle and ad-hoc signatures.

Important: `/home/ak/.cache/codex-tmp/20261128T223519-242dea74a051/frozen-v3/build-macos.sh` pins baseline source/tree internally. Do not modify the frozen/shared helper. Make one private helper copy that accepts explicit expected source/tree pins, preserves clean-source and build-profile verification, then use that identical helper for both baseline and candidate. Reuse verified read-only SDK/dependency inputs, but use separate clean generated build directories. Exact source paths, helper hash, compiler flags and receipts must accompany both archives. Product CI is not needed to build these local measurement inputs.

Historical Intel sender preparation took approximately 5.5–7.8 seconds per case and full-depth receiver VerifyDB took approximately 7.8–17.4 seconds. Sixteen complete scored cases plus separate profiles therefore need a provisional 15–25 minute job budget after transfers, with host variability explicitly allowed. These are planning estimates, not a runtime guarantee or a billing estimate.


## Final pinned candidate scope

Baseline: `12ed17dbb76b3d260aa24a1323ad43c91628eeb6`, tree `a1c24722ca83e284a2215d7b660987aa210f5314`.
Candidate: `81cea22f5b64ea541bf13b7947c47c6b55795dc5`, tree `5784d9d91c80a28b502bceb9f5aca03e0a8dc686`.

The schema-2 `source_scope` pins the full Git patch and coordinating review receipt. The orchestrator rejects an extra path, wrong per-file substitution count, a removed line other than the exact old guard, an added line other than the exact widened guard, or a changed baseline/candidate source/tree. Seven files are necessary because the class, interface declarations and stop lifecycle were originally Apple-ARM-only; changing construction alone would not build on Intel. It is still one platform-selection change with no implementation rewrite.


## Native unit validation and offline interface checks

The active native driver is `/home/ak/.cache/codex-tmp/20261129T082730-fae772874706/native-job/.github/intel-native/run-native-intel.sh`. Its fresh A and B snapshots each include `bin/test_bitcoin`. Before timing, run both `validationinterface_tests` and `scheduler_tests` on each snapshot using `--report_level=short --log_level=test_suite`. The candidate additionally runs `scheduler_tests/validation_worker_capacity_and_shutdown` explicitly, proving the newly widened Intel guard exposes and executes that test. Do not request this candidate-only case from the baseline, where its old ARM-only guard intentionally excludes it.

Unit tests run outside scored timing, sequentially with no measurement process active. Preserve real pass/failure output and do not substitute Linux test results for the native Intel run. The driver keeps test output in ordinary job logs and does not upload binaries or caches. Passing these focused suites does not imply the complete project CI suite ran.

Offline parser validation is recorded at `/home/ak/.cache/codex-tmp/20261129T082730-fae772874706/timing/offline-schema-check/report.json`. It parsed all six retained historical Intel CLI/GUI trials, checked endpoint and phase field names, verified exact proof/UTXO/VerifyDB and clean-stop shapes, rejected deliberately broken cleanup fields and wrong runtime-source pins, and exercised the fixed 16-row A/B schedule using historical data solely as schema fixtures. Those recycled rows are not new measurements and must never be published as an A/B speedup.

The native driver's schema-2 pin writer was exercised with explicitly synthetic files and a codesign-call stub; no native process ran. It produced compatible fields, and the paired preflight rejected changed build profiles, sender sources and archive digests. The full same-host codesign checks and actual node execution remain native-job obligations. Measured serialized case receipts were approximately 5.8 KiB and the synthetic small-result payload approximately 5.3 KiB, suitable for bounded ordinary job-log records.
