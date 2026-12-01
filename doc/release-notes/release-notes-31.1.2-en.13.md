Sugarchain En 31.1.2-en.13
=========================

This release retains the qualified Windows synchronization changes and removes the later Intel macOS synchronization experiments. Mandatory file-cache correctness repairs apply to Windows and macOS; Linux runtime algorithms retain the main baseline.

Changes
-------

- Limit short validation-callback batching and empty-removal notification optimizations to Windows x86-64 UCRT.
- Prevent duplicate Windows callback turns and preserve callback ordering and shutdown behavior.
- Preserve the measured MSVCRT synchronization baseline.
- Resolve optional Windows thread-description APIs at runtime and preserve compatibility when the API is unavailable.
- Rebuild Windows installers when their executable inputs change.
- Exclude the later Intel synchronization experiments and shared header-hash reuse from this candidate.
- Resolve macOS bundle dependencies using their original loader runpaths.
- Correct platform header dependencies and temporary-file handling in verification fixtures.
- Release retained block and undo handles after kernel C API operations on Windows and macOS.
- Invalidate Windows and macOS file caches when their paths are missing, renamed or replaced; permit Windows block-file delete sharing.

Verification and packages
-------------------------

The final release requires complete CI for its exact main commit. Published binaries must be built from that same source. The publication record contains the final source, actual check results, package inventory, and signature verification. Historical timing records are supporting evidence and are not measurements of newly built executables.

Runtime packages cover Linux x86-64, ARM64, ARM32 hard-float, PowerPC64 and RISC-V64; Windows x86-64 UCRT and MSVCRT installers and portable archives; and macOS Intel and Apple Silicon CLI and GUI archives.

Limitations
-----------

- No full Mainnet completion-time guarantee or new under-20-hour result is claimed.
- Cache identity validation adds per-reuse metadata work; its performance cost has not been benchmarked.
- macOS packages are not Apple-notarized.
- Native execution coverage must be distinguished from cross-build checks in the final verification record.
