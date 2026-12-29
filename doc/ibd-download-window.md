# Internal IBD block-download lookahead

**Mainnet follow-up:** see the [completed observational comparison](ibd-mainnet-comparison-2026-10-16.md): 21h00m10s → 17h29m38s (16.71% shorter), with no presync speedup and essentially unchanged peak RSS. This is separate from the controlled fixture results below.

## Current behavior: no new user option

IBD uses an internal 16384-block lookahead (4096 until December 2026). **There is no `-maxibddownloadwindow` option.** The earlier opt-in implementation and startup instructions are superseded. Remove that argument if it was copied into a startup command. Rebuild/restart is required to run the new implementation; this work did not restart or reconfigure the operating node.

Existing resource and concurrency controls keep their meanings. The comparison used fixed settings:

```text
-parpow=8 -maxpowcache=2048 -maxibdblocksinflight=128 -dbcache=4096
```

No additional tuning option is needed. These controls are not a hard cap on whole-process RSS/CPU. The value is height lookahead beyond the peer's last common linked block, not a global request count or byte limit. Per-peer inflight remains independent and capped at 2048; outside IBD the existing 1024-block lookahead remains unchanged. Faster peers can continue useful requests while earlier blocks from slower peers are outstanding.

PoW, chainwork, proof-failure bounds, evidence reuse, DB formats and durability semantics are unchanged. This does not directly accelerate presync or Yespower computation.

## Default per-peer request ceiling

During Mainnet and Testnet7 IBD, the default is a ceiling of 1024 with at least 4 GiB of detected physical RAM and 2048 with at least 8 GiB. Lower or undetected RAM and 32-bit builds use 16. Other networks default to 16. An explicit `-maxibdblocksinflight` value still takes precedence and is clamped to 16–2048. With a ceiling above 16, a new peer starts with 16 requests. The number then follows the arrival times of its blocks, between 4 and the ceiling. Outside IBD the per-peer limit stays at 16.

Outstanding requests track block references. They do not reserve receive buffers per block. The per-connection receive-queue pause threshold (5,000,000 bytes by default), individual message size limits, stall timeouts and the IBD lookahead still apply. The pause threshold is backpressure rather than a strict memory cap. Complete messages can be queued above that threshold before reads pause, and transport and validation use additional memory. Higher ceilings may increase live buffering, disk activity and peak RSS during IBD.

## Peers of very different speed

On 2026-12-29, 12 nodes of the public network accepted connections. A small client requested the same early blocks from each of them once:

| Peer | Ping | Blocks/s with 128 requests | Blocks/s with 512 requests |
|---|---:|---:|---:|
| 0.16.5.2 | 36 ms | 3297–4146 | 9152 |
| Umami 25.0.0 | 200 ms | 141–594 | 1480 |
| Seven 0.16.3 nodes | 175–314 ms | 119–211 | not measured |
| En 31.1.2 | 92 ms | 68–97 | 116 |
| 0.16.3.34 | 131 ms | 51 | not measured |
| 0.16.3.34 | 400–756 ms | 5–8 | not measured |

The slowest peer held at least 16 requests, which took it two seconds or more. The 4096-block window could not move past them, so the fast peers had nothing to do for most of that time. The limit of 128 requests also kept the fast peers below their speed.

Now the time from the request to the arrival of each block controls the number of requests. A peer gets more while its blocks wait less than one second behind its earlier requests, and fewer when they wait longer. The node refills a peer's queue when a quarter of it is free, because every search for missing blocks walks over the window.

The following times are for 99,999 coinbase-only regtest blocks from ten local peers that imitate the measured latencies and speeds (one of each kind above, and five of the 0.16.3 group). Local message processing is included, Yespower and the Internet are not:

| Version | Time | Blocks/s |
|---|---:|---:|
| Window of 4096, up to 128 requests (three runs) | 65.0–65.1 s | 1535–1539 |
| Number of requests by arrival time, queue of 250 ms | 31.9 s | 3138 |
| … and a window of 16384 | 28.7 s | 3490 |
| … and up to 256 requests | 20.4 s | 4896 |
| … and up to 512 requests (three runs) | 16.1–16.9 s | 5915–6195 |
| … and a queue of one second and up to 2048 requests (three runs) | 16.3–16.7 s | 5998–6131 |

