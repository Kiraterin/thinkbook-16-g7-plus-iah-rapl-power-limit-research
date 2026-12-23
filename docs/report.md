# ThinkBook 插电后性能释放卡在电池档 —— 根因分析与解决方案

> 撰写：DeepSeek（AI）｜现场测试与复现、环境：Kiraterin

## 问题摘要

LENOVO ThinkBook 16 G7+ IAH（21TL，Core Ultra 9 285H，BIOS `R5CN53WW`，EC `1.53`）
在 Arch Linux 下：插电使用中拔掉电源、用一段时间（期间常睡眠）再插回，
整机性能会明显下降——鼠标、窗口、打字都有延迟感，Wallpaper Engine 壁纸动画卡顿最明显。

**根因（经 2026-12-23 复测修正）**：不是「插电后没恢复」，而是
**在 AC 供电时固件根本不更新 MMIO RAPL 的功耗上限，把它冻结在了电池动态调节的最后一个值上**
（约 12–26 W）。这个值来自拔电后的动态调节，所以插电后的性能取决于「拔电后 MMIO 掉到了多少」：

- 空闲拔电后几秒，它从 85 W（空载）掉到 12–13 W；插电就锁在 12–13 W → 全核只有约 0.9 GHz；
- 带负载拔电时它会在 12–26 W 之间动态浮动；插电就锁在 19–26 W → 全核约 1.7–1.85 GHz；
- 只有在开机（BIOS 上电初始化）或手动写 MMIO 寄存器时，它才会回到 AC 档的 85 W/115 W。

操作系统侧一切信号（platform_profile、TLP、EPP、MSR 域的 85 W/115 W）始终正常，
所以常规的电源管理手段全都改不到它。

---

## 根因

### 为什么会有两个 RAPL 域

Linux 的 `powercap` 子系统把 package 功耗上限暴露成 sysfs。这台机器上同一颗 package 出现了两次，
但它们**不是同一个寄存器的两次读取**，而是两套独立的接口，由两个不同的内核驱动注册：

| 域 | 内核驱动 | 寄存器接口 | 谁在写 |
|---|---|---|---|
| `/sys/class/powercap/intel-rapl:0` | `intel_rapl_msr`（`intel-rapl` control type） | MSR：`MSR_PKG_POWER_LIMIT`(0x610)、`MSR_VR_CURRENT_CONFIG`(0x601) 等，CPU 指令访问 | BIOS 开机初始化，Linux 用户态可写；本机上 Linux/TLP 从不写它 |
| `/sys/class/powercap/intel-rapl-mmio:0` | `processor_thermal_rapl`（DTT 驱动栈，`intel-rapl-mmio` control type） | MMIO：处理器热管理 PCI 设备的 MMIO 窗口（如 `mmio_base + 0x59a0`） | **平台固件（EC / Intel DTT）**，Linux 用户态也可写 |
| `/sys/class/powercap/intel-rapl:1` | `intel_rapl_msr` | MSR | 平台级 `psys` 域（整机功耗） |

本机证据：

```text
$ readlink -f /sys/class/powercap/intel-rapl-mmio:0/device/driver
/sys/bus/pci/drivers/proc_thermal_pci

$ lspci -nnk -s 00:04.0
00:04.0 Signal processing controller: Intel Corporation Core Ultra 200H/200V Series
        Processors Dynamic Tuning Technology (DTT) [8086:7d03] (rev 05)
        Subsystem: Lenovo Device [17aa:3817]
        Kernel driver in use: proc_thermal_pci
        Kernel modules: processor_thermal_device_pci
```

也就是：**MMIO RAPL 域挂在 Intel DTT（Dynamic Tuning Technology）设备上**，是固件那一侧的功耗控制面；
MSR 域是操作系统经典的 RAPL 控制面。两个驱动各自 `powercap_register_control_type()`，
两套寄存器各自可读写，因此完全可能同时存在两个不同的值。

### 为什么两个域会不一致

