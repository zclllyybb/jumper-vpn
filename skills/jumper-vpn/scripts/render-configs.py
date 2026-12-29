#!/usr/bin/env python3
"""Jumper VPN — Single Source of Truth Config Renderer.

Reads `$JUMPER_HOME/.secrets.env` (or `--env`) and renders:
  1. 6 isolated sing-box server JSON configs (`secrets/rendered/*.json`)
  2. macOS Clash Verge Rev / Mihomo profile (`client/mihomo-jumper.yaml`)
  3. iOS / iPadOS Stash 3.6+ profile (`client/ios-jumper.yaml`)
  4. macOS PF Fail-Closed Kill-Switch anchor, LaunchDaemon plist, and pure CN CIDR tables (`client/pf/`)

Optionally pass `--export-templates <dir>` with `templates/.secrets.env.example` to
regenerate sanitized open-source templates without downloading CIDR tables or syncing
to local Clash Verge Rev.
"""
import argparse
import ipaddress
import json
import os
import urllib.request
from pathlib import Path

REALITY_SNI = "www.apple.com"
RULES_SHA = "8600f4938937951c63ab77764e067cc0254ba858"
MRS_BASE = f"https://fastly.jsdelivr.net/gh/MetaCubeX/meta-rules-dat@{RULES_SHA}"

PRIVATE_AND_METADATA_CIDRS = [
    "0.0.0.0/8",
    "10.0.0.0/8",
    "100.64.0.0/10",
    "127.0.0.0/8",
    "169.254.0.0/16",
    "172.16.0.0/12",
    "192.168.0.0/16",
]

INTERNAL_DOMAINS = [
    "google.internal",
    "internal",
    "local",
    "localhost",
]

LARK_GROUP_NAME = "💼 国际办公 (Lark)"

# Dedicated international Lark domains + verified US TTP regional suffix.
# Single source of truth for macOS/iOS routing rules, macOS fake-ip-filter (rule mode),
# and macOS nameserver-policy. Domestic Feishu (feishu.cn / feishucdn.com / ordinary *.larkoffice.com)
# remains in cn_domain -> DIRECT.
LARK_DOMAINS = [
    "larksuite.com",
    "larksuitecdn.com",
    "larksuitepkg.com",
    "larksuite-us.com",
    "larkenterprise.com",
    "larkplatform.us",
    "larkmeetings.com",
    "usttp.larkoffice.com",
    "rtc-us-ttp.com",
]

LARK_PROXY_GROUP = f"""  - name: "{LARK_GROUP_NAME}"
    type: select
    proxies:
      - "🇸🇬 新加坡入口组"
      - "🇺🇸 DAILY-1Hop-REALITY (LA)"
      - "🌐 日常美区组\""""

LARK_CN_ACCEL_DOMAINS = {"larksuite.com"}

LARK_MAC_RULES = (
    "  # 国际版 Lark 专用域名（排在 cn_domain 之前，不消耗住宅配额；larksuite.com 通过 AND(cn_ip) 让带字节境内加速专线的视频/文件/API 子域直连，无国内入口的海外 Akamai 子域自动走代理永不撞 pf 死锁；国内飞书 feishu.cn / 普通 larkoffice.com 仍走直连）\n"
    + "\n".join(
        f"  - AND,((DOMAIN-SUFFIX,{d}),(RULE-SET,cn_ip)),DIRECT\n  - DOMAIN-SUFFIX,{d},{LARK_GROUP_NAME}"
        if d in LARK_CN_ACCEL_DOMAINS
        else f"  - DOMAIN-SUFFIX,{d},{LARK_GROUP_NAME}"
        for d in LARK_DOMAINS
    )
)

LARK_IOS_RULES = (
    "  # 国际版 Lark 专用域名（排在 cn_domain 之前，不消耗住宅配额；国内飞书 feishu.cn / 普通 larkoffice.com 仍走直连）\n"
    + "\n".join(f"  - DOMAIN-SUFFIX,{d},{LARK_GROUP_NAME}" for d in LARK_DOMAINS)
)

# Microsoft Teams meetings (official M365 Endpoint ID 11/12/127 + personal/guest teams.live.com).
# Routed via 💼 国际办公 (Lark) (SG) so Traffic Manager assigns Azure Singapore media relays (52.114.x.x)
# and UDP 3478-3481 bare-IPv4 media avoids high-latency LA residential detour & quota burn.
TEAMS_MEETING_DOMAINS = [
    "teams.microsoft.com",
    "teams.cloud.microsoft",
    "teams.live.com",
    "lync.com",
    "skype.com",
]

TEAMS_MEDIA_CIDRS = [
    "52.112.0.0/14",
    "52.122.0.0/15",
]

TEAMS_MEETING_RULES = (
    "  # Microsoft Teams 会议信令与官方媒体中继段（M365 Endpoint ID 11/12/127；走新加坡让 GeoDNS 落 Azure 新加坡节点，同时覆盖客户端与浏览器开会，不烧住宅配额）\n"
    + "\n".join(
        [f"  - DOMAIN-SUFFIX,{d},{LARK_GROUP_NAME}" for d in TEAMS_MEETING_DOMAINS]
        + [f"  - IP-CIDR,{cidr},{LARK_GROUP_NAME},no-resolve" for cidr in TEAMS_MEDIA_CIDRS]
    )
)

# Google Meet dedicated signaling/API/TURN domains + official IPv4 media ranges
# (Google Workspace Admin Help 1279090 Step 2 & Step 3).
# Intentionally excludes IPv6 media CIDRs (SG servers reject IPv6; local IP-CIDR6,::/0,REJECT
# triggers 0ms WebRTC ICE IPv4 fallback) and excludes shared Google auth/BotGuard/AI domains
# (accounts.google.com, clients6.google.com, googleapis.com) which stay locked to VAULT.
GOOGLE_MEET_SUFFIX_DOMAINS = [
    "meet.google.com",
    "turns.goog",
]

GOOGLE_MEET_EXACT_DOMAINS = [
    "meetings.googleapis.com",
    "hangouts.googleapis.com",
    "meet.googleapis.com",
]

GOOGLE_MEET_MEDIA_CIDRS = [
    "74.125.250.0/24",
    "74.125.247.128/32",
    "142.250.82.0/24",
]

GOOGLE_MEET_RULES = (
    "  # Google Meet 会议信令、TURN SNI 与官方纯 IPv4 媒体段（Workspace + 个人账号；走新加坡 GCP 骨干直入 Google 边缘，保留 accounts/clients6 等认证风控域在纯住宅；不放行 IPv6 段以便本地 0ms 切 IPv4）\n"
    + "\n".join(
        [f"  - DOMAIN-SUFFIX,{d},{LARK_GROUP_NAME}" for d in GOOGLE_MEET_SUFFIX_DOMAINS]
        + [f"  - DOMAIN,{d},{LARK_GROUP_NAME}" for d in GOOGLE_MEET_EXACT_DOMAINS]
        + [f"  - IP-CIDR,{cidr},{LARK_GROUP_NAME},no-resolve" for cidr in GOOGLE_MEET_MEDIA_CIDRS]
    )
)

# Zoom official commercial/gov domains (excludes domestic zoom.com.cn which stays in cn_domain -> DIRECT).
# macOS only: bare-IPv4 UDP 8801-8810 (Zoom MMR media) and zoom.us.app process fallback sit after
# VAULT/cn_ip/IPv6 REJECT and before MATCH so dynamic AWS/Zoom media IPs need no brittle CIDR list.
# Intentionally omitted on iOS Stash (no AND/PROCESS rules) to avoid signaling-SG / media-LA hairpin.
ZOOM_MEETING_DOMAINS = [
    "zoom.us",
    "zoom.com",
    "zoomgov.com",
]

ZOOM_MEETING_RULES = (
    "  # Zoom 国际会议 Web/客户端信令与官方静态资源（仅 macOS，配合尾部 UDP 8801-8810 与 zoom.us.app 兜底；国内 zoom.com.cn 仍走 cn_domain 直连）\n"
    + "\n".join(f"  - DOMAIN-SUFFIX,{d},{LARK_GROUP_NAME}" for d in ZOOM_MEETING_DOMAINS)
)

# Microsoft desktop static installer CDNs with Mainland China ISP edges (macOS only; login/auth domains stay untouched).
MS_CN_CDN_EXACT_DOMAINS = [
    "download.microsoft.com",
    "officecdn.microsoft.com",
    "download.visualstudio.microsoft.com",
    "vscode.download.prss.microsoft.com",
]

# Apple OS update & App Store / Xcode large-download CDNs served from Mainland China ISP edges.
# Single source of truth for macOS (fake-ip to block *.akadns.net/*.aaplimg.com CNAME leaks + CN DoH
# + AND(cn_ip)->DIRECT with SG fallback, with pf as final fail-closed guard) and iOS Stash
# (legacy fake-ip-filter + DIRECT, kept unchanged). Control/recovery domains
# (gdmf/osrecovery/swdownload.apple.com) resolve to non-CN 17.x IPs and are intentionally excluded.
APPLE_CN_CDN_EXACT_DOMAINS = [
    "updates.cdn-apple.com",
    "updates-http.cdn-apple.com",
    "swcdn.apple.com",
    "swdist.apple.com",
    "swscan.apple.com",
    "mesu.apple.com",
    "oscdn.apple.com",
    "appldnld.apple.com",
    "osxapps.itunes.apple.com",
    "iosapps.itunes.apple.com",
    "su.itunes.apple.com",
    "download.developer.apple.com",
]

