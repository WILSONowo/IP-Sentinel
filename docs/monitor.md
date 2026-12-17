# IP-Sentinel 出口监测指南

建议先从一条已知双栈线路和一条中转线路开始，连续观察 72 小时。只有监测会自动运行。程序不会申请 Google 定位权限、模拟地理位置、提交纠错、登录 Google、修改路由或调整面板。原版养护程序独立保留，监测模式不会自动调用它。旧版在线安装器可能拉取其他仓库的程序并修改系统服务，默认已拦截。

## 从本机运行

使用 Python 3.10 以上版本、curl 7.88+ 和受信任的本机 Mihomo 可执行文件。直连模式不需要 Mihomo。Linux 指定网卡或地址时还需要 Bash、iproute2、awk、cksum。以下命令在项目根目录运行。

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
New-Item -ItemType Directory -Force local
Copy-Item deploy/subscription.example.json local/config.json
```

编辑 local/config.json，填入现有完整订阅 YAML 的路径、内核路径和节点名。路径按启动目录解释，Windows 可以使用正斜杠。配置默认存到与配置文件同目录的 state/。配置包含路径或部署信息，请把它和报告都留在 Git 忽略的 local/ 下。

```json
{
  "subscription": {
    "file": "local/profile.yaml",
    "mihomo": "D:/Apps/mihomo.exe",
    "interface": "Ethernet"
  },
  "targets": [
    {"proxy": "Tokyo 01", "expected": "JP"},
    {"pattern": "Relay West(?:-v6)?", "expected": "US"}
  ]
}
```

- `interface` 可省略，指定时仅约束临时内核到入口的第一跳。系统 TUN、服务端分流和其他网络策略仍可能影响路径。
- `proxy` 精确匹配，`pattern` 使用 Python 正则全文匹配。国家用大写 ISO 两位码，按最终落地填写。可给单条线路设稳定的 `name` 作为历史标识。同一名称和请求族不可重复。
- 仅导入当前 TCP VLESS/REALITY 和原生 Shadowsocks 的必要字段。服务器须为公网 IP。禁用插件、额外拨号代理和跳过证书验证，不导入订阅的 TUN、规则、管理端口、脚本或远程提供器。需要服务端完成中转。客户端多级代理和域名入口暂不支持。
- 要按轮更新订阅，用 `"url_env":"SENTINEL_SUB_URL"` 替换 `file`，由环境变量提供最终 HTTPS 链接。禁止重定向，限制 8 MB。使用明确信任的来源及受限本地账号。
- 每条线路启动临时 Mihomo 进程。仅在回环地址随机端口监听，使用一次性认证。启动后移除配置，结束时回收进程。不需要 FlClash 控制接口，禁止将这些端口转发到公网。
- 订阅模式默认依次测 `["4","6","auto"]`，也可在单条目标设置 `families`。强制协议族经同一代理向 dns.google 请求 A/AAAA，再用 HTTPS CONNECT 指定该族的目标 IP 并保留 TLS 主机名。auto 由代理解析。失败时不回退直连。回显 IP 来自 Cloudflare，无法证明不同目的地全都使用同一公网地址。

```powershell
.venv\Scripts\python.exe -X utf8 -m sentinel plan local/config.json
.venv\Scripts\python.exe -X utf8 -m sentinel run local/config.json --only "Tokyo 01"
.venv\Scripts\python.exe -X utf8 -m sentinel run local/config.json
.venv\Scripts\python.exe -X utf8 -m sentinel report local/config.json --json
.venv\Scripts\python.exe -X utf8 -m sentinel compare local/config.json
.venv\Scripts\python.exe -X utf8 -m sentinel alerts local/config.json
.venv\Scripts\python.exe -X utf8 -m sentinel watch local/config.json
```

plan 校验清单，配置了在线来源会读取它，不启动代理。run 单轮运行，watch 按间隔执行，Ctrl+C 停止。plan、run 和 watch 都能重复指定 --only。修改主配置后重新启动 watch。每轮重新读取订阅和可选面板数据。单个状态目录只允许一个写入实例。

run 返回 0 表示所选地区均符合预期，1 表示有漂移、冲突、未取得充分证据或入口不匹配，2 表示配置或运行失败。Gemini 和 YouTube 作为独立信号，不影响地区退出码。plan 遇到被面板过滤的入口返回 1。

## 查看结果

打开 state/index.html 查看本地静态报告。刷新浏览器可查看最新一次检测。时间统一为 UTC。report 默认读取各线路最新结果，`--day 2026-01-01` 可查当日所有轮次。compare 按线路、请求族、回显出口及预期国家分别汇总相邻两个 72 小时窗口。初期缺失样本显示为空。任何前后差异都需要排除换 IP、网络状态、产品策略等影响，不能据此计算纠偏成功率。

| 结果 | 含义 |
| --- | --- |
| match / drift | Google 条款和 Play 的国家一致，分别表示符合或偏离预期 |
| conflict / unknown | 两项冲突，或者出口、地区证据不足 |
| wrong_exit | 回显协议族或预期公网地址不符，停止本次检测 |
| challenge | 遇到验证码或限流，停止该线路后续探测，立即告警并进入冷却 |
| panel_mismatch | 订阅入口未在启用且可见的面板 Host 中找到 |
| listener_error / binding_or_transport_error | 独立内核启动失败，或绑定、传输失败 |

条款读取英文 Country version，Play 只读取页脚。请求传输失败时条款、Play、Gemini 最多重试一次，Play 改查同站较小的应用详情页。未解析出的国家保持未知。YouTube 首页与 Premium 分别记录地区参数。Gemini 的 reachable 仅说明未登录网页可达，restricted 表示观察到明确地区提示。http、transport、unrecognized 分别表示 HTTP 非成功状态、传输失败和页面无法判读。需要账号权益或模型功能时另行验证。可通过 [Google IP 纠错入口](https://support.google.com/websearch/workflow/9308722) 人工反馈。

## 集中管理和通知

一台监测机即可读取订阅中已授权的多条入口，节点端无需安装额外 Agent。列表由本地配置控制。监测进程无公网管理监听，无远程执行、OTA 或公共 Bot 注册。长期运行请使用独立低权限用户。

如需核对面板，在 JSON 顶层按需添加以下字段。令牌与聊天 ID 只经本机环境注入。默认无 Telegram 发送。

```json
{
  "remnawave": {"base": "https://panel.example.org", "token_env": "SENTINEL_PANEL_TOKEN"},
  "telegram": {"token_env": "SENTINEL_TG_TOKEN", "chat_env": "SENTINEL_TG_CHAT"},
  "interval_seconds": 21600,
  "policy": {"workers": 2, "confirmations": 2, "cooldown_seconds": 21600, "retention_days": 90}
}
```

- 面板只发起 GET /api/hosts，使用 Bearer 令牌，建议只授予 Host 列表读取权限。也可改用 `"remnawave":{"snapshot":"local/hosts.json"}`，支持 API 的 response 列表和本地导出的 snake_case 数组。用地址与端口交叉核对，隐藏或禁用的 Host 会被排除。不会从面板补充订阅外的节点。此校验不判断用户、流量、入站密钥或在线状态。
- 默认连续两次确认同一异常或变化才发出本地告警，恢复同样确认，重复状态不重发。Telegram 开启后会发送线路名、地区、回显 IP 和状态，请使用可信私聊。发送失败保留待发送记录，下轮重试，每轮最多发送 20 条。未启用期间的本地记录不会补发。每天首次运行时汇总前一 UTC 日有记录的轮次，按 IPv4、IPv6 和 auto 分列。
- workers 范围 1–6，confirmations 范围 1–10，冷却至少 600 秒，轮次间隔至少 900 秒，保留至少 6 天。新一轮从上轮结束后计时。大量线路建议先按名称分批验证并留意供应商流量。

## Linux 节点直接监测

在受信任目录运行 `bash core/net_bind.sh list` 查看可选地址。单机直接使用 deploy/direct.example.json。测试特定网卡时，按需配置以下 targets。示例地址为文档占位，需替换。本机 NAT 的 source 为本地地址，public_ip 是可选的公网出口断言。

```json
[
  {"name":"Edge", "expected":"JP", "families":["4"], "device":"eth0", "source":"10.0.0.12", "public_ip":"192.0.2.7"},
  {"name":"Edge", "expected":"JP", "families":["6"], "device":"eth1", "source":"2001:db8::7"}
]
```

Linux 会检查地址所属接口，绑定失效时跳过，不切到其他地址。直接模式默认只测 4 和 6。auto 不能指定来源地址或接口。Windows 直接绑定使用 source，订阅入口网卡可用 subscription.interface。

### 后台运行

把经过检查的代码放在 /opt/ip-sentinel，创建独立非登录用户和同名组 ip-sentinel-monitor。代码和虚拟环境由管理员拥有，服务用户仅具读取与执行权限。在该目录执行以下命令。

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
install -d -m 0750 -g ip-sentinel-monitor /etc/ip-sentinel-monitor
install -m 0640 -g ip-sentinel-monitor deploy/direct.example.json /etc/ip-sentinel-monitor/config.json
```

