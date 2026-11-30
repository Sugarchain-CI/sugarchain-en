# Intel L owned GUI filesystem preflight recovery v21

Run one unscored 100,000-block normal GUI synchronization with the existing positive PRESYNC, full headers, tip, UTXO, VerifyDB and owned-process cleanup checks. The normal case adapter, fixture, node flags and resource readers are unchanged. No calibration, baseline comparison, model, forecast or acceptance calculation runs. The En12 sender prepares the same fixture; no baseline receiver case runs.

Execute the exact immutable L shipping GUI without replacing it with a raw image or changing its signature. Source `979a1e40c9318ce0066c25b06e573829137fd316`, tree `1fc0e63e8b4c247eaca3c30035f53a1a11f4e319`, packet commit `7504f0de7d3a1e7852e046cd9e4291a8fbc46026`, strong runtime proof `f9623719fd29e4029a29f21ab0b1c22c9bb66f9f9d8773adcb558e2f0aa694d0`. The exact SHA, UUID, complete runtime sections including file-backed TLS, zero-fill VM layout and text descriptor remain checked.

At the existing validated first-full-header hook (headers=100000, blocks<100000, IBD=true, earlier positive PRESYNC), start exactly one command:

```text
/usr/bin/sudo -n /usr/bin/fs_usage -w -f filesys -t 5 OWNED_RECEIVER_PID
```

The numeric PID comes from the adapter's owned GUI child. Three native birth snapshots bracket attachment and collection. A 100 ms liveness/birth monitor requests termination if ownership fails. It also requests termination on output overflow or timeout, using only `sudo -n /bin/kill -TERM OWNED_TRACER_CHILD_PID`. There is no name-based/global kill. Failed termination is recorded; the tracer retains its own five-second limit. Permission, SIP or unavailable-tool failures remain failures, with no security/configuration changes, fallback tracer or repeated window.

Capture stdout privately with an 8 MiB limit and stderr with a 64 KiB limit. Preserve captured prefixes, original observed lengths/hashes, truncation and exit status. Export gzip chunks with exact raw/compressed hashes; incomplete or truncated data cannot become successful diagnostic evidence. At least one timestamped filesystem event is required. Reaping the normal nodes and executable hashes remain checked.

The filesystem mode and exact PID selector exclude network/keyboard tracing and unrelated processes. The last wide-output suffix is a thread ID, not a PID attestation. PID ownership is established by the command and native birth checks. The existing macOS resource reader adds before/after USER/SYS/task I/O snapshots; no new guessed task-info ABI or compilation is introduced.

This window can overlap idle time after the synchronized endpoint. The normal case's first-full-header and endpoint timestamps remain exported. Record sizes/latencies are diagnostic observations, not CPU percentages, causal savings or mainnet estimates. Missing syscall types or events do not prove absence. No performance/quality cohort is retried.

Apple's primary reference documents the root requirement, explicit process selector, filesystem mode, five-second timeout and event fields: https://github.com/apple-oss-distributions/system_cmds/blob/main/fs_usage/fs_usage.1 . The standard runner must demonstrate actual tool availability; access is not assumed.

## L20 preflight correction

The previous diagnostic reached no case or tracer because the exact expected-image guard used a hyphenated UUID while the approved reader emits32 lowercase hex digits. L21 canonicalizes only that expected manifest spelling; UUID bytes, all four other descriptor fields, comparison strictness, binary signatures and shipping content remain unchanged. The exact production identity function was checked locally against actual retained shipping bytes, including five independent rejection mutations. This is a zero-observation preflight repair, not a performance/quality retry.
