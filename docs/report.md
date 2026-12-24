# ThinkBook 插电后性能释放卡在电池档 —— 根因分析与解决方案

> 撰写：DeepSeek（AI）｜现场测试与复现、环境：Kiraterin

## 问题摘要

LENOVO ThinkBook 16 G7+ IAH（21TL，Core Ultra 9 285H，BIOS `R5CN53WW`，EC `1.53`）
在 Arch Linux 下：插电使用中拔掉电源、用一段时间（期间常睡眠）再插回，
整机性能会明显下降——鼠标、窗口、打字都有延迟感，Wallpaper Engine 壁纸动画卡顿最明显。

**当前模型（2026-12-24 补充 Windows 对照）**：Linux 默认没有 DTT 策略代理时，AC 供电下固件不更新
MMIO RAPL 上限，把它冻结在电池动态调节的最后一个值（约 12–26 W）。这个值来自拔电后的动态调节，
所以插电后的性能取决于「拔电后 MMIO 掉到了多少」：

- 空闲拔电后几秒，它从 85 W 掉到 12–13 W；插电就锁在 12–13 W → 全核只有约 0.9 GHz；
- 带负载拔电时它会在 12–26 W 之间动态浮动；插电就锁在 19–26 W → 全核约 1.7–1.85 GHz；
- 没有用户态策略代理时，只有开机（BIOS 上电初始化）或手动写 MMIO 寄存器，才会回到 85 W/115 W。

同一台机器、同一 BIOS `R5CN53WW` 在 Windows 下没有复现：拔电约 20 秒再插回，持续功耗约
58.7 W、全核约 3.72 GHz；Windows 侧有 `dptftcs`、`ipfsvc` 等 DTT 服务在运行。Linux 侧默认没有
对应的 DTT 策略代理。当前判断：**不能把故障只归因于硬件固定限频，Linux 的 DTT/ACPI 策略链
没有完整应用 AC 策略**，具体缺哪一步仍在确认。

在未启用 DTT 策略代理时，`platform_profile`、TLP、EPP 和 MSR 域的 85/115 W 在 Linux 侧始终正常；
它们都不写这个 MMIO 值。

---

## 根因

### 为什么会有两个 RAPL 域

Linux 的 `powercap` 子系统把 package 功耗上限暴露成 sysfs。这台机器上同一颗 package 出现了两次，
但它们**不是同一个寄存器的两次读取**，而是两套独立的接口，由两个不同的内核驱动注册：

| 域 | 内核驱动 | 寄存器接口 | 谁在写 |
|---|---|---|---|
| `/sys/class/powercap/intel-rapl:0` | `intel_rapl_msr`（`intel-rapl` control type） | MSR：`MSR_PKG_POWER_LIMIT`(0x610)、`MSR_VR_CURRENT_CONFIG`(0x601) 等，CPU 指令访问 | BIOS 开机初始化；Linux 用户态可写（TLP 默认不写） |
| `/sys/class/powercap/intel-rapl-mmio:0` | `processor_thermal_rapl`（DTT 驱动栈，`intel-rapl-mmio` control type） | MMIO：处理器热管理 PCI 设备的 MMIO 窗口（如 `mmio_base + 0x59a0`） | **平台固件（EC / Intel DTT）**；Linux 用户态可写（`powerguard`、策略代理） |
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

1. **两套寄存器，两个写入者。** BIOS 开机把 MSR 和 MMIO 都初始化为 85 W/115 W。
   在没有 DTT 策略代理时，操作系统（Linux/TLP）不碰 RAPL 上限，MSR 停在 85 W/115 W；
   MMIO 那套由平台固件（EC/DTT）按**电源状态、档位、温度、负载**动态管理。
   DTT 策略代理的对照实验见本节「AC 策略链」。
2. **固件确实在改 MMIO。** 电池下实测 MMIO PL1 在 12–26 W 之间随负载变化
   （满载平均约 23 W、空闲平均约 13 W）；公开报告里同代 Arrow Lake-H 机器也有
   「温度到 ~80 °C 时固件把 MMIO 上限压回去」「EC 会把用户手写的 MMIO 上限改回低值」的记录（见文末参考）。
   在没有运行策略代理的采样期间，没有人从 Linux 写过那个值，所以只能是固件写的。
