---
name: jumper-vpn
description: >-
  Guides human-agent collaboration to deploy, verify, and operate Jumper — a
  Fail-Closed, residential-IP cross-border VPN stack (GCP LA + GCP SG + ZoroCloud
  LA Dual-ISP + Cloudflare Worker + sing-box + macOS Clash Verge Rev + iOS Stash).
  Use when the user asks to design, set up, deploy, audit, or troubleshoot a
  self-hosted VPN with strict US residential IP isolation for Claude, Codex, or
  US financial services.
---

# Jumper VPN — 人机协作部署与运维 Skill

本 Skill 封装了一套**固定选型、零废话、生产级 Fail-Closed** 的自建跨境 VPN 部署流程。采用「**人负责购买/授权云资源，Agent 负责全部自动化建机、配密钥、写规则、部署与混沌验收**」的协作模式。

> **固定默认技术栈（不向用户抛多选菜单；若用户主动要求替换云商或软件，由其自行适配）**：
> - **美西入口**：GCP `e2-micro`（`us-west2-a` 洛杉矶，Ubuntu 24.04）
> - **亚太入口**：GCP `e2-micro`（`asia-southeast1-b` 新加坡，Ubuntu 24.04）
> - **纯住宅落地**：ZoroCloud `US-BGP-Mini`（洛杉矶原生双 ISP 住宅 IPv4，Ubuntu 24.04）
> - **域名与探活**：Cloudflare Registrar（`.com` 域名）+ Cloudflare Worker（`check.<DOMAIN>/verify-res-ip`）
> - **服务端代理**：`sing-box`（`>= 1.14`，6 个最小权限隔离 `systemd` 实例）
> - **macOS 客户端**：Clash Verge Rev（Mihomo 内核 + TUN + Service Mode + 可选 `pf` 防裸连）
> - **iOS / iPadOS 客户端**：Stash（`>= 3.6` + On-Demand + Tunnel IPv6 Routing）

## 必读参考文档（按需加载）

- **架构原理、安全模型与成本账本**：[references/architecture.md](./references/architecture.md)
- **面向人类的极简分步协作手册（含标准提问话术）**：[references/setup-guide.md](./references/setup-guide.md)
- **完整代理配置模板索引与规则说明**：[references/client-configs.md](./references/client-configs.md)

## 硬性安全边界（全程必须遵守）

1. **绝不在未经用户明确同意前修改或开启用户本机代理 / TUN / `pf` 防火墙**；全部云端验证在云端节点之间完成。
2. **绝不在对话或版本控制文件中打印真实密钥**（UUID、私钥、密码、PSK、API Token）。所有凭据写入本地工作区 `.secrets.env`（权限 `0600`）并纳入 `.gitignore`。
3. **手机端配置仅允许通过本机 AirDrop 传输**，严禁生成公网订阅链接或上传第三方网盘。
4. **先通过云端 4 阶段自动化验收（含住宅断线 Fail-Closed 混沌测试）再交付客户端配置**。

---

## 六阶段人机协作工作流

执行部署时，严格按以下 6 个阶段推进。每到 **`[等待人类操作]`** 检查点，向用户发出清晰、单一路径的指令（详细文案见 [references/setup-guide.md](./references/setup-guide.md)），拿到回传信息并核验无误后再进入下一阶段。

### 阶段 0：本机环境检查与工作区初始化 `[Agent]`

1. 确定部署工作区目录（默认当前目录，记为 `JUMPER_HOME`），确保 `.gitignore` 已忽略 `.secrets.env`、`secrets/`、`client/`。
2. 检查本机依赖：`gcloud`、`ssh-keygen`、`python3`、`curl`、`openssl`；检查 `gcloud auth list` 是否已登录目标 GCP 账号。
3. 生成运维专用 Ed25519 密钥对（`secrets/id_ed25519_zoro_ops`，仅存本机，绝不上传至任何中转机）：
   ```bash
   mkdir -p "$JUMPER_HOME/secrets" && chmod 700 "$JUMPER_HOME/secrets"
   ssh-keygen -t ed25519 -N "" -C "jumper-zoro-ops" -f "$JUMPER_HOME/secrets/id_ed25519_zoro_ops"
   ```

### 阶段 1：准备三项云端资源 `[等待人类操作]`

向用户清晰提出以下 3 项准备任务（逐项给出具体购买规格与所需字段，详见 [references/setup-guide.md](./references/setup-guide.md)）：

