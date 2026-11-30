# Controlled Intel evidence collection, revision 6

## Scope and decision

Prepare exactly one additional evidence collection using the current matched
shipping candidate. No source, build, power, QoS, validation, fixture, sender,
counter, factor, weight, timing endpoint, or under-20 threshold changes.
The root agent reviews and publishes these inputs before dispatching one
standard public `macos-15-intel` job. No paid larger runner, general CI,
other-platform job, product rebuild, cache/artifact upload, or release action
is authorized by this preparation.

This is an evidence-acquisition correction after zero A/B cases were collected
in v5.1. It does not clear that job's failure or reclassify any earlier result.
There is **no further quality/performance-based retry of the unchanged
candidate after this collection**. If the controlled evidence still misses the
goals, the next action must be an actual evidence-supported code change or a
separately approved dedicated-hardware plan.

## Unchanged sources and artifacts

| Arm | Source | Tree |
|---|---|---|
| A, published En.12 | `12ed17dbb76b3d260aa24a1323ad43c91628eeb6` | `a1c24722ca83e284a2215d7b660987aa210f5314` |
| B, candidate | `fc120c0a412a7a6d142483a124a1b8f8f267e1ef` | `6409cda74f74b174b1b5aab64475e6f6629fda58` |

Both actual producers have byte-identical LLVM/LLD 19.1.7 version files and
compile profiles, O3/ThinLTO, the same pinned SDK, macOS 14 deployment/link
metadata, and static Qt 6.8.3. The matched profile SHA-256 is
`ffbc00f78f4c79e721f94cfbde92d1576130cb43082bdebad9f5e4d9f1bf7279`.
Native signature, architecture, UUID, section, runtime-source, and before/after
executable-hash checks remain mandatory. Neither scored artifact is resigned.

Exact baseline archive hashes remain CLI
`af0509f58fdd1cb4b4ab01c36d70694ded68ee27d3c620bc7145b2b020bcc742`
and GUI `786f39f9deeaab27f9dcb76d0c8554f9ace10cbe883d92b11c74673f3d76283a`.
The candidate packet remains immutable Git
`ed4698bd77b7cbc9c6cdd17bf0f0fb5cffa706c2`, archive
`7c3f0ae983ce12c4c393c61de5268b4b4ffb8908a6fe019a5f93586010ccae42`,
manifest `b7db4f80499729b0e3faa1f7719a5b184d5a52abecd380c23acb9327fc078612`.

## Fixed acquisition schedule

After the existing native API, artifact, calibrator KAT, and five unit checks:

1. Execute exactly three unchanged calibrator warmups, retaining every result.
2. Execute precheck and pre snapshots, retaining every serial/parallel record.
3. Record serial precheck/pre median eligibility and within-phase spread.
4. Collect the entire fixed 16-case A/B schedule regardless of those timing
   quality flags, unless an actual integrity/correctness failure stops it.
5. Execute the original post-calibration snapshot and report its original
   model qualification separately from acquisition completion.

| Pair | First interface and order | Second interface and order |
|---:|---|---|
| 1 | CLI A, B | GUI A, B |
| 2 | GUI B, A | CLI B, A |
| 3 | CLI B, A | GUI B, A |
| 4 | GUI A, B | CLI A, B |

Every case uses the same independent published A daemon sender, fresh owned
directories, unchanged canonical normal-wire adapter and Darwin probe, debug
0, normal package defaults, and the pinned 100,000-block fixture. Every case
must pass both PRESYNC/header passes, tip/hash/work, IBD completion, UTXO,
full level-4 VerifyDB, runtime-source/default checks, and clean owned shutdown.
No sample, extremum, or scheduled case is trimmed or replaced.

## Quality flags and hard stops

Serial precheck/pre median ratio `max/min <= 1.10` remains a separate **model
eligibility** condition. Its failure no longer prevents collecting the raw
16-case evidence. Parallel2 remains diagnostic.

Within-phase serial `max/min > 1.20` becomes a warning, not an eligibility or
collection stop. All samples and extrema remain in the original engine's
factor band. This does not improve the upper factor by excluding a slow
sample; no new factor or weighting is introduced.

The frozen engine's 20% serial pre/post drift, cross-kernel agreement, CPU
identity/interval requirements, and all other model checks remain unchanged.
The original engine file is byte-identical. Acquisition can complete while
model quality is inconclusive; a green acquisition job is not a passing
under-20 result.

