# Sugarchain En critical code audit — 2026-12-24

This report records a source audit of the whole repository for critical defects, and the fixes in this branch.

**Nothing was built, run or tested.** The audit was requested as a reading exercise. The fixes and the new tests were checked by reading only and have never been compiled or executed. They need a full CI run before a merge.

## Scope

- **Audited revision:** `de86d3050de34f429987730c7658ccbf714ed761` (v31.1.2-en.15).
- **Upstream base:** Bitcoin Core v31.1, `9be056a8a72b624dae9623b2f7bded92c2a21c91`. En changes 731 files (+41,624/−12,330 lines).
- **Reference for network rules:** the official Sugarchain client v0.16.5.2, `64bc05ccc1dc2dcd4db9e86715c14dee12be6460`.

Method:

1. Read the En changes to the product code against upstream.
2. Compare the consensus rules one by one with the official client: header and block checks, SugarShield, YespowerSugar, subsidy, deployments, script flags and chain parameters.
3. Look for unchanged upstream code that is wrong under Sugarchain conditions: 5-second blocks, about 46 million headers, few transactions per block, an expensive proof of work and a 60-second future time limit. Most of the serious findings are in this group.

Limits of the audit:

- Runtime behavior, timing and build results are not covered. Numbers marked as calculated were not measured.
- Upstream code was not audited again in general, only where the conditions above change its behavior.
- Translation files were checked by script for placeholder errors. Images and other binary files were not reviewed. Historical benchmark documents and long test data were read in part.

## Findings fixed in this branch

| ID | Severity | Finding | Commit |
|---|---|---|---|
| A01 | Critical | Blocks with an old version were accepted, which could split En from the official network | `consensus: Reject pre-versionbits blocks` |
| A02 | Critical | The first Mainnet headers sync repeatedly discarded its own progress | `net: Keep low-work headers sync alive` |
| A03 | Critical | Coins with more than 9,999,999 confirmations (19 months) could not be spent | `wallet: Spend coins of any depth` |
| A04 | High | The wallet sent coins to Taproot addresses, where anyone can spend them | `wallet: Refuse sends to inactive Taproot` |
| A05 | High | Repeated known headers occupied the message thread with proof of work | `net: Do not re-verify known headers` |
| A06 | High | Sending with default settings failed without a fee estimate | `wallet: Enable the official fallback fee` |
| A07 | High | Opening a payment URI could use a freed socket | `qt: Close the URI socket before handling` |
| A08 | High | Block downloads timed out after 5 seconds | `net: Restore the 10-minute block timeout` |
| A09 | High, rare | Valid addresses that start with the letters `sugar` were rejected | `key_io: Try Base58 before the Bech32 prefix` |
| A10 | Medium | Block download stopped when the local clock was more than a minute slow | `net: Credit headers before a future one` |
| A11 | Medium | A slow clock at startup led to an offer to rebuild a valid database | `node: Tolerate a slow clock at startup` |
| A12 | Medium | A shutdown while a wallet was loading could hang the GUI | `qt: Avoid a wallet thread deadlock on exit` |
| A13 | Medium | A shutdown with an open dialog could abort the GUI or reset all options | `qt: Treat a hidden dialog as no answer` |
| A14 | Low | The clock warning appeared only at an offset of 10 minutes | `net: Warn when the clock is a minute off` |

### A01. Missing block version rule

The official client rejects `nVersion < 0x20000000` once SegWit is active, which is every block after genesis (`src/validation.cpp:3321` in that client). En had only the upstream limits for versions 2, 3 and 4. En would accept and build on a block that the official network rejects.

- **Fix:** `ContextualCheckBlockHeader()` applies the same signed comparison and the same reject reason on Mainnet and Testnet7. Regtest keeps the Bitcoin rules.
- **Test:** `mainnet_block_version_boundary`. All 6,000 Mainnet headers in the test data have version `0x20000000`.
- **Limit:** headers that are already in a block index are not checked again.
- No other difference from the consensus rules of the official client was found.

### A02. Headers sync discards its progress

A new Mainnet node first checks the claimed work of about 38 million headers (PRESYNC) and then downloads them again (REDOWNLOAD). This takes hours, and all state belongs to one peer. Two upstream assumptions fail here:

- After each accepted batch the node forgot that its next `getheaders` was still outstanding. The next block announcement, a few seconds later, caused another `getheaders` from the best header. The answer did not continue the sync, so the node dropped the sync and started again from the last accepted header.
- An outbound peer without a known best block is evicted after about 22 minutes. During PRESYNC the best block of the sync peer is always unknown.

