# iOS 27.3 XNU Guard `pmap_check_uat_wimg_change` — Independent Binary-Diff Reverse Engineering of a Candidate UAT / SPTM State-Confusion Fix

[中文版本 README](README_zh.md) · [Verification Script](scripts/verify_wimg_guard.py) · [Evidence JSON](evidence/wimg_uat_evidence.json) · **[Real-Device Test Results (`24A437`)](REAL_DEVICE_RESULTS.md)**

> **TL;DR**
> iOS **27.3** (kernel built **2026-11-14**, `xnu-13432.62.1~10`) adds a **hard `_panic` tripwire** inside `pmap_batch_set_cache_attributes_internal` that forbids changing the `wimg` cache attributes of a physical page that still has **active SPTM-tracked mappings** (i.e., may still be mapped in GPU **UAT** page tables).
>
> This guard is **completely absent** from `27.0` (`24A437`), `27.2` (`24B119`), and `27.2.1` (`24B156`) — verified directly on `iPhone14,7` (A15 / T8110) kernelcaches pulled over HTTP Range from official Apple IPSWs.
>
> In unpatched kernels, changing a page's `wimg` while UAT still maps it **silently updates `vm_page` `wimg` bits, CPU PTE cache attributes, and pushes an SPTM batch cache-attribute update via GENTER function `0x15` (`21`)** — with zero UAT-unmap or SPTM-mapping-refcount precondition.
>
> **Update 2 (kernel-verified UAT-leaf ground truth on `24A437`, 2026-12-31)**: Using XNU's SPTM region-table `PA→kva` translation we directly read live UAT (`type=24`) page tables and verified that Metal buffer pages have UAT `UNCACHED` (`memattr=2`) leaf PTEs. Changing `wimg` via `MAP_MEM_ONLY` on these pages changed `vm_page.wimg` (`0→7` `IO` / `0→6` `WCOMB`) **without changing the UAT leaf PTE or FTE refcnts** (SPTM `func 0x15` only updates PAPT cache attributes, never UAT PTEs). Because these UAT mappings are `UNCACHED`, holding `wimg` split still showed `0` mismatches in 5,400 GPU→CPU coherence rounds. **Still NO SPTM bypass demonstrated**; linkage to SL4TER remains unproven. See [Section 6 of REAL_DEVICE_RESULTS.md](REAL_DEVICE_RESULTS.md) and [new evidence JSON](evidence/wimg_three_way_uat_ground_truth.json).
>
> **Update (real-device tested on `iPhone14,7` `27.0 24A437`)**: Pure userland (`uid = 501`, no kernel R/W) `mach_make_memory_entry` `MAP_MEM_ONLY` calls on a GPU-touched Metal buffer returned **`KERN_SUCCESS` (`0`)** with no panic (whereas 27.3 would panic). However, immediate CPU↔GPU Blit coherency canaries showed **`0/16384` mismatches** for both `WCOMB` and `MAP_MEM_IO`. Full raw results: [REAL_DEVICE_RESULTS.md](REAL_DEVICE_RESULTS.md). **No SPTM bypass is claimed.**

---

## 0. Honest Scope, Non-Claims, and Credits (Please Read First)

**What this repository is:**
- An **independent, purely offline static reverse-engineering report**: XNU binary diff (`27.0` / `27.2` / `27.2.1` → `27.3`), exact instruction-level root-cause analysis, public userland API reachability, and a reproducible verifier script.
- Published so the community can immediately verify and cross-check the finding against their own kernels (and against SL4TER's / Dopamine's eventual source release).

**What this repository is NOT:**
- **We did NOT bypass SPTM, and we do not claim to have achieved SPTM bypass.** The initial binary diff analysis was offline; we have since run userland reachability and canary tests on a real `24A437` device (documented honestly in [REAL_DEVICE_RESULTS.md](REAL_DEVICE_RESULTS.md)), which confirmed userland `kr = 0` reachability but **no** SPTM bypass.
- **Not confirmed to be the exact bug used by SL4TER.** It is a **strong, high-confidence candidate** based on patch location, patch semantics, and release-version fit. Final confirmation requires SL4TER's or Dopamine's published exploit source.
- **Not a working exploit PoC.** Only untested pseudocode and the public API call path are provided. We deliberately do **not** ship untested code disguised as a working SPTM bypass.

