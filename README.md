# Jumper VPN Skill

[![License: MITNC-1.0](https://img.shields.io/badge/License-MITNC--1.0-red.svg)](LICENSE)

一套可直接交给 AI Coding Agent（Antigravity / Claude Code / Codex 等）协作部署的**自建跨境住宅出口 VPN 方案与 Skill**，专为解决中国大陆（尤其是中国移动家宽 / 5G 双栈网络）稳定、零漏 IP 访问 Claude（Desktop / CLI / iOS App）、Codex、美区金融服务而设计。

> **设计原则：只给一套经过生产实战验证的默认最优组合，不做选择困难症菜单。**
> 如需替换为其他云商、住宅机或代理客户端，可基于本仓库架构与模板自行适配。

---

## 默认固定技术栈

| 组件 | 默认选型 | 角色与原因 |
|---|---|---|
| 美西入口节点 | **Google Cloud (GCP)** `e2-micro`（`us-west2-a` 洛杉矶，Ubuntu 24.04） | 跨境接入中转，承载 REALITY + Hysteria 2 住宅入口与日常美区入口 |
| 亚太入口节点 | **Google Cloud (GCP)** `e2-micro`（`asia-southeast1-b` 新加坡，Ubuntu 24.04） | 亚太高速直出 + 两跳容灾前置跳板（经 GCP 内网光纤转 LA） |
| 纯住宅落地节点 | **ZoroCloud** `US-BGP-Mini`（洛杉矶原生双 ISP 住宅 IPv4，Ubuntu 24.04） | 独享静态住宅 IP，仅接受来自 GCP LA 入口的加密流量，公网不可直连 |
| 域名与探活 | **Cloudflare Registrar**（任意 `.com` 域名）+ **Cloudflare Worker** | ACME TLS 证书 DNS-01 签发 + 出口 IP 强校验（仅住宅 IP 返回 `204`，否则 `403`） |
| 服务端核心 | **`sing-box`**（`>= 1.14`，三节点共 6 个最小权限隔离 `systemd` 实例） | 物理拆分「受保护住宅平面（无 `direct` 出站）」与「日常平面」 |
| macOS 客户端 | **Clash Verge Rev**（Mihomo 内核 + TUN + Service Mode + macOS `pf` 防裸连） | 进程级强锁 Claude + 默认住宅 `MATCH` 兜底 + 内核级防裸连 Kill-Switch |
| iOS / iPadOS 客户端 | **Stash**（`>= 3.6` + On-Demand + Tunnel IPv6 Routing） | 与桌面端统一出口 IP，兼容国内 App（含抖音移动 IPv6）直连 |

---

## 核心特性

- **服务端物理级 Fail-Closed**：洛杉矶住宅入口实例（`sing-box@vault`、`sing-box@vault-hy2`）配置中**不存在 `direct` 出站**，住宅节点离线直接断网，绝不静默降级为机房 IP。
- **客户端默认纯住宅兜底（Default-Vault）**：不靠穷举敏感服务域名，而是只对明确信任的中国大陆流量与高频开发/流媒体开白名单，其余一切未知海外域名、第三方风控 SDK、裸 IP 全部落入 `MATCH` 锁定纯住宅 IP；macOS 额外叠加 `PROCESS-PATH-REGEX` 进程级强锁。
- **专治移动晚高峰丢包**：所有自动容灾组采用 **Hysteria 2（UDP QUIC + `salamander` + 自适应 BBR）优先的 `fallback` 策略**（规避 `url-test` 在 TCP 丢包时被单包低延迟误导），UDP 被运营商临时掐断时自动跌落至「新加坡 → 洛杉矶」两跳 TCP:443。
- **双栈 IPv6 精准分流**：放行中国大陆原生 IPv6 直连（避免抖音等 App HTTPDNS 断网），同时在客户端、服务端及 macOS `pf` 层全面拦截海外 IPv6，杜绝移动原生 IPv6 旁路泄漏。
- **全流程人机协作 + 自动化混沌验收**：明确划分「人买机器/填凭据」与「Agent 建云资源/配服务/跑 4 阶段 E2E 含断线演练」，绝不在未经用户确认前修改本机代理。

---

## 目录结构

```text
.
├── README.md
├── .gitignore
└── skills/
    └── jumper-vpn/
        ├── SKILL.md                          # Agent Skill 主入口（人机协作 SOP）
        ├── references/
        │   ├── architecture.md               # 完整架构设计（拓扑、安全模型、分流与成本）
        │   ├── setup-guide.md                # 极简人机协作分步指南（按阶段明确人和 Agent 各自做什么）
        │   └── client-configs.md             # 服务端与客户端完整配置文件说明
        ├── templates/                        # 100% 脱敏、与生产一致的完整配置模板
        │   ├── .secrets.env.example
        │   ├── server/                       # 6 个 sing-box 服务端实例模板
        │   ├── cloudflare/                   # verify-res-ip Worker 源码
        │   ├── client/                       # Clash Verge Rev (Mac) + Stash (iOS) 完整配置模板
        │   └── pf/                           # macOS PF 内核级防裸连规则与开机 LaunchDaemon 模板
        └── scripts/                          # 零硬编码的参数化部署、渲染、巡检与验收脚本
```

---

## 如何使用这个 Skill

### 1. 安装到你的 Agent 工作区

将 `skills/jumper-vpn/` 复制到以下任一目录：

- **项目级**：`<your-workspace>/.agents/skills/jumper-vpn/`
- **全局级（Antigravity）**：`~/.gemini/config/skills/jumper-vpn/`

### 2. 直接对 Agent 说

> 「帮我按 `jumper-vpn` skill 从零搭建我的自建住宅出口 VPN，需要我买域名或机器的时候告诉我具体怎么买、给你什么信息。」

Agent 会按 `SKILL.md` 的 6 个阶段一步步推进，在需要人类注册/购买/登录的节点停下来给出清晰操作清单，并在云端全链路与 Fail-Closed 演练 100% 通过后再交付客户端配置。

---

## 安全提醒

- 本仓库内所有模板与脚本均不含任何真实密钥、IP、域名或账号。
- 实际部署生成的 `.secrets.env`、`secrets/`、`client/generated/` 包含私钥与节点凭据，已在 `.gitignore` 中严格忽略，**切勿提交到公开仓库**。
- 传输手机端 `ios-jumper.yaml` 时，仅使用本机 **AirDrop**，切勿上传到公网订阅链接或第三方网盘。

---

## License

本项目采用 [MIT + NO CLAUDE License (MITNC-1.0)](LICENSE)（SPDX: `LicenseRef-MITNC-1.0`）。
