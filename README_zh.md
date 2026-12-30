# iOS 27.3 新增 `pmap_check_uat_wimg_change` 硬守卫：纯离线二进制差分逆向报告

[English README](README.md) · [独立校验脚本](scripts/verify_wimg_guard.py) · [证据 JSON](evidence/wimg_uat_evidence.json) · **[真机实测结果（24A437）](REAL_DEVICE_RESULTS.md)**

> **核心结论（纯离线机器码证据）**
> iOS **27.3**（内核编译时间 **2026-11-14**，`xnu-13432.62.1~10`）在 `pmap.c` 的 **`pmap_batch_set_cache_attributes_internal`** 里**首次**内联加入了一个守卫：如果目标物理页在 SPTM 帧表里**仍有映射引用（`sptm_paddr_is_last_mapping` 判定引用计数非零，可能仍被 GPU UAT 页表映射）**，直接触发**不可返回的 `_panic`**。
>
> 该守卫在 **`27.0` `24A437`、`27.2` `24B119`、`27.2.1` `24B156` 中完全不存在**（已直接从苹果官方 IPSW 的 `iPhone14,7` `kernelcache.release.iphone14b` 核验）。

> **最新真机内核级验证更新（2026-12-31，`24A437`，见 [REAL_DEVICE_RESULTS.md](REAL_DEVICE_RESULTS.md) 第 6 节与 [新增证据 JSON](evidence/wimg_three_way_uat_ground_truth.json)）**：用 XNU 自带的 SPTM 区域表 `PA→kva` 转换直读活跃 UAT（`type=24`）页表，证实 Metal buffer 页确实映射在 UAT 叶子表且 UAT `memattr=2`（非缓存）。用 `MAP_MEM_ONLY` 把这些页的 CPU `wimg` 改成 `IO`（7）/`WCOMB`（6）并持续 100ms，**UAT 叶子 PTE 原值与 FTE 映射引用计数均保持不变**（SPTM `func 0x15` 机器码证实它只按 flags 更新 PAPT 缓存属性，从不改 UAT PTE 或刷 GMMU TLB）。但因这些 UAT 映射本身是非缓存（UNCACHED），在 `wimg` 持续保持分裂态的 5,400 轮 GPU Blit→CPU 一致性测试中仍为 **0 错配**；唯一产 UAT `MEMATTR_CACHED` 的沙盒入口（`sel 6` 窗口）其物理页无用户态映射地址。**因此这验证了“三方属性不同步”机理，但仍未绕过 SPTM，与 SL4TER 洞的关联仍为强候选未证实。**

## 0. 诚实声明与归属（必读）

- **我们没有绕过 SPTM，也绝不冒称首个 SPTM 绕过。** 初始版本差异与守卫分析来自纯本地离线反汇编；后续在真机做了用户态可达性与内核只读交叉验证（见 `REAL_DEVICE_RESULTS.md`），确认了用户态 `MAP_MEM_ONLY` 可达与三方属性不同步，但**未实现 SPTM 绕过**。
- **这是 SL4TER 那个“非 b3 diff”洞的强候选修复点，尚未 100% 钉死**：因为 SL4TER 与 Dopamine 官方尚未公开源码。是否就是同一个洞，等官方发码后可立刻交叉裁决。
- **不含可运行的 SPTM 绕过 PoC**，只提供精确地址、机器码、调用链与反编译伪码。
- **外部成果归属**：SPTM 绕过由 **SL4TER（`@S14T3R`）** 公开演示（iPhone 16 Pro / iOS 27.0.1）；**Johnny（`@0xjohnny`，Terminus / Revealer 团队）** 配合 Terminus 真机背书（已测 A16/A18）；**opa334（Dopamine 作者）** 澄清“不是 b3 diff 那个洞，是另一个不同的 bug”。本仓库的 XNU 差分、地址定位与机制分析均为我们独立离线完成。

## 1. 版本存在性矩阵（iPhone14,7 / A15 T8110）

| 版本 | Build | `wimg` panic 字符串计数 | 守卫是否存在 |
|---|---|---|---|
| 27.0 | **`24A437`** | **0** | **无** |
| 27.2 | `24B119` | **0** | **无** |
| 27.2.1 | `24B156` | **0** | **无** |
| 27.3 | `24C69` | **1** | **有（硬 panic）** |

