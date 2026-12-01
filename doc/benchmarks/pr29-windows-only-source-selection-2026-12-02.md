# PR #29 Windows-only source selection

## Scope

The selected runtime tree retains the Windows UCRT callback path and the MSVCRT baseline. Intel macOS, Apple Silicon, and Linux runtime paths preserve existing main behavior. Later Intel experiments and generic header-hash reuse are excluded.

The original S source and its closeout report remain in history. No historical timing or failure record is removed or relabeled.

## Source references

- Main baseline: `91b52b9bc3abef870b1b9f07538acbc60e1012be`.
- Preserved PR head: `2135b94f72679d1016a8067375db93fc51d3c718`.
- Preserved S code: `177120a0168b4026ab6d12555bd5a1064fe80ffc`.
- Windows-only reference tree: `8d0d8cb28864c066ac14520581d6526473922acf`.
- Windows-only corrective commit: `9b68fa9fb083f5524fd7385820f12ecc634760fd`.
- Retained UCRT measured source: `d02fb439371bcbafd957e8bc4426dc1bfc24fae4`.
- Retained MSVCRT measured source: `4972fa975359436dae815a7214fc6a4eb66c0859`.

The selected Windows functional change set contains seven files. Necessary include-only dependency hygiene, functional-test permissions, release notes, and CI routing/compatibility changes are reviewed separately. The corrective commit is appended to existing PR history; earlier experimental commits remain recoverable.

## Verification requirements

Actual shipping-configuration comparisons must establish UCRT equivalence to retained F, MSVCRT equivalence to measured A, and non-Windows behavior equivalence to main. Diagnostic source-line differences require explicit classification; broad normalization is not evidence of equivalence. Source-scope proof alone is not native binary execution.

The exact final candidate requires GUI-enabled Linux builds and relevant tests, both Windows CRT builds and native correctness checks, complete applicable CI, and verified publication from the accepted main SHA. Results and exact artifact paths are recorded in the execution journal as stages finish. This source-selection record does not claim those pending stages have passed.

## Timing correction

Fc uses startup-to-IBD timing. The quoted later S admission values use startup-to-FIFO-barrier timing. Dividing those S admission values by an IBD-only Linux reference does not establish a valid Mainnet estimate. The previously quoted 27-29-hour estimates and derived merge/no-merge hour differences are withdrawn. No timing target is used as a release claim.

## Release revision

The next intended release revision is `v31.1.2-en.13`, following `v31.1.2-en.12`. The numeric core/package version remains `31.1.2`. The tag must identify the actual main commit that passed final CI; release payloads may not be relabeled from an older source.

## Integrated CI repair scope

The first complete candidate run identified a missing executable bit on the shared-IBD functional test, six files with unused or platform-only direct includes, and a registry HTTP 429 download failure before fuzz compilation.

The executable bit is corrected. Include-only edits preserve members, signatures, runtime statements, and the exact Windows Yespower bridge; 26 actual-toolchain syntax checks and five platform bridge comparisons passed. Registry download retries are bounded and retain every attempt; 16 offline cases and the actual failed log classifier passed. None of these focused checks substitutes for the required complete final CI run.

The original failed run and all logs remain preserved. Full CI must qualify the final corrected source before merge; actual merged-main CI must qualify the release source independently.
