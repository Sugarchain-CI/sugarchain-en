# Synchronization optimization closeout — 2026-12-02

## Disposition

Work stopped at the user's request. Candidate S is committed and saved in draft [PR #29](https://github.com/decryp2kanon/sugarchain-en/pull/29). Functional verification passed, but the complete performance admission did not pass. The under-20-hour comparison target has **not been established** for S. No new full Mainnet synchronization-time forecast was produced.

No production merge, final `v31.1.2-en.13` release or official `sugarchain-project/sugarchain` push was performed. Further optimization, new experiments and release work require a new user instruction.

## Saved source

- Last code commit: `177120a0168b4026ab6d12555bd5a1064fe80ffc`.
- Validated code tree: `1aa36e945e5cfc2192c18f99c8a9757e2e6fc3df`.
- Parent: `19ab4a5329aa2f0b7166f3d1b7fc4b7d04fa8bb5` (R).
- Commit title: `validation: Reuse header hashes when adding block indexes`.
- Worktree: `/home/ak/.cache/codex-tmp/20261201T223249-246bee88d70f/source`.
- Draft PR branch: `perf/en13-windows-sync`; local implementation branch: `perf/en13-header-index-S`.
- Main remains `91b52b9bc3abef870b1b9f07538acbc60e1012be`.

The final closeout commit adds documentation only. The measurements and executable hashes below belong to the last code commit above, not to a newly rebuilt documentation commit.

## Implemented feature

`AcceptBlockHeader` already computes a header identifier. New-header insertion previously recomputed it solely for the block-index map key. A private `BlockManager::AddToBlockIndexWithHash` helper now reuses that value through the existing `ChainstateManager` friendship. The public two-argument method retains its behavior and computes the identifier for other callers.

Proof, parent, context, minimum-work and duplicate checks retain their order. The map owns its key; `phashBlock` continues to point to that stored key. This reuses the SHA256d header identifier, not the Yespower proof result. No consensus parameters, genesis, block reward, address prefix or database format changed.

The four changed files are `src/node/blockstorage.h`, `src/node/blockstorage.cpp`, `src/validation.cpp` and `src/test/header_pow_tests.cpp`. A new regression exercises accepted and duplicate headers, distinct solved siblings, stored-key/pointer/header coherence, minimum-work rejection, invalid proof and old-time rejection. Existing assertions and scheduler tests remain intact.

Earlier CRT-specific Windows callback handling and the Intel validation worker remain in the candidate history. Their presence is not a claim that every experimental variant improved performance.

## Completed verification

| Verification | Actual result | Scope |
|---|---|---|
| Independent S source review | Passed | Four committed files; ownership, validation order and public API preserved |
| Fresh Linux build and focused tests | Passed | GNU 15.2.0; GUI configured ON; built `test_bitcoin`; 8 cases, 12,173 assertions, 4 stages exit 0 |
| Linux GUI executable | Not built or run by the focused target | GUI configuration alone is not GUI execution evidence |
| Matched Intel SDK build/package | Passed | 4 stages exit 0; 149 rebuilt objects, 16 changed paths, 499 compiler commands, 7 programs, 2 archives |
| Static runtime/packet proof | Passed | Source/image/UUID/TLS bindings, 32 input hashes and all 18 canonical archive members verified |
| Native Intel S42 collection | Passed correctness | 35 stages, 16 integrity cases, 6 calibrations, 44 boundaries, all 5 N5 scheduler tests |
| S42 extra performance admission | Failed | CLI wall and GUI whole-process CPU medians exceeded their paired baselines |
| Original numerical model | Not invoked | Exactly 0 invocations after admission failure |
| Exact Windows S build/native timings | Incomplete | First build attempt stopped before copying or compilation; repair remains unexecuted |