APPLE_CN_CDN_SUFFIX_DOMAINS = [
    "mzstatic.com",
]

CN_SUPPLEMENT_DOMAINS = [
    "snssdk.com",
    "ctobsnssdk.com",
    "ttdns1.com",
    "ttdns2.com",
    "bytelb.com",
    "byteicdn.com",
    "byteair.com",
    "bytevcloudapi.com",
    "vcloudapi.com",
    "ttwebview.com",
    "toutiaopage.com",
    "doubaoapps.com",
    "zijiedj.com",
    "ibdxiguaimg.com",
    "ibdxiguastatic.com",
    "vecdnlb.com",
    "volcenginapi.com",
    "byteactivity13.com",
    "byteactivity14.com",
    "byteactivity15.com",
    "byteactivity16.com",
    "byte7bw.net",
    "bytegqpo.net",
    "byteq5k.com",
    "tiapi.net",
    "fengkongcloud.com",
    "amap.net",
]


def direct_hardened_rules() -> list[dict]:
    """Block BT, IPv6, internal/metadata domains, and private/metadata IPs pre- and post-DNS."""
    return [
        {"action": "sniff"},
        {"protocol": "bittorrent", "action": "reject"},
        {"ip_version": 6, "action": "reject"},
        {"domain_suffix": INTERNAL_DOMAINS, "action": "reject"},
        {"ip_is_private": True, "action": "reject"},
        {"ip_cidr": PRIVATE_AND_METADATA_CIDRS, "action": "reject"},
        {"action": "resolve", "strategy": "ipv4_only"},
        {"ip_is_private": True, "action": "reject"},
        {"ip_cidr": PRIVATE_AND_METADATA_CIDRS, "action": "reject"},
    ]


def load_env(path: Path) -> dict[str, str]:
    env: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        k, v = line.split("=", 1)
        env[k.strip()] = v.strip()
    return env


def write_text_if_changed(path: Path, content: str, mode: int) -> None:
    if path.exists() and path.read_text(encoding="utf-8") == content:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    os.chmod(path, mode)


def write_json(path: Path, data: dict, mode: int = 0o600) -> None:
    write_text_if_changed(path, json.dumps(data, indent=2) + "\n", mode)


def build_media_rule_providers(proxy_name: str | None = None) -> str:
    p_line = f'\n    proxy: "{proxy_name}"' if proxy_name else ""
    return f"""  youtube_domain:
    type: http
    behavior: domain
    format: mrs
    url: "{MRS_BASE}/geo/geosite/youtube.mrs"
    interval: 86400{p_line}
  twitter_domain:
    type: http
    behavior: domain
    format: mrs
    url: "{MRS_BASE}/geo/geosite/twitter.mrs"
    interval: 86400{p_line}
  telegram_domain:
    type: http
    behavior: domain
    format: mrs
    url: "{MRS_BASE}/geo/geosite/telegram.mrs"
    interval: 86400{p_line}
  telegram_ip:
    type: http
    behavior: ipcidr
    format: mrs
    url: "{MRS_BASE}/geo/geoip/telegram.mrs"
    interval: 86400{p_line}"""


def build_proxies_block(e: dict[str, str], stash_benchmark: bool = False) -> str:
    vault_bench = (
        f"\n    benchmark-url: https://check.{e['DOMAIN']}/verify-res-ip"
        if stash_benchmark
        else ""
    )
    # Intentionally omit up/down on Hysteria 2 to keep adaptive QUIC BBR across variable Wi-Fi/5G links.
    return f"""proxies:
  # ==== A. 受保护通道（100% 物理锁定洛杉矶双 ISP 住宅 IP {e['ZORO_IP']}，无 direct 出站） ====
  - name: "🏦 VAULT-1Hop-Hy2 (LA)"
    type: hysteria2
    server: {e['GCP_LA_IP']}
    port: 8443
    password: {e['LA_VAULT_HY2_PW']}
    obfs: salamander
    obfs-password: {e['LA_VAULT_HY2_OBFS']}
    sni: la.{e['DOMAIN']}{vault_bench}

  - name: "🛡️ VAULT-2Hop-via-SG (SG→LA)"
    type: vless
    server: {e['GCP_LA_IP']}
    port: 443
    uuid: {e['LA_VAULT_UUID']}
    network: tcp
    tls: true
    udp: true
    flow: xtls-rprx-vision
    servername: {REALITY_SNI}
    client-fingerprint: chrome
    reality-opts:
      public-key: {e['LA_VAULT_PUBKEY']}
      short-id: {e['LA_VAULT_SHORT_ID']}
    dialer-proxy: "🇸🇬 新加坡入口组"{vault_bench}

  - name: "🏦 VAULT-1Hop-REALITY (LA)"
    type: vless
    server: {e['GCP_LA_IP']}
    port: 443
    uuid: {e['LA_VAULT_UUID']}
    network: tcp
    tls: true
    udp: true
    flow: xtls-rprx-vision
    servername: {REALITY_SNI}
    client-fingerprint: chrome
    reality-opts:
      public-key: {e['LA_VAULT_PUBKEY']}
      short-id: {e['LA_VAULT_SHORT_ID']}{vault_bench}

  # ==== B. 日常通道（GCP 入口大流量，绝不触碰住宅 IP） ====
  - name: "🇺🇸 DAILY-2Hop-via-SG (SG→LA)"
    type: vless
    server: {e['GCP_LA_IP']}
    port: 10443
    uuid: {e['LA_DAILY_UUID']}
    network: tcp
    tls: true
    udp: true
    flow: xtls-rprx-vision
    servername: {REALITY_SNI}
    client-fingerprint: chrome
    reality-opts:
      public-key: {e['LA_DAILY_PUBKEY']}
      short-id: {e['LA_DAILY_SHORT_ID']}
    dialer-proxy: "🇸🇬 新加坡入口组"

  - name: "🇺🇸 DAILY-1Hop-REALITY (LA)"
    type: vless
    server: {e['GCP_LA_IP']}
    port: 10443
    uuid: {e['LA_DAILY_UUID']}
    network: tcp
    tls: true
    udp: true
    flow: xtls-rprx-vision
    servername: {REALITY_SNI}
    client-fingerprint: chrome
    reality-opts:
      public-key: {e['LA_DAILY_PUBKEY']}
      short-id: {e['LA_DAILY_SHORT_ID']}

  - name: "🇸🇬 SG-REALITY"
    type: vless
    server: {e['GCP_SG_IP']}
    port: 443
    uuid: {e['SG_UUID']}
    network: tcp
    tls: true
    udp: true
    flow: xtls-rprx-vision
    servername: {REALITY_SNI}
    client-fingerprint: chrome
    reality-opts:
      public-key: {e['SG_PUBKEY']}
      short-id: {e['SG_SHORT_ID']}

  - name: "🇸🇬 SG-Hy2"
    type: hysteria2
    server: {e['GCP_SG_IP']}
    port: 8443
    password: {e['SG_HY2_PW']}
    obfs: salamander
    obfs-password: {e['SG_HY2_OBFS']}
    sni: sg.{e['DOMAIN']}"""


LOCAL_DIRECT_RULES = """  # 静态本机回环与内网直连（不依赖任何远程规则集）
  - DOMAIN,localhost,DIRECT
  - DOMAIN-SUFFIX,local,DIRECT
  - DOMAIN-SUFFIX,lan,DIRECT
  - DOMAIN-SUFFIX,home.arpa,DIRECT
  - IP-CIDR,127.0.0.0/8,DIRECT,no-resolve
  - IP-CIDR,10.0.0.0/8,DIRECT,no-resolve
  - IP-CIDR,172.16.0.0/12,DIRECT,no-resolve
  - IP-CIDR,192.168.0.0/16,DIRECT,no-resolve
  - IP-CIDR,100.64.0.0/10,DIRECT,no-resolve
  - IP-CIDR,169.254.0.0/16,DIRECT,no-resolve
  - IP-CIDR6,::1/128,DIRECT,no-resolve"""