The log of an earlier 39-hour Mainnet run shows both effects. The first peer was dropped 22 minutes after PRESYNC started, and the reported height fell from 1,226,000 to 938,000. Later, the node accepted the first 1,000,782 headers in 46 seconds, but needed another 5.5 hours to reach 5,000,782. With only one reachable peer, the initial sync would practically never complete.

- **Fix:** while a low-work headers sync is waiting for its own answer, block announcements and a free sync slot send no other `getheaders`, and the peer is not evicted for an unknown chain. A peer that stays silent for 20 minutes loses this protection. The existing headers sync timeout still applies. The official client has comparable guards for its checkpoint sync.
- **Trade-off:** a silent outbound peer is evicted after about 40 minutes instead of 22.
- **Test:** `p2p_low_work_headers_sync.py` covers a block announcement during REDOWNLOAD, the loss of another sync peer, and eviction of a silent peer.
- Upstream has related reports, but no fix for this cause: [#26391](https://github.com/bitcoin/bitcoin/issues/26391), [#33547](https://github.com/bitcoin/bitcoin/issues/33547), [#33553](https://github.com/bitcoin/bitcoin/pull/33553), [#35839](https://github.com/bitcoin/bitcoin/pull/35839).

### A03. Old coins could not be spent

The default maximum depth for coin selection was 9,999,999 confirmations. That is 190 years with 10-minute blocks, but 579 days with 5-second blocks. The balance included older coins, but the GUI, `sendtoaddress`, `send` and `listunspent` ignored them. `sendall` left them behind without a message.

- **Fix:** no default limit, including the `listunspent` default. An explicit `maxconf` works as before.
- **Test:** `old_coins_remain_available`.
- The official client has the same limit (`src/wallet/wallet.h:851`, `src/wallet/rpcwallet.cpp:2944`) and is not fixed by this branch.

### A04. Sends to Taproot addresses

Taproot never activates on Mainnet and Testnet7. Without its rules, a Taproot output needs no signature. The wallet already refused to receive on such addresses, but it still sent to them without a warning. The official client does not accept these addresses.

- **Fix:** `CreateTransaction()` and `sendall` refuse Taproot recipients and Taproot change on these networks. Address decoding, raw transactions and Regtest are unchanged.
- **Tests:** `native_mainnet_output_policy`, `feature_sugarchain_testnet.py`.
- This changes wallet policy. No comparable check for sending was found in other clients. It is a separate commit and can be dropped on its own.

### A05. Proof of work for known headers

The node checked the proof of every received header before it looked for the header in its index. The proof cache holds a small part of the chain, and headers loaded from disk have no proof evidence in the running process. After a restart, one message with 2,000 known headers cost about one to two seconds on the only message thread (calculated from measured proof rates). The headers are valid, so the peer was not punished.

- **Fix:** check first that the headers are connected, skip the headers that are already indexed, and prove only the rest. `AcceptBlockHeader()` does not check the proof of known headers either. Unknown headers are proven as before, and skipped headers create no proof evidence.
- This replaces the evidence check for the header message path that `doc/ibd-optimization.md` describes. Block reception and disk reads keep it.
- **Test:** `indexed_header_messages_after_cache_eviction`.

### A06. No fallback fee

Fee estimation needs on average 0.1 transactions per block. The Mainnet statistics in the chain parameters, from September 2020, give about 0.027. The current rate was not measured. Without an estimate and with a fallback fee of 0, `sendtoaddress` and the recommended fee in the GUI failed. The functional tests did not show this, because the test framework sets `-fallbackfee`.

- **Fix:** the default is 0.0002 SUGAR/kvB, as in the official client. `-fallbackfee=0` still disables it.
- **Test:** `default_wallet_sends_without_fee_estimate`.
- The Send page now shows the upstream warning about the fallback fee most of the time. The text was not changed.

### A07. Freed socket in the payment URI handler

`PaymentServer` handled the request before it closed the connection. An error opens a message box with its own event loop, which can delete the socket while the handler still uses it. A web link can trigger this in a running wallet.

- **Fix:** close and release the socket first, then handle the request from the event loop.
- **Test:** none. `PaymentServer` has no test coverage.

### A08. Block download timeout

Upstream defines the timeout as one block interval, plus half an interval for each other downloading peer. With 5-second blocks, 10 minutes became 5 seconds. A full block would need 6.4 Mbit/s, and any local pause of a few seconds could disconnect honest peers.

- **Fix:** 10 minutes plus 5 minutes for each other downloading peer, as in upstream and the official client.
- **Trade-off:** an unresponsive peer can hold a requested block for up to 10 minutes, as in the official client.
- **Test:** `mainnet_block_timeout_queued_body`.

### A09. Addresses that look like Bech32

Any string that started with the Bech32 prefix was decoded only as Bech32. Bitcoin Base58 addresses cannot start with `bc`, but Sugarchain P2PKH addresses start with `S` and P2SH addresses with `s`. About 1 in 569,000 of each starts with the letters `sugar` in some capitalization (calculated). The wallet rejected these valid addresses, and one of them in the address book could stop the migration of an old wallet.

- **Fix:** try Base58Check first, as the official client does.
- **Test:** two new vectors in `key_io_valid.json`.

### A10. Slow clock and block download

Headers more than 60 seconds ahead of the local clock are rejected. With a slow clock, every answer up to the tip ends in such a header. The node stored the headers before it, but did not record that the peer has them, and requested no blocks.

- **Fix:** credit the accepted headers to the peer. The node then follows the chain with a delay instead of stopping.
- **Test:** `mainnet_future_header_keeps_accepted_headers_available`.

### A11. Slow clock at startup

Startup failed when the stored tip was more than 60 seconds ahead of the local clock, and the GUI then offered to rebuild the database. This is a sanity check of the clock, not a consensus rule.

- **Fix:** allow two hours, as upstream and the official client do. The 60-second limit for new headers is unchanged.
- **Test:** `mainnet_startup_tolerates_slow_clock`.

### A12 and A13. Shutdown while the GUI is busy

An external shutdown (`stop`, a signal or a log-off) hides an open dialog, and the dialog then returns no button.

- **A12:** the GUI thread waited for the wallet worker while the worker waited for the GUI thread. The destructor of `WalletController` now serves the pending call while it waits.
- **A13:** the box for an unsigned transaction reached `assert(false)`, and the reset question treated the missing answer as a yes. Only an explicit choice counts now.
- **Tests:** none.

### A14. Clock warning

The node warned about a wrong clock only from 10 minutes, but rejects headers from 60 seconds. The threshold is now one minute, covered by `timeoffsets_warning`.

## Not changed

These items are not fixed in this branch. They need a decision or a separate change.

| Severity | Item |
|---|---|
| Medium | After a restart, each historical block that is read from disk needs a new proof. A rescan or an index build over the whole chain spends about 38 hours of one desktop CPU thread on proofs (calculated). The official client has the same cost. |
| Low | The headers sync timeout of about 13 hours requires about 800 proofs per second on Linux and Intel macOS. A slower machine loses its sync peer and the PRESYNC progress. |
| Low | PRESYNC progress exists only in memory. A restart during PRESYNC starts it again. |
| Low | On Windows, the migration of the Komorebi GUI settings appears never to run, because the check for an existing profile creates that profile. Not confirmed on Windows. |
| Low | The Windows installer refuses to run after the program folder was deleted by hand. |
| Low | The ARM32 package cannot hold the Mainnet block index in a 32-bit address space (calculated). |
| Low | When opening an existing block file fails once, the second attempt can truncate the file. This is upstream code and very unlikely. |
| Low | Pruned nodes do not answer `getblocks`, because 288 blocks are less than the assumed one-hour margin. Current clients use `getheaders`. |
| Low | GUI: the status can read "Up to date" while the node is up to 90 minutes (about 1,080 blocks) behind. |
| Low | Documentation: `doc/tor.md` and `doc/REST-interface.md` use Bitcoin ports, and `doc/README_windows.txt` does not list Testnet7 as a supported network. |

Other paths that repeat a proof for data that the node already has were reported to the project owner separately. The open follow-ups of [#31](https://github.com/decryp2kanon/sugarchain-en/pull/31) are not repeated here.

## Validation

- Build, unit tests, functional tests, sanitizers and lint: **not run**.
- No commit was compiled on its own.
- The new tests were never executed, and it was not shown that they fail without the fixes.
- CI does not run for pull requests in this repository. The jobs are limited to the CI repository.
- Done without project code: `git diff --check`, a Python syntax check of the changed test scripts, and an independent calculation of the two new address vectors.

Recommended before a merge:

1. A full CI run.
2. A Mainnet sync from an empty data directory with a single peer (`-connect`), for A02.
3. A payment from a Mainnet wallet whose coins are older than 19 months, with default settings, for A03 and A06.
