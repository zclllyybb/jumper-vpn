# Jumper 架构设计文档

本文档描述 Jumper 自建跨境住宅出口 VPN 的完整网络拓扑、Fail-Closed 隔离机理、抗晚高峰丢包策略、双栈 IPv6 分流、macOS 内核防裸连与成本模型。所有设计均来自中国移动家宽 / 5G 真实环境下的长期实测与多轮安全审计。

---

## 1. 要解决的核心痛点

普通跨境代理用于访问 **Claude（Desktop / Code CLI / iOS App）、OpenAI Codex、美区银行 / 券商 / PayPal** 时，通常会在 5 个地方翻车：

1. **共享机房 IP 风控**：机场或普通云 VPS 的出口 IP 属于数据中心 ASN，极易触发人机验证、拒绝服务或账号封禁。
2. **软分流导致的混 IP / 漏 IP**：传统「列敏感域名走代理、其余直连」一旦漏掉第三方风控 SDK（如 hCaptcha、Datadog、GrowthBook、Stripe、Cloudflare Turnstile）或客户端直连裸 IP，账号会在同一会话内混入中国大陆 IP 或机房 IP。
3. **跨端双出口冲突**：电脑走一套代理、手机走另一套代理同时登录同一账号（尤其开启 Claude Code Remote Control 时），会触发 OAuth `invalid_grant` / `session_stale_relogin` 强制踢下线。
4. **移动晚高峰 TCP 丢包雪崩**：中国移动晚高峰国际出口对 TCP:443 拥塞惩罚极重，实测重传率可达 33%–49%、吞吐跌至百字节级，且传统的 `url-test` 会被单包低延迟探活误导，反向把流量从健康的 UDP 切回丢包的 TCP。
5. **原生 IPv6 旁路与代理空窗期裸连**：中国移动家宽和 5G 默认下发原生公网 IPv6；若隧道未接管 IPv6 或代理在开机/休眠唤醒/崩溃瞬间断开，后台进程会直接裸连出境。

---

## 2. 总体拓扑与平面物理隔离

Jumper 采用**「三台节点、六个独立 `sing-box` 进程、两张物理隔离平面」**架构：

```mermaid
flowchart LR
    subgraph Client["终端设备（macOS Clash Verge Rev / iOS Stash）"]
        VAULT_T["受保护流量<br/>Claude 进程 + 金融域名 + MATCH 兜底"]
        MEDIA_T["高频开发 / 流媒体白名单<br/>GitHub / Docker / Homebrew / YouTube 等"]
        CN_T["中国大陆白名单<br/>cn_domain + cn_ip + 补充域名"]
    end

    subgraph Cloud["云端接入与中转层（GCP 洛杉矶 + 新加坡）"]
        LA_V["jumper-la 受保护平面<br/>@vault :443/tcp REALITY<br/>@vault-hy2 :8443/udp Hy2<br/>【物理无 direct 出站】"]
        LA_D["jumper-la 日常平面<br/>@daily :10443/tcp REALITY"]
        SG["jumper-sg 亚太入口<br/>@hy2 :8443/udp Hy2<br/>@reality :443/tcp REALITY"]
    end

    subgraph Res["纯住宅落地层（ZoroCloud LA）"]
        ZORO["zoro-la 独享双 ISP 住宅<br/>@residential :28443 SS-2022<br/>UFW 仅放行 jumper-la IP"]
    end

    subgraph Targets["外部目标"]
        SENSITIVE["Claude / Codex / 美区银行<br/>（出口 100% 锁定住宅 IP）"]
        CF["Cloudflare Worker<br/>check.example.com/verify-res-ip<br/>仅住宅 IP 返回 204，否则 403"]
        NORMAL["GitHub / 常规海外服务"]
        DIRECT_CN["国内网站 / 微信 / 抖音 / B 站"]
    end

    VAULT_T -- "一跳优先 Hy2 / 兜底 REALITY" --> LA_V
    VAULT_T -- "两跳容灾 dialer-proxy" --> SG
    SG -- "GCP 内网光纤" --> LA_V
    LA_V -- "唯一出站 SS-2022 (~1.2ms)" --> ZORO
    ZORO --> SENSITIVE
    ZORO --> CF

    MEDIA_T --> SG
    SG --> NORMAL
    SG -. "可选日常美区两跳" .-> LA_D
    LA_D --> NORMAL

    CN_T -- "DIRECT 直连" --> DIRECT_CN
```

