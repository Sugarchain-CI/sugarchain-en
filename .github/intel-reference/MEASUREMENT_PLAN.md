# Intel shipping E controlled measurement plan

Preparation only. No job may run until the completed E shipping packet has passed assembly and the root has published immutable packet URLs and exact digests. Runtime packet-config.json and matched-build-profile.json are intentionally absent from this preparation. Final pins must be frozen in a new final directory; do not mutate these ready inputs in place.

Baseline A remains published En12 source `12ed17dbb76b3d260aa24a1323ad43c91628eeb6`, using its exact published Intel CLI and GUI bytes. The common sender remains that same pinned En12 daemon. Candidate B becomes source `b2a3c36f245925f47157e8c7a02927c8c195a46b`, tree `f4d459ffef80a77a23cdccad1a53db00b918b8c4`: the actual LLVM19 shipping E packet with the reviewed Intel-only fixed 100-microsecond initial dispatch policy. No Fc package may substitute for E.

## Producer and packet

The completed producer is `/mnt/DATA-WD-16TB/codex-temp-overflow/20261130T165310-685ff3c3ec6a/intel-macos-E-incremental-v2/macos/x86_64`. The new assembler preserves the shipping CLI/GUI, separate unstripped profile GUI and focused test executable; verifies source/tree, completed incremental qualification/configure/rebuild receipts, actual matched compiler/profile/SDK data, static signatures and exact full runtime-section equality; and excludes SDK/dependency contents.

Assembler CLI: `python3 assemble-packet.py --producer PRODUCER --output NEW_OWNED_PACKET_DIRECTORY`. The assembler emits immutable archive/manifest hashes, an assembly receipt and an actual matched-build-profile.json. Root owns execution and Git publication. No package binaries are published as a product release by this measurement workflow.

## Mandatory native gates

Use only one public standard macos-15-intel job. Preserve all five existing explicit unit invocations, including full scheduler and validationinterface suites. Discover all eight added coalescing cases as enabled. Require exactly one Entering and Leaving record for each new case in its corresponding successful full-suite log before calibration or timed cases. Missing/disabled/duplicated/incomplete new cases stop the job. No suite or assertion is removed.

The shipping CLI/GUI are scored without recompilation or resigning. Symbol-preserving profile variants stay separate and unscored. Existing 28-section GUI identity checks and native Darwin thread/API/counter gates remain.

## Unchanged evidence protocol

The physical bundle is v7, while evidence protocol v6 remains unchanged. Keep three fixed unscored calibrator warmups; precheck/pre; all 16 fixed AB/BA/BA/AB CLI/GUI cases; post calibration; boundary-only telemetry; all six time-l diagnostics and raw output retention. Keep the original independent 100k fixture, normal two-pass PRESYNC, phase anchors, thread USER sensor, KAT, factor/model engine, Nana reference, premedian eligibility, original post/kernel gates, combined wrapper, software thresholds and worst-corner under-20-hour rule.

All case order, values, extrema, exceptions, correctness and cleanup receipts remain. A green job or qualified model is not a threshold pass. Preserve v4.1, v5.1 and v6 results. This is one genuine changed-code comparison, not another favorable-host attempt of unchanged Fc. No parameter sweep, case filtering, whole-process CPU fallback, factor fitting or threshold change is permitted.

No general CI, other-platform jobs, Larger Runners, cache/artifact uploads, paid resources or automatic quality/performance retries are introduced. Root reviews the immutable final manifest before the single authorized dispatch.