With up to 512 requests, a window of 8192 took 17.8–19.0 s and one of 32768 took 15.8–16.4 s. The last version used 15.6–16.0 s of CPU time instead of 28.6–29.6 s. Its peak RSS was 146 MiB, before 125–127 MiB. Without the two fast peers, 60,000 blocks took 48.5 s instead of 62.0 s.

### Settings on the public network

The peers of the model answer without interruptions. On 2026-12-29, a Windows node (Ryzen 9 5950X) changed its settings every 70 seconds while it downloaded the blocks 10.2 to 12.6 million, without a restart. The first 25 seconds after every change do not count. The node had seven to nine peers. The fastest node of the first table was not among them. Mean and range of six periods each, in an alternating order:

| Queue | Requests per peer | Window | Blocks/s |
|---|---|---|---:|
| 250 ms | up to 512 | 16384 | 1826 (1609–1924) |
| 1 s | up to 2048 | 16384 | 2292 (1687–2677) |
| 1 s | up to 2048 | 32768 | 2232 (2081–2423) |

A longer queue keeps a peer busy when single messages are late. Most of the gain came from the Umami node, which is 200 ms away. The larger window made no clear difference, so it stays at 16384.

## No-option comparison

Both measured binaries removed the option, differing only in the internal 1024/4096 constant. Four conditions each used baseline/candidate/candidate/baseline order, fresh data folders and identical fixture hashes/final tips (16 measured runs). Preparation preceded acceptance timing; the table includes acceptance plus final sync/UTXO scan. There were only two observations per arm, so percentages are descriptive, not statistical confidence intervals.

| Condition | Time, 1024 → 4096 | Shorter time | Mean lifetime/restart peak RSS | RSS change | Process CPU time change | Process write-byte change |
|---|---:|---:|---:|---:|---:|---:|
| Small blocks, uniform 100 ms | 4.702 → 4.199 s | 10.71% | 97.21 → 97.77 MiB | +0.56 MiB (+0.57%) | -9.58% | +0.000% |
| Small blocks, uneven delays | 39.768 → 11.878 s | 70.13% | 97.50 → 99.61 MiB | +2.11 MiB (+2.17%) | -8.36% | +1.305% |
| 64 KiB padding, uneven delays | 8.390 → 2.972 s | 64.57% | 86.75 → 92.56 MiB | +5.81 MiB (+6.70%) | -12.38% | -0.002% |
| 64 KiB padding, delayed first response batch | 3.785 → 3.328 s | 12.09% | 100.07 → 104.53 MiB | +4.46 MiB (+4.46%) | -2.01% | +0.000% |

The delayed-first-batch condition had overlapping time ranges (baseline 3.336–4.235 s, candidate 3.204–3.451 s), so its mean 12.09% reduction is not a consistent per-run speedup. RSS increases were observed: the result is **not zero memory cost**. In the padded uneven condition, baseline peaks were 84.58–88.93 MiB versus 90.64–94.48 MiB, a mean 5.81 MiB increase. The largest mean end-of-sync RSS increase was 11.92 MiB in that condition. Neither value is a general upper bound.

Small conditions used 40,000 blocks. Padded conditions used 8192 blocks with 65,536 bytes of valid OP_RETURN coinbase output padding (about 512 MiB of payload). Padding stresses transport/storage, not representative transaction script verification or spendable UTXO growth. Uneven scheduled response delays were 50,70,100,150,300,500,800,1000 ms. The front-delay condition used 100 ms generally and 1500 ms for the response batch containing the first block. No unsolicited blocks or minimum-chainwork overrides were used. All eight responders remained connected at completion.

The node was observed using getblockcount every 100 ms and getpeerinfo every second, plus Linux process counters. Eight distinct physical-core affinity slots and a 10,000,000,000-byte cgroup memory fence (kernel rounded) applied only to disposable test processes. There was no CPU quota. No OOM occurred. The operating node continued running, so this is a controlled same-host comparison, not an otherwise idle host guarantee. No builds/heavy tests overlapped timing.

**Decision:** adopt internal 4096 without another user setting. Repeated reductions in the uneven-delivery cases and modest absolute measured memory costs support this choice. This is an engineering judgment under the tested conditions, not proof of unchanged mainnet memory usage. Larger out-of-order work can affect storage layout, pruning and reindexing. At the time of adoption, full-mainnet results were unmeasured. The linked follow-up now records a completed observational pair; controlled mainnet attribution and HDD/pruning/reindex results remain unmeasured.