### 三节点六个独立实例清单

| 节点 | 云商与规格 | 运行实例（独立系统用户） | 监听端口与协议 | 出站行为 |
|---|---|---|---|---|
| `jumper-la` | GCP `us-west2-a` `e2-micro`（Ubuntu 24.04） | `sing-box@vault` (`sb-vault`) | `443/tcp` VLESS + Vision + REALITY (`www.apple.com`) | **唯一出站 `zoro-la:28443`，无 `direct`** |
| `jumper-la` | 同上 | `sing-box@vault-hy2` (`sb-vault-hy2`) | `8443/udp` Hysteria 2 + `salamander` + ACME TLS | **唯一出站 `zoro-la:28443`，无 `direct`** |
| `jumper-la` | 同上 | `sing-box@daily` (`sb-daily`) | `10443/tcp` VLESS + Vision + REALITY (`www.apple.com`) | `direct`（解析前后双层私网/Metadata/IPv6 拦截） |
| `jumper-sg` | GCP `asia-southeast1-b` `e2-micro`（Ubuntu 24.04） | `sing-box@reality` (`sb-reality`) | `443/tcp` VLESS + Vision + REALITY (`www.apple.com`) | `direct`（同上加固，可作为两跳前置跳板） |
| `jumper-sg` | 同上 | `sing-box@hy2` (`sb-hy2`) | `8443/udp` Hysteria 2 + `salamander` + ACME TLS | `direct`（同上加固） |
| `zoro-la` | ZoroCloud `US-BGP-Mini`（LA 双 ISP 住宅） | `sing-box@residential` (`sb-residential`) | `28443/tcp+udp` Shadowsocks-2022 (`2022-blake3-aes-128-gcm`) | `direct`（同上加固，UFW 仅放行 `jumper-la`） |

---

## 3. 五大核心设计原则

### 3.1 服务端物理级 Fail-Closed（绝不静默降级）

- `la-vault.json` 与 `la-vault-hy2.json` 的 `outbounds` 数组中**物理上不存在 `direct` 出站**，唯一的出站是 `la-residential-isp`（`<ZORO_IP>:28443`）。
- 即使 `zoro-la` 停机、欠费或重启，受保护通道的所有请求都会立即失败报错，**绝对不可能**静默回退到 GCP 洛杉矶机房 IP 污染账号。
- 配合部署在 Cloudflare 的 Worker 探活接口 `https://check.<DOMAIN>/verify-res-ip`：仅当回源 `CF-Connecting-IP === <ZORO_IP>` 时返回 `HTTP 204`（`Cache-Control: no-store`），任何其他出口 IP 一律返回 `HTTP 403`，客户端策略组通过该接口实时校验住宅链路有效性。

### 3.2 客户端「反向白名单 + 默认纯住宅兜底（Default-Vault）」

无论 macOS 还是 iOS，均抛弃容易漏网的「敏感域名黑名单」，改为**三层防御**：

