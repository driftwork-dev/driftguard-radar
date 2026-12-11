# DriftGuard Radar — Solana Pre-Swap Safety, Holder Risk & Rug-Drop Alert Suite

**Live Web App & Telegram Mini App:** https://driftwork-dev.github.io/driftguard-radar/  
**Live Telegram Bot:** [@DriftGuardRadarBot](https://t.me/DriftGuardRadarBot)

DriftGuard Radar protects Solana traders before every swap by combining real-time on-chain SPL mint inspection, holder concentration analysis, RugCheck security flags, DexScreener order flow, and CoinGecko / GeckoTerminal pool OHLCV & trending data into one instant verdict (0–100 score) — available inside any Telegram DM/group or directly in the web Mini App.

## How CoinGecko API Is Used
- **Trending Solana Pools Discovery**: Fetches live trending Solana pools (`/onchain/networks/solana/trending_pools` via CoinGecko Onchain / GeckoTerminal API) so traders can inspect newly active liquidity pools in one click.
- **Token Price, Liquidity & FDV Normalization**: Queries Solana token market metrics (`/onchain/networks/solana/tokens/{mint}`) with automatic support for CoinGecko Analyst/Pro API key (`x-cg-pro-api-key`) and public fallback.
- **24h Hourly OHLCV Sparklines**: Pulls pool OHLCV candles (`/onchain/networks/solana/pools/{pool}/ohlcv/hour`) to render live price-action sparklines next to safety checks.

## How Solana Is Used
- **On-Chain SPL Mint Inspection**: Calls Solana Mainnet JSON-RPC (`getAccountInfo` with `jsonParsed`) to inspect live `mintAuthority` (can the owner inflate supply?) and `freezeAuthority` (can the owner freeze buyer wallets?).
- **Holder Concentration Risk**: Uses `getTokenLargestAccounts` and RugCheck holder breakdowns to calculate Top-10 holder concentration %.
- **Solana Wallet Balance Lookup**: Supports `/wallet <solana_address>` via Solana RPC `getBalance`.
- **Constant-Product Pre-Swap Impact Estimator**: Computes approximate slippage impact for `$1,000` and `$10,000` swaps against live Solana DEX pool depth and links directly to Jupiter Swap.

## Features & Monetization
- **Group & DM Token Scanner**: Paste any Solana mint address (or `/scan <mint>`) for an instant risk card.
- **Real-Time Price & Liquidity-Rug Alerts**: `/alert <mint> <price>` and `/liqguard <mint> <drop_%>` monitor Solana tokens every 60 seconds.
- **Native Telegram Stars (`XTR`) Billing**: Free tier includes unlimited scans + 2 alerts; PRO unlocks 30 alerts via `/pro` (`99` / `249` / `499` Telegram Stars).

## Setup
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# configure secrets and run:
python bot.py
```

## Screenshots
![BONK Pre-Swap Scan & Trending Pools](docs/screenshot-bonk.png)
![Jupiter Safety Report](docs/screenshot-jup.png)
