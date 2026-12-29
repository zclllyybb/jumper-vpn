# 完整配置文件说明与模板索引

`templates/` 目录下存放着与生产环境**100% 一致**的全部脱敏配置文件模板，可直接阅读审计；实际部署时由 `scripts/render-configs.py` 读取本地 `.secrets.env` 自动生成包含真实密钥的运行文件。

---

## 1. 服务端配置模板（`sing-box >= 1.14`）

| 模板文件 | 部署节点 | 监听端口 | 核心要点 |
|---|---|---|---|
| [la-vault.json](../templates/server/la-vault.json) | `jumper-la` | `443/tcp` | VLESS + Vision + REALITY（`www.apple.com`）；**唯一出站 `la-residential-isp`，物理无 `direct`** |
| [la-vault-hy2.json](../templates/server/la-vault-hy2.json) | `jumper-la` | `8443/udp` | Hysteria 2 + `salamander` + Cloudflare DNS-01 ACME；**唯一出站 `la-residential-isp`，物理无 `direct`** |
| [la-daily.json](../templates/server/la-daily.json) | `jumper-la` | `10443/tcp` | VLESS + Vision + REALITY；`direct` 出站，解析前后双层拦截私网 / GCP Metadata / IPv6 / BT |
| [sg-reality.json](../templates/server/sg-reality.json) | `jumper-sg` | `443/tcp` | VLESS + Vision + REALITY；兼任亚太高速直出与两跳前置跳板，解析前后双层 SSRF 拦截 |
| [sg-hy2.json](../templates/server/sg-hy2.json) | `jumper-sg` | `8443/udp` | Hysteria 2 + `salamander` + ACME；解析前后双层 SSRF 拦截 |
| [zoro-residential.json](../templates/server/zoro-residential.json) | `zoro-la` | `28443/tcp+udp` | Shadowsocks-2022 (`2022-blake3-aes-128-gcm`)；解析前后双层拦截私网 / IPv6 / BT |

## 2. Cloudflare 探活 Worker

- [verify-res-ip-worker.js](../templates/cloudflare/verify-res-ip-worker.js)：绑定 `https://check.<DOMAIN>/verify-res-ip`，仅当 `CF-Connecting-IP === env.EXPECTED_RES_IP` 时返回 `204`（`Cache-Control: no-store`），否则返回 `403`。

## 3. 客户端配置模板

### 3.1 macOS Clash Verge Rev / Mihomo（[mihomo-jumper.yaml](../templates/client/mihomo-jumper.yaml)）

