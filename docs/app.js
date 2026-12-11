if (window.Telegram?.WebApp) {
  window.Telegram.WebApp.ready();
  window.Telegram.WebApp.expand();
}

const fmtUsd = (v) => {
  const n = Number(v || 0);
  if (n >= 1e9) return `$${(n / 1e9).toFixed(2)}B`;
  if (n >= 1e6) return `$${(n / 1e6).toFixed(2)}M`;
  if (n >= 1e3) return `$${(n / 1e3).toFixed(1)}K`;
  if (n >= 1) return `$${n.toFixed(2)}`;
  if (n >= 0.0001) return `$${n.toFixed(5)}`;
  return `$${n.toFixed(8)}`;
};

function drawSparkline(closes) {
  const svg = document.getElementById('sparkSvg');
  if (!closes || closes.length < 2) {
    svg.innerHTML = '<text x="10" y="44" fill="#8b9bb4" font-size="12">No recent OHLCV points available</text>';
    return;
  }
  const min = Math.min(...closes);
  const max = Math.max(...closes);
  const span = max - min || 1;
  const pts = closes.map((v, i) => {
    const x = (i / (closes.length - 1)) * 392 + 4;
    const y = 72 - ((v - min) / span) * 64;
    return `${x.toFixed(1)},${y.toFixed(1)}`;
  }).join(' ');
  const up = closes[closes.length - 1] >= closes[0];
  const col = up ? '#22c55e' : '#ef4444';
  svg.innerHTML = `<polyline fill="none" stroke="${col}" stroke-width="2.5" stroke-linejoin="round" points="${pts}" />`;
}

async function fetchSolanaRpcMint(mint) {
  try {
    const r = await fetch('https://api.mainnet-beta.solana.com', {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ jsonrpc: '2.0', id: 1, method: 'getAccountInfo', params: [mint, { encoding: 'jsonParsed' }] })
    });
    if (!r.ok) return null;
    const j = await r.json();
    return j?.result?.value?.data?.parsed?.info || null;
  } catch { return null; }
}

