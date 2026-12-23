# ThinkBook 插电后性能释放卡在电池档 —— 排查过程

> 排查记录撰写：DeepSeek（AI）｜真机测试与复现、环境：Kiraterin

## 环境信息

- **机器**：LENOVO ThinkBook 16 G7+ IAH / 21TL；BIOS `R5CN53WW`（2025-11-03）；EC `1.53`
- **CPU**：Intel Core Ultra 9 285H（`family 6 model 197`，16 核，最高 5.4 GHz）
- **GPU**：Intel Arrow Lake-P [Arc Pro 130T/140T]（`8086:7d51`），驱动 `i915`
- **系统**：Arch Linux，内核 `7.3.6-arch1-1`（期间升级到 `7.3.9-arch1-1`），systemd `262`，桌面 Hyprland
- **电源管理**：TLP `1.11.0` + `tlp-pd`（未装 power-profiles-daemon），upower `1.91.5`
- **充电器**：联想方口（slim tip，`ACAD`/Mains）；USB-C 的 `ucsi-source-psy` 未供电
- **睡眠**：`s2idle`，使用中经常合盖睡眠
- **平台档位接口**：`/sys/firmware/acpi/platform_profile`，候选 `low-power balanced performance`；
  `tlp-stat -p` 显示 `Driver = ideapad_laptop`
- **RAPL**：两个 package 域 `intel-rapl:0`（MSR）与 `intel-rapl-mmio:0`（MMIO），
  另有 `intel-rapl:1`（psys）
- **DTT 设备**：PCI `00:04.0` Intel Dynamic Tuning Technology `8086:7d03`，驱动 `proc_thermal_pci`
- **沙箱约束**：命令跑在 bwrap 沙箱里（只读 `/`、只写工作区、独立 PID namespace、独立 `/tmp`）。
  读 RAPL 能量计数器、写 sysfs 需要 `danger-full-access` 提权；其中一次提权被拒后，
  改为把脚本交给用户在真实终端里以 root 执行。

## 问题表现

插电模式下拔掉电源，使用（期间睡眠过）一段时间再插回，有一定概率出现整机性能下降：

- 整机都卡，鼠标、窗口、打字都有延迟感，Wallpaper Engine 壁纸动画卡顿最明显；
- 手动短时间拔插电源不触发，印象中每次故障之前都睡眠过；
- 重启或再拔插几次可能恢复，但不固定。

> 排查分两段：11-30 的第一轮从 TLP 查起、撞见两个 RAPL 域不一致，靠手动写 MMIO 确认了
> 「写 MMIO 能恢复」；12-23 用户带着后台监控 `power-monitor` 做了一整套复测（拔电/插电、
> 负载、睡眠、重启、切档位），把行为从「有概率」拆成了确定规律。本文按时间顺序记录，
> 第七阶段是复测结论，它会修正前面几个阶段里的临时假设。

---

## 第一阶段：先确认「谁在管性能释放」

### 1. 硬件与守护进程盘点

```bash
$ uname -r
7.3.6-arch1-1
$ cat /sys/class/dmi/id/product_name /sys/class/dmi/id/product_version
ThinkBook 16 G7+ IAH
21TL
$ cat /sys/firmware/acpi/platform_profile
performance
$ cat /sys/firmware/acpi/platform_profile_choices
low-power balanced performance
```

电源相关服务只有 `tlp.service`（oneshot）、`tlp-pd.service`、`upower.service`，装了
`tlp 1.11.0`、`tlp-pd`、`tlp-rdw`，没有 power-profiles-daemon、tuned、thermald。

内核模块里与本题相关的有 `intel_rapl_msr`、`rapl`、`processor_thermal_*`、
`ideapad_laptop`、`intel_pmc_core`。

> 后来才确认：`rapl` 模块其实是 perf 的 RAPL PMU（能量计数器），不是 powercap 那个；
> powercap 的两个域分别由 `intel_rapl_msr` 和 `processor_thermal_rapl` 注册（见第五阶段）。

### 2. TLP 1.11 的「档位」模型

TLP 1.11 把配置组织成 profile（PRF/BAL/SAV），默认 AC→PRF、BAT→BAL，
`run.conf` 里还能看到：