1. **两套寄存器，两个写入者。** BIOS 开机把 MSR 和 MMIO 都初始化为 AC 档 85 W/115 W。
   之后操作系统（Linux/TLP）不碰 RAPL 上限，MSR 一直停在 85 W/115 W；
   MMIO 那套由平台固件（EC/DTT）按**电源状态、档位、温度、负载**动态管理。
2. **固件确实在改 MMIO。** 电池下实测 MMIO PL1 在 12–26 W 之间随负载变化
   （满载平均约 23 W、空闲平均约 13 W）；公开报告里同代 Arrow Lake-H 机器也有
   「温度到 ~80 °C 时固件把 MMIO 上限压回去」「EC 会把用户手写的 MMIO 上限改回低值」的记录（见文末参考）。
   没有人从 Linux 写过那个值，所以只能是固件写的。
3. **硬件实际执行的是更严的那份，也就是 MMIO。** 故障时 MSR 写的是 85 W、MMIO 是 12–26 W，
   实际整机就卡在 MMIO 那个档；把 MMIO 写成 85 W 立刻回到 2.9–3.4 GHz。
   写 MSR 域、改平台档位都动不了它。（硬件是取两者的 min 还是 MMIO 直接生效，
   未在文档中找到定论，但对我们的场景结论一样：MMIO 更低时起决定作用。）

### 复测后的精化模型：AC 锁定，电池动态

2026-12-23 19:21–21:13 用 `power-monitor` 连续采样（2 秒一条，共 2274 条），
做了拔电/插电、负载、睡眠、重启、切换平台档位等各类测试。结论：

| 状态 | MMIO PL1 行为 | MMIO PL2 |
|---|---|---|
| 电池（AC=0） | **动态**：空闲 ~12–13 W；满载逐渐爬到 ~23–26 W（约 30–80 秒）；撤载后几秒回落（如 24→18→15→13→12） | 70 W |
| AC（AC=1） | **冻结**：不随负载、不随档位变化；值 = 插电那一刻的电池动态值（实测出现 12 / 21 / 24 / 26 W），有时插电瞬间跳到 26 W | 70 W |
| 正常（BIOS 初始化 / 手动写 MMIO） | 85 W | 115 W |

关键证据：

- **AC 段内 MMIO 恒定**：18 个 AC 区间中，除跨重启的那一段外，其余每段内 MMIO 值完全不变
  ——即使利用率从 5% 到 100%、即使档位在 balanced/performance 间切换。
- **电池段内 MMIO 随负载变**：满载样本平均 23.3 W（n=307），空闲样本平均 13.4 W（n=511）。
- **档位无关**：AC 下 21:08:19 手动切到 balanced、21:08:29 切回 performance，MMIO 始终 26 W；
  EPP 从 `balance_performance` 变到 `balance_power` 等也不影响 MMIO。
- **MSR 域全程不变**：PL1=85 W、PL2=115 W，2274 条样本里没有变过；TLP 也不写 RAPL。
- **重启恢复**：20:24:18、20:48:10 两次重启后 MMIO 都回到 85 W/115 W；
  之后一拔电再插回又会锁在低位。
- **手动写 MMIO 有效且保持**：19:03 手写 85 W 后直到 19:38 拔电一直保持，没有被 EC 改回去。

这个模型解释了两个旧结论：

1. **「有概率」来自插电那一刻 MMIO 的取值**，而不是「有时恢复、有时不恢复」：
   - 拔电后约 4–6 秒内 MMIO 从 85 W 掉到 12–15 W（19:38:22 拔电：15→13→13→12；
     20:51:35 拔电：14→13→12），所以快速拔插来不及掉下去就可能「看起来没事」；
   - 在电池上待一会儿、或睡眠之后再插电，MMIO 已到 12–13 W，插电即锁死在这一档；
   - 负载下拔电可能停在 21–26 W，插电锁在「稍好一点」的低位，但依然远低于 85 W。