- `24A437` `com.apple.kernel` SHA-256：`0c6ac22c2ee2cbd18f3003580d92e0edfe48ee19c09bcc901348d489f54d3b19`
- `27.3` `com.apple.kernel` SHA-256：`17f79ff3ec08d318dd7bbb108219926228666e79f40ffb142526e319a1fbf2a5`
- 在 `27.2.1 → 27.3` 全 kernelcache 新增的 1,219 个字符串中，与 `pmap`/`UAT`/`wimg`/`SPTM` 相关的功能性安全守卫**仅此一处**。

## 2. 函数地址与补丁语义

| 项目 | 27.0 `24A437` | 27.3 `24C69` |
|---|---|---|
| `pmap_batch_set_cache_attributes_internal` | `0xfffffff00a341f58`（大小 `0x1990`） | `0xfffffff00a3b58d4`（大小 `0x1a6c`） |
| 新增守卫代码段 | 无 | `0xfffffff00a3b5e18..0xfffffff00a3b5e6c` |
| 新增 panic 块 | 无 | `0xfffffff00a3b7148`（`pmap.c` 行 `12887`） |

**旧系统（含本机 `24A437`）做什么：**
1. 直接 `cash` CAS 改写 `vm_page+0x38` 低 6 位的 `wimg` 位；
2. 更新 CPU PTE 缓存属性；
3. 通过包装函数 `0xfffffff00aa82f88` 执行 **`mov x16, #0x15`（SPTM 函数号 21）→ `GENTER`（指令字 `0x00201420`）或 `hvc #0`**，把缓存属性更新批**直接下发给 SPTM**；
4. **全程不检查该物理页是否仍被 UAT（GPU 页表）映射。**

**27.3 新增守卫逻辑（等价伪码）：**
```c
if ((page->flags_38 & 0x8000) && (sptm_global_flag & 1)) {
    bool inflight = false;
    sptm_paddr_is_inflight(paddr, &inflight);      // 0xaa823ac
    if (inflight) {
        wait_for_sptm_paddr_not_inflight(paddr);   // 0xa3bcf58 循环等待 inflight 清零
    }
    __asm__ volatile("dmb ishld");
    bool last_mapping = false;
    sptm_paddr_is_last_mapping(paddr, 0, &last_mapping); // 0xaa82144：查 SPTM 帧映射计数是否为 0
    if (!(last_mapping & 1)) {
        _panic("%s: changing cache attributes of page that may be UAT-mapped, ...",
               "pmap_batch_set_cache_attributes_internal");
    }
}
```
`0xfffffff00aa8bed0` 为不可返回的 `_panic`（内部调用 `0xa2434d0`）。

## 3. 用户态可达接口：`mach_make_memory_entry` 的 `MAP_MEM_ONLY`

公开头文件 `mach/memory_object_types.h`：
- `GET_MAP_MEM(flags) = (flags >> 24) & 0xFF`、`SET_MAP_MEM(caching, flags)`：即 `permission` 参数高字节的缓存模式 `MAP_MEM_COPYBACK=1`、`MAP_MEM_IO=2`、`MAP_MEM_WTHRU=3`、`MAP_MEM_WCOMB=4`、`MAP_MEM_INNERWBACK=5`、`MAP_MEM_POSTED=6`、`MAP_MEM_RT=7`、`MAP_MEM_POSTED_REORDERED=8`、`MAP_MEM_POSTED_COMBINED_REORDERED=9`。
- **`MAP_MEM_ONLY = 0x010000`**：SDK 官方注释 **`/* change processor caching */`**，且属于 **`MAP_MEM_FLAGS_USER`**（用户态可用标志白名单）。

机器码验证的 `24A437` 精确调用链：
- `mach_make_memory_entry` 内部主体 `0xfffffff00a2c3e48`
- 在 `0xfffffff00a2c4b08` 调用 `vm_object` 缓存属性设置函数 `0xfffffff00a2d2fdc`
- 后者在 `0xfffffff00a2d3088` 调用 `pmap_batch_set_cache_attributes_internal`（`0xfffffff00a341f58`，`update_pp_attr=1`）
- `24A437` 中 9 字节 `MAP_MEM` 映射表 VA `0xfffffff007011618` = `{0x80, 7, 11, 6, 18, 39, 22, 46, 38}`（`w22=1..9` 按下标 `w22-1` 取 `{128,7,11,6,18,39,22,46,38}`，`w22=0` 默认 `0x80` 且跳过 setter）。