1. **进程级强锁（macOS 最高优先级）**：`PROCESS-PATH-REGEX` 匹配 `/Applications/Claude.app/`、`/Library/Application Support/Claude/`、`/Applications/ChatGPT.app/`、`/Applications/Codex.app/` 与 `/\.codex/`（覆盖 Claude Desktop / Claude Code / Codex Desktop / Codex CLI 全部进程），以及对应 `PROCESS-NAME`。规则排在一切分流白名单之上——即便客户端访问裸 IP、UDP 443 QUIC 或未知子域，都会无条件进入 `🏦 受保护通道(纯住宅)`。
2. **显式敏感域名**：顶部显式锁定 Anthropic / Claude、OpenAI / ChatGPT / Codex、Cloudflare Turnstile 及主流美区银行 / 券商 / PayPal 域名。
3. **最小白名单放行 + 尾部 `MATCH` 全锁纯住宅**：
   - 仅放行五类明确信任的非敏感流量：① 局域网与国内白名单（`cn_domain` + `cn_ip` + 27 个国内补充域名，走 `DIRECT`）；② **Apple 系统更新 / App Store / Xcode 国内 CDN 下载加速**（`updates.cdn-apple.com`、`swcdn.apple.com`、`osxapps/iosapps.itunes.apple.com`、`download.developer.apple.com`、`*.mzstatic.com` 等 13 个纯下载 CDN 域名：macOS 通过 `fake-ip` 屏蔽 `*.akadns.net` / `*.aaplimg.com` 中间 CNAME 暴露，并经国内 DoH + `AND((域名), (RULE-SET,cn_ip)),DIRECT` 优先直连，未命中时自动转 `⚡ 亚太开发高速` 且不消耗住宅配额，`pf` 仍作为最终物理兜底；`gdmf.apple.com` / `osrecovery.apple.com` / `appleid.apple.com` 等海外控制与鉴权接口保持不直连）；③ `🎬 流媒体与大流量`（YouTube / X / IG / TG / Reddit / Discord / Spotify / Netflix / Twitch）；④ macOS 专属 `⚡ 亚太开发高速`（GitHub / Homebrew / npm / PyPI / Docker / HuggingFace / Ollama / Steam 及 GNU・SourceForge・Apache・Kernel・HashiCorp・`go.dev`・`dl.google.com`・`registry.gitlab.com` 等精确开源下载主机，保护住宅配额同时不放宽含登录态主域）；⑤ **`💼 国际办公 (Lark)`**（国际版 Lark 专用域名 `larksuite.com` / `larksuitecdn.com` / `larksuitepkg.com` / `larksuite-us.com` / `larkenterprise.com` / `larkplatform.us` / `larkmeetings.com` / `usttp.larkoffice.com` / `rtc-us-ttp.com` 排在 `cn_domain` 之前，且不消耗住宅配额；macOS 上对 `larksuite.com` 采用 `AND((DOMAIN-SUFFIX,larksuite.com), (RULE-SET,cn_ip)),DIRECT` + 下一行代理兜底，让带字节境内跨境加速专线的视频/文件/核心 API 子域直连、无国内入口的海外 Akamai 子域自动走代理，并在 `IP-CIDR6,::/0,REJECT` 之后、`MATCH` 之前增加 `PROCESS-PATH-REGEX,/Applications/LarkSuite\.app/,💼 国际办公 (Lark)` 承接会议 `Lark Helper (Iron)` 的 ByteRTC 海外裸 IPv4 UDP/TCP 音视频流，既避免绕路洛杉矶与抢占住宅配额又不破坏顶部敏感域名和国内直连；国内飞书 `feishu.cn` 与普通 `larkoffice.com` 保持 `DIRECT`）。
   - **其余地球上一切未知域名、小众风控 SDK（如 hCaptcha / Datadog / GrowthBook）、Codex、Antigravity 与裸 IPv4，全部落入尾部 `MATCH,🏦 受保护通道(纯住宅)`**。
   - 所有远程 `.mrs` 规则集均锁定不可变 Git Commit SHA（托管于 `fastly.jsdelivr.net`），防止上游规则集被意外污染；macOS 的 `rule-providers` 指定走 `🇸🇬 新加坡入口组` 拉取，与 `pf` 防火墙完全兼容。

### 3.3 专治中国移动晚高峰：`Hy2` 优先的 `fallback` 策略

