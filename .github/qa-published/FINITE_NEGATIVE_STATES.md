# Published wallet error-state supplement

Exercise the finite error states required by the Testnet7 QA plan that were not covered by the original positive suite. Run actual signed release binaries without rebuilding or modifying the product. The original published-package workflow and its recorded results remain unchanged.

The supplement covers:

- Reject an amount with excessive decimal precision.
- Reject a duplicate wallet restore destination and preserve the source backup and existing destination.
- Reject malformed base64 and a truncated real owned-input PSBT.
- Reject signing a funded raw transaction and a PSBT with a locked wallet; allow an unsigned PSBT control and verify successful signing after unlocking.
- Reject a backup path below an owned regular file.
- Reject a negative block height through the method-specific validation path.
- Preserve caller wallets, balances, mempools, chain tips and source backups after cleanup.

`finite_negative_states.run(a, b, report, fixture, out, api)` requires a new output path, independent funded A/B wallets, the controlled reference F wallet and the genuine 111-block fixture. The module performs no mining, broadcast or caller-node shutdown. Temporary signing and restore wallets contain deliberately public fixture keys only.

`negative_published_qa.py` authenticates the selected release, checks target ABI and actual CLI genesis, starts independent target/reference nodes and mines exactly one funding block for A10/B5. Emulated target executables retain their declared QEMU prefix and sysroot; a native reference only supplies funding. The runner then executes FN00–FN07, checks unchanged ledgers and empty mempools, and stops its owned processes normally. Source pins cover the imported controller files independently of release signature verification.

The additive `published-wallet-negative-qa.yml` workflow is manual-only. It selects standard runners for native Linux ARM64, native Apple Silicon/Intel macOS, and explicitly labeled ARM32/PowerPC64/RISC-V64 user-mode emulation. It uploads no private runtime state or artifact bundle. Local native Linux and Windows package paths run separately.

The initial native Linux integration run completed all 17 recorded groups, including eight FN groups, with one genuine funding block and both owned processes exiting zero. This is evidence for that native run only; it does not qualify another architecture, OS or package path. The prior `util grind`, GUI PSBT, branding and shortcut findings remain separate findings.