VAULT_EXPLICIT_DOMAIN_RULES = """  # Anthropic / Claude + Turnstile（硬锁洛杉矶住宅 IP）
  - DOMAIN-SUFFIX,anthropic.com,🏦 受保护通道(纯住宅)
  - DOMAIN-SUFFIX,claude.ai,🏦 受保护通道(纯住宅)
  - DOMAIN-SUFFIX,claude.com,🏦 受保护通道(纯住宅)
  - DOMAIN-SUFFIX,clau.de,🏦 受保护通道(纯住宅)
  - DOMAIN-SUFFIX,claude.site,🏦 受保护通道(纯住宅)
  - DOMAIN-SUFFIX,claudeusercontent.com,🏦 受保护通道(纯住宅)
  - DOMAIN,challenges.cloudflare.com,🏦 受保护通道(纯住宅)

  # OpenAI / ChatGPT / Codex（硬锁洛杉矶住宅 IP，不依赖末尾 MATCH）
  - DOMAIN-SUFFIX,openai.com,🏦 受保护通道(纯住宅)
  - DOMAIN-SUFFIX,openai.org,🏦 受保护通道(纯住宅)
  - DOMAIN-SUFFIX,chatgpt.com,🏦 受保护通道(纯住宅)
  - DOMAIN-SUFFIX,chatgpt.site,🏦 受保护通道(纯住宅)
  - DOMAIN-SUFFIX,chatgpt-team.site,🏦 受保护通道(纯住宅)
  - DOMAIN-SUFFIX,oaistatic.com,🏦 受保护通道(纯住宅)
  - DOMAIN-SUFFIX,oaiusercontent.com,🏦 受保护通道(纯住宅)

  # 美区银行 / 券商 / PayPal / 跨境支付 / 报税（硬锁洛杉矶住宅 IP）
  - DOMAIN-SUFFIX,paypal.com,🏦 受保护通道(纯住宅)
  - DOMAIN-SUFFIX,paypal.me,🏦 受保护通道(纯住宅)
  - DOMAIN-SUFFIX,paypalobjects.com,🏦 受保护通道(纯住宅)
  - DOMAIN-SUFFIX,venmo.com,🏦 受保护通道(纯住宅)
  - DOMAIN-SUFFIX,stripe.com,🏦 受保护通道(纯住宅)
  - DOMAIN-SUFFIX,wise.com,🏦 受保护通道(纯住宅)
  - DOMAIN-SUFFIX,transferwise.com,🏦 受保护通道(纯住宅)
  - DOMAIN-SUFFIX,plaid.com,🏦 受保护通道(纯住宅)
  - DOMAIN-SUFFIX,remitly.com,🏦 受保护通道(纯住宅)
  - DOMAIN-SUFFIX,payoneer.com,🏦 受保护通道(纯住宅)
  - DOMAIN-SUFFIX,chase.com,🏦 受保护通道(纯住宅)
  - DOMAIN-SUFFIX,jpmorgan.com,🏦 受保护通道(纯住宅)
  - DOMAIN-SUFFIX,jpmorganchase.com,🏦 受保护通道(纯住宅)
  - DOMAIN-SUFFIX,bankofamerica.com,🏦 受保护通道(纯住宅)
  - DOMAIN-SUFFIX,bofa.com,🏦 受保护通道(纯住宅)
  - DOMAIN-SUFFIX,citi.com,🏦 受保护通道(纯住宅)
  - DOMAIN-SUFFIX,citibank.com,🏦 受保护通道(纯住宅)
  - DOMAIN-SUFFIX,wellsfargo.com,🏦 受保护通道(纯住宅)
  - DOMAIN-SUFFIX,capitalone.com,🏦 受保护通道(纯住宅)
  - DOMAIN-SUFFIX,americanexpress.com,🏦 受保护通道(纯住宅)
  - DOMAIN-SUFFIX,amex.com,🏦 受保护通道(纯住宅)
  - DOMAIN-SUFFIX,usbank.com,🏦 受保护通道(纯住宅)
  - DOMAIN-SUFFIX,hsbc.com,🏦 受保护通道(纯住宅)
  - DOMAIN-SUFFIX,mercury.com,🏦 受保护通道(纯住宅)
  - DOMAIN-SUFFIX,brex.com,🏦 受保护通道(纯住宅)
  - DOMAIN-SUFFIX,discover.com,🏦 受保护通道(纯住宅)
  - DOMAIN-SUFFIX,sofi.com,🏦 受保护通道(纯住宅)
  - DOMAIN-SUFFIX,marcus.com,🏦 受保护通道(纯住宅)
  - DOMAIN-SUFFIX,schwab.com,🏦 受保护通道(纯住宅)
  - DOMAIN-SUFFIX,fidelity.com,🏦 受保护通道(纯住宅)
  - DOMAIN-SUFFIX,vanguard.com,🏦 受保护通道(纯住宅)
  - DOMAIN-SUFFIX,interactivebrokers.com,🏦 受保护通道(纯住宅)
  - DOMAIN-SUFFIX,ibkr.com,🏦 受保护通道(纯住宅)
  - DOMAIN-SUFFIX,robinhood.com,🏦 受保护通道(纯住宅)
  - DOMAIN-SUFFIX,webull.com,🏦 受保护通道(纯住宅)
  - DOMAIN-SUFFIX,moomoo.com,🏦 受保护通道(纯住宅)
  - DOMAIN-SUFFIX,firstrade.com,🏦 受保护通道(纯住宅)
  - DOMAIN-SUFFIX,etrade.com,🏦 受保护通道(纯住宅)
  - DOMAIN-SUFFIX,coinbase.com,🏦 受保护通道(纯住宅)
  - DOMAIN-SUFFIX,kraken.com,🏦 受保护通道(纯住宅)
  - DOMAIN-SUFFIX,irs.gov,🏦 受保护通道(纯住宅)"""

STREAMING_RULES = """  # 流媒体与高频社交大流量（默认走新加坡，含完整 API/图片/视频 CDN 与 Telegram DC IP；Hulu 留美区；移动端亦可直接手选纯住宅）
  - RULE-SET,youtube_domain,🎬 流媒体与大流量
  - DOMAIN,youtubei.googleapis.com,🎬 流媒体与大流量
  - DOMAIN,youtube.googleapis.com,🎬 流媒体与大流量
  - DOMAIN-SUFFIX,youtube.com,🎬 流媒体与大流量
  - DOMAIN-SUFFIX,youtu.be,🎬 流媒体与大流量
  - DOMAIN-SUFFIX,yt.be,🎬 流媒体与大流量
  - DOMAIN-SUFFIX,googlevideo.com,🎬 流媒体与大流量
  - DOMAIN-SUFFIX,ytimg.com,🎬 流媒体与大流量
  - DOMAIN-SUFFIX,ggpht.com,🎬 流媒体与大流量
  - DOMAIN-SUFFIX,gvt1.com,🎬 流媒体与大流量
  - DOMAIN-SUFFIX,gvt2.com,🎬 流媒体与大流量
  - RULE-SET,twitter_domain,🎬 流媒体与大流量
  - DOMAIN-SUFFIX,x.com,🎬 流媒体与大流量
  - DOMAIN-SUFFIX,twitter.com,🎬 流媒体与大流量
  - DOMAIN-SUFFIX,twimg.com,🎬 流媒体与大流量
  - DOMAIN-SUFFIX,t.co,🎬 流媒体与大流量
  - DOMAIN-SUFFIX,instagram.com,🎬 流媒体与大流量
  - DOMAIN-SUFFIX,cdninstagram.com,🎬 流媒体与大流量
  - DOMAIN-SUFFIX,threads.net,🎬 流媒体与大流量
  - DOMAIN-SUFFIX,fbcdn.net,🎬 流媒体与大流量
  - RULE-SET,telegram_domain,🎬 流媒体与大流量
  - DOMAIN-SUFFIX,t.me,🎬 流媒体与大流量
  - DOMAIN-SUFFIX,telegram.org,🎬 流媒体与大流量
  - DOMAIN-SUFFIX,tdesktop.com,🎬 流媒体与大流量
  - RULE-SET,telegram_ip,🎬 流媒体与大流量,no-resolve
  - DOMAIN-SUFFIX,reddit.com,🎬 流媒体与大流量
  - DOMAIN-SUFFIX,redd.it,🎬 流媒体与大流量
  - DOMAIN-SUFFIX,redditmedia.com,🎬 流媒体与大流量
  - DOMAIN-SUFFIX,redditstatic.com,🎬 流媒体与大流量
  - DOMAIN-SUFFIX,discord.com,🎬 流媒体与大流量
  - DOMAIN-SUFFIX,discord.gg,🎬 流媒体与大流量
  - DOMAIN-SUFFIX,discordapp.com,🎬 流媒体与大流量
  - DOMAIN-SUFFIX,discordapp.net,🎬 流媒体与大流量
  - DOMAIN-SUFFIX,discord.media,🎬 流媒体与大流量
  - DOMAIN-SUFFIX,spotify.com,🎬 流媒体与大流量
  - DOMAIN-SUFFIX,scdn.co,🎬 流媒体与大流量
  - DOMAIN-SUFFIX,spotifycdn.com,🎬 流媒体与大流量
  - DOMAIN-SUFFIX,netflix.com,🎬 流媒体与大流量
  - DOMAIN-SUFFIX,nflxvideo.net,🎬 流媒体与大流量
  - DOMAIN-SUFFIX,twitch.tv,🎬 流媒体与大流量
  - DOMAIN-SUFFIX,disneyplus.com,🎬 流媒体与大流量
  - DOMAIN-SUFFIX,vimeo.com,🎬 流媒体与大流量"""

