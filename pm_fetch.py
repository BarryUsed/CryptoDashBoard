#!/usr/bin/env python3
"""pm_fetch — Fetch de datos on-chain: Orca, AAVE, Kamino, Jupiter."""
import json, math, datetime, urllib.request, urllib.error, time, os
from pm_config import *
from pm_utils  import (http_get, send_telegram, fmt_usd, _canon_sym, cg_price,
                       evm_call, evm_rpc, _solana_rpc, _b58decode)


def _orca_fetch_position_ticks(positions: dict) -> None:
    """Paso 1: Rellena tick_lower/tick_upper/fee_raw para posiciones que aún no los tienen (RPC batch)."""
    import struct, base64 as _b64

    pos_missing = [pda for pda, pos in positions.items()
                   if pos.get("tick_lower") is None or pos.get("tick_upper") is None]
    if not pos_missing:
        return

    print("  Orca RPC: obteniendo ticks de %d posicion(es) sin datos guardados..." % len(pos_missing))
    for i in range(0, len(pos_missing), 100):
        batch = pos_missing[i:i + 100]
        result = _solana_rpc("getMultipleAccounts", [batch, {"encoding": "base64"}])
        if not result:
            continue
        accts = result.get("value", []) if isinstance(result, dict) else (result or [])
        for j, acct in enumerate(accts):
            if not acct or not acct.get("data"):
                continue
            pda = batch[j]
            try:
                raw = _b64.b64decode(acct["data"][0])
                if len(raw) < 96:
                    continue
                positions[pda]["tick_lower"] = struct.unpack("<i", raw[88:92])[0]
                positions[pda]["tick_upper"] = struct.unpack("<i", raw[92:96])[0]
                if len(raw) >= 144:
                    try:
                        positions[pda]["liquidity_raw"]       = int.from_bytes(raw[72:88],  "little")
                        positions[pda]["fee_growth_cp_a_raw"] = int.from_bytes(raw[96:112], "little")
                        positions[pda]["fee_owed_a_raw"]      = struct.unpack("<Q", raw[112:120])[0]
                        positions[pda]["fee_growth_cp_b_raw"] = int.from_bytes(raw[120:136], "little")
                        positions[pda]["fee_owed_b_raw"]      = struct.unpack("<Q", raw[136:144])[0]
                    except Exception as e:
                        print("  ! Orca fee bytes %s: %s" % (pda[:8], e))
            except Exception as e:
                print("  ! Orca decode position %s: %s" % (pda[:8], e))


def _orca_fetch_whirlpool_ticks(wp_keys: list) -> dict:
    """Pasos 3-4: Obtiene tick_current (y fee_growth global) de cada whirlpool.

    Intenta RPC batch primero; hace fallback a la Orca API para los que falten.
    Retorna dict con wp_addr -> tick_current y wp_addr+'__fga'/'__fgb' -> fee_growth.
    """
    import struct, base64 as _b64, json as _json

    wp_tick_current: dict = {}
    for i in range(0, len(wp_keys), 100):
        batch = wp_keys[i:i + 100]
        result = _solana_rpc("getMultipleAccounts", [batch, {"encoding": "base64"}])
        if not result:
            continue
        accts = result.get("value", []) if isinstance(result, dict) else (result or [])
        for j, acct in enumerate(accts):
            if not acct or not acct.get("data"):
                continue
            wp = batch[j]
            try:
                raw = _b64.b64decode(acct["data"][0])
                if len(raw) < 85:
                    continue
                wp_tick_current[wp] = struct.unpack("<i", raw[81:85])[0]
                if len(raw) >= 261:
                    try:
                        wp_tick_current[wp + "__fga"] = int.from_bytes(raw[165:181], "little")
                        wp_tick_current[wp + "__fgb"] = int.from_bytes(raw[245:261], "little")
                    except Exception as e:
                        print("  ! Orca fee_growth %s: %s" % (wp[:8], e))
            except Exception as e:
                print("  ! Orca decode whirlpool %s: %s" % (wp[:8], e))

    missing = [wp for wp in wp_keys if wp not in wp_tick_current]
    if missing:
        print("  Orca API fallback para %d whirlpool(s)..." % len(missing))
        try:
            # Caché en disco compartida con orca_monitor (TTL 1h) — la lista
            # completa pesa varios MB.
            pools = None
            if (os.path.exists(ORCA_WHIRLPOOL_CACHE)
                    and time.time() - os.path.getmtime(ORCA_WHIRLPOOL_CACHE) < ORCA_WHIRLPOOL_CACHE_TTL):
                with open(ORCA_WHIRLPOOL_CACHE, encoding="utf-8") as _cf:
                    pools = (_json.load(_cf) or {}).get("whirlpools")
            if pools is None:
                req = urllib.request.Request(API_ORCA_WHIRLPOOL_LIST,
                                             headers={"User-Agent": "portfolio-monitor"})
                with urllib.request.urlopen(req, timeout=20) as r:
                    pools = _json.load(r).get("whirlpools", [])
            for p in pools:
                addr = p.get("address")
                if addr in missing and p.get("tickCurrentIndex") is not None:
                    wp_tick_current[addr] = p["tickCurrentIndex"]
        except Exception as e:
            print("  ! Orca API fallback: %s" % e)

    return wp_tick_current


def _orca_update_in_range(positions: dict, wp_tick_current: dict) -> None:
    """Paso 5: Actualiza in_range/status/tick_current y calcula pending fees en cada posición."""
    for pda, pos in positions.items():
        wp = pos.get("whirlpool")
        tc = wp_tick_current.get(wp)
        if tc is None:
            continue
        tl = pos.get("tick_lower")
        tu = pos.get("tick_upper")
        if tl is None or tu is None:
            continue
        in_range = tl <= tc < tu
        pos["in_range"]     = in_range
        pos["status"]       = "IN_RANGE" if in_range else "OUT_OF_RANGE"
        pos["tick_current"] = tc
        print("  Orca %s  tl=%d  tc=%d  tu=%d  -> %s"
              % (pda[:8], tl, tc, tu, "EN RANGO" if in_range else "FUERA DE RANGO"))

        fga  = wp_tick_current.get(wp + "__fga")
        fgb  = wp_tick_current.get(wp + "__fgb")
        liq  = pos.get("liquidity_raw", 0) or 0
        cp_a = pos.get("fee_growth_cp_a_raw", 0) or 0
        cp_b = pos.get("fee_growth_cp_b_raw", 0) or 0
        fo_a = pos.get("fee_owed_a_raw", 0) or 0
        fo_b = pos.get("fee_owed_b_raw", 0) or 0
        # orca_monitor.py usa fee_growth_inside (correcto). Solo escribir si no
        # hay ya un valor guardado por orca_monitor.py.
        if not pos.get("pending_fee_a_raw"):
            if in_range and liq > 0 and fga is not None:
                pos["pending_fee_a_raw"] = fo_a + ((fga - cp_a) % Q128) * liq // Q128
            else:
                pos["pending_fee_a_raw"] = fo_a
        if not pos.get("pending_fee_b_raw"):
            if in_range and liq > 0 and fgb is not None:
                pos["pending_fee_b_raw"] = fo_b + ((fgb - cp_b) % Q128) * liq // Q128
            else:
                pos["pending_fee_b_raw"] = fo_b


def _enrich_orca_in_range(orca_data: dict) -> None:
    """Obtiene tick_lower/tick_upper/tick_current directamente de Solana RPC
    y calcula in_range en tiempo real, sin depender de campos guardados en estado."""
    positions = orca_data.get("positions", {})
    if not positions:
        return

    _orca_fetch_position_ticks(positions)

    wp_keys = list({pos["whirlpool"]
                    for pos in positions.values()
                    if pos.get("whirlpool")
                    and pos.get("tick_lower") is not None
                    and pos.get("tick_upper") is not None})
    if not wp_keys:
        print("  ! Orca in_range: ninguna posicion tiene ticks validos tras RPC")
        return

    wp_tick_current = _orca_fetch_whirlpool_ticks(wp_keys)
    _orca_update_in_range(positions, wp_tick_current)