1. **GCP 账号与项目**：确保已开通结算（或有赠金），运行 `gcloud auth login` 登录；回传 `<GCP_ACCOUNT>` 和 `<GCP_PROJECT>`。
2. **Cloudflare 域名与 API Token**：在 Cloudflare Registrar 购买一个 `.com` 域名，并创建一个 API Token（权限：`Zone → DNS → Edit` + `Account → Workers Scripts → Edit` + `Zone → Workers Routes → Edit`）；回传 `<DOMAIN>`、`<CF_ACCOUNT_ID>`、`<CF_ZONE_ID>` 和 `<CF_API_TOKEN>`。
3. **ZoroCloud 洛杉矶住宅机**：在 ZoroCloud 购买 1 台 **`US-BGP-Mini`（洛杉矶原生双 ISP 住宅，Ubuntu 24.04）**；回传 `<ZORO_IP>`、`<ZORO_SSH_PORT>` 及初始 root 密码（部署完公钥后会立即禁用密码登录）。

### 阶段 2：开通 GCP 入口节点、防火墙与 Cloudflare 探活 `[Agent]`

收到阶段 1 信息并验证 `gcloud` 可用后，全部由 Agent 自动完成：

1. 创建 2 台 GCP 节点（均绑定 `--tags=jumper-node` 与静态外网 IPv4，Ubuntu 24.04 LTS，10 GB 标准盘）：
   - `jumper-la`：`us-west2-a`，`e2-micro` → 记录 `<GCP_LA_IP>`
   - `jumper-sg`：`asia-southeast1-b`，`e2-micro` → 记录 `<GCP_SG_IP>`
2. 创建 3 条仅作用于 `jumper-node` 的 GCP VPC 防火墙规则（不干扰同项目其他机器）：
   - Priority `900`：`allow-jumper-iap-ssh` — 仅允许 `35.235.240.0/20` 访问 `tcp:22`
   - Priority `950`：`deny-jumper-public-ssh` — 显式拒绝 `0.0.0.0/0` 访问 `tcp:22`
   - Priority `1000`：`allow-jumper-proxy` — 允许 `0.0.0.0/0` 访问 `tcp:443,tcp:10443,udp:8443`
3. 通过 Cloudflare API 配置 DNS 与 Worker：
   - 创建两条 **DNS Only（灰云，关闭代理）** `A` 记录：`la.<DOMAIN> → <GCP_LA_IP>`、`sg.<DOMAIN> → <GCP_SG_IP>`；
   - 部署 [templates/cloudflare/verify-res-ip-worker.js](./templates/cloudflare/verify-res-ip-worker.js) 为 Worker `jumper-res-check`，配置环境变量 `EXPECTED_RES_IP=<ZORO_IP>`，绑定路由 `check.<DOMAIN>/verify-res-ip`（`check.<DOMAIN>` 开启橙云 Proxied）。

### 阶段 3：生成密钥、渲染配置并部署三台节点 `[Agent]`

1. 参考 [templates/.secrets.env.example](./templates/.secrets.env.example) 生成全新随机凭据并写入 `$JUMPER_HOME/.secrets.env`（`chmod 600`）：
   - 3 组 VLESS UUID + REALITY X25519 密钥对（`sing-box generate reality-keypair`）+ 8 位 hex `short_id`；
   - 2 组 Hysteria 2 密码 + `salamander` 混淆密码；
   - 1 个 16 字节 Base64 Shadowsocks-2022 PSK（`openssl rand -base64 16`）。
2. 执行渲染脚本生成全部 6 份服务端 JSON、Mac/iOS 客户端配置与 macOS `pf` 文件：
   ```bash
   JUMPER_HOME="$JUMPER_HOME" python3 ./scripts/render-configs.py
   ```
3. 初始化三台服务器（运行 [scripts/bootstrap-node.sh](./scripts/bootstrap-node.sh) 安装 `sing-box` + BBR + 32 MB 缓冲 + `vnStat`）：
   - **ZoroCloud**：先将本机 `secrets/id_ed25519_zoro_ops.pub` 写入 `/root/.ssh/authorized_keys`，禁用 SSH 密码登录，配置 UFW **默认拒绝一切入站、仅放行来自 `<GCP_LA_IP>` 的 `28443/tcp+udp` 与 `<ZORO_SSH_PORT>/tcp`**，部署 `sing-box@residential`（独立用户 `sb-residential`）。
   - **GCP LA**：使用 [scripts/deploy-node-unit.sh](./scripts/deploy-node-unit.sh) 部署 3 个独立隔离实例：`sing-box@vault`（`443/tcp`）、`sing-box@vault-hy2`（`8443/udp`）、`sing-box@daily`（`10443/tcp`）。
   - **GCP SG**：部署 2 个独立隔离实例：`sing-box@reality`（`443/tcp`）、`sing-box@hy2`（`8443/udp`）。