DEV_DOWNLOAD_RULES = """  # 高流量开发下载/包源/容器镜像/开源模型权重/游戏下载（走新加坡不抢住宅配额；Claude 自身进程已在上方优先锁定住宅 IP）
  - RULE-SET,github_domain,⚡ 亚太开发高速
  - DOMAIN-SUFFIX,githubusercontent.com,⚡ 亚太开发高速
  - DOMAIN-SUFFIX,githubassets.com,⚡ 亚太开发高速
  - DOMAIN-SUFFIX,ghcr.io,⚡ 亚太开发高速
  - DOMAIN-SUFFIX,brew.sh,⚡ 亚太开发高速
  - DOMAIN-SUFFIX,npmjs.org,⚡ 亚太开发高速
  - DOMAIN-SUFFIX,npmjs.com,⚡ 亚太开发高速
  - DOMAIN-SUFFIX,yarnpkg.com,⚡ 亚太开发高速
  - DOMAIN-SUFFIX,pnpm.io,⚡ 亚太开发高速
  - DOMAIN-SUFFIX,pypi.org,⚡ 亚太开发高速
  - DOMAIN-SUFFIX,pythonhosted.org,⚡ 亚太开发高速
  - DOMAIN-SUFFIX,astral.sh,⚡ 亚太开发高速
  - DOMAIN-SUFFIX,crates.io,⚡ 亚太开发高速
  - DOMAIN-SUFFIX,rust-lang.org,⚡ 亚太开发高速
  - DOMAIN-SUFFIX,golang.org,⚡ 亚太开发高速
  - DOMAIN,go.dev,⚡ 亚太开发高速
  - DOMAIN,dl.google.com,⚡ 亚太开发高速
  - DOMAIN,ftpmirror.gnu.org,⚡ 亚太开发高速
  - DOMAIN,ftp.gnu.org,⚡ 亚太开发高速
  - DOMAIN,download.savannah.gnu.org,⚡ 亚太开发高速
  - DOMAIN,alpha.gnu.org,⚡ 亚太开发高速
  - DOMAIN,downloads.sourceforge.net,⚡ 亚太开发高速
  - DOMAIN-SUFFIX,dl.sourceforge.net,⚡ 亚太开发高速
  - DOMAIN,git.code.sf.net,⚡ 亚太开发高速
  - DOMAIN,www.apache.org,⚡ 亚太开发高速
  - DOMAIN,downloads.apache.org,⚡ 亚太开发高速
  - DOMAIN,dlcdn.apache.org,⚡ 亚太开发高速
  - DOMAIN,archive.apache.org,⚡ 亚太开发高速
  - DOMAIN,repo.maven.apache.org,⚡ 亚太开发高速
  - DOMAIN,mirrors.edge.kernel.org,⚡ 亚太开发高速
  - DOMAIN,mirrors.kernel.org,⚡ 亚太开发高速
  - DOMAIN,cdn.kernel.org,⚡ 亚太开发高速
  - DOMAIN,git.kernel.org,⚡ 亚太开发高速
  - DOMAIN,registry.gitlab.com,⚡ 亚太开发高速
  - DOMAIN,releases.hashicorp.com,⚡ 亚太开发高速
  - DOMAIN,statics.teams.cdn.office.net,⚡ 亚太开发高速
  - DOMAIN,officecdnmac.microsoft.com,⚡ 亚太开发高速
  - DOMAIN,tunnel.cloudproxy.app,⚡ 亚太开发高速
  - DOMAIN-SUFFIX,maven.org,⚡ 亚太开发高速
  - DOMAIN-SUFFIX,gradle.org,⚡ 亚太开发高速
  - DOMAIN-SUFFIX,rubygems.org,⚡ 亚太开发高速
  - DOMAIN-SUFFIX,nuget.org,⚡ 亚太开发高速
  - DOMAIN-SUFFIX,packagist.org,⚡ 亚太开发高速
  - DOMAIN-SUFFIX,cocoapods.org,⚡ 亚太开发高速
  - DOMAIN-SUFFIX,swift.org,⚡ 亚太开发高速
  - DOMAIN-SUFFIX,nodejs.org,⚡ 亚太开发高速
  - DOMAIN-SUFFIX,python.org,⚡ 亚太开发高速
  - DOMAIN-SUFFIX,docker.io,⚡ 亚太开发高速
  - DOMAIN-SUFFIX,docker.com,⚡ 亚太开发高速
  - DOMAIN-SUFFIX,gcr.io,⚡ 亚太开发高速
  - DOMAIN-SUFFIX,pkg.dev,⚡ 亚太开发高速
  - DOMAIN-SUFFIX,quay.io,⚡ 亚太开发高速
  - DOMAIN-SUFFIX,k8s.io,⚡ 亚太开发高速
  - DOMAIN-SUFFIX,ubuntu.com,⚡ 亚太开发高速
  - DOMAIN-SUFFIX,debian.org,⚡ 亚太开发高速
  - DOMAIN-SUFFIX,alpinelinux.org,⚡ 亚太开发高速
  - DOMAIN-SUFFIX,archlinux.org,⚡ 亚太开发高速
  - DOMAIN-SUFFIX,fedoraproject.org,⚡ 亚太开发高速
  - DOMAIN-SUFFIX,huggingface.co,⚡ 亚太开发高速
  - DOMAIN-SUFFIX,hf.co,⚡ 亚太开发高速
  - DOMAIN-SUFFIX,ollama.com,⚡ 亚太开发高速
  - DOMAIN-SUFFIX,ollama.ai,⚡ 亚太开发高速
  - DOMAIN-SUFFIX,jsdelivr.net,⚡ 亚太开发高速
  - DOMAIN-SUFFIX,unpkg.com,⚡ 亚太开发高速
  - DOMAIN-SUFFIX,cdnjs.cloudflare.com,⚡ 亚太开发高速
  - DOMAIN-SUFFIX,steampowered.com,⚡ 亚太开发高速
  - DOMAIN-SUFFIX,steamcontent.com,⚡ 亚太开发高速
  - DOMAIN-SUFFIX,steamstatic.com,⚡ 亚太开发高速
  - DOMAIN-SUFFIX,epicgames.com,⚡ 亚太开发高速"""