2. **睡眠不是根因**，只因为它让机器有足够长时间待在电池态、把 MMIO 落到低位：
   - 在 AC 上睡眠再唤醒，MMIO 保持 85 W（20:26:26 睡→20:31:29 醒，仍 85 W）；
   - 睡眠中插电：20:58:03 睡（电池 24 W）→ 睡眠中插电 → 21:00:02 醒，MMIO 锁在 24 W；
   - 唤醒后插电：21:01:58 睡（电池 12 W）→ 21:03:27 醒 → 21:03:34 插电，MMIO 锁在 12 W；
   - 唤醒后拔电 >5 秒再插回：20:31:30 拔电，20:32:43 插回，MMIO 锁在 26 W。

**为什么 AC 下会冻结**：只能确认现象——固件的动态调节只在电池上运行，
AC 的政策值（85/115 W）只在 BIOS 上电时写入一次，之后 AC 插入时没有重新应用，
平台档位（performance）也没有把 MMIO 重新写一遍。这部分属于 Intel DTT / Lenovo EC 闭源固件内部，
从 OS 侧无法看到状态机。

### 频率对照（AC 锁定各档 vs 正常）

满载（util ≥ 90%）时 16 核平均频率：

| MMIO PL1 | 平均频率 | 样本数 |
|---|---|---|
| 12 W | 约 0.94 GHz | 49 |
| 21 W | 约 1.72 GHz | 15 |
| 24 W | 约 1.83 GHz | 28 |
| 26 W | 约 1.85 GHz | 67 |
| 85 W | 约 2.9 GHz（编译负载；忙碌循环测到 3.4 GHz） | 39 |

温度始终只有 60 °C 出头（上限约 105 °C），不是温度墙。

### 控制链

```text
BIOS 上电
  └─ 初始化 MSR RAPL（intel-rapl:0）= 85 W / 115 W（政策值，之后基本不变）
  └─ 初始化 MMIO RAPL（intel-rapl-mmio:0）= 85 W / 115 W（正常 AC 档）

电池供电
  └─ EC / Intel DTT 动态调节 MMIO PL1：12–26 W（随负载），PL2 = 70 W

插上 AC（关键）
  └─ 固件把 MMIO 冻结在插电那一刻的值（12–26 W），不再随负载/档位变化
       └─ 全核频率 ~0.9–1.85 GHz → 整机卡顿

TLP auto（udev 的 power_supply 事件）
  └─ set_platform_profile() → /sys/firmware/acpi/platform_profile
       └─ ACPI _DSM → ideapad_laptop → EC 的「智能散热」档位
            （只改档位选择，不写 RAPL；AC 下切换也不影响 MMIO）
```

### 为什么所有常规手段都无效

| 手段 | 结果 | 原因 |
|---|---|---|
| 改 `platform_profile` 为 performance | 故障时无效；AC 下 balanced↔performance 切换 MMIO 不变 | 档位只影响 EC 策略，不重写 RAPL 寄存器 |
| `tlp start` / TLP 重新应用 | 无效 | TLP 不管理 RAPL 功率上限 |
| 写 MSR RAPL 域 `intel-rapl:0` | 写被接受，MMIO 完全不动 | MSR 域是 OS 的政策接口，不是硬件当前生效的那份 |
| 写 MMIO RAPL 域 `intel-rapl-mmio:0` | **立即生效并保持** | 直接改 DTT 设备里的硬件寄存器 |
| 重启 | 临时恢复 85/115 W | BIOS 上电重新初始化；下次拔插又会锁回低位 |
| 快速拔插 | 可能没触发 | 来不及掉到低位，不可靠 |

---

## 关键证据（复测时间线，2026-12-23）

