#!/usr/bin/env python3
"""pm_utils — Utilidades de formato, Telegram, EVM y precios."""
import json, math, datetime, os, urllib.request, urllib.error, time
from pm_config import *

# -----------------------------------------------------------------------------
# UTILIDADES
# -----------------------------------------------------------------------------
def fmt_usd(v: float | None) -> str:
    if v is None: return "—"
    if abs(v) >= 1000: return "$" + "{:,.2f}".format(v)
    return "$%.2f" % v

def fmt_pct(v: float | None) -> str:
    if v is None: return "—"
    return "%.2f%%" % v

def fmt_amount(v: float | None, sym: str = "") -> str:
    """Format token amount: 4 decimals for small values, 2 for large."""
    if v is None: return "—"
    if abs(v) >= 10000: return "{:,.0f}".format(v)
    if abs(v) >= 100:   return "{:,.2f}".format(v)
    return "{:.4f}".format(v)

# SYM_TO_CG y CG_HIST_IDS viven en pm_config (fuente única de verdad para los
# mapas símbolo→CoinGecko) y llegan aquí vía `from pm_config import *`.

def cg_price(sym: str, prices: dict[str, float]) -> float:
    """USD price for sym using the prices dict from CoinGecko.
    Returns 1.0 for stablecoins, 0.0 if unknown."""
    if sym in STABLES:
        return 1.0
    cg = SYM_TO_CG.get(sym)
    return prices.get(cg, 0.0) if (cg and prices) else 0.0

