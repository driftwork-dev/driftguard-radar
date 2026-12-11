#!/usr/bin/env python3
import asyncio
import html
import json
import logging
import os
import re
import sqlite3
import time
from datetime import datetime, timezone
import httpx

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger("driftguard")

DB_PATH = os.environ.get("DG_DB_PATH", "/home/nixos/exp/bots/driftguard/driftguard.db")
SECRETS_PATH = os.environ.get("RADAR_BOTS_JSON", "/home/nixos/exp/secrets/bots.json")
CRYPTO_PAY_PATH = os.environ.get("CRYPTO_PAY_JSON", "/home/nixos/exp/secrets/cryptopay.json")
COINGECKO_KEY_PATH = os.environ.get("CG_KEY_JSON", "/home/nixos/exp/secrets/coingecko.json")

SOL_MINT_RE = re.compile(r"\b([1-9A-HJ-NP-Za-km-z]{32,44})\b")
FREE_MAX_ALERTS = 2
PRO_MAX_ALERTS = 30

PLANS = {
    "pro_30d": {"title": "DriftGuard PRO — 30 Days", "desc": "Up to 30 real-time Solana price & liquidity-rug alerts + unlimited wallet checks.", "stars": 99, "days": 30, "usdt": "1.99"},
    "pro_90d": {"title": "DriftGuard PRO — 90 Days", "desc": "3 months of PRO Solana token alerts, whale tracking & priority polling.", "stars": 249, "days": 90, "usdt": "4.99"},
    "pro_life": {"title": "DriftGuard PRO — Lifetime", "desc": "Lifetime PRO access to all alerts & on-chain alpha scanners.", "stars": 499, "days": 36500, "usdt": "9.99"},
}


def init_db(db_path: str = DB_PATH) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.executescript("""
    PRAGMA journal_mode=WAL;
    CREATE TABLE IF NOT EXISTS users (
        user_id INTEGER PRIMARY KEY,
        username TEXT,
        pro_until INTEGER DEFAULT 0,
        bonus_alerts INTEGER DEFAULT 0,
        referred_by INTEGER,
        scans_count INTEGER DEFAULT 0,
        created_at INTEGER NOT NULL
    );
    CREATE TABLE IF NOT EXISTS alerts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        mint TEXT NOT NULL,
        symbol TEXT NOT NULL,
        kind TEXT NOT NULL,
        threshold REAL NOT NULL,
        baseline_val REAL NOT NULL,
        active INTEGER DEFAULT 1,
        created_at INTEGER NOT NULL
    );
    CREATE TABLE IF NOT EXISTS payments (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        plan_id TEXT NOT NULL,
        method TEXT NOT NULL,
        amount TEXT NOT NULL,
        charge_id TEXT UNIQUE,
        created_at INTEGER NOT NULL
    );
    """)
    conn.commit()
    return conn


def ensure_user(conn: sqlite3.Connection, user_id: int, username: str = "", ref_id: int | None = None):
    now = int(time.time())
    row = conn.execute("SELECT user_id FROM users WHERE user_id=?", (user_id,)).fetchone()
    if not row:
        valid_ref = ref_id if (ref_id and ref_id != user_id) else None
        conn.execute(
            "INSERT INTO users(user_id, username, referred_by, created_at) VALUES(?,?,?,?)",
            (user_id, username or "", valid_ref, now),
        )
        if valid_ref:
            conn.execute("UPDATE users SET bonus_alerts = MIN(bonus_alerts + 2, 10) WHERE user_id=?", (valid_ref,))
        conn.commit()


def is_pro(conn: sqlite3.Connection, user_id: int) -> bool:
    row = conn.execute("SELECT pro_until FROM users WHERE user_id=?", (user_id,)).fetchone()
    return bool(row and row["pro_until"] > int(time.time()))


