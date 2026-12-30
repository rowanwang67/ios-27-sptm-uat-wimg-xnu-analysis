#!/usr/bin/env python3
"""
Standalone verifier for the pmap_check_uat_wimg_change guard analysis.

Usage:
    python3 verify_wimg_guard.py /path/to/com.apple.kernel

Uses only Python standard library for all checks.
Optional: if `capstone` is installed, prints disassembly of the guard region.
"""
import bisect
import hashlib
import struct
import sys

KNOWN_KERNELS = {
    "0c6ac22c2ee2cbd18f3003580d92e0edfe48ee19c09bcc901348d489f54d3b19": {
        "tag": "iOS 27.0 24A437 (T8110, iPhone14,7)",
        "func_va": 0xFFFFFFF00A341F58,
        "expected_guard": False,
    },
    "17f79ff3ec08d318dd7bbb108219926228666e79f40ffb142526e319a1fbf2a5": {
        "tag": "iOS 27.3 24C69 (T8110, iPhone14,7)",
        "func_va": 0xFFFFFFF00A3B58D4,
        "expected_guard": True,
    },
}

PANIC_SUBSTR = b"changing cache attributes of page that may be UAT-mapped"
FUNC_NAME = b"pmap_batch_set_cache_attributes_internal\x00"
HELPER_NAME = b"pmap_check_uat_wimg_change\x00"


def load_macho(data):
    magic, _, _, _, ncmds, _, _, _ = struct.unpack_from("<IIIIIIII", data, 0)
    if magic != 0xFEEDFACF:
        raise SystemExit(f"Not a 64-bit Mach-O (magic={magic:#x})")
    segs = []
    fso = None
    fss = 0
    off = 32
    for _ in range(ncmds):
        cmd, csz = struct.unpack_from("<II", data, off)
        if cmd == 0x19:  # LC_SEGMENT_64
            vm, vms, fo, fs = struct.unpack_from("<QQQQ", data, off + 24)
            segs.append((vm, vms, fo, fs))
        elif cmd == 0x26:  # LC_FUNCTION_STARTS
            fso, fss = struct.unpack_from("<II", data, off + 8)
        off += csz

    text_vm = segs[0][0]
    for vm, _, fo, _ in segs:
        # prefer __TEXT (first low VA segment containing Mach-O header)
        if fo == 0:
            text_vm = vm
            break
    fstarts = []
    if fso:
        pos = fso
        cur = text_vm
        end = fso + fss
        while pos < end:
            shift = 0
            delta = 0
            while True:
                b = data[pos]
                pos += 1
                delta |= (b & 0x7F) << shift
                if not (b & 0x80):
                    break
                shift += 7
            if delta == 0:
                break
            cur += delta
            fstarts.append(cur)
        fstarts = sorted(set(fstarts))

    def va2off(va):
        for vm, vms, fo, fs in segs:
            if vm <= va < vm + fs:
                return fo + (va - vm)
        return None

    return segs, fstarts, va2off


def find_func_by_cstr(data, va2off, fstarts, func_name_str_va):
    """Find function start(s) referencing func_name_str_va via adrp+add."""
    segs_exec = []
    # scan all segments that contain executable-looking instructions
    # simpler: scan whole file but compute PC using VA of offsets in __TEXT_EXEC range
    # caller passes text_exec range separately below
    return None