- **为何弃用 `url-test`**：移动晚高峰 TCP:443 出现 12%–49% 丢包、MSS 被压缩时，单包 HTTP 204 探活的 RTT 往往依然偏低（甚至低于冷启动 QUIC 握手延迟），导致 `url-test` 把流量从健康的 Hysteria 2 反向切回瘫痪的 TCP。
- **采用 `select` 套 `type: fallback`**：
  - `🏦 受保护通道(纯住宅)` → 默认 `⚡ 住宅自动容灾`（`fallback`，探活 `verify-res-ip`）：
    1. `🏦 VAULT-1Hop-Hy2 (LA)`（UDP QUIC + `salamander` + 自适应 BBR，抗晚高峰丢包）
    2. `🛡️ VAULT-2Hop-via-SG (SG→LA)`（当移动临时掐断单端口 UDP 时自动切两跳 TCP:443，经 GCP 内部专线到 LA 再落住宅，出口 IP 纹丝不动）
    3. `🏦 VAULT-1Hop-REALITY (LA)`（最终直连 TCP 兜底）
  - `🇸🇬 新加坡入口组` → 默认 `⚡ 新加坡自动容灾`（`fallback`）：`🇸🇬 SG-Hy2` → `🇸🇬 SG-REALITY`。
  - `🌐 日常美区组` → 默认 `⚡ 日常美区自动容灾`（`fallback`）：`🇺🇸 DAILY-2Hop-via-SG` → `🇺🇸 DAILY-1Hop-REALITY`。
- **Hy2 不写死 `up/down`**：省略固定带宽参数以保留自适应 QUIC BBR，避免在 5G / 弱网 Wi-Fi 波动时硬发包反向加剧丢包。
- **移动端流媒体建议**：实测部分社交平台（如 X/Twitter 登录后 API）对 GCP 机房 IP 风控较严，手机端可在 Stash 面板直接将 `🎬 流媒体与大流量` 常驻选在 `🏦 受保护通道(纯住宅)`（零额外现金开销，同时彻底避免机房 IP 摩擦）；Mac 端的大体积开发下载继续保留在 `⚡ 亚太开发高速`（新加坡），不抢住宅配额。

### 3.4 双栈 IPv6 精准分流与国内 App 兼容

- **配置策略**：两端顶层开启 `ipv6: true`，但 `dns.ipv6: false`（不向境外域名返回真实 AAAA 或 Fake-IPv6 记录）。注意 Clash Verge Rev 2.5.x 的内置 TUN 增强在顶层 `ipv6: true` 时会强制覆写 `dns.ipv6: true` 并注入 `2001:2::0/64`，必须在 Profile 专属 Merge（在 `use_tun()` 之后执行）显式写回 `dns: { ipv6: false }`。
- **规则顺序**：先经显式敏感规则、流媒体/开发/国际办公（Lark）规则，再经 `cn_domain` + `cn_ip` 放行中国大陆原生 IPv6 直连（解决抖音等 App 通过 HTTPDNS 访问移动 `2409::/16` 节点被拦导致「无网络可用」的问题），**紧随其后**用 `IP-CIDR6,::/0,REJECT,no-resolve` 显式丢弃一切无法恢复域名的海外裸 IPv6（客户端通过 HTTPDNS 发起且带可嗅探 TLS SNI 的国际办公连接会在上方命中域名规则并由出口按 IPv4 解析），再进入 `MATCH`。
- **Fake-IP 过滤**：macOS（Mihomo `>= 1.19`）采用 `fake-ip-filter-mode: rule`，将国际版 Lark 9 个域名与 Apple 更新/App Store 13 个国内 CDN 域名均显式置于 `cn_domain` 之前返回 `fake-ip`（前者杜绝 `acc-edge.com` CNAME 劫持，后者压过 `cn_domain` 中 `mzstatic.com` 并屏蔽 `*.akadns.net` / `*.aaplimg.com` 短 TTL CNAME 暴露给 `mDNSResponder`；`nameserver-policy` 中 `+.larksuite.com` 与 13 个 Apple 国内 CDN 域名走国内 DoH 以配合 `AND(cn_ip)` 就近命中境内加速/CDN 节点，其余 8 个纯海外 Lark 域名走 `1.1.1.1#💼 国际办公 (Lark)`）；国内补充域名与 `cn_domain` 返回 `real-ip`（兼容抖音 TTNet）。iOS Stash 保留经典黑名单模式与现有 Apple 例外不变。
- **iOS 必填开关**：在 Stash 中开启「**设置 → 网络 → 启用 Tunnel IPv6 路由 (IPv6 Tunnel Routing)**」，使双栈 Wi-Fi / 5G 的原生 IPv6 全部进入 TUN 接受上述规则裁决。

