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


---

## 5. Update (2026-12-31): Kernel-Read-Verified Ground Truth (`vm_page.wimg` & Live CPU PTEs)

Using Terminus kernel read access in **strictly read-only** mode (`krw_kreadbuf` only, **zero kernel writes** by our module) running on `iPhone14,7` `24A437`, we read the live hardware page tables (via `pmap` root virtual address `pmap+0` and 16 KB three-level walk) and the `vm_pages` array (`first_ppnum` / `vm_page` stride 64 B, `wimg` bits at `vm_page+0x38`) **before and after** the same `mach_make_memory_entry` `MAP_MEM_ONLY` call on a GPU-Blit-touched `MTLBuffer`.

### 5.1 Confirmed: `wimg` and live CPU PTE memory attributes really change
With `MAP_MEM_ONLY + MAP_MEM_WCOMB (4)` (`perm = 0x4010003`, 4 pages / 64 KB):
- **Before**: all 4 pages had `vm_page.wimg = 0` and CPU PTE `0x00600008...0e43` (`AttrIndx = 0`, `SH = 2`).
- Call returns **`krC = 0`** (6–37 µs).
- **Immediately after**: all 4 pages had **`vm_page.wimg = 6`** and **CPU PTE `0x00600008...0c47`** — i.e. **`AttrIndx: 0 → 1` and `SH: 2 → 0`** — with physical page bases unchanged.
- The modified PTE values **persisted** even after subsequent GPU Blit traffic (re-read via KRW after GPU canaries).

### 5.2 Sequential post-change tests still show no aliasing or remap fault
On a clean resident process (kept alive without exiting; phone stayed on `24A437` with no panic):
- Post-change bidirectional CPU↔GPU Blit canaries: `status = 4`, **`0 / 16384` mismatches**.
- **Unmap + remap canary**: after filling pages with `0x66` on GPU, `vm_deallocate` of the original CPU VA (`kr = 0`, keeping the `parentPort` named entry alive), then re-mapping that named entry via `vm_map(..., parentPort, ...)` (`kr = 0`):
  - New mapping reads **`0x66666666` in all `16384 / 16384` words** (`0` zero words, `0` corrupted words);
  - KRW confirms `newVA` maps the **exact same physical page** and carries a valid PTE with the new `AttrIndx=1`/`SH=0` bits; CPU reads return correct data and SPTM raises no error.

### 5.3 Interpretation of the ground-truth results
- **Not a no-op**: `MAP_MEM_ONLY` genuinely rewrites physical-page `wimg` state and live CPU PTE memory-attribute/shareability bits on UAT/GPU-mapped pages from pure userland, and returns `KERN_SUCCESS` on iOS 27.0 (whereas iOS 27.3 would hard-panic).
- **Why no simple aliasing**: because `pmap_batch_set_cache_attributes_internal` batches these updates into `sptm_ops` executed by SPTM (rather than XNU privately bypassing SPTM), sequential changes are handled consistently enough that ordinary DMA/BLT and remap paths see correct data.
- **What remains untested**: the 27.3 guard checks `sptm_paddr_is_inflight` *before* `sptm_paddr_is_last_mapping`, suggesting the protected case could be a **concurrent race** (changing `wimg` concurrently while the frame is undergoing an in-flight SPTM transition/retype), which single-threaded sequential tests cannot hit.
- **Bottom line**: Still **no SPTM bypass demonstrated**, and linkage to SL4TER's unpublished exploit remains **unproven**.


---

## 6. Live UAT-Page-Table Verification: Three-Way Attribute Non-Synchronization Confirmed on `24A437` (and Exact Reachability Boundaries)

