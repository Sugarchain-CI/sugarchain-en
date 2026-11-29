# Published Intel macOS GUI diagnostic

One standard `macos-15-intel` job runs two separate, unscored GUI profiles of the already published `v31.1.2-en.12` Cocoa app. No source compilation, dependency installation, candidate binary, performance comparison, version change, release, artifact/cache upload, or other operating-system job is included.

The workflow triggers only on `intel-stock-profile/**` pushes in the public `Sugarchain-CI/sugarchain-en` repository. Root must create an isolated branch containing this README and `.github/` inputs only. No push or dispatch was performed during preparation.

## Exact release identity

- Source: `12ed17dbb76b3d260aa24a1323ad43c91628eeb6`.
- Tree: `a1c24722ca83e284a2215d7b660987aa210f5314`.
- CLI archive SHA-256: `af0509f58fdd1cb4b4ab01c36d70694ded68ee27d3c620bc7145b2b020bcc742`.
- GUI archive SHA-256: `786f39f9deeaab27f9dcb76d0c8554f9ace10cbe883d92b11c74673f3d76283a`.
- GUI executable SHA-256: `e14e84a73de86151de0a71b069ebbf2f7a955843cc1013c895f040b318714f45`.
- GUI UUID: `4c4c4424-5555-3144-a13c-83c4f51cb2e3`.
- `__TEXT,__text`: preferred address `4294992752`, length `23501440`, SHA-256 `9bcde76d4b39a5ae8969d2d737e0d4eba2ae9b8bf7ea72d764f3d9bf1a165332`.

The GUI identity is parsed directly from the downloaded Mach-O executable and checked against the independently matched local symbol map. Strict code signatures, the separate sender hash, and both archive hashes are checked before launch.

## Scope and correctness

Both cases reuse the frozen genuine 100,000-block Regtest fixture and normal release-default adapter. Debug logging is disabled from launch. The native Cocoa app uses an isolated home and data directory, with no emulation or shared user wallet. The owned `/usr/bin/sample` process starts after full headers arrive and records three seconds at one-millisecond intervals. Samples never contribute to scored timing results.

Every case retains positive in-progress PRESYNC evidence, two complete header passes, exact active tip/work/height, IBD exit, UTXO equality, VerifyDB level 4, and clean shutdown of both owned nodes. A failed or unverified cleanup stops the sequence before another case starts.

## Evidence and symbolization

The always-run final step prints hardware, archive/code identities, explicit stage exit codes and durations, complete compact correctness/cleanup receipts, and each sample to ordinary job logs. Samples are limited to one MiB each. An oversized sample is explicitly marked; its head and tail are retained so that BinaryImages information survives. Own-image lines and original sample hash/length are exported separately. No Actions artifacts or caches are uploaded.

Root downloads the log archive directly to local storage, reconstructs `stock-image.json` and the two sample files, and symbolizes them with the local map in `/home/ak/.cache/codex-tmp/20261129T082730-fae772874706/stock-symbols/`. The 15.8 MB map remains local. Its symbolizer rejects mismatched executable, UUID, text code, BinaryImages UUID, or address arithmetic. Existing Apple Clang source-build profiles must not be relabeled as published-stock profiles.

## Stage failure handling

`stage-lib.sh` executes `(set -e; "$@")` outside conditional context while the parent temporarily disables errexit to capture its exit code. It then restores errexit and records the result before returning that exact code. An offline failing-function check proved that the first failed critical command stops the function, records exit code 1, and prevents the next stage from running.

Future source-build jobs must use one stage per required unit invocation, rather than hiding several unit commands inside a conditional function call. For example, record separate `validationinterface`, `scheduler`, and candidate worker stages for the appropriate snapshots, with distinct exit-code receipts. The candidate worker filter must be checked for actual presence. Required tests and correctness cases must all pass; a later successful command cannot overwrite an earlier failure. This diagnostic preparation does not rewrite earlier source-job records or claim that their unit tests passed.

## Preparation validation

Python and Bash syntax, workflow scope, frozen runtime hashes, and fixture pins passed offline. The Mach-O parser matched the actual published GUI archive. Corrected stage errexit behavior passed an intentional failure check. Native execution remains pending root-controlled dispatch. Expected runtime is a few minutes, with a thirty-minute ceiling.