async function scanToken(mint) {
  const status = document.getElementById('statusBar');
  status.textContent = `Scanning ${mint} across CoinGecko/GeckoTerminal, DexScreener, RugCheck & Solana RPC...`;
  document.getElementById('mintInput').value = mint;

  const [dxRes, gtRes, rcRes, rpcInfo] = await Promise.all([
    fetch(`https://api.dexscreener.com/latest/dex/tokens/${mint}`).then(r => r.ok ? r.json() : null).catch(() => null),
    fetch(`https://api.geckoterminal.com/api/v2/networks/solana/tokens/${mint}`).then(r => r.ok ? r.json() : null).catch(() => null),
    fetch(`https://api.rugcheck.xyz/v1/tokens/${mint}/report`).then(r => r.ok ? r.json() : null).catch(() => null),
    fetchSolanaRpcMint(mint),
  ]);

  const pairs = (dxRes?.pairs || []).filter(p => p.chainId === 'solana').sort((a, b) => (b.liquidity?.usd || 0) - (a.liquidity?.usd || 0));
  const top = pairs[0] || {};
  const gtAttr = gtRes?.data?.attributes || {};

  const symbol = top.baseToken?.symbol || gtAttr.symbol || mint.slice(0, 6);
  const name = top.baseToken?.name || gtAttr.name || symbol;
  const price = Number(top.priceUsd || gtAttr.price_usd || 0);
  const liq = Number(top.liquidity?.usd || gtAttr.total_reserve_in_usd || 0);
  const vol = Number(top.volume?.h24 || gtAttr.volume_usd?.h24 || 0);
  const fdv = Number(top.fdv || gtAttr.fdv_usd || 0);
  const ch24 = Number(top.priceChange?.h24 || 0);
  const buys = Number(top.txns?.h24?.buys || 0);
  const sells = Number(top.txns?.h24?.sells || 0);
  const ageDays = top.pairCreatedAt ? ((Date.now() - top.pairCreatedAt) / 86400000).toFixed(1) : null;

  const mintAuth = rpcInfo ? rpcInfo.mintAuthority : (rcRes?.token?.mintAuthority ?? null);
  const freezeAuth = rpcInfo ? rpcInfo.freezeAuthority : (rcRes?.token?.freezeAuthority ?? null);
  const topHolders = rcRes?.topHolders || [];
  const top10Pct = topHolders.length ? Math.min(100, topHolders.slice(0, 10).reduce((s, h) => s + Number(h.pct || 0), 0)).toFixed(1) : null;
  const risks = rcRes?.risks || [];

  let score = 100;
  const items = [];
  if (mintAuth) { score -= 35; items.push(['Mint Authority', '🚨 ACTIVE (Can mint)', 'risk']); }
  else { items.push(['Mint Authority', '✅ Renounced', 'safe']); }

  if (freezeAuth) { score -= 25; items.push(['Freeze Authority', '🚨 ACTIVE (Can freeze)', 'risk']); }
  else { items.push(['Freeze Authority', '✅ Renounced', 'safe']); }

  if (liq < 5000) { score -= 30; items.push(['Pool Depth', `🚨 Low (${fmtUsd(liq)})`, 'risk']); }
  else if (liq < 25000) { score -= 15; items.push(['Pool Depth', `⚠️ Thin (${fmtUsd(liq)})`, 'caution']); }
  else { items.push(['Pool Depth', `✅ Healthy (${top.dexId || 'DEX'}, ${ageDays ? ageDays + 'd' : 'active'})`, 'safe']); }

  if (top10Pct !== null) {
    if (Number(top10Pct) > 70) { score -= 20; items.push(['Top-10 Holders', `🚨 ${top10Pct}%`, 'risk']); }
    else if (Number(top10Pct) > 40) { score -= 10; items.push(['Top-10 Holders', `⚠️ ${top10Pct}%`, 'caution']); }
    else { items.push(['Top-10 Holders', `✅ ${top10Pct}%`, 'safe']); }
  }
  for (const r of risks.slice(0, 3)) {
    if (r.level === 'danger') score -= 15;
    else if (r.level === 'warn') score -= 5;
    items.push([r.name, r.level === 'danger' ? '🚨 Danger' : '⚠️ Warning', r.level === 'danger' ? 'risk' : 'caution']);
  }
  score = Math.max(0, Math.min(100, score));

  document.getElementById('tokTitle').textContent = `${name} ($${symbol})`;
  document.getElementById('tokMint').textContent = mint;
  document.getElementById('scoreNum').textContent = `${score}/100`;
  const badge = document.getElementById('scoreBadge');
  badge.className = 'badge ' + (score >= 75 ? 'safe' : (score >= 45 ? 'caution' : 'risk'));
  badge.textContent = score >= 75 ? '🟢 SAFE' : (score >= 45 ? '🟡 CAUTION' : '🔴 HIGH RISK');

  document.getElementById('mPrice').textContent = fmtUsd(price);
  document.getElementById('mLiq').textContent = fmtUsd(liq);
  document.getElementById('mVol').textContent = fmtUsd(vol);
  document.getElementById('mFdv').textContent = fmtUsd(fdv);

  document.getElementById('buysCnt').textContent = buys;
  document.getElementById('sellsCnt').textContent = sells;
  const totalTx = buys + sells;
  const bp = totalTx > 0 ? Math.round((buys / totalTx) * 100) : 50;
  document.getElementById('buyPct').textContent = `${bp}% buy flow`;
  document.getElementById('buyBar').style.width = `${bp}%`;

  const chgEl = document.getElementById('chg24h');
  chgEl.textContent = `${ch24 >= 0 ? '+' : ''}${ch24.toFixed(2)}%`;
  chgEl.style.color = ch24 >= 0 ? '#22c55e' : '#ef4444';

  document.getElementById('checksList').innerHTML = items.map(([k, v]) =>
    `<div class="check-item"><span class="muted">${k}</span><b>${v}</b></div>`
  ).join('');

  if (liq > 0) {
    const imp1k = ((1000 / (liq / 2)) * 100).toFixed(2);
    const imp10k = ((10000 / (liq / 2)) * 100).toFixed(2);
    document.getElementById('impactEst').innerHTML =
      `• $1,000 swap est. price impact: <b>~${imp1k}%</b><br>• $10,000 swap est. price impact: <b>~${imp10k}%</b>`;
  } else {
    document.getElementById('impactEst').textContent = 'Insufficient pool liquidity data.';
  }

  document.getElementById('tgAlertBtn').href = `https://t.me/DriftGuardRadarBot?start=scan_${mint}`;
  document.getElementById('jupBtn').href = `https://jup.ag/swap/SOL-${mint}`;
  document.getElementById('dexBtn').href = top.url || `https://dexscreener.com/solana/${mint}`;

  // Fetch OHLCV sparkline from GeckoTerminal
  const poolAddr = top.pairAddress;
  if (poolAddr) {
    fetch(`https://api.geckoterminal.com/api/v2/networks/solana/pools/${poolAddr}/ohlcv/hour?limit=24`)
      .then(r => r.ok ? r.json() : null)
      .then(j => {
        const list = (j?.data?.attributes?.ohlcv_list || []).slice().reverse();
        drawSparkline(list.map(row => Number(row[4])));
      }).catch(() => drawSparkline([]));
  } else {
    drawSparkline([]);
  }

  status.textContent = `Report updated for ${name} ($${symbol}) at ${new Date().toLocaleTimeString()}`;
}

