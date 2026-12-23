# power-monitor

只读取证采集器：每 2 秒记录一次「决定性能释放的状态」，用来在故障复现时回查。
不改任何系统状态。

## 安装

```sh
# 系统级，需要 root，日志 /var/log/power-monitor
sudo ./install.sh

# 用户级，不需要 root，日志 ~/.local/state/power-monitor
./install-user.sh
```

卸载对应执行 `uninstall.sh`（用户级服务需手动 `systemctl --user disable --now
power-monitor` 并删除 `~/.local/bin/power-monitor` 和 unit）。

## 日志放哪里

| 运行方式 | 默认目录 | 说明 |
|---|---|---|
| root / 系统服务 | `/var/log/power-monitor` | unit 里用 `LogsDirectory=power-monitor` 让 systemd 创建，权限 0750 |
| 普通用户 | `$XDG_STATE_HOME/power-monitor`，未设置时 `~/.local/state/power-monitor` | XDG Base Directory 规范里 `XDG_STATE_HOME` 就是放用户日志/历史数据的 |
| 显式指定 | `--outdir <dir>` 或 `POWER_MONITOR_DIR` | 优先级最高 |

为什么不是直接放 `~/` 根目录：`~/.local/state` 是 XDG 规范给「用户状态数据（日志、历史等）」
的标准位置，不污染 home 根目录，也能被 `~/.config`、`~/.cache` 等规范区隔开。
系统服务的日志则应归 `/var/log`，由 systemd/日志轮转管理，而不是塞进 root 的 home。

## 空间与权限

- 每次采样一行，约 200 字节；2 秒间隔约 8 MB/天，30 天约 250 MB，所以有自动轮转：
  - 超过 `--compress-days`（默认 2 天）的 CSV 会 gzip（大约缩小 10 倍）
  - 超过 `--keep-days`（默认 30 天）的样本文件删除
  - 启动时和之后每小时检查一次
- 目录 0750，新建的 CSV 文件 0640
- `events.log` 通过 stdout/stderr 同时进 journald（由 unit 的 `StandardOutput=journal`）

## 用法

```sh
power-monitor                         # 守护进程（默认间隔 2s）
power-monitor --interval 1            # 自定义间隔
power-monitor --outdir /tmp/pm        # 自定义目录
power-monitor --keep-days 14          # 调整保留天数
power-monitor status                  # 当前快照
power-monitor mark "卡了"              # 打标记
power-monitor report --hours 24       # 汇总：变化、可疑窗口、标记、睡眠间隔
```

也可以直接跑脚本而不安装：

```sh
python3 power-monitor.py --outdir ~/.local/state/power-monitor
```

## 输出

- `monitor-YYYY-MM-DD.csv` / `.csv.gz`：每次采样一行，字段见 `power-monitor.py` 的 `FIELDS`
- `events.log`：`START` / `CHANGE` / `SUSPEND/RESUME` / `MARK` / `STOP`

## 注意

- `energy_uj` 仅 root 可读 → 非 root 运行时 `pkg_w` / `psys_w` 为空，其余字段正常
- 采样只读；修改寄存器的是上层工具（`powerguard/powerguard.py`）