```text
TLP_ENABLE="1"
TLP_AUTO_SWITCH="2"
TLP_PROFILE_AC="PRF"
TLP_PROFILE_BAT="BAL"
PLATFORM_PROFILE_ON_PRF="balanced-performance performance"
PLATFORM_PROFILE_ON_BAL="balanced"
PLATFORM_PROFILE_ON_SAV="low-power cool quiet"
CPU_ENERGY_PERF_POLICY_ON_PRF="balance_performance"
```

读 `/usr/share/tlp/tlp-func-base` 确认了它的行为模型：

- 运行状态存在 `/run/tlp/last_pwr`，格式是 `<profile 编码> <电源编码>`，比如 `0 0` 就是 PRF/AC；
- udev 规则在电源变化时调 `/usr/bin/tlp auto %k`：

  ```text
  ACTION=="change", SUBSYSTEM=="power_supply", ENV{POWER_SUPPLY_TYPE}=="Mains", RUN+="/usr/bin/tlp auto %k"
  ```

- `tlp auto` 里只有 `has_power_profile_changed` 为真才调用 `apply_common_settings`；
  `resume` 路径不判断，无条件重新应用；
- `set_platform_profile()` 写 `/sys/firmware/acpi/platform_profile`，而且**只写一次、不读回、不重试**，
  写失败只打一条 warning。

### 3. 初始假设（后来被证伪）

第一反应是 TLP 这条链路的竞态：拔插时 udev 事件丢了、或者写平台档位时 EC 还没准备好，
于是档位一直停在电池档。对应的修复是一个「重新写 platform_profile」的守护进程。

当时验证了这些：

- 翻 journal（从 9 月起）：没有任何 `set_platform_profile(...).write_error` 之类的 TLP 警告；
- `/run/tlp/last_pwr` 和 `run.conf` 每次都对得上（time 也对得上，比如 AC 插上后几秒内更新）；
- 所以「TLP 写了但失败」没有证据。

### 4. 用户侧分叉确认

问了四个关键问题：

| 问题 | 回答 |
|------|------|
| 故障后怎么恢复？ | 没试过，或不固定 |
| 用什么充电器？ | 联想方口（slim tip） |
| 卡顿范围？ | 整机都卡（CPU 侧特征） |
| 是否与睡眠有关？ | 印象中每次都是睡眠过；手动短拔插不触发 |

---

## 第二阶段：监控脚本里撞见两个 RAPL 域打架

### 5. 意外发现

给还没装的监控脚本做冒烟测试时，CSV 里出现了一个和直接 `cat` 对不上的值：

```text
$ cat /sys/class/powercap/intel-rapl:0/constraint_0_power_limit_uw
85000000
# 监控写出来的是 26000000
```

原因是监控用 `find_domain("package-0")` 取第一个匹配，而按字典序
`intel-rapl-mmio:0` 排在 `intel-rapl:0` 前面，于是它读的是另一个域。把两个域都打出来：

| 域 | name | PL1 | PL2 |
|---|---|---|---|
| `/sys/class/powercap/intel-rapl:0` | package-0 | 85 W | 115 W |
| `/sys/class/powercap/intel-rapl-mmio:0` | package-0 | 26 W | 70 W |
| `/sys/class/powercap/intel-rapl:1` | psys | — | 395 W |

两个 package 域都 `enabled=1`，`constraint_0_max_power_uw` 都是 45 W。

### 6. 先量一次，排除「数值只是摆设」

写了一个 `power-probe.py`：起 16 个 Python 忙循环，持续 10 秒，积分 package 能量计数器：

```text
OS-visible limits: PL1=85W PL2=115W
samples: 20  min=31.1W  median=33.1W  max=37.0W  avg=33.2W
average / PL1 = 0.39
VERDICT: the machine is being held below its OS-visible PL1
         -> the limit comes from the EC/firmware, not from Linux.
```

但 Python 空转不一定能把 85 W 拉满，后面用真实编译负载复测了一次。

### 7. 第一次切档位实验

```sh
echo balanced      > /sys/firmware/acpi/platform_profile; sleep 2
echo performance   > /sys/firmware/acpi/platform_profile; sleep 2
```

结果：MSR 域 PL1/PL2 始终 85/115，**MMIO 域始终 26/70，一点没动**。

---

## 第三阶段：用真实编译负载复现并取证