async function loadTrending() {
  const tbody = document.getElementById('trendingBody');
  try {
    const r = await fetch('https://api.geckoterminal.com/api/v2/networks/solana/trending_pools?include=base_token&page=1');
    const j = await r.json();
    const pools = (j?.data || []).slice(0, 10);
    tbody.innerHTML = pools.map(p => {
      const a = p.attributes || {};
      const baseId = p.relationships?.base_token?.data?.id || '';
      const mint = baseId.replace('solana_', '');
      const ch = Number(a.price_change_percentage?.h24 || 0);
      const col = ch >= 0 ? '#22c55e' : '#ef4444';
      return `<tr class="pool-row" data-mint="${mint}">
        <td><b>${(a.name || '').split('/')[0]}</b><br><span class="muted" style="font-size:11px">${a.name || ''}</span></td>
        <td>${fmtUsd(a.base_token_price_usd)}</td>
        <td style="color:${col}">${ch >= 0 ? '+' : ''}${ch.toFixed(1)}%</td>
        <td>${fmtUsd(a.reserve_in_usd)}</td>
      </tr>`;
    }).join('');
    tbody.querySelectorAll('.pool-row').forEach(row => {
      row.addEventListener('click', () => {
        const m = row.getAttribute('data-mint');
        if (m) scanToken(m);
      });
    });
  } catch (e) {
    tbody.innerHTML = '<tr><td colspan="4" class="muted">Failed to fetch trending pools</td></tr>';
  }
}

document.getElementById('scanBtn').addEventListener('click', () => {
  const m = document.getElementById('mintInput').value.trim();
  if (m) scanToken(m);
});
document.getElementById('mintInput').addEventListener('keydown', (e) => {
  if (e.key === 'Enter') document.getElementById('scanBtn').click();
});
document.querySelectorAll('.pill').forEach(el => {
  el.addEventListener('click', () => scanToken(el.getAttribute('data-mint')));
});

const urlMint = new URLSearchParams(location.search).get('mint');
scanToken(urlMint || 'DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263');
loadTrending();


async function auditWallet(addr) {
  const out = document.getElementById('walletResult');
  out.textContent = `Auditing ${addr.slice(0,6)}...${addr.slice(-4)} via Solana Mainnet RPC...`;
  document.getElementById('walletInput').value = addr;
  try {
    const rpc = (method, params) => fetch('https://api.mainnet-beta.solana.com', {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ jsonrpc: '2.0', id: 1, method, params })
    }).then(r => r.json());
    const [balRes, tokRes] = await Promise.all([
      rpc('getBalance', [addr]),
      rpc('getTokenAccountsByOwner', [addr, { programId: 'TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA' }, { encoding: 'jsonParsed' }])
    ]);
    const sol = ((balRes?.result?.value || 0) / 1e9).toFixed(4);
    const accts = (tokRes?.result?.value || [])
      .map(a => a.account?.data?.parsed?.info)
      .filter(i => i && Number(i.tokenAmount?.uiAmount || 0) > 0);
    if (!accts.length) {
      out.innerHTML = `SOL Balance: <b>${sol} SOL</b> • 0 non-zero SPL tokens found.`;
      return;
    }
    const itemsHtml = accts.slice(0, 6).map(i => {
      const m = i.mint;
      const amt = Number(i.tokenAmount.uiAmount).toLocaleString(undefined, { maximumFractionDigits: 4 });
      return `<div style="display:flex;justify-content:space-between;align-items:center;padding:4px 0;border-bottom:1px solid var(--border)">
        <span class="mono">${m.slice(0,6)}...${m.slice(-4)} (${amt})</span>
        <button class="pill" onclick="scanToken('${m}')">Scan</button>
      </div>`;
    }).join('');
    out.innerHTML = `SOL Balance: <b>${sol} SOL</b> • <b>${accts.length}</b> SPL token(s):<div style="margin-top:6px">${itemsHtml}</div>`;
  } catch (e) {
    out.textContent = 'Solana RPC rate-limited or invalid address; try again in a moment.';
  }
}

document.getElementById('connectWalletBtn')?.addEventListener('click', async () => {
  const provider = window.solana || window.phantom?.solana || window.solflare;
  if (!provider) {
    document.getElementById('walletResult').innerHTML = 'No browser wallet detected — paste any Solana address below (e.g. <span class="pill" onclick="auditWallet(\'36vJZHwJcf96774FWdtLKJrMmEx69Q8jwsvMVp5iNkfs\')">Demo Wallet</span>).';
    return;
  }
  try {
    const resp = await provider.connect();
    await auditWallet(resp.publicKey.toString());
  } catch (e) {
    document.getElementById('walletResult').textContent = 'Wallet connection cancelled.';
  }
});

document.getElementById('scanWalletBtn')?.addEventListener('click', () => {
  const addr = document.getElementById('walletInput').value.trim();
  if (addr) auditWallet(addr);
});
