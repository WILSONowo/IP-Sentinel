# 日本 IPv6 自动纠偏试验

适用于自有日本 IPv6 出口在 Google 条款及 Play 同时显示其他地区的情况。只读监测命令保持原行为。启用试验需要单独安装下列服务并明确配置每个出口。

## 原理与限制

沿用上游 Google 模块中新闻和地图的地区偏好请求。每轮最多各请求一次日本版 Google 新闻与日本地图，使用日语请求头和日本地区参数。无登录、无持久 Cookie，无搜索引擎任务、定位模拟、自动申诉或验证码处理。成功响应只说明地区页面可达。**没有证据保证访问这些页面会修改 Google 对 IP 的归属判定。** 如需正式反馈，可使用 [Google IP 地址问题报告](https://support.google.com/websearch/workflow/9308722)。

- 定时器按 UTC 每天 00:15、06:15、12:15、18:15 运行，另有最多两分钟随机延迟。每个地址独立计时，按顺序执行。
- 只允许 VLESS REALITY Vision 的 TCP IPv6 字面地址。独立 Xray 进程从标准输入读取最小配置，仅在私有临时目录监听 Unix socket。目标域名通过同一出口请求 Google DoH 的 AAAA 记录，HTTPS 隧道只连公网 IPv6 的 443，校验证书，不跟随跳转。无需操作生产代理进程、系统 DNS、路由或订阅。
- 先核对 Cloudflare 回显地址和 JP 地区。用不带地区强制参数的英文条款及 Play 页脚交叉判断。两者一致且偏离 JP 才允许尝试。Gemini 和 YouTube 仅作参考。地址不符、无法解析、信号冲突或地区未确认均跳过。
- 每个地址至少间隔 24 小时才允许再尝试。先将名额写入 SQLite，异常退出也不补发。检测到验证页、403 或 429 暂停该出口 24 小时。第一项请求失败即停止本轮尝试。
- 两项判定恢复 JP 后立即停止主动请求。持续匹配 72 小时且相邻观测间隔不超过 8 小时，或从首轮起满 28 天后，该地址只监测，不自动重启试验。请保留状态库，删除它会丢失限额和历史。

## Linux / systemd 部署

需要 Python 3.10+、pycountry、CA 证书、支持 Unix 套接字和 REALITY Vision 的 Xray，以及支持 LoadCredential、DynamicUser 和 IPAddressAllow 的 systemd。用专属空目录安装。已有同名服务先备份代码、凭据与单元，停掉定时器和运行中的任务，再用 SQLite 在线备份或停止写入后备份完整状态。不要覆盖另一套部署。

从仓库根目录以管理员身份执行。也可离线准备 vendor 依赖并校验版本。

~~~sh
install -d -m 0755 /opt/ip-sentinel-geo /etc/systemd/system/ip-sentinel-geo.service.d
install -d -m 0700 /etc/ip-sentinel-geo
cp -r sentinel /opt/ip-sentinel-geo/
python3 -m pip install --target /opt/ip-sentinel-geo/vendor 'pycountry>=24.6.1,<27'
install -m 0644 deploy/ip-sentinel-geo.{service,timer} /etc/systemd/system/
~~~

将下列结构写入 `/etc/ip-sentinel-geo/routes.json`，仅 root 可读写，权限 0600。示例使用不可路由的文档地址和占位符，须在本机替换。每个目标只复制所需字段。名称和出口各自唯一，exit 与 server 必须相同。节点参数轮换时由管理员同步更新本文件和地址白名单，任务不会拉取整份订阅。

~~~json
{
  "expected": "JP",
  "xray": "/usr/local/bin/xray",
  "targets": [{
    "name": "Tokyo example",
    "exit": "2001:db8::1",
    "node": {
      "server": "2001:db8::1", "port": 443,
      "type": "vless", "tls": true, "network": "tcp",
      "flow": "xtls-rprx-vision", "uuid": "<UUID>",
      "servername": "example.org", "client-fingerprint": "chrome",
      "reality-opts": {"public-key": "<PUBLIC_KEY>", "short-id": "<SHORT_ID>"}
    }
  }]
}
~~~

在 `/etc/systemd/system/ip-sentinel-geo.service.d/allowed.conf` 中为每个批准的入口各写一行 IPAddressAllow，将示例替换为相应的单个地址。服务默认拒绝其他 IP，禁用 IPv4 套接字。核实主机支持 cgroup 网络过滤。

~~~ini
[Service]
IPAddressAllow=2001:db8::1/128
~~~

启动服务即允许实际尝试。先核对首轮报告，再启用定时器。

~~~sh
systemd-analyze verify /etc/systemd/system/ip-sentinel-geo.{service,timer}
systemctl daemon-reload
systemctl show ip-sentinel-geo.service -p IPAddressAllow -p IPAddressDeny -p RestrictAddressFamilies
systemctl start ip-sentinel-geo.service
systemctl show ip-sentinel-geo.service -p Result -p ExecMainStatus
systemctl enable --now ip-sentinel-geo.timer
systemctl list-timers ip-sentinel-geo.timer
~~~

## 验收与停用

单轮执行完成后服务处于 inactive 属正常。检查 `/var/lib/ip-sentinel-geo/index.html` 的 UTC 时间、出口、条款、Play 及尝试记录。报告含出口地址，只通过受信任的私有渠道读取，默认没有 Web 端口。数据库 `history.sqlite` 的 observations、trials、attempts 分别保存观测、每个 IP 的状态及历次尝试。

| 阶段 | 含义 |
| --- | --- |
| requested | 两个地区页面均返回 200，等待后续独立观测 |
| reserved / pending | 已预留当日名额，尚无最终响应记录 |
| incomplete / paused | 请求未完成或遇到访问限制 |
| withheld / cooldown | 条件不满足或仍在间隔内 |
| observing | 判定为 JP，继续观测 |
| stable / expired | 本次试验已结束，继续只读观测 |
| unavailable | 暂无可用状态，检查服务日志及报告的时间 |

停用时执行 `systemctl disable --now ip-sentinel-geo.timer` 和 `systemctl stop ip-sentinel-geo.service`。确认没有进行中的任务，保留私有配置和状态备份。卸载时移走本次安装的独立服务文件、timer、drop-in 及专用代码目录，再运行 `systemctl daemon-reload`。不需要更改生产节点或原监测服务。