def get_max_alerts(conn: sqlite3.Connection, user_id: int) -> int:
    row = conn.execute("SELECT pro_until, bonus_alerts FROM users WHERE user_id=?", (user_id,)).fetchone()
    if row and row["pro_until"] > int(time.time()):
        return PRO_MAX_ALERTS
    return FREE_MAX_ALERTS + (row["bonus_alerts"] if row else 0)


def fmt_usd(val: float) -> str:
    if val >= 1_000_000_000:
        return f"${val/1_000_000_000:.2f}B"
    if val >= 1_000_000:
        return f"${val/1_000_000:.2f}M"
    if val >= 1_000:
        return f"${val/1_000:.1f}K"
    if val >= 1:
        return f"${val:.2f}"
    if val >= 0.0001:
        return f"${val:.5f}"
    return f"${val:.8f}"


async def analyze_solana_token(client: httpx.AsyncClient, mint: str, cg_key: str | None = None) -> dict:
    cg_headers = {"x-cg-pro-api-key": cg_key} if cg_key else {}
    cg_url = (
        f"https://pro-api.coingecko.com/api/v3/onchain/networks/solana/tokens/{mint}"
        if cg_key
        else f"https://api.geckoterminal.com/api/v2/networks/solana/tokens/{mint}"
    )

    dx_req = client.get(f"https://api.dexscreener.com/latest/dex/tokens/{mint}")
    rc_req = client.get(f"https://api.rugcheck.xyz/v1/tokens/{mint}/report")
    gt_req = client.get(cg_url, headers=cg_headers)
    acc_req = client.post(
        "https://solana-rpc.publicnode.com",
        json={"jsonrpc": "2.0", "id": 1, "method": "getAccountInfo", "params": [mint, {"encoding": "jsonParsed"}]},
    )
    holders_req = client.post(
        "https://solana-rpc.publicnode.com",
        json={"jsonrpc": "2.0", "id": 2, "method": "getTokenLargestAccounts", "params": [mint]},
    )

    dx_r, rc_r, gt_r, acc_r, hol_r = await asyncio.gather(
        dx_req, rc_req, gt_req, acc_req, holders_req, return_exceptions=True
    )

    # Parse DexScreener
    pairs = []
    if not isinstance(dx_r, Exception) and dx_r.status_code == 200:
        pairs = [p for p in (dx_r.json().get("pairs") or []) if p.get("chainId") == "solana"]
    pairs.sort(key=lambda p: float((p.get("liquidity") or {}).get("usd") or 0), reverse=True)
    top_pair = pairs[0] if pairs else {}

    # Parse GeckoTerminal / CoinGecko
    gt_attr = {}
    if not isinstance(gt_r, Exception) and gt_r.status_code == 200:
        gt_attr = ((gt_r.json().get("data") or {}).get("attributes") or {})

    base = top_pair.get("baseToken") or {}
    symbol = base.get("symbol") or gt_attr.get("symbol") or mint[:6]
    name = base.get("name") or gt_attr.get("name") or symbol
    price_usd = float(top_pair.get("priceUsd") or gt_attr.get("price_usd") or 0)
    liq_usd = float((top_pair.get("liquidity") or {}).get("usd") or gt_attr.get("total_reserve_in_usd") or 0)
    vol_24h = float((top_pair.get("volume") or {}).get("h24") or (gt_attr.get("volume_usd") or {}).get("h24") or 0)
    fdv = float(top_pair.get("fdv") or gt_attr.get("fdv_usd") or 0)
    ch_1h = float((top_pair.get("priceChange") or {}).get("h1") or 0)
    ch_24h = float((top_pair.get("priceChange") or {}).get("h24") or 0)
    tx_24h = (top_pair.get("txns") or {}).get("h24") or {}
    buys_24h = int(tx_24h.get("buys") or 0)
    sells_24h = int(tx_24h.get("sells") or 0)
    dex_id = top_pair.get("dexId") or "solana"
    created_ms = top_pair.get("pairCreatedAt")
    age_days = round((time.time() * 1000 - created_ms) / 86_400_000, 1) if created_ms else None

    # Parse On-Chain Mint & Freeze Authority
    mint_auth = None
    freeze_auth = None
    total_supply_raw = 0.0
    if not isinstance(acc_r, Exception) and acc_r.status_code == 200:
        val = (acc_r.json().get("result") or {}).get("value")
        if not val:
            return {"found": False, "mint": mint}
        parsed = ((val.get("data") or {}).get("parsed") or {}).get("info") or {}
        mint_auth = parsed.get("mintAuthority")
        freeze_auth = parsed.get("freezeAuthority")
        dec = int(parsed.get("decimals") or 0)
        raw_s = float(parsed.get("supply") or 0)
        total_supply_raw = raw_s / (10 ** dec) if dec >= 0 else raw_s

    top10_pct = None
    if not isinstance(hol_r, Exception) and hol_r.status_code == 200 and total_supply_raw > 0:
        vals = (hol_r.json().get("result") or {}).get("value") or []
        top10_sum = sum(float(v.get("uiAmount") or 0) for v in vals[:10])
        top10_pct = round(min(100.0, (top10_sum / total_supply_raw) * 100.0), 1)
    if top10_pct is None and not isinstance(rc_r, Exception) and rc_r.status_code == 200:
        th = rc_r.json().get("topHolders") or []
        if th:
            top10_pct = round(min(100.0, sum(float(h.get("pct") or 0) for h in th[:10])), 1)

    # Parse RugCheck
    rc_risks = []
    if not isinstance(rc_r, Exception) and rc_r.status_code == 200:
        rc_risks = rc_r.json().get("risks") or []

    # Calculate composite safety score (0 - 100)
    score = 100
    warnings = []
    if mint_auth:
        score -= 35
        warnings.append("🚨 Mint Authority ACTIVE (owner can mint unlimited supply)")
    if freeze_auth:
        score -= 25
        warnings.append("🚨 Freeze Authority ACTIVE (owner can freeze wallets)")
    if liq_usd < 5_000:
        score -= 30
        warnings.append(f"🚨 Critically low liquidity ({fmt_usd(liq_usd)})")
    elif liq_usd < 25_000:
        score -= 15
        warnings.append(f"⚠️ Thin liquidity ({fmt_usd(liq_usd)})")
    if top10_pct is not None:
        if top10_pct > 70:
            score -= 20
            warnings.append(f"🚨 Extreme Top-10 concentration ({top10_pct}%)")
        elif top10_pct > 40:
            score -= 10
            warnings.append(f"⚠️ High Top-10 concentration ({top10_pct}%)")
    if age_days is not None and age_days < 1:
        score -= 10
        warnings.append(f"⚠️ Very new pool ({age_days}d old)")
    for r in rc_risks[:4]:
        lvl = r.get("level", "")
        rname = r.get("name", "")
        if lvl == "danger":
            score -= 15
            warnings.append(f"🚨 {rname}")
        elif lvl == "warn":
            score -= 5
            warnings.append(f"⚠️ {rname}")
    score = max(0, min(100, score))

    return {
        "found": True,
        "mint": mint,
        "symbol": symbol,
        "name": name,
        "price_usd": price_usd,
        "liq_usd": liq_usd,
        "vol_24h": vol_24h,
        "fdv": fdv,
        "ch_1h": ch_1h,
        "ch_24h": ch_24h,
        "buys_24h": buys_24h,
        "sells_24h": sells_24h,
        "dex": dex_id,
        "age_days": age_days,
        "mint_auth": mint_auth,
        "freeze_auth": freeze_auth,
        "top10_pct": top10_pct,
        "score": score,
        "warnings": warnings,
        "pair_url": top_pair.get("url") or f"https://dexscreener.com/solana/{mint}",
    }