以上示例只用于首次安装。已有配置请先备份，修改配置中的预期地区、目标与路径后再启动。状态目录使用 /var/lib/ip-sentinel-monitor。使用 systemd 时可通过 /etc/ip-sentinel-monitor/environment 注入环境变量，权限设为 0600。OpenRC 使用受限的 /etc/conf.d/ip-sentinel-monitor，需 export 对应环境变量。

| 环境 | 首次启用 | 停用 |
| --- | --- | --- |
| systemd | 将 deploy/ip-sentinel-monitor.service 以 0644 安装到 /etc/systemd/system/，执行 `systemctl daemon-reload` 和 `systemctl enable --now ip-sentinel-monitor.service` | `systemctl disable --now ip-sentinel-monitor.service` |
| Alpine OpenRC | 将 deploy/ip-sentinel-monitor.openrc 以 0755 安装为 /etc/init.d/ip-sentinel-monitor，执行 `rc-update add ip-sentinel-monitor default` 和 `rc-service ip-sentinel-monitor start` | `rc-service ip-sentinel-monitor stop` 后执行 `rc-update del ip-sentinel-monitor default` |

watch 自行计时，无需 crontab。停止服务后保留配置及数据库即可回退代码。备份运行中的 SQLite 请使用 SQLite backup API，或先停止服务。不要公开报告、日志、配置文件或数据库。