**Credits & Attribution (strictly respected):**
- **SPTM bypass discovery & public demo**: **SL4TER (`@S14T3R`)** — <https://x.com/S14T3R/status/2138201305084842131> (2026-12-30 09:11 UTC, demo on iPhone 16 Pro `27.0.1`, mentioned DeepSeek assistance).
- **Independent real-device confirmation**: **Johnny (`@0xjohnny`)** (Terminus / The Revealer Project) — <https://x.com/0xjohnny/status/2138205503486562569> (confirmed `"this is a real SPTM bypass"` with Terminus on iPhone 16 Pro Max `27.0.1`; tested **A16 & A18**).
- **Clarification that this is a different bug from the 27.2b3 diff**: **opa334 (`@opa334dev`)** (Dopamine author) — <https://x.com/opa334dev/status/2138228956197536178>: `"It's not 'the bug', it is 'a bug'. I'm pretty sure the one we saw based on the diff was a different bug."`
- All offsets, diffs, mechanism analysis, and mapping to XNU `pmap.c` in this repository are our own independent work.

---

## 1. Exact Binary Provenance and Presence Matrix

All kernelcaches below are `kernelcache.release.iphone14b` from official `updates.cdn-apple.com` IPSWs (`iPhone14,7`, A15 T8110).

| Release | Build | Kernel `Darwin` build string | SHA-256 of decompressed `kernelcache` | `wimg` panic string count | Guard present? |
|---|---|---|---|---|---|
| **27.0** | **`24A437`** | `27.0.0: Thu Aug 13 21:40:46 PDT 2026; xnu-13432.2.10~2` | `0225a7b55c48fcb904e20a671b51b4fb343c1176f153797132474857198660db` | **0** | **NO** |
| **27.2** | `24B119` | (`xnu-13432.42.x`) | `c81fb9d291cb4e0d8cca512724079da21bc3d6460d37d6f3a4831116af8b410a` | **0** | **NO** |
| **27.2.1** | `24B156` | `27.2.0: Tue Oct 13 21:26:30 PDT 2026; xnu-13432.42.3~28` | `3bdfeb700abb35393b185234acc5ee95b153be8c5cbc2f55fcc01dd7f83a9b6b` | **0** | **NO** |
| **27.3** | `24C69` | `27.3.0: Sat Nov 14 17:35:48 PST 2026; xnu-13432.62.1~10` | (see `evidence/wimg_uat_evidence.json`) | **1** | **YES (hard panic)** |

- Extracted `com.apple.kernel` SHA-256 (`24A437`): `0c6ac22c2ee2cbd18f3003580d92e0edfe48ee19c09bcc901348d489f54d3b19` (`12,109,496` bytes)
- Extracted `com.apple.kernel` SHA-256 (`27.3` `24C69`): `17f79ff3ec08d318dd7bbb108219926228666e79f40ffb142526e319a1fbf2a5` (`12,191,560` bytes)

**String-presence details:**
- Panic format string (`27.3` VA `0xfffffff007055462`):
  `"%s: changing cache attributes of page that may be UAT-mapped, pn=%#x, wimg_bits_prev=%#x, wimg_bits_new=%#x, update_pp_attr=%d @%s:%d"`
- `__func__` name string `pmap_check_uat_wimg_change` (`27.3` VA `0xfffffff00ad42730`): also `0` in 27.0 / 27.2 / 27.2.1, `1` in 27.3. (The check was inlined into `pmap_batch_set_cache_attributes_internal`, so the inlined `__func__` literal is emitted in rodata while the panic's `%s` argument uses the outer function's `__func__` name `pmap_batch_set_cache_attributes_internal`.)
- Across all **1,219 newly added strings** in `27.2.1 → 27.3` kernelcache diff, filtering for `pmap` / `uat` / `wimg` / `sptm` / `cache_attr` yields **only this guard** (plus unrelated `pmap_fast_faults` counter-name strings).

---

## 2. Host Function and Instruction-Level Root Cause