The explicit combined wrapper requires valid prelude and post integrity
receipts. If the pre median condition fails, the combined result is
`inconclusive` and `under20_index_gate=false`, even if the bare engine would
qualify. The unchanged bare result is retained separately. Post/model failure
also cannot receive a combined pass. No point or factor is recomputed from
diagnostic CPU time.

Actual artifact/source identity, phase binary-hash, workload/KAT/checksum,
unit, correctness, or cleanup failures remain hard stops. Every phase's
fixed-workload integrity is checked immediately. A qualified CPU receipt that
contradicts the owned PID/TID identity is a hard failure. Ordinary unqualified
counter evidence receives no model credit or invented replacement value.

## Outside-workload CPU diagnostics

Wrap every unchanged calibrator invocation identically with
`/usr/bin/time -l`. Save raw stdout/stderr directly while it runs, then record
actual before/after calibrator hashes, return code, stream byte counts/hashes,
and parsed whole-child USER/SYSTEM/context-switch diagnostics before validation.
The executable, compiler, flags, instructions, iterations, KAT, result order,
and internal kernel timers are unchanged.

These diagnostics cover setup, KAT, and the whole child. They are not per-kernel
CPU measurements and never enter factors or the 17-hour model. Missing diagnostic
fields are reported as unavailable; the original raw streams remain retained.
Actual identity/KAT failures stop subsequent work without erasing raw output.

## Fixed boundary snapshots

Remove the continuous five-second host sampler. Record exactly one bounded,
read-only snapshot before and after each complete calibration phase and each
complete A/B case. These commands never run during a timed kernel or case.
A complete successful collection has 44 fixed snapshots: 12 calibration
boundaries and 32 case boundaries. Integrity failure retains the completed
prefix without replacement.

Snapshots retain load average; bounded `ps` PID, PPID, displayed CPU%, command
basename only; `vm_stat`; and available thermal/nominal-frequency data. Never
query process arguments. No background telemetry process or power-setting
change remains. Nominal frequency is not actual clock or hypervisor steal-time
telemetry and must not be described as such.

## Reporting and acceptance

Retain all 16 raw timings, source identities, proofs, process resources, CPU
intervals, every calibration sample/extremum, quality flags, time diagnostics,
and boundary snapshots. Export bounded individual records plus a complete END
record; use one shell completion wait and one direct raw job-log download.
Do not poll through AI calls or rerun for favorable numbers.

Report the unchanged raw A/B acceptance: GUI median reduction at least 5%,
GUI faster in at least three of four pairs, CLI median regression at most 5%.
Apply the unchanged engine to exactly four B cases per interface against the
original Nana reference and nominal 17-hour anchor, then apply the combined
eligibility wrapper. The existing index still requires median upper bound
below 20 and at least three individual upper bounds below 20.

The index is a limited CPU-component Regtest model, not universal hardware
correction or a full Mainnet duration forecast. Nana's SHA-NI and Intel's SSE4
backend differ; portable integer calibration does not capture that entire
instruction-set effect. Raw same-host A/B evidence is reported separately.
No new profiles are needed; the previous two exports remain available.

## Earlier evidence remains unchanged

- V4.1: all eight scored cases and both profiles remain retained. Raw CLI
  totals were 32.486618, 19.545226, 20.058324, 18.290110 seconds; GUI totals
  44.218784, 26.492646, 21.503487, 19.760098 seconds. Calibration drift
  1.282556/1.530590 left both indices inconclusive.
- V5.1: its job remains failed under its declared gate. It retained three
  warmups, precheck/pre, and zero A/B cases. The cache sample 0.774771393 seconds
  and all other raw values remain intact; that phase's spread was 2.158431.
  This revision does not relabel the prior job as passing.

The independent method assessment is preserved at
`/home/ak/.cache/codex-tmp/20261130T164216-43bcf44479b1/hardware-policy/controlled-v5-independent-audit/METHOD_ASSESSMENT_AFTER_V51.md`.

## Review status

Prepare-only inputs. No v6 product, calibrator, or native time command was
executed; no Git publication or dispatch occurred. Offline schema/mock tests
cover quality-independent 16-case acquisition, unchanged hard integrity stops,
combined ineligibility, retained stream diagnostics, time-wrapper serialization,
fixed boundary placement, bounded records, and unchanged frozen inputs. The
root and independent auditor review the exact v5.1-to-v6 diff before dispatch.