def render_all(
    e: dict[str, str],
    server_dir: Path,
    client_dir: Path,
    pf_dir: Path,
    *,
    template_mode: bool = False,
    sync_clash_verge: bool = True,
) -> None:
    file_mode = 0o644 if template_mode else 0o600
    dir_mode = 0o755 if template_mode else 0o700

    server_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(server_dir, dir_mode)
    client_dir.mkdir(parents=True, exist_ok=True)
    pf_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(pf_dir, dir_mode)

    # 1. ZoroCloud LA Dual-ISP Residential (:28443)
    zoro_res = {
        "log": {"level": "warn", "timestamp": True},
        "inbounds": [
            {
                "type": "shadowsocks",
                "tag": "ss2022-from-gcp-la",
                "listen": "0.0.0.0",
                "listen_port": 28443,
                "method": "2022-blake3-aes-128-gcm",
                "password": e["SS2022_PSK"],
            }
        ],
        "outbounds": [{"type": "direct", "tag": "direct"}],
        "route": {
            "final": "direct",
            "rules": direct_hardened_rules(),
        },
    }
    write_json(server_dir / "zoro-residential.json", zoro_res, mode=file_mode)

    res_outbound = {
        "type": "shadowsocks",
        "tag": "la-residential-isp",
        "server": e["ZORO_IP"],
        "server_port": 28443,
        "method": "2022-blake3-aes-128-gcm",
        "password": e["SS2022_PSK"],
    }

    # 2. GCP LA Vault REALITY (:443/tcp) — ZERO direct outbound, physical Fail-Closed
    la_vault = {
        "log": {"level": "warn", "timestamp": True},
        "inbounds": [
            {
                "type": "vless",
                "tag": "vault-reality-in",
                "listen": "0.0.0.0",
                "listen_port": 443,
                "users": [{"uuid": e["LA_VAULT_UUID"], "flow": "xtls-rprx-vision"}],
                "tls": {
                    "enabled": True,
                    "server_name": REALITY_SNI,
                    "reality": {
                        "enabled": True,
                        "handshake": {"server": REALITY_SNI, "server_port": 443},
                        "private_key": e["LA_VAULT_PRIVKEY"],
                        "short_id": [e["LA_VAULT_SHORT_ID"]],
                    },
                },
            }
        ],
        "outbounds": [res_outbound],
        "route": {
            "final": "la-residential-isp",
            "rules": [
                {"action": "sniff"},
                {"protocol": "bittorrent", "action": "reject"},
                {"ip_version": 6, "action": "reject"},
            ],
        },
    }
    write_json(server_dir / "la-vault.json", la_vault, mode=file_mode)

    # 3. GCP LA Vault Hy2 (:8443/udp) — ZERO direct outbound, physical Fail-Closed
    la_vault_hy2 = {
        "log": {"level": "warn", "timestamp": True},
        "certificate_providers": [
            {
                "type": "acme",
                "tag": "acme-cf",
                "domain": [f"la.{e['DOMAIN']}"],
                "email": e["GCP_ACCOUNT"],
                "dns01_challenge": {
                    "provider": "cloudflare",
                    "api_token": e["CF_ACME_API_TOKEN"],
                },
            }
        ],
        "inbounds": [
            {
                "type": "hysteria2",
                "tag": "vault-hy2-in",
                "listen": "0.0.0.0",
                "listen_port": 8443,
                "users": [{"password": e["LA_VAULT_HY2_PW"]}],
                "obfs": {"type": "salamander", "password": e["LA_VAULT_HY2_OBFS"]},
                "masquerade": "https://www.bing.com",
                "tls": {
                    "enabled": True,
                    "server_name": f"la.{e['DOMAIN']}",
                    "certificate_provider": "acme-cf",
                },
            }
        ],
        "outbounds": [res_outbound],
        "route": {
            "final": "la-residential-isp",
            "rules": [
                {"action": "sniff"},
                {"protocol": "bittorrent", "action": "reject"},
                {"ip_version": 6, "action": "reject"},
            ],
        },
    }
    write_json(server_dir / "la-vault-hy2.json", la_vault_hy2, mode=file_mode)

    # 4. GCP LA Daily REALITY (:10443/tcp)
    la_daily = {
        "log": {"level": "warn", "timestamp": True},
        "inbounds": [
            {
                "type": "vless",
                "tag": "daily-reality-in",
                "listen": "0.0.0.0",
                "listen_port": 10443,
                "users": [{"uuid": e["LA_DAILY_UUID"], "flow": "xtls-rprx-vision"}],
                "tls": {
                    "enabled": True,
                    "server_name": REALITY_SNI,
                    "reality": {
                        "enabled": True,
                        "handshake": {"server": REALITY_SNI, "server_port": 443},
                        "private_key": e["LA_DAILY_PRIVKEY"],
                        "short_id": [e["LA_DAILY_SHORT_ID"]],
                    },
                },
            }
        ],
        "outbounds": [{"type": "direct", "tag": "direct"}],
        "route": {
            "final": "direct",
            "rules": direct_hardened_rules(),
        },
    }
    write_json(server_dir / "la-daily.json", la_daily, mode=file_mode)

    # 5. GCP SG REALITY (:443/tcp)
    sg_reality = {
        "log": {"level": "warn", "timestamp": True},
        "inbounds": [
            {
                "type": "vless",
                "tag": "sg-reality-in",
                "listen": "0.0.0.0",
                "listen_port": 443,
                "users": [{"uuid": e["SG_UUID"], "flow": "xtls-rprx-vision"}],
                "tls": {
                    "enabled": True,
                    "server_name": REALITY_SNI,
                    "reality": {
                        "enabled": True,
                        "handshake": {"server": REALITY_SNI, "server_port": 443},
                        "private_key": e["SG_PRIVKEY"],
                        "short_id": [e["SG_SHORT_ID"]],
                    },
                },
            }
        ],
        "outbounds": [{"type": "direct", "tag": "direct"}],
        "route": {
            "final": "direct",
            "rules": direct_hardened_rules(),
        },
    }
    write_json(server_dir / "sg-reality.json", sg_reality, mode=file_mode)

    # 6. GCP SG Hy2 (:8443/udp)
    sg_hy2 = {
        "log": {"level": "warn", "timestamp": True},
        "certificate_providers": [
            {
                "type": "acme",
                "tag": "acme-cf",
                "domain": [f"sg.{e['DOMAIN']}"],
                "email": e["GCP_ACCOUNT"],
                "dns01_challenge": {
                    "provider": "cloudflare",
                    "api_token": e["CF_ACME_API_TOKEN"],
                },
            }
        ],
        "inbounds": [
            {
                "type": "hysteria2",
                "tag": "sg-hy2-in",
                "listen": "0.0.0.0",
                "listen_port": 8443,
                "users": [{"password": e["SG_HY2_PW"]}],
                "obfs": {"type": "salamander", "password": e["SG_HY2_OBFS"]},
                "masquerade": "https://www.bing.com",
                "tls": {
                    "enabled": True,
                    "server_name": f"sg.{e['DOMAIN']}",
                    "certificate_provider": "acme-cf",
                },
            }
        ],
        "outbounds": [{"type": "direct", "tag": "direct"}],
        "route": {
            "final": "direct",
            "rules": direct_hardened_rules(),
        },
    }
    write_json(server_dir / "sg-hy2.json", sg_hy2, mode=file_mode)

    lark_fake_ip_rule_lines = "\n".join(
        [
            f"    - DOMAIN-SUFFIX,{d},fake-ip"
            for d in (LARK_DOMAINS + TEAMS_MEETING_DOMAINS + GOOGLE_MEET_SUFFIX_DOMAINS + ZOOM_MEETING_DOMAINS)
        ]
        + [f"    - DOMAIN,{d},fake-ip" for d in GOOGLE_MEET_EXACT_DOMAINS]
    )
    lark_nameserver_policy_lines = "\n".join(
        [
            f'    "+.{d}":\n      - https://223.5.5.5/dns-query\n      - https://1.12.12.12/dns-query'
            if d in LARK_CN_ACCEL_DOMAINS
            else f'    "+.{d}":\n      - "https://1.1.1.1/dns-query#{LARK_GROUP_NAME}"'
            for d in (LARK_DOMAINS + TEAMS_MEETING_DOMAINS + GOOGLE_MEET_SUFFIX_DOMAINS + ZOOM_MEETING_DOMAINS)
        ]
        + [
            f'    "{d}":\n      - "https://1.1.1.1/dns-query#{LARK_GROUP_NAME}"'
            for d in GOOGLE_MEET_EXACT_DOMAINS
        ]
    )
    apple_cn_cdn_fake_ip_rule_lines = "\n".join(
        [f"    - DOMAIN,{d},fake-ip" for d in APPLE_CN_CDN_EXACT_DOMAINS]
        + [f"    - DOMAIN-SUFFIX,{d},fake-ip" for d in APPLE_CN_CDN_SUFFIX_DOMAINS]
    )
    apple_cn_cdn_fake_ip_filter_lines = "\n".join(
        [f'    - "{d}"' for d in APPLE_CN_CDN_EXACT_DOMAINS]
        + [f'    - "+.{d}"' for d in APPLE_CN_CDN_SUFFIX_DOMAINS]
    )
    apple_cn_cdn_nameserver_policy_lines = "\n".join(
        [
            f'    "{d}":\n      - https://223.5.5.5/dns-query\n      - https://1.12.12.12/dns-query'
            for d in APPLE_CN_CDN_EXACT_DOMAINS
        ]
        + [
            f'    "+.{d}":\n      - https://223.5.5.5/dns-query\n      - https://1.12.12.12/dns-query'
            for d in APPLE_CN_CDN_SUFFIX_DOMAINS
        ]
    )
    apple_cn_cdn_mac_rules = (
        "  # Apple 系统更新 / App Store / Xcode 国内 CDN 下载加速（经国内 DoH 解析命中 cn_ip 时优先直连，未命中时自动切新加坡绝不烧住宅配额；pf 仍作为最终物理兜底）\n"
        + "\n".join(
            [
                f"  - AND,((DOMAIN,{d}),(RULE-SET,cn_ip)),DIRECT\n  - DOMAIN,{d},⚡ 亚太开发高速"
                for d in APPLE_CN_CDN_EXACT_DOMAINS
            ]
            + [
                f"  - AND,((DOMAIN-SUFFIX,{d}),(RULE-SET,cn_ip)),DIRECT\n  - DOMAIN-SUFFIX,{d},⚡ 亚太开发高速"
                for d in APPLE_CN_CDN_SUFFIX_DOMAINS
            ]
        )
    )
    apple_cn_cdn_ios_rules = (
        "  # Apple 系统更新 / App Store 国内 CDN 直连加速（国内 DoH 就近解析至运营商 CDN，不消耗住宅配额；保留 gdmf/osrecovery 等海外控制接口走默认策略）\n"
        + "\n".join(
            [f"  - DOMAIN,{d},DIRECT" for d in APPLE_CN_CDN_EXACT_DOMAINS]
            + [f"  - DOMAIN-SUFFIX,{d},DIRECT" for d in APPLE_CN_CDN_SUFFIX_DOMAINS]
        )
    )
    ms_cn_cdn_fake_ip_rule_lines = "\n".join(
        f"    - DOMAIN,{d},fake-ip" for d in MS_CN_CDN_EXACT_DOMAINS
    )
    ms_cn_cdn_nameserver_policy_lines = "\n".join(
        f'    "{d}":\n      - https://223.5.5.5/dns-query\n      - https://1.12.12.12/dns-query'
        for d in MS_CN_CDN_EXACT_DOMAINS
    )
    ms_cn_cdn_mac_rules = (
        "  # Microsoft 桌面安装包 / VS Code 国内 CDN 加速（仅限纯静态分发主机，经国内 DoH 命中 cn_ip 时直连，未命中自动切新加坡；登录域不受影响）\n"
        + "\n".join(
            f"  - AND,((DOMAIN,{d}),(RULE-SET,cn_ip)),DIRECT\n  - DOMAIN,{d},⚡ 亚太开发高速"
            for d in MS_CN_CDN_EXACT_DOMAINS
        )
    )
    cn_fake_ip_filter_lines = "\n".join(
        [f'    - "+.{d}"' for d in CN_SUPPLEMENT_DOMAINS] + ['    - "rule-set:cn_domain"']
    )
    cn_fake_ip_rule_lines = "\n".join(
        [f"    - DOMAIN-SUFFIX,{d},real-ip" for d in CN_SUPPLEMENT_DOMAINS]
        + ["    - RULE-SET,cn_domain,real-ip"]
    )
    cn_direct_supplement_rules = (
        "  # 补齐 MetaCubeX cn.mrs 漏收的国内核心域名（抖音评论/API snssdk.com 等）\n"
        + "\n".join(f"  - DOMAIN-SUFFIX,{d},DIRECT" for d in CN_SUPPLEMENT_DOMAINS)
    )

    # 7a. macOS Clash Verge Rev / Mihomo Client Config
    mihomo_yaml = f"""# Jumper — Hardened Mihomo / Clash Verge Rev Profile (macOS)
# - Default-residential MATCH: ALL unknown overseas domains/IPs (incl. Claude/Codex/Antigravity/third-party SDKs) lock to LA Residential IP ({e['ZORO_IP']}).
# - Defense-in-depth: Claude Desktop & Claude Code CLI processes ALSO explicitly matched above streaming/dev rules.
# - High-volume streaming/social & dev/package/container/model downloads route to Singapore (preserving residential quota).
# - rule-providers fetch via 🇸🇬 新加坡入口组 so macOS pf kill-switch never blocks .mrs refresh.
# - Optional strict mode-immune CLI port: 127.0.0.1:17890 (vault-mixed).

mixed-port: 7890
allow-lan: false
mode: rule
log-level: warning
find-process-mode: strict
unified-delay: true
tcp-concurrent: true
ipv6: true

listeners:
  - name: vault-mixed
    type: mixed
    port: 17890
    listen: 127.0.0.1
    udp: false
    proxy: "🏦 受保护通道(纯住宅)"

tun:
  enable: true
  stack: mixed
  auto-route: true
  auto-detect-interface: true
  strict-route: true
  dns-hijack: ["any:53", "tcp://any:53"]

sniffer:
  enable: true
  force-dns-mapping: true
  parse-pure-ip: true
  sniff:
    TLS: {{ ports: [443, 8443, 10443] }}
    HTTP: {{ ports: [80, 8080-8880] }}
    QUIC: {{ ports: [443] }}

dns:
  enable: true
  ipv6: false
  enhanced-mode: fake-ip
  fake-ip-range: 198.18.0.1/16
  fake-ip-filter-mode: rule
  fake-ip-filter:
    # 1. 本机与局域网直连 -> real-ip
    - DOMAIN,localhost,real-ip
    - DOMAIN-SUFFIX,lan,real-ip
    - DOMAIN-SUFFIX,local,real-ip
    - DOMAIN-SUFFIX,home.arpa,real-ip
    # 2. 国际办公与会议域名（Lark / Teams / Google Meet / Zoom）显式优先走 fake-ip（压过 cn_domain 与通用 NTP，消除 223.5.5.5 解析与中间 CNAME 劫持）
{lark_fake_ip_rule_lines}
    # 3. Apple / Microsoft 国内 CDN 显式走 fake-ip（压过 cn_domain 中 mzstatic.com，屏蔽 *.akadns.net/*.aaplimg.com 等中间 CNAME 被 mDNSResponder 追查后掉进住宅通道）
{apple_cn_cdn_fake_ip_rule_lines}
{ms_cn_cdn_fake_ip_rule_lines}
    # 4. 通用单标签 NTP 域名、国内补充域名与 cn_domain -> real-ip
    - 'DOMAIN-REGEX,^(time|ntp)\\.[^.]+\\.com$,real-ip'
{cn_fake_ip_rule_lines}
    # 5. 其余一切海外域名 -> fake-ip
    - MATCH,fake-ip
  proxy-server-nameserver:
    - https://223.5.5.5/dns-query
    - https://1.12.12.12/dns-query
  nameserver:
    - https://223.5.5.5/dns-query
    - https://1.12.12.12/dns-query
  nameserver-policy:
    # 国际办公与会议域名必须排在 rule-set:cn_domain 之前（Mihomo 按声明顺序匹配 policy，覆盖 UDP ResolveUDP / 非 A 查询）
{lark_nameserver_policy_lines}
    # Apple / Microsoft 国内 CDN 必须排在 rule-set:geolocation_not_cn 之前，确保通过国内 DoH 拿到本机运营商就近 CDN IP
{apple_cn_cdn_nameserver_policy_lines}
{ms_cn_cdn_nameserver_policy_lines}
    "rule-set:cn_domain":
      - https://223.5.5.5/dns-query
      - https://1.12.12.12/dns-query
    "rule-set:anthropic_domain,paypal_domain":
      - https://1.1.1.1/dns-query#🏦 受保护通道(纯住宅)
    "rule-set:geolocation_not_cn":
      - https://1.1.1.1/dns-query#🏦 受保护通道(纯住宅)
      - https://dns.google/dns-query#🏦 受保护通道(纯住宅)

{build_proxies_block(e, stash_benchmark=False)}

proxy-groups:
  - name: "🏦 受保护通道(纯住宅)"
    type: select
    proxies:
      - "⚡ 住宅自动容灾"
      - "🏦 VAULT-1Hop-Hy2 (LA)"
      - "🛡️ VAULT-2Hop-via-SG (SG→LA)"
      - "🏦 VAULT-1Hop-REALITY (LA)"

  # 采用 fallback（Hy2 UDP 优先）而非 url-test：避免晚高峰移动 TCP 丢包时单包延迟虚低把流量从 Hy2 骗切到丢包 TCP
  - name: "⚡ 住宅自动容灾"
    type: fallback
    url: https://check.{e['DOMAIN']}/verify-res-ip
    expected-status: 204
    interval: 60
    lazy: true
    proxies:
      - "🏦 VAULT-1Hop-Hy2 (LA)"
      - "🛡️ VAULT-2Hop-via-SG (SG→LA)"
      - "🏦 VAULT-1Hop-REALITY (LA)"

  - name: "🎬 流媒体与大流量"
    type: select
    proxies:
      - "🇸🇬 新加坡入口组"
      - "🌐 日常美区组"
      - "🏦 受保护通道(纯住宅)"

  - name: "⚡ 亚太开发高速"
    type: select
    proxies:
      - "🇸🇬 新加坡入口组"
      - "🌐 日常美区组"

{LARK_PROXY_GROUP}

  - name: "🌐 日常美区组"
    type: select
    proxies:
      - "⚡ 日常美区自动容灾"
      - "🇺🇸 DAILY-2Hop-via-SG (SG→LA)"
      - "🇺🇸 DAILY-1Hop-REALITY (LA)"
      - "🇸🇬 新加坡入口组"

  - name: "⚡ 日常美区自动容灾"
    type: fallback
    url: https://www.gstatic.com/generate_204
    interval: 90
    lazy: true
    proxies:
      - "🇺🇸 DAILY-2Hop-via-SG (SG→LA)"
      - "🇺🇸 DAILY-1Hop-REALITY (LA)"

  - name: "🇸🇬 新加坡入口组"
    type: select
    proxies:
      - "⚡ 新加坡自动容灾"
      - "🇸🇬 SG-Hy2"
      - "🇸🇬 SG-REALITY"

  - name: "⚡ 新加坡自动容灾"
    type: fallback
    url: https://www.gstatic.com/generate_204
    interval: 60
    lazy: true
    proxies:
      - "🇸🇬 SG-Hy2"
      - "🇸🇬 SG-REALITY"

rule-providers:
  anthropic_domain:
    type: http
    behavior: domain
    format: mrs
    url: "{MRS_BASE}/geo/geosite/anthropic.mrs"
    interval: 86400
    proxy: "🇸🇬 新加坡入口组"
  paypal_domain:
    type: http
    behavior: domain
    format: mrs
    url: "{MRS_BASE}/geo/geosite/paypal.mrs"
    interval: 86400
    proxy: "🇸🇬 新加坡入口组"
  cn_domain:
    type: http
    behavior: domain
    format: mrs
    url: "{MRS_BASE}/geo/geosite/cn.mrs"
    interval: 86400
    proxy: "🇸🇬 新加坡入口组"
  cn_ip:
    type: http
    behavior: ipcidr
    format: mrs
    url: "{MRS_BASE}/geo/geoip/cn.mrs"
    interval: 86400
    proxy: "🇸🇬 新加坡入口组"
  github_domain:
    type: http
    behavior: domain
    format: mrs
    url: "{MRS_BASE}/geo/geosite/github.mrs"
    interval: 86400
    proxy: "🇸🇬 新加坡入口组"
{build_media_rule_providers(proxy_name="🇸🇬 新加坡入口组")}
  geolocation_not_cn:
    type: http
    behavior: domain
    format: mrs
    url: "{MRS_BASE}/geo/geosite/geolocation-!cn.mrs"
    interval: 86400
    proxy: "🇸🇬 新加坡入口组"

rules:
  # 1. 可选物理强锁端口 (127.0.0.1:17890)
  - IN-NAME,vault-mixed,🏦 受保护通道(纯住宅)

{LOCAL_DIRECT_RULES}

  # 3. Claude / OpenAI Codex 进程级 100% 强制走洛杉矶住宅 IP
  - PROCESS-PATH-REGEX,/Applications/Claude\\.app/,🏦 受保护通道(纯住宅)
  - PROCESS-PATH-REGEX,/Library/Application Support/Claude/,🏦 受保护通道(纯住宅)
  - PROCESS-NAME,claude,🏦 受保护通道(纯住宅)
  - PROCESS-NAME,Claude,🏦 受保护通道(纯住宅)
  - PROCESS-NAME,Claude Helper,🏦 受保护通道(纯住宅)
  - PROCESS-NAME,Claude Helper (Renderer),🏦 受保护通道(纯住宅)
  - PROCESS-NAME,Claude Helper (GPU),🏦 受保护通道(纯住宅)
  - PROCESS-NAME,Claude Helper (Plugin),🏦 受保护通道(纯住宅)
  - PROCESS-PATH-REGEX,/Applications/ChatGPT\\.app/,🏦 受保护通道(纯住宅)
  - PROCESS-PATH-REGEX,/Applications/Codex\\.app/,🏦 受保护通道(纯住宅)
  - PROCESS-PATH-REGEX,/\\.codex/,🏦 受保护通道(纯住宅)
  - PROCESS-NAME,codex,🏦 受保护通道(纯住宅)
  - PROCESS-NAME,Codex,🏦 受保护通道(纯住宅)
  - PROCESS-NAME,ChatGPT,🏦 受保护通道(纯住宅)

{VAULT_EXPLICIT_DOMAIN_RULES}
  - RULE-SET,anthropic_domain,🏦 受保护通道(纯住宅)
  - RULE-SET,paypal_domain,🏦 受保护通道(纯住宅)

{STREAMING_RULES}

{DEV_DOWNLOAD_RULES}

{LARK_MAC_RULES}

{TEAMS_MEETING_RULES}

{GOOGLE_MEET_RULES}

{ZOOM_MEETING_RULES}

{apple_cn_cdn_mac_rules}

{ms_cn_cdn_mac_rules}

{cn_direct_supplement_rules}
  - RULE-SET,cn_domain,DIRECT
  - RULE-SET,cn_ip,DIRECT,no-resolve
  # 放行中国大陆原生 IPv6（抖音等 HTTPDNS 2409::/16），但显式丢弃一切海外 IPv6 防止绕过代理或直连泄漏
  - IP-CIDR6,::/0,REJECT,no-resolve
  # 国际版 Lark / Microsoft Teams / Zoom 桌面端与 Zoom 裸 IPv4 MMR 媒体端口兜底（排在 VAULT 敏感域名、cn_domain/cn_ip 与 IPv6 拦截之后、MATCH 之前）
  - AND,((NETWORK,UDP),(DST-PORT,8801-8810)),💼 国际办公 (Lark)
  - PROCESS-PATH-REGEX,/Applications/LarkSuite\\.app/,💼 国际办公 (Lark)
  - PROCESS-PATH-REGEX,/Applications/Microsoft Teams[^/]*\\.app/,💼 国际办公 (Lark)
  - PROCESS-PATH-REGEX,/Applications/zoom\\.us\\.app/,💼 国际办公 (Lark)
  # 桌面端与移动端拉齐：其余一切海外未知域名/IP/第三方风控 SDK 全部锁死洛杉矶住宅 IP，杜绝混进机房 IP
  - MATCH,🏦 受保护通道(纯住宅)
"""
    mihomo_path = client_dir / "mihomo-jumper.yaml"
    write_text_if_changed(mihomo_path, mihomo_yaml, file_mode)

    # 7b. Clean iOS / iPadOS Stash 3.6+ Profile
    ios_yaml = f"""# Jumper — Clean Stash 3.6+ Profile (iOS / iPadOS)
# Transfer ONLY via AirDrop (never public links).
# - 必填设备开关：请在 Stash「设置 -> 网络」开启「启用 Tunnel IPv6 路由 (IPv6 Tunnel Routing)」，确保双栈 Wi-Fi/5G 下原生海外 IPv6 进入隧道被 REJECT、国内原生 IPv6 走 cn_ip 直连。
# - 中国大陆 App（微信/淘宝/B站/抖音/高德）：DIRECT 直连，秒开且不污染住宅 IP。
# - 流媒体与高频社交（YouTube / X / IG / Telegram / Reddit / Discord / Spotify / Netflix / Twitch）：归入「🎬 流媒体与大流量」（可在面板手选「🏦 受保护通道(纯住宅)」避开 X 机房 IP 风控）。
# - Claude App、美区银行/券商/PayPal 及【所有其余海外未知域名/IP】：MATCH 永久锁死「🏦 受保护通道(纯住宅)」({e['ZORO_IP']})！

mode: rule
log-level: warning
# ipv6: true 允许 cn_ip 直连国内原生 IPv6（如抖音 HTTPDNS），同时 dns.ipv6: false 且海外 IPv6 由尾部 IP-CIDR6,::/0,REJECT 拦截
ipv6: true

dns:
  enable: true
  ipv6: false
  default-nameserver:
    - 223.5.5.5
    - 119.29.29.29
  nameserver:
    - https://223.5.5.5/dns-query
    - https://1.12.12.12/dns-query
  enhanced-mode: fake-ip
  fake-ip-range: 198.18.0.1/16
  fake-ip-filter:
    - "*.lan"
    - "*.local"
    - "*.home.arpa"
    - "localhost"
    - "captive.apple.com"
    - "*.push.apple.com"
    - "time.*.apple.com"
    - "time.*.com"
    - "ntp.*.com"
    - "stun.*.*"
    - "stun.*.*.*"
{apple_cn_cdn_fake_ip_filter_lines}
{cn_fake_ip_filter_lines}

{build_proxies_block(e, stash_benchmark=True)}

proxy-groups:
  - name: "🏦 受保护通道(纯住宅)"
    type: select
    proxies:
      - "⚡ 住宅自动容灾"
      - "🏦 VAULT-1Hop-Hy2 (LA)"
      - "🛡️ VAULT-2Hop-via-SG (SG→LA)"
      - "🏦 VAULT-1Hop-REALITY (LA)"

  # 采用 fallback（Hy2 UDP 优先）而非 url-test：避免晚高峰移动 TCP 丢包时单包延迟虚低把流量从 Hy2 骗切到丢包 TCP
  - name: "⚡ 住宅自动容灾"
    type: fallback
    url: https://check.{e['DOMAIN']}/verify-res-ip
    interval: 90
    lazy: true
    proxies:
      - "🏦 VAULT-1Hop-Hy2 (LA)"
      - "🛡️ VAULT-2Hop-via-SG (SG→LA)"
      - "🏦 VAULT-1Hop-REALITY (LA)"

  - name: "🎬 流媒体与大流量"
    type: select
    proxies:
      - "🇸🇬 新加坡入口组"
      - "🌐 日常美区组"
      - "🏦 受保护通道(纯住宅)"

{LARK_PROXY_GROUP}

  - name: "🌐 日常美区组"
    type: select
    proxies:
      - "⚡ 日常美区自动容灾"
      - "🇺🇸 DAILY-2Hop-via-SG (SG→LA)"
      - "🇺🇸 DAILY-1Hop-REALITY (LA)"
      - "🇸🇬 新加坡入口组"

  - name: "⚡ 日常美区自动容灾"
    type: fallback
    url: https://www.gstatic.com/generate_204
    interval: 90
    lazy: true
    proxies:
      - "🇺🇸 DAILY-2Hop-via-SG (SG→LA)"
      - "🇺🇸 DAILY-1Hop-REALITY (LA)"

  - name: "🇸🇬 新加坡入口组"
    type: select
    proxies:
      - "⚡ 新加坡自动容灾"
      - "🇸🇬 SG-Hy2"
      - "🇸🇬 SG-REALITY"

  - name: "⚡ 新加坡自动容灾"
    type: fallback
    url: https://www.gstatic.com/generate_204
    interval: 90
    lazy: true
    proxies:
      - "🇸🇬 SG-Hy2"
      - "🇸🇬 SG-REALITY"

rule-providers:
{build_media_rule_providers(proxy_name=None)}
  cn_domain:
    type: http
    behavior: domain
    format: mrs
    url: "{MRS_BASE}/geo/geosite/cn.mrs"
    interval: 86400
  cn_ip:
    type: http
    behavior: ipcidr
    format: mrs
    url: "{MRS_BASE}/geo/geoip/cn.mrs"
    interval: 86400

rules:
{LOCAL_DIRECT_RULES}

{VAULT_EXPLICIT_DOMAIN_RULES}

{STREAMING_RULES}

{LARK_IOS_RULES}

{TEAMS_MEETING_RULES}

{GOOGLE_MEET_RULES}

{apple_cn_cdn_ios_rules}

  # 中国大陆直连，其余全部海外流量（含 Claude 任何未知子域/IP）永久锁死纯住宅 IP
{cn_direct_supplement_rules}
  - RULE-SET,cn_domain,DIRECT
  - RULE-SET,cn_ip,DIRECT,no-resolve
  # 放行中国大陆原生 IPv6（抖音等 HTTPDNS），但显式丢弃一切海外 IPv6 防止移动 IPv6 旁路
  - IP-CIDR6,::/0,REJECT,no-resolve
  - MATCH,🏦 受保护通道(纯住宅)
"""
    ios_path = client_dir / "ios-jumper.yaml"
    write_text_if_changed(ios_path, ios_yaml, file_mode)

    # 8. macOS PF Fail-Closed Kill-Switch artifacts (NEVER auto-enabled)
    if not template_mode:
        cn_v4_path = pf_dir / "cn_v4.txt"
        cn_v6_path = pf_dir / "cn_v6.txt"
        cn_sha_path = pf_dir / ".cn_ip_sha"
        pf_table_cache_key = f"{RULES_SHA}:pure-cn-v1"
        if (
            not cn_v4_path.exists()
            or not cn_v6_path.exists()
            or not cn_sha_path.exists()
            or cn_sha_path.read_text(encoding="utf-8").strip() != pf_table_cache_key
        ):
            cn_list_url = f"{MRS_BASE}/geo/geoip/cn.list"
            raw_cidrs = urllib.request.urlopen(cn_list_url, timeout=20).read().decode("utf-8").splitlines()
            v4_nets = [ipaddress.ip_network(c.strip()) for c in raw_cidrs if c.strip() and ":" not in c]
            v4_collapsed = [str(n) for n in ipaddress.collapse_addresses(v4_nets)]
            v6_nets = [ipaddress.ip_network(c.strip()) for c in raw_cidrs if c.strip() and ":" in c]
            v6_collapsed = [str(n) for n in ipaddress.collapse_addresses(v6_nets)]
            cn_v4_path.write_text("\n".join(v4_collapsed) + "\n", encoding="utf-8")
            cn_v6_path.write_text("\n".join(v6_collapsed) + "\n", encoding="utf-8")
            cn_sha_path.write_text(pf_table_cache_key + "\n", encoding="utf-8")
            os.chmod(cn_v4_path, 0o644)
            os.chmod(cn_v6_path, 0o644)

    utun_list = ", ".join([f"utun{i}" for i in range(32)] + [f"utun{i}" for i in range(1024, 1032)])
    pf_anchor = f"""# Jumper — macOS Fail-Closed PF Kill-Switch Anchor
# Mounted BEFORE anchor "com.apple/*" in /etc/pf.conf.
# - Allowed packets are tagged WITHOUT `quick` so com.apple/* (AirDrop / Application Firewall) still sees them.
# - Unauthorized plain DNS (53), DoT (853), non-link-local ICMPv6, and ALL non-LAN/non-CN/non-Jumper outbound
#   packets leaving physical NICs are immediately rejected with `block return out quick` BEFORE com.apple/*.

table <lan_v4> const {{ \\
  10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, \\
  100.64.0.0/10, 169.254.0.0/16, 224.0.0.0/4, 255.255.255.255/32 \\
}}
table <lan_v6> const {{ fe80::/10, fc00::/7, ff00::/8 }}
table <cn_v4> persist file "/etc/pf.anchors/jumper/cn_v4.txt"
table <cn_v6> persist file "/etc/pf.anchors/jumper/cn_v6.txt"

# 1. Local loopback, Apple P2P, and inner TUN interfaces (incl. Clash Verge Rev utun1024) -> JUMPER_LOCAL
pass out on lo0 all no state tag JUMPER_LOCAL
pass out on {{ awdl0, llw0, ap1, anpi0, anpi1 }} all no state tag JUMPER_LOCAL
pass out on {{ {utun_list} }} all no state tag JUMPER_LOCAL

# 2. Block ALL unauthorized plain DNS (53) and DoT (853) leaving physical NICs
block return out quick inet proto {{ tcp, udp }} to any port {{ 53, 853 }} ! tagged JUMPER_LOCAL
block return out quick inet6 proto {{ tcp, udp }} to any port {{ 53, 853 }} ! tagged JUMPER_LOCAL

# 3. Physical NIC outbound allowlist -> JUMPER_OK (no quick, so allowed traffic still flows to com.apple/*)
pass out inet proto tcp to {e['GCP_LA_IP']} port {{ 443, 10443 }} ! tagged JUMPER_LOCAL keep state tag JUMPER_OK
pass out inet proto udp to {e['GCP_LA_IP']} port 8443 ! tagged JUMPER_LOCAL keep state tag JUMPER_OK
pass out inet proto tcp to {e['GCP_SG_IP']} port 443 ! tagged JUMPER_LOCAL keep state tag JUMPER_OK
pass out inet proto udp to {e['GCP_SG_IP']} port 8443 ! tagged JUMPER_LOCAL keep state tag JUMPER_OK
pass out inet proto udp from any port 68 to any port 67 ! tagged JUMPER_LOCAL keep state tag JUMPER_OK
pass out inet to <lan_v4> ! tagged JUMPER_LOCAL keep state tag JUMPER_OK
pass out inet to <cn_v4> ! tagged JUMPER_LOCAL keep state tag JUMPER_OK
pass out inet6 to <lan_v6> ! tagged JUMPER_LOCAL keep state tag JUMPER_OK
pass out inet6 to <cn_v6> ! tagged JUMPER_LOCAL keep state tag JUMPER_OK
pass out inet6 proto ipv6-icmp to <lan_v6> icmp6-type {{ routersol, routeradv, neighbrsol, neighbradv }} ! tagged JUMPER_LOCAL keep state tag JUMPER_OK

# 4. Promote JUMPER_LOCAL -> JUMPER_OK (preserving no state, no quick)
pass out all tagged JUMPER_LOCAL no state tag JUMPER_OK

# 5. FAIL-CLOSED: Reject all untagged outbound IPv4/IPv6 BEFORE com.apple/*
block return out quick inet ! tagged JUMPER_OK
block return out quick inet6 ! tagged JUMPER_OK
"""
    pf_anchor_path = pf_dir / "com.jumper.killswitch"
    write_text_if_changed(pf_anchor_path, pf_anchor, 0o644)

    pf_plist = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.jumper.pf-killswitch</string>
  <key>ProgramArguments</key>
  <array>
    <string>/usr/local/libexec/jumper-pf-killswitch.sh</string>
    <string>boot</string>
  </array>
  <key>RunAtLoad</key>
  <true/>
  <key>StandardOutPath</key>
  <string>/var/log/jumper-pf-killswitch.log</string>
  <key>StandardErrorPath</key>
  <string>/var/log/jumper-pf-killswitch.log</string>