3. **硬件实际执行的是更严的那份，也就是 MMIO。** 故障时 MSR 写的是 85 W、MMIO 是 12–26 W，
   实际整机就卡在 MMIO 那个档；把 MMIO 写成 85 W 立刻回到 2.9–3.4 GHz。
   写 MSR 域、改平台档位都动不了它。（硬件是取两者的 min 还是 MMIO 直接生效，
   未在文档中找到定论，但对我们的场景结论一样：MMIO 更低时起决定作用。）

### 复测后的精化模型：AC 锁定，电池动态（未启用 DTT 策略代理时）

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
- **未运行策略代理时 MSR 域全程不变**：PL1=85 W、PL2=115 W，2274 条样本里没有变过；TLP 也不写 RAPL。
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

**为什么 AC 下会冻结**：Linux 默认路径里，AC 事件会到达 DTT，但内核只把 ODVP / thermal 事件暴露给
用户态，不写 RAPL；固件的动态调节也只在电池上运行，插电时没有重新应用 AC 策略。
2026-12-24 对照 Windows 与 thermald 后，目前的判断是 **Linux 缺少完整的 DTT 策略应用链**；
固件内部状态机和 Windows DTT 服务的确切分工仍未完全确认。

### AC 策略链：Linux 与 Windows 的差异（2026-12-24）

**ACPI 与内核**

- DSDT 的 AC 查询 `_Q37` 调用 `^^^^IETM.ODVP()`，再执行 `Notify (IETM, 0x88)`；
  DTT 的 `INTC1042:00`（`_SB.IETM`）会收到事件。
- Linux 的 `int3400` 驱动把 `0x88` 当作 `ODVP changed`：读取 `odvpN`、发 thermal uevent，
  **不写 RAPL**。`processor_thermal_rapl` 只注册 MMIO RAPL 接口，也没有 AC / power_supply notifier。
- DTT ACPI 还暴露 `data_vault`（4334 B，解压后 171633 B）与 `uuids/`；在启动 thermald 前，
  `uuids/available_uuids=UNKNOWN`、`uuids/current_uuid=INVALID`、`INT3400 Thermal` 为 disabled。

**Windows 对照（同一 BIOS R5CN53WW）**

- 用户在 Windows 上拔电约 20 秒再插回，两次 16 线程满载：AC 持续约 58.7/58.9 W、
  全核约 3.72/3.73 GHz；DTT 相关服务 `dptftcs`、`ipfsvc` 运行中。
- Windows 没有 `/sys/class/powercap`，因此没有直接读到 MMIO 限值；这是性能对照，不是寄存器对照。
- 结合「同一固件、同一 BIOS、Windows 正常而 Linux 复现」，差异更可能在 OS 侧 DTT/电源策略链。
  但具体是 DTT 服务写了策略、改变了 ODVP/条件变量，还是 Linux 少了某个 ACPI/DTT 初始化步骤，
  仍未确认。

**thermald 2.5.13 试验（临时安装，已停止并恢复 powerguard）**

- thermald 启动后启用 `INT3400 Thermal`，把 MSR PL1 从 85 W 改成 70 W、MMIO PL1 改成 65 W。
- 拔插测试：23:59:22 拔电 → MMIO 12 W / PL2 70 W；23:59:48（仍在电池）thermald 把 MMIO PL1
  抬到 70 W；00:00:48 插电 → 26 W / 70 W；约 00:01:04 thermald 把 PL1 改回 65 W，但 PL2 仍为 70 W。
- debug 日志：DTT adaptive 数据中 `TCPU.D0` 的 PL1 范围为 65–70 W、PL2 为 12–115 W。
  24 个条件集没有任何一个匹配，引擎回退到「highest power」配置（fallback id 6）；日志报告
  `Unsupported condition 76 (UNKNOWN)`，且多个条件集要求 `Oem22 == 3`，当前 `ODVP22` 是 4。