### 8. 监控增强与运行方式

`power-monitor.py` 改成同时记录 MSR 和 MMIO 两个域（`pl1_mmio`/`pl2_mmio`），
默认每 2 秒采样：AC 状态、平台档位、TLP 状态、EPP、governor、频率、利用率、温度、GPU 频率。

- 沙箱里连不上 user systemd bus，所以运行期先作为会话后台任务；
- 另提供 `tools/monitor/install-user.sh`，让用户在自己终端里装成 user service（无需 root）；
- 日志默认路径按权限自动选：root → `/var/log/power-monitor`，普通用户 → `~/.local/state/power-monitor`；
- 按天 CSV，>2 天自动 gzip、>30 天删除（`--compress-days` / `--keep-days` 可调）。

### 9. 复现：编译 `dux-qt-runtime`

用户提示 `~/repos/upstream/dux-qt-runtime` 编译时能给 CPU 上足够负载。把仓库复制到工作区
（不动原仓库），在副本里配置并 16 线程构建：

```sh
cmake -GNinja -B build -DCMAKE_BUILD_TYPE=RelWithDebInfo \
  -DCMAKE_INSTALL_PREFIX=/usr -DCMAKE_INSTALL_LIBDIR=lib -DDISTRIBUTOR=local
cmake --build build -j "$(nproc)"
```

共 1384 个构建目标，构建到 400+ object 时桌面开始明显卡顿——和用户描述一致。

负载期间的监控数据：

| 项目 | 数值 |
|---|---|
| 平台档位 / TLP 状态 | performance / `0 0` |
| MSR RAPL PL1/PL2 | 85 W / 115 W |
| MMIO RAPL PL1/PL2 | **26 W / 70 W** |
| 利用率 | 99–100% |
| 16 核平均频率 | 1.56–1.96 GHz（平均约 1.77 GHz） |
| 最高单核频率 | 2.3–2.5 GHz |
| TCPU | 60–64 °C |
| GPU 频率 | 1.5–2.35 GHz |

CPU 温度才 60 °C 出头、风扇不狂转，频率却被压到 1.8 GHz，这是「功耗墙」而不是「温度墙」。

构建最终成功，产物 `libdux-qt-runtime.so.0.4.89`。

### 10. 监控里看到 EC 在主动下调

`balanced` 档位空闲时，MMIO 的 PL1 自己在滑：

```text
19:02:45  mmio_pl1=19W
19:02:48  mmio_pl1=15W
19:02:52  mmio_pl1=16W
19:02:55  mmio_pl1=13W
19:02:56  mmio_pl1=12W
```

说明 MMIO 那个值不是静态的，EC/DTT 会管理它；这也解释了后面 unstick 开头看到的 13 W。

---

## 第四阶段：unstick 实验确定「哪个接口能改硬件」

### 11. 脚本与结果

写了个按步骤尝试的脚本，让用户在真实终端里以 root 跑：

```sh
sudo bash tools/diagnose/unstick.sh
```

每一步同时读两个 RAPL 域：

```text
start                acpi PL1/PL2=85/115   mmio PL1/PL2=13/70    profile=performance
== 1) bounce the platform profile: balanced -> performance ==
after profile bounce acpi PL1/PL2=85/115   mmio PL1/PL2=26/70    profile=performance
== 2) write PL1/PL2 through the ACPI RAPL domain ==
  PL1 write accepted / PL2 write accepted
after ACPI write     acpi PL1/PL2=85/115   mmio PL1/PL2=26/70
== 3) write PL1/PL2 through the MMIO domain ==
  PL1 write accepted / PL2 write accepted
after MMIO write     acpi PL1/PL2=85/115   mmio PL1/PL2=85/115
```

（脚本里把 `intel-rapl:0` 标成了 ACPI，是早期误称；它是 MSR 接口。）

结论：

- 切平台档位：MMIO 从 13 W 升到 26 W，但**到不了 85 W**；
- 写 MSR RAPL 域：写入被接受，但**对 MMIO 完全没有影响**；
- 写 MMIO RAPL 域：**直接变成 85/115，并且保持住了**。

### 12. 一个测量坑