| 时间 | 事件 | MMIO PL1 |
|---|---|---|
| 19:03（前一段会话） | 手动写 MMIO = 85 W | 85 W（保持到 19:38 拔电） |
| 19:21–19:38 | AC + performance，有负载 | 恒定 85 W；频率最高 ~2.9 GHz |
| 19:38:22 | 拔电 | 15→13→13→12 W（约 6 秒内） |
| 20:01:43 | 插电（电池 12 W） | **锁在 12 W** |
| 20:02:16 / 20:02:26 | 拔电 / 再插电 | 12 W，锁住 |
| 20:10:54 | 插电 | 12 W（负载下频率仅 ~0.6–0.8 GHz） |
| 20:24:18 | 重启 | 85 W（恢复） |
| 20:31:30 | 拔电 | 85→12 W（几秒内） |
| 20:32:43 | 插电（73 秒后） | 锁在 26 W；满载 ~1.85 GHz |
| 20:38–20:41 | **电池** + build | 12→14→17→20→21→22→23→24→25→26 W 动态上升 |
| 20:47:50 | 拔电（约 12 W） | — |
| 20:48:10 | 重启 | 85 W；baseline 编译 2.9 GHz，用户观察 btop 65 W+ |
| 20:51:35 | 拔电 | 14→13→12 W（约 4 秒） |
| 21:00:03 | 睡眠中插电后唤醒（睡前电池 24 W） | 锁在 24 W |
| 21:03:34 | 唤醒后插电（电池 12 W） | 锁在 12 W；d 编译时最卡（帧率个位数） |
| 21:06:19 | 插电（电池 23 W） | 锁在 26 W |
| 21:07:09 | 插电（电池 13 W） | 锁在 12 W |
| 21:07:27 | 插电（电池 20 W） | 锁在 21 W |
| 21:08:15 | 插电（电池 24 W） | 锁在 26 W |
| 21:08:19 / 21:08:29 | AC 下切 balanced / 切回 performance | 恒为 26 W（档位无关） |

（明细：`~/.local/state/power-monitor/monitor-2026-12-23.csv` 与 `events.log`。）

---

## 解决方案

### 立即恢复（当前机器已用此方式修好）

```sh
sudo sh -c 'echo 85000000  > /sys/class/powercap/intel-rapl-mmio:0/constraint_0_power_limit_uw'
sudo sh -c 'echo 115000000 > /sys/class/powercap/intel-rapl-mmio:0/constraint_1_power_limit_uw'
```

### 长期：powerguard 守护进程

思路：插电或 resume 后，如果 MMIO 域低于 MSR 域给出的政策值，就把政策值写进 MMIO 域。
电池下不动（EC 会正常动态下调）。

```sh
cd powerguard && makepkg -si
sudo systemctl enable --now powerguard.service
journalctl -t powerguard -f
```

（非 Arch：`sudo bash powerguard/install.sh`。）

行为：

- 只在 AC 插入（0→1）和 resume（采样间隔 > 5 s）后触发，等 2 秒再检查；
- 比较 MSR 域（85/115 W）和 MMIO 域，若 MMIO 更低则写入 85/115 W，写完读回校验；
- 每次动作都有 journal 日志；
- 卸载：`sudo bash powerguard/uninstall.sh`。

因为复测表明「每次 AC 插入都会锁在低位」，所以这个触发条件正好覆盖了所有故障路径。

### 验证

```sh
# 两个域应该一致
for d in intel-rapl:0 intel-rapl-mmio:0; do
  echo "$d: PL1=$(cat /sys/class/powercap/$d/constraint_0_power_limit_uw) PL2=$(cat /sys/class/powercap/$d/constraint_1_power_limit_uw)"
done
```

或在负载下看频率：全核编译时 `scaling_cur_freq` 平均值应高于 2.5–3 GHz。

---

## 监控与取证

`tools/monitor/power-monitor.py` 默认每 2 秒记录：AC 状态、平台档位、TLP 状态、MSR+MMIO 两个
RAPL 域、EPP、governor、频率、利用率、温度、GPU 频率。输出为 CSV + events 日志。

日志的默认目录按运行权限自动选择（普通用户写不了 `/var/log`）：