def load_orca_data() -> dict:
    if not os.path.exists(ORCA_STATE_FILE):
        return {"positions": {}, "closed_positions": {}}
    try:
        with open(ORCA_STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (json.JSONDecodeError, ValueError):
        print("  ! orca_state.json corrupto o truncado — se ignorara hasta el proximo ciclo")
        return {"positions": {}, "closed_positions": {}}
    _enrich_orca_in_range(data)
    return data

# -----------------------------------------------------------------------------
# AAVE v3 — token info / data providers
# -----------------------------------------------------------------------------

# Reserve address (lowercase) -> (symbol, decimals)
_AAVE_TOKEN_INFO = {
    # Arbitrum AAVE v3
    "0x2f2a2543b76a4166549f7aab2e75bef0aefc5b0f": ("WBTC",   8),
    "0x82af49447d8a07e3bd95bd0d56f35241523fbab1": ("WETH",  18),
    "0xaf88d065e77c8cc2239327c5edb3a432268e5831": ("USDC",   6),
    "0xff970a61a04b1ca14834a43f5de4533ebddb5cc8": ("USDC.e", 6),
    "0xfd086bc7cd5c481dcc9c85ebe478a1c0b69fcbb9": ("USDT",   6),
    "0x912ce59144191c1204e64559fe8253a0e49e6548": ("ARB",   18),
    "0xda10009cbd5d07dd0cecc66161fc93d7c9000da1": ("DAI",   18),
    "0xf97f4df75117a78c1a5a0dbb814af92458539fb4": ("LINK",  18),
    "0x5979d7b546e38e414f7e9822514be443a4800529": ("wstETH",18),
    "0xec70dcb4a1efa46b8f2d97c310c9c4790ba5ffa8": ("rETH",  18),
    # Base AAVE v3
    "0x4200000000000000000000000000000000000006": ("WETH",  18),
    "0xcbb7c0000ab88b473b1f5afd9ef808440eed33bf": ("cbBTC",  8),
    "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913": ("USDC",   6),
    "0x2ae3f1ec7f1f5012cfeab0185bfc7aa3cf0dec22": ("cbETH", 18),
    "0xc1cba3fcea344f92d9239c08c0568f6f2f0ee452": ("wstETH",18),
    "0xd9aaec86b65d86f6a7b5b1b0c42ffa531710b6ca": ("USDbC",  6),
}

# Multicall3 — misma dirección en Arbitrum y Base (despliegue universal)
MULTICALL3 = "0xcA11bde05977b3631167028862bE2a173976CA11"


def _mc3_encode(calls: list[tuple[str, str]]) -> str:
    """ABI-encode de aggregate3([(target, allowFailure=true, calldata), ...]).
    calls: lista de (direccion_contrato, calldata_hex)."""
    n = len(calls)
    elems = []
    for to, data in calls:
        d    = data[2:] if data.startswith("0x") else data
        dlen = len(d) // 2
        pad  = d + "0" * (((32 - dlen % 32) % 32) * 2)
        elems.append(
            to[2:].lower().zfill(64)      # target
            + "%064x" % 1                 # allowFailure = true
            + "%064x" % 0x60              # offset al campo bytes dentro del tuple
            + "%064x" % dlen              # longitud del calldata
            + pad)
    offs, cur = [], 32 * n
    for e in elems:
        offs.append("%064x" % cur)
        cur += len(e) // 2
    return ("0x82ad56cb"                  # aggregate3((address,bool,bytes)[])
            + "%064x" % 0x20              # offset al array
            + "%064x" % n
            + "".join(offs) + "".join(elems))


def _mc3_decode(result_hex: str) -> list[str | None]:
    """Decodifica el retorno de aggregate3: lista de returnData hex (sin 0x),
    None para las sub-llamadas con success=false. [] si el formato no cuadra."""
    if not result_hex or len(result_hex) < 2 + 128:
        return []
    hx = result_hex[2:]
    try:
        arr_off   = int(hx[0:64], 16) * 2
        n         = int(hx[arr_off:arr_off + 64], 16)
        elem_base = arr_off + 64
        out: list[str | None] = []
        for i in range(n):
            e_off   = int(hx[elem_base + i * 64: elem_base + (i + 1) * 64], 16) * 2 + elem_base
            success = int(hx[e_off:e_off + 64], 16)
            b_off   = int(hx[e_off + 64:e_off + 128], 16) * 2 + e_off
            b_len   = int(hx[b_off:b_off + 64], 16) * 2
            out.append(hx[b_off + 64: b_off + 64 + b_len] if success else None)
        return out
    except (ValueError, IndexError):
        return []


def _aave_apy_pct(rate_ray: int) -> float:
    """AAVE v3 devuelve las tasas como APR anual en RAY (1e27). APY con
    capitalización por segundo, igual que la interfaz de AAVE."""
    apr = rate_ray / RAY
    return round(((1 + apr / SPY) ** SPY - 1) * 100, 3)

def _aave_breakdown_multicall(ordered_rpcs: list[str], chain_name: str,
                              data_provider_addr: str, oracle_addr: str | None,
                              reserves: list[str], wallet_padded: str,
                              px_fn) -> tuple[list[dict], list[dict]] | None:
    """Breakdown AAVE vía Multicall3: 2 llamadas RPC en lugar de ~30-60.
    Devuelve (dep_tokens, bor_tokens) o None si multicall falla (→ bucle clásico)."""
    calls, valid = [], []
    for r in reserves:
        ah = r[2:] if r.startswith("0x") else r
        if len(ah) != 40:
            continue
        valid.append(r)
        calls.append((data_provider_addr, "0x28dd2d01" + ah.zfill(64) + wallet_padded))
    if not calls:
        return [], []

    raw = None
    for _rpc in ordered_rpcs:
        raw = evm_call(_rpc, MULTICALL3, _mc3_encode(calls))
        if raw and len(raw) >= 2 + 128:
            break
    res = _mc3_decode(raw) if raw else []
    if len(res) != len(valid):
        return None

    active = []   # (reserve_addr, supply_raw, debt_raw)
    for r, data in zip(valid, res):
        if not data or len(data) < 9 * 64:
            continue
        vals = [int(data[i * 64:(i + 1) * 64], 16) for i in range(9)]
        if vals[0] or vals[1] + vals[2]:
            active.append((r, vals[0], vals[1] + vals[2]))
    if not active:
        return [], []

    # Segunda multicall: precio oracle + rates solo de las reservas activas
    calls2 = []
    for r, _, _ in active:
        ah = (r[2:] if r.startswith("0x") else r).zfill(64)
        if oracle_addr:
            calls2.append((oracle_addr, "0xb3596f07" + ah))
        calls2.append((data_provider_addr, "0x35ea6a75" + ah))
    raw2 = None
    for _rpc in ordered_rpcs:
        raw2 = evm_call(_rpc, MULTICALL3, _mc3_encode(calls2))
        if raw2 and len(raw2) >= 2 + 128:
            break
    res2 = _mc3_decode(raw2) if raw2 else []
    if len(res2) != len(calls2):
        res2 = [None] * len(calls2)   # sin oracle/rates, pero con balances
    step = 2 if oracle_addr else 1

    dep_tokens, bor_tokens = [], []
    for idx, (r, supply_raw, debt_raw) in enumerate(active):
        info     = _AAVE_TOKEN_INFO.get(r)
        sym      = info[0] if info else (r[:6] + "...")
        decimals = info[1] if info else 18
        scale    = 10 ** decimals
        px       = px_fn(sym)

        if oracle_addr:
            o_data = res2[idx * step]
            if o_data and len(o_data) >= 64:
                opx = int(o_data[0:64], 16) / 1e8
                if opx > 0:
                    px = opx
        rate_data  = res2[idx * step + (1 if oracle_addr else 0)]
        supply_apy = borrow_apy = None
        if rate_data and len(rate_data) >= 12 * 64:
            rvals      = [int(rate_data[i * 64:(i + 1) * 64], 16) for i in range(12)]
            supply_apy = _aave_apy_pct(rvals[5])
            borrow_apy = _aave_apy_pct(rvals[6])

        if supply_raw:
            amt = supply_raw / scale
            dep_tokens.append({"sym": sym, "amount": amt, "price": px, "usd": amt * px,
                               "supply_apy": supply_apy})
        if debt_raw:
            amt = debt_raw / scale
            bor_tokens.append({"sym": sym, "amount": amt, "price": px, "usd": amt * px,
                               "borrow_apy": borrow_apy})

    print("  AAVE breakdown %s: multicall OK (%d reservas, %d activas)"
          % (chain_name, len(valid), len(active)))
    return dep_tokens, bor_tokens


def fetch_aave_token_breakdown(rpc_url_or_list: str | list[str], chain_name: str,
                               pool_addr: str, data_provider_addr: str,
                               wallet: str, prices: dict,
                               oracle_addr: str | None = None) -> tuple[list[dict], list[dict]]:
    """Fetch per-token supply/borrow from AAVE v3 ProtocolDataProvider.
    Returns (dep_tokens, bor_tokens) each as list of {sym, amount, price, usd}.
    rpc_url_or_list puede ser un string o una lista — prueba cada RPC para getReservesList."""
    rpc_urls = rpc_url_or_list if isinstance(rpc_url_or_list, list) else [rpc_url_or_list]

    # Step 1: Get reserve list from Pool (getReservesList = 0xd1946dbc)
    # Prueba cada RPC hasta que uno devuelva la lista de reservas
    reserves_raw = None
    active_rpc   = rpc_urls[0]
    for _rpc in rpc_urls:
        _raw = evm_call(_rpc, pool_addr, "0xd1946dbc")
        if _raw and len(_raw) >= 2 + 128:
            reserves_raw = _raw
            active_rpc   = _rpc
            if _rpc != rpc_urls[0]:
                print("  AAVE breakdown %s: usando RPC alternativo %s" % (chain_name, _rpc))
            break
    if not reserves_raw:
        print("  ! AAVE breakdown %s: no reserve list en ningún RPC disponible" % chain_name)
        return [], []
    hx = reserves_raw[2:]
    try:
        arr_offset = int(hx[0:64], 16) * 2        # byte offset -> hex-char offset
        arr_len    = int(hx[arr_offset:arr_offset+64], 16)
        reserves   = []
        for i in range(arr_len):
            start = arr_offset + 64 + i * 64
            addr  = "0x" + hx[start + 24: start + 64]   # last 40 hex chars of 32-byte slot
            reserves.append(addr.lower())
    except Exception as e:
        print("  ! AAVE breakdown %s: parse reserves: %s" % (chain_name, e))
        return [], []
    print("  AAVE breakdown %s: %d reservas" % (chain_name, len(reserves)))

    # Helper: price lookup (stables = 1.0, resto vía mapa global SYM_TO_CG)
    def _px(sym):
        return cg_price(sym, prices or {})

    wallet_padded = wallet[2:].lower().zfill(64)
    dep_tokens, bor_tokens = [], []
    # RPCs ordenados: el activo primero, luego los demás como fallback
    ordered_rpcs = [active_rpc] + [r for r in rpc_urls if r != active_rpc]

    # Vía rápida: Multicall3 (2 llamadas RPC). Si falla, bucle clásico por reserva.
    _mc = _aave_breakdown_multicall(ordered_rpcs, chain_name, data_provider_addr,
                                    oracle_addr, reserves, wallet_padded, _px)
    if _mc is not None:
        return _mc
    print("  AAVE breakdown %s: multicall no disponible — bucle por reserva" % chain_name)

    # Step 2: getUserReserveData(asset, user) = selector 0x28dd2d01
    for reserve_addr in reserves:
        # Validate address length (must be 40 hex chars after 0x)
        addr_hex = reserve_addr[2:] if reserve_addr.startswith("0x") else reserve_addr
        if len(addr_hex) != 40:
            continue
        asset_padded = addr_hex.zfill(64)   # ABI-encode: left-pad to 32 bytes
        calldata = "0x28dd2d01" + asset_padded + wallet_padded
        time.sleep(0.08)   # evitar sobrecarga del RPC con llamadas rápidas
        result = None
        for _rpc in ordered_rpcs:
            result = evm_call(_rpc, data_provider_addr, calldata)
            if result and len(result) >= 2 + 9 * 64:
                break   # llamada OK con este RPC
        if not result or len(result) < 2 + 9 * 64:
            continue    # todos los RPCs fallaron para esta reserva — la saltamos
        hx2 = result[2:]
        vals = [int(hx2[i*64:(i+1)*64], 16) for i in range(9)]
        supply_raw = vals[0]                     # currentATokenBalance
        debt_raw   = vals[1] + vals[2]           # stableDebt + variableDebt
        if supply_raw == 0 and debt_raw == 0:
            continue
        info     = _AAVE_TOKEN_INFO.get(reserve_addr)
        sym      = info[0] if info else (reserve_addr[:6] + "...")
        decimals = info[1] if info else 18
        scale    = 10 ** decimals
        px       = _px(sym)

        # Precio oracle de AAVE (Chainlink) — getAssetPrice(address) = 0xb3596f07
        # Devuelve uint256 con 8 decimales (USD). Override del precio CoinGecko.
        if oracle_addr:
            _ora_cd = "0xb3596f07" + asset_padded
            _ora_res = None
            for _rpc in ordered_rpcs:
                _ora_res = evm_call(_rpc, oracle_addr, _ora_cd)
                if _ora_res and len(_ora_res) >= 2 + 64:
                    break
            if _ora_res and len(_ora_res) >= 2 + 64:
                _oracle_px = int(_ora_res[2:2 + 64], 16) / 1e8
                if _oracle_px > 0:
                    px = _oracle_px

        # Feature 4: Fetch reserve rates (supply APY / borrow APY) from ProtocolDataProvider
        # getReserveData(address asset) selector = 0x35ea6a75 (0x3e150141 era getReserveConfigurationData)
        # Returns 12 uint256 values; index 5 = liquidityRate, index 6 = variableBorrowRate (APR anual en RAY)
        supply_apy = None
        borrow_apy = None
        try:
            rate_calldata = "0x35ea6a75" + asset_padded
            rate_result = None
            for _rpc in ordered_rpcs:
                rate_result = evm_call(_rpc, data_provider_addr, rate_calldata)
                if rate_result and len(rate_result) >= 2 + 12 * 64:
                    break
            if rate_result and len(rate_result) >= 2 + 12 * 64:
                rhx = rate_result[2:]
                rvals = [int(rhx[i*64:(i+1)*64], 16) for i in range(12)]
                supply_apy = _aave_apy_pct(rvals[5])   # %
                borrow_apy = _aave_apy_pct(rvals[6])   # %
        except Exception as _re:
            print("  ! AAVE rates %s/%s: %s" % (chain_name, sym, _re))

        if supply_raw > 0:
            amt = supply_raw / scale
            dep_tokens.append({"sym": sym, "amount": amt, "price": px, "usd": amt * px,
                                "supply_apy": supply_apy})
        if debt_raw > 0:
            amt = debt_raw / scale
            bor_tokens.append({"sym": sym, "amount": amt, "price": px, "usd": amt * px,
                                "borrow_apy": borrow_apy})

    return dep_tokens, bor_tokens


# -----------------------------------------------------------------------------
# AAVE v3
# -----------------------------------------------------------------------------
def fetch_aave(rpc_url: str, pool_addr: str, wallet: str, chain_name: str,
               prices: dict | None = None, data_provider: str | None = None,
               rpc_list: list[str] | None = None, oracle_addr: str | None = None) -> dict | None:
    """
    getUserAccountData(address) devuelve 6 uint256:
      [0] totalCollateralBase  (1e8 USD)
      [1] totalDebtBase        (1e8 USD)
      [2] availableBorrowsBase (1e8 USD)
      [3] currentLiquidationThreshold (basis points, 1e4)
      [4] ltv                  (basis points, 1e4)
      [5] healthFactor         (1e18; max uint256 si sin deuda)
    rpc_list: lista completa de RPCs (para fallback en el breakdown de tokens).
    """
    selector = "bf92857c"
    padded   = wallet[2:].lower().zfill(64)
    result   = evm_call(rpc_url, pool_addr, "0x" + selector + padded)
    if not result or len(result) < 2 + 6 * 64:
        print("  ! AAVE %s: sin datos o sin posición" % chain_name)
        return None
    hx = result[2:]
    vals = [int(hx[i*64:(i+1)*64], 16) for i in range(6)]
    hf_raw = vals[5]
    hf = None if hf_raw > 10**30 else hf_raw / 1e18
    out = {
        "chain":             chain_name,
        "collateral_usd":    vals[0] / 1e8,
        "debt_usd":          vals[1] / 1e8,
        "avail_borrow_usd":  vals[2] / 1e8,
        "liq_threshold":     vals[3] / 1e4,
        "ltv":               vals[4] / 1e4,
        "health_factor":     hf,
        "net_usd":           (vals[0] - vals[1]) / 1e8,
        "dep_tokens":        [],
        "bor_tokens":        [],
    }
    if data_provider and prices is not None:
        # Pasar la lista completa de RPCs para que el breakdown pueda hacer fallback
        dep, bor = fetch_aave_token_breakdown(
            rpc_list or rpc_url, chain_name, pool_addr, data_provider, wallet, prices,
            oracle_addr=oracle_addr)
        out["dep_tokens"] = dep
        out["bor_tokens"] = bor
    return out

def fetch_aave_multi(rpc_list: list[str], pool_addr: str, wallet: str, chain_name: str,
                     prices: dict | None = None, data_provider: str | None = None,
                     oracle_addr: str | None = None) -> dict | None:
    """Try each RPC in rpc_list until one succeeds.
    Pasa la lista completa a fetch_aave para que el breakdown de tokens
    pueda hacer fallback a otros RPCs aunque getUserAccountData ya funcionó."""
    for rpc_url in rpc_list:
        print("  AAVE %s -> %s" % (chain_name, rpc_url))
        result = fetch_aave(rpc_url, pool_addr, wallet, chain_name,
                            prices=prices, data_provider=data_provider,
                            rpc_list=rpc_list, oracle_addr=oracle_addr)
        if result is not None:
            return result
    print("  ! AAVE %s: todos los RPCs fallaron" % chain_name)
    return None

# -----------------------------------------------------------------------------
# KAMINO
# -----------------------------------------------------------------------------

def _fetch_obligation_created_at(pubkey: str) -> str | None:
    """Devuelve la fecha ISO (YYYY-MM-DD) de la tx más antigua del account on-chain.
    Pagina getSignaturesForAddress hasta obtener la última página."""
    if not pubkey or pubkey.startswith("jup_"):
        return None
    import datetime as _dt
    before = None
    oldest_ts = None
    while True:
        params: list = [pubkey, {"limit": 1000}]
        if before:
            params[1]["before"] = before
        sigs = _solana_rpc("getSignaturesForAddress", params)
        if not sigs:
            break
        last = sigs[-1]
        ts = last.get("blockTime")
        if ts:
            oldest_ts = ts
        if len(sigs) < 1000:
            break
        before = last.get("signature")
    if oldest_ts is None:
        return None
    return _dt.datetime.fromtimestamp(oldest_ts, tz=_dt.timezone.utc).strftime("%Y-%m-%d")


def _enrich_from_loans_api(obl: dict) -> None:
    """Enriquece una obligación Kamino con datos reales de /klend/loans/{pubkey}.

    Añade al dict:
      dep_tokens  con amount real + liquidation_ltv por token
      liq_price   precio calculado correctamente desde la plataforma
    """
    pubkey = obl.get("pubkey", "")
    if not pubkey or pubkey == "unknown":
        return
    data = http_get(API_KAMINO_LOANS % pubkey)
    if not data or not isinstance(data, dict):
        return
    loan_info = data.get("loanInfo") or {}
    collateral = loan_info.get("collateral") or {}
    debt       = loan_info.get("debt") or {}
    deposits   = collateral.get("deposits") or []
    borrows    = debt.get("borrows") or []
    if not deposits:
        return

    total_borrow_usd = sum(float(b.get("tokenValue") or 0) for b in borrows)

    dep_tokens_enriched = []
    for d in deposits:
        sym    = d.get("tokenName") or "?"
        amt    = float(d.get("tokenAmount") or 0)
        px     = float(d.get("tokenPrice") or 0)
        usd    = amt * px
        lt     = float(d.get("liquidationLtv") or 0)
        dep_tokens_enriched.append({
            "sym": sym, "amount": amt, "price": px, "usd": usd,
            "liquidation_ltv": lt,
        })

    # Precio de liquidación: P en el que sum(amt_i × P_i_rel × lt_i) = borrow
    # Para posición single-collateral volátil: P_liq = borrow / (amt × lt)
    liq_price = None
    if total_borrow_usd > 0 and len(dep_tokens_enriched) >= 1:
        # Stables no contribuyen dinámicamente al precio de liq del volátil
        STABLES_SYM = {"USDC", "USDT", "DAI", "USDc", "USD"}
        non_stable = [d for d in dep_tokens_enriched
                      if d["sym"] not in STABLES_SYM and d["liquidation_ltv"] > 0 and d["amount"] > 0]
        stable_margin = sum(d["usd"] * d["liquidation_ltv"]
                            for d in dep_tokens_enriched
                            if d["sym"] in STABLES_SYM and d["liquidation_ltv"] > 0)
        if non_stable:
            # Un solo token volátil (caso habitual en loops)
            main = non_stable[0]
            remaining_borrow = total_borrow_usd - stable_margin
            if remaining_borrow > 0:
                liq_price = remaining_borrow / (main["amount"] * main["liquidation_ltv"])

    # Tokens de deuda con cantidad real (incluye intereses) y precio oracle
    bor_tokens_enriched = []
    for b in borrows:
        b_amt = float(b.get("tokenAmount") or 0)
        b_px  = float(b.get("tokenPrice") or 0)
        b_usd = float(b.get("tokenValue") or b_amt * b_px)
        if b_amt > 0:
            bor_tokens_enriched.append({"sym": b.get("tokenName") or "?",
                                        "amount": b_amt, "price": b_px, "usd": b_usd})

    # Actualizar el dict de obligación
    obl["dep_tokens"] = dep_tokens_enriched
    if bor_tokens_enriched:
        obl["bor_tokens"] = bor_tokens_enriched
    # El colateral guardado on-chain (market value) solo se recalcula cuando se
    # "refresca" la obligación (al operar en ella) → queda congelado meses.
    # Valor real = cantidad × precio oracle actual que da la API.
    _dep_live = sum(d["usd"] for d in dep_tokens_enriched)
    if _dep_live > 0:
        obl["deposited_usd"] = _dep_live
        obl["collateral"]    = _dep_live
    obl["_api_ok"] = True
    if liq_price is not None and liq_price > 0:
        obl["liq_price"] = liq_price
    # Actualizar borrow con valor real de la API (incluye intereses acumulados)
    if total_borrow_usd > 0:
        obl["borrowed_usd"] = total_borrow_usd
    # Recalcular HF con precios oracle y LTs reales de la API.
    # El valor previo usa LTs hardcodeados incorrectos y deuda sin intereses.
    if total_borrow_usd > 0:
        weighted_col = sum(
            d["usd"] * d["liquidation_ltv"]
            for d in dep_tokens_enriched if d["liquidation_ltv"] > 0
        )
        if weighted_col > 0:
            obl["health_factor"] = weighted_col / total_borrow_usd
    obl["net_usd"] = obl["deposited_usd"] - obl["borrowed_usd"]

# Kamino Lending Program ID on Mainnet
KAMINO_LENDING_PROGRAM = "KLend2g3cP87fffoy8q1mQqGKjrxjC8boSyAYavgmjD"

# Known Kamino lending markets and their names
KAMINO_MARKETS = {
    "7u3HeL2w8zm5mFBEHZjz4Usqce9at5KKtMaJ5YbLBSHb": "Main Market",
    "7u3HeHxYDLhnCoErrtycNokbQYbWGzLs6JSDqGAv5PfF": "Main Market",   # variante confirmada
    "DxXdAyU3kCjnyggvHmY5nAwg5cRbbmdyX3npfDMjjMek": "JLP Market",
    "ByYiZxp8QrdN9qbdtaAiePN8AAr3qvTPppNJDpf5DVJ5": "Altcoins Market",
    "H6rGHgkwwaqFsGPHv37pnLEGtfRQrJBwXECdLSon8k4G": "Jito Market",
}

_KAMINO_KNOWN_MINTS: dict[str, tuple[str, int, float | None]] = {
    "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v": ("USDC",    6, 1.0),
    "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB": ("USDT",    6, 1.0),
    "So11111111111111111111111111111111111111112":   ("SOL",     9, None),
    "mSoLzYCxHdYgdzU16g5QSh3i5K3z3KZK7ytfqcJm7So": ("mSOL",    9, None),
    "7dHbWXmci3dT8UFYWYZweBLXgycu7Y3iL6trKn1Y7ARj": ("stSOL",   9, None),
    "bSo13r4TkiE4KumL71LsHTPpL2euBYLFx6h9HP3piy1":  ("bSOL",    9, None),
    "J1toso1uCk3RLmjorhTtrVwY9HJ7X8V9yYac6Y7kGCPn": ("jitoSOL", 9, None),
}

def _kamino_b58enc(raw: bytes) -> str:
    """Base58 encode raw bytes (used to convert Solana pubkey bytes → address string)."""
    ALPHA = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
    n = int.from_bytes(raw, "big")
    chars: list[str] = []
    while n:
        chars.append(ALPHA[n % 58])
        n //= 58
    leading = 0
    for b in raw:
        if b == 0: leading += 1
        else: break
    return "1" * leading + "".join(reversed(chars))


def _kamino_tok_price(sym: str, fixed: float | None, prices: dict) -> float:
    if fixed is not None:
        return fixed
    return cg_price(sym, prices or {})


def _kamino_onchain_parse(data: bytes, prices: dict) -> tuple[float, float, float | None, list, list]:
    """Parse raw obligation account bytes. Returns (dep_usd, bor_usd, hf, dep_tokens, bor_tokens).

    On-chain layout empirically verified 2026-05-24:
    Deposits: start=96, stride=136 — reserve (+0,32), market_value_sf (+40, u128/2^60 USD)
    Borrows:  start=1184, stride=168 — reserve (+24,32), borrowed_amount_sf (+160, u64 units)
    """
    import base64, struct

    DEP_START = 96;  DEP_STRIDE = 136; DEP_N = 8;  DEP_MV_OFF = 40
    BOR_START = 1184; BOR_STRIDE = 168; BOR_N = 5
    BOR_RESERVE_OFF = 24; BOR_AMNT_OFF = 160

    dep_usd: float = 0.0
    bor_usd: float = 0.0
    dep_tokens: list[dict] = []
    bor_tokens: list[dict] = []
    _mint_cache: dict[str, str | None] = {}

    def _get_mint(r_b58: str) -> str | None:
        if r_b58 in _mint_cache:
            return _mint_cache[r_b58]
        ra = _solana_rpc("getAccountInfo", [r_b58, {"encoding": "base64"}])
        if ra and ra.get("value"):
            rd = base64.b64decode(ra["value"]["data"][0])
            if len(rd) >= 160:
                m = _kamino_b58enc(rd[128:160])
                _mint_cache[r_b58] = m
                return m
        _mint_cache[r_b58] = None
        return None

    try:
        for i in range(DEP_N):
            off = DEP_START + i * DEP_STRIDE
            if data[off:off+32] == bytes(32):
                continue
            mv = int.from_bytes(data[off+DEP_MV_OFF:off+DEP_MV_OFF+16], "little")
            slot_usd = mv / SF_DENOM
            if slot_usd == 0:
                continue
            dep_usd += slot_usd
            dep_mint = _get_mint(_kamino_b58enc(data[off:off+32]))
            info = _KAMINO_KNOWN_MINTS.get(dep_mint) if dep_mint else None
            if info:
                d_sym, _d_dec, d_fp = info
                d_price = _kamino_tok_price(d_sym, d_fp, prices)
                d_amt   = slot_usd / d_price if d_price else 0
                dep_tokens.append({"sym": d_sym, "amount": d_amt, "price": d_price, "usd": slot_usd})
            else:
                dep_tokens.append({"sym": "?", "amount": 0, "price": 0, "usd": slot_usd})

        for i in range(BOR_N):
            off = BOR_START + i * BOR_STRIDE
            reserve_raw = data[off+BOR_RESERVE_OFF:off+BOR_RESERVE_OFF+32]
            if reserve_raw == bytes(32):
                continue
            amt = struct.unpack_from("<Q", data, off+BOR_AMNT_OFF)[0]
            if amt == 0:
                continue
            bor_mint = _get_mint(_kamino_b58enc(reserve_raw))
            info = _KAMINO_KNOWN_MINTS.get(bor_mint) if bor_mint else None
            if info:
                sym, decimals, fixed_price = info
                price    = _kamino_tok_price(sym, fixed_price, prices)
                tok_amt  = amt / (10 ** decimals)
                slot_bor = tok_amt * price
                bor_usd += slot_bor
                bor_tokens.append({"sym": sym, "amount": tok_amt, "price": price, "usd": slot_bor})
    except Exception as _e:
        print("  ! Kamino on-chain parse error: %s" % _e)

    hf: float | None = None
    if dep_tokens and bor_usd > 0:
        weighted = sum(t["usd"] * KAMINO_LT.get(t["sym"], 0.75)
                       for t in dep_tokens if t.get("usd"))
        hf = weighted / bor_usd

    return dep_usd, bor_usd, hf, dep_tokens, bor_tokens


def _kamino_from_onchain(wallet: str, prices: dict) -> list[dict]:
    """On-chain getProgramAccounts + byte-parser, enriquecido con /klend/loans."""
    import base64

    OWNER_OFFSET = 64
    query_params = [
        KAMINO_LENDING_PROGRAM,
        {"encoding": "base64",
         "filters": [{"memcmp": {"offset": OWNER_OFFSET, "bytes": wallet}}]},
    ]
    result = _solana_rpc("getProgramAccounts", query_params)
    if result is None:
        time.sleep(3)
        result = _solana_rpc("getProgramAccounts", query_params)
    if not result:
        print("  Kamino: sin obligaciones on-chain para esta cartera")
        return []

    print("  Kamino on-chain: %d obligacion(es) encontrada(s)" % len(result))
    obligations: list[dict] = []
    for acct in result:
        pubkey      = acct["pubkey"]
        acct_bytes  = base64.b64decode(acct["account"]["data"][0])
        market_b58  = _kamino_b58enc(acct_bytes[32:64])
        market_name = KAMINO_MARKETS.get(market_b58, market_b58[:8] + "...")

        dep_usd, bor_usd, hf, dep_tokens, bor_tokens = _kamino_onchain_parse(acct_bytes, prices)
        print("  Kamino %s (%s): dep=$%.2f bor=$%.2f hf=%s" % (
            pubkey[:8], market_name, dep_usd, bor_usd,
            ("%.3f" % hf) if hf is not None else "n/d"))

        if dep_usd == 0 and bor_usd == 0:
            print("  Kamino %s: obligacion vacia, omitida" % pubkey[:8])
            continue

        obl = {
            "pubkey":        pubkey,
            "market":        market_name,
            "deposited_usd": dep_usd,
            "borrowed_usd":  bor_usd,
            "net_usd":       dep_usd - bor_usd,
            "health_factor": hf,
            "dep_tokens":    dep_tokens,
            "bor_tokens":    bor_tokens,
        }
        _enrich_from_loans_api(obl)
        if not obl.get("_api_ok"):
            # Sin API: el colateral on-chain puede estar congelado → HF no fiable.
            # Mejor HF desconocido que una falsa alarma (o una falsa calma).
            print("  ! Kamino %s: API /klend/loans sin datos — colateral y HF no fiables" % pubkey[:8])
            obl["health_factor"] = None
            obl["_stale"] = True
        obligations.append(obl)
    return obligations


def fetch_kamino(wallet: str, prices: dict | None = None) -> list[dict]:
    """Kamino KLend obligations vía on-chain (getProgramAccounts).
    Los endpoints REST /v2/users/... y /v2/obligations/... devuelven 404
    permanente (verificado 2026-06-11); solo sigue vivo /klend/loans/{pk},
    que usa _enrich_from_loans_api para precios oracle, LTs y deuda real."""
    return _kamino_from_onchain(wallet, prices or {})



# ──────────────────────────────────────────────────────────────────────────────
# HISTORIAL DE DEPOSITOS — Solana on-chain + CoinGecko precios historicos
# ──────────────────────────────────────────────────────────────────────────────
# Ids históricos de CoinGecko: CG_HIST_IDS (pm_config), llega via import *.
_MINT_SYM = {
    "So11111111111111111111111111111111111111112":   "wSOL",
    "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v": "USDC",
    "cbbtcf3aa214zXHbiAZQwf4122FBYbraNdFqgw4iMij":  "cbBTC",
    "27G8MtK7VtTcCHkpASjSDdkWWYfoqT6ggEuKidVJidD4": "JLP",
    "mSoLzYCxHdYgdzU16g5QSh3i5K3z3KZK7ytfqcJm7So":  "mSOL",
    "J1toso1uCk3RLmjorhTtrVwY9HJ7X8V9yYac6Y7kGCPn": "jitoSOL",
    "bSo13r4TkiE4KumL71LsHTPpL2euBYLFx6h9HP3piy1":  "bSOL",
}

_cg_price_cache  = {}

# Pyth Hermes price feed IDs (precio oracle exacto que usa Kamino/AAVE)
_PYTH_FEEDS = {
    # Solana
    "wSOL":    "ef0d8b6fda2ceba41da15d4095d1da392a0d2f8ed0c6c7bc0f4cfac8c280b56d",
    "SOL":     "ef0d8b6fda2ceba41da15d4095d1da392a0d2f8ed0c6c7bc0f4cfac8c280b56d",
    "mSOL":    "c2289a6a43d2ce91c6f55caec370f4acc38a2ed477f58813334c6d03749ff2a4",
    "jitoSOL": "67be9f519b95cf24338801051f9a808eff0a578ccb388db73b7f6fe1de019ffb",
    "bSOL":    "89875379e70f8fbadc17aef315adf3a8d5d160b811435537e03c97e8aac97d9c",
    "JLP":     "c811abc82b4bad1f9bd711a2773ccaa935b03ecef974236942cec5e0eb845a3a",
    # EVM / cross-chain
    "ETH":     "ff61491a931112ddf1bd8147cd1b641375f79f5825126d665480874634fd0ace",
    "WETH":    "ff61491a931112ddf1bd8147cd1b641375f79f5825126d665480874634fd0ace",
    "cbETH":   "15ecddd26d49e1a8f1de9376ebebc03916ede873447c1255d2d5891b92ce5717",
    "wstETH":  "6df640f3b8963d8f8358f791f352b8364513f6ab1cca5ed3f1f7b5448980e01",
    "rETH":    "a0255134973f4fdf2f8f7808354274a3b1ebc6ee438be898d045e8b56ba1fe13",
    "BTC":     "e62df6c8b4a85fe1a67db44dc12de5db330f7ac66b72dc658afedf0f4a415b43",
    "WBTC":    "e62df6c8b4a85fe1a67db44dc12de5db330f7ac66b72dc658afedf0f4a415b43",
    "cbBTC":   "e62df6c8b4a85fe1a67db44dc12de5db330f7ac66b72dc658afedf0f4a415b43",
    "ARB":     "3fa4252848f9f0a1480be62745a4629d9eb1322aebab8a791e344b3b9c1adcf5",
    "LINK":    "8ac0c70fff57e9aefdf5edf44b51d62c2d433653cbb2cf5cc06bb115af04d221",
}
_PYTH_STABLES = {"USDC", "USDC.e", "USDbC", "USDT", "DAI"}

_pyth_price_cache = {}

def _pyth_price_at_ts(sym: str, unix_ts: int) -> float | None:
    """Pyth Hermes: precio histórico al timestamp exacto del bloque.
    Retorna float o None. Devuelve 1.0 directamente para stablecoins."""
    if sym in _PYTH_STABLES:
        return 1.0
    feed = _PYTH_FEEDS.get(sym)
    if not feed:
        return None
    key = (sym, unix_ts)
    if key in _pyth_price_cache:
        return _pyth_price_cache[key]
    url = API_PYTH_PRICE % (unix_ts, feed)
    data = http_get(url, timeout=12)
    px = None
    try:
        p  = data["parsed"][0]["price"]
        px = float(p["price"]) * (10 ** int(p["expo"]))
        if px <= 0:
            px = None
    except Exception as e:
        print("  ! Pyth precio %s@%d: %s" % (sym, unix_ts, e))
    if px:
        _pyth_price_cache[key] = px
    return px


def _cg_price_on_date(sym: str, date_str: str) -> float | None:
    """CoinGecko historical daily price (DD-MM-YYYY format needed by API).
    Returns float or None. Caches results to minimise API calls."""
    cg_id = CG_HIST_IDS.get(sym)
    if not cg_id:
        return None
    key = (cg_id, date_str)
    if key in _cg_price_cache:
        return _cg_price_cache[key]
    parts = date_str.split("-")
    cg_date = "%s-%s-%s" % (parts[2], parts[1], parts[0])
    url = API_CG_COIN_HISTORY % (cg_id, cg_date)
    data = http_get(url, timeout=12)
    price = None
    if data and "market_data" in data:
        price = (data["market_data"].get("current_price") or {}).get("usd")
    if price:   # no cachear fallos (429/timeout): se reintenta en la siguiente llamada
        _cg_price_cache[key] = price
    return price


# Umbral de polvo por token: ignora restos de rent/fees (wSOL) y redondeos.
_DUST_BY_SYM  = {"wSOL": 0.005}
_DUST_DEFAULT = 0.00005


def _tx_net_delta_for_wallet(tx_data: dict, wallet: str, target_sym: str) -> float:
    """Cambio NETO del token objetivo para la wallet en una transacción (unidades UI).

    Negativo = el token salió de la wallet (depósito al protocolo).
    Positivo = el token entró en la wallet (retirada del protocolo).

    Suma los deltas de todas las cuentas SPL del owner para los mints del
    target. Si el target es wSOL añade además el delta de SOL nativo de la
    wallet (compensando la fee de la tx): los depósitos hechos con SOL nativo
    envuelven el SOL en una ATA temporal creada y cerrada dentro de la misma
    tx, por lo que no aparecen en pre/postTokenBalances.

    Limitación conocida: en txs que también hacen swap del token objetivo
    (loops atómicos borrow→swap→deposit) el neto puede quedar en ~0 y el
    depósito no se detecta.
    """
    if not tx_data:
        return 0.0
    meta = tx_data.get("meta") or {}
    if meta.get("err"):
        return 0.0

    accounts = ((tx_data.get("transaction") or {})
                .get("message") or {}).get("accountKeys") or []

    def acc_key(idx):
        if idx < 0 or idx >= len(accounts):
            return ""
        a = accounts[idx]
        return a if isinstance(a, str) else (a.get("pubkey") or "")

    target_mints = {m for m, s in _MINT_SYM.items() if s == target_sym}

    pre, post = {}, {}
    for src, bucket in ((meta.get("preTokenBalances") or [], pre),
                        (meta.get("postTokenBalances") or [], post)):
        for b in src:
            if b.get("owner") == wallet and b.get("mint") in target_mints:
                k = acc_key(b.get("accountIndex", -1))
                if k:
                    bucket[k] = float((b.get("uiTokenAmount") or {}).get("uiAmount") or 0)

    net = 0.0
    for k in set(pre) | set(post):
        net += post.get(k, 0.0) - pre.get(k, 0.0)

    # SOL nativo: el rent de la ATA temporal se devuelve al cerrarla en la
    # misma tx, así que solo queda el movimiento real (y la fee, compensada).
    if target_sym == "wSOL":
        pre_l  = meta.get("preBalances")  or []
        post_l = meta.get("postBalances") or []
        fee    = meta.get("fee", 0) or 0
        for i in range(min(len(accounts), len(pre_l), len(post_l))):
            if acc_key(i) == wallet:
                d = post_l[i] - pre_l[i]
                if i == 0:
                    d += fee   # la wallet paga la fee de la tx; no es depósito
                net += d / 1e9
                break
    return net


def _fetch_history_for_obligation(oblig_pk: str, wallet: str, target_sym: str,
                                  max_txs: int = 500) -> list[dict]:
    """Eventos de depósito (amt > 0) y retirada (amt < 0) de una obligación.

    Pagina getSignaturesForAddress hasta max_txs firmas para no perder los
    depósitos más antiguos en cuentas con muchas transacciones."""
    sigs: list[dict] = []
    before = None
    while len(sigs) < max_txs:
        page_size = min(1000, max_txs - len(sigs))
        params: list = [oblig_pk, {"limit": page_size, "commitment": "confirmed"}]
        if before:
            params[1]["before"] = before
        page = _solana_rpc("getSignaturesForAddress", params) or []
        if not page:
            break
        sigs.extend(page)
        if len(page) < page_size:
            break
        before = page[-1].get("signature")

    dust   = _DUST_BY_SYM.get(target_sym, _DUST_DEFAULT)
    events = []
    for sig_info in sigs:
        sig        = sig_info.get("signature", "")
        block_time = sig_info.get("blockTime")
        if not sig or not block_time or sig_info.get("err"):
            continue

        tx  = _solana_rpc("getTransaction",
                          [sig, {"encoding": "jsonParsed",
                                 "maxSupportedTransactionVersion": 0}])
        net = _tx_net_delta_for_wallet(tx, wallet, target_sym)
        if abs(net) > dust:
            date_s = datetime.datetime.fromtimestamp(
                block_time, tz=datetime.timezone.utc).strftime("%Y-%m-%d")
            # signo invertido: salida de la wallet (net<0) = depósito (amt>0)
            events.append({"date": date_s, "amt": -net, "block_time": block_time})
        time.sleep(0.35)    # respect rate limits

    return sorted(events, key=lambda x: x["block_time"])


def _fetch_history_wallet_scan(wallet: str, target_sym: str, max_txs: int = 150) -> list[dict]:
    """Fallback: scan recent wallet transactions for deposits of target_sym.
    Used for Jupiter Lend positions where we lack the on-chain obligation PK."""
    sigs = _solana_rpc("getSignaturesForAddress",
                       [wallet, {"limit": max_txs, "commitment": "confirmed"}])
    if not sigs:
        return []

    dust   = _DUST_BY_SYM.get(target_sym, _DUST_DEFAULT)
    events = []
    for sig_info in sigs:
        sig        = sig_info.get("signature", "")
        block_time = sig_info.get("blockTime")
        if not sig or not block_time or sig_info.get("err"):
            continue

        tx = _solana_rpc("getTransaction",
                         [sig, {"encoding": "jsonParsed",
                                "maxSupportedTransactionVersion": 0}])
        if not tx:
            time.sleep(0.08)
            continue

        # Only process if KLend program is involved
        accs = (((tx.get("transaction") or {}).get("message") or {})
                .get("accountKeys") or [])
        keys = [a if isinstance(a, str) else (a.get("pubkey") or "") for a in accs]
        if KAMINO_LENDING_PROGRAM not in keys:
            time.sleep(0.1)
            continue

        net = _tx_net_delta_for_wallet(tx, wallet, target_sym)
        if abs(net) > dust:
            date_s = datetime.datetime.fromtimestamp(
                block_time, tz=datetime.timezone.utc).strftime("%Y-%m-%d")
            events.append({"date": date_s, "amt": -net, "block_time": block_time})
        time.sleep(0.35)

    return sorted(events, key=lambda x: x["block_time"])


def _tx_mint_delta(tx_data: dict, wallet: str, mint: str) -> float:
    """Delta neto (unidades UI) de un mint concreto en las cuentas del owner."""
    meta = (tx_data or {}).get("meta") or {}
    if meta.get("err"):
        return 0.0
    pre, post = {}, {}
    for src, bucket in ((meta.get("preTokenBalances") or [], pre),
                        (meta.get("postTokenBalances") or [], post)):
        for b in src:
            if b.get("owner") == wallet and b.get("mint") == mint:
                bucket[b.get("accountIndex")] = float(
                    (b.get("uiTokenAmount") or {}).get("uiAmount") or 0)
    return sum(post.get(i, 0.0) - pre.get(i, 0.0) for i in set(pre) | set(post))


def _position_receipt_mint(oblig_pk: str, wallet: str) -> str | None:
    """Mint del "receipt token" de una posición Jupiter Lend.

    Jupiter Lend no toca la cuenta de la posición en depósitos/retiradas: en
    su lugar acuña/quema un token-recibo (un mint distinto por vault) en la
    wallet del usuario. Se detecta en la tx de creación de la posición como el
    mint desconocido cuyo saldo del owner aumentó.

    Devuelve None para obligaciones Kamino clásicas (muchas txs propias y sin
    receipt token al usuario) — esas se escanean de forma dirigida."""
    sigs = _solana_rpc("getSignaturesForAddress", [oblig_pk, {"limit": 25}]) or []
    sigs = [s for s in sigs if s.get("blockTime") and not s.get("err")]
    if not sigs or len(sigs) > 5:
        return None   # cuenta con actividad propia = obligación Kamino
    creation = sigs[-1]   # la más antigua
    tx = _solana_rpc("getTransaction",
                     [creation.get("signature"), {"encoding": "jsonParsed",
                                                  "maxSupportedTransactionVersion": 0}])
    meta = (tx or {}).get("meta") or {}
    pre, post = {}, {}
    for src, bucket in ((meta.get("preTokenBalances") or [], pre),
                        (meta.get("postTokenBalances") or [], post)):
        for b in src:
            if b.get("owner") == wallet:
                key = (b.get("accountIndex"), b.get("mint"))
                bucket[key] = float((b.get("uiTokenAmount") or {}).get("uiAmount") or 0)
    deltas: dict[str, float] = {}
    for key in set(pre) | set(post):
        deltas[key[1]] = deltas.get(key[1], 0.0) + post.get(key, 0.0) - pre.get(key, 0.0)
    candidates = [m for m, dv in deltas.items() if dv > 0 and m not in _MINT_SYM]
    return candidates[0] if len(candidates) == 1 else None


def _fetch_wallet_jup_history(wallet: str, jobs: dict, max_txs: int = 3000) -> dict[str, list]:
    """Escaneo único de la wallet para todas las posiciones Jupiter Lend.

    Depósito  = el receipt token de la posición se acuñó en la wallet (delta>0);
    retirada  = se quemó (delta<0). La cantidad se mide con el delta neto del
    token subyacente en esa misma tx (incluye SOL nativo para wSOL).

    jobs: pk -> {"sym": str, "receipt": mint, "since_ts": int}
    Devuelve pk -> [raw_events] con amt>0 depósito / amt<0 retirada."""
    if not jobs:
        return {}
    since_min = min(j["since_ts"] for j in jobs.values())
    out: dict[str, list] = {pk: [] for pk in jobs}

    sigs: list[dict] = []
    before = None
    while len(sigs) < max_txs:
        page_size = min(1000, max_txs - len(sigs))
        params: list = [wallet, {"limit": page_size}]
        if before:
            params[1]["before"] = before
        page = _solana_rpc("getSignaturesForAddress", params) or []
        if not page:
            break
        sigs.extend(page)
        last_bt = next((s.get("blockTime") for s in reversed(page) if s.get("blockTime")), None)
        if (last_bt is not None and last_bt < since_min) or len(page) < page_size:
            break
        before = page[-1].get("signature")

    print("  [Historial] escaneando %d tx(s) de wallet..." % len(sigs), flush=True)
    for s in sigs:
        bt = s.get("blockTime")
        if not bt or s.get("err") or bt < since_min:
            continue
        tx = _solana_rpc("getTransaction",
                         [s.get("signature"), {"encoding": "jsonParsed",
                                               "maxSupportedTransactionVersion": 0}])
        time.sleep(0.25)
        if not tx:
            continue
        for pk, job in jobs.items():
            if bt < job["since_ts"]:
                continue
            rdelta = _tx_mint_delta(tx, wallet, job["receipt"])
            if abs(rdelta) <= 1e-9:
                continue
            sym  = job["sym"]
            dust = _DUST_BY_SYM.get(sym, _DUST_DEFAULT)
            net  = _tx_net_delta_for_wallet(tx, wallet, sym)
            valid = (rdelta > 0 and -net > dust) or (rdelta < 0 and net > dust)
            if valid:
                date_s = datetime.datetime.fromtimestamp(
                    bt, tz=datetime.timezone.utc).strftime("%Y-%m-%d")
                out[pk].append({"date": date_s, "amt": -net, "block_time": bt})
            elif rdelta > 0:
                # receipt acuñado sin salida medible del subyacente (p.ej.
                # depósito vía swap atómico) — no se puede valorar, se omite
                print("  ! [%s] deposito via swap no medible (tx %s) — omitido"
                      % (pk[:8], s.get("signature", "")[:8]))
    for pk in out:
        out[pk].sort(key=lambda x: x["block_time"])
    return out


def build_deposit_history(wallet: str, pstate: dict) -> None:
    """One-time fetch of deposit history for all lending positions.
    Only runs for entries where dep_history_fetched is not True.
    Enriches dep_events with Pyth Hermes prices (fallback CoinGecko).
    """
    entries = pstate.get("kamino_entries") or {}
    to_process = {pk: e for pk, e in entries.items()
                  if not e.get("dep_history_fetched")}
    if not to_process:
        return

    print("\n  [Historial] Obteniendo historial de depositos on-chain...")

    jup_jobs: dict[str, dict] = {}

    for pk, entry in to_process.items():
        sym = _canon_sym(entry.get("dep_token_sym", "?"))  # normalize SOL -> wSOL
        if sym == "?":
            entry["dep_history_fetched"] = True
            continue

        print("  [Historial] %s (%s)..." % (pk[:10], sym), end=" ", flush=True)

        if not pk.startswith("jup_"):
            receipt = entry.get("receipt_mint") or _position_receipt_mint(pk, wallet)
            if receipt:
                # Posición Jupiter Lend: los depósitos no tocan la cuenta de
                # la posición — se detectan vía receipt token en la wallet.
                entry["receipt_mint"] = receipt
                since = entry.get("created_at") or entry.get("first_seen") or ""
                try:
                    since_ts = int(datetime.datetime.strptime(since, "%Y-%m-%d")
                                   .replace(tzinfo=datetime.timezone.utc)
                                   .timestamp()) - 2 * 86400
                except ValueError:
                    since_ts = int(time.time()) - 365 * 86400
                jup_jobs[pk] = {"sym": sym, "receipt": receipt, "since_ts": since_ts}
                print("Jupiter Lend (receipt %s..) — escaneo de wallet en bloque" % receipt[:6])
                continue
            # Obligación Kamino clásica → scan dirigido a la cuenta
            raw_events = _fetch_history_for_obligation(pk, wallet, sym)
        else:
            # Posición sin pubkey on-chain → wallet-level scan
            raw_events = _fetch_history_wallet_scan(wallet, sym)

        _apply_history_events(entry, sym, raw_events)

    if jup_jobs:
        results = _fetch_wallet_jup_history(wallet, jup_jobs)
        for pk, raw_events in results.items():
            entry = to_process[pk]
            sym   = jup_jobs[pk]["sym"]
            print("  [Historial] %s (%s)..." % (pk[:10], sym), end=" ", flush=True)
            _apply_history_events(entry, sym, raw_events)

    print("  [Historial] Completo.")


def _apply_history_events(entry: dict, sym: str, raw_events: list[dict]) -> None:
    """Enriquece y guarda los eventos crudos de una posición en orden cronológico:
      depósitos (amt>0)  → precio Pyth al timestamp del bloque (fallback CG)
      retiradas (amt<0)  → valoradas al coste medio acumulado en ese momento
        (método de coste medio: reducen la posición sin alterar el ∅ del resto)
    """
    if not raw_events:
        print("sin datos on-chain (se reintentara)")
        return

    enriched: list[dict] = []
    tot_amt = tot_usd = 0.0
    _cg_cache_date = None   # evitar llamadas CG duplicadas por misma fecha
    _cg_cache_px   = None
    for ev in raw_events:
        amt = float(ev["amt"])
        if amt < 0:
            w = min(-amt, tot_amt)   # no retirar más de lo registrado
            if w <= 0 or tot_amt <= 0:
                continue   # retirada sin depósitos previos registrados
            avg_now = tot_usd / tot_amt
            enriched.append({
                "date":     ev["date"],
                "amt":      -w,
                "price":    avg_now,
                "usd":      -w * avg_now,
                "withdraw": True,
            })
            tot_amt -= w
            tot_usd -= w * avg_now
            continue

        px = _pyth_price_at_ts(sym, ev["block_time"])
        if px:
            time.sleep(0.15)
        else:
            # CoinGecko fallback: una llamada por fecha única
            if ev["date"] != _cg_cache_date:
                _cg_cache_px   = _cg_price_on_date(sym, ev["date"])
                _cg_cache_date = ev["date"]
                time.sleep(0.6)
            px = _cg_cache_px

        if not px:
            print("(sin precio %s, evento omitido)" % ev["date"], end=" ")
            continue   # excluir antes de corromper el precio medio

        enriched.append({
            "date":  ev["date"],
            "amt":   amt,
            "price": px,
            "usd":   amt * px,
        })
        tot_amt += amt
        tot_usd += amt * px

    entry["dep_events"]           = enriched
    entry["dep_history_fetched"]  = True
    n_dep = sum(1 for e2 in enriched if e2["amt"] > 0)
    print("%d deposito(s), %d retirada(s)" % (n_dep, len(enriched) - n_dep))

def _recent_ops(account: str, hours: float = 48) -> dict:
    """Operaciones recientes sobre la cuenta de una posición (obligación Kamino
    o cuenta Position de Jupiter Lend): {'user': n, 'liquidation': n}.
    - user: tx firmada por tu wallet sin error.
    - liquidation: tx de un tercero con instrucción de liquidación (Kamino).
    Jupiter Lend liquida a nivel de bóveda y NO deja tx en la posición: una
    bajada de colateral sin operación propia se interpreta como liquidación."""
    out = {"user": 0, "liquidation": 0}
    if not account or account.startswith("jup_") or account == "unknown":
        return out
    cutoff = time.time() - hours * 3600
    sigs = _solana_rpc("getSignaturesForAddress",
                       [account, {"limit": 25, "commitment": "confirmed"}]) or []
    for s in sigs:
        bt = s.get("blockTime")
        if not bt or bt < cutoff:
            break
        if s.get("err"):
            continue
        tx = _solana_rpc("getTransaction",
                         [s.get("signature"), {"encoding": "jsonParsed",
                                               "maxSupportedTransactionVersion": 0}])
        if not tx or (tx.get("meta") or {}).get("err"):
            continue
        keys  = (tx.get("transaction") or {}).get("message", {}).get("accountKeys") or []
        payer = keys[0].get("pubkey") if keys and isinstance(keys[0], dict) else (keys[0] if keys else "")
        logs  = " ".join((tx.get("meta") or {}).get("logMessages") or [])
        if payer == WALLET_SOL:
            out["user"] += 1
        elif "LiquidateObligation" in logs or "iquidat" in logs:
            out["liquidation"] += 1
        time.sleep(0.15)
    return out


def _recent_deposit_onchain(oblig_pk: str, target_sym: str,
                            entry: dict | None = None, hours: int = 48) -> bool:
    """True si hay un depósito real on-chain en las últimas `hours` horas.

    Distingue los top-ups reales del crecimiento del colateral por el interés
    de supply, que acaba superando el umbral TOP_UP_PCT sin que haya habido
    ningún depósito.

    - Kamino clásico: busca salidas del token objetivo en las txs recientes
      de la cuenta de la obligación.
    - Jupiter Lend (entry con receipt_mint) y pubkeys sintéticas (jup_*): los
      depósitos posteriores no dejan rastro verificable (la cuenta de posición
      solo se toca al crearla y el receipt no se re-acuña) → True. El riesgo
      de falso top-up por interés es despreciable porque last_dep_amt se
      actualiza en cada ciclo de 10 min y el interés nunca supera el 1.5%
      entre ciclos."""
    cutoff = time.time() - hours * 3600

    if (entry or {}).get("position_account"):
        # La cuenta Position de Jupiter Lend SÍ registra cada operación del
        # usuario (verificado 2026-10-31): depósito real ⇔ tx propia reciente.
        return _recent_ops(entry["position_account"], hours)["user"] > 0
    if (entry or {}).get("receipt_mint"):
        return True
    if not oblig_pk or oblig_pk == "unknown" or oblig_pk.startswith("jup_"):
        return True
    sigs = _solana_rpc("getSignaturesForAddress",
                       [oblig_pk, {"limit": 25, "commitment": "confirmed"}]) or []
    dust = _DUST_BY_SYM.get(target_sym, _DUST_DEFAULT)
    for s in sigs:
        bt = s.get("blockTime")
        if not bt:
            continue
        if bt < cutoff:
            break   # firmas ordenadas de más reciente a más antigua
        if s.get("err"):
            continue
        tx = _solana_rpc("getTransaction",
                         [s.get("signature"), {"encoding": "jsonParsed",
                                               "maxSupportedTransactionVersion": 0}])
        if -_tx_net_delta_for_wallet(tx, WALLET_SOL, target_sym) > dust:
            return True
        time.sleep(0.2)
    return False


# ── Flujos de capital (depósitos, retiradas y cambios de deuda) ───────────────
def _bor_snapshot(bor_tokens) -> dict:
    """{sym: [cantidad, precio]} de los tokens de deuda."""
    out = {}
    for t in (bor_tokens or []):
        s = t.get("sym") or "?"
        a = float(t.get("amount") or 0)
        px = float(t.get("price") or 0)
        if a <= 0:
            continue
        if s in out:
            out[s][0] += a
        else:
            out[s] = [a, px]
    return out

def _debt_change_usd(last: dict | None, cur: dict) -> float | None:
    """Variación de deuda en USD por cantidades (no por precio)."""
    if last is None:
        return None
    d = 0.0
    for s, (a, px) in cur.items():
        la = float((last.get(s) or [0, 0])[0])
        d += (a - la) * px
    for s, v in last.items():
        if s not in cur:
            d -= float(v[0]) * float(v[1])
    return d

def _days_between(d0: str, d1: str) -> int:
    import datetime as _dt
    try:
        return max((_dt.date.fromisoformat(d1) - _dt.date.fromisoformat(d0)).days, 0)
    except Exception:
        return 0

def _record_flow(events: list, today: str, kind: str, amt: float, price: float,
                 capital_usd: float) -> None:
    """Añade un evento de flujo; si ya hay uno del mismo tipo hoy (creado por
    este mismo mecanismo) lo acumula en vez de descartarlo."""
    if events and events[-1].get("date") == today and events[-1].get("kind") == kind:
        ev = events[-1]
        ev["amt"]         = float(ev.get("amt") or 0) + amt
        ev["usd"]         = float(ev.get("usd") or 0) + amt * price
        ev["capital_usd"] = float(ev.get("capital_usd") or 0) + capital_usd
        if ev["amt"]:
            ev["price"] = ev["usd"] / ev["amt"]
        return
    events.append({"date": today, "kind": kind, "amt": amt, "price": price,
                   "usd": amt * price, "capital_usd": capital_usd})

def _track_flows(e: dict, today: str, amt: float, px: float, sym: str,
                 bor_tokens, supply_apy, borrow_apy, deposit_check=None,
                 label: str = "", TOP_UP_PCT: float = 0.015,
                 withdraw_check=None) -> None:
    """Detecta depósitos, retiradas y préstamos/repagos de una posición y los
    registra en e['dep_events'] con su flujo de capital neto de deuda:
      capital = Δcolateral × precio − Δdeuda
    Así re-apalancar (pedir prestado y depositar) o desapalancar (retirar y
    repagar) no cuentan como aportación/retirada de capital, y una retirada
    queda registrada al coste medio (no altera el precio medio de entrada)."""
    events   = e.setdefault("dep_events", [])
    last_amt = float(e.get("last_dep_amt") or 0)
    gap      = _days_between(e.get("last_update") or today, today)
    # el colateral crece solo por el interés de supply: umbral según el tiempo transcurrido
    thr      = TOP_UP_PCT + float(supply_apy or 0) / 100 * gap / 365
    cur_bor  = _bor_snapshot(bor_tokens)
    debt_usd = sum(a * p for a, p in cur_bor.values())
    dbor     = _debt_change_usd(e.get("last_bor_amts"), cur_bor)
    # descontar el interés esperado de la deuda (no es un préstamo nuevo)
    dbor_net = (dbor - debt_usd * float(borrow_apy or 0) / 100 * gap / 365) if dbor is not None else 0.0
    if dbor is not None and abs(dbor_net) < max(25.0, 0.015 * debt_usd):
        dbor_net = 0.0

    if last_amt > 0 and amt > last_amt * (1.0 + thr):
        delta = amt - last_amt
        if deposit_check is None or deposit_check():
            _record_flow(events, today, "deposit", delta, px, delta * px - dbor_net)
            print("  Depósito [%s] %s +%.4f @ $%.2f (capital %+.2f)"
                  % (label, sym, delta, px, delta * px - dbor_net))
        else:
            print("  ~ [%s] %s +%.4f sin tx de depósito reciente — interés de supply, no registrado"
                  % (label, sym, delta))
    elif last_amt > 0 and amt < last_amt * (1.0 - TOP_UP_PCT):
        delta  = amt - last_amt                        # negativo
        tot_a  = sum(float(x.get("amt") or 0) for x in events)
        tot_u  = sum(float(x.get("usd") or 0) for x in events)
        avg_px = (tot_u / tot_a) if tot_a > 0 else px
        kind   = (withdraw_check() if withdraw_check else None) or "withdraw"
        _record_flow(events, today, kind, delta, avg_px, delta * px - dbor_net)
        events[-1]["market_price"] = px
        if kind == "liquidation":
            print("  !!! LIQUIDACIÓN [%s] %s %.4f @ $%.2f (deuda repagada ~%s)"
                  % (label, sym, delta, px, fmt_usd(max(-dbor_net, 0))))
            if not ALERTS_PAUSED and ALERT_HF:
                send_telegram(
                    "\U0001f6a8 <b>LIQUIDACIÓN detectada</b> en %s\n"
                    "Colateral perdido: %.4f %s (~%s a $%.2f)\n"
                    "Deuda repagada por el liquidador: ~%s\n"
                    "Revisa la posición y su colchón." % (
                        label, -delta, sym, fmt_usd(-delta * px), px, fmt_usd(max(-dbor_net, 0))))
        else:
            print("  Retirada [%s] %s %.4f @ $%.2f (capital %+.2f)"
                  % (label, sym, delta, px, delta * px - dbor_net))
    elif dbor_net:
        # solo cambia la deuda: pedir prestado y sacarlo = retirar capital; repagar = aportarlo
        _record_flow(events, today, "debt", 0.0, 0.0, -dbor_net)
        print("  Deuda [%s] %+.2f USD (capital %+.2f)" % (label, dbor_net, -dbor_net))

    e["last_dep_amt"]  = amt
    e["last_bor_amts"] = cur_bor
    e["last_update"]   = today


def update_lending_entries(pstate: dict, kamino_data: list[dict],
                           jup_lend: list[dict] | None = None) -> None:
    """Track initial entry + top-up events per lending position.

    Stores per-position in pstate['kamino_entries']:
      first_seen, entry_dep_usd, entry_bor_usd, entry_net_usd
      dep_token_sym, last_dep_amt
      dep_events: [{date, amt, price, usd}, ...]   <- weighted avg price source
    """
    import datetime as _dt
    entries = pstate.setdefault("kamino_entries", {})
    today   = _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%d")
    TOP_UP_PCT = 0.015   # 1.5% increase in dep_amt = top-up

    all_pos = list(kamino_data or [])
    for p in list(jup_lend or []):
        all_pos.append(p)

    _migrated_pks = set()   # evitar reutilizar la misma entrada histórica dos veces

    for k in all_pos:
        pk      = k.get("pubkey", "unknown")
        dep_tok = k.get("dep_tokens", [])
        if not dep_tok:
            continue
        if k.get("_stale"):
            # Cantidades derivadas del colateral congelado on-chain: no son reales.
            # Actualizar last_dep_amt con ellas provocaría un "top-up" falso de
            # decenas de SOL en el siguiente ciclo bueno.
            print("  ~ [%s] datos no fiables este ciclo — seguimiento de depósitos omitido" % pk[:8])
            continue
        main = dep_tok[0]
        sym  = _canon_sym(main["sym"])   # normalize SOL -> wSOL, stSOL -> wSOL
        amt  = float(main.get("amount") or 0)
        px   = float(main.get("price")  or 0)
        usd  = float(main.get("usd")    or 0)

        if pk not in entries:
            # Para entradas jup_* nuevas: intentar heredar dep_events de una
            # entrada histórica existente (mismo token, importe ≈5%) para no
            # perder el historial acumulado de depósitos anteriores.
            inherited_events  = []
            inherited_fetched = False
            if pk.startswith("jup_") and amt > 0:
                for old_pk, old_e in entries.items():
                    if old_pk in _migrated_pks:
                        continue
                    if old_e.get("dep_token_sym") != sym:
                        continue
                    old_amt = float(old_e.get("last_dep_amt") or 0)
                    if old_amt > 0 and abs(old_amt - amt) / old_amt < 0.05 and old_e.get("dep_events"):
                        inherited_events  = old_e["dep_events"]
                        inherited_fetched = old_e.get("dep_history_fetched", False)
                        _migrated_pks.add(old_pk)
                        break
            created_at = _fetch_obligation_created_at(pk)
            entries[pk] = {
                "first_seen":         today,
                "created_at":         created_at or today,
                "entry_dep_usd":      k["deposited_usd"],
                "entry_bor_usd":      k["borrowed_usd"],
                "entry_net_usd":      k["net_usd"],
                "dep_token_sym":      sym,
                "last_dep_amt":       amt,
                "dep_events":         inherited_events or [{"date": today, "amt": amt, "price": px, "usd": usd}],
                "dep_history_fetched": inherited_fetched,
                "last_bor_amts":      _bor_snapshot(k.get("bor_tokens")),
                "last_update":        today,
                "position_account":   k.get("position_account"),
            }
        else:
            e = entries[pk]
            # Backfill created_at for entries that predate this feature
            if "created_at" not in e:
                ca = _fetch_obligation_created_at(pk)
                if ca:
                    e["created_at"] = ca
            if k.get("position_account"):
                e["position_account"] = k["position_account"]
            _acct = e.get("position_account") or (pk if not pk.startswith("jup_") else "")
            def _wcheck(_acct=_acct):
                ops = _recent_ops(_acct, 48)
                if ops["liquidation"]:
                    return "liquidation"
                if ops["user"]:
                    return "withdraw"
                # Jupiter Lend liquida sin tx en la posición: bajada sin operación propia
                return "liquidation" if e.get("position_account") else "withdraw"
            _track_flows(e, today, amt, px, sym, k.get("bor_tokens"),
                         k.get("supply_apy"), k.get("borrow_apy"),
                         deposit_check=lambda: _recent_deposit_onchain(pk, sym, e),
                         label=pk[:8], TOP_UP_PCT=TOP_UP_PCT, withdraw_check=_wcheck)

            # Migrate old entries that lack dep_events (or have empty list)
            if not e.get("dep_events"):
                e["dep_events"] = [{"date": e.get("first_seen", today),
                                    "amt": amt, "price": px, "usd": usd}]

            e["dep_token_sym"] = sym
            # Refresh entry USD values only if not yet set
            e.setdefault("entry_dep_usd", k["deposited_usd"])
            e.setdefault("entry_bor_usd", k["borrowed_usd"])
            e.setdefault("entry_net_usd", k["net_usd"])


def apply_entry_overrides(pstate: dict) -> None:
    """Aplica los overrides manuales de precio medio desde entry_overrides.json.

    Formato del fichero (clave → precio medio USD):
      {
        "HutJLKP1BFzs7RgeMGVPbHrghM1tfpB4aCZoQ6LVx3DW": 138.50,
        "Arbitrum/WETH": 2100.0
      }
    Claves: pubkey de la posición (Kamino / Jupiter Lend) o "Chain/SYM" (AAVE).
    Estampa entry["avg_override"], que avg_entry_price usa con prioridad sobre
    el cálculo desde dep_events. Eliminar la clave del fichero revierte al
    cálculo automático en el siguiente ciclo."""
    overrides: dict = {}
    try:
        if os.path.exists(ENTRY_OVERRIDES_FILE):
            with open(ENTRY_OVERRIDES_FILE, encoding="utf-8") as f:
                overrides = json.load(f) or {}
    except (OSError, json.JSONDecodeError, ValueError) as e:
        print("  ! entry_overrides.json ilegible: %s (ignorado)" % e)
        overrides = {}

    def _set(holder: dict, key: str, label: str) -> None:
        ov = overrides.get(key)
        if ov is None:
            holder.pop("avg_override", None)
            return
        try:
            holder["avg_override"] = float(ov)
            print("  ∅ override [%s] = $%.4f (entry_overrides.json)"
                  % (label, float(ov)))
        except (TypeError, ValueError):
            print("  ! entry_overrides.json: valor no numérico para %s — ignorado" % key)
            holder.pop("avg_override", None)

    for pk, entry in (pstate.get("kamino_entries") or {}).items():
        _set(entry, pk, pk[:8])
    for chain, ce in (pstate.get("aave_entries") or {}).items():
        for sym, te in (ce.get("tokens") or {}).items():
            _set(te, "%s/%s" % (chain, sym), "%s/%s" % (chain, sym))


def avg_entry_price(entry: dict) -> float | None:
    """Weighted average entry price from dep_events list.
    Si la posición tiene avg_override (entry_overrides.json), ese valor manda."""
    ov = entry.get("avg_override")
    if ov:
        try:
            return float(ov)
        except (TypeError, ValueError):
            pass
    events    = entry.get("dep_events") or []
    total_amt = sum(float(ev.get("amt")   or 0) for ev in events)
    total_usd = sum(float(ev.get("usd")   or 0) for ev in events)
    if total_amt <= 0:
        return None
    return total_usd / total_amt


def _jup_asset_usd(field):
    """Extrae USD total de un campo que puede ser scalar, lista de tokens, o None."""
    if field is None:
        return 0.0, []
    if isinstance(field, (int, float)):
        return float(field), []
    if isinstance(field, str):
        try: return float(field), []
        except: return 0.0, []
    if isinstance(field, list):
        tokens = []
        total  = 0.0
        for t in field:
            if not isinstance(t, dict): continue
            usd = float(t.get("usdValue") or t.get("value") or t.get("usd")
                        or t.get("amountUsd") or 0)
            total += usd
            sym = (t.get("symbol") or t.get("mint") or "?")[:6]
            amt = float(t.get("amount") or t.get("balance") or t.get("qty") or 0)
            px  = float(t.get("price") or (usd / amt if amt else 0))
            tokens.append({"sym": sym, "amount": amt, "price": px, "usd": usd})
        return total, tokens
    return 0.0, []

def _jup_assets_from_array(assets, kind):
    """Extrae USD y tokens de un array [{type:'supplied'|'borrowed', ...}]."""
    total, tokens = 0.0, []
    for a in (assets or []):
        if not isinstance(a, dict): continue
        atype = (a.get("type") or a.get("side") or "").lower()
        if kind not in atype: continue
        usd = float(a.get("usdValue") or a.get("value") or a.get("usd")
                    or a.get("amountUsd") or 0)
        total += usd
        sym = (a.get("symbol") or a.get("mint") or "?")[:6]
        amt = float(a.get("amount") or a.get("balance") or 0)
        px  = float(a.get("price") or (usd / amt if amt else 0))
        tokens.append({"sym": sym, "amount": amt, "price": px, "usd": usd})
    return total, tokens

JUP_MINT_SYM = {
    "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v": "USDC",
    "So11111111111111111111111111111111111111112":   "wSOL",
    "cbbtcf3aa214zXHbiAZQwf4122FBYbraNdFqgw4iMij":  "cbBTC",
    "27G8MtK7VtTcCHkpASjSDdkWWYfoqT6ggEuKidVJidD4": "JLP",
    "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB":  "USDT",
    "mSoLzYCxHdYgdzU16g5QSh3i5K3z3KZK7ytfqcJm7So":  "mSOL",
    "J1toso1uCk3RLmjorhTtrVwY9HJ7X8V9yYac6Y7kGCPn": "jitoSOL",
    "bSo13r4TkiE4KumL71LsHTPpL2euBYLFx6h9HP3piy1":  "bSOL",
}

def _jup_sym(address, token_info):
    if address in JUP_MINT_SYM:
        return JUP_MINT_SYM[address]
    ti = token_info.get(address, {})
    sym = ti.get("symbol") or ti.get("name", "")
    return sym[:8] if sym else address[:6] + "..."

def _jup_amt(a) -> float:
    """v2 devuelve amount como {"raw","decimals"}; v1 como número."""
    if isinstance(a, dict):
        try:
            return int(a.get("raw") or 0) / (10 ** int(a.get("decimals") or 0))
        except Exception:
            return 0.0
    return float(a or 0)

def _jup_position_mints(position_accounts: list) -> dict:
    """Cuenta Position de Jupiter Lend -> mint del NFT de la posición (offset 14).
    Mantiene las claves históricas (receipt_mint) de kamino_entries."""
    import base64
    out = {}
    if not position_accounts:
        return out
    _A = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
    def _b58(b):
        n = int.from_bytes(b, "big"); s = ""
        while n:
            n, r = divmod(n, 58); s = _A[r] + s
        return "1" * (len(b) - len(b.lstrip(b"\0"))) + s
    for rpc in (RPC_SOL, "https://api.mainnet-beta.solana.com"):
        try:
            body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "getMultipleAccounts",
                               "params": [position_accounts, {"encoding": "base64"}]}).encode()
            req = urllib.request.Request(rpc, data=body, headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=20) as r:
                vals = json.loads(r.read().decode())["result"]["value"]
            for acc, v in zip(position_accounts, vals):
                if v and v.get("data"):
                    raw = base64.b64decode(v["data"][0])
                    if len(raw) >= 46:
                        out[acc] = _b58(raw[14:46])
            return out
        except Exception as e:
            print("  ! Jupiter: mint de posiciones vía RPC falló (%s)" % e)
    return out

