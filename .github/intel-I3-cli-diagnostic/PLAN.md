# Intel I3 CLI diagnostic profile v14

Run one diagnostic-only native correctness synchronization with the exact immutable I3 shipping daemon. This profile investigates scheduler, validation, network and kernel call paths after the completed I3 comparison; it supplies no performance acceptance or replacement observations.

- Source: `4188effebf1ec8213b81e823f90c0e1a02fa0706`; tree: `a755c2a06def46c9785bf62bb8b207763540252a`.
- Public packet: `a240fde3bb1333621c3bcba502ba78f58b8ddac3`; archive SHA-256: `0a418ffe915ffa67077f3a1fb5fd7621666b9aff3db35d1978f4f362e84685fa`.
- The actual shipping daemon runs without replacement or re-signing. Its complete runtime sections, zero-fill layout, UUID, source and executable digest are checked. A matching retained compiled daemon supplies a local-only symbol map; symbols and raw binaries are not uploaded.
- Use one standard public `macos-15-intel` job. No compilation, calibration, scoring, cache/artifact upload, larger runner or general CI is included.
- Reuse the frozen normal 100,000-block fixture, independent published En12 sender, node defaults, two-pass PRESYNC, independent tip/chainwork, UTXO, full VerifyDB and owned cleanup checks.
- Start `/usr/bin/sample` on the whole owned receiver PID at accepted full headers 100,000, after earlier positive PRESYNC, while blocks remain below 100,000 and IBD is true. Three native process-birth snapshots and the exact daemon Binary Images UUID bind the sample to the owned process. Record all receiver threads for five seconds at one-millisecond intervals.
- The existing adapter's version/preflight calls are retained. No additional synchronization warmup or cohort is added.
- Sampling perturbs the 100-microsecond scheduler spin and one-millisecond batching. This is a block-processing diagnostic window, not a whole-sync cost attribution or an unprofiled timing observation. Previous scored results, calibration failures and outliers remain unchanged. Regtest does not establish a mainnet duration forecast.
- Export the complete raw sample under the existing eight-MiB cap using bounded compressed log frames. Refuse oversized/truncated exports explicitly. Download the ordinary job log and decode locally; no measurement rerun is attached.

The runtime consists of the 22 paths in `prepared-inputs.json`. The sampler, normal adapter, common implementation, resource readers, fixed fixture and strong Mach-O reader remain byte-identical to the reviewed G-v9 inputs. The changes bind the actual I3 packet/source and switch the single receiver from GUI to CLI. Diagnostic log records use `INTEL_I3_CLI_DIAGNOSTIC_*`, and the decoder rejects scored/model data.