</dict>
</plist>
"""
    pf_plist_path = pf_dir / "com.jumper.pf-killswitch.plist"
    write_text_if_changed(pf_plist_path, pf_plist, 0o644)

    if sync_clash_verge and not template_mode:
        cv_profiles_dir = (
            Path.home()
            / "Library/Application Support/io.github.clash-verge-rev.clash-verge-rev/profiles"
        )
        cv_profile = cv_profiles_dir / "Ljumper00001.yaml"
        if cv_profile.exists():
            cv_profile.write_text(mihomo_yaml, encoding="utf-8")
            os.chmod(cv_profile, 0o600)
            print(f"Synced updated profile to {cv_profile}")
        # Clash Verge Rev 2.5.x use_tun() overwrites dns.ipv6=true when top-level ipv6=true;
        # profile-scoped merge executes after use_tun() and restores dns.ipv6=false cleanly.
        cv_merge = cv_profiles_dir / "mjumper00001.yaml"
        if cv_merge.exists():
            cv_merge.write_text(
                "# Profile Enhancement Merge Template for Clash Verge\n"
                "# 覆盖 Clash Verge Rev 内置 TUN 增强在 ipv6: true 时强写的 dns.ipv6: true，保留顶层 ipv6: true。\n"
                "dns:\n"
                "  ipv6: false\n",
                encoding="utf-8",
            )
            os.chmod(cv_merge, 0o600)
            print(f"Synced profile-scoped merge (dns.ipv6: false) to {cv_merge}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Render Jumper VPN server, client, and macOS PF configs.")
    parser.add_argument(
        "--root",
        default=os.environ.get("JUMPER_HOME") or os.getcwd(),
        help="Deployment workspace directory containing .secrets.env (default: $JUMPER_HOME or cwd)",
    )
    parser.add_argument("--env", default=None, help="Explicit path to .secrets.env")
    parser.add_argument(
        "--export-templates",
        default=None,
        help="Render sanitized open-source templates into this templates/ directory (ALWAYS reads bundled templates/.secrets.env.example; skips CIDR fetch & Clash sync)",
    )
    parser.add_argument("--no-sync-clash", action="store_true", help="Do not sync to local Clash Verge Rev profile")
    args = parser.parse_args()

    if args.export_templates:
        example_env = (Path(__file__).resolve().parents[1] / "templates" / ".secrets.env.example").resolve()
        if args.env is not None and Path(args.env).resolve() != example_env:
            raise SystemExit(
                f"ERROR: --export-templates refuses custom --env ({args.env}) to prevent secret leaks; "
                f"it always reads {example_env}."
            )
        e = load_env(example_env)
        tpl_root = Path(args.export_templates).resolve()
        render_all(
            e,
            server_dir=tpl_root / "server",
            client_dir=tpl_root / "client",
            pf_dir=tpl_root / "pf",
            template_mode=True,
            sync_clash_verge=False,
        )
        print(f"Exported sanitized templates to {tpl_root}")
    else:
        root = Path(args.root).resolve()
        env_path = Path(args.env).resolve() if args.env else (root / ".secrets.env")
        e = load_env(env_path)
        render_all(
            e,
            server_dir=root / "secrets" / "rendered",
            client_dir=root / "client",
            pf_dir=root / "client" / "pf",
            template_mode=False,
            sync_clash_verge=not args.no_sync_clash,
        )
        print(f"Rendered server configs + client/mihomo-jumper.yaml + client/ios-jumper.yaml + client/pf/ under {root}")


if __name__ == "__main__":
    main()