- 因此 thermald 虽能覆盖一部分故障，但走的是回退策略：会在电池下覆盖 DTT 的动态限值，
  恢复有十几秒延迟，也不恢复 MMIO PL2。它不能作为本机的正式修法。

**85/115 W 的含义**

- `powercap` / ACPI `power_limits` 报告上限 85/115 W，这是 capability 上限；
  DTT adaptive 数据里策略范围是 65–70 W（PL1）和 12–115 W（PL2）。
  Windows 持续约 59 W 也更接近 65 W 而非 85 W。
- 因此「AC 策略值是 85/115 W」应改写为「BIOS/ACPI 允许上限是 85/115 W；DTT 策略当前选择的
  PL1 目标可能更低」。`powerguard` 目前写 85/115 W 能让机器恢复性能，但长期是否应完全对齐
  OEM 的 DTT 目标，需要进一步和 Windows 行为对照。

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
  └─ 初始化 MSR RAPL（intel-rapl:0）= 85 W / 115 W（ACPI/powercap 上限；未启用策略代理时保持）
  └─ 初始化 MMIO RAPL（intel-rapl-mmio:0）= 85 W / 115 W

电池供电
  └─ EC / Intel DTT 动态调节 MMIO PL1：12–26 W（随负载），PL2 = 70 W

插上 AC（关键）
  ├─ EC 查询 _Q37 → IETM.ODVP() → Notify(IETM, 0x88)
  │    └─ Linux int3400：读取 ODVP、发 thermal uevent；不写 RAPL
  └─ 没有 DTT 用户态策略代理时，MMIO 冻结在插电那一刻的值（12–26 W），
     不再随负载/档位变化；thermald 走回退策略，见「AC 策略链」
       └─ 全核频率 ~0.9–1.85 GHz → 整机卡顿

TLP auto（udev 的 power_supply 事件）
  └─ set_platform_profile() → /sys/firmware/acpi/platform_profile
       └─ ACPI _DSM → ideapad_laptop → EC 的「智能散热」档位
            （只改档位选择，不写 RAPL；AC 下切换也不影响 MMIO）
```

### 常规手段与候选代理

| 手段 | 结果 | 原因 |
|---|---|---|
| 改 `platform_profile` 为 performance | 故障时无效；AC 下 balanced↔performance 切换 MMIO 不变 | 档位只影响 EC 策略，不重写 RAPL 寄存器 |
| `tlp start` / TLP 重新应用 | 无效 | TLP 不管理 RAPL 功率上限 |
| 写 MSR RAPL 域 `intel-rapl:0` | 写被接受，MMIO 完全不动 | MSR 域是 OS 的政策接口，不是硬件当前生效的那份 |
| 写 MMIO RAPL 域 `intel-rapl-mmio:0` | **立即生效并保持** | 直接改 DTT 设备里的硬件寄存器 |
| 重启 | 临时恢复 85/115 W | BIOS 上电重新初始化；下次拔插又会锁回低位 |
| 快速拔插 | 可能没触发 | 来不及掉到低位，不可靠 |
| 运行 `thermald --adaptive`（2.5.13） | 会写 MMIO，但按“最高功耗”回退；电池限值被覆盖、恢复延迟、PL2 未恢复 | 本机 DTT 策略条件无法匹配：`condition 76` 不支持、`Oem22` 不一致；见「AC 策略链」 |

---

## 关键证据（基线复测，2026-12-23）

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
sudo systemctl enable --now thinkbook-rapl-powerguard.service
journalctl -u thinkbook-rapl-powerguard.service -f
```

（非 Arch：`sudo bash powerguard/install.sh`。）

行为：

- 只在 AC 插入（0→1）和 resume（采样间隔 > 5 s）后触发，等 2 秒再检查；
- 比较 MSR 域（85/115 W）和 MMIO 域，若 MMIO 更低则写入 85/115 W，写完读回校验；
- 每次动作都有 journal 日志；
- 卸载：`sudo bash powerguard/uninstall.sh`。

因为复测表明「每次 AC 插入都会锁在低位」，所以这个触发条件正好覆盖了所有故障路径。