第 4 步的频率只有 1.1 GHz，查监控发现那 5 秒 `util` 只有 8–15%——脚本里的
`openssl speed -multi 16 -seconds 5 aes-256-gcm` 没有真正产生负载（少了 `-evp`，
openssl 直接退出，错误又被重定向掉了）。改用 16 个 Python 忙循环复测：

```text
19:03:49  avg=3526MHz max=4446MHz  mmioPL1=85W
19:03:52  avg=3431MHz max=4275MHz  mmioPL1=85W
19:03:56  avg=3331MHz max=4047MHz  mmioPL1=85W
19:03:58  avg=3248MHz max=4088MHz  mmioPL1=85W
```

全核 3.3–3.5 GHz、最高 4.5 GHz，MMIO 稳定 85 W。**修复生效，确认。**

---

## 第五阶段：搞清「为什么两个域会不一致」

### 13. 查这两个域分别由谁注册

```text
$ readlink -f /sys/class/powercap/intel-rapl-mmio:0/device/driver
/sys/bus/pci/drivers/proc_thermal_pci

$ lspci -nnk -s 00:04.0
00:04.0 Signal processing controller: Intel Corporation Core Ultra 200H/200V Series
        Processors Dynamic Tuning Technology (DTT) [8086:7d03] (rev 05)
        Kernel driver in use: proc_thermal_pci
```

内核源码也印证了：

- `drivers/powercap/intel_rapl_msr.c`：通过 MSR 读写的经典 RAPL，注册 control type `intel-rapl`，
  提供 `package/core/uncore/psys` 域。模块描述是「Driver for Intel RAPL control via MSR interface」。
- `drivers/thermal/intel/int340x_thermal/processor_thermal_rapl.c`：通过 MMIO 读写的 RAPL，
  `proc_thermal_rapl_add()` 注册 control type `intel-rapl-mmio`，寄存器在处理器热管理设备的
  MMIO 窗口（`mmio_base + 0x5938/0x59a0` 等），由 DTT 的 `proc_thermal_pci` 驱动带起来。
- `rapl` 模块（`arch/x86/events/rapl.ko`）只是 perf 的 RAPL PMU，和 powercap 无关。
- 开机日志 `intel_rapl_common: Found RAPL domain package` 出现两次，正是 MSR 和 MMIO 各一次。

### 14. 结论：两套独立寄存器、两个写入者

| | `intel-rapl:0` | `intel-rapl-mmio:0` |
|---|---|---|
| 接口 | MSR（CPU 指令） | MMIO（DTT 设备内存映射窗口） |
| 驱动 | `intel_rapl_msr` | `processor_thermal_rapl`（DTT 栈） |
| 谁在写 | BIOS 开机初始化；之后 Linux/TLP 不动 RAPL，所以一直停在 85/115 | **平台固件（EC / DTT）** 按电源状态、档位、温度、负载动态修改；Linux 也能写 |
| 故障时值 | 85 / 115 W | 12–26 / 70 W（具体见第七阶段） |

### 15. 旁证（同代平台 / 其他机型）

- `erpalma/throttled#429`：ThinkPad E14 Gen 7，Core Ultra 7 255H（同为 Arrow Lake-H），
  报告「持续功耗掉到 ~26–28 W」，MSR 与 MMIO 两个域数值不同，并注明
  **firmware 会在核心温度到 ~80 °C 时把 MMIO 上限压回去**。
- Debian bug #1022543：ThinkPad T490 上 `intel-rapl-mmio` 的长期上限是 5 W/10 W，
  用户手写到 25 W 后 **EC 过一会儿会改回 5 W**。
- CodeCarbon 文档：`intel-rapl` 是 MSR 接口、`intel-rapl-mmio` 是较新的 MMIO 接口，
  同一个域可能两个接口都出现。

---

## 第六阶段：修复与验证

### 16. powerguard 重写

第一版（重写 platform_profile）作废，改成针对真正卡住的 MMIO 域：

- 插电（AC online 0→1）或 resume（两次采样间隔 > 5 秒）后等 2 秒；
- 比较 MSR 域给出的政策值（85/115 W）和 MMIO 域实际值；
- 若 MMIO 低于政策值，把政策值写进 MMIO，写完读回校验并打日志；
- 电池下什么都不做（避免和 EC 正常的动态调节打架）。

### 17. 用假 sysfs 树做逻辑测试

