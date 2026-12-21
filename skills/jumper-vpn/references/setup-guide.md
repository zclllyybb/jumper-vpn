# 人机协作分步部署指南（极简默认路径）

本指南专为**「人与 AI Agent 协作从零落地」**编写：
- **不提供多种选择**：默认固定采用「**GCP 洛杉矶 + GCP 新加坡 + ZoroCloud 洛杉矶住宅 + Cloudflare + `sing-box` + macOS Clash Verge Rev + iOS Stash**」。如果你想替换其他云商或客户端，可参照 [architecture.md](./architecture.md) 自行调整。
- **职责清晰**：每一步都标明了 **`[人来做]`** 和 **`[Agent 来做]`**。人只需在需要付费、注册或输密码的环节出手，其余建机、密钥、配置、加固和验收全部由 Agent 完成。

---

## 准备清单（开始前确认）

你需要准备好以下 3 样东西（还没有也没关系，到阶段 1 按步骤买即可）：
1. 一个可用结算或有赠金的 **Google Cloud (GCP)** 账号；
2. 一个 **Cloudflare** 账号（用于注册域名和部署免费 Worker）；
3. 一个 **ZoroCloud** 账号（用于购买洛杉矶原生双 ISP 住宅机）。

本机需要已安装 `python3`、`ssh-keygen`、`curl`、`openssl` 和 Google Cloud CLI（`gcloud`）。

---

## 阶段 0：初始化工作区 `[Agent 来做]`

你只需对 Agent 说：
> 「按 `jumper-vpn` skill 开始帮我部署，先把本地工作区和运维密钥准备好。」

Agent 会自动完成：
1. 确认 `JUMPER_HOME` 工作目录与 `.gitignore`（确保密钥与渲染产物不会被提交）；
2. 检查 `gcloud` / `python3` / `openssl` / `ssh-keygen` 环境；
3. 在本机生成住宅机专用 Ed25519 密钥 `secrets/id_ed25519_zoro_ops`（权限 `0700`/`0600`）。

---

## 阶段 1：购买与准备云端资源 `[人来做]`

Agent 完成阶段 0 后，会请你完成下面 **3 件事**，并把结果一次性发回给它。

### 任务 1A：登录并确认 GCP 账号与项目
1. 在终端运行 `gcloud auth login`，用你准备使用的 Google 账号登录；
2. 确认你的 GCP 项目已绑定有效结算账号（含赠金）。
3. **发给 Agent**：
   - `GCP_ACCOUNT`（你的 Google 邮箱）
   - `GCP_PROJECT`（GCP Project ID）

