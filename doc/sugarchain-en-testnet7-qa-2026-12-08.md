# Sugarchain En v31.1.2-en.14 Testnet7 QA — 2026-12-08

This report records the platform QA of the published v31.1.2 prerelease packages and the findings fixed in this branch. QA acceptance is **NOT MET**: required cases still fail or remain blocked, as listed below. Finishing a test run is not counted as a pass.

## Scope

- **Packages:** 13 runtime packages, each checked against its signed manifest and published checksum before use.
  - Linux x86_64, ARM64, ARM32 hard-float, PowerPC64 and RISC-V64 archives, and macOS Apple Silicon and Intel CLI archives and GUI ZIPs, built from en.13 source `7adfafad0a9676f0376cd7af5a392ffdbcd80283`.
  - Windows UCRT and MSVCRT portable ZIPs and setups, built from en.14 source `32416404d116c447d873e0bf5e6cb1c93dcd4ec2`.
- **Network:** Testnet7 with unchanged consensus (genesis `14f06e88eec9b21214a1eb54eee3cc03ceaf78ead1b16e40d8a383a5ff3e5e24`). No consensus, difficulty, genesis or time override. No mainnet funds were used.
- **Environments:**
  - Linux x86_64 natively; other Linux architectures emulated or on hosted CI.
  - macOS CLI on hosted native runners.
  - Windows on a physical Windows 11 host, a Windows 11 KVM guest and a Windows 10 22H2 KVM guest (2 vCPU, 6 GiB).
  - Guests are isolated local environments; they do not qualify every physical desktop.

## CLI results

| Package | Execution | PASS groups | FAIL | BLOCKED | N/A | RPC methods inventoried |
|---|---|---:|---:|---:|---:|---:|
| Linux x86_64 | native | 130 | 1 | 4 | 1 | 152 |
| Linux ARM64 | hosted native | 130 | 1 | 4 | 1 | 152 |
| Linux ARM32 hard-float | emulated | 130 | 1 | 4 | 1 | 152 |
| Linux PowerPC64 | emulated | 130 | 1 | 4 | 1 | 152 |
| Linux RISC-V64 | emulated | 130 | 1 | 4 | 1 | 152 |
| macOS Apple Silicon CLI | hosted native | 131 | 1 | 3 | 2 | 152 |
| macOS Intel CLI | hosted native | 131 | 1 | 3 | 2 | 152 |

The counts are assertion groups, not fully tested RPC methods. The FAIL in each row is D001. Coverage is partial: error states, optional services and all input combinations are not covered.

Windows portable core on the physical host: 42 PASS per CRT. The installed UCRT and MSVCRT builds in the Windows 11 guest also passed 42 core groups each. In every Windows build the helper suite reproduced D001 as a FAIL.

## Windows 11 GUI

Four packages were tested: WMP (MSVCRT portable), WMI (MSVCRT setup), WUP (UCRT portable) and WUI (UCRT setup). Each ran 20 feature families. Result: 73 cells executed, 6 accepted from earlier actual evidence, 1 pending.

| Family | WMP | WMI | WUP | WUI |
|---|---|---|---|---|
| R01-R03, R05-R13, R16, R18 | PASS (R09 PRIOR PASS) | PASS | PASS | PASS (R01, R02, R05 PRIOR PASS) |
| R04 language and reset | FAIL (D009) | FAIL (D009) | FAIL (D009) | FAIL (D009) |
| R14 | SCOPED | PASS | PASS | PASS |
| R15 | SCOPED | PRIOR PASS | PASS | PRIOR PASS |
| R17 overview, tray, sync overlay | PENDING | FAIL | SCOPED | SCOPED |
| R19 sign and verify | FAIL (D008) | FAIL (D008) | FAIL (D008) | FAIL (D008) |
| R20 fonts, files, external apps | PARTIAL | FAIL | PARTIAL | PARTIAL |

- **WMI R17:** after a native pointer activation of tray Show, the main window did not return; the cause is unresolved. A keyboard activation restored it.
- **WMI R20:** the browser opened from the GUI left background processes after its main process exited, so complete cleanup was not proven. This is not established as a product defect.
- **WMP R17:** kept pending as recorded. A separate fresh test passed overlay Hide and reopen using the keyboard.

Required native fee, transaction-context and PSBT checks (9 per package) all have actual results.

The WMP fee-target check passed in a fresh case. The original WMP failure ("Transaction creation failed!" while preparing a fee-target payment) stays on record with its cause unresolved. The captured dialog is the second of two. `WalletModel::prepareTransaction` first reports the specific wallet error, and that dialog was not captured.

## Windows 10 22H2

Windows 10 Enterprise Evaluation 22H2 (10.0.19045), installed from the Microsoft evaluation image with its published hash. It was activated by the ordinary online evaluation activation. Every case used a fresh isolated wallet directory on the Testnet7 fixture.