def format_scan_card(d: dict, bot_username: str) -> str:
    if not d.get("found"):
        return f"❌ Token <code>{html.escape(d['mint'])}</code> not found on Solana Mainnet."
    s = d["score"]
    badge = "🟢 SAFE" if s >= 75 else ("🟡 CAUTION" if s >= 45 else "🔴 HIGH RISK")
    mint_ok = "✅ Disabled" if not d["mint_auth"] else "🚨 ACTIVE"
    frz_ok = "✅ Disabled" if not d["freeze_auth"] else "🚨 ACTIVE"
    top10 = f"{d['top10_pct']}%" if d["top10_pct"] is not None else "N/A"
    age = f"{d['age_days']}d" if d["age_days"] is not None else "N/A"
    warn_blk = "\n".join(html.escape(w) for w in d["warnings"][:5]) if d["warnings"] else "✅ No critical flags detected."

    return (
        f"🛡️ <b>{html.escape(d['name'])} (${html.escape(d['symbol'])})</b>\n"
        f"Score: <b>{s}/100</b> {badge}\n"
        f"CA: <code>{d['mint']}</code>\n\n"
        f"💵 Price: <b>{fmt_usd(d['price_usd'])}</b> (1h: {d['ch_1h']:+.1f}% | 24h: {d['ch_24h']:+.1f}%)\n"
        f"💧 Liquidity: <b>{fmt_usd(d['liq_usd'])}</b> ({html.escape(d['dex'])}, {age})\n"
        f"📊 24h Vol: <b>{fmt_usd(d['vol_24h'])}</b> | FDV: <b>{fmt_usd(d['fdv'])}</b>\n"
        f"🔁 24h Txns: {d['buys_24h']} buys / {d['sells_24h']} sells\n\n"
        f"🔐 Mint Auth: {mint_ok} | Freeze: {frz_ok}\n"
        f"🐋 Top-10 Holders: <b>{top10}</b>\n\n"
        f"<b>Risk Checks:</b>\n{warn_blk}\n\n"
        f"⚡ <i>Powered by CoinGecko & Solana RPC • @{bot_username}</i>"
    )