| 运行方式 | 默认日志目录 |
|---|---|
| root（系统服务 `install.sh`） | `/var/log/power-monitor` |
| 普通用户（`install-user.sh` 或命令行） | `$XDG_STATE_HOME/power-monitor`，未设置时 `~/.local/state/power-monitor` |
| 显式指定 | `--outdir <dir>` 或环境变量 `POWER_MONITOR_DIR` |

要让它在会话/终端关闭、重启后也继续跑（**不需要 root**）：

```sh
cd tools/monitor && ./install-user.sh
```

常用命令：

```sh
power-monitor status                 # 当前快照
power-monitor mark "卡了"             # 打标记
power-monitor report --hours 24      # 汇总（各子命令用同一套默认目录规则）
```

样本按天一个文件：超过 2 天自动 gzip、超过 30 天删除（`--compress-days` / `--keep-days` 可调），
目录 0750、新建文件 0640。

其它工具：

- `tools/diagnose/power-diag.sh`：一次性状态快照；
- `tools/diagnose/power-probe.py`：root，用 RAPL 能量计数器实测整机功耗；
- `tools/diagnose/unstick.sh`：root，依次尝试各种恢复手段并打印每步结果。

---

## 名词与缩写解释

### 功耗与调频

| 名词 | 全称 / 含义 | 说明 |
|---|---|---|
| **RAPL** | Running Average Power Limit | Intel 的运行时平均功耗管理技术：提供能量计数器，也用「功耗上限」限制 package 的平均功耗。Linux 通过 `powercap` 子系统暴露为 `/sys/class/powercap/` 下的 sysfs |
| **package** | CPU 封装 | 一颗 CPU 的整体，包含核心、核显、末级缓存、内存控制器等；RAPL 的 `package-0` 域就是它 |
| **core / uncore / psys** | 核心 / 核外 / 整平台 | RAPL 的三个域：`core`=CPU 核心，`uncore`=核外（缓存、内存控制器等），`psys`=整机平台功耗（含芯片组、PCIe 等）。它们是包含关系，不能相加 |
| **PL1 / PL2 / PL4** | Power Limit 1/2/4 | PL1=长期（持续）功耗上限，`constraint_0`，名字 `long_term`；PL2=短时加速上限，`constraint_1`，`short_term`；PL4=峰值/电流保护，`constraint_2`，`peak_power`。在 Arrow Lake-H 上 PL4 由 MSR `0x601` 暴露 |
| **constraint_N** | powercap 约束编号 | 对应 PL1/PL2/PL4 的 `constraint_0/1/2_power_limit_uw`。单位是微瓦（uW），85000000 = 85 W |
| **MSR** | Model-Specific Register | CPU 内的「型号相关寄存器」，用 `rdmsr`/`wrmsr` 读写。`MSR_PKG_POWER_LIMIT`(0x610) 是经典 RAPL 功率上限寄存器；本机 `intel-rapl:0` 就是 MSR 接口 |
| **MMIO** | Memory-Mapped I/O | 内存映射 I/O，把设备寄存器映射到物理地址空间，用普通内存读写访问。本机 `intel-rapl-mmio:0` 是 DTT 设备的 MMIO RAPL 接口 |
| **powercap** | Linux 功耗管理子系统 | 把各种「功耗上限/能耗计数」统一成 `/sys/class/powercap/*/constraint_*_power_limit_uw` 这类 sysfs 接口 |
| **EPP** | Energy Performance Preference | 给硬件调频器的偏好提示：`performance` / `balance_performance` / `balance_power` / `power`，越靠性能端越积极升频。本机正常 AC 档是 `balance_performance` |
| **HWP** | Hardware P-States（Speed Shift） | Intel 的硬件自主调频：由 CPU 自己根据负载和 EPP 选 P-state，`intel_pstate` 驱动在 `active` 模式下走这条 |
| **intel_pstate** | Intel CPU 调频驱动 | `scaling_driver` 的值；本机 governor 是 `powersave`（在 `intel_pstate` 下这只表示「按需升频」，不是省电模式） |
| **P-state** | Performance state | CPU 的频率/电压档位，P0 最高、Pn 最低。全核频率被功耗上限压住时，P-state 上不去 |
| **功耗墙 / 温度墙** | power wall / thermal wall | 触发功耗上限导致的降频 vs 触发温度上限导致的降频。本机故障时温度 60–64 °C 却只有 0.9–1.85 GHz，是功耗墙不是温度墙 |
| **throttling** | 降频/限速 | CPU 因功耗、电流、温度等原因主动降频 |
| **IccMax / EDP** | 电流上限 / 电气设计点 | 另一个可能导致类似 22 W 现象的机制（Arrow Lake-H 上 MSR 0x601 的 PL4 限制过严时会触发），本机故障时 PL4=229 W 并非此原因 |

