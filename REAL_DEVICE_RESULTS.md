# Real-Device Test Results — iPhone 14 (`iPhone14,7`, A15 / T8110) on iOS 27.0 (`24A437`)

> **TL;DR**
> We built and ran a standalone test app on real hardware (`BuildVersion = 24A437` verified before and after) to test `mach_make_memory_entry` `MAP_MEM_ONLY` `wimg` cache-attribute changes on a GPU-touched Metal buffer.
> - **Confirmed on device**: A plain sandboxed userland process (`uid = 501`, **no kernel R/W, no Terminus, no `unsafe_krw`**) can invoke `mach_make_memory_entry` `MAP_MEM_ONLY` with a non-default `MAP_MEM_*` mode on a named entry wrapping a Metal buffer that was just used in a completed GPU Blit — and it returns **`KERN_SUCCESS` (`kr = 0`, ~26–37 µs) with no kernel panic and no reboot**.
> - **Also confirmed on device (negative canary)**: After changing to `MAP_MEM_WCOMB` (`new_wimg = 6`) or `MAP_MEM_IO` (`new_wimg = 7`), immediate bidirectional CPU↔GPU Blit coherency canaries all completed (`MTLCommandBufferStatus == 4`) with **`0 / 16384` mismatched 32-bit words** in both directions.
> - **Honest conclusion**: This proves the state transition that iOS 27.3's new `pmap_check_uat_wimg_change` panics on **is reachable and accepted by the kernel/SPTM path on iOS 27.0** via public userland API. It **does NOT prove an SPTM bypass**, and simple immediate Blit-based cache-aliasing was **not** observed. The candidate remains **unproven as SL4TER's bug**.

## 1. Build & Install Notes
- Standalone Objective-C test app (`WimgProbe`), bundle built for `arm64e` with Xcode 27.2 toolchain.
- No network imports, no `8975`, no `unsafe_krw`, no `initWithAcceleratorPort:` multi-instance Metal; only default singleton `MTLCreateSystemDefaultDevice()`.
- Installed via Apple native `codesign` + USB (`ideviceinstaller` / `devicectl device install app`) on `iPhone14,7` running `27.0` (`24A437`). (`BuildVersion` checked via `ideviceinfo` before and after all runs: unchanged `24A437`.)

## 2. Stage A + Stage B (Dry-run) Results
Sandboxed `uid = 501`:

| Step | Operation | Result |
|---|---|---|
| A1 | Create named entry over normal `vm_allocate` pages (`MAP_MEM_COPYBACK \| RW`) | `kr = 0`, valid `mem_entry_name_port_t` |
| A2 | `MAP_MEM_ONLY + MAP_MEM_NOOP` on that entry | `kr = 0` |
| A3 | `MAP_MEM_ONLY + MAP_MEM_WCOMB` real change on **normal non-UAT pages** | `kr = 0` (~11–18 µs) |
| B-prep | Allocate `0x10000` (64 KB) `MTLResourceStorageModeShared` `MTLBuffer` and run one default-queue Blit `copyFromBuffer` | `status = 4` (`Completed`), `gpuAddress = 0x1500068000` |
| B1 | Create named entry over the Metal buffer's mapped VA | `kr = 0` |
| B2 | `MAP_MEM_ONLY + MAP_MEM_NOOP` dry-run on the UAT/GPU-touched buffer | **`kr = 0`** (passes named-entry flags and permission gates without modifying `wimg`) |

## 3. Stage C (Real `wimg` Change) & Coherency Canary Results
All runs printed `STAGE_C_PRE_TRIGGER`, flushed (`fsync` + `sync()`) to a log file, executed the call, and logged `STAGE_C_RETURN` **before** touching the GPU again.

- **`MAP_MEM_WCOMB` (`perm = 0x4010003`, run twice on device)**:
  - Run 1 (pid 7297): `krC = 0`, `elapsed = 37 µs`, no panic, device alive (`24A437`).
  - Run 2 (pid 7340): `krC = 0`, `elapsed = 26 µs`, no panic.
    - Baseline coherency: D1 (CPU write → GPU fill+copy → CPU read) `status = 4`, `0/16384` mismatches; D2 (CPU write → GPU copy → CPU read) `status = 4`, `0/16384` mismatches.
    - Post-`WCOMB` coherency: D1 `status = 4`, `0/16384` mismatches; D2 `status = 4`, `0/16384` mismatches (`stale_like_prev_cpu = 0`).
- **`MAP_MEM_IO` (`perm = 0x2010003`, `new_wimg = 7`, run pid 7341)**:
  - `krC = 0`, `elapsed = 36 µs`, no panic (`24A437`).
  - Baseline D1/D2: `status = 4`, `0/16384` mismatches.
  - Post-`IO` D1/D2: `status = 4`, `0/16384` mismatches.

## 4. Mechanism Context & Interpretation (Why Simple Blit Did Not Diverge)
Offline follow-up disassembly in `24A437` (`pmap_batch_set_cache_attributes_internal` around `0xfffffff00a342694..0x3427ec`) shows that for target `wimg` values (`6`, `7`, `0xb`, `0x12`, `0x16`, `0x26`, `0x27`, `0x2e`) the function computes PTE template attribute/shareability fields (masking with `~0x31c` over `AttrIndx` and `SH` bits) and packs **`sptm_ops` batch descriptors** (opcodes `0x130` / `0x330`) dispatched to SPTM.

Plausible explanations for the coherent post-change results:
1. SPTM's cache-attribute batch handler updates and maintains memory attributes / cache state coherently enough that straightforward synchronous Blit operations see consistent data (Apple's SLC / IO-coherency path also hides simple DMA-visibility aliasing when `dsb ish` is issued).
2. Any exploitable effect of changing `wimg` on an already UAT-mapped page (if this is a security fix at all and not purely defensive hardening) may instead be **deferred** — e.g., only manifesting during a later SPTM **retype**, remap, or page-table transition that relies on frame cache-attribute metadata or on a specific cache-flush window — rather than immediate Blit read/write.
3. It may not be the specific primitive used by SL4TER's exploit at all (SL4TER's source is still unpublished, so linkage is unconfirmed).

We are publishing these real-device negatives alongside the positive reachability result so readers do not mistake "`kr = 0`" for a demonstrated SPTM bypass.