在 27.3 同函数中核实的前置条件：`MAP_MEM_ONLY` 分支要求 `size` 对齐非空、不带 `0x900000` 冲突位，`parent_handle` 对应命名项 `ne_flags`（`[ne+0x30]`）**bit12（`0x1000`）置位**（非 `MAP_MEM_VM_SHARE` 创建的命名项）并通过 `ne_flags` bit9（`0x200`）/权限字节检查。

另有一条 IOKit/pmap 间接调用包装器（27.3 VA `0xfffffff00a9412ec`），以 `opts w3` 低 4 位选 `{7, 11, 2, 6, 18, 39, 22}` 表项，同样调入 `pmap_batch_set_cache_attributes_internal`。

## 4. 为什么吻合 SL4TER 的洞，以及尚未闭合的边界

**吻合点：**
1. 补丁纯在 **XNU**，不在 SPTM 固件（27.2==27.2.1 SPTM 逐字节相同，27.3 只加启动期 `REMAP_REGION_RNX`），也不在 b3 H-Dekker 簇——正符合 opa334“另一个不同的 bug”。
2. **完美解释 SL4TER 的版本低估**：他只测过 `27.0.1`，猜“可能到 27.2 可能更低”。实际 `27.2`、`27.2.1` 都没修，直到 **`27.3`** 才补。若这就是他的洞，27.2/27.2.1 其实依然脆弱。
3. 内存属性别名（CPU 改缓存属性而 GPU UAT 映射仍在）/ 缓存一致性破口，是 GPU DMA 干扰活页表的经典原语，符合 Terminus KRW + SPTM 绕过的组合形态。

**未闭合（绝不吹牛）：**
- 未证实 SL4TER 用的就是这条 `wimg` 路径（代码未公开）。
- 对“**当前已被 UAT 映射**”的页，用 `mach_make_memory_entry` 触发还需拿到一个包装了该底层 `vm_object` 且满足 `ne_flags` bit12/bit9 条件的 `parent_handle` 命名项：纯用户态如何为 GPU/IOSurface 页拿到这种命名项（或需 Terminus KRW 配合伪造/设置）仍需继续离线追（`ne_flags` bit9 `0x200` 的精确写入来源也尚未完全标注）。
- 从缓存属性不同步走到可控覆写 SPTM 保护页表活 PTE 的精确时序未做验证。

## 5. 安全警告与自测方法

- **在 27.3 上触发该路径 = 直接内核 panic 重启（DoS）**，因为 Apple 用的是 panic 绊线。
- **在 27.0–27.2.1 上**，虽然改 `wimg` 不触发这条新 panic，但围绕 UAT 映射做内存别名实验仍可能引发 SPTM violation panic、GPU/DART 错误或内核 panic。不要在不能承受重启的设备上盲试。

自测命令（对任意 `com.apple.kernel` 均可运行）：
```bash
ipsw kernel extract kernelcache.release.iphone14b com.apple.kernel -o ./out
python3 scripts/verify_wimg_guard.py ./out/com.apple.kernel
```


---

## 补充（纯离线 `24A437` 指令级闭环追加提交）

