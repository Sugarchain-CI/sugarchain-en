# Native Intel callback batching comparison

## Scope and immutable sources

Baseline A: source `12ed17dbb76b3d260aa24a1323ad43c91628eeb6`, tree `a1c24722ca83e284a2215d7b660987aa210f5314`.
Candidate B: source `91b52b9bc3abef870b1b9f07538acbc60e1012be`, tree `ba4896784f8e77426617ac3b65ab14d65a6e00f0`.

The product change increases the existing Intel macOS SerialTaskRunner scheduler-turn callback cap from 8 to 16, with a comment update. The one-millisecond deadline, stop checks, FIFO order, callback destruction behavior, backpressure watermark and other platforms remain unchanged. A new Intel-guarded `serial_callbacks_yield_to_ready_scheduler_tasks` test checks that an already ready scheduler task is not postponed after the callback turn deadline expires. The previous dedicated-worker experiment is absent.

The reviewed full patch changes only `src/scheduler.cpp` and `src/test/scheduler_tests.cpp`. Its SHA-256 is `1602cdcd34cf08ca7360f691f70a02454d31677be7a2df78ba2579cc30409cb4`. The copied scope receipt adds independent baseline/candidate file hashes to the coordinating agent's review and records the original review digest. Runtime source-scope validation checks both immutable commits/trees, exact file identities, the exact product cap/comment substitution, existing Intel/deadline/stop context, and the 41-line test addition inside the existing Intel guard. No source edit or Git action is performed by this bundle.

## Matched native builds

Build A and B with identical native Xcode compiler, SDK, dependency inputs, O3, ThinLTO, static Qt 6.8.3, deployment target and source/build paths. Record actual compile commands and input fingerprints. Snapshot A executables before candidate checkout and rebuild all changed inputs. Independently verify source/tree and generated build version for each snapshot. The published En.12 CLI is the fixed sender, pinned independently by archive and executable hashes. It is not the scored baseline receiver.

Both GUI snapshots use the packaged native Cocoa app. Preserve their own real unstripped symbol tables after deployment copy and verify UUID and executable text identity before/after the copy. Symbol metadata must match its own A or B binary; never apply symbols from a different compiler build or release. Ad-hoc code-sign both packaged apps and verify their signatures and native Intel architecture before timing.

## Unchanged fixed timing protocol

Use the authentic SHA256d Regtest 100,000-block fixture, raw SHA-256 `93dd96da0a4cefa7895639f8aa64e10daf04b6f57b01e7299fd76e7b7bb5e1a6`. Run exactly four matched A/B pairs for CLI and four for GUI, 16 scored cases total, using the fixed schedule in `schedule.json`. Alternate AB/BA and interface order. Keep every case and outlier. Do not repeat or change trial counts to obtain a favorable outcome.

Use fresh isolated receiver data, genuine same-peer PRESYNC, debug disabled from launch, default resources and identical fixture-only flags. Time process creation through the first RPC observing exact height=100000, tip and chainwork with initialblockdownload=false. Preserve first RPC, positive PRESYNC, full-header and endpoint observations. Sender preparation and post-score validation remain outside the clock.

Every scored and profile case must retain independent tip proof, full-depth stock VerifyDB4, exact serialized UTXO commitment and controlled RPC shutdown/reaping without forced termination. A bad cleanup stops further launches. Profile durations never enter the score array. Retain phase, runtime-source and debug-off evidence in bounded per-case JSON log records, plus a final small summary. No binaries, source payloads, chain directories or caches are uploaded as artifacts.

## Predeclared acceptance and profiles

Accept a performance claim only with at least 5% GUI median reduction, candidate faster in at least three of four GUI pairs, no CLI median regression above 5%, and all required correctness/unit gates passing. Correctness success alone is insufficient. These criteria do not change after results.

After scored cases, run one separate unscored GUI profile for each variant. The owned receiver is sampled for three requested seconds at one millisecond after complete headers. Full bounded sample text is retained in ordinary job logs, with symbol/UUID identity evidence. No unrelated process is sampled. The profiler receipt's collection_seconds spans until its finish call; it is not the actual sampling duration or attributable overhead. Profiling cannot establish Mainnet hours.

Run `validationinterface_tests` and `scheduler_tests` on both native snapshots before timing, with an explicit exit receipt for each invocation. On B, explicitly run the new `scheduler_tests/serial_callbacks_yield_to_ready_scheduler_tasks` case and confirm its enabled-test discovery. Do not request the old dedicated-worker case: it is not part of this candidate. The shell stage wrapper must propagate failures from every command, including commands inside shell functions.

## Interface and evidence

The paired entry point is `/home/ak/.cache/codex-tmp/20261129T082730-fae772874706/batch-timing/native-intel-paired.py`. Its CLI, schema-2 package layout and 16-case schedule match the previous validated orchestration. Use `--baseline-bin DIR --candidate-bin DIR --sender-bin FILE --pins JSON --fixture FILE --fixture-info JSON --output NEWDIR`; actual execution requires `--execute` and the coordinating agent's authorized job.

`validate_source_scope(pinfile, guard)` retains its interface. Its returned `files` map contains exactly the two paths with `baseline_sha256` and `candidate_sha256` for native source-byte auditing. Build-profile and archive/executable fields in `pins.template.json` remain incomplete until the actual matched native build fills and verifies them.

The coordinating agent owns Git, workflow dispatch, final review and merge. This bundle creates no release. The historical 43h37m value is uncalibrated arithmetic and cannot be used as a Mainnet performance measurement or target validation.


## Offline integration gate

`offline-audit/report.json` records successful local validation of the new two-file source scope, actual retained preimage/image hashes, native driver pin writer, wrong-profile/source/sender/archive rejection, the unchanged 16-case schedule, six real raw receipt shapes, all 16 preserved historical native scores with profiles excluded, five individual unit-exit gates, and failure propagation from inside a shell function. Historical receipts are schema fixtures only and provide no candidate91 performance result. Codesign invocation routing used an explicit offline stub; no native node, compiler, Git command or CI run was executed by these checks. Exclude `offline-audit/` from staged runtime inputs.