| Item | Result |
|---|---|
| WUP, WMP, WMI, WUI: launch and File > Exit (exit code 0) | PASS |
| Native wallet creation (4 packages) | PASS |
| Receive request, QR image and address copy (4 packages) | PASS |
| Message sign and verify, altered-message negative (4 packages) | PASS |
| Transfer in and native send with a custom fee (4 packages) | PASS |
| RPC-created PSBT loaded, signed and broadcast in the GUI (4 packages) | PASS |
| Backup and restore under a new name (4 packages) | PASS |
| MSVCRT setup with defaults, Run unchecked | PASS; setup exit code not observed |
| UCRT setup over MSVCRT, user data preserved | PASS |
| Uninstall: files, shortcuts and registration removed, user data kept | PASS; launcher exit code not observed |

- **QR:** the saved image matched the payment URI module for module (2,401 of 2,401) in all four packages.
- **Installed files:** the 12 files shared with each portable package are byte-identical.
- **Uninstall:** as designed, the installed `sugarchain.conf` stays in the install folder.

An earlier attempt on Windows 10 Enterprise LTSC 2021 (10.0.19044) is recorded as BLOCKED: its evaluation licence had already expired at installation.

## Other platforms

- **Linux GUI (x86_64, isolated X11):** the bounded native suite is complete (150 case records). The default and custom data directory, path error and pruned-start supplement passed.
- **macOS GUI ZIPs:** static package, ABI, resource and dependency checks only. GUI execution NOT RUN.
- **Multi-host Testnet7 network:** no third-party public Testnet7 network exists. The project owner's LAN network had two Linux en.13 nodes and one Windows en.14 UCRT daemon, mined from genesis to height 118 over v2 transport. These checks passed with exact ledgers:
  - fresh sync;
  - payments in both directions with mempool relay;
  - mining on both operating systems;
  - two-hop relay;
  - catch-up after a node restart.

## Findings

| ID | Finding | Status | In this branch |
|---|---|---|---|
| D001 | `sugarchain-util grind` used SHA256d, so the found nonce was rejected with `high-hash` | Confirmed FAIL on Linux, macOS and Windows | Fixed: grind with YespowerSugar |
| D002 | GUI "Create Unsigned" put a signed transaction into the PSBT | Confirmed FAIL on Linux and Windows | Fixed: strip signatures before filling the PSBT |
| D003 | RPC help examples used Bitcoin ports 8332/8333 | Confirmed documentation defect | Fixed: 34229 and 34230 |
| D004 | Windows setup welcome heading shows an inconsistent serif font | Reproduced; cause unproven | Not changed |
| D005 | Linux menu entry named `Sugarchain En` instead of `Sugarchain` | Confirmed | Fixed |
| D006 | Explicit `-platform` argument is rejected | Unsupported invocation, not a defect (`QT_QPA_PLATFORM` is documented) | Not changed |
| D007 | P2P user agent reported `/Satoshi:<version>/` | Confirmed on Linux, macOS and Windows | Fixed: `/En:<version>/` |
| D008 | Alt+A did not open the Sign and Verify address pickers | Reproduced on Linux and all four Windows packages | Fixed: remove the conflicting Clear All mnemonic |
| D009 | Korean Ctrl+Q did not quit (catalog text `Crtl + Q`) | Reproduced on Linux and all four Windows packages | Fixed: shortcuts are no longer translated |
| D010 | Sign message picker replaced the shared address model; open address books showed stale contacts | Confirmed on Windows; cause traced in source | Fixed: filter in the picker, keep the shared model |
| D011 | Windows setup installs no third-party license notices (77 files under `licenses\` in the portable ZIPs; setup installs only `COPYING.txt`) | Confirmed on Windows 10 22H2 | Not changed: the `licenses\` tree comes from the release packaging, outside this repository |

Other observations recorded without a defect class:

- The Overview shows the pre-release warning, because `CLIENT_VERSION_IS_RELEASE` is false (consistent with the prerelease tag).
- A duplicate GUI instance shows its error box titled "Payment request error".

## Not covered or blocked

- Hardware signer: BLOCKED, no device.
- macOS GUI execution: NOT RUN, no Mac available.
- Third-party public Testnet7 participation: no verified public peer exists. The owner network above is not a public-network result.
- WMP R17 cell: pending as recorded.
- Native Windows and macOS runs of this branch: not done. The branch was validated on Linux x86_64; see the pull request.
- Screenshots: kept private. Only individually reviewed images are published.

## Evidence

Receipts, ledgers and logs are kept outside the repository in the QA evidence store. They are not part of this branch. The results index lists 280 receipts with their hashes and passes its verifier (index SHA-256 `e7dedf978376e13415ee83f0ac28bc7d9b8f05a10f4cd5dc240ff9d6831e434e`).