## Safety checks and build

All 16 runs passed final height/tip, UTXO height/bestblock, verifychain(3,100), normal shutdown and restart checks. A 1024-block padded smoke passed after correcting an initial helper-only use of an obsolete transaction rehash API; the failed smoke was retained and excluded from timing results. A later portable-helper launch initially used a relative path under systemd and failed before starting a node; rerunning with an absolute path passed.

Peer-manager unit tests passed (4 cases). Functional stalling/backoff/recovery passed at the default 16-per-peer budget and explicit 128 budget on v1/v2 transports, all exercising the internal 4096 boundary. The redundant option-specific functional wrapper and option-parsing unit case were removed. Malformed/mutated/duplicate/inflation/future-timestamp rejection passed; that test does not hold IBD true throughout. Daemon, GUI, CLI and test targets were built. No new sanitizer campaign or full-mainnet rerun was performed during those isolated tests. A subsequent completed mainnet run is documented in the follow-up linked above.

## Manual reproducer

`contrib/bench/ibd_download.py` uses the four fixed settings above and has no window-selection environment variable. Compare separate 1024/4096 internal-constant builds. Run from the repository root, set a fresh result path/tmpdir for every run and apply external resource controls (the helper does not enforce them).

```sh
ibd_bench_root=$(mktemp -d)
PROBE_RESULT="$ibd_bench_root/result.json" \
PROBE_COUNT=8192 PROBE_PEERS=8 PROBE_PADDING=65536 \
PROBE_DELAYS_MS=50,70,100,150,300,500,800,1000 \
BITCOIND="$PWD/build/bin/sugarchaind" \
BITCOINCLI="$PWD/build/bin/sugarchain-cli" \
python3 contrib/bench/ibd_download.py \
  --configfile="$PWD/build/test/config.ini" \
  --tmpdir="$ibd_bench_root/node-run" --nocleanup
```

For the front-delay condition set PROBE_DELAYS_MS=100 and PROBE_FIRST_DELAY_MS=1500. The helper has a 180-second acceptance timeout. Child RSS assumes the daemon is the only sizable child. Its process I/O counters end after final sync/check, before shutdown; they are not total physical-device writes. SHA256d regtest does not reproduce mainnet Yespower costs.

Measured no-option daemon hashes:

- daemon1024: `27ea3ee2818d61c7f69827523369091353d29146b41f02e21117a7c16f32e2a9`
- daemon4096: `b77fff820c30cd261d8d135d21d923d24666aabd4525db27514cbabd465ec9fc`

Final builds may differ in comments/version metadata; measured binaries and private raw results are retained separately. Fixture payload hashes and tips are identical within each condition.

## Previous full-mainnet IBD graph

![Previous mainnet IBD run: 21h00m14s graph duration and 12.176 GiB peak RSS](benchmarks/ibd-2026-10-14-21h.png)

User-provided test evidence, started 2026-10-14 10:38:02 local time. The graph reports 21h00m14s and peak RSS 12.176 GiB. This run predates the internal 4096 download-window change; it is **not** a full-mainnet result for that change. At the last sample, blocks were 44,901,914 and headers 44,919,059: the graph's completion condition reflects IBD-flag exit, not exact tip equality. The Lazy PoW 1/1 annotation is not evidence of a 44.9-million-entry background pass. CPU 100% represents one logical CPU.

## Earlier investigation and limits

The previous opt-in 100k uneven-delay test showed 72.93% shorter acceptance-plus-sync time; the earlier small-fixture measurements remain historical evidence, not current option instructions. See the prior revision of this document for that protocol. The no-option matrix above is the basis for the current default decision.

The old 21h00m14s graph marks IBD-flag exit sampling, not exact tip catchup; first equal heights were observed at 21h00m49s. The post-header interval was roughly 10h21m13s. Applying laboratory percentages directly to those hours is not a validated mainnet prediction.

The earlier bounded mainnet presync probe and read-only operating-memory inspection did not establish an additional presync/RSS optimization. No such change is adopted here. PR11 still needs later separation of Lazy PoW, RSS management and presync performance; classify block-download performance separately before that split. No split or merge was performed.