_REWARD_SYM = {
    "KMNo3nJsBXfcpJTVhZcXLW7RmTwTt4GVFE7suUBo9sS": "KMNO",
    "JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN": "JUP",
    "So11111111111111111111111111111111111111112": "SOL",
    "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v": "USDC",
}

def _jup_v2_yield_pct(yields_list, assets) -> float | None:
    """APY medio (en %, positivo) ponderado por USD a partir de supplied/borrowedYields
    de Jupiter Portfolio v2 (lista paralela a los assets: [[{apr, apy}], ...])."""
    if not yields_list:
        return None
    tot_w = tot = 0.0
    for i, ylist in enumerate(yields_list):
        if not ylist or not isinstance(ylist, list):
            continue
        y = ylist[0] if isinstance(ylist[0], dict) else None
        if not y or y.get("apy") is None:
            continue
        w = 1.0
        if assets and i < len(assets) and isinstance(assets[i], dict):
            w = float(assets[i].get("value") or 0) or 1.0
        tot   += abs(float(y["apy"])) * 100 * w
        tot_w += w
    return (tot / tot_w) if tot_w > 0 else None

def _jup_v2_rewards(elements: list) -> list:
    """Recompensas pendientes de reclamar (Kamino farms, Jupiter Lend…) que
    devuelve Jupiter Portfolio v2. Una entrada por token y posición."""
    out = []
    for el in elements or []:
        plat = el.get("platformId") or ""
        if plat == "wallet-tokens":
            continue
        dd = el.get("data") or {}
        for a in (dd.get("rewardAssets") or []):
            if not isinstance(a, dict):
                continue
            ad   = a.get("data") or {}
            amt  = _jup_amt(ad.get("amount"))
            px   = float(ad.get("price") or 0)
            usd  = float(a.get("value") or amt * px)
            if amt <= 0:
                continue
            mint = ad.get("address", "")
            out.append({
                "platform":  "Kamino" if plat == "kamino" else ("Jupiter" if plat.startswith("jupiter") else plat),
                "label":     el.get("name") or el.get("label") or "",
                "sym":       _REWARD_SYM.get(mint, mint[:4] + "…"),
                "amount":    amt, "price": px, "usd": usd,
                "claimable": bool((a.get("attributes") or {}).get("isClaimable", True)),
                "tags":      (a.get("attributes") or {}).get("tags") or [],
                "link":      el.get("link") or "",
            })
    return out