| Item | iOS 27.0 `24A437` (T8110) | iOS 27.3 `24C69` (T8110) |
|---|---|---|
| `pmap_batch_set_cache_attributes_internal` | **`0xfffffff00a341f58`** (size `0x1990`) | **`0xfffffff00a3b58d4`** (size `0x1a6c`, +55 instructions) |
| Loop page header load | `ldrh w8, [x20, #0x38]` (`0xfffffff00a34243c`) | `ldrh w8, [x20, #0x38]` (`0xfffffff00a3b5db8`) |
| `wimg_bits` mask | `ands w9, w8, #0x3f` | `ands w9, w8, #0x3f` |
| New guard block | **ABSENT** | **`0xfffffff00a3b5e18..0xfffffff00a3b5e6c`** |
| `wimg` CAS update site | `0xfffffff00a342498..0x424c0` (immediately after mask check) | `0xfffffff00a3b5e6c..0x5e9c` (after guard) |
| New panic block | **ABSENT** | `0xfffffff00a3b7148..0xfffffff00a3b7184` (line `0x3257` = **12887**, file `pmap.c`) |

### 2.1 Unpatched 27.0 behavior (`24A437`)
In 27.0, once `update_pp_attr != 0` and `new_wimg != cur_wimg`:
- It directly CAS-loops `cash w9, w10, [page+0x38]` to overwrite the low-6-bit `wimg` field in `vm_page`.
- It updates the corresponding CPU PTE cache attributes and collects SPTM cache-attribute ops (`pmap_sptm_update_cache_attr_ops_collect` appears in `__func__` strings of this function).
- It then dispatches the collected batch to SPTM via wrapper **`0xfffffff00aa82f88`** (in `27.3` kext VA layout; see §2.3), passing a batch descriptor (`x0 = [ops_struct + 0xe18]`, `w1` = batch count).
- **No call to `sptm_paddr_is_inflight` or `sptm_paddr_is_last_mapping` exists anywhere in this function in 27.0** (the strings `sptm_paddr_is_inflight`, `sptm_frame_is_last_mapping`, `sptm.h` do not even appear in the function's string references in 27.0).

### 2.2 Patched 27.3 guard logic (`0xfffffff00a3b5e1c..0x5e68`)
Exact disassembly (capstone, `27.3` `com.apple.kernel`):
```asm
0xfffffff00a3b5e18: ldr  x19, [sp, #0x78]
0xfffffff00a3b5e1c: tbz  w8, #0xf, #0xfffffff00a3b5e6c        ; skip if [page+0x38] bit15 (0x8000) clear
0xfffffff00a3b5e20: adrp x8, #0xfffffff007c01000
0xfffffff00a3b5e24: ldrb w8, [x8, #0xe18]                     ; global byte 0xfffffff007c01e18
0xfffffff00a3b5e28: tbz  w8, #0, #0xfffffff00a3b5e6c        ; skip if global SPTM/UAT flag bit0 clear
0xfffffff00a3b5e2c: sturb wzr, [x29, #-0x90]
0xfffffff00a3b5e30: sub  x1, x29, #0x90
0xfffffff00a3b5e34: mov  x0, x23                            ; x23 = paddr
0xfffffff00a3b5e38: bl   #0xfffffff00aa823ac                ; sptm_paddr_is_inflight(paddr, &inflight)
0xfffffff00a3b5e3c: cbnz w0, #0xfffffff00a3b7274            ; error -> panic "sptm_check_inflight returned failure..."
0xfffffff00a3b5e40: ldurb w8, [x29, #-0x90]
0xfffffff00a3b5e44: tbnz w8, #0, #0xfffffff00a3b663c        ; if inflight != 0 -> 0x663c: wait loop then rejoin
0xfffffff00a3b5e48: dmb  ishld
0xfffffff00a3b5e4c: sturb wzr, [x29, #-0x90]
0xfffffff00a3b5e50: sub  x2, x29, #0x90
0xfffffff00a3b5e54: mov  x0, x23
0xfffffff00a3b5e58: mov  w1, #0                             ; selector = 0
0xfffffff00a3b5e5c: bl   #0xfffffff00aa82144                ; sptm_paddr_is_last_mapping(paddr, 0, &last_mapping)
0xfffffff00a3b5e60: cbnz w0, #0xfffffff00a3b729c            ; error -> panic "sptm_paddr_is_last_mapping returned failure..."
0xfffffff00a3b5e64: ldurb w8, [x29, #-0x90]
0xfffffff00a3b5e68: tbz  w8, #0, #0xfffffff00a3b7148        ; if last_mapping bit0 == 0 -> HARD PANIC
```

Where:
- `0xfffffff00a3bcf58` (called at `0x663c` for inflight pages) is a **spin/wait loop on inflight completion**: it repeatedly calls `sptm_paddr_is_inflight(paddr, &inflight)` and blocks via `0xa260280` until inflight clears, then branches back to `0x5e48` (`dmb ishld`) to run `sptm_paddr_is_last_mapping`.
- `sptm_paddr_is_last_mapping` (`0xfffffff00aa82144`) is a **pure XNU-side software lookup over the SPTM frame shadow table** (`__DATA_CONST` structures around `0xfffffff007c7b...`, with PAC-signed data pointers `movk #0xc8a2, lsl #48`), not a GENTER call. For `w1` (`selector`) = `0`, it returns `out = (refcount == 0)` (testing the frame's SPTM mapping count fields `ldrh [x8,#4]` or `ldr [x8,#8] | [x8,#0xc]` depending on frame category).
- Therefore **`last_mapping & 1 == 0` means the SPTM frame still has non-zero mapping/reference counts** — consistent with the panic text *"page that may be UAT-mapped"*.

Reconstructed C pseudocode of the added 27.3 guard:
```c
if ((page->flags_38 & 0x8000) && (sptm_global_flag & 1)) {
    bool inflight = false;
    if (sptm_paddr_is_inflight(paddr, &inflight) != 0)
        panic("%s: sptm_check_inflight returned failure for paddr 0x%llx @%s:%d", ...);
    if (inflight) {
        wait_for_sptm_paddr_not_inflight(paddr);  // loops checking sptm_paddr_is_inflight
    }
    __asm__ volatile("dmb ishld");
    bool last_mapping = false;
    if (sptm_paddr_is_last_mapping(paddr, 0, &last_mapping) != 0)
        panic("%s: sptm_paddr_is_last_mapping returned failure for paddr 0x%llx @%s:%d", ...);
    if (!(last_mapping & 1)) {
        _panic("%s: changing cache attributes of page that may be UAT-mapped, "
               "pn=%#x, wimg_bits_prev=%#x, wimg_bits_new=%#x, update_pp_attr=%d @%s:%d",
               "pmap_batch_set_cache_attributes_internal",
               pn, wimg_prev, wimg_new, update_pp_attr, "pmap.c", 12887);
    }
}
```
(`0xfffffff00aa8bed0` is a noreturn `_panic` wrapper calling panic core `0xfffffff00a2434d0`.)

### 2.3 SPTM batch dispatch wrapper (`GENTER` function `0x15`)
`pmap_batch_set_cache_attributes_internal` flushes the collected `sptm_ops` cache-attribute batch through wrapper `0xfffffff00aa82f88`:
```asm
0xfffffff00aa82f88: pacibsp
0xfffffff00aa82f8c: stp   x29, x30, [sp, #-0x10]!
0xfffffff00aa82f90: mov   x29, sp
0xfffffff00aa82f94: bl    #0xfffffff00a2039e4
0xfffffff00aa82f98: mov   x16, #0x15                 ; SPTM function ID 0x15 (21)
0xfffffff00aa82f9c: adrp  x8, #0xfffffff007c7b000
0xfffffff00aa82fa0: ldrb  w8, [x8, #0xe68]
0xfffffff00aa82fa4: cbnz  w8, #0xfffffff00aa82fb0
0xfffffff00aa82fa8: .byte 0x20, 0x14, 0x20, 0x00     ; GENTER custom instruction (word 0x00201420)
0xfffffff00aa82fac: b     #0xfffffff00aa82fb4
0xfffffff00aa82fb0: .byte 0x00, 0x00, 0xe0, 0xd4     ; hvc #0 (word 0xd4e00000)
```
In unpatched kernels, the `wimg` change is therefore **not** merely a local CPU `vm_page` bookkeeping edit: it mutates CPU PTE memory attributes and pushes a **batch cache-attribute update down to SPTM (function `0x15`) for frames that are still actively mapped in UAT**, without unmapping or TLB-invalidating the UAT side first.

---

## 3. Public Userland Reachability (`mach_make_memory_entry` `MAP_MEM_ONLY`)

This cache-attribute path is **not locked behind kernel r/w just to invoke it**. It is reachable from the documented userland Mach routine `mach_make_memory_entry`.

### 3.1 SDK macros (public headers)
From `usr/include/mach/memory_object_types.h` (verified on macOS 27.2 SDK, same UAPI):
```c
#define MAP_MEM_NOOP                      0
#define MAP_MEM_COPYBACK                  1
#define MAP_MEM_IO                        2
#define MAP_MEM_WTHRU                     3
#define MAP_MEM_WCOMB                     4   /* Write combining mode */
#define MAP_MEM_INNERWBACK                5
#define MAP_MEM_POSTED                    6
#define MAP_MEM_RT                        7
#define MAP_MEM_POSTED_REORDERED          8
#define MAP_MEM_POSTED_COMBINED_REORDERED 9

#define GET_MAP_MEM(flags)      ((((unsigned int)(flags)) >> 24) & 0xFF)
#define SET_MAP_MEM(caching, flags) \
    ((flags) = ((((unsigned int)(caching)) << 24) & 0xFF000000) | ((flags) & 0xFFFFFF))

#define MAP_MEM_ONLY            0x010000 /* change processor caching */
...
#define MAP_MEM_FLAGS_USER ( MAP_MEM_PURGABLE_KERNEL_ONLY | MAP_MEM_GRAB_SECLUDED | \
    MAP_MEM_ONLY | MAP_MEM_NAMED_CREATE | MAP_MEM_PURGABLE | MAP_MEM_NAMED_REUSE | ... )
```
And `mach/vm_map.defs` / `mach/mach_vm.defs`:
```
routine mach_make_memory_entry(
    target_task   : vm_map_t;
    inout size    : memory_object_size_t;
    offset        : memory_object_offset_t;
    permission    : vm_prot_t;          /* carries SET_MAP_MEM(...) and MAP_MEM_* flags */
    out object_handle : mem_entry_name_port_move_send_t;
    parent_handle : mem_entry_name_port_t);
```

### 3.2 Machine-code verification of the `MAP_MEM_ONLY` path

**In `24A437` (27.0, T8110) — verified end-to-end `MAP_MEM_ONLY` chain directly on the 24A437 binary:**
1. `mach_make_memory_entry` internal body: **`0xfffffff00a2c3e48`**.
2. `0xfffffff00a2c3ea4: tbnz w3, #0x10, #0xfffffff00a2c4030` — `MAP_MEM_ONLY` (`0x10000`) branch target **`0xfffffff00a2c4030`**.
3. Preconditions in `24A437` machine code:
   - `0xfffffff00a2c409c: ldr w8, [x19, #0x30]` and `0x2c40a0: tbnz w8, #0xc, #0xfffffff00a2c40d0`: `parent_handle`'s named entry `ne_flags` (`[ne+0x30]`) **bit 12 (`0x1000`) must be set**, else `KERN_INVALID_ARGUMENT` (`4`).
   - `0xfffffff00a2c40d0: lsr w22, w3, #0x18` (`w22 = GET_MAP_MEM(permission)`); `0x2c40d4..0x2c40e4`: passes if `w22 == (ne_flags & 0xff)` (parent's stored cache mode byte) **OR `ne_flags` bit 9 (`0x200`) is set**; otherwise returns `0x11` (17).
   - `0xfffffff00a2c4104: mov x0, x19; bl #0xfffffff00a2aa7dc`: named-entry → backing `vm_object` accessor (resolves the memory object stored at `[ne+0x10]` to its underlying `vm_object` — **the same `vm_object` backing the named entry**, not a private page copy).
4. `wimg` computation & non-mutation branches (`0xfffffff00a2c42c8..0x2c4314`):
   - Lookup table VA **`0xfffffff007011618`** = `{128, 7, 11, 6, 18, 39, 22, 46, 38}`, indexed by **`(w22 - 1)`** (`sub w8, w22, #1` at `0x2c42cc`; bounds `<= 8` → `w22` in `1..9`).
   - `0x2c42f0: cbz w22` (`MAP_MEM_NOOP`) **skips** the setter; `0x2c42f8: ldrb w8, [x0, #0xa6]` loads current object wimg (note offset is **`+0xa6` in `24A437`**, vs `+0xae` in `27.3` due to struct layout shift); `0x2c4300: b.eq #0x2c432c` **skips** the setter if `new_wimg == current_wimg`.
   - Otherwise locks `vm_object` and calls the `vm_object` wimg setter **`0xfffffff00a2d2fdc`** at **`0xfffffff00a2c4314`** (`mov x0, x21` = `vm_object`, `mov x1, x20` = `new_wimg`). A second call site to the same setter exists at **`0xfffffff00a2c4b08`** in another branch of `mach_make_memory_entry` (the corresponding `27.3` block at `0x3369f0` is gated on effective write permission `tbnz w24, #1` and `MAP_MEM_VM_SHARE` clear).
5. Setter → SPTM path: `0xfffffff00a2d2fdc` calls `pmap_batch_set_cache_attributes_internal` (**`0xfffffff00a341f58`**) at **`0xfffffff00a2d3088`** (`update_pp_attr = 1`).
6. Where `ne_flags` bits come from when creating a named entry in `24A437`: at `0xfffffff00a2c4ae4..0x2c4af8`, `ne_flags` bits 8..10 = `w23` (`permission & 7` = low `VM_PROT_*` bits — so passing `VM_PROT_READ | VM_PROT_WRITE` (`3`) sets bit 9 `0x200`!), and `ne_flags` low byte = `w22` (`permission >> 24` initial `MAP_MEM_*` mode, `orr w9, w9, w22`). Without `MAP_MEM_VM_SHARE` (`0x400000`, bit 22 clear), creation sets `ne_flags` `0x1000` (`orr #0x1000`).

**In `27.3` (same logic, plus the new panic guard) — instruction-level branch details:**
- Entry `0xfffffff00a335cec`:
  - `0xfffffff00a335d10: tst w3, #0x1f00` rejects reserved flag bits.
  - `0xfffffff00a335d48: tbnz w3, #0x10, #0xfffffff00a335ed4` — **`w3` bit 16 = `MAP_MEM_ONLY`** jumps directly into the processor-caching-change branch.
  - `MAP_MEM_ONLY` branch requirements observed in code:
    - non-zero size, non-overflowing page-aligned range (`0x335ed4..0x335f2c`), no `0x900000` (`MAP_MEM_USE_DATA_ADDR | MAP_MEM_4K_DATA_ADDR`) conflict flags.
    - `parent_handle` resolved to a valid named entry `x19` (kobject type check `0x24`, `ne_flags` active check at `[x19+0x31]` bit 6 clear).
    - `ne_flags` (`[x19+0x30]`) **bit 12 (`0x1000`) must be set** (`tbnz w8, #0xc, 0x335f74` at `0x335f40`; `0x1000` is set during named-entry creation when `MAP_MEM_VM_SHARE` (`0x400000`) is **not** used).
    - `GET_MAP_MEM(permission)` (`lsr w22, w3, #0x18` at `0x335f74`) checked against `ne` permissions/byte flags (`ne_flags` bit 9 = `0x200` allows the change path).
    - At `0x336150..0x336174`, index is `(w22 - 1)` for `w22` (`MAP_MEM_*` value `1..9`) in the 9-byte table `0xfffffff007011788 = {128, 7, 11, 6, 18, 39, 22, 46, 38}` (`w22=0` uses default `0x80` and skips the setter). Exact `MAP_MEM_*` → internal `wimg` byte mapping (independently confirmed by both the table loop and the `0x33676c` jump-table switch): `MAP_MEM_NOOP (0)` → no change; `MAP_MEM_COPYBACK (1)` → `0x80` (128); `MAP_MEM_IO (2)` → `7`; `MAP_MEM_WTHRU (3)` → `11`; `MAP_MEM_WCOMB (4)` → `6`; `MAP_MEM_INNERWBACK (5)` → `18`; `MAP_MEM_POSTED (6)` → `39`; `MAP_MEM_RT (7)` → `22`; `MAP_MEM_POSTED_REORDERED (8)` → `46`; `MAP_MEM_POSTED_COMBINED_REORDERED (9)` → `38`. If `new_wimg != [object+0xae]`, locks the object and calls `0xa3452e0(object, new_wimg)` at **`0xfffffff00a336410`**, which invokes `pmap_batch_set_cache_attributes_internal` with `update_pp_attr=1`.

**Secondary indirect path (IOKit / pmap wrapper, `27.3` VA `0xfffffff00a9412ec`):**
- Takes `x0 = pmap` (compared against global `[0xfffffff007c787a0]`), `x1 = addr`, `x2 = size`, `w3 = options`; returns IOKit-domain status `0xe00002c7` on precondition failure.
- Extracts `w3` low 4 bits (`(opts - 1)` index into 7-word table `0xfffffff007011a00 = {7, 11, 2, 6, 18, 39, 22}`) in callee `0xfffffff00a3832a4` (`0xfffffff00a3832f0`) and calls `pmap_batch_set_cache_attributes_internal` at `0xfffffff00a383350`. (Dispatched indirectly via signed function pointers / vtable, which is why direct BL search finds 0 callers.)

---

## 4. Why This Is a Strong Candidate for SL4TER's "Different Bug" (and What Remains Unproven)

### Arguments for a strong match
1. **Matches opa334's statement about a non-diff bug.** The fix is **purely in XNU `pmap.c`**, not in the SPTM firmware binary. Independent checks show SPTM `27.2 (24B119)` == `27.2.1 (24B156)` (identical SHA-256 `a29fbc4f...`), and SPTM `27.3` adds only a boot-only `REMAP_REGION_RNX` endpoint (panics if called after bootstrap). It is also completely separate from the `27.2b3` H-Dekker GMMU-TLBI verify cluster.
2. **Explains SL4TER's version ceiling uncertainty.** SL4TER tested only **iOS 27.0.1** and wrote *"Believe it will be 27.2 but unsure atm"* and *"Possibly lower so just stay below 27.2"*. This guard **does not exist in 27.2 or 27.2.1** and first ships in **27.3**. If this is his bug, `27.2`/`27.2.1` were never patched, and his `<27.2` advice was simply a conservative guess from having only tested 27.0.1.
3. **Mechanism plausibility for SPTM page-table attacks.** Memory-type / cache-attribute aliasing (CPU mapping cacheable while GPU UAT mapping/TLB holds incompatible memory attributes, plus SPTM frame cache-attr update) is a well-known stepping stone to GPU DMA coherency violations and writing to live page-table pages — consistent with the publicly observed chain shape (`Terminus` kernel R/W + SPTM bypass).
4. **A15 T8110 applicability of the vulnerable code.** `iPhone14,7` `24A437` (A15) provably lacks the guard and has SPTM UAT. (Whether SL4TER's full exploit supports A15 is a separate question — Johnny explicitly listed only **A16 & A18** as tested.)

### Honest open items (do NOT overclaim)
1. **Unconfirmed linkage**: SL4TER's code is unpublished. This repository does not claim with certainty that his exploit calls `mach_make_memory_entry` `MAP_MEM_ONLY` (or the `0xa9412ec` wrapper).
2. **Object-handle reachability for UAT-mapped pages — offline logic largely closed, MIG/runtime acceptance still untested**:
   - Offline we now know `ne_flags` bit9 (`0x200`) is simply **`VM_PROT_WRITE` (`2`) in `ne_flags` bits 8..10** (set from `permission & 7` at named-entry creation), `ne_flags` low byte is the stored initial `MAP_MEM_*` mode, and `ne_flags` bit12 (`0x1000`) is set on non-`MAP_MEM_VM_SHARE` named entries. The named-entry→`vm_object` helper (`0xfffffff00a2aa7dc` in `24A437`) unwraps `[ne+0x10]`'s backing `vm_object` — **the same `vm_object` backing the mapping, not a private copy**.
   - Therefore the *intended* userland two-step flow is: (Step 1) `mach_make_memory_entry(mach_task_self(), &size, mapped_addr_of_buffer, (VM_PROT_READ|VM_PROT_WRITE) | SET_MAP_MEM(initial_mode, 0), &parent_port, MACH_PORT_NULL)` (no `MAP_MEM_ONLY` in step 1!) to create a `parent_handle` named entry over an already-mapped buffer address (e.g. a `MTLBuffer.contents` pointer or mapped `IOSurface` region that is simultaneously UAT-mapped by GPU); (Step 2) `mach_make_memory_entry(..., (VM_PROT_READ|VM_PROT_WRITE) | MAP_MEM_ONLY | SET_MAP_MEM(target_mode, 0), &out_port, parent_port)` with a different `target_mode`.
   - What is still unverified without running code: (a) whether MIG/type checks in Step 1 accept `IOSurface` / Metal `MTLBuffer` backing memory objects (zone/kobject type `0x13` checked in the named-entry helper) and return a usable named-entry port with those exact `ne_flags` on real hardware; (b) whether SPTM's function `0x15` batch handler itself rejects or ignores cache-attribute changes for frames currently mapped in UAT, or applies them in a way that leaves a stale/coherency-broken UAT translation.
3. **Primitive → page-table write chain**: Turning the memory-type/attribute desync into a controlled overwrite of an SPTM-protected live PTE requires precise cache/TLB/DMA sequencing that has not been developed or tested here.

---

## 5. Critical Safety Warning

- **On iOS 27.3+, triggering this transition causes a hard kernel panic (denial of service).** Apple chose a panic tripwire, not a graceful fallback. It is a *mitigation of an exploit primitive*, not a feature to call on 27.3.
- **On iOS 27.0 – 27.2.1**, invoking the `wimg` change itself will not hit the 27.3 panic string, **but driving memory-type aliasing against live UAT mappings can still trigger SPTM violation panics, GPU/DART faults, or kernel panics (unexpected device reboot)**.
- **Never pass `parent_handle = MACH_PORT_NULL` (`0`) together with `MAP_MEM_ONLY` (`0x10000`).** In both `24A437` (`0xfffffff00a2c409c`) and `27.3` (`0xfffffff00a3...`), `MAP_MEM_ONLY` dereferences `[parent_named_entry + 0x30]` (`ldr w8, [x19, #0x30]`) **without a preceding NULL check on `x19`** (when `parent_handle` is `MACH_PORT_NULL`, `x19` is `0`). Passing `MAP_MEM_ONLY | (MACH_PORT_NULL)` therefore risks an **immediate kernel data-abort / NULL-pointer panic at address `0x30`** — an independent self-inflicted panic, not the target primitive.
- Do not run untested cache-aliasing experiments on a device you cannot afford to reboot or lose data on.

---

## 6. Reproduce / Verify Yourself

1. Obtain `com.apple.kernel` from an official `iPhone14,7` IPSW (or run directly on `kernelcache.dec`):
   ```bash
   ipsw kernel extract kernelcache.release.iphone14b com.apple.kernel -o ./out
   python3 scripts/verify_wimg_guard.py ./out/com.apple.kernel
   ```
   The script works on any `com.apple.kernel` Mach-O (uses only Python stdlib; uses `capstone` optionally if installed to print annotated disassembly). It checks string counts and locates `pmap_batch_set_cache_attributes_internal` via `LC_FUNCTION_STARTS` + `__func__` string `adrp/add` references, then checks whether the `sptm_paddr_is_last_mapping` guard calls are present.

Expected results:
- On `27.0 (24A437)` (`SHA-256 0c6ac22c...`): `guard_present = False`, `wimg panic string count = 0`, function VA `0xfffffff00a341f58`.
- On `27.3 (24C69)` (`SHA-256 17f79ff3...`): `guard_present = True`, `wimg panic string count = 1`, function VA `0xfffffff00a3b58d4`.
