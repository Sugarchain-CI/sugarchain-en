# Native Intel macOS measurement job

## Scope

One standard `macos-15-intel` job in the public `Sugarchain-CI/sugarchain-en` repository compares current En.12 source with the Intel validation-worker candidate. The user authorized Intel Mac measurements only. No larger runner, paid service, artifact/cache upload, other operating-system job, version change, tag, release, or package publication is configured.

The workflow runs only for a push to `intel-native-ab/**`. It has read-only contents permission, no pull-request trigger, and no `workflow_dispatch` dependency on the default branch. An orphan measurement branch must contain this workflow and the reviewed harness inputs only. Do not copy the product's broad `ci.yml` onto that branch.

## Inputs and execution

- Baseline source: `12ed17dbb76b3d260aa24a1323ad43c91628eeb6`.
- Baseline tree: `a1c24722ca83e284a2215d7b660987aa210f5314`.
- Candidate source: `81cea22f5b64ea541bf13b7947c47c6b55795dc5`.
- Candidate tree: `5784d9d91c80a28b502bceb9f5aca03e0a8dc686`.
- Independent published sender: En.12 Intel daemon, verified archive SHA-256 `af0509f58fdd1cb4b4ab01c36d70694ded68ee27d3c620bc7145b2b020bcc742`, executable SHA-256 `3ad355587749716c2aa38bc4747e0a31ec044515087b9b4d22b5d2f0e2a4bdd0`.
- Preserved genuine 100,000-block Regtest fixture: raw SHA-256 `93dd96da0a4cefa7895639f8aa64e10daf04b6f57b01e7299fd76e7b7bb5e1a6`; gzip SHA-256 `70d6a0822f479904bd9be2af530471669a337ec163c788c7acde93965420ab3b`.

The driver selects installed Xcode 26.1.1 build 17B100 and its actual native SDK. One native static Qt 6.8.3 dependency prefix is built from the source's verified depends recipes and reused unchanged. Both receivers use the same Apple Clang, SDK, dependency files, O3, ThinLTO, macOS 14 minimum, two compile jobs, and one link job at a time. SDK and dependency fingerprints hash sorted relative paths, file contents, and literal symlink targets; they are not the historical cross-build SDK archive hash.

Immutable A/B source copies are compared to enforce exactly seven files and eight architecture-guard substitutions. A separate fresh active checkout and one build directory reduce duplicate compilation. The baseline app, daemon, CLI, test executable, generated Git build header, and compile commands are snapshotted before switching the owned active checkout to the candidate. Ninja rebuilds changed source/header dependencies, and the driver verifies the exact source/tree and generated Git commit identity before each snapshot. Existing project worktrees, nodes, wallets, SDKs, and local tools are not modified.

Both snapshots run `validationinterface_tests` and `scheduler_tests`. The candidate also runs `scheduler_tests/validation_worker_capacity_and_shutdown` explicitly. The timing harness performs the fixed 16 scored A/B cases, alternating order, using native CLI and the actual signed Cocoa app. Two separate unscored GUI stack samples follow. Full PRESYNC, exact tip/height/work, IBD exit, UTXO identity, VerifyDB level 4, and clean owned-process shutdown remain required.

These are matched native-source causal measurements. The published En.12 sender was built with cross LLVM 19.1.7, so the job does not claim that newly built baseline binaries reproduce the published release toolchain. Regtest measurements do not establish full Mainnet IBD hours.

## Integration whitelist

Copy the following prepared files without changing product source:

- `.github/workflows/intel-native-measure.yml`.
- `.github/intel-native/run-native-intel.sh`.
- `.github/intel-native/native-build-metadata.py`.
- `.github/intel-native/emit-native-results.py`.
- `.github/intel-native/fixture/regtest-100000.dat.gz`.
- `.github/intel-native/fixture/fixture-info.json`.

Copy the coordinating agent's reviewed timing bundle into `.github/intel-native/timing/`. This includes the orchestrator, Regtest adapter/driver, resource readers, owned-process sampler, exact source-scope receipt and patch, pins template, and schedule. Exclude unrelated product workflows. Root must review the final branch tree before pushing; no dispatch or push was performed while preparing these files.

## Results and cost controls

Build logs remain on the ephemeral runner. Failed stages print at most their final 6,000 bytes. The final step always emits source/build identities, required unit-test results, compact per-case proof and cleanup receipts, final comparison JSON, and both unscored native sample texts to ordinary GitHub job logs. A concise final result also goes to the job summary. Root downloads the job log archive directly to a local file and parses bounded fields, without relaying raw logs into the conversation.

Each stage logs its elapsed duration and job-relative time at completion. Actual CMake compile commands are checked for O3, ThinLTO, and the macOS 14 target immediately after configure and again after compilation. Unsupported compiler/SDK/ThinLTO configurations fail the gate; they are not relabeled as equivalent builds.

The workflow does not create or upload Actions artifacts or caches. Standard compute for this public repository is the approved free runner path. The initial build envelope is conservatively 2–4 hours, dominated by fresh static Qt dependencies; the job has a six-hour limit. No speedup is claimed until all paired measurements and correctness gates complete.

## Preparation validation

- Bash syntax: passed locally; native execution not attempted on Linux.
- Python syntax: passed locally.
- YAML scope: exactly one `macos-15-intel` job; artifact/cache actions absent.
- Actual pinned source scope: seven paths and eight guard substitutions passed offline.
- Fixture raw and gzip SHA-256: verified against preserved evidence.
- Published sender archive and executable SHA-256: independently read from the previously verified En.12 release and archive.
- Native dependency build, compilation, unit execution, Cocoa runtime, and timing: pending the authorized runner execution.