4. 运行 [scripts/healthcheck.sh](./scripts/healthcheck.sh) 确认 3 台机器、6 个实例全部 `active`，并确认 `la.<DOMAIN>` 与 `sg.<DOMAIN>` 的 Let's Encrypt ACME 证书签发成功。

### 阶段 4：云端全链路与 Fail-Closed 混沌验收 `[Agent]`

在向用户交付客户端配置前，必须运行 [scripts/verify-cloud-e2e.py](./scripts/verify-cloud-e2e.py) 并确认全部通过：
- Phase 1：`VAULT-1Hop-REALITY`、`VAULT-1Hop-Hy2` 出口必须为 `<ZORO_IP>` 且 `verify-res-ip` 返回 `204`；`DAILY-1Hop-REALITY` 返回 `<GCP_LA_IP>` 且 `403`；30 项私网 / GCP Metadata / VPC SSH / IPv6 SOCKS5 拦截全通过；ZoroCloud 端口与 GCP 公网 22 端口公网探测超时。
- Phase 2：`SG-REALITY`、`SG-Hy2` 及两跳链 `SG → LA-Vault` 全部返回 `<ZORO_IP>` + `204`。
- Phase 3（Fail-Closed 混沌演练）：临时停掉 ZoroCloud `sing-box@residential`，验证 Vault 全部请求 100% 失败（零机房 IP 泄漏），同时 Daily 通道不受影响，随后自动拉起恢复。
- Phase 4：恢复后再次断言 `<ZORO_IP>` + `204`。

### 阶段 5：移动端接入（iPhone / iPad · Stash）`[人机协作]`

1. **Agent**：用 Finder 高亮打开 `$JUMPER_HOME/client/ios-jumper.yaml`，提示用户通过 AirDrop 发送到 iPhone / iPad。
2. **人**：在 App Store 安装 **Stash**（`>= 3.6`）→ 接收文件导入 → 确认模式为 **规则（Rule）** → 打开 **按需连接（On-Demand）** → **必填**：进入 **设置 → 网络** 开启 **「启用 Tunnel IPv6 路由 (IPv6 Tunnel Routing)」** → 保持 `🏦 受保护通道(纯住宅)` 选在 **`⚡ 住宅自动容灾`**（如在移动晚高峰刷 X/YouTube，可直接在面板把 `🎬 流媒体与大流量` 也选为 `🏦 受保护通道(纯住宅)`）。
3. **验证**：打开国内 App（如微信/抖音/B 站）确认秒开且不走代理；访问 `https://check.<DOMAIN>/verify-res-ip` 或 Claude App 确认出口为住宅 IP。

### 阶段 6：macOS 客户端接入（Clash Verge Rev + `pf` 防裸连）`[人机协作]`

1. **Agent**：将 `$JUMPER_HOME/client/mihomo-jumper.yaml` 导入或同步为 Clash Verge Rev 配置，并在该 Profile 的专属 Merge（如 `mjumper00001.yaml`）写入 `dns: { ipv6: false }`（覆盖 Clash Verge Rev 内置 TUN 增强在顶层 `ipv6: true` 时强制开启的 `dns.ipv6: true` 与 `2001:2::/64` Fake-IPv6 池），用 `verge-mihomo -t` 干跑校验通过；运行 `./scripts/pf-killswitch.sh test` 干跑校验 `pf` 锚点语法与顺序（**不启用**）。
2. **人**（严格按顺序防切换空窗漏 IP）：
   - 先 **`⌘Q` 彻底退出 Claude Desktop** 并停止终端 `claude`；
   - 断开并退出旧 VPN / 代理；
   - 打开 **Clash Verge Rev** → 确认选中配置与 **规则（Rule）** 模式 → 打开 **虚拟网卡模式（TUN Mode）**（按弹窗输入开机密码自动安装服务模式 Service Mode）→ **关闭系统代理（System Proxy）** → 打开 **开机自启（Auto Launch）**。
3. **Agent**（收到用户「开好了」后）：在终端实测验证 `check.<DOMAIN>/verify-res-ip` 返回 `204`、`api.ipify.org` 返回 `<ZORO_IP>`、`127.0.0.1:17890` 返回 `204`、国内站点直连、GitHub 走新加坡、海外裸 IPv6 被拦截。
4. **人（推荐加固）**：在终端执行以下两行武装内核级防裸连防火墙（重启/休眠/代理崩溃时零裸连），确认通过后再打开 Claude：
   ```bash
   sudo "$JUMPER_HOME/scripts/pf-killswitch.sh" enable
   sudo "$JUMPER_HOME/scripts/pf-killswitch.sh" install-boot
   ```