```sh
POWERGUARD_ROOT=$FAKE python3 powerguard.py --check   # behind=True，退出码 1
POWERGUARD_ROOT=$FAKE python3 powerguard.py --once    # lifted: 0=85W 1=115W
POWERGUARD_ROOT=$FAKE python3 powerguard.py --check   # behind=False，退出码 0
# 切到电池后再 --once：on battery, nothing to do；MMIO 保持 13W 不动
```

### 18. 产物

- `tools/monitor/power-monitor.py`、`tools/monitor/install-user.sh`、`tools/monitor/install.sh`
- `tools/diagnose/power-diag.sh`、`tools/diagnose/power-probe.py`、`tools/diagnose/unstick.sh`
- `powerguard/powerguard.py`、`powerguard/powerguard.service`、install/uninstall
- `README.md`

---

## 第七阶段：复测——把「有概率」拆成确定规律

用户带着后台监控（`tools/monitor/install-user.sh` 装成 user service，数据在
`~/.local/state/power-monitor/`）从 19:21 跑到 21:13，共 2274 条样本、events.log 记录了
全部拔电/插电/睡眠/重启/切档位事件。这轮数据推翻了「睡眠后恢复流程漏了一步」这个说法，
把行为精确成了下面几条。

### 19. 电池下：MMIO 动态调节

- 空闲：~12–13 W（拔电后约 4–6 秒从 85 W 掉下来：19:38:22 拔电→15,13,13,12；
  20:51:35 拔电→14,13,12）；
- 满载（build）：从 12 W 逐渐爬到 ~23–26 W（20:38–20:40：14→17→20→21→22→23→24→25→26，
  约 30–80 秒），然后随负载在 22–26 W 间浮动；
- 撤载后几秒回落到 12–13 W；
- 统计：`util ≥ 95%` 时 MMIO 平均 23.3 W（n=307），`util ≤ 10%` 时平均 13.4 W（n=511）；
- PL2 固定 70 W。

### 20. AC 下：MMIO 被冻结（新的核心结论）

按 AC 区间切开看，**每个 AC 段内 MMIO 值完全不变**（18 段里只有跨重启的那段变了）：

- 20:10:54–20:16:30 这段，利用率 4%→100% 来回跳，MMIO 始终 12 W；
- 21:05:20–21:05:55，`util` 到 100%，MMIO 始终 12 W；
- 20:48:17–20:51:33，AC 且 MMIO=85 W，100% 负载时全核平均 2.9 GHz（正常）；
- AC 下把档位切到 balanced 再切回 performance（21:08:19 / 21:08:29），MMIO 始终 26 W，
  EPP 从 `balance_performance` 变成 `balance_power` 也不影响它；
- MSR 域（85/115）全程没变过。

**插电瞬间被冻结在哪个值**，就是当时电池动态值附近（实测 12 / 21 / 24 / 26 W），
有时插电瞬间会跳到 26 W。实测的插电事件：

| 插电时间 | 插电前（电池）MMIO | 插电后（锁住） |
|---|---|---|
| 20:01:43 | 12 W | 12 W |
| 20:32:43 | 12 W | 26 W |
| 21:00:03（睡眠中插电后唤醒） | 24 W | 24 W |
| 21:03:34（唤醒后插电） | 12 W | 12 W |
| 21:06:19 | 23 W | 26 W |
| 21:07:09 | 13 W | 12 W |
| 21:07:27 | 20 W | 21 W |
| 21:08:15 | 24 W | 26 W |

### 21. 重启能恢复，但只是临时的

- 20:24:18 重启 → MMIO 85 W；20:48:10 重启 → 85 W（用户随后测到 btop 65 W+ 的 baseline）；
- 一旦拔电再插回，又会锁在低位；所以「重启恢复」只是 BIOS 上电重新初始化了一次 85 W。

### 22. 睡眠的角色

睡眠本身不改变 MMIO：

- AC 上睡眠：20:26:26 睡（85 W）→ 20:31:29 醒，仍 85 W；
- 睡眠中插电：20:58:03 睡（电池 24 W）→ 睡眠中插电 → 21:00:02 醒，AC=1，MMIO 锁在 24 W；
- 唤醒后插电：21:01:58 睡（电池 12 W）→ 21:03:27 醒 → 21:03:34 插电，锁在 12 W；
- 唤醒后拔电 >5 秒再插回：20:31:30 拔电 → 20:32:43 插回，锁在 26 W。