def _jup_v2_kamino(elements: list) -> dict:
    """Vista de Jupiter Portfolio de las obligaciones Kamino (respaldo si la
    API de Kamino falla): {obligation_pubkey: {dep, bor, net}}."""
    out = {}
    for el in elements or []:
        if el.get("platformId") != "kamino" or (el.get("type") or "") != "borrowlend":
            continue
        dd  = el.get("data") or {}
        ref = (el.get("refAddress") or "").split("_", 1)[-1]
        if ref:
            out[ref] = {"dep": float(dd.get("suppliedValue") or 0),
                        "bor": float(dd.get("borrowedValue") or 0),
                        "net": float(dd.get("value") or 0),
                        "supply_apy": _jup_v2_yield_pct(dd.get("suppliedYields"), dd.get("suppliedAssets")),
                        "borrow_apy": _jup_v2_yield_pct(dd.get("borrowedYields"), dd.get("borrowedAssets"))}
    return out

def fetch_jupiter(wallet: str) -> dict:
    """Jupiter Portfolio API v1 -- lending (borrowlend) y perps (leverage).
    Reintenta hasta 3 veces con 5s de espera si la respuesta llega vacía."""
    import time as _time
    url = API_JUP_POSITIONS % wallet
    data = None
    last_err = None
    for attempt in range(1, 4):
        try:
            req = urllib.request.Request(
                url,
                headers={"User-Agent": "portfolio-monitor/1.0", "Accept": "application/json"}
            )
            with urllib.request.urlopen(req, timeout=20) as r:
                data = json.loads(r.read().decode())
            # Retry si elements viene vacío (API ocasionalmente devuelve [] sin error)
            if data and not data.get("elements") and not any(fr.get("elements") for fr in (data.get("fetcherResults") or [])):
                print("  ! Jupiter: elements vacío (intento %d/3)" % attempt)
                last_err = "elements vacío"
                data = None
            else:
                break
        except Exception as e:
            last_err = str(e)
            print("  ! Jupiter Portfolio API (intento %d/3): %s" % (attempt, e))
        if attempt < 3:
            _time.sleep(5)

    if not data:
        return {"lend": [], "perps": [], "rewards": [], "kamino_v2": {},
                "_error": last_err or "sin datos tras 3 intentos"}

    _all_elements = []
    if isinstance(data, dict) and "fetcherResults" in data:
        # API v2: elementos agrupados por fetcher; solo nos interesa Jupiter
        _all_elements = [el for fr in (data.get("fetcherResults") or [])
                         for el in (fr.get("elements") or [])]
        elements = [el for el in _all_elements
                    if (el.get("platformId") or "").startswith("jupiter")]
    else:
        elements = data.get("elements") or (data if isinstance(data, list) else [])
    token_info = data.get("tokenInfo", {}).get("solana", {}) if isinstance(data, dict) else {}
    lend, perps = [], []
    _pos_mints = _jup_position_mints(
        [(el.get("refAddress") or "").split("_", 1)[-1] for el in elements
         if (el.get("type") or "").lower() == "borrowlend" and el.get("refAddress")])

    for el in elements:
        el_type = (el.get("type") or "").lower()
        value   = float(el.get("value") or 0)
        el_data = el.get("data") or {}

        if el_type == "borrowlend":
            supplied = float(el_data.get("suppliedValue") or el_data.get("suppliedUsd") or 0)
            borrowed = float(el_data.get("borrowedValue") or el_data.get("borrowedUsd") or 0)
            net      = value if value else (supplied - borrowed)

            # Jupiter provee healthRatio en escala [0,1] donde 0=liquidación.
            # Conversión a HF estándar (>1): HF = 1 / (1 - healthRatio).
            _hr_raw = el_data.get("healthRatio")
            _hr = None
            hf  = None
            if _hr_raw is not None and borrowed > 0:
                _hr = float(_hr_raw)
                hf = (1.0 / (1.0 - _hr)) if _hr < 1.0 else None

            # Parse supplied and borrowed tokens
            supplied_tokens, borrowed_tokens = [], []
            for sup_asset in (el_data.get("suppliedAssets") or []):
                if not isinstance(sup_asset, dict):
                    continue
                ad = sup_asset.get("data", {})
                sym = _jup_sym(ad.get("address", ""), token_info)
                amt = _jup_amt(ad.get("amount"))
                px  = float(ad.get("price") or 0)
                usd = float(sup_asset.get("value") or amt * px)
                supplied_tokens.append({"sym": sym, "amount": amt, "price": px, "usd": usd})

            for bor_asset in (el_data.get("borrowedAssets") or []):
                if not isinstance(bor_asset, dict):
                    continue
                ad = bor_asset.get("data", {})
                sym = _jup_sym(ad.get("address", ""), token_info)
                amt = _jup_amt(ad.get("amount"))
                px  = float(ad.get("price") or 0)
                usd = float(bor_asset.get("value") or amt * px)
                borrowed_tokens.append({"sym": sym, "amount": amt, "price": px, "usd": usd})

            # Precio de liquidación exacto desde healthRatio y precio del colateral.
            # Derivación: hr = 1 - bor_usd / (col_usd × lt_col)
            # → liq_price = (1 - hr) × cur_price_col (cancelando lt_col)
            liq_price = None
            if (_hr is not None and _hr < 1.0 and borrowed > 0
                    and supplied_tokens and supplied_tokens[0]["price"] > 0):
                liq_price = supplied_tokens[0]["price"] * (1.0 - _hr)

            # Unique pubkey per position: prefer obligation PK from data.ref (same
            # on-chain account that Kamino scan captures), then API address, then
            # synthetic fallback so each position is stable and distinct.
            _ref_acc  = (el.get("refAddress") or "").split("_", 1)[-1]
            _el_addr = (el_data.get("ref") or _pos_mints.get(_ref_acc)
                        or el.get("address") or _ref_acc or "")
            if not _el_addr:
                _raw_sup  = (el_data.get("suppliedAssets") or [{}])[0]
                _sup_mint = (_raw_sup.get("data") or {}).get("address", "")
                _sup_amt  = _jup_amt((_raw_sup.get("data") or {}).get("amount"))
                if _sup_mint:
                    _amt_key  = int(_sup_amt) if _sup_amt >= 1 else round(_sup_amt, 4)
                    _el_addr  = "jup_%s_%s" % (_sup_mint[:8], _amt_key)
            if not _el_addr:
                _el_addr = "jup_%s_%d" % (wallet[:8], len(lend))

            _entry = {
                "position_account": _ref_acc or None,
                "supply_apy": _jup_v2_yield_pct(el_data.get("suppliedYields"), el_data.get("suppliedAssets")),
                "borrow_apy": _jup_v2_yield_pct(el_data.get("borrowedYields"), el_data.get("borrowedAssets")),
                "market": el.get("market", "Jupiter Lend"),
                "pubkey": _el_addr,
                "deposited_usd": supplied,
                "borrowed_usd": borrowed,
                "net_usd": net,
                "health_factor": hf,
                "collateral": supplied,
                "dep_tokens": supplied_tokens,
                "bor_tokens": borrowed_tokens,
            }
            if liq_price is not None:
                _entry["liq_price"] = liq_price
            lend.append(_entry)

        elif el_type == "leverage":
            market = el.get("market", "Jupiter Perps")
            side = (el_data.get("side") or "long").lower()
            size_usd = float(el_data.get("size") or el_data.get("notional") or value or 0)
            collateral = float(el_data.get("collateral") or 0)
            pnl_usd = float(el_data.get("pnl") or el_data.get("unrealizedPnl") or 0)
            leverage = float(el_data.get("leverage") or 1.0)

            perps.append({
                "market": market,
                "side": side,
                "size_usd": size_usd,
                "collateral": collateral,
                "pnl_usd": pnl_usd,
                "leverage": leverage,
            })

    result = {"lend": lend, "perps": perps,
              "rewards": _jup_v2_rewards(_all_elements),
              "kamino_v2": _jup_v2_kamino(_all_elements)}
    if not lend and elements:
        result["_error"] = "sin posiciones lending (%d elem. recibidos, tipos: %s)" % (
            len(elements), ", ".join(sorted({(el.get("type") or "?") for el in elements})))
    return result