class DriftGuardBot:
    def __init__(self, token: str, conn: sqlite3.Connection):
        self.token = token
        self.api = f"https://api.telegram.org/bot{token}"
        self.conn = conn
        self.bot_username = "DriftGuardRadarBot"
        self.cg_key = None
        if os.path.exists(COINGECKO_KEY_PATH):
            try:
                self.cg_key = json.load(open(COINGECKO_KEY_PATH)).get("api_key")
            except Exception:
                pass
        self.crypto_token = None
        if os.path.exists(CRYPTO_PAY_PATH):
            try:
                self.crypto_token = json.load(open(CRYPTO_PAY_PATH)).get("token")
            except Exception:
                pass

    async def tg(self, client: httpx.AsyncClient, method: str, payload: dict | None = None):
        r = await client.post(f"{self.api}/{method}", json=payload or {}, timeout=35)
        return r.json()

    async def send_msg(self, client: httpx.AsyncClient, chat_id: int, text: str, reply_markup: dict | None = None):
        body = {"chat_id": chat_id, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True}
        if reply_markup:
            body["reply_markup"] = reply_markup
        return await self.tg(client, "sendMessage", body)

    async def handle_message(self, client: httpx.AsyncClient, msg: dict):
        chat_id = msg["chat"]["id"]
        is_group = msg["chat"]["type"] in ("group", "supergroup")
        user = msg.get("from") or {}
        user_id = user.get("id", chat_id)
        username = user.get("username", "")

        if "successful_payment" in msg:
            sp = msg["successful_payment"]
            payload = json.loads(sp.get("invoice_payload", "{}"))
            plan_id = payload.get("plan_id", "pro_30d")
            days = PLANS.get(plan_id, PLANS["pro_30d"])["days"]
            now = int(time.time())
            row = self.conn.execute("SELECT pro_until FROM users WHERE user_id=?", (user_id,)).fetchone()
            base = max(now, row["pro_until"] if row else now)
            new_until = base + days * 86400
            self.conn.execute("UPDATE users SET pro_until=? WHERE user_id=?", (new_until, user_id))
            self.conn.execute(
                "INSERT OR IGNORE INTO payments(user_id, plan_id, method, amount, charge_id, created_at) VALUES(?,?,?,?,?,?)",
                (user_id, plan_id, "stars", str(sp.get("total_amount", 0)), sp.get("telegram_payment_charge_id", ""), now),
            )
            self.conn.commit()
            exp = datetime.fromtimestamp(new_until, tz=timezone.utc).strftime("%Y-%m-%d")
            await self.send_msg(client, chat_id, f"✅ <b>DriftGuard PRO activated until {exp} UTC!</b>\nYou now have 30 real-time price & liquidity-rug alerts.")
            return

        text = (msg.get("text") or "").strip()
        if not text:
            return

        if text.startswith("/start"):
            parts = text.split(maxsplit=1)
            ref_id = None
            if len(parts) > 1 and parts[1] == "pro":
                ensure_user(self.conn, user_id, username)
                kb = {"inline_keyboard": [
                    [{"text": "⭐️ PRO 30 Days — 99 Stars", "callback_data": "buy:pro_30d"}],
                    [{"text": "⭐️ PRO 90 Days — 249 Stars", "callback_data": "buy:pro_90d"}],
                    [{"text": "👑 PRO Lifetime — 499 Stars", "callback_data": "buy:pro_life"}],
                ]}
                await self.send_msg(client, chat_id, "🚀 <b>Upgrade to DriftGuard PRO</b>\nUnlock 30 real-time Solana price & liquidity-rug alerts:", reply_markup=kb)
                return
            if len(parts) > 1 and parts[1].startswith("scan_"):
                ensure_user(self.conn, user_id, username)
                mint = parts[1][5:]
                d = await analyze_solana_token(client, mint, self.cg_key)
                await self.send_msg(client, chat_id, format_scan_card(d, self.bot_username))
                return
            if len(parts) > 1 and parts[1].startswith("ref_"):
                try:
                    ref_id = int(parts[1][4:])
                except ValueError:
                    pass
            ensure_user(self.conn, user_id, username, ref_id)
            max_a = get_max_alerts(self.conn, user_id)
            await self.send_msg(client, chat_id,
                "🛡️ <b>DriftGuard Radar — Solana Pre-Swap Safety & Alpha</b>\n\n"
                "Paste any Solana token mint address (in DM or in any group!) to get an instant risk score, Mint/Freeze authority check, Top-10 holder concentration, liquidity depth & volume.\n\n"
                "<b>Commands:</b>\n"
                "• Send any Solana CA (e.g. <code>DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263</code>)\n"
                "• <code>/scan &lt;mint&gt;</code> — full safety check\n"
                "• <code>/alert &lt;mint&gt; &lt;target_price&gt;</code> — price alert\n"
                "• <code>/liqguard &lt;mint&gt; &lt;drop_%&gt;</code> — liquidity-rug alert\n"
                "• <code>/wallet &lt;solana_address&gt;</code> — check SOL balance\n"
                "• <code>/alerts</code> — view active alerts (quota: <b>" + str(max_a) + "</b>)\n"
                "• <code>/pro</code> — unlock 30 real-time alerts with Telegram Stars ⭐️\n\n"
                "• <code>/trending</code> — top trending Solana pools\n\n"
                f"🎁 Invite traders: <code>https://t.me/{self.bot_username}?start=ref_{user_id}</code> (+2 free alerts each)",
                reply_markup={"inline_keyboard": [[{"text": "🌐 Open Web Mini-App Scanner", "web_app": {"url": "https://driftwork-dev.github.io/driftguard-radar/"}}]]}
            )
            return

        ensure_user(self.conn, user_id, username)
        cmd, _, arg = text.partition(" ")
        cmd_l = cmd.split("@")[0].lower()
        arg = arg.strip()

        if cmd_l == "/pro":
            kb = {"inline_keyboard": [
                [{"text": "⭐️ PRO 30 Days — 99 Stars", "callback_data": "buy:pro_30d"}],
                [{"text": "⭐️ PRO 90 Days — 249 Stars", "callback_data": "buy:pro_90d"}],
                [{"text": "👑 PRO Lifetime — 499 Stars", "callback_data": "buy:pro_life"}],
            ]}
            await self.send_msg(client, chat_id,
                "🚀 <b>DriftGuard PRO</b>\n"
                "• <b>30</b> real-time price & liquidity-rug alerts (60s polling)\n"
                "• Instant alerts when LP drops suddenly\n"
                "• Unlimited group & DM token scans\n\nChoose a plan:", reply_markup=kb)
            return

        if cmd_l == "/alerts":
            rows = self.conn.execute("SELECT id, mint, symbol, kind, threshold FROM alerts WHERE user_id=? AND active=1", (user_id,)).fetchall()
            max_a = get_max_alerts(self.conn, user_id)
            lines = "\n".join(f"• #{r['id']} <b>${r['symbol']}</b> [{r['kind']}] target={r['threshold']}" for r in rows) or "None active."
            await self.send_msg(client, chat_id, f"🔔 <b>Active Alerts ({len(rows)}/{max_a})</b>\n\n{lines}\n\nUse <code>/del &lt;id&gt;</code> to remove.")
            return

        if cmd_l == "/del" and arg.isdigit():
            self.conn.execute("DELETE FROM alerts WHERE id=? AND user_id=?", (int(arg), user_id))
            self.conn.commit()
            await self.send_msg(client, chat_id, f"🗑 Removed alert #{arg}.")
            return

        if cmd_l in ("/alert", "/liqguard"):
            parts = arg.split()
            if len(parts) < 2:
                await self.send_msg(client, chat_id, f"Usage: <code>{cmd_l} &lt;mint&gt; &lt;value&gt;</code>")
                return
            mint, val_s = parts[0], parts[1]
            try:
                val = float(val_s)
            except ValueError:
                await self.send_msg(client, chat_id, "❌ Invalid numeric value.")
                return
            max_a = get_max_alerts(self.conn, user_id)
            cur = self.conn.execute("SELECT COUNT(*) FROM alerts WHERE user_id=? AND active=1", (user_id,)).fetchone()[0]
            if cur >= max_a:
                await self.send_msg(client, chat_id, f"⚠️ Alert limit reached ({cur}/{max_a}). Run /pro to unlock 30 alerts!")
                return
            d = await analyze_solana_token(client, mint, self.cg_key)
            if not d.get("found"):
                await self.send_msg(client, chat_id, "❌ Token not found.")
                return
            kind = "price_above" if (cmd_l == "/alert" and val >= d["price_usd"]) else ("price_below" if cmd_l == "/alert" else "liq_drop_pct")
            base_v = d["liq_usd"] if kind == "liq_drop_pct" else d["price_usd"]
            self.conn.execute(
                "INSERT INTO alerts(user_id, mint, symbol, kind, threshold, baseline_val, created_at) VALUES(?,?,?,?,?,?,?)",
                (user_id, mint, d["symbol"], kind, val, base_v, int(time.time())),
            )
            self.conn.commit()
            await self.send_msg(client, chat_id, f"✅ Set <b>{kind}</b> alert for <b>${html.escape(d['symbol'])}</b> (threshold: <code>{val}</code>, current price: {fmt_usd(d['price_usd'])}, liq: {fmt_usd(d['liq_usd'])}).")
            return

        if cmd_l == "/wallet" and arg:
            m = SOL_MINT_RE.search(arg)
            if not m:
                await self.send_msg(client, chat_id, "❌ Invalid Solana wallet address.")
                return
            addr = m.group(1)
            r = await client.post("https://solana-rpc.publicnode.com", json={"jsonrpc": "2.0", "id": 1, "method": "getBalance", "params": [addr]}, timeout=12)
            lamports = (r.json().get("result") or {}).get("value", 0)
            sol = lamports / 1e9
            await self.send_msg(client, chat_id, f"👛 Wallet <code>{addr}</code>\nBalance: <b>{sol:.4f} SOL</b>\n🔍 <a href='https://solscan.io/account/{addr}'>View on Solscan</a>")
            return

        if cmd_l == "/trending":
            r = await client.get("https://api.geckoterminal.com/api/v2/networks/solana/trending_pools?page=1")
            pools = (r.json().get("data") or [])[:6] if r.status_code == 200 else []
            lines = []
            for p_item in pools:
                a = p_item.get("attributes") or {}
                m_id = ((p_item.get("relationships") or {}).get("base_token") or {}).get("data", {}).get("id", "").replace("solana_", "")
                ch = float((a.get("price_change_percentage") or {}).get("h24") or 0)
                lines.append(f"• <b>{html.escape(a.get('name',''))}</b> | {fmt_usd(float(a.get('base_token_price_usd') or 0))} ({ch:+.1f}%)\n  <code>{m_id}</code>")
            msg_out = "🔥 <b>Trending Solana Pools (CoinGecko / GeckoTerminal)</b>\n\n" + ("\n".join(lines) or "Unavailable right now.") + "\n\nTap any mint address to scan!"
            await self.send_msg(client, chat_id, msg_out)
            return

        if cmd_l == "/paysupport":
            await self.send_msg(client, chat_id, "💳 Stars payments are handled natively via Telegram. Contact support for billing help.")
            return

        # Scan if /scan or raw Solana address in DM or group
        target_mint = None
        if cmd_l == "/scan" and arg:
            m = SOL_MINT_RE.search(arg)
            if m:
                target_mint = m.group(1)
        elif not text.startswith("/"):
            m = SOL_MINT_RE.search(text)
            if m:
                target_mint = m.group(1)

        if target_mint:
            self.conn.execute("UPDATE users SET scans_count = scans_count + 1 WHERE user_id=?", (user_id,))
            self.conn.commit()
            d = await analyze_solana_token(client, target_mint, self.cg_key)
            card = format_scan_card(d, self.bot_username)
            kb = None
            if d.get("found"):
                kb = {"inline_keyboard": [
                    [{"text": "🔄 Refresh", "callback_data": f"scan:{target_mint}"}, {"text": "📊 DexScreener", "url": d["pair_url"]}],
                    [{"text": "🚨 Set Rug/Price Alert (PRO)", "url": f"https://t.me/{self.bot_username}?start=pro"}],
                ]}
            await self.send_msg(client, chat_id, card, reply_markup=kb)

    async def handle_callback(self, client: httpx.AsyncClient, cb: dict):
        cb_id = cb["id"]
        data = cb.get("data", "")
        user_id = cb["from"]["id"]
        chat_id = cb["message"]["chat"]["id"]
        msg_id = cb["message"]["message_id"]
        await self.tg(client, "answerCallbackQuery", {"callback_query_id": cb_id})

        if data.startswith("scan:"):
            mint = data.split(":", 1)[1]
            d = await analyze_solana_token(client, mint, self.cg_key)
            card = format_scan_card(d, self.bot_username)
            kb = {"inline_keyboard": [
                [{"text": "🔄 Refresh", "callback_data": f"scan:{mint}"}, {"text": "📊 DexScreener", "url": d.get("pair_url", f"https://dexscreener.com/solana/{mint}")}],
                [{"text": "🚨 Set Rug/Price Alert (PRO)", "url": f"https://t.me/{self.bot_username}?start=pro"}],
            ]}
            await self.tg(client, "editMessageText", {"chat_id": chat_id, "message_id": msg_id, "text": card, "parse_mode": "HTML", "disable_web_page_preview": True, "reply_markup": kb})
        elif data.startswith("buy:"):
            plan_id = data.split(":", 1)[1]
            plan = PLANS.get(plan_id)
            if not plan:
                return
            await self.tg(client, "sendInvoice", {
                "chat_id": chat_id,
                "title": plan["title"],
                "description": plan["desc"],
                "payload": json.dumps({"user_id": user_id, "plan_id": plan_id}),
                "provider_token": "",
                "currency": "XTR",
                "prices": [{"label": plan["title"], "amount": plan["stars"]}],
            })

    async def poll_telegram(self, client: httpx.AsyncClient):
        me = await self.tg(client, "getMe")
        if me.get("ok"):
            self.bot_username = me["result"].get("username", self.bot_username)
            log.info("Started bot @%s", self.bot_username)
        offset = 0
        while True:
            try:
                resp = await self.tg(client, "getUpdates", {"offset": offset, "timeout": 25, "allowed_updates": ["message", "callback_query", "pre_checkout_query"]})
                for upd in resp.get("result", []):
                    offset = upd["update_id"] + 1
                    if "pre_checkout_query" in upd:
                        await self.tg(client, "answerPreCheckoutQuery", {"pre_checkout_query_id": upd["pre_checkout_query"]["id"], "ok": True})
                    elif "callback_query" in upd:
                        await self.handle_callback(client, upd["callback_query"])
                    elif "message" in upd:
                        await self.handle_message(client, upd["message"])
            except Exception as e:
                log.warning("poll error: %s", e)
                await asyncio.sleep(3)

    async def alert_loop(self, client: httpx.AsyncClient):
        while True:
            try:
                rows = self.conn.execute("SELECT * FROM alerts WHERE active=1").fetchall()
                mints = sorted({r["mint"] for r in rows})
                prices = {}
                for m in mints:
                    try:
                        prices[m] = await analyze_solana_token(client, m, self.cg_key)
                    except Exception:
                        pass
                for r in rows:
                    d = prices.get(r["mint"])
                    if not d or not d.get("found"):
                        continue
                    triggered = False
                    msg_txt = ""
                    if r["kind"] == "price_above" and d["price_usd"] >= r["threshold"]:
                        triggered = True
                        msg_txt = f"🚀 <b>Price Alert (${html.escape(r['symbol'])})</b>\nCrossed above <code>{fmt_usd(r['threshold'])}</code>! Now: <b>{fmt_usd(d['price_usd'])}</b>"
                    elif r["kind"] == "price_below" and d["price_usd"] <= r["threshold"]:
                        triggered = True
                        msg_txt = f"📉 <b>Price Alert (${html.escape(r['symbol'])})</b>\nDropped below <code>{fmt_usd(r['threshold'])}</code>! Now: <b>{fmt_usd(d['price_usd'])}</b>"
                    elif r["kind"] == "liq_drop_pct" and r["baseline_val"] > 0:
                        drop = ((r["baseline_val"] - d["liq_usd"]) / r["baseline_val"]) * 100.0
                        if drop >= r["threshold"]:
                            triggered = True
                            msg_txt = f"🚨 <b>LIQUIDITY DROP ALERT (${html.escape(r['symbol'])})</b>\nLiquidity fell <b>{drop:.1f}%</b> ({fmt_usd(r['baseline_val'])} → {fmt_usd(d['liq_usd'])})!"
                    if triggered:
                        await self.send_msg(client, r["user_id"], msg_txt)
                        self.conn.execute("UPDATE alerts SET active=0 WHERE id=?", (r["id"],))
                        self.conn.commit()
            except Exception as e:
                log.warning("alert error: %s", e)
            await asyncio.sleep(60)


async def main():
    bots = json.load(open(SECRETS_PATH))
    token = bots["DriftGuardRadarBot"]["token"]
    conn = init_db()
    bot = DriftGuardBot(token, conn)
    async with httpx.AsyncClient(follow_redirects=True, timeout=15) as client:
        await asyncio.gather(bot.poll_telegram(client), bot.alert_loop(client))


if __name__ == "__main__":
    asyncio.run(main())
