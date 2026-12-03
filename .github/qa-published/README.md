# Published artifact CLI QA — R3

Checksum verification reads authenticated plaintext from `gpgv --output -` and machine status from a separate descriptor. This avoids the GnuPG2.5.21 file-output regression while retaining exit-code, pinned-signer and independent manifest-equality checks. [Upstream report](https://lists.gnupg.org/pipermail/gnupg-devel/2026-November/036509.html).

This is an initial executable subset of the approved Testnet7 plan, not a claim of full-plan or full-RPC coverage. It does not build source, execute GUI tests, access public peers or handle user wallets. The coordinator owns publication and dispatch.

## Repository layout and registration

Use only the public `Sugarchain-CI/sugarchain-en` repository:

- Copy `published-artifact-qa.yml` to `.github/workflows/`.
- Copy `artifact_qa.py`, `cli_extensions.py`, `segwit_address.py`, `matrix.json`, `release-public.asc` and synthetic unit tests to `.github/qa-published/`.
- Copy the reviewed fixture's `bootstrap.dat` and `fixture-manifest.json` to `qa-fixtures/testnet7/`. Its scalar-1 key is intentionally public test-only material and must never be used for real assets. A/B keys are newly generated in each job and never published.

Existing full CI reacts to all branch pushes and PRs. The coordinator must put `[skip ci]` in the QA-only commit and merge commit messages and verify that no full CI starts. Do not dispatch existing build/history/fuzz/release workflows. The new workflow has only `workflow_dispatch`, read-only token permissions and fixed standard runner labels. Register it on the default branch before dispatching. No commits, pushes or dispatches have been performed by this preparation task.

## Artifact authentication and execution

The harness uses En.13 assets from `decryp2kanon/sugarchain-en`, authenticates the clear-signed `SHA256SUMS.asc` using the independently pinned fingerprint `CF8F465D97437DA3BB25534D92F37F683E41E891`, compares its authenticated text with plain `SHA256SUMS`, and verifies each downloaded archive. It verifies actual executable headers, including PPC64 big-endian versus PPC64LE. Each present helper receives a help/startup case; absent helpers are N/A based on the signed archive inventory. A Qt help invocation is not GUI coverage. ABI/header errors or dependency failures are reported, not silently replaced by another architecture.

Native targets are Linux ARM64 (`ubuntu-24.04-arm`), macOS ARM64 (`macos-15`) and macOS Intel (`macos-15-intel`). Emulated Linux ARMhf/PPC64 big-endian/RISC-V64 use QEMU user mode and target cross-runtime packages on `ubuntu-24.04`. Package availability and binfmt registration are runtime prerequisites; failures remain visible. PPC64LE is never substituted. Binary runtime packages may be installed; no source compilation is allowed. Mac GUI ZIPs receive bundle/architecture and static code-signature integrity checks only, without GUI, Gatekeeper or notarization claims.

## Fixture and funding contract

Pass the independently reviewed SHA256 of `fixture-manifest.json` as the manual input. The manifest must contain `network=ISOLATED-TESTNET7`, exact `genesis`, `height`, `tip`, `bootstrap_sha256`, `bootstrap_bytes`, `funding_descriptor`, `funding_address`, `key_notice` identifying intentionally public material and `consensus_overrides=[]`. Height must be at least 101 and bootstrap size at most 4 MiB.

Each fresh node imports and verifies raw blocks. No chainstate/index is shared or trusted. All listeners and peers are loopback-only, seeds/discovery are disabled and `-fast-startup=0` is explicit. A native published Linux64 reference node supplies F/B for emulated targets and mines confirmation blocks; the target node validates them and executes A's wallet operations. Native targets use two processes of their own published architecture. A/B have independent generated keys. F has ordinary generated change keys plus the public fixed fixture descriptor.

Per job, the fixture import/individual RPC deadline is 1,800 seconds. Confirmation mining is limited to 32 blocks, each call to 250,000 hash attempts, with no difficulty/time/deployment override. The overall job deadline is 100 minutes. These are declared initial limits; a timeout/exhaustion is failure evidence, not permission to modify product consensus or relabel coverage.

## Executed subset when dispatched

The funded suite runs initial A10/B5 funding and legacy, wrapped-SegWit and native-SegWit recipient/return-input cases. In each case A sends B1; B explicitly spends the received output through PSBT to return A0.4. Fees are paid by senders and tracked cumulatively; mining rewards go only to F. The forward send does not guarantee a particular input script type, and the report says so. Both wallets sign legacy compact messages and verify across nodes, with altered-message/wrong-wallet/SegWit-address negative cases. Before-funding and funded backups of both wallets are restored/rescanned with exact ledger and key-signing checks, then each restored copy makes a confirmed 0.01-SUGAR payment to F. These additional debits/fees update the ledger; originals/clones are loaded one at a time.

R2 adds fresh encrypted-wallet lock/unlock, wrong-passphrase and passphrase-change checks; valid-checksum `sugar`/`rugar` rejection with an accepted `tugar` control; watch-only and two independent 2-of-2 P2WSH partial signers; locked-coin automatic-selection exclusion; native-SegWit raw signing and missing-input rejection; and `bumpfee`/`psbtbumpfee` replacement, low-fee and confirmed-transaction rejection. Auxiliary wallet fees do not change A/B balances. RPC registration/help is not a behavior pass: explicit positive/negative behavior annotations are separate from raw invocation/error records, and unannotated sides stay NOT RUN.

Remaining scope: clean restart persistence in this harness, every raw input-script-type combination, exhaustive coin-control/replacement policies and full per-RPC success/error behaviors. GUI/hardware signer/public-network cases are outside this workflow. These remain NOT RUN or fixture-BLOCKED; a green job means only its named cases succeeded. No runtime row is passed merely by these source changes or synthetic unit tests.

Optional funded BDB recovery consumes `qa-fixtures/legacy/{legacy-wallet.dat,legacy-manifest.json}` plus the equivalent `qa-fixtures/legacy-encrypted/` and separate manual manifest pins. The manifest supplies `target_genesis`, `wallet_sha256`, `funding_address`, `message_address`, an explicitly public synthetic `key_notice`, `encrypted` and optional public test-only `passphrase`. Only corrected historical Testnet key2 fixtures are applicable: old regtest address-book variants and key1 variants overlapping F are not valid substitutes. The source BDB is copied to an owned unloaded wallet directory, its key/script receives one newly confirmed Testnet7 coin, and migration/rescan must recover exactly that amount. The case verifies legacy backup/source identity, signature, a confirmed 0.25-SUGAR spend, then new-format backup restoration and a confirmed drain via `sendall`. Each variant is drained/unloaded before the next shares its intentionally public key. No fixture means BLOCKED. This never establishes genuine preexisting Testnet7 BDB transaction-history preservation; that row remains BLOCKED even when key/script recovery passes.

The runtime RPC inventory records positive/negative behavior IDs separately from successful RPC invocations and JSON-RPC errors. Observing a command, requesting help or invoking it without checking its behavior does not establish complete functional coverage. The coordinator can extend cases without rebuilding the shipping binaries.

Execution mode defaults to `NATIVE-LOCAL-CLI` outside Actions, `NATIVE-CI-CLI` inside Actions, and always `EMULATED-CLI` for QEMU targets. `--execution-mode` may explicitly select a truthful mode. The dispatcher performs a real authenticated RPC through its packaged child; QEMU targets require enabled binfmt registration so a child cannot silently become a host-architecture substitute. If the shipping Qt build lacks the offscreen plugin, its ELF/ABI inspection remains separate from the BLOCKED headless-help case; GUI remains NOT RUN.

The coordinator can pilot `--target linux-x86_64` locally; that target is excluded from the CI matrix. `--asset-directory` can read the already frozen En.13 archive, `SHA256SUMS` and `SHA256SUMS.asc` from one directory while retaining complete signature/hash checks. Use `--fixture`, `--fixture-manifest-sha256`, `--public-key` and a fresh private `--output` path. Only the coordinator launches this local node pilot.

## R3 functional profiles and known limitations

R3 adds functional tests of the packaged wallet, transaction and utility programs; all three QA indexes with readiness barriers; separate explicit opt-in encrypted legacy-key recovery; and supplemental RPC behavior cases. The default foreign-chain wallet rejection remains unchanged and is tested separately. Supplemental RPC cases run last, so the named-parameter rejection sweep cannot disguise missing preceding positive behaviors. Ordinary and opt-in confirmation mining shares the 32-block limit.

The separately pinned storage fixture contains genuine unchanged Testnet7 blocks through1001 and raw prefix files through1000. A separate target/reference pair exercises actual reindexing, three active block-event waiters, unbroadcast transaction abandonment, genuinely active rescan cancellation, whole-file pruning, import/remove pruned funds and retrieval of a missing old block. This pair never connects to payment-suite nodes and mines no extra block. Raw file hashes, framing, header linkage, genesis, heights and terminal hashes are checked before launch. Exclude the entire `storage-profile.private` directory from archives.

The Linux phase1 pilot completed113 groups:102 PASS, one real product FAIL, three BLOCKED, one N/A and six NOT RUN. Its only FAIL is `PT08`: published `sugarchain-util grind` returns double-SHA proofs rejected by the unchanged Testnet7 Yespower node. Preserve this positive-case product FAIL; do not turn it into a passing negative assertion. The separate native storage pilot passed all11 groups. Local results do not pass hosted platforms by inference.

An active private-broadcast abort profile is not enabled: source initialization requires reachable Tor/I2P and rejects this suite's isolated `-connect=0` configuration. Hardware signer operations require actual hardware. Positive `loadtxoutset` requires a recognized Testnet7 assumeutxo snapshot; the release provides none. Record these prerequisites explicitly. Genuine historical Testnet7 BDB transaction-history preservation remains BLOCKED; offline synthetic keys/scripts with new Testnet7 funding only prove the recovery scope stated in each case.

## Evidence and billing

Reassemble consecutive bounded lines inside each result frame without inserting newlines before JSON decoding. A readable local copy is saved as `public-results.json`. Sanitized JSON is emitted between `PUBLISHED_ARTIFACT_QA_JSON_BEGIN` / `_END` markers, limited to 96 KiB per job. It contains artifact hashes, environment/mode, case results, transfer txids/fees/balances and explicit coverage limits. The coordinator downloads the run's log ZIP. No `upload-artifact` or cache action is present, and no job summary upload is needed. Private node directories, wallets, cookies, generated descriptors, passphrases and raw console logs never enter uploads or stdout. Only the fixture's documented public scalar-1 material may be committed.

Official references checked during preparation:

- [Standard runners and public-repository compute](https://docs.github.com/en/actions/reference/runners/github-hosted-runners)
- [Actions billing: log files/job summaries do not count toward artifact storage](https://docs.github.com/en/billing/concepts/product-billing/github-actions)
- [Manual dispatch and default-branch registration](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/manually-run-a-workflow)
- [Skipping push/PR workflow runs](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/skip-workflow-runs)

There is no paid/larger/Warp runner, artifact/cache growth, source build or automatic push/PR trigger in this workflow. This does not modify organization billing settings or assume those settings protect unrelated workflows.

## Local synthetic validation

Run `python3 -m unittest discover -s .github/qa-published -p test_artifact_qa.py -v` in a registered temporary environment. Unit tests use synthetic headers/manifests and mocked signature tooling; they launch no node and read no wallet. Genuine signed-manifest verification is recorded separately. Native/emulated runtime rows remain NOT RUN until the coordinator dispatches and examines their results.

R2 implementation review: descriptor `listunspent.spendable` is not a private-key-availability test; verify the wallet flag and actual incomplete signing instead. `psbtbumpfee` does not call the wallet commit/MarkReplaced path; its manually broadcast confirmed conflict is checked separately from `bumpfee` replacement metadata. Qt shared font libraries absent from an emulated sysroot are environment-BLOCKED with header ABI status retained; no PPC64LE libraries or GUI-pass substitutes are allowed.

## Final integration follow-up

The composed Linux pilot completed131 groups:125 PASS, one confirmed product FAIL, four BLOCKED and one N/A, with28/32 confirmation blocks. The rich legacy profile proves compressed/uncompressed funded-key recovery and actual watch-only/solvables splits on its own graph, using two blocks. Separate focused checks pass target-owned signature errors, mempool accounting, full-range funded rescan, clean restart with unchanged chain/wallet ledger, and specific-method help. These focused additions do not retroactively alter the preceding composed-run counts.

`verified_workflow_map.json` attaches only reviewed target-A postcondition references after all required cases and fields pass. It does not equate a successful RPC invocation with semantic coverage. Integrated source hashes bind the map; changed source withholds annotations pending review. The map itself is not duplicated in the bounded public result frame.
