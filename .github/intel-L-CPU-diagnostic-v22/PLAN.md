# L22r2 private owned GUI CPU diagnostic

Run one normal100000-block GUI case with the unchanged positive PRESYNC/tip/UTXO/VerifyDB/cleanup checks. Source979a1e40c9318ce0066c25b06e573829137fd316/tree1fc0e63e8b4c247eaca3c30035f53a1a11f4e319 and immutable packet7504 remain unchanged. Exact GUI SHA7406d36820e9f39d0170833882d79afc589c4781732f6076b7c56bc91dc6169c, UUID4c4c443b55553144a1e43c1b0af2284b and full runtime/TLS proof f962 remain checked. The actual shipping-byte preflight and all five field mutations pass locally without executing the Mach-O.

At the existing validated first-full-header hook, invoke only:

```text
/usr/bin/xcrun xctrace record --template 'Time Profiler' --attach OWNED_RECEIVER_PID --time-limit 5s --output OWNED_CASE/receiver.trace --no-prompt
```

No all-processes, launch, sudo, child-follow, security/configuration change or sample fallback is allowed. Three native birth snapshots and a100ms ownership monitor protect the target. Only the created tracer child can be terminated on failure. The whole normal adapter (sender, receiver and profiler) gets an explicit minimal environment with no inherited GitHub/Actions/SSH credentials. Actual HOME is preserved; CFFIXED_USER_HOME plus explicit datadir provide isolation. Process umask077 and exact owned0700 work admission precede all writes, including standalone emit.

Private caps: trace128MiB/4096 total child entries (files and directories), using a bounded iterative walk; record stdout/stderr64KiB each; TOC512KiB; exact run1 time-profile table32MiB; export stderr64KiB; record timeout25s and export timeouts30s. Preserve permission/tool/cap failures. CLI invocation does not establish actual sampling-start/body overlap. Actual TOC/time-profile schema, units, process rows, frame identity and overlap require observed-data review after private decryption. No native code interprets weights or computes CPU shares.

All raw data, argv, metadata, logs and errors remain private. Seal only the fixed owned regular-file allowlist plus inner SHA256 manifest with public recipient certificate SHA07dec006bd452ba486efd0ebd575329a17af101ef8d4ca22703f73af9bef6b47. CMS DER uses RSAOAEP SHA256/MGF1SHA256 and AES256CBC. Native exact-option capability is checked before profiling; unsupported crypto fails without plaintext fallback. Publish only ciphertext chunks and safe source/head/run/recipient/cipher pins. Ciphertext limit16MiB; no upload-artifact/cache or storage service is used.

CBC and inner hashes do not authenticate the payload. Nana must authenticate the exact GitHub head/run/job and verify the outer ciphertext SHA/length BEFORE root-only decryption with the Nana-only private key. Then validate inner inventory/hashes and inspect actual observed schema. No private key or release PGP key is present on the runner or in these runtime inputs. No calibration, model, forecast, acceptance calculation or throughput retry is performed.

Primary method references: https://developer.apple.com/kr/videos/play/wwdc2022/10106/ (process attach CLI); https://developer.apple.com/tutorials/instruments/determining-execution-frequency (Time Profiler execution samples). The export schema and native tool/permission compatibility are unproven until the single authorized diagnostic; no synthetic fixture is claimed as native compatibility evidence.

Revision2 retains the same collection and crypto method. Strict transport parsing now rejects all prefixed malformed lines/duplicate keys/incorrect frame order. Final trace bounds are checked again after exports and immediately before sealing. Original L22 inputs are preserved; no native run occurred. The corrected runtime label is diagnostic-only-L-GUI-CPU-v22, and the private work namespace is intel-L-CPU-diagnostic-v22-r2.