def update_aave_entries(pstate: dict, aave_arb: dict | None, aave_base: dict | None) -> None:
    """Guarda snapshot inicial de cada posicion AAVE y tracking per-token
    (entrada, top-ups) igual que update_lending_entries para Kamino/Jupiter."""
    import datetime as _dt
    entries   = pstate.setdefault("aave_entries", {})
    today     = _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%d")
    TOP_UP_PCT = 0.015

    for label, aave in [("Arbitrum", aave_arb), ("Base", aave_base)]:
        if not aave:
            continue
        if label not in entries:
            entries[label] = {
                "first_seen":           today,
                "entry_collateral_usd": aave["collateral_usd"],
                "entry_debt_usd":       aave["debt_usd"],
                "entry_net_usd":        aave["net_usd"],
                "tokens":               {},
            }
        else:
            e = entries[label]
            e.setdefault("first_seen",           today)
            e.setdefault("entry_collateral_usd", aave["collateral_usd"])
            e.setdefault("entry_debt_usd",       aave["debt_usd"])
            e.setdefault("entry_net_usd",        aave["net_usd"])
            e.setdefault("tokens",               {})

        tok_entries = entries[label]["tokens"]
        _ce              = entries[label]
        _chain_cur_bor   = _bor_snapshot(aave.get("bor_tokens"))
        _chain_last_bor  = _ce.get("last_bor_amts")
        _chain_debt_used = False
        for t in (aave.get("dep_tokens") or []):
            sym = t.get("sym", "?")
            amt = float(t.get("amount") or 0)
            px  = float(t.get("price")  or 0)
            usd = float(t.get("usd")    or 0)
            if sym == "?" or amt <= 0:
                continue

            if sym not in tok_entries:
                tok_entries[sym] = {
                    "first_seen":          today,
                    "last_dep_amt":        amt,
                    "dep_events":          [{"date": today, "amt": amt,
                                             "price": px, "usd": usd}],
                    "dep_history_fetched": False,
                }
            else:
                te = tok_entries[sym]
                # La deuda es de toda la cadena: se imputa al primer token cuyo
                # colateral cambie en este ciclo; si ninguno cambia, se registra
                # como evento de deuda de la cadena (más abajo).
                _ev_before = [(x.get("date"), x.get("kind"), x.get("amt")) for x in (te.get("dep_events") or [])]
                if not _chain_debt_used and _chain_last_bor is not None:
                    te["last_bor_amts"] = _chain_last_bor
                    _bt = aave.get("bor_tokens")
                else:
                    te["last_bor_amts"] = None
                    _bt = None
                # solo imputar deuda si este token tiene depósito/retirada
                _last_amt = float(te.get("last_dep_amt") or 0)
                _moves = _last_amt > 0 and (amt > _last_amt * (1.0 + TOP_UP_PCT)
                                            or amt < _last_amt * (1.0 - TOP_UP_PCT))
                if not _moves:
                    te["last_bor_amts"] = None
                    _bt = None
                _track_flows(te, today, amt, px, sym, _bt, t.get("supply_apy"), None,
                             label="AAVE %s/%s" % (label, sym), TOP_UP_PCT=TOP_UP_PCT)
                te.pop("last_bor_amts", None)     # la deuda se guarda a nivel de cadena
                _ev_after = [(x.get("date"), x.get("kind"), x.get("amt")) for x in (te.get("dep_events") or [])]
                if _moves and _bt is not None and _ev_after != _ev_before:
                    _chain_debt_used = True
                if not te.get("dep_events"):
                    te["dep_events"] = [{"date": te.get("first_seen", today),
                                         "amt": amt, "price": px, "usd": usd}]

        # Deuda de la cadena que no se imputó a ningún depósito/retirada
        if not _chain_debt_used and _chain_last_bor is not None:
            _gap  = _days_between(_ce.get("last_update") or today, today)
            _dusd = sum(a * px for a, px in _chain_cur_bor.values())
            _b_apy = None
            _bts = aave.get("bor_tokens") or []
            if _bts and all(t.get("borrow_apy") is not None for t in _bts):
                _b_apy = sum(float(t["usd"]) * t["borrow_apy"] for t in _bts) / max(_dusd, 1e-9)
            _db   = _debt_change_usd(_chain_last_bor, _chain_cur_bor) or 0.0
            _dnet = _db - _dusd * float(_b_apy or 0) / 100 * _gap / 365
            if abs(_dnet) >= max(25.0, 0.015 * _dusd):
                _record_flow(_ce.setdefault("flow_events", []), today, "debt", 0.0, 0.0, -_dnet)
                print("  Deuda AAVE [%s] %+.2f USD (capital %+.2f)" % (label, _dnet, -_dnet))
        _ce["last_bor_amts"] = _chain_cur_bor
        _ce["last_update"]   = today


