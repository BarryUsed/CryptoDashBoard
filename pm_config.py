#!/usr/bin/env python3
"""pm_config — Constantes y rutas del portfolio monitor."""
import os

# ── Carga de credenciales desde .env (si existe) ─────────────────────────────
# Las credenciales viven en un archivo .env local (nunca en el código).
# Crea/edita  C:\Users\Rios_Barriuso\Documents\Pools\.env  con:
#   HELIUS_API_KEY=tu-api-key
#   TELEGRAM_TOKEN=tu-token
#   TELEGRAM_CHAT_ID=tu-chat-id
_env_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
if os.path.exists(_env_file):
    with open(_env_file, encoding="utf-8") as _f:
        for _line in _f:
            _line = _line.strip()
            if _line and not _line.startswith("#") and "=" in _line:
                _k, _v = _line.split("=", 1)
                os.environ.setdefault(_k.strip(), _v.strip())

_HELIUS_API_KEY = os.environ.get("HELIUS_API_KEY", "")
if not _HELIUS_API_KEY:
    import warnings
    warnings.warn("HELIUS_API_KEY no configurada. Solana RPC no funcionará.", stacklevel=1)

WALLET_SOL = "G5LANQW2P1L4ezmTP3Z9juqG3PAsZxQtfohv3m4C4QS6"
WALLET_EVM = "0x354EFdBbFAD0544964F2336c9Ccaa0C87e367b94"
RPC_SOL    = "https://mainnet.helius-rpc.com/?api-key=%s" % _HELIUS_API_KEY
# RPCs tried in order — fallback automático si el primero falla
RPC_ARB_LIST  = [
    "https://arbitrum.drpc.org",
    "https://arbitrum-one.public.blastapi.io",
    "https://rpc.ankr.com/arbitrum",
]
RPC_BASE_LIST = [
    "https://base.drpc.org",
    "https://mainnet.base.org",
    "https://rpc.ankr.com/base",
]
# AAVE v3 Pool contracts
AAVE_ARB   = "0x794a61358D6845594F94dc1DB02A252b5b4814aD"
AAVE_BASE  = "0xA238Dd80C259a72e81d7e4664a9801593F98d1c5"
# AAVE v3 ProtocolDataProvider contracts
AAVE_ARB_DATA_PROVIDER  = "0x69FA688f1Dc47d4B5d8029D5a35FB7a548310654"
AAVE_BASE_DATA_PROVIDER = "0x0F43731EB8d45A581f4a36DD74F5f358bc90C73A"
# AAVE v3 AaveOracle contracts (getAssetPrice — selector 0xb3596f07)
AAVE_ARB_ORACLE  = "0xb56c2F0B653B2e0b10C9b928C8580Ac5Df02C7C7"
AAVE_BASE_ORACLE = "0x2Cc0Fc26eD4563A5ce5e8bdcfe1A2878676Ae156"
# Telegram
TELEGRAM_TOKEN   = os.environ.get("TELEGRAM_TOKEN",   "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")
# Umbrales de alerta
HEALTH_FACTOR_WARNING = 2.0   # alerta temprana — riesgo elevado
HEALTH_FACTOR_ALERT   = 1.15  # peligro crítico — liquidación inminente
# Alertas de portfolio global (Telegram, con cooldown)
DRAWDOWN_ALERT_PCT = 10.0   # caída desde máximo histórico que dispara alerta
LTV_ALERT_PCT      = 65.0   # LTV global consolidado considerado riesgo elevado
APY_NEG_DAYS_ALERT = 7      # días seguidos con APY neto negativo que alertan
# Regla de desapalancamiento: si el colchón hasta liquidación de una posición
# cae bajo MIN, repagar deuda hasta devolverlo a TARGET (gestión de cola izda.)
DELEVERAGE_BUFFER_MIN    = 15.0
DELEVERAGE_BUFFER_TARGET = 25.0
# Pausa global de TODO el tráfico Telegram del monitor: alertas (HF, objetivo
# +75%, portfolio, desapalancamiento), alertas de rango de Orca y el resumen
# periódico que se envía en cada ciclo. El dashboard no se ve afectado.
# Poner a False para reactivar — las condiciones que sigan activas volverán a
# avisar una vez con su cooldown normal.
ALERTS_PAUSED = False
# ── Selección granular de alertas (solo aplican si ALERTS_PAUSED = False) ─────
# Activa/desactiva cada tipo por separado. Config actual (elección del usuario):
# SOLO Health Factor crítico y el resumen 1×/día; el resto en pausa.
ALERT_HF               = True    # 1. Health Factor de préstamos (AAVE/Kamino/Jup Lend)
ALERT_HF_CRITICAL_ONLY = False   #    solo crítico (HF < HEALTH_FACTOR_ALERT); ignora el warning (< 2.0)
ALERT_TARGET           = True    # 2. objetivo +75% ROI
ALERT_PORTFOLIO        = True    # 3. drawdown / LTV / APY neto negativo
ALERT_SUMMARY          = True    # 4. resumen periódico del portfolio
SUMMARY_ONCE_PER_DAY   = True    #    enviar el resumen solo 1 vez al día (no en cada corrida)
SUMMARY_PARTIAL_AFTER_HOUR = 20     #    si hay fallos de API se espera a un ciclo limpio hasta esta hora local
ALERT_ORCA             = False   # 5. rango de pools de Orca (su tarea 'vigilante-orca-rango' está además desactivada)
ALERT_DIGEST           = True    # avisos no urgentes (HF < 2.0, drawdown, LTV, APY) agrupados en el resumen diario;
                                 # al momento solo: HF crítico, salida de crítico, desapalancamiento, objetivo y liquidación