### 平台固件与内核

| 名词 | 全称 / 含义 | 说明 |
|---|---|---|
| **ACPI** | Advanced Configuration and Power Interface | 操作系统与固件之间的电源/设备管理接口规范 |
| **`_DSM`** | Device Specific Method | ACPI 里的「设备特定方法」，厂商用它扩展非标准功能；`ideapad_laptop` 通过它读写 EC 的档位等状态 |
| **platform_profile** | 平台性能档位接口 | `/sys/firmware/acpi/platform_profile`（以及 `/sys/class/platform-profile/*`），候选值 `low-power`/`balanced`/`performance`。TLP 写的就是它 |
| **EC** | Embedded Controller | 笔记本主板上的嵌入式控制器，负责电源、电池、充电、风扇和性能档位等；`VPC2004` 是 ideapad 系列 EC 的 ACPI 设备 |
| **DTT** | Intel Dynamic Tuning Technology | Intel 的平台级动态调优技术（前身 DPTF），由固件+内核驱动组成，负责按负载/温度/电源状态调整功耗上限。本机 PCI `00:04.0`（`8086:7d03`）就是它，驱动 `proc_thermal_pci` |
| **DPTF** | Dynamic Platform and Thermal Framework | DTT 的旧称；内核 `int340x`/`processor_thermal_*` 驱动栈即为此框架的驱动 |
| **s2idle** | suspend-to-idle | 「现代待机」：挂起时 CPU 进入空闲、系统不经过 S3；笔记本合盖睡眠一般走这个 |
| **udev / uevent** | 用户态设备管理 | 内核在电源状态等事件发生时发 uevent，udev 按规则执行动作（如触发 `tlp auto`） |
| **sysfs** | 虚拟文件系统 | `/sys` 下的文件，用于读写内核/硬件状态；本文所有 `powercap`、`power_supply`、`platform_profile` 都在这里 |
| **`power_supply`** | 内核电源设备类 | `/sys/class/power_supply/{ACAD,BAT1,...}`，提供 online/status/capacity 等 |
| **`/run/tlp/last_pwr`** | TLP 运行状态文件 | 记录 TLP 上一次应用的档位和电源状态，格式 `<profile> <power source>`，`0 0` = PRF/AC |
| **TLP** | Linux Advanced Power Management | 本机使用的电源管理守护：按电源状态切换 CPU 调频、平台档位、磁盘、WiFi 等设置 |
| **TLP profile（PRF/BAL/SAV）** | TLP 的档位 | performance / balanced / power-saver 三个配置档；TLP 1.11 用 `TLP_PROFILE_AC=PRF`、`TLP_PROFILE_BAT=BAL` |
| **`TLP_AUTO_SWITCH`** | 自动切换模式 | `1`=auto（按电源切换），`2`=smart（只有当前档位等于默认档位时才切换，避免覆盖手动选择） |
| **tlp-pd** | TLP profiles daemon | TLP 的可选守护，实现 power-profiles-daemon 的 D-Bus API；**它只负责档位，不管理 RAPL** |
| **slim tip** | 联想方口充电器 | 本机使用的是联想专属方口适配器（ACAD 供电），走 EC 的适配器检测，不是 USB-C PD |