# AAVE v3 Supply(address indexed reserve, address user,
#                address indexed onBehalfOf, uint256 amount, uint16 indexed referralCode)
# keccak256("Supply(address,address,address,uint256,uint16)") — verificado 2026-10-31
_SUPPLY_SIG     = "0x2b627736bca15cd5381dcf80b0bf11fd197d01a037c52b927a881a10fb73ba61"
_BLOCKS_PER_DAY = {"Arbitrum": 345600, "Base": 43200}


def build_aave_deposit_history(pstate: dict, prices: dict) -> None:
    """One-time scan of AAVE Supply events via eth_getLogs.
    Enriches dep_events per token with Pyth Hermes prices (fallback CoinGecko).
    Only runs for tokens where dep_history_fetched is not True."""

    aave_entries = pstate.get("aave_entries") or {}
    chains = [
        ("Arbitrum", RPC_ARB_LIST,  AAVE_ARB),
        ("Base",     RPC_BASE_LIST, AAVE_BASE),
    ]

    for chain_name, rpc_list, pool_addr in chains:
        entry       = aave_entries.get(chain_name, {})
        tok_entries = entry.get("tokens", {})

        if not any(not te.get("dep_history_fetched") for te in tok_entries.values()):
            continue

        # ── Find working RPC + current block ────────────────────────────────────
        rpc_url, current_block = None, None
        for rpc in rpc_list:
            blk_hex = evm_rpc(rpc, "eth_blockNumber", [])
            if blk_hex:
                rpc_url, current_block = rpc, int(blk_hex, 16)
                break
        if not rpc_url:
            print("  ! AAVE historial %s: sin RPC disponible" % chain_name)
            continue

        bpd         = _BLOCKS_PER_DAY.get(chain_name, 100000)
        start_block = max(0, current_block - bpd * 500)   # ~500 días atrás
        print("\n  [AAVE historial %s] Escaneando ~%dM bloques (RPC: %s)..."
              % (chain_name, (current_block - start_block) // 1_000_000, rpc_url))

        # onBehalfOf = topic[2]
        wallet_topic = "0x" + "0" * 24 + WALLET_EVM[2:].lower()

        # ── eth_getLogs con chunk adaptativo ────────────────────────────────────
        chunk, blk, all_logs, errors = 100000, start_block, [], 0
        while blk <= current_block:
            to_blk = min(blk + chunk - 1, current_block)
            result = evm_rpc(rpc_url, "eth_getLogs", [{
                "fromBlock": hex(blk),
                "toBlock":   hex(to_blk),
                "address":   pool_addr,
                "topics":    [_SUPPLY_SIG, None, wallet_topic],
            }])
            if result is None:
                if chunk > 5000:
                    chunk //= 2
                    print("  AAVE getLogs: reduciendo chunk a %d" % chunk)
                    continue
                errors += 1
                if errors > 10:
                    print("  ! AAVE historial %s: demasiados errores, abortando" % chain_name)
                    break
                blk = to_blk + 1
            else:
                all_logs.extend(result)
                blk = to_blk + 1
            time.sleep(0.05)

        print("  [AAVE historial %s] %d Supply event(s)" % (chain_name, len(all_logs)))
        if not all_logs:
            for sym in tok_entries:
                tok_entries[sym]["dep_history_fetched"] = True
            continue

        # ── Parsear eventos → agrupar por token ─────────────────────────────────
        events_by_sym = {}
        ts_cache      = {}
        for log in all_logs:
            try:
                reserve_addr = ("0x" + log["topics"][1][-40:]).lower()
                amount_raw   = int(log["data"][2:][64:128], 16)
                block_num    = int(log["blockNumber"], 16)

                info = _AAVE_TOKEN_INFO.get(reserve_addr)
                if not info:
                    continue
                sym, decimals = info
                amount = amount_raw / (10 ** decimals)
                if amount < 10 ** (-decimals + 1):
                    continue

                if block_num not in ts_cache:
                    blk_data = evm_rpc(rpc_url, "eth_getBlockByNumber",
                                       [hex(block_num), False])
                    ts_cache[block_num] = (int(blk_data["timestamp"], 16)
                                           if blk_data else None)
                    time.sleep(0.08)
                ts = ts_cache[block_num]
                if ts is None:
                    continue

                date_s = datetime.datetime.fromtimestamp(
                    ts, tz=datetime.timezone.utc).strftime("%Y-%m-%d")
                events_by_sym.setdefault(sym, []).append(
                    {"date": date_s, "amt": amount, "block_time": ts})
            except Exception as e:
                print("  ! parse Supply log: %s" % e)

        # ── Enriquecer con precios Pyth Hermes; fallback CoinGecko (nunca el actual) ─
        _incomplete = set()
        for sym, evs in events_by_sym.items():
            evs_sorted = sorted(evs, key=lambda x: x["block_time"])
            seen, unique = set(), []
            for ev in evs_sorted:
                # clave por momento exacto del bloque: dos depósitos iguales el
                # mismo día son legítimos (antes se descartaba el segundo)
                k = (ev["block_time"], round(ev["amt"], 9))
                if k not in seen:
                    seen.add(k)
                    unique.append(ev)

            enriched       = []
            _missing       = 0
            _cg_cache_date = None
            _cg_cache_px   = None
            for ev in unique:
                px = _pyth_price_at_ts(sym, ev["block_time"])
                if px:
                    time.sleep(0.15)
                else:
                    # CoinGecko fallback: una llamada por fecha única
                    if ev["date"] != _cg_cache_date:
                        _cg_cache_px   = _cg_price_on_date(sym, ev["date"])
                        _cg_cache_date = ev["date"]
                        time.sleep(0.6)
                    px = _cg_cache_px
                if not px:
                    # Sin precio histórico NO se usa el precio actual (falsearía el
                    # coste medio): se deja el token pendiente y se reintenta.
                    print("(sin precio histórico AAVE %s/%s — se reintentará)" % (sym, ev["date"]),
                          end=" ")
                    _missing += 1
                    continue
                enriched.append({
                    "date":  ev["date"],
                    "amt":   ev["amt"],
                    "price": px,
                    "usd":   ev["amt"] * px,
                })

            if _missing:
                _incomplete.add(sym)
                continue
            if sym in tok_entries and enriched:
                tok_entries[sym]["dep_events"] = enriched
                print("  [AAVE historial %s/%s] %d depósito(s)"
                      % (chain_name, sym, len(enriched)))

        for sym in tok_entries:
            if sym not in _incomplete:
                tok_entries[sym]["dep_history_fetched"] = True
        print("  [AAVE historial %s] Completo." % chain_name)


def fetch_merkl_rewards(wallet_evm: str) -> list:
    """Recompensas por reclamar en Merkl (incluye AAVE Merit) para la wallet EVM
    en Arbitrum, Base y Ethereum. Mismo formato que _jup_v2_rewards. Solo
    devuelve importes pendientes de reclamar de al menos $1."""
    if not wallet_evm:
        return []
    data = http_get("https://api.merkl.xyz/v4/users/%s/rewards?chainId=42161&chainId=8453&chainId=1"
                    % wallet_evm, timeout=20)
    out = []
    for ch in (data or []) if isinstance(data, list) else []:
        cname = (ch.get("chain") or {}).get("name", "")
        for r in ch.get("rewards") or []:
            t   = r.get("token") or {}
            dec = int(t.get("decimals") or 18)
            try:
                unclaimed = (int(r.get("amount") or 0) - int(r.get("claimed") or 0)) / 10 ** dec
            except (TypeError, ValueError):
                continue
            px  = float(t.get("price") or 0)
            usd = unclaimed * px
            if unclaimed <= 0 or usd < 1.0:
                continue
            out.append({"platform": "AAVE Merit (%s)" % cname, "label": "Merkl",
                        "sym": t.get("symbol") or "?", "amount": unclaimed, "price": px,
                        "usd": usd, "claimable": True, "tags": [], "link": "https://app.merkl.xyz"})
    return out