# ROI objetivo para alertas y sección Potenciales
ROI_TARGET = 0.75
# Stablecoins — no muestran precio de entrada ni objetivo
STABLES = frozenset({"USDC", "USDC.e", "USDbC", "USDT", "DAI", "LUSD", "sUSD"})

# Anthropic API key para recomendaciones expertas en alertas de pool
ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")

# ── Mapas símbolo → CoinGecko — FUENTE ÚNICA DE VERDAD ───────────────────────
# SYM_TO_CG: ids para el precio ACTUAL (dict `prices` de fetch_prices). Los
# derivados líquidos se aproximan a su activo base (mSOL→solana, WBTC→bitcoin).
# Usar siempre vía pm_utils.cg_price(sym, prices) — no crear copias locales.
SYM_TO_CG = {
    # LSTs con su propio precio (valen más que el activo base: wstETH ≈ 1.2 ETH)
    "SOL": "solana", "wSOL": "solana", "mSOL": "msol", "stSOL": "lido-staked-sol",
    "jitoSOL": "jito-staked-sol", "bSOL": "blazestake-staked-sol",
    "ETH": "ethereum", "WETH": "ethereum", "wstETH": "wrapped-steth",
    "cbETH": "coinbase-wrapped-staked-eth", "rETH": "rocket-pool-eth",
    "BTC": "bitcoin", "cbBTC": "bitcoin", "WBTC": "bitcoin",
    "ORCA": "orca",
    "USDC": "usd-coin", "USDC.e": "usd-coin", "USDbC": "usd-coin",
    "USDT": "tether", "DAI": "dai",
    "ARB": "arbitrum", "LINK": "chainlink",
    "JLP": "jupiter-perpetuals-liquidity-provider-token",
    "JUP": "jupiter-exchange-solana",
}

# CG_HIST_IDS: ids EXACTOS para la API histórica (/coins/{id}/history).
# Aquí cada derivado usa su propio id porque su precio histórico difiere del
# activo base (mSOL ≠ SOL, wstETH ≠ ETH, ...).
CG_HIST_IDS = {
    "SOL": "solana", "wSOL": "solana",
    "mSOL": "msol", "jitoSOL": "jito-staked-sol", "bSOL": "blazestake-staked-sol",
    "ETH": "ethereum", "WETH": "ethereum",
    "cbETH": "coinbase-wrapped-staked-eth", "wstETH": "wrapped-steth",
    "rETH": "rocket-pool-eth",
    "BTC": "bitcoin", "cbBTC": "bitcoin", "WBTC": "bitcoin",
    "ORCA": "orca",
    "USDC": "usd-coin", "USDC.e": "usd-coin", "USDbC": "usd-coin",
    "USDT": "tether", "DAI": "dai",
    "ARB": "arbitrum", "LINK": "chainlink",
    "JLP": "jupiter-perpetuals-liquidity-provider-token",
    "JUP": "jupiter-exchange-solana",
}