def now_utc() -> str:
    """Hora local del sistema con offset UTC explícito (p.ej. UTC+2 en verano en España)."""
    now = datetime.datetime.now().astimezone()
    total_sec = int(now.utcoffset().total_seconds())
    h, m = divmod(abs(total_sec), 3600)
    sign = "+" if total_sec >= 0 else "-"
    tz_str = "UTC%s%d" % (sign, h) if m == 0 else "UTC%s%02d:%02d" % (sign, h, m // 60)
    return now.strftime("%Y-%m-%d %H:%M:%S ") + tz_str

def send_telegram_document(path: str, caption: str = "") -> bool:
    """Envía un archivo (p.ej. el dashboard HTML) al chat de Telegram."""
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID or not os.path.exists(path):
        return False
    import uuid
    boundary = uuid.uuid4().hex
    with open(path, "rb") as fh:
        data = fh.read()
    parts = []
    for name, value in (("chat_id", str(TELEGRAM_CHAT_ID)), ("caption", caption)):
        parts.append(("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n"
                      % (boundary, name, value)).encode())
    parts.append(("--%s\r\nContent-Disposition: form-data; name=\"document\"; filename=\"%s\"\r\n"
                  "Content-Type: text/html\r\n\r\n" % (boundary, os.path.basename(path))).encode()
                 + data + b"\r\n")
    parts.append(("--%s--\r\n" % boundary).encode())
    try:
        req = urllib.request.Request(
            "https://api.telegram.org/bot%s/sendDocument" % TELEGRAM_TOKEN,
            data=b"".join(parts),
            headers={"Content-Type": "multipart/form-data; boundary=%s" % boundary})
        with urllib.request.urlopen(req, timeout=30) as r: r.read()
        return True
    except Exception as e:
        print("  ! Telegram documento: %s" % e)
        return False

# ── Un único mensaje de Telegram por ejecución ───────────────────────────────
# Durante la ejecución, send_telegram() no envía nada: guarda los avisos.
# Al final, flush_telegram() manda UN solo mensaje: la cabecera (total,
# precios y health factors) seguida de todos los avisos de esa ejecución.
_ALERT_HEADER = ""
_DEFER        = False
_QUEUE        = []
_FLUSHED      = False

def defer_telegram(on: bool = True):
    global _DEFER
    _DEFER = on

def set_alert_header(text: str):
    global _ALERT_HEADER
    _ALERT_HEADER = text or ""

def flush_telegram() -> bool:
    """Envía el mensaje único de la ejecución (cabecera + avisos). Solo una vez."""
    global _DEFER, _FLUSHED
    _DEFER = False
    if _FLUSHED:
        return True
    _FLUSHED = True
    alerts = "\n\n".join(_QUEUE)
    _QUEUE.clear()
    if ALERTS_PAUSED or not (_ALERT_HEADER or alerts):
        return True
    if _ALERT_HEADER and alerts:
        text = _ALERT_HEADER + "\n\n" + "\u2500" * 12 + "\n" + alerts
    else:
        text = _ALERT_HEADER or alerts
    # Límite de Telegram (4096): se parte por líneas si hiciera falta
    ok, chunk = True, ""
    for line in text.split("\n"):
        if len(chunk) + len(line) + 1 > 4000:
            ok = _send_raw(chunk) and ok
            chunk = ""
        chunk += (("\n" if chunk else "") + line)
    if chunk:
        ok = _send_raw(chunk) and ok
    return ok

def send_telegram(text: str, header: bool = True) -> bool:
    """Guarda el aviso para el mensaje único de la ejecución (o lo envía
    directamente si no se está agrupando, p.ej. en pruebas sueltas)."""
    if _DEFER:
        _QUEUE.append(text)
        return True
    return _send_raw(text)

def _send_raw(text: str) -> bool:
    """Devuelve True si Telegram aceptó el mensaje."""
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID: return False
    url = API_TELEGRAM_SEND % TELEGRAM_TOKEN
    try:
        body = json.dumps({
            "chat_id": TELEGRAM_CHAT_ID, "text": text, "parse_mode": "HTML"
        }).encode()
        req = urllib.request.Request(
            url, data=body, headers={"Content-Type": "application/json"})
        # Reintentos ante fallos de red puntuales (conexión cortada, timeout)
        for _try in range(4):
            try:
                with urllib.request.urlopen(req, timeout=15) as r: r.read()
                return True
            except urllib.error.HTTPError:
                raise
            except Exception as _e:
                if _try == 3:
                    raise
                print("  ! Telegram: fallo de red (%s), reintento %d/3" % (_e, _try + 1))
                time.sleep(5)
    except urllib.error.HTTPError as e:
        # 400 = Telegram no entiende el HTML (p.ej. un "<" suelto): se reenvía
        # como texto plano para que el aviso no se pierda nunca.
        if e.code == 400:
            try:
                import re as _re, html as _html
                plain = _html.unescape(_re.sub(r"</?b>", "", text))
                body = json.dumps({"chat_id": TELEGRAM_CHAT_ID, "text": plain}).encode()
                req = urllib.request.Request(
                    url, data=body, headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=10) as r: r.read()
                print("  ! Telegram: HTML no válido, enviado como texto plano")
                return True
            except Exception as e2:
                print("  ! Telegram error (texto plano): %s" % e2)
                return False
        print("  ! Telegram error: %s" % e)
        return False
    except Exception as e:
        print("  ! Telegram error: %s" % e)
        return False

def http_get(url: str, timeout: int = 15) -> dict | list | None:
    try:
        req = urllib.request.Request(
            url, headers={"User-Agent": "portfolio-monitor/1.0",
                          "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode())
    except Exception as e:
        print("  ! GET %s — %s" % (url, e))
        return None

def evm_rpc(rpc_url: str, method: str, params: list, _retries: int = 3) -> dict | list | None:
    """Generic EVM JSON-RPC: eth_getLogs, eth_blockNumber, eth_getBlockByNumber…"""
    payload = json.dumps({
        "jsonrpc": "2.0", "id": 1, "method": method, "params": params
    }).encode()
    req = urllib.request.Request(
        rpc_url, data=payload, headers={
            "Content-Type": "application/json",
            "User-Agent":   "portfolio-monitor/1.0",
        })
    for attempt in range(_retries):
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                resp = json.loads(r.read().decode())
                if "error" in resp:
                    print("  ! EVM RPC %s: %s"
                          % (method, resp["error"].get("message", resp["error"])))
                    return None
                return resp.get("result")
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 408) and attempt < _retries - 1:
                time.sleep(2 ** attempt)
                continue
            print("  ! EVM RPC %s (%s): %s" % (method, rpc_url, e))
            return None
        except Exception as e:
            print("  ! EVM RPC %s (%s): %s" % (method, rpc_url, e))
            return None
    return None

def evm_call(rpc_url: str, to_addr: str, data: str, _retries: int = 3) -> str:
    payload = json.dumps({
        "jsonrpc": "2.0", "id": 1, "method": "eth_call",
        "params": [{"to": to_addr, "data": data}, "latest"]
    }).encode()
    req = urllib.request.Request(
        rpc_url, data=payload, headers={
            "Content-Type": "application/json",
            "User-Agent":   "portfolio-monitor/1.0",
        })
    for attempt in range(_retries):
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                resp = json.loads(r.read().decode())
                if "error" in resp:
                    print("  ! EVM RPC error (%s): %s" % (rpc_url, resp["error"]))
                    return ""
                return resp.get("result", "")
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 408) and attempt < _retries - 1:
                time.sleep(2 ** attempt)   # 1s, 2s
                continue
            print("  ! EVM call (%s): %s" % (rpc_url, e))
            return ""
        except Exception as e:
            print("  ! EVM call (%s): %s" % (rpc_url, e))
            return ""
    return ""

# -----------------------------------------------------------------------------
# PRECIOS
# -----------------------------------------------------------------------------
def fetch_evm_wallet_tokens(wallet_evm: str, prices: dict, rpc_arb_list: list[str],
                            rpc_base_list: list[str]) -> list[dict]:
    """ETH nativo + ERC-20 conocidos en Arbitrum y Base para la wallet EVM.
    Devuelve lista de {sym, amount, price, usd, chain}."""
    # balanceOf(address) selector + dirección padded a 32 bytes
    def _bal_data(addr):
        return "0x70a08231" + addr[2:].lower().zfill(64)

    def _hex_to_int(h):
        try:
            return int(h, 16) if h and h != "0x" else 0
        except Exception:
            return 0

    def _first_rpc(rpc_list, method, params):
        for rpc in rpc_list:
            r = evm_rpc(rpc, method, params)
            if r is not None:
                return r
        return None

    def _first_call(rpc_list, to, data):
        for rpc in rpc_list:
            r = evm_call(rpc, to, data)
            if r:
                return r
        return "0x"

    # Tokens ERC-20 por cadena: (sym, contract, decimals, cg_id_or_price)
    TOKENS_ARB = [
        ("USDC",   "0xaf88d065e77c8cC2239327C5EDb3A432268e5831", 6,  1.0),
        ("USDC.e", "0xFF970A61A04b1cA14834A43f5dE4533eBDDB5CC8", 6,  1.0),
        ("USDT",   "0xFd086bC7CD5C481DCC9C85ebE478A1C0b69FCbb9", 6,  1.0),
        ("WBTC",   "0x2f2a2543B76A4166549F7aaB2e75Bef0aefC5B0f", 8,  "bitcoin"),
        ("ARB",    "0x912CE59144191C1204E64559FE8253a0e49E6548", 18, "arbitrum"),
        ("wstETH", "0x5979D7b546E38E414F7E9822514be443A4800529", 18, "ethereum"),
        ("WETH",   "0x82aF49447D8a07e3bd95BD0d56f35241523fBab1", 18, "ethereum"),
    ]
    TOKENS_BASE = [
        ("USDC",   "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913", 6,  1.0),
        ("USDbC",  "0xd9aAEc86B65D86f6A7B5B1b0c42FFA531710b6CA", 6,  1.0),
        ("cbBTC",  "0xcbB7C0000aB88B473b1f5aFd9ef808440eed33Bf", 8,  "bitcoin"),
        ("cbETH",  "0x2Ae3F1Ec7F1F5012CFEab0185bfc7aa3cf0DEc22", 18, "ethereum"),
        ("WETH",   "0x4200000000000000000000000000000000000006", 18, "ethereum"),
    ]

    results = {}

    def _add(sym, chain, amount, px):
        key = (sym, chain)
        if key not in results:
            results[key] = {"sym": sym, "chain": chain, "amount": 0.0, "price": px, "usd": 0.0}
        results[key]["amount"] += amount
        results[key]["usd"]    += amount * px

    def _px(cg_or_float):
        if isinstance(cg_or_float, float): return cg_or_float
        # LST sin precio propio en este ciclo → activo base como respaldo
        return prices.get(cg_or_float) or prices.get(
            {"msol": "solana", "lido-staked-sol": "solana", "jito-staked-sol": "solana",
             "blazestake-staked-sol": "solana"}.get(cg_or_float, ""), 0.0)

    eth_px = prices.get("ethereum", 0.0)

    # ETH nativo en Arbitrum
    try:
        r = _first_rpc(rpc_arb_list, "eth_getBalance", [wallet_evm, "latest"])
        amt = _hex_to_int(r) / 1e18
        if amt > 0.0001:
            _add("ETH", "Arbitrum", amt, eth_px)
    except Exception as e:
        print("  ! EVM wallet Arb ETH: %s" % e)

    # ETH nativo en Base
    try:
        r = _first_rpc(rpc_base_list, "eth_getBalance", [wallet_evm, "latest"])
        amt = _hex_to_int(r) / 1e18
        if amt > 0.0001:
            _add("ETH", "Base", amt, eth_px)
    except Exception as e:
        print("  ! EVM wallet Base ETH: %s" % e)

    # ERC-20 en Arbitrum
    data = _bal_data(wallet_evm)
    for sym, contract, decimals, cg in TOKENS_ARB:
        try:
            r = _first_call(rpc_arb_list, contract, data)
            amt = _hex_to_int(r) / (10 ** decimals)
            if amt > 0.0001:
                _add(sym, "Arbitrum", amt, _px(cg))
        except Exception as e:
            print("  ! EVM %s Arb %s: %s" % (sym, contract[:8], e))

    # ERC-20 en Base
    for sym, contract, decimals, cg in TOKENS_BASE:
        try:
            r = _first_call(rpc_base_list, contract, data)
            amt = _hex_to_int(r) / (10 ** decimals)
            if amt > 0.0001:
                _add(sym, "Base", amt, _px(cg))
        except Exception as e:
            print("  ! EVM %s Base %s: %s" % (sym, contract[:8], e))

    return [v for v in results.values() if v["usd"] > 0.01]


def fetch_wallet_tokens(wallet: str, prices: dict, orca_data: dict | None = None) -> list[dict]:
    """
    Returns list of {sym, amount, price, usd} aggregated across:
      - Wallet native SOL balance
      - Wallet SPL token accounts
      - Orca LP entry amounts (approximate current holdings)
    Sorted by USD value descending.
    """
    from collections import defaultdict
    MINT_INFO = {
        "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v": ("USDC",    6, 1.0),
        "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB": ("USDT",    6, 1.0),
        "orcaEKTdK7LKz57vaAYr9QeNsVEPfiu6QeMU1kektZE":  ("ORCA",    6, "orca"),
        "mSoLzYCxHdYgdzU16g5QSh3i5K3z3KZK7ytfqcJm7So": ("mSOL",    9, "msol"),
        "7dHbWXmci3dT8UFYWYZweBLXgycu7Y3iL6trKn1Y7ARj": ("stSOL",   9, "lido-staked-sol"),
        "bSo13r4TkiE4KumL71LsHTPpL2euBYLFx6h9HP3piy1":  ("bSOL",    9, "blazestake-staked-sol"),
        "J1toso1uCk3RLmjorhTtrVwY9HJ7X8V9yYac6Y7kGCPn": ("jitoSOL", 9, "jito-staked-sol"),
        "27G8MtK7VtTcCHkpASjSDdkWWYfoqT6ggEuKidVJidD4": ("JLP",     6, "jupiter-perpetuals-liquidity-provider-token"),
        "cbbtcf3aa214zXHbiAZQwf4122FBYbraNdFqgw4iMij":  ("cbBTC",   8, "bitcoin"),
        "JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN":  ("JUP",     6, "jupiter-exchange-solana"),
        "So11111111111111111111111111111111111111112":   ("wSOL",    9, "solana"),
    }
    _TOKEN_COLORS = {
        "SOL": "#9945ff", "USDC": "#2775ca", "USDT": "#26a17b",
        "ORCA": "#00c2ff", "ETH": "#627eea", "BTC": "#f7931a",
        "mSOL": "#c084fc", "stSOL": "#a855f7", "bSOL": "#7c3aed",
        "jitoSOL": "#8b5cf6", "wSOL": "#9945ff",
    }

    def _px(cg_or_float):
        if isinstance(cg_or_float, float): return cg_or_float
        # LST sin precio propio en este ciclo → activo base como respaldo
        return prices.get(cg_or_float) or prices.get(
            {"msol": "solana", "lido-staked-sol": "solana", "jito-staked-sol": "solana",
             "blazestake-staked-sol": "solana"}.get(cg_or_float, ""), 0.0)

    buckets = defaultdict(lambda: {"amount": 0.0, "price": 0.0, "usd": 0.0})

    # -- Native SOL wallet balance
    try:
        r = _solana_rpc("getBalance", [wallet])
        lamports = (r.get("value") if isinstance(r, dict) else r) or 0
        sol_amt   = lamports / 1e9
        sol_price = prices.get("solana", 0.0)
        if sol_amt > 0.001:
            buckets["SOL"]["amount"] += sol_amt
            buckets["SOL"]["price"]   = sol_price
            buckets["SOL"]["usd"]    += sol_amt * sol_price
    except Exception as e:
        print("  ! tokens getBalance: %s" % e)

    # -- SPL token accounts
    try:
        accounts = []
        # Programa de tokens clásico + Token-2022 (algunos tokens nuevos viven ahí)
        for _prog in ("TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
                      "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"):
            r = _solana_rpc("getTokenAccountsByOwner", [
                wallet, {"programId": _prog}, {"encoding": "jsonParsed"}])
            accounts += (r.get("value") or []) if isinstance(r, dict) else []
        for acct in accounts:
            info = (acct.get("account", {})
                        .get("data", {})
                        .get("parsed", {})
                        .get("info", {}))
            mint   = info.get("mint", "")
            ui_amt = float((info.get("tokenAmount") or {}).get("uiAmount") or 0)
            if ui_amt <= 0 or mint not in MINT_INFO:
                continue
            sym, _, cg = MINT_INFO[mint]
            px = _px(cg)
            buckets[sym]["amount"] += ui_amt
            buckets[sym]["price"]   = px
            buckets[sym]["usd"]    += ui_amt * px
    except Exception as e:
        print("  ! tokens getTokenAccounts: %s" % e)

    # -- Orca LP entry amounts (approximate; labeled separately)
    if orca_data:
        for pos in orca_data.get("positions", {}).values():
            entry = pos.get("entry", {})
            for side in ("a", "b"):
                sym = entry.get("sym_" + side, "")
                amt = float(entry.get("amount_" + side) or 0)
                px  = float(entry.get("price_" + side + "_usd") or 0)
                if not sym or amt <= 0: continue
                buckets[sym]["amount"] += amt
                buckets[sym]["price"]   = px or buckets[sym].get("price", 0)
                buckets[sym]["usd"]    += amt * px

    result = []
    for sym, b in sorted(buckets.items(), key=lambda x: -x[1]["usd"]):
        if b["usd"] > 0.01:
            result.append({
                "sym":   sym,
                "amount": b["amount"],
                "price": b["price"],
                "usd":   b["usd"],
                "color": _TOKEN_COLORS.get(sym, "#546e7a"),
            })
    return result


def fetch_prices() -> dict[str, float]:
    """Precios USD via CoinGecko; fallback Binance para SOL/ETH/BTC.
    Los ids se derivan de SYM_TO_CG: añadir un token al mapa basta para
    que su precio se obtenga en cada ciclo."""
    ids = ",".join(sorted(set(SYM_TO_CG.values())))
    url = ("https://api.coingecko.com/api/v3/simple/price"
           "?ids=%s&vs_currencies=usd" % ids)
    data = http_get(url)
    if data:
        return {k: v.get("usd", 0) for k, v in data.items()}
    # Fallback Binance
    prices = {}
    for sym, bsym in [("solana","SOLUSDT"),("ethereum","ETHUSDT"),("bitcoin","BTCUSDT")]:
        d = http_get("https://api.binance.com/api/v3/ticker/price?symbol=%s" % bsym)
        if d and "price" in d:
            prices[sym] = float(d["price"])
    return prices

# -----------------------------------------------------------------------------
# ORCA (lee orca_state.json generado por orca_monitor.py)
# -----------------------------------------------------------------------------

# --- Solana RPC helpers (used by pm_utils and pm_fetch) ---
def _solana_rpc(method: str, params: list, _retries: int = 3) -> dict | None:
    """Call Solana JSON-RPC with exponential backoff on 429."""
    payload = json.dumps({
        "jsonrpc": "2.0", "id": 1,
        "method": method, "params": params
    }).encode()
    req = urllib.request.Request(
        RPC_SOL, data=payload, headers={"Content-Type": "application/json"})
    for attempt in range(_retries):
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                resp = json.loads(r.read().decode())
                if "error" in resp:
                    print("  ! Solana RPC error: %s" % resp["error"])
                    return None
                return resp.get("result")
        except urllib.error.HTTPError as e:
            if e.code == 429:
                wait = 3 * (2 ** attempt)   # 3s, 6s, 12s
                if attempt < _retries - 1:
                    time.sleep(wait)
                    continue
                print("  ! Solana RPC (%s): rate-limit persistente" % method)
                return None
            print("  ! Solana RPC (%s): %s" % (method, e))
            return None
        except Exception as e:
            print("  ! Solana RPC (%s): %s" % (method, e))
            return None
    return None


def _b58decode(s: str) -> bytes:
    """Base58 decode — returns bytes."""
    ALPHA = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
    n = 0
    for c in s:
        n = n * 58 + ALPHA.index(c)
    result = []
    while n:
        result.append(n & 0xFF)
        n >>= 8
    # Leading zeros
    for c in s:
        if c == "1": result.append(0)
        else: break
    return bytes(reversed(result))


# --- Token colour/alias helpers ---
TOKEN_COLORS = {
    "SOL":     "#9945FF", "wSOL":    "#9945FF",
    "mSOL":    "#7b5ea7", "jitoSOL": "#5e8c6a", "bSOL":    "#4a90d9",
    "USDC":    "#2775ca", "USDT":    "#26a17b",
    "cbBTC":   "#f7931a", "BTC":     "#f7931a", "WBTC":    "#f7931a",
    "ETH":     "#627eea", "WETH":    "#627eea",
    "JLP":     "#f59e0b", "JUP":     "#84cc16",
    "ORCA":    "#00c2ff",
    "AAVE-Arb": "#b6509e", "AAVE-Base": "#8247e5",
}
_TC_FALLBACKS = ["#e91e63", "#00bcd4", "#ff9800", "#8bc34a", "#9c27b0", "#607d8b",
                 "#ff5722", "#ffd54f", "#4dd0e1", "#f06292", "#a1887f", "#7e57c2"]

# Distancia mínima entre dos colores del mismo donut; por debajo se confunden.
_COLOR_MIN_DIST = 100


def _hex_rgb(c: str) -> tuple:
    c = c.lstrip("#")
    return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)


