# Native Intel callback batch A/B measurement

One standard `macos-15-intel` job compares En.12 source with a candidate that changes the existing Intel callback-turn cap from 8 to 16 and adds an Intel-only fairness regression test. The one-millisecond deadline, FIFO order, stop behavior, validation queue watermark, worker architecture guards, and other platforms remain unchanged.

- Baseline source: `12ed17dbb76b3d260aa24a1323ad43c91628eeb6`.
- Baseline tree: `a1c24722ca83e284a2215d7b660987aa210f5314`.
- Candidate source: `91b52b9bc3abef870b1b9f07538acbc60e1012be`.
- Candidate tree: `ba4896784f8e77426617ac3b65ab14d65a6e00f0`.
- Product path: `src/scheduler.cpp`.
- Test path: `src/test/scheduler_tests.cpp`.
- Reviewed patch SHA-256: `1602cdcd34cf08ca7360f691f70a02454d31677be7a2df78ba2579cc30409cb4`.

## Native build and unit gates

The workflow runs only for `intel-batch-ab/**` pushes in the public `Sugarchain-CI/sugarchain-en` repository. Root must review and push an isolated branch containing this README and the whitelisted `.github/` inputs. No broad CI workflow, other operating-system job, larger runner, artifact/cache upload, version change, tag, release, or package publication is included.

Both sources use one actual native Xcode 26.1.1 compiler/SDK, a shared verified static Qt 6.8.3 dependency prefix, O3, ThinLTO, a macOS 14 minimum, two compile jobs, and serialized links. Native host and compiler checks run before dependency compilation. Qt imports are resolved through their CMake metadata and every static archive member is checked as an x86-64 Mach-O object. Real SDK/dependency fingerprints and actual compiler flags are preserved.

Separate immutable source copies establish the exact two-file reviewed scope. A fresh active checkout and one build directory provide safe incremental reuse: A executables and provenance are snapshotted before checking out B, and each build must contain its exact source/tree and regenerated Git build identity. Existing product worktrees, wallets, nodes, SDKs, and previous job records are not modified.

The tested strict stage helper captures a function's failure outside conditional context and returns that exact exit code. Each unit invocation has its own exit-code, command-vector, and duration receipt:

1. A `validationinterface_tests`.
2. A `scheduler_tests`.
3. B `validationinterface_tests`.
4. B `scheduler_tests`.
5. B `scheduler_tests/serial_callbacks_yield_to_ready_scheduler_tasks`.

Test discovery requires the relevant suites and candidate case to be present and enabled. A tests run before the candidate build. The final unit gate requires five unique successful receipts; missing, duplicate, or failed invocations cannot be overwritten by a later successful command. Timing is not launched if these gates fail.

## Function symbols and profiles

`deploydir` strips its app executable. For both A and B, the driver first verifies that the stripped deploy copy and actual unstripped `build/bin/sugarchain-qt` have identical UUID and `__TEXT,__text` identity. It then copies the actual unstripped executable into the owned Cocoa app, signs that app, and verifies that the UUID/code and function-symbol count remain intact. No `-g`, instrumentation, compiler optimization, or runtime power setting is added. Both scored variants use the same symbol-preservation policy.

This metadata-only operation passed offline against the actual successful En.12 build: the unstripped GUI contained 49,141 named text symbols, while the deployed copy contained one; their UUID and text code matched. A changed-code identity was rejected. This validation is not a native runtime measurement.

The fixed schedule remains 16 unprofiled scored cases and two separate unscored GUI samples using the independently pinned published En.12 sender and preserved genuine 100,000-block Regtest fixture. All normal PRESYNC, exact-tip/work/height, IBD exit, UTXO, VerifyDB level 4, and clean-owned-process shutdown requirements remain mandatory. A sample never enters scored statistics.

Each raw profile is exported to ordinary job logs with a four-MiB cap, original hash/length, and explicit truncation metadata. Oversized exports retain the tail containing BinaryImages. Per-case correctness receipts, per-unit outcomes, actual machine/build identities, GUI symbol-preservation receipts, and final comparison are also logged. Root downloads logs directly to local storage and parses bounded fields. No artifact or cache storage is used.

## Acceptance declared before timing

All required units and correctness cases must pass. GUI median reduction must be at least 5%, with at least three of four paired GUI samples faster. CLI median regression must not exceed 5%. Otherwise the result is inconclusive and does not justify merging this candidate. Regtest samples do not establish full Mainnet IBD hours.

## Preparation state

Preparation does not push, dispatch, compile, or execute the native job. Final integration must verify the coordinating timing worker's `batch-timing/bundle-sha256.json` and exclude its `offline-audit/` fixtures. The previous worker candidate and its failed/partial records remain unchanged.