> This section supersedes/refines the speculative interpretations in Sections 4–5.3 (where we hypothesized that SPTM's `sptm_ops` batch handler might be maintaining cache coherency across UAT). We have now directly read the UAT page tables in which our test pages' leaf PTEs live and verified SPTM's `func 0x15` / `papt_update_mapping` machine-code contract on the device's exact SPTM build.

### 6.1 Safe KRW method: XNU's own SPTM PA→kernel-VA region table (no physical-aperture blind scans)
Blindly reading physical aperture aliases (`paddr + delta`) for pages filtered from SPTM's frame table can fault in unmapped physical-aperture slots. Instead, XNU itself contains an official translation helper (`0xfffffff00aa025f0` unslid) used by XNU's `uat.c` code to dereference UAT page tables:
- Globals (unslid VA): `[0xfffffff007c5f530]` = pointer to `u32` region count `N`; `[0xfffffff007c5f538]` = pointer to an array of **24-byte** entries `{ pa_start(u64), va_base(u64), page_count(u32) }`.
- For any physical address `pa` in `[pa_start, pa_start + page_count*0x4000)`, the mapped kernel VA is `kva = va_base + (pa - pa_start)`.
- Self-consistency check: XNU's FTE array base (`tblBase`) lies inside `region[0]`'s `va_base` window. Using this official mapping, we read **all `frame_type == 24` (`XNU_IOMMU`) pages in the live FTE table with zero read failures** (e.g. `167/167` in `399 ms`, or `175/175` in `419 ms` on another sample; the pool size varies dynamically), plus SPTM's protected FTE array via `tblBase` (`paMin`, `paMax` globals).

### 6.2 Correction to an earlier assumption: Metal `MTLBuffer` pages DO have UAT (`type=24`) leaf PTEs
By writing unique 64-byte per-page signatures into our own `MTLBuffer.contents` after a GPU Blit, and matching them against physical pages referenced by bit-55 leaf entries in UAT (`type=24`) page tables (read via official `kva`), we found **at least 64 distinct physical pages of a single Metal buffer mapped by active UAT leaf PTEs**. Each match was cross-verified to be the exact same physical page as our CPU pointer via a canary write/read-back test (write unique 8-byte value to `user_va`, observe it at the physical page's region-`kva`, then restore).

UAT `state_object` and page-table format confirmed from SPTM machine code (`24A437` `SPTM-820.0.22`):
- Endpoint argument `a1` is the **physical address** of `state_object`, which lives inside a frame of FTE type `24` (`XNU_IOMMU`); fields: `+0` `u8 type` (`0x05`/`0x0e` bit subsets), `+8` `ttbr0` PA, `+16` `ttbr1` PA, `+24` `u16 context_id` (`≤0x40` or `0xFFFF`), `+26` `u8 current_state` (`2` = READY). Nineteen real `state_object` instances were located this way (several with active `context_id` 1–8).
- `uat_walk_tables` (`0xfffffff0270ace00`) is a **3-level** walk: L1 index `(G[424] & vaddr) >> 36`, L2 `(vaddr>>25)&0x7ff`, L3 `(vaddr>>14)&0x7ff`. Table descriptors and leaf PTEs require `(tte & 3) == 3`; physical addresses are masked with **`0xFFFFFFFFF000`** (bits `[39:12]`). Leaf PTEs also carry fixed bit10 (`0x400`) and bit55 (`0x0080000000000000`) from `MAP_CONTINUE` (`0xfffffff0270ada40`), and UAT `memattr` sits in bits **`[4:2]`** (`(pte >> 2) & 7`; `0` = `MEMATTR_CACHED`, `2` = UNCACHED).
- Our Metal shared-buffer UAT leaf PTEs had the form `0xc00008...c8b` (e.g. `0xc0000889c5cc8b`): physical address bits exact, low byte `0x8b` → **`memattr = (pte >> 2) & 7 = 2` (UNCACHED)**, with FTE `write_exec_refcnt` (`c12`) = `2` (nonzero → SPTM's `sptm_paddr_is_last_mapping` returns "still referenced").

### 6.3 Three-way ground truth on live UAT-mapped pages: CPU `wimg` changes, UAT PTE and FTE refcnts do NOT
Using two-step `mach_make_memory_entry` `MAP_MEM_ONLY` from pure userland (`uid = 501`, sandboxed; all three calls returned `krP = krT = krR = 0`), we changed `wimg` on pages **proven by 64-byte signature + canary to be mapped by active UAT leaf PTEs**, held the modified state for 100 ms, and then **automatically restored `MAP_MEM_COPYBACK`**. All reads used only the static `vm_pages` array (`vm_page+0x38` `wimg` bits, bounds-checked), official region-`kva` UAT PTE slots, and `tblBase` FTE slots.

| Target physical `pa` | Mode | CPU `vm_page.wimg` (before → held 100 ms → restored) | UAT leaf PTE value (before → after → hold) | FTE refcnts (`c8 / c12`) |
|---|---|---|---|---|
| `0x889c5c000` | `2` (IO) | `0 → 7 → 0` | `0xc0000889c5cc8b` (unchanged) | `c8=0, c12=2` (unchanged) |
| `0x95716c000` | `2` (IO) | `0 → 7 → 0` | `0xc000095716cc8b` (unchanged) | `c8=0, c12=2` (unchanged) |
| `0x907758000` | `2` (IO) | `0 → 7 → 0` | `0xc0000907758c8b` (unchanged) | `c8=0, c12=2` (unchanged) |
| `0x8e6d50000` | `2` (IO) | `0 → 7 → 0` | `0xc00008e6d50c8b` (unchanged) | `c8=0, c12=2` (unchanged) |
| `0x889c5c000` | `4` (WCOMB) | `0 → 6 → 0` | `0xc0000889c5cc8b` (unchanged) | `c8=0, c12=2` (unchanged) |
| `0x95716c000` | `4` (WCOMB) | `0 → 6 → 0` | `0xc000095716cc8b` (unchanged) | `c8=0, c12=2` (unchanged) |
| `0x907758000` | `4` (WCOMB) | `0 → 6 → 0` | `0xc0000907758c8b` (unchanged) | `c8=0, c12=2` (unchanged) |
| `0x8e6d50000` | `4` (WCOMB) | `0 → 6 → 0` | `0xc00008e6d50c8b` (unchanged) | `c8=0, c12=2` (unchanged) |
| `0x953ca4000` | `2` (IO) | `0 → 7 → 0` | `0xc0000953ca4c8b` (unchanged) | `c8=0, c12=2` (unchanged) |
| `0x92a344000` | `2` (IO) | `0 → 7 → 0` | `0xc000092a344c8b` (unchanged) | `c8=0, c12=2` (unchanged) |
| `0x8ccd20000` | `2` (IO) | `0 → 7 → 0` | `0xc00008ccd20c8b` (unchanged) | `c8=0, c12=2` (unchanged) |
| `0x8b2400000` | `2` (IO) | `0 → 7 → 0` | `0xc00008b2400c8b` (unchanged) | `c8=0, c12=2` (unchanged) |

**Result**: `wimg` changed cleanly (`0 → 7` for `MAP_MEM_IO` and `0 → 6` for `MAP_MEM_WCOMB`) and restored to `0`, while **every UAT leaf PTE remained bit-for-bit identical** (`uatChangedAny = 0`) and FTE mapping refcnts stayed unchanged (UAT mapping remained live). The device stayed on **`24A437`** with zero kernel panics throughout these runs.

### 6.4 Why UAT stays unchanged: exact `func 0x15` (`UPDATE_DISJOINT_MULTIPAGE`) → `papt_update_mapping` contract
Offline disassembly of the device's exact SPTM binary (`24A437` `SPTM-820.0.22`) and `24A437` XNU closes the mechanism:
- XNU's `pmap_batch_set_cache_attributes_internal` (`0xfffffff00a341f58` unslid in `24A437`) batches frame updates and calls XNU's `func 0x15` wrapper (`0xfffffff00aa035b0` unslid). SPTM's `func 0x15` handler (`0xfffffff0270eeb48`) is `sptm_update_disjoint_multipage`.
- Its 24-byte batch items have `{ paddr @+0, option/desc u64 @+8, u32 @+0x10, u32 flags w19 @+0x14 }` (`ldp w2, w19, [x27, #0x10]`; flag bit9 `0x200` skips an item). It briefly adds a `+2` shared pin to `FTE+0` (explaining transient `FTE h0 = 2` observations) and releases `-2` on exit.
- It calls **`papt_update_mapping` (`0xfffffff0270d1924`)** at `0xfffffff0270eed28..0xeed48` with:
  - `w1 = 0xff` → permission-update block skipped (and flag bit0 in `w3` is never set, so **PAPT permissions are never changed**; permission changes are only permitted under the `FTE+0` exclusive retype lock);
  - `w2 = (w21 >> 2) & 7` (cache attribute index);
  - `w3 = ((w19 & 0x100) ? 0x80 : 0) | ((w19 & 0x20) ? 2 : 0)` → `w3 ∈ { 0x00, 0x02, 0x80, 0x82 }`. Thus **bit1** (write `w2` into **PAPT** PTE bits `[4:2]` cache-attribute field) is gated by batch flag `0x20`, and **bit7** (skip PAPT TLBI) is gated by batch flag `0x100`; when bit7 is clear and the PAPT entry was valid, it issues a PAPT TLBI (`dsb ishst` → TLBI via PAPT root `[G+0x1f8]` → `dsb ish`).
- **`w3` can never contain bit6 (`0x40`)**, which is the only flag that invokes the L2 cache maintenance helper (`0xfffffff0270a3fc4`, touching L2 cache controller registers `s3_0_c15_c4_0/1`). So `func 0x15` performs **no L2 cache clean/invalidate**, **never writes UAT page-table leaf PTEs**, and **never issues GMMU outer-shareable (`e1os`) TLBI**.
- Therefore the three-way state after a `wimg` change is precisely: **CPU user PTE (and XNU-side PAPT cache attributes, subject to batch flags) change, whereas UAT leaf PTEs and UAT-side translation/cache bookkeeping remain untouched and still reference the physical page.** That explains why iOS 27.3 added the pre-`func 0x15` tripwire (`sptm_paddr_is_last_mapping`).

### 6.5 Boundaries and negative results: why this non-synchronization is NOT itself an SPTM bypass
We also tested whether holding `wimg` in the split state (not restoring it immediately) breaks CPU↔GPU visibility, and whether sandbox reachability can target `MEMATTR_CACHED` UAT pages:

1. **Held-split cross-domain GPU→CPU visibility test (negative on UAT UNCACHED pages)**:
   We took 6 verified single-page Metal buffers whose UAT leaf mapping was live, held `wimg` at `COPYBACK` (`mode=1`), `WCOMB` (`wimg=6`), and `IO` (`wimg=7`) **without restoring during the test loop**, and ran 300 rounds per group of: GPU Blit `fillBuffer` with a varying byte value → `waitUntilCompleted` (`status == Completed`) → immediate CPU read of all 16 KB via `user_va`. Result across **18 groups / 5400 split rounds**: **`roundsWithMismatch = 0, mismatchedBytes = 0, GPU status errors = 0`** (and **`0`** mismatched bytes in post-restore verification). Machine summary: [evidence/wimg_three_way_uat_ground_truth.json](evidence/wimg_three_way_uat_ground_truth.json).
   **Why**: Metal shared-buffer UAT leaf PTEs are `memattr=2` (UNCACHED). UAT accesses bypass cacheable aliasing, and XNU's own `wimg` path maintains CPU caches — so on UAT UNCACHED pages, `wimg` divergence alone produces no cache-incoherence window.

2. **`sel 6` window `options=0x3` produces UAT `MEMATTR_CACHED` (`memattr=0`) leaves — even dual-attribute UAT aliases of the same page — but its pages lack a user VA**:
   Creating 8 `sel 6` queues and keeping them alive added 33 new UAT leaf PTEs: 16 of them in one UAT table with **`memattr = 0` (`MEMATTR_CACHED`, e.g. PTE `0xc00008efa3c443`)** and others with `memattr = 2` (`0x...c8b`). Several `target_pa` pages appeared **simultaneously in both a `memattr=0` CACHED UAT table and a `memattr=2` UNCACHED UAT table** — a live dual-UAT-memory-type alias. However, these window backing pages are kernel/pool pages not mapped at a `user_va` in our process.
   By contrast, corrected `sel 11` make-resident ABI (`io_call(conn, 11, {rid, 5}, nil, 0, 1)`, i.e. `outStructSize = 0`, `outScalarCount = 1`) succeeded 8/8 (`kr = 0`) and mapped our `sel 8` resource backing pages into UAT, but with `memattr = 2` UNCACHED.

3. **Non-window Set A / `memattr=0` map-options and `resType` sandbox walls**:
   - Fixed-GVA `sel 8` computes `mapOptions` into **low 8 bits only** (`≤ 0x83`), which only yields UAT options `0x108` or `0x308` (both `memattr = 2` UNCACHED). Exhaustive simulation of `mapWithAddress` yields zero Set A outputs.
   - `sel 8` with non-zero `resType` values `64`, `128` (even with non-zero page-aligned client addresses in `inb+56`/`inb+64` per `IOGPUNewResourceArgs` layout) and `130` (with valid `IOSurfaceGetID`) all returned **`0xe00002be`** on sandbox `clientType=1` connections. CPU-created bare `IOSurface` pages were not present in UAT leaf tables (`0` matches on 3 surfaces).
   - Auditing all 10 direct callers of `24A437` `pmap_batch_set_cache_attributes_internal` (`0xfffffff00a341f58`) shows the other callers (besides `mach_make_memory_entry` paths) are internal VM pageout/compressor/attribute routines — no extra userland API to change `wimg` on `sel 6` window pool pages.

**Bottom line**: We have confirmed **on live UAT-mapped physical pages** that changing `wimg` via `MAP_MEM_ONLY` on `24A437` updates CPU/`vm_page` state without updating UAT leaf PTEs — a genuine attribute-synchronization gap consistent with the 27.3 guard's design and SPTM's `func 0x15` behavior. However, **within the sandbox-reachable subset where we can invoke `MAP_MEM_ONLY`, the UAT mappings are `UNCACHED` and are not affected by cache-type incoherence**, and we did **not** demonstrate cross-owner memory corruption, arbitrary physical write, or SPTM bypass. Linkage to SL4TER's unpublished exploit remains **unproven** (strong candidate mechanism only).

**Credits and attribution (unchanged)**: External SPTM bypass demonstration credited to **SL4TER (`@S14T3R`)**; real-device endorsement/verification context credited to **Johnny (`@0xjohnny`) / Terminus**; the clarification that the exploited bug is not the b3 diff issue is credited to **opa334**. The independent `pmap_check_uat_wimg_change` guard diff, offsets, and public analysis in this repository are our own work. Our private internal working notes are not part of this public repository.