def _color_dist(c1: str, c2: str) -> float:
    """Distancia perceptual aproximada entre dos hex (fórmula 'redmean')."""
    r1, g1, b1 = _hex_rgb(c1)
    r2, g2, b2 = _hex_rgb(c2)
    rm = (r1 + r2) / 2
    dr, dg, db = r1 - r2, g1 - g2, b1 - b2
    return ((2 + rm / 256) * dr * dr + 4 * dg * dg
            + (2 + (255 - rm) / 256) * db * db) ** 0.5


def _tok_color(sym: str, used) -> str:
    """Color del token garantizando contraste dentro del mismo donut:
    descarta el color de marca si se parece demasiado a uno ya usado y,
    en ese caso, elige el fallback más alejado de todos los usados."""
    base = TOKEN_COLORS.get(sym)
    if base and all(_color_dist(base, u) >= _COLOR_MIN_DIST for u in used):
        return base
    best, best_d = "#888888", -1.0
    for c in _TC_FALLBACKS:
        if c in used:
            continue
        d = min((_color_dist(c, u) for u in used), default=_COLOR_MIN_DIST * 2)
        if d > best_d:
            best, best_d = c, d
    return best


# Normalize SOL variants to a single canonical symbol
_SOL_ALIASES = {"SOL": "wSOL", "stSOL": "wSOL"}   # map native SOL -> wSOL

