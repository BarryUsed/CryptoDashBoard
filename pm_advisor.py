#!/usr/bin/env python3
"""pm_advisor — Recomendación experta para alertas de pools Orca fuera de rango.

Flujo:
  1. fetch_market_context()   → datos 24h/7d de CoinGecko para los tokens del pool
  2. fetch_orca_top_pools()   → top pools Orca con APR/TVL (Orca API pública)
  3. generate_recommendation() → llama a Claude con todo el contexto y devuelve texto

Si cualquier paso falla, devuelve cadena vacía (la alerta se envía igualmente).
"""

import json, os, urllib.request, urllib.error, datetime

# ── CoinGecko ID por símbolo — mapa global de pm_config si está disponible ───
try:
    import sys as _sys
    _sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from pm_config import SYM_TO_CG as _SYM_TO_CG
except Exception:
    _SYM_TO_CG = {   # fallback mínimo si pm_config no está disponible
        "SOL": "solana", "wSOL": "solana", "ETH": "ethereum",
        "BTC": "bitcoin", "ORCA": "orca", "USDC": "usd-coin", "USDT": "tether",
    }

def _http_get(url, timeout=12):
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode())
    except Exception:
        return None


# ── 1. Datos de mercado CoinGecko ─────────────────────────────────────────────

def fetch_market_context(sym_a, sym_b):
    """Retorna dict con cambios 24h/7d, volumen y cap de mercado para sym_a y sym_b."""
    cg_ids = list({_SYM_TO_CG.get(s) for s in (sym_a, sym_b) if _SYM_TO_CG.get(s)})
    if not cg_ids:
        return {}
    url = (
        "https://api.coingecko.com/api/v3/coins/markets"
        "?vs_currency=usd&ids=%s"
        "&price_change_percentage=24h,7d" % ",".join(cg_ids)
    )
    data = _http_get(url)
    if not data:
        return {}
    result = {}
    for item in data:
        cg = item.get("id", "")
        result[cg] = {
            "price":        item.get("current_price", 0),
            "change_24h":   item.get("price_change_percentage_24h") or 0,
            "change_7d":    item.get("price_change_percentage_7d_in_currency") or 0,
            "volume_24h":   item.get("total_volume") or 0,
            "market_cap":   item.get("market_cap") or 0,
        }
    return result


# ── 2. Top pools Orca ─────────────────────────────────────────────────────────

def fetch_orca_top_pools(sym_a, sym_b, limit=8):
    """Retorna los top pools de Orca ordenados por APR, con preferencia por pares
    que incluyan sym_a o sym_b para mayor relevancia."""
    url = "https://api.mainnet.orca.so/v1/whirlpool/list"
    data = _http_get(url, timeout=15)
    if not data or "whirlpools" not in data:
        return []

    pools = []
    for wp in data["whirlpools"]:
        try:
            apr   = float(wp.get("apr", {}).get("day", 0) or 0) * 100   # a %
            tvl   = float(wp.get("tvl", 0) or 0)
            vol   = float(wp.get("volume", {}).get("day", 0) or 0)
            tok_a = (wp.get("tokenA", {}).get("symbol") or "?").upper()
            tok_b = (wp.get("tokenB", {}).get("symbol") or "?").upper()
            if tvl < 50_000:   # ignorar pools sin liquidez relevante
                continue
            pools.append({
                "pair":  "%s/%s" % (tok_a, tok_b),
                "apr":   apr,
                "tvl":   tvl,
                "vol":   vol,
            })
        except Exception:
            continue

    # Ordenar: primero los que comparten token con la posición actual, luego por APR desc
    _wrap = {"WSOL": "SOL", "WETH": "ETH", "WBTC": "BTC"}   # solo prefijos de wrapped conocidos
    sym_a_up = _wrap.get(sym_a.upper(), sym_a.upper())
    sym_b_up = _wrap.get(sym_b.upper(), sym_b.upper())

    def _score(p):
        relevant = sym_a_up in p["pair"] or sym_b_up in p["pair"]
        return (1 if relevant else 0, p["apr"])

    pools.sort(key=_score, reverse=True)
    return pools[:limit]


# ── 3. Generar recomendación vía Claude ───────────────────────────────────────