### 3.5 服务器与终端纵深安全加固

- **云端零公网 SSH & 单 IP 白名单**：
  - GCP 节点拒绝 `0.0.0.0/0` 访问 `22/tcp`，仅允许 Google IAP 网段（`35.235.240.0/20`）经 `gcloud --tunnel-through-iap` 登录；
  - ZoroCloud 住宅机开启 UFW 默认拒绝入站，仅允许 `<GCP_LA_IP>` 访问 `28443/tcp+udp` 与 SSH 端口，并关闭密码登录；运维私钥仅存于操作者本机，通过 `ProxyCommand` 经 `jumper-la` 跳转，**中转机不落地任何私钥**。
- **进程最小权限 & SSRF 防护**：
  - 6 个 `sing-box` 实例分别以独立无登录用户运行，配合 `systemd` `ProtectSystem=strict`、`ProtectHome=yes`、`NoNewPrivileges=yes`，仅 443 端口实例授予 `CAP_NET_BIND_SERVICE`；
  - 所有带 `direct` 出站的实例在 DNS 解析前与解析后均拦截私网 CIDR、`169.254.169.254`（云 Metadata）、`*.google.internal`、BitTorrent 与 IPv6。
- **macOS 内核级 `pf` Kill-Switch**：
  - 锚点 `com.jumper.killswitch` 挂载在 `/etc/pf.conf` 的 `anchor "com.apple/*"` **之前**；
  - 放行 `lo0`、Apple P2P、TUN 虚拟网卡（含 `utun0..31` 与 Clash Verge Rev 使用的 `utun1024..1031`），并在物理网卡上仅放行去往 Jumper 节点精确端口、局域网、纯国内 IPv4/IPv6 表与链路本地 NDP 的流量，显式阻断物理口 `53/853` 明文/DoT DNS 旁路与一切未标记海外出站；
  - 通过 root `LaunchDaemon` 开机自动武装，彻底封死开机、休眠唤醒、代理崩溃瞬间的裸连窗口。

---

## 4. 成本账本与长期演进

### 4.1 费用与配额结构

| 资源 | 费用类型 | 参考开销 | 流量与注意事项 |
|---|---|---|---|
| ZoroCloud `US-BGP-Mini`（LA 双 ISP 住宅） | 固定现金 | 约 ¥34.80 / 月 | **1,000 GB / 月双向配额**（代理转发进+出双倍计费，实际有效下载约 **500 GB / 月** ≈ 16.6 GB / 天）；超额会限速或停机并触发 Vault Fail-Closed |
| Cloudflare 域名 + Worker | 固定现金 | 约 \$10.44 / 年（≈ ¥6.31 / 月） | Worker 免费档（日探活消耗 < 3% 配额），无额外费用 |
| GCP `jumper-la` + `jumper-sg`（2× `e2-micro`） | GCP 赠金 | 机时约 \$14.87 / 月 + 出向流量 | 回中国大陆出向约 \$0.23 / GB，LA 与 SG 单价一致；适合在赠金期内使用 |

### 4.2 赠金到期后的无感演进

切勿在 GCP 赠金到期后自费承担 \$0.23 / GB 的回中国出向流量。到期前只需：
1. 将前端入口 `jumper-la` 替换为面向中国移动优化的常规美西 VPS（如 CMIN2 线路），`jumper-sg` 替换为常规亚太 VPS；
2. 在 ZoroCloud UFW 放行新入口 IP，更新 `.secrets.env` 后重新运行 `scripts/render-configs.py` 并部署入口实例；
3. **后端住宅落地 IP 永久不变**，Claude 与美区金融账号零风控波动。
