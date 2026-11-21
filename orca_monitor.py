#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Orca monitor v2 - vigilancia de posiciones de liquidez en Orca (Solana).
"""
import json, hashlib, urllib.request, urllib.error, base64, struct, time, sys, os, glob, datetime

# Consolas Windows cp1252 no pueden codificar algunos caracteres de los logs;
# un print nunca debe tumbar el monitor.
for _stream in (sys.stdout, sys.stderr):
    if _stream is not None and hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(errors="replace")
        except Exception:
            pass

# ===================== CONFIGURACION =====================
WALLET = "G5LANQW2P1L4ezmTP3Z9juqG3PAsZxQtfohv3m4C4QS6"
ALERT_THRESHOLD_PCT = 0.0
# Importar credenciales de pm_config (carga .env automáticamente); fallback al público
try:
    import sys as _sys, os as _os
    _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
    from pm_config import (RPC_SOL as RPC, TELEGRAM_TOKEN, TELEGRAM_CHAT_ID,
                           API_TELEGRAM_SEND, API_ORCA_WHIRLPOOL_LIST,
                           CG_HIST_IDS as _SYM_CG_HIST,
                           ORCA_WHIRLPOOL_CACHE, ORCA_WHIRLPOOL_CACHE_TTL,
                           ALERTS_PAUSED, ALERT_ORCA)
except Exception:
    RPC = "https://api.mainnet-beta.solana.com"
    TELEGRAM_TOKEN    = ""
    TELEGRAM_CHAT_ID  = ""
    ALERTS_PAUSED     = False
    ALERT_ORCA        = False
    API_TELEGRAM_SEND       = "https://api.telegram.org/bot%s/sendMessage"
    API_ORCA_WHIRLPOOL_LIST = "https://api.orca.so/v1/whirlpool/list"
    _SYM_CG_HIST = {   # fallback mínimo si pm_config no está disponible
        "SOL": "solana", "wSOL": "solana", "mSOL": "msol", "ORCA": "orca",
        "BTC": "bitcoin", "cbBTC": "bitcoin", "WBTC": "bitcoin",
        "ETH": "ethereum", "WETH": "ethereum",
    }
    ORCA_WHIRLPOOL_CACHE     = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                            "orca_whirlpools_cache.json")
    ORCA_WHIRLPOOL_CACHE_TTL = 3600
# =========================================================

WHIRLPOOL_PROGRAM = "whirLbMiicVdio4qvUfM5KAg6Ct8VwpYzGff3uctyCc"
TOKEN_PROGRAMS = ["TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
                  "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"]
USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
SOL_MINT = "So11111111111111111111111111111111111111112"

def find_state_dir():
    for c in sorted(glob.glob('/sessions/*/mnt/Pools')):
        if os.path.isdir(c) and os.access(c, os.W_OK):
            return c
    env = os.environ.get("ORCA_STATE_DIR")
    if env and os.path.isdir(env):
        return env
    try:
        d = os.path.dirname(os.path.abspath(__file__))
        if os.access(d, os.W_OK):
            return d
    except Exception:
        pass
    return "/tmp"

STATE_DIR = find_state_dir()
STATE_FILE = os.path.join(STATE_DIR, "orca_state.json")
DASH_FILE = os.path.join(STATE_DIR, "orca_dashboard.html")

B58 = '123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz'
B58IDX = {c: i for i, c in enumerate(B58)}
def b58decode(s):
    n = 0
    for c in s:
        n = n * 58 + B58IDX[c]
    full = n.to_bytes((n.bit_length() + 7) // 8, 'big') if n else b''
    return b'\x00' * (len(s) - len(s.lstrip('1'))) + full
def b58encode(b):
    n = int.from_bytes(b, 'big')
    s = ''
    while n > 0:
        n, r = divmod(n, 58)
        s = B58[r] + s
    return '1' * (len(b) - len(b.lstrip(b'\x00'))) + s

_P = 2**255 - 19
_D = (-121665 * pow(121666, _P - 2, _P)) % _P
def _on_curve(b):
    y = int.from_bytes(b, 'little') & ((1 << 255) - 1)
    if y >= _P: return False
    y2 = (y * y) % _P
    x2 = ((y2 - 1) * pow((_D * y2 + 1) % _P, _P - 2, _P)) % _P
    x = pow(x2, (_P + 3) // 8, _P)
    if (x * x - x2) % _P != 0:
        x = (x * pow(2, (_P - 1) // 4, _P)) % _P
    return (x * x - x2) % _P == 0
def find_pda(seeds, program_id):
    pid = b58decode(program_id)
    for bump in range(255, -1, -1):
        h = hashlib.sha256()
        for s in seeds: h.update(s)
        h.update(bytes([bump])); h.update(pid); h.update(b'ProgramDerivedAddress')
        dig = h.digest()
        if not _on_curve(dig): return b58encode(dig)
    raise RuntimeError("no PDA")

def rpc(method, params, tries=7):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(RPC, data=body, headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=45) as r:
                d = json.load(r)
            if "error" in d: raise RuntimeError("RPC error: %s" % d["error"])
            return d
        except urllib.error.HTTPError as e:
            last = e
            if e.code in (429, 500, 502, 503) and i < tries - 1: time.sleep(3*(i+1)); continue
            raise
        except (urllib.error.URLError, TimeoutError) as e:
            last = e
            if i < tries - 1: time.sleep(3*(i+1)); continue
            raise
    raise last

def get_multiple(pubkeys):
    out = []
    for i in range(0, len(pubkeys), 100):
        res = rpc("getMultipleAccounts", [pubkeys[i:i+100], {"encoding": "base64"}])
        out.extend(res["result"]["value"])
    return out

def get_signatures(addr, until=None, limit=1000):
    p = {"limit": limit}
    if until: p["until"] = until
    return rpc("getSignaturesForAddress", [addr, p]).get("result", [])

def get_tx(sig):
    return rpc("getTransaction", [sig, {"encoding": "jsonParsed",
               "maxSupportedTransactionVersion": 0}]).get("result")

def http_get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "orca-monitor"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)

def fetch_whirlpool_list():
    """Lista de whirlpools de Orca con caché en disco (TTL 1h).
    La descarga pesa varios MB y la lista no cambia rápido — sin caché se
    bajaba completa en cada ciclo de 10 min."""
    try:
        if (os.path.exists(ORCA_WHIRLPOOL_CACHE)
                and time.time() - os.path.getmtime(ORCA_WHIRLPOOL_CACHE) < ORCA_WHIRLPOOL_CACHE_TTL):
            with open(ORCA_WHIRLPOOL_CACHE, encoding="utf-8") as f:
                return json.load(f)
    except Exception:
        pass
    data = http_get(API_ORCA_WHIRLPOOL_LIST)
    try:
        with open(ORCA_WHIRLPOOL_CACHE, "w", encoding="utf-8") as f:
            json.dump(data, f)
    except Exception:
        pass
    return data

def decode_position(d):
    return dict(whirlpool=b58encode(d[8:40]), position_mint=b58encode(d[40:72]),
                liquidity=int.from_bytes(d[72:88], 'little'),
                tick_lower=struct.unpack('<i', d[88:92])[0],
                tick_upper=struct.unpack('<i', d[92:96])[0],
                fee_owed_a=int.from_bytes(d[112:120], 'little'),
                fee_owed_b=int.from_bytes(d[136:144], 'little'))
def decode_whirlpool(d):
    return dict(sqrt_price=int.from_bytes(d[65:81], 'little'),
                tick_current=struct.unpack('<i', d[81:85])[0],
                tick_spacing=struct.unpack('<H', d[41:43])[0],
                fee_growth_global_a=int.from_bytes(d[165:181], 'little'),
                fee_growth_global_b=int.from_bytes(d[245:261], 'little'),
                token_mint_a=b58encode(d[101:133]),
                token_mint_b=b58encode(d[181:213]))
def decode_mint_decimals(d): return d[44]

# ─── Pending fees (fee_growth_inside formula) ─────────────────────────────────

def _tick_array_start(tick_index, tick_spacing):
    """Start tick of the TickArray that contains tick_index."""
    if tick_spacing <= 0: return 0
    tpa = tick_spacing * 88
    return (tick_index // tpa) * tpa

def _tick_array_pda(whirlpool_addr, start_tick):
    return find_pda(
        [b"tick_array", b58decode(whirlpool_addr), str(start_tick).encode()],
        WHIRLPOOL_PROGRAM)

def _tick_fee_growth(ta_data, tick_index, tick_spacing):
    """(feeGrowthOutsideA, feeGrowthOutsideB) for a tick inside a TickArray account."""
    if not ta_data or len(ta_data) < 12 or tick_spacing <= 0:
        return None, None
    start_tick = struct.unpack('<i', ta_data[8:12])[0]
    offset = (tick_index - start_tick) // tick_spacing
    if not (0 <= offset < 88): return None, None
    base = 12 + offset * 113   # 8 disc + 4 startTick; each Tick = 113 bytes
    if base + 65 > len(ta_data): return None, None
    # Tick layout: initialized(1) + liquidityNet(16) + liquidityGross(16)
    #            + feeGrowthOutsideA(16) + feeGrowthOutsideB(16) + rewards(48)
    fga = int.from_bytes(ta_data[base + 33 : base + 49], 'little')
    fgb = int.from_bytes(ta_data[base + 49 : base + 65], 'little')
    return fga, fgb

def _pending_fees(pos_raw, tick_current, tick_spacing, fg_a, fg_b,
                  ta_lo_data, ta_hi_data):
    """Total unclaimed fees = fee_owed + fees accrued since last checkpoint.
    Implements the Whirlpool fee_growth_inside formula."""
    Q64 = 2**64
    liq = int.from_bytes(pos_raw[72:88], 'little')
    if liq == 0: return 0, 0
    tl = struct.unpack('<i', pos_raw[88:92])[0]
    tu = struct.unpack('<i', pos_raw[92:96])[0]
    gc_a  = int.from_bytes(pos_raw[96:112],  'little')   # feeGrowthCheckpointA
    ow_a  = int.from_bytes(pos_raw[112:120], 'little')   # feeOwedA
    gc_b  = int.from_bytes(pos_raw[120:136], 'little')   # feeGrowthCheckpointB
    ow_b  = int.from_bytes(pos_raw[136:144], 'little')   # feeOwedB

    fgo_lo_a, fgo_lo_b = _tick_fee_growth(ta_lo_data, tl, tick_spacing)
    fgo_hi_a, fgo_hi_b = _tick_fee_growth(ta_hi_data, tu, tick_spacing)
    if any(x is None for x in [fgo_lo_a, fgo_lo_b, fgo_hi_a, fgo_hi_b]):
        return ow_a, ow_b   # fallback: only stored fee_owed

    # fee_growth_below lower tick
    if tick_current >= tl:
        fb_a, fb_b = fgo_lo_a, fgo_lo_b
    else:
        fb_a = (fg_a - fgo_lo_a) % Q64;  fb_b = (fg_b - fgo_lo_b) % Q64

    # fee_growth_above upper tick
    if tick_current < tu:
        fa_a, fa_b = fgo_hi_a, fgo_hi_b
    else:
        fa_a = (fg_a - fgo_hi_a) % Q64;  fa_b = (fg_b - fgo_hi_b) % Q64

    fgi_a = (fg_a - fb_a - fa_a) % Q64
    fgi_b = (fg_b - fb_b - fa_b) % Q64

    delta_a = (fgi_a - gc_a) % Q64
    delta_b = (fgi_b - gc_b) % Q64
    return ow_a + liq * delta_a // Q64, ow_b + liq * delta_b // Q64
def tick_to_price(tick, da, db): return (1.0001 ** tick) * (10 ** (da - db))

def _disc(name):
    return hashlib.sha256(("global:" + name).encode()).digest()[:8]
COLLECT_DISCS = {_disc("collect_fees"), _disc("collect_fees_v2")}
WITHDRAW_DISCS = {_disc("decrease_liquidity"), _disc("decrease_liquidity_v2"),
                  _disc("close_position"), _disc("close_position_with_token_extensions")}

# ─── Precios históricos CoinGecko para valorar harvests ───────────────────────
# _SYM_CG_HIST = CG_HIST_IDS de pm_config (importado arriba, con fallback local)
_CG_HIST_CACHE = {}

def _cg_hist_price(cg_id, unix_ts):
    """Precio USD histórico de CoinGecko para el día del unix_ts."""
    dt = time.gmtime(unix_ts)
    cg_date = "%02d-%02d-%04d" % (dt.tm_mday, dt.tm_mon, dt.tm_year)
    key = (cg_id, cg_date)
    if key in _CG_HIST_CACHE:
        return _CG_HIST_CACHE[key]
    url = ("https://api.coingecko.com/api/v3/coins/%s/history"
           "?date=%s&localization=false" % (cg_id, cg_date))
    price = None
    try:
        data = http_get(url)
        if data and "market_data" in data:
            price = (data["market_data"].get("current_price") or {}).get("usd")
        time.sleep(0.5)
    except Exception as e:
        print("  ! CG hist %s %s: %s" % (cg_id, cg_date, e))
    _CG_HIST_CACHE[key] = price
    return price

def _harvest_usd(hv, sym_a, sym_b, ua_now, ub_now):
    """Valor USD de un harvest usando precios históricos del día de la tx."""
    ts = hv.get("time")
    def _px(sym, fallback):
        if sym in ("USDC", "USDT", "USDC.e"): return 1.0
        cg = _SYM_CG_HIST.get(sym)
        if not cg: return fallback or 0.0
        if ts:
            px = _cg_hist_price(cg, ts)
            if px is not None: return px
        return fallback or 0.0
    pa = _px(sym_a, ua_now)
    pb = _px(sym_b, ub_now)
    return round(hv["amount_a"] * pa + hv["amount_b"] * pb, 2)

def whirlpool_ix_discs(tx):
    out = []
    ixs = list(tx.get("transaction", {}).get("message", {}).get("instructions", []))
    for inner in (tx.get("meta", {}).get("innerInstructions") or []):
        ixs.extend(inner.get("instructions", []))
    for ix in ixs:
        if ix.get("programId") == WHIRLPOOL_PROGRAM and ix.get("data"):
            try:
                raw = b58decode(ix["data"])
                if len(raw) >= 8: out.append(raw[:8])
            except Exception: pass
    return out

def owner_token_delta(tx, owner, mints):
    meta = tx.get("meta", {})
    pre, post = {}, {}
    for b in (meta.get("preTokenBalances") or []):
        if b.get("owner") == owner and b.get("mint") in mints:
            ui = b["uiTokenAmount"]
            pre[b["accountIndex"]] = (b["mint"], int(ui["amount"]), ui["decimals"])
    for b in (meta.get("postTokenBalances") or []):
        if b.get("owner") == owner and b.get("mint") in mints:
            ui = b["uiTokenAmount"]
            post[b["accountIndex"]] = (b["mint"], int(ui["amount"]), ui["decimals"])
    delta = {m: 0.0 for m in mints}
    for i in set(pre) | set(post):
        ref = post.get(i) or pre.get(i)
        m, dec = ref[0], ref[2]
        pa = pre.get(i, (m, 0, dec))[1]; qa = post.get(i, (m, 0, dec))[1]
        delta[m] += (qa - pa) / (10 ** dec)
    return delta

def owner_native_sol_delta(tx, owner):
    keys = tx.get("transaction", {}).get("message", {}).get("accountKeys", [])
    meta = tx.get("meta", {})
    pre = meta.get("preBalances", []); post = meta.get("postBalances", []); fee = meta.get("fee", 0)
    for i, k in enumerate(keys):
        kp = k.get("pubkey") if isinstance(k, dict) else k
        if kp == owner and i < len(pre) and i < len(post):
            d = post[i] - pre[i]
            if i == 0: d += fee
            return d / 1e9
    return 0.0

def scan_harvests(pos_pda, owner, mint_a, mint_b, last_sig, is_new, limit=1000):
    # Siempre escaneamos hasta last_sig (None = sin limite = ultimas N txs).
    # limit=200 en primer scan para evitar timeout; 1000 en scans sucesivos.
    sigs = get_signatures(pos_pda, until=last_sig, limit=limit)
    newest = sigs[0]["signature"] if sigs else last_sig
    harvests = []
    for s in reversed(sigs):
        if s.get("err"): continue
        try: tx = get_tx(s["signature"])
        except Exception: continue
        if not tx: continue
        discs = whirlpool_ix_discs(tx)
        is_collect = any(d in COLLECT_DISCS for d in discs)
        is_withdraw = any(d in WITHDRAW_DISCS for d in discs)
        if is_collect and not is_withdraw:
            delta = owner_token_delta(tx, owner, {mint_a, mint_b})
            if SOL_MINT in (mint_a, mint_b):
                nat = owner_native_sol_delta(tx, owner)
                if nat > delta.get(SOL_MINT, 0.0): delta[SOL_MINT] = nat
            harvests.append({"sig": s["signature"], "time": s.get("blockTime"),
                             "amount_a": round(max(delta.get(mint_a, 0.0), 0.0), 9),
                             "amount_b": round(max(delta.get(mint_b, 0.0), 0.0), 9)})
    return harvests, newest

def load_state():
    try:
        with open(STATE_FILE) as f: return json.load(f)
    except Exception: return {}

def save_state(st):
    """Escritura atómica: serializa → .tmp → verifica JSON → backup → reemplaza."""
    tmp = STATE_FILE + ".tmp"
    bak = STATE_FILE + ".bak"
    try:
        data = json.dumps(st, indent=2, ensure_ascii=False)
        json.loads(data)                          # verificar antes de tocar el fichero
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(data)
        if os.path.exists(STATE_FILE):
            try: os.replace(STATE_FILE, bak)
            except Exception: pass
        os.replace(tmp, STATE_FILE)
        return True
    except Exception as e:
        print("Aviso: no se pudo guardar el estado (%s)" % e)
        try: os.remove(tmp)
        except Exception: pass
        return False

def send_telegram(text):
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID: return
    try:
        url = API_TELEGRAM_SEND % TELEGRAM_TOKEN
        body = json.dumps({"chat_id": TELEGRAM_CHAT_ID, "text": text, "parse_mode": "HTML"}).encode()
        req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as r: r.read()
    except Exception as e:
        print("Aviso: no se pudo enviar alerta Telegram (%s)" % e)

def fmt_usd(x):
    if x is None: return "n/d"
    if abs(x) < 0.005: x = 0.0
    return "${:,.2f}".format(x)
def fmt_amt(x):
    if x is None: return "n/d"
    if abs(x) >= 1000: return "{:,.2f}".format(x)
    if abs(x) >= 1: return "{:,.4f}".format(x)
    return "{:,.6f}".format(x)
def fmt_pct(x):
    if x is None: return "n/d"
    if abs(x) < 0.005: x = 0.0
    return "{:+.2f}%".format(x)

CSS = """
* { box-sizing:border-box; margin:0; padding:0; }
body { background:#0e1014; color:#e7e9ee; font-family:-apple-system,Segoe UI,Roboto,sans-serif; padding:32px 20px; }
.wrap { max-width:980px; margin:0 auto; }
h1 { font-size:22px; font-weight:650; }
.sub { color:#7d828e; font-size:13px; margin-top:4px; }
.summary { display:flex; gap:14px; margin:22px 0 8px; flex-wrap:wrap; }
.kpi { background:#171a21; border:1px solid #242833; border-radius:12px; padding:14px 18px; flex:1; min-width:150px; }
.kpi .lbl { color:#7d828e; font-size:12px; text-transform:uppercase; letter-spacing:.4px; }
.kpi .val { font-size:21px; font-weight:650; margin-top:6px; }
.card { background:#171a21; border:1px solid #242833; border-radius:14px; padding:22px; margin-top:18px; }
.chead { display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:10px; }
.pair { font-size:18px; font-weight:650; }
.badge { font-size:12px; font-weight:600; padding:5px 11px; border-radius:20px; }
.b-in { background:#16341f; color:#52d97f; border:1px solid #1f5631; }
.b-out { background:#3a1a1a; color:#ff6b6b; border:1px solid #5e2626; }
.bar { position:relative; height:34px; background:#11141a; border:1px solid #242833; border-radius:8px; margin:18px 0 6px; }
.bar .rng { position:absolute; top:0; bottom:0; background:#1d2a3f; border-left:2px solid #3d6fb4; border-right:2px solid #3d6fb4; }
.bar .mk { position:absolute; top:-5px; bottom:-5px; width:3px; background:#f4c542; border-radius:2px; }
.bar .mko { background:#ff6b6b; }
.barlbl { display:flex; justify-content:space-between; color:#7d828e; font-size:11px; }
.grid { display:grid; grid-template-columns:1fr 1fr; gap:14px; margin-top:18px; }
.box { background:#11141a; border:1px solid #242833; border-radius:10px; padding:14px 16px; }
.box h3 { font-size:11px; color:#7d828e; text-transform:uppercase; letter-spacing:.5px; margin-bottom:9px; }
.row { display:flex; justify-content:space-between; font-size:13px; padding:3px 0; }
.row .k { color:#9aa0ac; } .row .v { font-weight:550; }
.pos { color:#52d97f; } .neg { color:#ff6b6b; } .mut { color:#7d828e; }
.metrics { display:grid; grid-template-columns:repeat(3,1fr); gap:14px; margin-top:14px; }
.metric { background:#11141a; border:1px solid #242833; border-radius:10px; padding:13px 15px; }
.metric .lbl { font-size:11px; color:#7d828e; text-transform:uppercase; letter-spacing:.4px; }
.metric .num { font-size:18px; font-weight:650; margin-top:5px; }
.metric .note { font-size:11px; color:#7d828e; margin-top:3px; }
.foot { color:#5c616c; font-size:11px; margin-top:26px; line-height:1.6; }
.hvtbl { width:100%; font-size:12px; margin-top:8px; border-collapse:collapse; }
.hvtbl td,.hvtbl th { text-align:left; padding:4px 6px; border-bottom:1px solid #242833; }
.hvtbl th { color:#7d828e; font-weight:550; }
.tip { position:relative; display:inline-flex; align-items:center; cursor:help; margin-left:5px; color:#4a5060; font-size:11px; vertical-align:middle; }
.tip:hover .tipbox { display:block; }
.tipbox { display:none; position:absolute; bottom:130%; left:50%; transform:translateX(-50%);
          background:#1a1e2a; border:1px solid #2e3448; border-radius:8px;
          padding:10px 13px; font-size:11px; color:#b0b8c8; width:270px; z-index:200;
          white-space:normal; box-shadow:0 6px 20px rgba(0,0,0,.5); line-height:1.6; }
.tipbox .f { font-family:monospace; color:#7ec8e3; display:block; margin:3px 0 4px; }
.tipbox .tn { color:#8a909e; font-style:italic; }
.tipbox::after { content:''; position:absolute; top:100%; left:50%; transform:translateX(-50%);
                 border:5px solid transparent; border-top-color:#2e3448; }
"""

def cls(x):
    if x is None: return "mut"
    return "pos" if x >= 0 else "neg"

def tip(formula, note=""):
    tn = ("<br><span class='tn'>" + note + "</span>") if note else ""
    return "<span class='tip'>i<span class='tipbox'><span class='f'>" + formula + "</span>" + tn + "</span></span>"

def render_dashboard(results, ts, state):
    h = []
    h.append("<!doctype html><html lang='es'><head><meta charset='utf-8'>")
    h.append("<meta name='viewport' content='width=device-width,initial-scale=1'>")
    h.append("<title>Posiciones Orca</title><style>" + CSS + "</style></head><body><div class='wrap'>")
    h.append("<h1>Posiciones de liquidez &middot; Orca</h1>")
    h.append("<div class='sub'>Wallet " + WALLET[:4] + "&hellip;" + WALLET[-4:] + " &nbsp;&bull;&nbsp; actualizado " + ts + "</div>")
    tot_val = sum((r["cur_value"] or 0) for r in results)
    tot_il  = sum((r["il_usd"]    or 0) for r in results)
    tot_fees= sum((r["fees_usd"]  or 0) for r in results)
    tot_net = sum((r["net_usd"]   or 0) for r in results)
    h.append("<div class='summary'>")
    h.append("<div class='kpi'><div class='lbl'>Valor actual" + tip("Suma cant_A x P_A + cant_B x P_B", "Suma de todas las posiciones activas. Cantidades calculadas on-chain desde la liquidez concentrada (formula Uniswap v3). Precios USD del pool X/USDC de mayor TVL en Orca.") + "</div><div class='val'>" + fmt_usd(tot_val) + "</div></div>")
    h.append("<div class='kpi'><div class='lbl'>Impermanent loss" + tip("valor_actual - valor_HODL", "valor_HODL = cant_entrada_A x P_A_hoy + cant_entrada_B x P_B_hoy. Cuanto menos vale la posicion versus haber guardado los tokens sin hacer nada.") + "</div><div class='val " + cls(tot_il) + "'>" + fmt_usd(tot_il) + "</div></div>")
    h.append("<div class='kpi'><div class='lbl'>Comisiones cobradas" + tip("Suma collect_fees on-chain", "Suma de todos los harvests detectados en la blockchain, valorados al precio del momento de cada transaccion (+/-15 min). No incluye fees pendientes aun sin cobrar.") + "</div><div class='val'>" + fmt_usd(tot_fees) + "</div></div>")
    h.append("<div class='kpi'><div class='lbl'>Resultado neto" + tip("(valor_actual + comisiones) - valor_entrada", "Ganancia o perdida total real desde la apertura. Incluye tanto la variacion de precio de los tokens como las comisiones cobradas.") + "</div><div class='val " + cls(tot_net) + "'>" + fmt_usd(tot_net) + "</div></div>")
    h.append("</div>")
    if not results:
        h.append("<div class='card'><div class='mut'>No hay posiciones de Orca abiertas en esta wallet.</div></div>")
    for r in results:
        inr = r["in_range"]
        badge = "<span class='badge b-in'>En rango</span>" if inr else "<span class='badge b-out'>Fuera de rango</span>"
        h.append("<div class='card'>")
        h.append("<div class='chead'><div class='pair'>" + r["pair"] + "</div>" + badge + "</div>")
        lo, hi, cur = r["price_lower"], r["price_upper"], r["price_current"]
        span = (hi - lo) if hi > lo else 1.0
        pos = (cur - lo) / span * 100.0
        posc = min(max(pos, 0.0), 100.0)
        mkcls = "mk" if inr else "mk mko"
        h.append("<div class='bar'><div class='rng' style='left:8%;right:8%;'></div>")
        inner = 8.0 + posc * 0.84
        h.append("<div class='" + mkcls + "' style='left:" + ("%.2f" % inner) + "%;'></div></div>")
        h.append("<div class='barlbl'>"
                 "<span>" + fmt_amt(lo) + tip("1.0001^tick_lower x 10^(dec_A-dec_B)", "Limite inferior del rango. Precio en unidades tokenB/tokenA derivado del tick minimo de la posicion on-chain.") + "</span>"
                 "<span class='mut'>actual " + fmt_amt(cur) + " " + r["sym_b"] + "/" + r["sym_a"] + tip("1.0001^tick_current x 10^(dec_A-dec_B)", "Precio de mercado actual leido del tick_current del whirlpool on-chain. La barra amarilla muestra su posicion dentro del rango.") + "</span>"
                 "<span>" + fmt_amt(hi) + tip("1.0001^tick_upper x 10^(dec_A-dec_B)", "Limite superior del rango. Precio en unidades tokenB/tokenA derivado del tick maximo de la posicion on-chain.") + "</span></div>")
        e = r["entry"]
        h.append("<div class='grid'>")
        h.append("<div class='box'><h3>Entrada &mdash; " + (e.get("ts","")[:10] if e else "n/d") + tip("Snapshot al primer arranque del monitor", "No es el deposito inicial exacto, sino el estado de la posicion la primera vez que el monitor la detecto.") + "</h3>")
        if e:
            h.append("<div class='row'><span class='k'>" + r["sym_a"] + tip("Cantidad de " + r["sym_a"] + " al snapshot de entrada", "Leida on-chain: L x (sqrt_P_sup - sqrt_P_cur) / (sqrt_P_cur x sqrt_P_sup) / 10^dec_A") + "</span><span class='v'>" + fmt_amt(e["amount_a"]) + "</span></div>")
            h.append("<div class='row'><span class='k'>" + r["sym_b"] + tip("Cantidad de " + r["sym_b"] + " al snapshot de entrada", "Leida on-chain: L x (sqrt_P_cur - sqrt_P_inf) / 10^dec_B") + "</span><span class='v'>" + fmt_amt(e["amount_b"]) + "</span></div>")
            h.append("<div class='row'><span class='k'>Valor" + tip("cant_A_entrada x P_A_USD + cant_B_entrada x P_B_USD", "Valor en USD de la posicion en el momento del snapshot. Sirve como referencia para calcular el resultado neto.") + "</span><span class='v'>" + fmt_usd(e.get("value_usd")) + "</span></div>")
        else:
            h.append("<div class='row mut'>sin datos de entrada</div>")
        h.append("</div>")
        h.append("<div class='box'><h3>Ahora" + tip("Cantidades calculadas on-chain en tiempo real", "Derivadas de la liquidez concentrada del whirlpool y el tick actual. Cambian continuamente con el precio de mercado.") + "</h3>")
        h.append("<div class='row'><span class='k'>" + r["sym_a"] + tip("L x (sqrt_P_sup - sqrt_P_cur) / (sqrt_P_cur x sqrt_P_sup) / 10^dec_A", "Formula Uniswap v3 para liquidez concentrada. Si la posicion esta fuera de rango por encima, esta cantidad es 0.") + "</span><span class='v'>" + fmt_amt(r["amount_a"]) + "</span></div>")
        h.append("<div class='row'><span class='k'>" + r["sym_b"] + tip("L x (sqrt_P_cur - sqrt_P_inf) / 10^dec_B", "Formula Uniswap v3. Si la posicion esta fuera de rango por debajo, esta cantidad es 0.") + "</span><span class='v'>" + fmt_amt(r["amount_b"]) + "</span></div>")
        h.append("<div class='row'><span class='k'>Valor" + tip("cant_A x P_A_USD + cant_B x P_B_USD", "Valor de mercado actual de la posicion. Precios leidos del pool X/USDC de mayor TVL en Orca.") + "</span><span class='v'>" + fmt_usd(r["cur_value"]) + "</span></div>")
        h.append("</div></div>")
        h.append("<div class='metrics'>")
        h.append("<div class='metric'><div class='lbl'>Impermanent loss" + tip("valor_actual - (cant_A_entrada x P_A_hoy + cant_B_entrada x P_B_hoy)", "Cuanto menos vale la posicion frente a haber guardado los tokens. El % = IL_USD / valor_HODL x 100. Cuanto mas se mueve el precio, mayor IL.") + "</div><div class='num " + cls(r["il_usd"]) + "'>" + fmt_usd(r["il_usd"]) + "</div><div class='note'>" + fmt_pct(r["il_pct"]) + " vs. mantener</div></div>")
        h.append("<div class='metric'><div class='lbl'>Comisiones cobradas" + tip("Suma (cant_A_harvest x P_A_tx + cant_B_harvest x P_B_tx)", "Suma de todos los collect_fees detectados on-chain. Cada harvest se valora al precio del momento de la transaccion (+/-15 min). No incluye fees acumuladas pendientes de cobrar.") + "</div><div class='num'>" + fmt_usd(r["fees_usd"]) + "</div><div class='note'>" + str(len(r["harvests"])) + " harvest(s)</div></div>")
        h.append("<div class='metric'><div class='lbl'>Resultado neto" + tip("(valor_actual + comisiones_cobradas) - valor_entrada", "La foto completa: variacion de precio de los tokens mas todas las comisiones cobradas, frente al valor en el momento de entrada.") + "</div><div class='num " + cls(r["net_usd"]) + "'>" + fmt_usd(r["net_usd"]) + "</div><div class='note'>precio + comisiones vs. entrada</div></div>")
        h.append("</div>")
        if r["harvests"]:
            h.append("<table class='hvtbl'><tr><th>Fecha</th><th>" + r["sym_a"] + "</th><th>" + r["sym_b"] + "</th><th>USD</th></tr>")
            for hv in r["harvests"]:
                d = time.strftime("%Y-%m-%d %H:%M", time.gmtime(hv["time"])) if hv.get("time") else "?"
                h.append("<tr><td>" + d + "</td><td>" + fmt_amt(hv.get("amount_a")) + "</td><td>" + fmt_amt(hv.get("amount_b")) + "</td><td>" + fmt_usd(hv.get("value_usd")) + "</td></tr>")
            h.append("</table>")
        h.append("</div>")
    h.append("<div class='foot'>Impermanent loss = valor actual de la posicion menos el valor que tendrian hoy los tokens de la entrada si solo se hubieran mantenido (HODL). Resultado neto = variacion de precio + comisiones cobradas, frente al valor de entrada. Las comisiones pendientes sin cobrar no se incluyen todavia. Precios e importes leidos on-chain; el USD de cada harvest se valora al detectarlo (margen +/-15 min). Datos informativos, no es asesoramiento financiero.</div></div></body></html>")
    html = "".join(h)
    try:
        with open(DASH_FILE, "w", encoding="utf-8") as f: f.write(html)
    except Exception as e:
        print("Aviso: no se pudo escribir el dashboard (%s)" % e)
    return html

def _orca_load_market_data(wallet: str) -> tuple:
    """Carga posiciones NFT, whirlpools, decimales, símbolos y precios USD desde Solana RPC + Orca API.

    Returns (positions, wp, decimals, symbols, usd_price, orca_pools).
    """
    mints: list[str] = []
    for prog in TOKEN_PROGRAMS:
        res = rpc("getTokenAccountsByOwner", [wallet, {"programId": prog}, {"encoding": "jsonParsed"}])
        for a in res["result"]["value"]:
            info = a["account"]["data"]["parsed"]["info"]
            ta   = info["tokenAmount"]
            if ta["amount"] == "1" and ta["decimals"] == 0:
                mints.append(info["mint"])

    pda_to_mint: dict[str, str] = {}
    for m in mints:
        pda_to_mint[find_pda([b"position", b58decode(m)], WHIRLPOOL_PROGRAM)] = m

    pdas = list(pda_to_mint)
    positions: list[dict] = []
    for pda, acc in (zip(pdas, get_multiple(pdas)) if pdas else []):
        if acc and acc["owner"] == WHIRLPOOL_PROGRAM:
            raw = base64.b64decode(acc["data"][0])
            if len(raw) == 216:
                p = decode_position(raw)
                p["pda"] = pda
                p["nft_mint"] = pda_to_mint[pda]
                p["_raw"] = raw
                positions.append(p)

    wp_addrs = sorted({p["whirlpool"] for p in positions})
    wp: dict = {}
    for addr, acc in (zip(wp_addrs, get_multiple(wp_addrs)) if wp_addrs else []):
        if acc:
            wp[addr] = decode_whirlpool(base64.b64decode(acc["data"][0]))

    token_mints = sorted({m for w in wp.values() for m in (w["token_mint_a"], w["token_mint_b"])})
    decimals: dict[str, int] = {}
    for mint, acc in (zip(token_mints, get_multiple(token_mints)) if token_mints else []):
        if acc:
            decimals[mint] = decode_mint_decimals(base64.b64decode(acc["data"][0]))

    symbols: dict[str, str] = {}
    orca_pools: list[dict] = []
    try:
        orca_pools = fetch_whirlpool_list()["whirlpools"]
        for w in orca_pools:
            for t in (w["tokenA"], w["tokenB"]):
                symbols.setdefault(t["mint"], t["symbol"])
                decimals.setdefault(t["mint"], t["decimals"])
    except Exception as e:
        print("Aviso: lista de Orca no disponible (%s)" % e)

    usd_price: dict[str, float] = {USDC: 1.0}
    ref_pool: dict[str, dict] = {}
    for m in token_mints:
        if m == USDC:
            continue
        cands = [w for w in orca_pools
                 if {w["tokenA"]["mint"], w["tokenB"]["mint"]} == {m, USDC}]
        cands.sort(key=lambda w: w.get("tvl", 0), reverse=True)
        if cands:
            ref_pool[m] = cands[0]

    ref_addrs = [p["address"] for p in ref_pool.values()]
    if ref_addrs:
        ref_dec = dict(zip(ref_addrs, get_multiple(ref_addrs)))
        for m, pool in ref_pool.items():
            acc = ref_dec.get(pool["address"])
            if not acc:
                continue
            w  = decode_whirlpool(base64.b64decode(acc["data"][0]))
            da = decimals.get(pool["tokenA"]["mint"])
            db = decimals.get(pool["tokenB"]["mint"])
            if da is None or db is None:
                continue
            pba = tick_to_price(w["tick_current"], da, db)
            if pool["tokenA"]["mint"] == m:
                usd_price[m] = pba
            elif pba:
                usd_price[m] = 1.0 / pba

    return positions, wp, decimals, symbols, usd_price, orca_pools


def _orca_pending_fees_str(pend_a: int, pend_b: int, da: int, db: int,
                            ua: float | None, ub: float | None,
                            sym_a: str, sym_b: str) -> str:
    """Formatea la línea de fees pendientes para incluir en mensajes de alerta."""
    pend_a_ui  = (pend_a / (10 ** da)) if pend_a else 0.0
    pend_b_ui  = (pend_b / (10 ** db)) if pend_b else 0.0
    pend_total = pend_a_ui * (ua or 0.0) + pend_b_ui * (ub or 0.0)
    if pend_total > 0.001:
        parts = []
        if pend_a_ui > 0: parts.append("%s %s" % (fmt_amt(pend_a_ui), sym_a))
        if pend_b_ui > 0: parts.append("%s %s" % (fmt_amt(pend_b_ui), sym_b))
        return "\nFees pendientes: %s (%s)" % (fmt_usd(pend_total), " + ".join(parts))
    return "\nFees pendientes: %s" % fmt_usd(0)


def _orca_maybe_recommendation(st: dict, pair: str, side: str, p_cur: float,
                                p_lo: float, p_hi: float, entry: dict | None,
                                net_usd: float | None, fees_usd: float, cur_value) -> str:
    """Genera y retorna el bloque de recomendación si han pasado ≥ 24h. Retorna '' si no procede."""
    now_utc = datetime.datetime.utcnow()
    last_rec_str  = st.get("last_recommendation_ts")
    hours_since   = 25.0
    if last_rec_str:
        try:
            hours_since = (now_utc - datetime.datetime.strptime(
                last_rec_str, "%Y-%m-%d %H:%M:%S")).total_seconds() / 3600
        except Exception:
            pass

    if hours_since < 24:
        print("  ~ Recomendación no emitida (próxima en %.1fh)" % (24 - hours_since))
        return ""

    try:
        from pm_advisor import fetch_market_context, fetch_orca_top_pools, generate_recommendation
        sym_a_str, sym_b_str = pair.split("/", 1)
        entry_v   = (entry.get("value_usd") or 0) if entry else 0
        pnl_usd   = net_usd if net_usd is not None else 0
        days_open = 1
        if entry and entry.get("ts"):
            try:
                dt_e      = datetime.datetime.strptime(entry["ts"], "%Y-%m-%d %H:%M:%S UTC")
                days_open = max((now_utc - dt_e).days, 1)
            except Exception:
                pass
        dt_entry_apr = None
        if entry and entry.get("ts"):
            try:
                dt_entry_apr = datetime.datetime.strptime(entry["ts"], "%Y-%m-%d %H:%M:%S UTC")
            except Exception:
                pass
        fees_since = fees_usd
        if dt_entry_apr:
            fees_since = sum(
                (hv.get("value_usd") or 0) for hv in st.get("harvests", [])
                if datetime.datetime.utcfromtimestamp(hv.get("time", 0)) >= dt_entry_apr)
        apr_str = "n/d"
        if entry_v > 0 and fees_since > 0:
            apr_str = "%.1f%%" % ((fees_since / entry_v) / days_open * 365 * 100)

        print("  ~ Obteniendo contexto de mercado y pools alternativos...")
        pos_ctx = {
            "pair": pair, "sym_a": sym_a_str, "sym_b": sym_b_str,
            "direction_txt": side, "p_cur": p_cur, "p_lo": p_lo, "p_hi": p_hi,
            "value_str": fmt_usd(cur_value),
            "entry_v_str": fmt_usd(entry_v) if entry_v else "n/d",
            "pnl_str": ("%s$%.2f" % ("+" if pnl_usd >= 0 else "", pnl_usd)),
            "fees_str": fmt_usd(fees_usd), "apr_str": apr_str, "days": days_open,
            "market": fetch_market_context(sym_a_str, sym_b_str),
            "alt_pools": fetch_orca_top_pools(sym_a_str, sym_b_str),
        }
        print("  ~ Generando recomendación experta via Claude...")
        recommendation = generate_recommendation(pos_ctx)
        if recommendation:
            st["last_recommendation_ts"] = now_utc.strftime("%Y-%m-%d %H:%M:%S")
            print("  ~ Recomendación añadida a la alerta.")
            return "\n\n\U0001f916 <b>Recomendación:</b>\n%s" % recommendation
        print("  ~ Sin recomendación disponible (API key no configurada o error).")
    except Exception as err:
        print("  ! Error en pm_advisor: %s" % err)
    return ""


def _orca_print_summary(results: list, alerts: list) -> None:
    """Imprime el resumen de posiciones activas en consola."""
    print("Posiciones activas: %d" % len(results))
    for r in results:
        print("")
        print("  [%s]  %s" % (r["status"], r["pair"]))
        print("    Precio   : %.6g (rango %.6g - %.6g)"
              % (r["price_current"], r["price_lower"], r["price_upper"]))
        print("    Ahora    : %s %s + %s %s = %s"
              % (fmt_amt(r["amount_a"]), r["sym_a"],
                 fmt_amt(r["amount_b"]), r["sym_b"], fmt_usd(r["cur_value"])))
        if r["entry"]:
            print("    Entrada  : %s %s + %s %s = %s"
                  % (fmt_amt(r["entry"]["amount_a"]), r["sym_a"],
                     fmt_amt(r["entry"]["amount_b"]), r["sym_b"],
                     fmt_usd(r["entry"].get("value_usd"))))
        print("    IL       : %s (%s)" % (fmt_usd(r["il_usd"]), fmt_pct(r["il_pct"])))
        print("    Harvests : %d  =  %s" % (len(r["harvests"]), fmt_usd(r["fees_usd"])))
        print("    Neto     : %s" % fmt_usd(r["net_usd"]))
    print("")
    if alerts:
        print("*** %d POSICION(ES) FUERA DE RANGO ***" % len(alerts))
    else:
        print("  Orca: todas las posiciones en rango.")


def main():
    ts = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime())
    print("Orca monitor v2 - %s" % ts)
    print("Wallet: %s" % WALLET)
    print("Carpeta de estado: %s" % STATE_DIR)
    state = load_state()
    state.setdefault("positions", {})
    state.setdefault("closed_positions", {})

    positions, wp, decimals, symbols, usd_price, _orca_pools = _orca_load_market_data(WALLET)
    def sym(m): return symbols.get(m, m[:4] + ".." + m[-4:])

    results: list[dict] = []
    alerts:  list[dict] = []
    seen:    set[str]   = set()

    for p in positions:
        w = wp.get(p["whirlpool"])
        if not w:
            continue
        ma, mb = w["token_mint_a"], w["token_mint_b"]
        da, db = decimals.get(ma), decimals.get(mb)
        if da is None or db is None:
            continue
        tl, tu, tc = p["tick_lower"], p["tick_upper"], w["tick_current"]
        p_lo  = tick_to_price(tl, da, db)
        p_hi  = tick_to_price(tu, da, db)
        p_cur = tick_to_price(tc, da, db)
        in_range = tl <= tc < tu
        closed   = p["liquidity"] == 0
        sl, su = 1.0001 ** (tl / 2), 1.0001 ** (tu / 2)
        sc     = min(max(1.0001 ** (tc / 2), sl), su)
        amt_a  = p["liquidity"] * (su - sc) / (sc * su) / 10 ** da
        amt_b  = p["liquidity"] * (sc - sl) / 10 ** db
        ua, ub = usd_price.get(ma), usd_price.get(mb)
        cur_value = (amt_a * ua + amt_b * ub) if (ua is not None and ub is not None) else None
        if in_range and p_cur > 0:
            m_lo    = (p_cur - p_lo) / p_cur * 100.0
            m_hi    = (p_hi - p_cur) / p_cur * 100.0
            nearest = min(m_lo, m_hi)
        else:
            m_lo = m_hi = nearest = 0.0
        pair = "%s/%s" % (sym(ma), sym(mb))
        key  = p["pda"]
        seen.add(key)
        is_new = key not in state["positions"]
        if is_new:
            state["positions"][key] = {
                "pair": pair, "nft_mint": p["nft_mint"], "whirlpool": p["whirlpool"],
                "tick_lower": tl, "tick_upper": tu, "first_seen": ts,
                "entry": {"ts": ts, "amount_a": round(amt_a, 9), "amount_b": round(amt_b, 9),
                          "sym_a": sym(ma), "sym_b": sym(mb),
                          "price_a_usd": ua, "price_b_usd": ub, "value_usd": cur_value},
                "harvests": [], "last_sig": None}
            print("  + posicion nueva registrada: %s" % pair)
        st = state["positions"][key]

        # ── Harvests ──────────────────────────────────────────────────────────
        try:
            limit       = 200 if is_new else 1000
            new_h, last_sig = scan_harvests(key, WALLET, ma, mb, st.get("last_sig"), is_new, limit=limit)
            for hv in new_h:
                hv["value_usd"]  = _harvest_usd(hv, sym(ma), sym(mb), ua, ub)
                hv["hist_prices"] = True
                st["harvests"].append(hv)
                print("  + harvest detectado en %s: %s %s + %s %s = %s (precio historico)"
                      % (pair, fmt_amt(hv["amount_a"]), sym(ma),
                         fmt_amt(hv["amount_b"]), sym(mb), fmt_usd(hv["value_usd"])))
            for hv in st.get("harvests", []):
                if not hv.get("hist_prices") and hv.get("time"):
                    old_val          = hv.get("value_usd", 0)
                    hv["value_usd"]  = _harvest_usd(hv, sym(ma), sym(mb), ua, ub)
                    hv["hist_prices"] = True
                    if abs(hv["value_usd"] - (old_val or 0)) > 0.01:
                        print("  ~ harvest %s: $%.2f -> $%.2f (precio historico)"
                              % (hv["sig"][:8], old_val or 0, hv["value_usd"]))
            st["last_sig"] = last_sig
        except Exception as err:
            print("  ! Error en scan_harvests para %s: %s" % (pair, err))
        if cur_value is not None:
            st["cur_value_usd"] = round(cur_value, 4)
        # Cantidades ACTUALES de cada token (un LP se rebalancea con el precio):
        # el dashboard las usa en distribución por token, concentración y objetivo.
        st["cur_amount_a"] = round(amt_a, 9)
        st["cur_amount_b"] = round(amt_b, 9)

        # ── Fees pendientes ───────────────────────────────────────────────────
        pos_raw = p.get("_raw", b"")
        tick_sp = w.get("tick_spacing", 0)
        fg_a    = w.get("fee_growth_global_a", 0)
        fg_b    = w.get("fee_growth_global_b", 0)
        pend_a  = p.get("fee_owed_a", 0)
        pend_b  = p.get("fee_owed_b", 0)
        if pos_raw and tick_sp > 0:
            try:
                ta_lo_pda = _tick_array_pda(p["whirlpool"], _tick_array_start(tl, tick_sp))
                ta_hi_pda = _tick_array_pda(p["whirlpool"], _tick_array_start(tu, tick_sp))
                ta_pdas   = list({ta_lo_pda, ta_hi_pda})
                ta_cache  = {pda2: base64.b64decode(acc2["data"][0])
                             for pda2, acc2 in zip(ta_pdas, get_multiple(ta_pdas)) if acc2}
                pend_a, pend_b = _pending_fees(
                    pos_raw, tc, tick_sp, fg_a, fg_b,
                    ta_cache.get(ta_lo_pda), ta_cache.get(ta_hi_pda))
                print("  Fees pendientes on-chain: %s=%d  %s=%d"
                      % (sym(ma), pend_a, sym(mb), pend_b))
            except Exception as err:
                print("  ! Error calculando fees pendientes: %s" % err)
        st["pending_fee_a_raw"] = pend_a
        st["pending_fee_b_raw"] = pend_b
        st["fee_owed_a_raw"]    = p.get("fee_owed_a", 0)
        st["fee_owed_b_raw"]    = p.get("fee_owed_b", 0)

        # ── P&L y métricas ────────────────────────────────────────────────────
        entry = st.get("entry")
        il_usd = il_pct = pnl_price = net_usd = v_hodl = None
        if entry and cur_value is not None and ua is not None and ub is not None:
            v_hodl = entry["amount_a"] * ua + entry["amount_b"] * ub
            il_usd = cur_value - v_hodl
            il_pct = (il_usd / v_hodl * 100.0) if v_hodl else None
            ev     = entry.get("value_usd")
            if ev:
                pnl_price = cur_value - ev
            st["hodl_usd"] = round(v_hodl, 4)
            st["il_usd"]   = round(il_usd, 4)
        fees_usd = sum((hv.get("value_usd") or 0) for hv in st.get("harvests", []))
        if entry and cur_value is not None and entry.get("value_usd"):
            net_usd = (cur_value + fees_usd) - entry["value_usd"]

        side = ""
        if not in_range:
            side = ("por debajo (100%% %s)" % sym(ma)) if tc < tl else ("por encima (100%% %s)" % sym(mb))
        if closed:
            status = "CLOSED"
        elif not in_range:
            status = "OUT_OF_RANGE"
        elif ALERT_THRESHOLD_PCT > 0 and nearest <= ALERT_THRESHOLD_PCT:
            status = "NEAR_EDGE"
        else:
            status = "IN_RANGE"
        st["status"]   = status
        st["in_range"] = in_range

        r = dict(pair=pair, whirlpool=p["whirlpool"], nft_mint=p["nft_mint"], status=status,
                 in_range=in_range, closed=closed, out_side=side,
                 sym_a=sym(ma), sym_b=sym(mb),
                 price_current=p_cur, price_lower=p_lo, price_upper=p_hi,
                 margin_lower_pct=round(m_lo, 2), margin_upper_pct=round(m_hi, 2),
                 nearest_edge_pct=round(nearest, 2),
                 amount_a=amt_a, amount_b=amt_b, cur_value=cur_value,
                 entry=entry, il_usd=il_usd, il_pct=il_pct, hodl_value=v_hodl,
                 pnl_price=pnl_price, fees_usd=fees_usd, net_usd=net_usd,
                 harvests=st.get("harvests", []))
        results.append(r)

        # ── Alertas ───────────────────────────────────────────────────────────
        prev_notified = st.get("last_notified_status")
        fees_line = _orca_pending_fees_str(pend_a, pend_b, da, db, ua, ub, sym(ma), sym(mb))
        if ALERTS_PAUSED or not ALERT_ORCA:
            # No enviar ni actualizar last_notified_status: al reactivar, la
            # transición pendiente (fuera de rango / recuperación) avisará una vez.
            if status != "IN_RANGE":
                print("  (alertas en pausa) %s %s" % (pair, status))
        elif status in ("OUT_OF_RANGE", "NEAR_EDGE"):
            if prev_notified not in ("OUT_OF_RANGE", "NEAR_EDGE"):
                prefix = "\U0001f6a8 <b>%s fuera de rango</b>" % pair
            else:
                prefix = "\U000026a0️ <b>%s sigue fuera de rango</b>" % pair
            msg = ("%s\nPrecio actual : %.6g\nRango         : %.6g - %.6g\nValor posicion: %s%s"
                   ) % (prefix, p_cur, p_lo, p_hi, fmt_usd(cur_value), fees_line)
            msg += _orca_maybe_recommendation(st, pair, side, p_cur, p_lo, p_hi,
                                              entry, net_usd, fees_usd, cur_value)
            send_telegram(msg)
            st["last_notified_status"] = status
            print("  ! Alerta Telegram enviada: %s fuera de rango" % pair)
        elif status == "IN_RANGE" and prev_notified in ("OUT_OF_RANGE", "NEAR_EDGE"):
            msg = ("✅ <b>%s de vuelta en rango</b>\nPrecio actual : %.6g\nRango         : %.6g - %.6g\nValor posicion: %s%s"
                   ) % (pair, p_cur, p_lo, p_hi, fmt_usd(cur_value), fees_line)
            send_telegram(msg)
            st["last_notified_status"] = status
            print("  v Alerta de recuperacion enviada: %s en rango" % pair)
        if status in ("OUT_OF_RANGE", "NEAR_EDGE"):
            alerts.append(r)

    for key in list(state["positions"]):
        if key not in seen:
            st = state["positions"].pop(key)
            st["closed_at"] = ts
            state["closed_positions"][key] = st
            print("  - posicion ya no presente, archivada: %s" % st.get("pair", key))

    state["wallet"]  = WALLET
    state["updated"] = ts
    save_state(state)
    render_dashboard(results, ts, state)
    _orca_print_summary(results, alerts)

if __name__ == "__main__":
    main()