1. **`24A437` 上 `MAP_MEM_ONLY` 完整链（全部在本机精确内核二进制直接核对）**：
   - MME 内部主体 `0xfffffff00a2c3e48`；`0xfffffff00a2c3ea4` `tbnz w3, #0x10` → `0xfffffff00a2c4030`。
   - 检查命名项 `ne_flags`（`[x19+0x30]`）bit12 `0x1000`（`0x2c409c..0x2c40a0`）；`lsr w22, w3, #0x18` 后要求 `w22 == (ne_flags & 0xff)` 或 bit9 `0x200`（`0x2c40d0..0x2c40e4`），否则返回 `0x11`。
   - 经 `0xfffffff00a2aa7dc`（调用点 `0x2c4108`）取出命名项背后的 **`vm_object`（同一个底层对象，非拷贝页）**；`24A437` 中 `vm_object` 当前 `wimg` 字节偏移为 **`+0xa6`**（27.3 是 `+0xae`）。
   - 表 `0xfffffff007011618`（下标 `w22-1`）：`MAP_MEM_NOOP(0)` 不改；`COPYBACK(1)→0x80`、`IO(2)→7`、`WTHRU(3)→11`、`WCOMB(4)→6`、`INNERWBACK(5)→18`、`POSTED(6)→39`、`RT(7)→22`、`POSTED_REORDERED(8)→46`、`POSTED_COMBINED_REORDERED(9)→38`。
   - `w22==0`（`0x2c42f0 cbz w22`）或 `new_wimg == 当前 wimg`（`0x2c4300 b.eq`）都**跳过**修改器；否则在 **`0xfffffff00a2c4314`** 调 `0xfffffff00a2d2fdc(vm_object, new_wimg)`，后者在 `0xfffffff00a2d3088` 调 `pmap_batch_set_cache_attributes_internal`（`0xfffffff00a341f58`）。另一处调用点为 `0xfffffff00a2c4b08`（同一函数另一分支；其对应的 27.3 代码块 `0x3369f0` 要求有效写权限位 `w24` bit1 且非 `MAP_MEM_VM_SHARE`）。
   - `ne_flags` 来源（`0x2c4ae4..0x2c4af8`）：bits 8..10 = `permission & 7`（所以创建命名项时传 `VM_PROT_READ|VM_PROT_WRITE = 3` 就会置位 bit9 `0x200`），低字节 = `permission >> 24`（初始缓存模式）；非 `MAP_MEM_VM_SHARE` 时创建即置 `0x1000`。
2. **两步用户态调用形态（逻辑已闭合，真机 MIG 接受度未测）**：先不带 `MAP_MEM_ONLY` 在自己已映射的 buffer 地址上建命名项 `parent_port`（低 3 位权限传 `3`），再带 `MAP_MEM_ONLY` 和另一个 `MAP_MEM_*` 模式以 `parent_handle = parent_port` 调用。
3. **重大安全警告（离线发现的独立 panic 雷）**：`MAP_MEM_ONLY` 分支在 `24A437` `0xfffffff00a2c409c` **无 NULL 判空地直接解引用 `[x19+0x30]`**。若 `parent_handle` 传 `MACH_PORT_NULL`（`0`），`x19=0` 会读地址 **`0x30`**，**直接引发内核空指针解引用 panic**！测试时 `MAP_MEM_ONLY` 绝不能配 `MACH_PORT_NULL`。


---

## 真机实测更新（`iPhone14,7` iOS 27.0 `24A437`，2026-12-31）

详见 [REAL_DEVICE_RESULTS.md](REAL_DEVICE_RESULTS.md)。核心事实（全程 `BuildVersion=24A437` 未变）：
1. **纯用户态可达性坐实**：在 `uid=501` 普通沙盒 App 里（零内核读写、零 Terminus、零 `unsafe_krw`），对刚经默认单例 GPU Blit 触碰的 `MTLBuffer`（`gpuAddress=0x1500068000`）用 `mach_make_memory_entry` 建命名项（`kr=0`）并跑 `MAP_MEM_ONLY` 权限干跑（`kr=0`），随后**真改 `wimg` 为 `WCOMB`（`krC=0`，26–37µs）或 `MAP_MEM_IO`（`krC=0`，36µs）均返回 `KERN_SUCCESS` 且不 panic**——即 27.3 新 `_panic` 守卫禁止的状态迁移在 27.0 确实能被纯用户态调用执行。
2. **阴性结果同样如实记录**：改后立刻做双向 CPU↔GPU Blit 金丝雀读写，两次模式全部 `status=4` 且 **`mismatches=0/16384`**，**未观察到简单的即时缓存别名不一致**。
3. **诚实结论修正**：`krC=0` 证明了“用户态能触发该状态变化且 27.3 的守卫在防一个真实可触发的调用”，但**不等于 SPTM 绕过**。若该守卫确实在补安全漏洞而非纯防御加固，其危害更可能是**延迟的**（如后续 retype/页表迁移依赖帧缓存属性元数据或缓存刷新窗口才显现），而非立即 Blit 不一致。它究竟是不是 SL4TER 的洞仍未证实（SL4TER 源码尚未公开）。