注意：`powerguard` 写入的是 MSR 域当前值（本机为 85/115 W）。2026-12-24 的 DTT 数据表明
adaptive 策略的 PL1 范围是 65–70 W，85/115 W 更可能是 ACPI/powercap 上限；
当前保留已验证可用的 `powerguard` 行为，但「恢复目标是否应跟随 DTT 策略」仍待核对。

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
- Linux DPTF/RAPL 用户态接口：
  [Intel DPTF Sysfs Interface](https://docs.kernel.org/driver-api/thermal/intel_dptf.html)
- DTT 自适应策略实现：
  [intel/thermal_daemon](https://github.com/intel/thermal_daemon)
- 本机 BIOS 下载页（当前列出 R5CN55WW）：
  [Lenovo ThinkBook 16 G7+ IAH BIOS](https://think.lenovo.com.cn/support/driver/driverdetail.aspx?DEditid=157595&driverID=undefined&treeid=undefined)

---

## 遗留问题

1. **Linux 侧缺哪一步**：AC 事件 `0x88` 已经送进 DTT，内核只暴露 ODVP / thermal uevent；
   Windows 的 DTT 服务会如何设置 `ODVP` / 策略条件、Linux 是否有等价接口，尚未确认。
2. **thermald 与 DTT 策略**：本机 `data_vault` 解出 PL1 65–70 W、PL2 12–115 W；
   24 个条件集全部未匹配，`condition 76` 不支持，`Oem22=3` 与当前 `ODVP22=4` 不一致。
   若向上游报告，需要附完整 debug 日志和本机型号/BIOS 信息。
3. **85/115 W 是否是正确的修复目标**：DTT 策略的 PL1 范围与 Windows 持续约 59 W 更接近
   65 W，而 `powerguard` 写 85 W；需要同负载、同条件对比，不能只凭“能恢复性能”判断。
4. **BIOS R5CN55WW 尚未真正刷入**：Vantage 提示更新后，DMI 仍为 `R5CN53WW` / EC `1.53`；
   真正刷入后需要重测 AC 插入行为。
5. `constraint_0_max_power_uw` 一直是 45 W，但 MSR 域存着 85 W 且能正常生效
   （MMIO 域也能写入 85 W），这个字段的来源（RAPL power info 的 max power）未确认。
6. 观察到的所有情况下，手动写 85 W 后在 AC 上一律保持（19:03→19:38、20:48→20:51 等），
   没有被 EC 改回；其他机型有过 EC 改回的实例，本机目前没有。

---

## 结论

| 项目 | 结论 |
|---|---|
| 根因 | Linux 默认没有 DTT 策略代理时，AC 插入后 EC/DTT 不更新 MMIO RAPL 上限，把它冻结在电池动态值（12–26 W）；同一 BIOS 的 Windows 正常，差异指向 OS 侧 DTT 策略链，具体环节待确认 |
| 为什么两个域不一致 | `intel-rapl` 是 MSR 接口（BIOS/powercap 上限 85/115 W），`intel-rapl-mmio` 是 DTT 设备的 MMIO 接口（固件动态管理，实际生效）；两套独立寄存器、两个写入者 |
| 为什么是概率性 | 插电瞬间 MMIO 停在哪个值（12–26 W），取决于拔电后待了多久、有没有负载；快速拔插可能还没掉下去 |
| 睡眠的角色 | 不是根因，只是让机器在电池态待久、MMIO 落到低位；AC 上睡眠不影响 85 W |
| 直接证据 | AC 段内 MMIO 恒定、电池段内随负载变化；AC 下切档位 MMIO 不变；写 MMIO=85 W 后全核 0.9–1.85→2.9–3.4 GHz |
| 修复 | 插电/resume 后把 MSR 域的当前值写入 MMIO 域（powerguard）；thermald 2.5.13 会改写，但走回退策略，不采用 |
| 持久性 | `powerguard` 目前为系统服务；Linux 侧根因、Windows DTT 服务的具体动作和最终修复仍待确认 |
| 未解 | Windows DTT 服务如何设置 ODVP/策略条件；thermald 的 condition 76 与 Oem22；85/115 W 与 65–70 W 的目标差异；`max_power_uw` 45 W 的来源；R5CN55WW 未实测 |