- **规则匹配优先级（从上到下）**：
  1. `IN-NAME,vault-mixed`（可选终端强锁端口 `127.0.0.1:17890`）→ `🏦 受保护通道(纯住宅)`
  2. 本机回环与 RFC1918 私网 → `DIRECT`
  3. **Claude / OpenAI Codex 进程级强锁**：`PROCESS-PATH-REGEX`（`/Applications/Claude.app/`、`/Library/Application Support/Claude/`、`/Applications/ChatGPT.app/`、`/Applications/Codex.app/`、`/.codex/`）+ 对应 `PROCESS-NAME` → `🏦 受保护通道(纯住宅)`
  4. **显式敏感域名**：Anthropic / Claude、OpenAI / ChatGPT / Codex、Turnstile、美区银行 / 券商 / PayPal / 报税 → `🏦 受保护通道(纯住宅)`
  5. **`🎬 流媒体与大流量`**：YouTube / X / IG / TG(+DC IP) / Reddit / Discord / Spotify / Netflix / Twitch / Disney+ / Vimeo → 默认 `🇸🇬 新加坡入口组`（可在面板一键切纯住宅）
  6. **`⚡ 亚太开发高速`**：GitHub / Homebrew / npm / PyPI / Docker / Rust / Go（`golang.org` + `go.dev`）/ GNU・SourceForge・Apache・Kernel・HashiCorp・`dl.google.com`・`registry.gitlab.com`・Microsoft Teams/Office macOS 安装包 CDN（`statics.teams.cdn.office.net`、`officecdnmac.microsoft.com`）・GCP IAP 隧道（`tunnel.cloudproxy.app`）等精确分发与开发主机 / HuggingFace / Ollama / Steam / 公共 JS CDN → 默认 `🇸🇬 新加坡入口组`（保护住宅 1 TB 双向配额，且不放宽含登录/OAuth 的主域如 `gitlab.com`、`login.microsoftonline.com`）
  7. **`💼 国际办公 (Lark)`**：国际版 Lark 专用域名（`larksuite.com`、`larksuitecdn.com`、`larksuitepkg.com`、`larksuite-us.com`、`larkenterprise.com`、`larkplatform.us`、`larkmeetings.com`、`usttp.larkoffice.com`、`rtc-us-ttp.com`）、**Microsoft Teams 会议信令/官方媒体中继**（`teams.microsoft.com`、`teams.cloud.microsoft`、`teams.live.com`、`lync.com`、`skype.com` + 官方 M365 媒体段 `52.112.0.0/14`、`52.122.0.0/15` `no-resolve`）、**Google Meet 会议信令/TURN SNI/官方纯 IPv4 媒体段**（`meet.google.com`、`turns.goog`、`meetings.googleapis.com`、`hangouts.googleapis.com`、`meet.googleapis.com` + 官方媒体段 `74.125.250.0/24`、`74.125.247.128/32`、`142.250.82.0/24` `no-resolve`；刻意不放行 IPv6 段以便本地 0ms 切 IPv4，且保留 `accounts.google.com`、`clients6.google.com` 等认证风控域在纯住宅）与 **Zoom 国际会议域名**（仅 macOS：`zoom.us`、`zoom.com`、`zoomgov.com`，国内 `zoom.com.cn` 仍走 `cn_domain` 直连；iOS 刻意暂不分流 Zoom 信令以免在缺少裸 IP 媒体兜底时触发「LA 住宅→新加坡 MMR」跨洋折返）→ 其中 `larksuite.com` 采用 `AND((DOMAIN-SUFFIX,larksuite.com), (RULE-SET,cn_ip)),DIRECT` 紧跟代理兜底，带字节境内加速专线的子域直连；其余国际办公、Teams、Google Meet 与 Zoom 会议流量走 `💼 国际办公 (Lark)`（默认 `🇸🇬 新加坡入口组`，让会议音视频就近落新加坡节点，不含住宅节点）；国内飞书 `feishu.cn` 与普通 `larkoffice.com` 仍走 `DIRECT`
  8. **Apple / Microsoft 国内 CDN 下载加速**：13 个 Apple 下载 CDN（`updates.cdn-apple.com`、`swcdn.apple.com`、`osxapps/iosapps.itunes.apple.com`、`download.developer.apple.com`、`*.mzstatic.com` 等）与 4 个 Microsoft 桌面静态安装包 CDN（`download.microsoft.com`、`officecdn.microsoft.com`、`download.visualstudio.microsoft.com`、`vscode.download.prss.microsoft.com`）→ `AND((DOMAIN/DOMAIN-SUFFIX), (RULE-SET,cn_ip)),DIRECT` 经国内 DoH 解析命中 `cn_ip` 时优先直连（左侧域名短路零额外 DNS 泄漏），未命中时自动回退 `⚡ 亚太开发高速`（不烧住宅配额），`pf` 仍作为最终物理兜底；海外控制/鉴权接口（`gdmf.apple.com`、`appleid.apple.com`、`login.microsoftonline.com` 等）保持不直连
  9. **国内直连白名单**：27 个字节跳动/高德补充域名 + `RULE-SET,cn_domain` + `RULE-SET,cn_ip` → `DIRECT`
  10. **海外 IPv6 强拦**：`IP-CIDR6,::/0,REJECT,no-resolve`
  11. **国际办公桌面端进程与 Zoom MMR 媒体端口兜底**：`AND,((NETWORK,UDP),(DST-PORT,8801-8810)),💼 国际办公 (Lark)`（覆盖浏览器 Zoom Web Client 的海外裸 IPv4 媒体端口，无需硬编码动态 AWS/Zoom IP 列表）与 `PROCESS-PATH-REGEX,/Applications/LarkSuite\.app/,💼 国际办公 (Lark)`、`PROCESS-PATH-REGEX,/Applications/Microsoft Teams[^/]*\.app/,💼 国际办公 (Lark)`、`PROCESS-PATH-REGEX,/Applications/zoom\.us\.app/,💼 国际办公 (Lark)`（同时匹配 `/Applications/zoom.us.app` 与用户目录 `~/Applications/zoom.us.app` 及内嵌 `CptHost.app`；均排在敏感域名、`cn_domain` / `cn_ip` 与 IPv6 拦截之后、`MATCH` 之前，专门承接会议海外裸 IPv4 UDP/TCP 音视频媒体流及未知 RTC 域名，避免绕去洛杉矶住宅 IP）
  12. **默认兜底**：`MATCH,🏦 受保护通道(纯住宅)`（所有未知海外域名、Antigravity、第三方风控 SDK、其余裸 IPv4 全部锁死纯住宅）