---

## 参考

- 本机驱动来源：`/sys/class/powercap/intel-rapl-mmio:0/device/driver` → `/sys/bus/pci/drivers/proc_thermal_pci`；
  `lspci -nnk -s 00:04.0` → Intel DTT `8086:7d03`
- 内核源码（两个接口分别由哪个驱动注册）：
  [intel_rapl_msr.c](https://github.com/torvalds/linux/blob/master/drivers/powercap/intel_rapl_msr.c)（MSR，`intel-rapl`）、
  [processor_thermal_rapl.c](https://github.com/torvalds/linux/blob/master/drivers/thermal/intel/int340x_thermal/processor_thermal_rapl.c)（MMIO，`intel-rapl-mmio`）
- 同代 Arrow Lake-H 的同类现象（firmware 管理 MMIO 上限）：
  [erpalma/throttled#429](https://github.com/erpalma/throttled/issues/429)（ThinkPad E14 Gen 7，Core Ultra 7 255H）
- EC 会把 MMIO 上限改回去的旧例：
  [Debian bug #1022543](https://bugs.debian.org/cgi-bin/bugreport.cgi?bug=1022543)（ThinkPad T490）
- 两种 RAPL 接口的说明：
  [CodeCarbon RAPL 文档](https://github.com/mlco2/codecarbon/blob/138742f502123364594338021a36976b18ab8c3a/docs/explanation/rapl.md)

---

## 遗留问题

1. 复测已确认触发条件（AC 插入时把 MMIO 冻结在电池动态值）和恢复条件（重启 → BIOS 85 W，或手写 MMIO）。
   但「为什么固件在 AC 下不再动态调节、为什么 AC 政策值只在开机写一次」属于闭源固件内部，无法确认。
2. `constraint_0_max_power_uw` 一直是 45 W，但 MSR 域存着 85 W 且能正常生效
   （MMIO 域也能写入 85 W），这个字段的来源（RAPL power info 的 max power）一直没搞清。
3. 观察到的所有情况下，手动写 85 W 后在 AC 上一律保持（19:03→19:38、20:48→20:51 等），
   没有被 EC 改回；其他机型有过 EC 改回的实例，本机目前没有。
4. 是否应向上游报告：固件在 AC 下不更新 MMIO 上限、只保留电池动态值；Linux 只读 MSR 域发现不了。

---

## 结论

| 项目 | 结论 |
|---|---|
| 根因 | AC 供电时 EC/DTT 不再更新 MMIO RAPL 上限，把它冻结在电池动态调节的最后一个值（12–26 W），没有应用 AC 档 85/115 W |
| 为什么两个域不一致 | `intel-rapl` 是 MSR 接口（BIOS/OS 政策值 85 W），`intel-rapl-mmio` 是 DTT 设备的 MMIO 接口（固件动态管理，实际生效）；两套独立寄存器、两个写入者 |
| 为什么是概率性 | 插电瞬间 MMIO 停在哪个值（12–26 W），取决于拔电后待了多久、有没有负载；快速拔插可能还没掉下去 |
| 睡眠的角色 | 不是根因，只是让机器在电池态待久、MMIO 落到低位；AC 上睡眠不影响 85 W |
| 直接证据 | AC 段内 MMIO 恒定、电池段内随负载变化；AC 下切档位 MMIO 不变；写 MMIO=85 W 后全核 0.9–1.85→2.9–3.4 GHz |
| 修复 | 插电/resume 后把 MSR 域的政策值写入 MMIO 域（powerguard）；重启只能临时恢复 |
| 持久性 | 当前修复脚本为系统服务；EC 侧真正修复需要 Lenovo 固件/内核更新 |
| 未解 | 固件为什么在 AC 下冻结、`max_power_uw` 45 W 的来源 |