所以「每次都睡眠过」其实是因为睡眠让机器在电池态待得够久，MMIO 已经落到 12–13 W；
真正决定会不会坏的，是**插电那一刻 MMIO 在哪个值**。

### 23. 频率和 MMIO 的对应（AC 下，util ≥ 90%）

| MMIO PL1 | 16 核平均频率 | 样本 |
|---|---|---|
| 12 W | ~0.94 GHz | 49 |
| 21 W | ~1.72 GHz | 15 |
| 24 W | ~1.83 GHz | 28 |
| 26 W | ~1.85 GHz | 67 |
| 85 W | ~2.9 GHz（build；忙循环测到 3.4 GHz） | 39 |

### 24. 这轮复测对旧结论的修正

| 旧说法（11-30） | 复测后（12-23） |
|---|---|
| 睡眠后插电、EC 恢复流程漏做一步，MMIO 留在 26 W | AC 下固件根本不更新 MMIO，把它冻结在电池动态值（12–26 W）；睡眠不是原因 |
| 故障值固定 26 W/70 W | 12–26 W/70 W 都可能，取决于插电瞬间 |
| 「有概率」因为时序随机 | 「概率」来自插电瞬间 MMIO 停在哪个值；快速拔插可能还没掉下去 |
| 写 MMIO 85 W 能保持 | 复测确认：19:03 写入到 19:38 拔电一直保持，没被 EC 改回 |

---

## 踩坑记录

| 坑 | 现象 | 解决 |
|----|------|------|
| 沙箱只读 `/` | 无法写 sysfs、无法直接装服务 | 需要 root 的动作写成脚本，交给用户在真实终端跑 |
| `danger-full-access` 提权被拒 | 无法装系统服务、读 RAPL 能量计数器 | 用普通用户能跑的部分（档位、两个 RAPL 域、频率）继续取证 |
| 沙箱连不上 user systemd bus | `systemd-run --user` 报 `Failed to connect to user scope bus` | 监控改为会话内后台任务；另提供 `install-user.sh` 让用户自己装 |
| `/tmp` 每次调用互相隔离 | 上一轮放 `/tmp` 的文件下一轮读不到 | 中间产物统一放工作区 |
| `find_domain("package-0")` 排序问题 | 监控读到的是 `intel-rapl-mmio` 而不是 `intel-rapl`，一开始以为 PL1 是 26 W | 显式区分两个域，同时记录 |
| `energy_uj` 仅 root 可读 | 非 root 跑监控时 `pkg_w` 列是空的 | 用频率/利用率/两个域的 PL 值推断，功耗交给 root 脚本 |
| `openssl speed … aes-256-gcm` 没负载 | 「写 85 W 后还是 1.1 GHz」的假象，实际那 5 秒几乎空闲 | 改用 16 个 Python 忙循环复测 |
| 一开始把问题归因于 TLP 单次写 platform profile | 写出来的修复打完没效果 | 用切换档位实验证伪，转向 RAPL 域 |
| 一开始把 `intel-rapl:0` 叫成「ACPI RAPL」 | 报告里的术语不准确 | 查内核源码确认它是 `intel_rapl_msr` 的 MSR 接口；MMIO 域在 DTT 的 `proc_thermal_pci` 上 |
| `constraint_0_max_power_uw`=45 W 却没有限制 85 W 的写入 | 两个域都有这个矛盾 | 记录为遗留问题，不影响修复 |
| 监控默认目录写 `/var/log` | 普通用户无权限 | 默认按 EUID：root→`/var/log/power-monitor`，用户→`~/.local/state/power-monitor`（XDG），`--outdir`/`POWER_MONITOR_DIR` 可覆盖 |
| 重跑 install 脚本不加载新代码 | 服务已在运行时 `enable --now` 的 start 是空操作 | 脚本改为 `enable` + `restart` |
| 误以为写 `85 W` 后一直是 85 | 故障态下 MMIO 可能随时被 AC 事件重置 | 以复测为准：AC 下冻结，重启/手写才能回 85 |

---

## 名词速查