- **策略组容灾**：`🏦 受保护通道(纯住宅)`、`🇸🇬 新加坡入口组`、`🌐 日常美区组` 均采用 `select` 包装 `type: fallback`（Hy2 优先，断流自动切 TCP，支持随时一键手切）。
- **DNS 防泄漏与 Clash Verge Merge**：macOS 使用 `fake-ip-filter-mode: rule`，将国际版 Lark 9 个域名、Microsoft Teams 5 个会议域名、Google Meet 5 个专用域名、Zoom 3 个官方域名与 Apple/Microsoft 17 个国内 CDN 域名均显式置于 `cn_domain` 与 NTP 正则之前返回 `fake-ip`（消除中间 CNAME 暴露、`time.zoom.com` NTP 误撞与 `mzstatic.com` 冲突）；`nameserver-policy` 中 `+.larksuite.com` 与 Apple/Microsoft 国内 CDN 域名置于 `rule-set:cn_domain` / `rule-set:geolocation_not_cn` 之前走国内 DoH（`223.5.5.5` / `1.12.12.12`，配合 `AND(cn_ip)` 就近拿国内节点），其余纯海外 Lark、Teams、Google Meet 与 Zoom 会议域名走 `1.1.1.1#💼 国际办公 (Lark)`（让会议 GeoDNS 落新加坡节点）；国内补充域名与 `cn_domain` 返回 `real-ip` 走国内 DoH；Anthropic / PayPal / 其余境外走 `1.1.1.1` / `dns.google` DoH（经 `🏦 受保护通道(纯住宅)`）。因 Clash Verge Rev 2.5.x+ 的内置 TUN 增强会在顶层 `ipv6: true` 时覆写 `dns.ipv6: true`，需在 Profile 专属 Merge 写入 `dns: { ipv6: false }`。

### 3.2 iOS / iPadOS Stash 3.6+（[ios-jumper.yaml](../templates/client/ios-jumper.yaml)）

- 与 macOS 采用同一套 `MATCH` 锁死纯住宅模型、显式 OpenAI/Claude/金融域名规则、`💼 国际办公 (Lark)` 独立组、Apple 更新/App Store 国内 CDN 直连加速与 `Hy2` 优先 `fallback` 策略组；
- 3 个住宅节点分别附带 Stash 原生 `benchmark-url: https://check.<DOMAIN>/verify-res-ip`；
- 去除 macOS 独有的进程规则与开发包源分组，保留 Stash 兼容的经典黑名单 `fake-ip-filter`（国际版 Lark 建议在真机上独立验证）、27 个国内补充域名与 `IP-CIDR6,::/0,REJECT,no-resolve` 顺序。

## 4. macOS 内核防裸连模板（`pf` Kill-Switch）

- [com.jumper.killswitch](../templates/pf/com.jumper.killswitch)：挂载于 `anchor "com.apple/*"` 之前，放行 `lo0`、Apple P2P、`utun0..31` 及 Clash Verge Rev 默认的 `utun1024..1031`；在物理网卡拦截 `53/853` 明文/DoT DNS 与非链路本地 ICMPv6，仅放行至 `<GCP_LA_IP>` / `<GCP_SG_IP>` 精确代理端口、局域网与纯中国大陆 IPv4/IPv6 CIDR 表的出站包，其余一律 `block return out quick`。
- [com.jumper.pf-killswitch.plist](../templates/pf/com.jumper.pf-killswitch.plist)：root 级 `LaunchDaemon`，开机即武装防火墙，防止登录前或 Clash 启动前裸连。