The native Intel collection is [run 46674085543](https://github.com/Sugarchain-CI/sugarchain-en/actions/runs/46674085543), controller commit `a748b9ccb9eabb495d31e1c1a1a471eef8a06ecf`. A successful collection job does not imply performance acceptance.

## Latest S42 measured medians

Seconds; A is the fixed matched Intel baseline and B is S. All four observations per arm remain retained.

| Mode | Metric | A | S | Change | Admission |
|---|---|---:|---:|---:|---|
| CLI | Wall through FIFO barrier | 10.867836 | 11.027663 | +1.4706% | Fail |
| CLI | Absolute process user + system CPU | 13.084667 | 13.032464 | -0.3990% | Pass |
| GUI | Wall through FIFO barrier | 12.499106 | 11.884126 | -4.9202% | Pass |
| GUI | Absolute process user + system CPU | 15.043481 | 15.050638 | +0.0476% | Fail |

The earlier R41 collection also passed correctness but failed GUI wall/CPU admission. No unchanged performance cohort was repeated, no observation was excluded, and no model threshold, case order, workload, calibration or hardware rule was relaxed.

These samples and historical normalized indices are not observed full Mainnet completion times. GUI barrier completion also does not prove painting or global process quiescence.

## Windows build status

The private S caller retains the original O compiler/profile settings and typed schema-1 cache provenance. Each CRT has 568 project objects plus 62 vendor objects; 95 dependency consumers are selected. The O cache is build provenance only, not the measured baseline.

V1 stopped at its first UCRT base-image admission because it resolved a role-prefixed name as `build-final-B/bin/daemon/sugarchaind.exe`. The actual raw image is the flat `build-final-B/bin/sugarchaind.exe`; its SHA256 matches the recorded unstripped image. This is a path-role error, not evidence that the daemon changed. No owned product copy or compiler run began; MSVCRT did not start.

A versioned V2 repair adds unique-basename admission and flat raw-path resolution while retaining exact hash/profile checks. V1 failures are preserved. V2 source/approval bindings remain NULL and **V2 has not been executed**. The separate native S32 preparation remains unfinished; it preserves the actual existing A10/B14 correctness filters, with the new S header case separate from the 32 timed cases.

Windows measured A remains `4972fa975359436dae815a7214fc6a4eb66c0859` / tree `f05e6dd71e8f15b7252c9a217fbcda075e47f671`. Intel measured A remains `12ed17dbb76b3d260aa24a1323ad43c91628eeb6`; `fc120c0a412a7a6d142483a124a1b8f8f267e1ef` is Intel build provenance only. These roles must not be interchanged.

Read-only Sumi checks found the existing session 1, Ryzen 9 5950X (16 cores/32 threads), C: 458.8 GiB with about 15.5 GiB free, and no Sugarchain process at that snapshot. No desktop session, Moonlight setting, user app or operating node was changed.

## Existing published preview

The signed [Windows preview](https://github.com/decryp2kanon/sugarchain-en/releases/tag/v31.1.2-en.13-windows-preview.1) remains public. It is pinned to O `7e06690dbb717508324870a80b7272f565aa4aff`, with four runtime assets plus `SHA256SUMS` and its clear-signed `SHA256SUMS.asc`. Upload/download hashes and the user's release-key signature were verified. It is not an S/main release.

## Deferred investigations

- The checked-Yespower cache's duplicate hash is unreachable in the fixed Regtest body because that consensus configuration has `fYespowerSugar=false`; it was not selected for this comparison.
- A general deque-front callback reference breaks allowed nested stopped flush. A live-only variant needs additional accounting and coverage; it was not implemented.
- Moving an Intel-only capacity broadcast after mutex release is a source-only hypothesis. No T implementation, build or experiment was started.
- Final19 V4 permits qualified dependency-cache reuse, not import of private product objects, archives or ccache. Fresh accepted-main production builders and all qualification checks remain required.

## Retained records and closeout

- Current state/journal: `/home/ak/.cache/codex-tmp/20261130T164216-43bcf44479b1/state.json` and `WORK_PROGRESS.md` in the same directory.
- Local validation acceptance: `/home/ak/.cache/codex-tmp/20261201T223249-246bee88d70f/ROOT_S_LOCAL_VALIDATION_ACCEPTANCE.json`.
- Linux terminal: `/mnt/DATA-WD-16TB/codex-temp-overflow/20261201T223252-07c172f59fd9/LOCAL_LINUX_FOCUSED_TERMINAL.json`.
- Intel source/proof/collection/admission records: `/mnt/DATA-WD-16TB/codex-temp-overflow/20261201T233212-941d532fd10c/`.
- S42 completion wrapper records: `/mnt/DATA-WD-16TB/codex-temp-overflow/20261201T234953-00fc9d303263/`.
- Windows V1 caller/failure: `/mnt/DATA-WD-16TB/codex-temp-overflow/20261201T225655-c99610cf6f9d/`.
- Windows V2 unexecuted repair: `/mnt/DATA-WD-16TB/codex-temp-overflow/20261202T001521-354fc23f8b8f/`.
- Final closeout runtime/configuration receipt: `/home/ak/.cache/codex-tmp/20261202T002058-64c60493a78b/CLOSEOUT_FINAL_STATE.json`.

All root-owned `en13-*` systemd units were observed inactive at closeout; the three auxiliary agents were interrupted. Existing files, caches and verification results are retained. General CI was not requested or started for closeout. The temporary source-workflow guard is restored to its original active configuration after the last documentation push; its actual result is recorded in the final receipt. No subsequent pushes or new jobs are scheduled by this task.

## Work requiring a new instruction

1. Review the saved functional changes and decide whether further performance work is wanted; the 20-hour target remains unestablished.
2. If Windows S verification is resumed, review/bind the V2 repair in a fresh owned output namespace, then build, qualify and measure its actual products. Preserve the original protocol and space budget.
3. Main merge and final release require an explicit decision after reviewing the unresolved performance status. No release acceptance should be inferred from this closeout commit.