| 缩写/名词 | 含义 |
|---|---|
| **RAPL** | Running Average Power Limit，Intel 的运行时平均功耗管理/能耗计量技术 |
| **MSR** | Model-Specific Register，CPU 内的型号相关寄存器；本机 `intel-rapl:0` 走它 |
| **MMIO** | Memory-Mapped I/O，内存映射 I/O；本机 `intel-rapl-mmio:0` 走 DTT 设备的 MMIO 窗口 |
| **PL1/PL2/PL4** | 长期/短时/峰值功耗上限，对应 `constraint_0/1/2`（`long_term`/`short_term`/`peak_power`） |
| **package / core / uncore / psys** | RAPL 的域：CPU 封装 / 核心 / 核外 / 整平台功耗 |
| **EPP** | Energy Performance Preference，给硬件调频器的性能-节能偏好提示 |
| **HWP** | Hardware P-States（Speed Shift），Intel 硬件自主调频 |
| **intel_pstate** | Intel CPU 调频驱动；本机 governor=`powersave` 在它下面只表示按需升频 |
| **platform_profile** | `/sys/firmware/acpi/platform_profile`，平台性能档位（low-power/balanced/performance） |
| **`_DSM`** | ACPI Device Specific Method，`ideapad_laptop` 通过它访问 EC |
| **EC** | Embedded Controller，笔记本嵌入式控制器，管电源/电池/风扇/档位 |
| **DTT / DPTF** | Intel Dynamic Tuning Technology / 旧称 Dynamic Platform and Thermal Framework，平台级功耗热管理 |
| **s2idle** | suspend-to-idle，现代待机 |
| **udev / uevent** | 用户态设备管理及其事件机制 |
| **TLP** | Linux Advanced Power Management，本机电源管理守护；profile 为 PRF/BAL/SAV |
| **tlp-pd** | TLP 的可选守护，提供 power-profiles-daemon 的 D-Bus API（只管档位，不管 RAPL） |
| **`/run/tlp/last_pwr`** | TLP 记录的上次档位与电源状态，`0 0` = PRF/AC |
| **slim tip** | 联想方口充电器（本机用 ACAD 供电，不是 USB-C PD） |
| **throttling / 功耗墙** | 受功耗上限限制而降频；本机是功耗墙，不是温度墙 |
| **powercap** | Linux 子系统，统一暴露功耗上限 sysfs（`/sys/class/powercap/`） |

---

## 结论

| 项目 | 结论 |
|------|------|
| 真正的瓶颈 | MMIO RAPL（`intel-rapl-mmio:0`）的 package 功耗上限；AC 下被固件冻结在电池动态值（12–26 W） |
| 为什么两个域不一致 | 两套独立寄存器：`intel-rapl:0` 是 MSR（BIOS/OS 政策值 85 W），`intel-rapl-mmio:0` 是 DTT 设备的 MMIO（固件管理、实际生效） |
| 电池 / AC 行为 | 电池：动态 12–26 W，随负载起落；AC：冻结，不随负载、档位、EPP 变化 |
| 为什么概率性 | 插电瞬间 MMIO 停在哪个值；拔电后 4–6 秒已掉到 12–15 W，快速拔插可能来不及掉 |
| 为什么和睡眠有关 | 睡眠让机器在电池态待久、MMIO 落到 12–13 W；睡眠本身不改变 MMIO |
| 为什么常规手段无效 | 平台档位、TLP、EPP 都不写 RAPL；写 MSR 域也不影响 MMIO；只有写 MMIO 或重启（BIOS 初始化）有效 |
| 双域分叉的直接证据 | AC 段内 MMIO 恒定、电池段内随负载变化；AC 下 balanced↔performance 切换 MMIO 不变（恒 26 W） |
| 修复接口 | 写 `/sys/class/powercap/intel-rapl-mmio:0/constraint_{0,1}_power_limit_uw` |
| 修复效果 | 全核 0.9–1.85 GHz → 2.9–3.4 GHz（最高 4.5 GHz），立即且保持 |
| 修复持续性 | 现在由 `powerguard` 在插电/resume 时自动写回；EC 侧彻底修复需要固件/内核更新 |
| 未解 | 固件为什么在 AC 下不再动态调节、为什么 AC 政策只在开机写一次；`max_power_uw`=45 W 的来源；是否应报 Lenovo/内核 |