def generate_recommendation(pos_ctx):
    """
    pos_ctx: dict con toda la info de la posición y el mercado.
    Retorna string con la recomendación (o "" si falla).
    """
    api_key = os.environ.get("ANTHROPIC_API_KEY", "")
    if not api_key:
        try:
            import sys as _sys, os as _os
            _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
            from pm_config import ANTHROPIC_API_KEY as _cfg_key
            api_key = _cfg_key or ""
        except Exception:
            pass
    if not api_key:
        return ""

    try:
        import anthropic
        client = anthropic.Anthropic(api_key=api_key)
    except Exception:
        return ""

    # Construir contexto de mercado
    mkt   = pos_ctx.get("market", {})
    sym_a = pos_ctx.get("sym_a", "?")
    sym_b = pos_ctx.get("sym_b", "?")

    def _mkt_line(sym):
        cg  = _SYM_TO_CG.get(sym)
        row = mkt.get(cg, {})
        if not row:
            return "  %s: sin datos" % sym
        return (
            "  %s: $%.4g  |  24h: %+.1f%%  |  7d: %+.1f%%  |  Vol24h: $%s"
            % (sym, row["price"], row["change_24h"], row["change_7d"],
               _fmt_large(row["volume_24h"]))
        )

    def _fmt_large(n):
        if n >= 1e9: return "%.1fB" % (n / 1e9)
        if n >= 1e6: return "%.1fM" % (n / 1e6)
        if n >= 1e3: return "%.1fK" % (n / 1e3)
        return str(int(n))

    # Bloque de pools alternativos
    alt_pools = pos_ctx.get("alt_pools", [])
    if alt_pools:
        pool_lines = "\n".join(
            "  %-16s  APR: %5.1f%%   TVL: $%s   Vol24h: $%s"
            % (p["pair"], p["apr"], _fmt_large(p["tvl"]), _fmt_large(p["vol"]))
            for p in alt_pools
        )
    else:
        pool_lines = "  (no disponible)"

    # Dirección en que salió del rango
    direction_txt = pos_ctx.get("direction_txt", "")
    p_cur  = pos_ctx.get("p_cur", 0)
    p_lo   = pos_ctx.get("p_lo", 0)
    p_hi   = pos_ctx.get("p_hi", 0)
    dist_pct = 0.0
    if p_cur < p_lo and p_lo > 0:
        dist_pct = (p_lo - p_cur) / p_lo * 100
    elif p_cur > p_hi and p_hi > 0:
        dist_pct = (p_cur - p_hi) / p_hi * 100

    range_pct = ((p_hi - p_lo) / p_lo * 100) if p_lo > 0 else 0

    prompt = (
        "Eres un experto en DeFi y liquidity provision en Solana, especializado en "
        "Orca Whirlpools (CLMM). Analizas posiciones LP y das recomendaciones breves, "
        "directas y accionables.\n\n"
        "## Posición fuera de rango\n"
        "- Par: {pair}\n"
        "- Estado: FUERA DE RANGO — {direction}\n"
        "- Precio actual: ${p_cur:.5g}  |  Rango LP: ${p_lo:.5g} – ${p_hi:.5g}  "
        "(amplitud: {range_pct:.1f}%)\n"
        "- Distancia al borde más cercano: {dist_pct:.1f}%\n"
        "- Valor LP: {value}  |  Capital invertido: {entry_v}\n"
        "- P&L total (precio + fees): {pnl}\n"
        "- Fees cosechadas desde apertura: {fees_total}\n"
        "- APR desde apertura: {apr}\n"
        "- Días abierto: {days}\n\n"
        "## Mercado\n"
        "{mkt_a}\n"
        "{mkt_b}\n\n"
        "## Alternativas en Orca (top pools por APR, TVL > $50k)\n"
        "{pool_lines}\n\n"
        "## Tu tarea\n"
        "Da una recomendación experta que responda:\n"
        "1. ¿Esperar a que el precio vuelva al rango, o cerrar la posición?\n"
        "2. Si cerrar, ¿reabrir con rango ajustado o cambiar de pool?\n"
        "3. ¿Hay alguna alternativa notablemente mejor ahora mismo?\n"
        "Sé conciso (máx 5-6 líneas). No uses markdown, el mensaje va a Telegram."
    ).format(
        pair       = pos_ctx.get("pair", "?"),
        direction  = direction_txt,
        p_cur      = p_cur, p_lo=p_lo, p_hi=p_hi,
        range_pct  = range_pct, dist_pct=dist_pct,
        value      = pos_ctx.get("value_str", "n/d"),
        entry_v    = pos_ctx.get("entry_v_str", "n/d"),
        pnl        = pos_ctx.get("pnl_str", "n/d"),
        fees_total = pos_ctx.get("fees_str", "n/d"),
        apr        = pos_ctx.get("apr_str", "n/d"),
        days       = pos_ctx.get("days", "?"),
        mkt_a      = _mkt_line(sym_a),
        mkt_b      = _mkt_line(sym_b),
        pool_lines = pool_lines,
    )

    try:
        resp = client.messages.create(
            model   = "claude-haiku-4-5",
            max_tokens = 400,
            messages   = [{"role": "user", "content": prompt}],
        )
        return resp.content[0].text.strip()
    except Exception as e:
        print("  ! pm_advisor: error llamando a Claude (%s)" % e)
        return ""
