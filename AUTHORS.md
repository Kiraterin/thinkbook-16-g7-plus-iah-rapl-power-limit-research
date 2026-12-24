# Authors / 贡献者

本仓库由 **Kiraterin** 提出并实测，由 **DeepSeek（AI）** 完成调研、工具与文档。
两者分工不同，不属于同一类，特此分别列出。

## Kiraterin（人类）

- 提出并描述问题：插电模式下拔电使用一段时间（途中睡眠）再插回，有概率整机卡顿。
- 提供机器与环境：ThinkBook 16 G7+ IAH（21TL）/ Arch Linux / TLP / 联想方口充电器。
- 在真机上执行测试：拔电/插电、睡眠（含睡眠中插电、唤醒后插电、唤醒后拔电再插）、
  重启、切换平台档位、`dux-qt-runtime` 编译负载，并在监控日志中用 `power-monitor mark` 留下 MARK。
- 执行需要 root 的 `tools/diagnose/unstick.sh` 实验与监控服务的安装/启用。
- 维护环境与签名设置（SSH signing），并按需批准系统级操作。
- 给出测试方案与现场观察（例如 btop 65 W+ baseline、AC 下切档位 MMIO 不变的发现）。

## DeepSeek（AI）

- 调研：阅读 TLP、内核 RAPL 驱动（`intel_rapl_msr`、`processor_thermal_rapl`）与
  ACPI/DTT 相关资料，分析 journal、监控 CSV 与事件日志。
- 定位：发现并确认 `intel-rapl:0`（MSR）与 `intel-rapl-mmio:0`（MMIO，DTT 设备）两个功耗域
  以及各自所属的驱动/设备；设计并执行判定性实验，得出 AC 锁定 / 电池动态 / 重启恢复的模型。
- 工具：`tools/monitor/`（只读取证采集器）、`tools/diagnose/`（快照/功耗探测/unstick）、
  `powerguard/`（修复守护、systemd 单元、安装脚本、PKGBUILD）。
- 文档：`docs/report.md`、`docs/diagnose-process.md`、`README.md`、`tools/monitor/README.md`、
  `powerguard/README.md`。
- 打包：构建并安装 `thinkbook-rapl-powerguard` 的 pacman 包。
- git：初始化仓库、整理目录、`.gitignore`、签名提交。