def main():
    if len(sys.argv) != 2:
        raise SystemExit("Usage: verify_wimg_guard.py <com.apple.kernel>")
    path = sys.argv[1]
    data = open(path, "rb").read()
    sha = hashlib.sha256(data).hexdigest()
    print(f"File: {path}")
    print(f"Size: {len(data)} bytes")
    print(f"SHA-256: {sha}")

    segs, fstarts, va2off = load_macho(data)

    # Identify executable text segments for PC decoding
    exec_ranges = []
    for vm, vms, fo, fs in segs:
        o = va2off(vm)
        # collect adrp instructions from segments with high VA density of code:
        # use all segments whose name is not needed: restrict to segments with fo>0 and
        # where adrp/add decode ratio is high? Simpler: scan all segs for adrp/add,
        # a valid adrp+add exact match to a __TEXT string VA is specific enough.
        exec_ranges.append((vm, fo, fs))

    panic_count = data.count(PANIC_SUBSTR)
    func_count = data.count(FUNC_NAME)
    helper_count = data.count(HELPER_NAME)
    print(f"String '{PANIC_SUBSTR.decode()[:50]}...' count: {panic_count}")
    print(f"String '{HELPER_NAME[:-1].decode()}' count: {helper_count}")
    print(f"String 'pmap_batch_set_cache_attributes_internal' count: {func_count}")

    # Find VA of __func__ string
    p = data.find(FUNC_NAME)
    func_str_va = None
    if p >= 0:
        for vm, vms, fo, fs in segs:
            if fo <= p < fo + fs:
                func_str_va = vm + (p - fo)
                break

    fset = set()
    if func_str_va is not None and fstarts:
        tpage = func_str_va & ~0xFFF
        poff = func_str_va & 0xFFF
        for vm, vms, fo, fs in segs:
            # Only scan segments that plausibly hold code: check first 64 bytes decode to adrp/bl
            # Specifically restrict to ranges that contain at least 50 adrp instructions.
            import array
            nwords = (fs // 4)
            if nwords < 256:
                continue
            words = array.array("I")
            words.frombytes(data[fo:fo + nwords * 4])
            adrp_cnt = sum(1 for w in words[:50000] if (w & 0x9F000000) == 0x90000000)
            if adrp_cnt < 100:
                continue
            for idx, w in enumerate(words):
                if (w & 0x9F000000) != 0x90000000:
                    continue
                pc = vm + idx * 4
                imm = (((w >> 5) & 0x7FFFF) << 2) | ((w >> 29) & 3)
                if imm & (1 << 20):
                    imm -= (1 << 21)
                pg = (pc & ~0xFFF) + (imm << 12)
                if pg != tpage:
                    continue
                rd = w & 31
                for j in range(idx + 1, min(idx + 12, nwords)):
                    y = words[j]
                    if (y & 0xFFC00000) == 0x91000000 and ((y >> 5) & 31) == rd:
                        off12 = ((y >> 10) & 0xFFF) << (12 if ((y >> 22) & 1) else 0)
                        if off12 == poff:
                            ref_va = vm + j * 4
                            fset.add(fstarts[bisect.bisect_right(fstarts, ref_va) - 1])
                        break
                    if (y & 0x9F000000) == 0x90000000 and (y & 31) == rd:
                        break

    print(f"Function(s) referencing __func__ 'pmap_batch_set_cache_attributes_internal': {[hex(x) for x in sorted(fset)]}")

    # Guard detection: within each candidate function, look for calls to sptm_paddr_is_last_mapping
    # wrapper (0xfffffff00aa82144 in 27.3 kext) by checking proximity to two BLs to the same
    # range and a tbz w8, #0 followed by panic block referencing the wimg panic string.
    # Most robust generic check: count of BL instructions to helper functions whose
    # surrounding code contains the wimg panic string adrp+add target.
    wimg_fmt_va = None
    q = data.find(PANIC_SUBSTR)
    if q >= 0:
        for vm, vms, fo, fs in segs:
            if fo <= q < fo + fs:
                wimg_fmt_va = vm + (q - fo)
                break
        # walk back to preceding NUL to get '%s: ...' start
        s_off = q
        while s_off > 0 and data[s_off - 1] != 0:
            s_off -= 1
        for vm, vms, fo, fs in segs:
            if fo <= s_off < fo + fs:
                wimg_fmt_va = vm + (s_off - fo)
                break

    guard_present = False
    for fv in sorted(fset):
        fi = bisect.bisect_right(fstarts, fv)
        fe = fstarts[fi] if fi < len(fstarts) else fv + 0x3000
        fo = va2off(fv)
        size = fe - fv
        blob = data[fo:fo + size]
        # Look for panic block referencing wimg_fmt_va and check branch into it from tbz w8,#0
        # Find panic block instruction address(es)
        panic_blk_addrs = set()
        for k in range(0, len(blob) - 8, 4):
            w1 = struct.unpack_from("<I", blob, k)[0]
            w2 = struct.unpack_from("<I", blob, k + 4)[0]
            if (w1 & 0x9F000000) == 0x90000000 and (w2 & 0xFFC00000) == 0x91000000 and (w1 & 31) == 0 and ((w2 >> 5) & 31) == 0:
                pc = fv + k
                imm = (((w1 >> 5) & 0x7FFFF) << 2) | ((w1 >> 29) & 3)
                if imm & (1 << 20):
                    imm -= (1 << 21)
                pg = (pc & ~0xFFF) + (imm << 12)
                add_off = (w2 >> 10) & 0xFFF
                if wimg_fmt_va is not None and pg + add_off == wimg_fmt_va:
                    # panic block starts a few instructions before adrp x0 (stp of func name etc.)
                    panic_blk_addrs.add(pc - 0x30)
                    panic_blk_addrs.add(pc - 0x2C)
        # scan for tbz w8, #0 (0x36800008 mask) branching to a panic block address
        for k in range(0, len(blob) - 4, 4):
            w = struct.unpack_from("<I", blob, k)[0]
            # tbz w8, #0: sf=0 b5=0 op=0 -> (w & 0xFFF8001F) == (0x36000000 | 8) = 0x36000008
            if (w & 0xFFF8001F) == 0x36000008:
                imm14 = (w >> 5) & 0x3FFF
                if imm14 & 0x2000:
                    imm14 -= 0x4000
                target = (fv + k) + (imm14 << 2)
                if target in panic_blk_addrs:
                    guard_present = True
                    print(f"  Guard branch found in func {fv:#x} at {(fv+k):#x} -> panic block {target:#x}")

    if fset:
        print(f"RESULT: guard_present = {guard_present}")
    else:
        print("RESULT: could not locate host function by __func__ string ref; use string counts above.")

    if sha in KNOWN_KERNELS:
        info = KNOWN_KERNELS[sha]
        print(f"Known binary match: {info['tag']}")
        print(f"Expected guard_present = {info['expected_guard']} -> {'MATCH' if guard_present == info['expected_guard'] else 'MISMATCH'}")

    # Optional capstone disasm around guard for known offsets or found guard branches
    try:
        from capstone import Cs, CS_ARCH_ARM64, CS_MODE_ARM
    except ImportError:
        return
    md = Cs(CS_ARCH_ARM64, CS_MODE_ARM)
    md.skipdata = True
    if guard_present and 0xFFFFFFF00A3B58D4 in fset:
        fv = 0xFFFFFFF00A3B58D4
        g_va = 0xFFFFFFF00A3B5E18
        o = va2off(g_va)
        print(f"\nDisassembly of guard ({g_va:#x}..):")
        for ins in md.disasm(data[o:o + 0x54], g_va):
            print(f"  {ins.address:#x}: {ins.mnemonic} {ins.op_str}")


if __name__ == "__main__":
    main()