### 任务 1B：在 Cloudflare 买一个域名并创建 API Token
1. 登录 [Cloudflare Dashboard](https://dash.cloudflare.com/) → **Domain Registration → Register Domains**，购买任意一个 `.com` 域名（约 \$10/年）。
2. 在该域名首页右侧栏记下 **Zone ID** 和 **Account ID**。
3. 进入右上角头像 → **My Profile → API Tokens → Create Token → Create Custom Token**，配置以下 **3 条权限**：
   - `Zone` → `DNS` → `Edit`（限定到刚买的这个域名）
   - `Account` → `Workers Scripts` → `Edit`
   - `Zone` → `Workers Routes` → `Edit`（限定到刚买的这个域名）
4. 生成后复制 Token。
5. **发给 Agent**：
   - `DOMAIN`（例如 `myjumper.com`）
   - `CF_ACCOUNT_ID`
   - `CF_ZONE_ID`
   - `CF_API_TOKEN`

### 任务 1C：在 ZoroCloud 买一台洛杉矶住宅机
1. 登录 ZoroCloud，进入 **美国 BGP 云服务器（原生双 ISP）** 分类，购买最低配 **`US-BGP-Mini`**（洛杉矶原生双 ISP 住宅 IPv4，约 ¥34.80/月，1,000 GB/月流量）；
2. 系统镜像选择 **Ubuntu 24.04 LTS**（或 Debian 12）。
3. 开机后在面板查看机器的公网 IPv4、SSH 端口和初始 `root` 密码。
4. **发给 Agent**：
   - `ZORO_IP`
   - `ZORO_SSH_PORT`
   - 初始 `root` 密码（Agent 写入本机 Ed25519 公钥并禁用密码登录后，该密码立即作废）

> **Agent 提醒话术模板**：当你把上述 3 组信息发回给 Agent 后，接下来的阶段 2、3、4 全部由 Agent 自动执行，你无需手动敲任何服务器命令。

---

## 阶段 2：开通 GCP 入口机、防火墙与 Cloudflare 探活 `[Agent 来做]`

Agent 拿到阶段 1 信息后自动执行：

1. **创建两台 GCP 静态 IP 与实例**：
   - `jumper-la`：`us-west2-a`，`e2-micro`，Ubuntu 24.04，10 GB 标准盘，标签 `jumper-node`；
   - `jumper-sg`：`asia-southeast1-b`，`e2-micro`，Ubuntu 24.04，10 GB 标准盘，标签 `jumper-node`。
2. **创建 3 条 GCP 防火墙规则**（仅作用于 `jumper-node`）：
   - `allow-jumper-iap-ssh`（优先级 900）：仅 `35.235.240.0/20` 可连 `tcp:22`；
   - `deny-jumper-public-ssh`（优先级 950）：拒绝 `0.0.0.0/0` 访问 `tcp:22`；
   - `allow-jumper-proxy`（优先级 1000）：放行 `0.0.0.0/0` 访问 `tcp:443,tcp:10443,udp:8443`。
3. **配置 Cloudflare DNS 与 Worker**：
   - 添加 **DNS Only（灰云）** `A` 记录：`la.<DOMAIN> → <GCP_LA_IP>`、`sg.<DOMAIN> → <GCP_SG_IP>`；
   - 添加 **Proxied（橙云）** `A` 记录：`check.<DOMAIN> → 192.0.2.1`（Worker 路由占位）；
   - 部署 [verify-res-ip-worker.js](../templates/cloudflare/verify-res-ip-worker.js) 并绑定 `check.<DOMAIN>/verify-res-ip`，设置环境变量 `EXPECTED_RES_IP=<ZORO_IP>`。

---

## 阶段 3：生成密钥、渲染配置并部署三台节点 `[Agent 来做]`

Agent 自动完成全部密钥生成与服务端部署：

1. 在本地 `$JUMPER_HOME/.secrets.env`（权限 `0600`）写入全部连接参数和全新随机生成的：
   - 3 组 VLESS UUID + REALITY X25519 密钥对（伪装目标固定 `www.apple.com`）+ 8 位 hex `short_id`；
   - 2 组 Hysteria 2 密码 + `salamander` 混淆密码；
   - 1 个 16 字节 Base64 Shadowsocks-2022 PSK。
2. 运行 `python3 ./scripts/render-configs.py`，从唯一数据源一次性渲染出：
   - 6 份 `sing-box` 服务端 JSON；
   - `client/mihomo-jumper.yaml`（macOS Clash Verge Rev）；
   - `client/ios-jumper.yaml`（iOS / iPadOS Stash）；
   - `client/pf/`（macOS `pf` 防裸连规则与纯中国大陆 IPv4/IPv6 CIDR 表）。
3. 在三台机器上执行 `scripts/bootstrap-node.sh` 安装 `sing-box`、`vnStat` 并开启 BBR + 32 MB 网络缓冲。
4. 通过 `scripts/deploy-node-unit.sh` 为全部 6 个实例创建独立最小权限系统用户与 `systemd` 加固配置并启动：
   - **ZoroCloud**：写入本机 Ed25519 公钥、关闭 SSH 密码登录、启用 UFW（仅放行 `<GCP_LA_IP>` 访问 `28443/tcp+udp` 与 `<ZORO_SSH_PORT>/tcp`）、启动 `sing-box@residential`；
   - **GCP LA**：启动 `sing-box@vault`、`sing-box@vault-hy2`、`sing-box@daily`；
   - **GCP SG**：启动 `sing-box@reality`、`sing-box@hy2`。
5. 执行 `scripts/healthcheck.sh` 确认 6/6 服务全部 `active` 且 ACME TLS 证书已自动签发。

---

## 阶段 4：云端全链路与 Fail-Closed 混沌验收 `[Agent 来做]`

Agent 运行 `python3 ./scripts/verify-cloud-e2e.py` 完成 4 阶段实测（**全程不碰你本机的代理**）：
1. 验证 `VAULT-1Hop-REALITY`、`VAULT-1Hop-Hy2` 出口均为 `<ZORO_IP>` 且 `verify-res-ip` 返回 `204`；`DAILY` 返回 `<GCP_LA_IP>` 且 `403`；
2. 验证 `SG-REALITY`、`SG-Hy2` 与两跳链 `SG → LA-Vault` 全通且出口仍为 `<ZORO_IP>`；
3. 验证 5 个入口的 30 项私网 / 云 Metadata / VPC SSH / IPv6 SOCKS5 拦截全部生效，且 ZoroCloud 端口与 GCP 公网 22 端口公网不可达；
4. **混沌演练**：临时停掉 ZoroCloud `sing-box@residential`，验证 Vault 全部域名与裸 IP 请求 100% 阻断（零机房 IP 泄漏）、Daily 不受影响，随后自动恢复并再次断言 `204`。

全部通过后，Agent 向你汇报「云端已验收通过，可以接入手机和电脑」。

---

## 阶段 5：手机 / 平板接入（iOS / iPadOS · Stash）`[人来做]`

1. **安装软件**：在美区 App Store 购买并安装 **Stash**（版本 `>= 3.6`）。
2. **传输配置**：Agent 在 Mac 上用 Finder 打开并选中 `client/ios-jumper.yaml`，你直接用 **AirDrop** 发送到 iPhone / iPad，在 Stash 中选择导入并激活（切勿通过公网链接传输）。
3. **检查 3 个必填设置**：
   - 首页右上角模式为 **规则（Rule）**；
   - 打开 **按需连接（On-Demand）**；
   - **必填**：进入 **设置 → 网络**，开启 **「启用 Tunnel IPv6 路由 (IPv6 Tunnel Routing)」**（确保国内抖音移动 IPv6 正常直连、海外 IPv6 全部拦截）。
4. **策略组建议**：
   - `🏦 受保护通道(纯住宅)` 保持选在 **`⚡ 住宅自动容灾`**（不要手动锁死单节点，这样 Hy2 遇移动临时限流会自动切两跳 TCP，恢复后又会自动切回）；
   - `🎬 流媒体与大流量` 默认走新加坡，如果你在手机上刷 X/YouTube 遇到加载慢或风控，直接点选 **`🏦 受保护通道(纯住宅)`** 即可（Stash 会记住选择，零额外现金开销）。
5. **验收**：打开微信 / 抖音 / B 站确认国内秒开；打开 Claude App 确认对话正常。

---

## 阶段 6：电脑接入（macOS · Clash Verge Rev + `pf` 防裸连）`[人机协作]`

### 6.1 `[Agent 来做]` 预装与干跑校验
Agent 帮你安装（或检查）**Clash Verge Rev**，把 `client/mihomo-jumper.yaml` 同步进 Clash Verge 配置目录，并在该 Profile 的专属 Merge（如 `mjumper00001.yaml`）写入 `dns: { ipv6: false }`（覆盖 Clash Verge Rev 2.5.x 内置 TUN 增强在顶层 `ipv6: true` 时强制开启的 `dns.ipv6: true`），然后运行：
- `verge-mihomo -t` 确认配置 0 报错；
- `./scripts/pf-killswitch.sh test` 确认 macOS `pf` 防火墙规则干跑通过（**此时不启用**）。

### 6.2 `[人来做]` 按安全顺序切换（防止空窗期裸连）
1. **先用 `⌘Q` 彻底退出 Claude Desktop**，并停止所有终端里的 `claude` 进程；
2. **断开并退出旧 VPN / 旧代理软件**；
3. 打开 **Clash Verge Rev**：
   - 左侧 **订阅（Profiles）** 确认选中已导入的 Jumper 配置（后续修改本地 Profile 或 Merge 后，需在界面重新点击激活该配置，通过 Verge 原生 Service staging 流程生效）；
   - 左侧 **代理（Proxies）** 确认顶部为 **规则（Rule）** 模式，`🏦 受保护通道(纯住宅)` 选在 **`⚡ 住宅自动容灾`**，`💼 国际办公 (Lark)` 默认选 `🇸🇬 新加坡入口组`（美区 `usttp` 租户白天可按需手切 `🇺🇸 DAILY-1Hop-REALITY (LA)`）；
   - 左侧 **设置（Settings）** 打开 **虚拟网卡模式（TUN Mode）**（弹出安装服务模式提示时输入 Mac 开机密码授权，确认 TUN 堆栈为 `Mixed`、严格路由开启）；
   - **关闭系统代理（System Proxy）**（纯 TUN 接管最干净），打开 **开机自启（Auto Launch）**。

### 6.3 `[Agent 来做]` 本机验收
告诉 Agent「已经开好了，帮我验收」，先不要打开 Claude。Agent 在终端跑 5 项实测：
- `https://check.<DOMAIN>/verify-res-ip` 返回 `204`；
- `https://api.ipify.org` 返回 `<ZORO_IP>`；
- `127.0.0.1:17890`（`vault-mixed`）返回 `204`；
- 国内测 IP 站点返回国内直连，`https://api.github.com/zen` 返回 `200`；
- 直连海外裸 IPv6（如 `https://[2606:4700:4700::1111]/`）被直接拦截。

### 6.4 `[人来做]` 武装 `pf` 内核级防裸连（强烈推荐）
验收全绿后，在终端执行以下两行（输入开机密码）：
```bash
sudo ./scripts/pf-killswitch.sh enable
sudo ./scripts/pf-killswitch.sh install-boot
```
看到 `ENABLED & VERIFIED` 与 `INSTALLED & VERIFIED` 后，再重新打开 Claude Desktop / Claude Code。至此，**电脑与手机彻底统一在同一美区纯住宅出口 IP，全程 Fail-Closed**。

> **临时解除 `pf` 防火墙（例如连酒店认证 Wi-Fi 或临时换公司 VPN）**：先退出 Claude，再执行 `sudo ./scripts/pf-killswitch.sh disable`；用完再执行 `enable` 即可。
