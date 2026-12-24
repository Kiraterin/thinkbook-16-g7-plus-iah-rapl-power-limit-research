# powerguard

修复守护：AC 插入 / resume 后检查 MMIO RAPL 的 package 功耗上限是否低于 MSR 域给出的 AC 政策值
（本机 85/115 W）；若低于就写回，并读回校验。电池下不动作（EC 会正常动态下调）。

根因与复测数据见仓库的 `docs/report.md` 与 `docs/diagnose-process.md`。

## 行为

- 触发：AC 插入（0→1）、resume、以及守护进程启动时；
- 等待 2 秒让 TLP / EC 稳定后再检查；
- 比较 `/sys/class/powercap/intel-rapl:0`（政策）与 `/sys/class/powercap/intel-rapl-mmio:0`（实际）；
- 若 MMIO 低于政策，写入政策值（PL1/PL2），读回校验，失败重试；
- 电池下什么都不做；
- 每次动作写 journal（`journalctl -u thinkbook-rapl-powerguard.service`）。

## 安装

Arch（本目录自带 PKGBUILD，包名 `thinkbook-rapl-powerguard`）：

```sh
cd powerguard && makepkg -si
sudo systemctl enable --now thinkbook-rapl-powerguard.service
```

其它发行版（手动安装到 `/usr/bin/powerguard` 与
`/usr/lib/systemd/system/thinkbook-rapl-powerguard.service`）：

```sh
sudo bash install.sh
```

卸载：`sudo pacman -R thinkbook-rapl-powerguard`（Arch）或 `sudo bash uninstall.sh`（手动安装）。

## 手动检查

```sh
powerguard --check    # 打印当前两个域的值与是否落后
powerguard --once     # 立即执行一次检查/修复
```

## 注意

- 写 sysfs 需要 root，因此以 systemd 系统服务运行；
- 只在 AC 时动作，避免覆盖 EC 在电池下的正常动态调节；
- 目标值取自 MSR 域，跨机型不需要硬编码数字（但仅对存在这两个 RAPL 域的平台有意义）；
- AUR 上的 `powerguard` 是无关的电源键确认对话框；本项目包名是 `thinkbook-rapl-powerguard`，
  服务名是 `thinkbook-rapl-powerguard.service`。两者命令行同名，若同时安装请注意
  `/usr/local/bin/powerguard` 会优先于 `/usr/bin/powerguard`；本守护的 systemd 服务使用绝对路径，
  不受此影响。