def _canon_sym(sym: str) -> str:
    """Unify SOL / wSOL -> wSOL for display purposes."""
    return _SOL_ALIASES.get(sym, sym)


def aggregate_lending_tokens(kamino_data: list[dict], jup_lend: list[dict]) -> dict[str, dict]:
    totals = {}
    for pos in list(kamino_data or []) + list(jup_lend or []):
        for t in pos.get("dep_tokens", []):
            s = _canon_sym(t["sym"])
            e = totals.setdefault(s, {"dep_usd": 0, "bor_usd": 0, "dep_amt": 0, "bor_amt": 0})
            e["dep_usd"] += t.get("usd", 0)
            e["dep_amt"] += t.get("amount", 0)
        for t in pos.get("bor_tokens", []):
            s = _canon_sym(t["sym"])
            e = totals.setdefault(s, {"dep_usd": 0, "bor_usd": 0, "dep_amt": 0, "bor_amt": 0})
            e["bor_usd"] += t.get("usd", 0)
            e["bor_amt"] += t.get("amount", 0)
    used_colors = []
    result = []
    for sym, v in sorted(totals.items(), key=lambda x: -x[1]["dep_usd"]):
        net = v["dep_usd"] - v["bor_usd"]
        c = _tok_color(sym, used_colors)
        used_colors.append(c)
        result.append({
            "sym":     sym,
            "dep_usd": v["dep_usd"],
            "bor_usd": v["bor_usd"],
            "net_usd": net,
            "dep_amt": v["dep_amt"],
            "bor_amt": v["bor_amt"],
            "color":   c,
        })
    return result
