# thinkbook-16-g7-plus-iah-rapl-power-limit-research

ThinkBook 16 G7+ IAH（21TL，Core Ultra 9 285H）在 Linux 下「插电后性能释放卡在电池档」的
排查记录、取证工具与修复守护。

- **现象**：插电中拔掉电源、用一段时间（常伴睡眠）再插回，整机明显卡顿
  （鼠标/窗口/打字延迟，Wallpaper Engine 壁纸动画最明显）。
- **根因**：AC 供电时 Intel DTT / Lenovo EC **不再更新 MMIO RAPL 上限**，把它冻结在电池
  动态调节的最后一个值（约 12–26 W）；OS 侧 MSR 域仍是 85/115 W，平台档位、TLP、EPP
  都不反映这个值，所以常规手段全无效。
- **修复**：插电 / resume 后把 MSR 政策值（85/115 W）写回 MMIO 域；重启只能临时恢复
  （BIOS 上电初始化 85 W）。用户态兜底即本仓库的 `powerguard`。
- **根治**：需要 Lenovo EC/BIOS 或内核侧更新（见 `docs/report.md` 的「遗留问题」）。

## 目录

```text
docs/
  report.md              根因 / 证据 / 方案 / 名词解释（先看这个）
  diagnose-process.md     完整排查过程（按时间顺序）
powerguard/              修复守护（Python + systemd + pacman 打包）
tools/
  monitor/               只读取证采集器 power-monitor（CSV + events）
  diagnose/              诊断脚本（快照 / 功耗探测 / unstick 实验）
```

## 快速开始

**立即恢复**（当前 AC 下被锁在低位时）：

```sh
sudo sh -c 'echo 85000000  > /sys/class/powercap/intel-rapl-mmio:0/constraint_0_power_limit_uw'
sudo sh -c 'echo 115000000 > /sys/class/powercap/intel-rapl-mmio:0/constraint_1_power_limit_uw'
```

**安装修复守护**（Arch，pacman 包 `thinkbook-rapl-powerguard`）：

```sh
cd powerguard && makepkg -si
sudo systemctl enable --now thinkbook-rapl-powerguard.service
```

其它发行版/手动安装：`sudo bash powerguard/install.sh`（详见 `powerguard/README.md`）。

AUR 上也有一个名为 `powerguard` 的包，但那是无关的电源键确认对话框；本项目的包名是
`thinkbook-rapl-powerguard`，服务名是 `thinkbook-rapl-powerguard.service`，可执行文件是
`tbrapl-powerguard`。

**后台取证**（普通用户即可，无需 root）：

```sh
cd tools/monitor && ./install-user.sh     # 日志到 ~/.local/state/power-monitor
power-monitor status                       # 当前快照
power-monitor mark "卡了"                   # 打标记
power-monitor report --hours 24            # 汇总
```

日志目录：普通用户默认 `$XDG_STATE_HOME/power-monitor`（`~/.local/state/power-monitor`），
root/系统服务默认 `/var/log/power-monitor`，`--outdir` 或 `POWER_MONITOR_DIR` 可覆盖。

**诊断脚本**：

```sh
tools/diagnose/power-diag.sh          # 一次性快照
sudo tools/diagnose/unstick.sh        # 依次尝试各种恢复手段并打印每步结果
sudo python3 tools/diagnose/power-probe.py   # 实测 RAPL 整机功耗
```

## 复测结论（2026-12-23，2274 条样本）

| 状态 | MMIO PL1 | PL2 |
|---|---|---|
| 电池 | **动态** 12–26 W（空闲 ~12–13 W，满载 build 约 23–26 W） | 70 W |
| AC | **冻结**在插电瞬间的电池值（12–26 W，偶尔跳 26 W），不随负载/档位变 | 70 W |
| BIOS 上电 / 手写 MMIO | 85 W | 115 W |

- MSR 域全天 85/115 W，TLP / 平台档位 / EPP 都不写 RAPL。
- 频率对照（AC，util≥90%）：MMIO 12 W→~0.94 GHz，21 W→~1.72 GHz，24 W→~1.83 GHz，
  26 W→~1.85 GHz，85 W→~2.9 GHz（忙循环 3.4 GHz）。
- 详细时间线、三条睡眠场景、实验脚本与旁证见 `docs/report.md` 和
  `docs/diagnose-process.md`。

## 参考

- 内核驱动：[intel_rapl_msr.c](https://github.com/torvalds/linux/blob/master/drivers/powercap/intel_rapl_msr.c)（MSR，`intel-rapl`）、
  [processor_thermal_rapl.c](https://github.com/torvalds/linux/blob/master/drivers/thermal/intel/int340x_thermal/processor_thermal_rapl.c)（MMIO，`intel-rapl-mmio`）
- 同代平台旁证：[erpalma/throttled#429](https://github.com/erpalma/throttled/issues/429)
- EC 改回 MMIO 上限的旧例：[Debian bug #1022543](https://bugs.debian.org/cgi-bin/bugreport.cgi?bug=1022543)

## 贡献者

- **Kiraterin**（人类）：提出问题、提供机器与环境、在真机上做测试与复现、执行 root 级实验
- **DeepSeek**（AI）：调研、分析、工具与文档、打包与提交

详见 [`AUTHORS.md`](AUTHORS.md)。

## License

MIT（见 `LICENSE`）。