## 复用和验证

基于 hotyue/IP-Sentinel，沿用 AGPL-3.0。以下均按固定提交审查后选取。

- [Vohrt 3fbdd43](https://github.com/Vohrt/IP-Sentinel/commit/3fbdd435807915038177f286442a1a9012da02e0) 提供本地地址枚举、绑定和测试。增加指定网卡一致性校验。
- [aduhappy 0895bc3](https://github.com/aduhappy/ip-sentinel-fork/commit/0895bc3fcfd46c176d1c5fee87926d9d747de42d) 提供旧日志按地址族统计的解析器和回归测试。新监测历史独立存储。
- [scott-leung 66e2d43](https://github.com/scott-leung/IP-Sentinel/commit/66e2d4355aab29e062ac76c0e6a04fc37a352379) 提供只读请求、地区解析和 systemd 隔离的基础。
- [shaolonger 1b955ed](https://github.com/shaolonger/IP-Sentinel/commit/1b955ed3c66380a8d2cbc1f60094f32b5df00018) 提供观察窗口与冷却机制的设计参考。

在项目根目录运行 `python -m unittest discover -s tests -v`、`bash tests/test_net_bind.sh` 和 `bash tests/test_report_stats.sh`。HTTPS 测试仅访问回环地址，需 openssl。测试不读取生产凭据。
