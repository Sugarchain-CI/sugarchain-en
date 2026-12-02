# Mainnet difficulty-context benchmark

## Scope

`bench_sugarchain_context` compares the unchanged global `GetNextWorkRequired` reference with `SugarShieldTargetWindow` using the same authentic Mainnet headers, immutable block-index context, compiler profile and process. It measures the difficulty-context kernel, including endpoint median-time calculation. It does not execute the full acceptance/index/chainwork path, LevelDB writes, durable flushes, peer delivery or body activation. A faster result cannot establish end-to-end Mainnet synchronization below 20 hours.

The existing `bench_header_pow` checks contextual difficulty while loading its input, outside its timed Yespower passes. Its results must not be relabeled as a measurement of the 510-target averaging cost.

## Fixture contract

The input is a file of consecutive serialized 80-byte Mainnet headers, without P2P counts or transaction-count suffixes. The extraction manifest must record source-node/source identity, chain, extraction method, first and last heights and hashes, byte count and SHA256. Root-owned authenticated read-only node extraction supplies mature fixtures; the benchmark does not authenticate the extraction source itself.

For the first measured header at height H, include at least 521 preceding headers, starting at H-521. Difficulty sums targets at H-1 through H-510. Its lower median-time endpoint is H-511, requiring ten more predecessors through H-521. The loader validates linkage and checks every measured header against the reference difficulty and previous-block median time before timing. Leading context headers are not claimed to have passed contextual checks against unavailable earlier history.

The in-tree `src/test/data/sugarchain_headers.raw` contains 6,000 early Mainnet headers, starting at height one. It supports refusal/correctness smoke checks only. It does not represent mature Mainnet replay, natural index compaction or a complete synchronization.

## Configuration and execution

Enable `BUILD_BENCH` in an owned build configuration while preserving the qualified UCRT/MSVCRT compiler, CRT, optimization and link profiles. Build only under root-coordinated resource limits. The benchmark is not installed as a production program. No CI is required or authorized by these instructions.

```text
bench_sugarchain_context RAW_HEADERS FIRST_HEIGHT CONTEXT_HEADERS [ROUNDS=4] [BATCH_HEADERS=2000] [POW_WORKERS=0]
```

`FIRST_HEIGHT` names the first header in the file, including context. The file must contain at least one header after `CONTEXT_HEADERS`. `ROUNDS` is 1-20. `BATCH_HEADERS` is 1-2000. Each candidate batch constructs a new window, matching the production per-`ProcessNewBlockHeaders` lifetime rather than granting a full-file warm cache. Record actual production batch sizes before attributing this isolated result to a live node.

`POW_WORKERS=0` skips benchmark proof preflight and is reported explicitly in CSV. Use only a manifest-authenticated fixture whose origin is independently qualified. Setting 1-8 checks all fixture header proofs outside the timed passes; this is a separate preflight, not measured synchronization work. Production proof checks are unchanged.

Every round emits both arms in predeclared alternating order: reference/rolling, then rolling/reference. Keep all scheduled rows and failed runs. Each timed arm checks every calculated target against the authentic header's recorded nBits and emits the checked count, batch shape, proof-preflight setting, elapsed seconds, throughput, target checksum and fixture endpoint hashes. Compiler fences are included in both arms. Input loading, reference/MTP preflight and optional Yespower preflight are outside scored intervals.

CSV compares the two kernels within one candidate binary; it is not a claim that a separate published baseline executable was timed. Root-owned end-to-end replay profiling is still required to measure the fraction of time spent in this kernel versus index/chainwork/flush work.

## Focused fixture checks

After the benchmark is built, run the focused checker with the explicitly selected executable and the in-tree header fixture:

```text
python3 contrib/bench/test-sugarchain-context.py --bench OWNED_BENCHMARK --headers src/test/data/sugarchain_headers.raw
```

The checker creates only private temporary fixture copies. It covers matching outputs, per-batch cold contexts, declared order, malformed/truncated inputs, insufficient endpoint context, wrong anchors, broken linkage, wrong difficulty, wrong median time and invalid limits. It does not modify an operating node or contact a peer.