# ── Liquidation Thresholds de Kamino / Jupiter Lend (Solana mainnet) ─────────
# Fuente única de verdad — importar desde aquí en pm_fetch y pm_render_sections.
# Solo es FALLBACK: el valor real por posición viene de /klend/loans (liquidationLtv).
# SOL: la API daba 0.75 en 2026-06; el 2026-10-31 devuelve liquidationLtv 0.80 → 0.80. (Solo se usa si falla la API.)
KAMINO_LT = {
    "SOL":     0.80, "wSOL":    0.80,   # 0.80 = umbral real de Kamino Main Market (API /klend/loans, oct-2026)
    "mSOL":    0.75, "stSOL":   0.75, "jitoSOL": 0.75, "bSOL": 0.75,
    "USDC":    0.90, "USDT":    0.85,
    "ETH":     0.78, "BTC":     0.75, "wBTC":    0.75,
    "ORCA":    0.65, "JLP":     0.80,
}

BASE_DIR        = os.path.dirname(os.path.abspath(__file__))
ORCA_STATE_FILE = os.path.join(BASE_DIR, "orca_state.json")
PORTFOLIO_STATE = os.path.join(BASE_DIR, "portfolio_state.json")
DASHBOARD_FILE  = os.path.join(BASE_DIR, "portfolio_dashboard.html")
# Caché en disco de la lista de whirlpools de Orca (pesa varios MB; TTL 1h)
ORCA_WHIRLPOOL_CACHE     = os.path.join(BASE_DIR, "orca_whirlpools_cache.json")
ORCA_WHIRLPOOL_CACHE_TTL = 3600
# Overrides manuales del precio medio de entrada (∅). Formato JSON plano:
#   { "<pubkey posición>": 138.5, "Arbitrum/WETH": 2100.0 }
# Eliminar una clave revierte al cálculo automático en el siguiente ciclo.
ENTRY_OVERRIDES_FILE = os.path.join(BASE_DIR, "entry_overrides.json")

# ── API Endpoints — fuente única de verdad para todas las URLs externas ───────
API_ORCA_WHIRLPOOL_LIST = "https://api.orca.so/v1/whirlpool/list"
# Único endpoint REST de Kamino vivo (los /v2/users y /v2/obligations dan 404
# permanente — verificado 2026-06-11; las obligaciones se leen on-chain).
API_KAMINO_LOANS        = "https://api.kamino.finance/klend/loans/%s"
# v1 apagada por Jupiter (oct-2026: "no healthy upstream"); v2 agrupa por fetcherResults
API_JUP_POSITIONS       = "https://api.jup.ag/portfolio/v2/positions/%s"
API_PYTH_PRICE          = "https://hermes.pyth.network/v2/updates/price/%d?ids[]=%s&parsed=true"
API_CG_COIN_HISTORY     = "https://api.coingecko.com/api/v3/coins/%s/history?date=%s&localization=false"
API_TELEGRAM_SEND       = "https://api.telegram.org/bot%s/sendMessage"

# ── Constantes matemáticas on-chain ──────────────────────────────────────────
Q64      = 2 ** 64          # Orca / Uniswap v3 fixed-point Q64
Q128     = 2 ** 128         # Orca fee growth denominator
SF_DENOM = 2 ** 60          # Kamino scale factor denominator
RAY      = 10 ** 27         # AAVE interest rate unit (1 ray = 1e-27)
SPY      = 365.25 * 24 * 3600  # Segundos por año (para cálculo de APY)
