#!/usr/bin/env python3
"""portfolio_monitor — Orquestador principal del monitor de portfolio."""
import os, sys, subprocess, time

# Consolas Windows cp1252 no pueden codificar algunos caracteres de los logs
# (p.ej. "∅"); un print nunca debe tumbar el monitor.
for _stream in (sys.stdout, sys.stderr):
    if _stream is not None and hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(errors="replace")
        except Exception:
            pass

from pm_config import *
from pm_utils  import (send_telegram, send_telegram_document, defer_telegram,
                       set_alert_header, flush_telegram, fetch_prices, fetch_wallet_tokens, fetch_evm_wallet_tokens,
                       now_utc, fmt_usd, fmt_amount, cg_price)
from pm_fetch  import (load_orca_data, fetch_merkl_rewards, fetch_aave, fetch_aave_multi,
                       fetch_kamino, fetch_jupiter,
                       update_lending_entries, build_deposit_history,
                       update_aave_entries, build_aave_deposit_history,
                       avg_entry_price, apply_entry_overrides)
from pm_state  import load_portfolio_state, save_portfolio_state, update_history
from pm_render import (make_dashboard, check_kamino_alerts, check_aave_alerts,
                       check_target_alerts, check_portfolio_alerts, hf_str,
                       send_daily_summary, portfolio_risk_metrics, build_alert_header,
                       compute_portfolio_apy)

# ── Lock de instancia única ───────────────────────────────────────────────────
# Evita que dos ejecuciones solapadas (ciclo de 10 min + run largo, p.ej. un
# rescan histórico) escriban el estado a la vez. Lock obsoleto a los 30 min.
LOCK_FILE = os.path.join(BASE_DIR, "portfolio_monitor.lock")
LOCK_STALE_SECS = 30 * 60

def _acquire_lock() -> bool:
    try:
        if os.path.exists(LOCK_FILE):
            age = time.time() - os.path.getmtime(LOCK_FILE)
            if age < LOCK_STALE_SECS:
                print("! Otra instancia en ejecución (lock de hace %.0f s) — este ciclo se omite." % age)
                return False
            print("! Lock obsoleto (%.0f min) — se descarta." % (age / 60))
            os.remove(LOCK_FILE)
        fd = os.open(LOCK_FILE, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.write(fd, str(os.getpid()).encode())
        os.close(fd)
        return True
    except FileExistsError:
        print("! Otra instancia acaba de arrancar — este ciclo se omite.")
        return False
    except OSError as e:
        print("! No se pudo crear el lock (%s) — continuando sin lock." % e)
        return True

def _release_lock() -> None:
    try:
        os.remove(LOCK_FILE)
    except OSError:
        pass


def main():
    print("=" * 62)
    print("Portfolio Monitor  |  %s" % now_utc())
    print("=" * 62)

    pstate = load_portfolio_state()
    apply_entry_overrides(pstate)
    # Los avisos que salgan antes de tener la cabecera se retienen hasta entonces
    defer_telegram(True)

    fetch_errors = {}  # protocol -> error message

    # 1. Precios
    print("\n[1/5] Precios de activos...")
    prices = fetch_prices()
    if not prices:
        fetch_errors["Precios"] = "sin datos (CoinGecko y Binance caídos)"
    elif "usd-coin" not in prices:
        # El fallback de Binance solo cubre SOL/ETH/BTC
        fetch_errors["Precios"] = "parciales (fallback Binance: faltan ORCA/ARB/JLP)"
    for sym, px in prices.items():
        print("  %-12s $%s" % (sym, "{:,.2f}".format(px) if px else "—"))

    # 2. Orca — primero actualizar harvests, luego leer estado
    print("\n[2/5] Actualizando Orca (harvests + precios)...")
    _orca_script = os.path.join(BASE_DIR, "orca_monitor.py")
    if os.environ.get("ORCA_DISABLED") == "1":
        # Sin posiciones Orca activas: se omite (descarga ~20 MB de caché por ciclo)
        print("  Orca desactivado (ORCA_DISABLED=1) — usando estado existente")
    elif os.path.exists(_orca_script):
        try:
            _r = subprocess.run([sys.executable, _orca_script], cwd=BASE_DIR,
                                capture_output=True, text=True, timeout=300)
            if _r.returncode != 0:
                print("  ! orca_monitor.py error (código %d):" % _r.returncode)
                for _line in (_r.stderr or "").strip().splitlines()[-5:]:
                    print("    " + _line)
                fetch_errors["Orca"] = "orca_monitor falló (código %d) — datos del ciclo anterior" % _r.returncode
            else:
                print("  orca_monitor.py OK")
        except subprocess.TimeoutExpired:
            print("  ! orca_monitor.py superó los 300s — usando estado existente")
            fetch_errors["Orca"] = "timeout (>300s) — datos del ciclo anterior"
    else:
        print("  ! orca_monitor.py no encontrado — usando estado existente")
    orca_data = load_orca_data()
    n_pos = len(orca_data.get("positions", {}))
    n_cls = len(orca_data.get("closed_positions", {}))
    print("  %d posición(es) activa(s), %d cerrada(s)" % (n_pos, n_cls))

    # 3. Kamino
    print("\n[3/5] Consultando Kamino Finance...")
    kamino_data = fetch_kamino(WALLET_SOL, prices)
    if not kamino_data:
        fetch_errors["Kamino"] = "sin datos"
    print("  %d obligación(es)" % len(kamino_data))
    for k in kamino_data:
        print("  %-20s dep=%-12s bor=%-12s HF=%s"
              % (k["market"], fmt_usd(k["deposited_usd"]),
                 fmt_usd(k["borrowed_usd"]), hf_str(k.get("health_factor"))))

    # 4. Jupiter Perps
    print("\n[4/5] Consultando Jupiter Perps...")
    jup_raw  = fetch_jupiter(WALLET_SOL)
    jup_lend = jup_raw["lend"]
    jup_data = jup_raw["perps"]
    jup_rewards = jup_raw.get("rewards") or []
    try:
        jup_rewards += fetch_merkl_rewards(WALLET_EVM)
    except Exception as _e:
        print("  ! Merkl (AAVE Merit): %s" % _e)
    if jup_raw.get("_error"):
        fetch_errors["Jupiter"] = jup_raw["_error"]
    # Kamino sin API: usar la vista de Jupiter Portfolio para el valor (no el
    # colateral congelado on-chain). El HF queda desconocido este ciclo.
    for _k in kamino_data:
        _v2y = (jup_raw.get("kamino_v2") or {}).get(_k.get("pubkey", "")) or {}
        _k.setdefault("supply_apy", _v2y.get("supply_apy"))
        _k.setdefault("borrow_apy", _v2y.get("borrow_apy"))
    for _k in kamino_data:
        if _k.get("_stale"):
            _v2 = (jup_raw.get("kamino_v2") or {}).get(_k.get("pubkey", ""))
            if _v2 and _v2["dep"] > 0:
                _k["deposited_usd"] = _k["collateral"] = _v2["dep"]
                _k["borrowed_usd"]  = _v2["bor"]
                _k["net_usd"]       = _v2["dep"] - _v2["bor"]
                fetch_errors["Kamino"] = "API de Kamino caída — valores vía Jupiter Portfolio, HF no disponible"
            else:
                fetch_errors["Kamino"] = "API de Kamino caída — colateral posiblemente desactualizado, HF no disponible"
    for _r in jup_rewards:
        print("  Recompensa %-8s %-6s %s = %s%s" % (_r["platform"], _r["sym"], fmt_amount(_r["amount"]),
              fmt_usd(_r["usd"]), "  (reclamable)" if _r["claimable"] else ""))
    print("  Perps: %d posición(es)" % len(jup_data))
    for k in jup_lend:
        hf = k.get("health_factor")
        print("  Lend %-15s dep=%-12s bor=%-12s HF=%s"
              % (k["market"], fmt_usd(k["deposited_usd"]), fmt_usd(k["borrowed_usd"]), hf_str(hf)))
    update_lending_entries(pstate, kamino_data, jup_lend)
    build_deposit_history(WALLET_SOL, pstate)
    # Log ∅ entrada para auditoría de cambios inesperados
    _kam_entries = pstate.get("kamino_entries", {})
    for _k in list(kamino_data or []) + list(jup_lend or []):
        _pk    = _k.get("pubkey", "")
        _entry = _kam_entries.get(_pk, {})
        _avg   = avg_entry_price(_entry)
        if _avg:
            _sym   = _entry.get("dep_token_sym", "?")
            _bors  = _k.get("bor_tokens") or []
            _bsym  = _bors[0].get("sym", "?") if _bors else "?"
            _n_ev  = sum(1 for _ev in (_entry.get("dep_events") or [])
                         if float(_ev.get("amt") or 0) > 0)
            print("  ∅ entrada [%s] %s/%s = $%.2f (%d dep.)"
                  % (_pk[:8], _sym, _bsym, _avg, _n_ev))
    for p in jup_data:
        print("  Perp %-15s %-5s size=%-12s pnl=%s"
              % (p["market"], p["side"], fmt_usd(p["size_usd"]), fmt_usd(p["pnl_usd"])))

    # --- Wallet token breakdown (SOL + EVM) ---
    print("\n  Calculando breakdown de tokens wallet...")
    wallet_tokens_sol = fetch_wallet_tokens(WALLET_SOL, prices)
    wallet_tokens_evm = fetch_evm_wallet_tokens(WALLET_EVM, prices, RPC_ARB_LIST, RPC_BASE_LIST)
    wallet_tokens = wallet_tokens_sol + wallet_tokens_evm
    for t in wallet_tokens_evm:
        print("  EVM %-10s %s @ %s = %s [%s]"
              % (t["sym"], fmt_amount(t["amount"]), fmt_usd(t["price"]), fmt_usd(t["usd"]), t["chain"]))

    # 5. AAVE v3
    print("\n[5/5] Consultando AAVE v3...")
    aave_arb  = fetch_aave_multi(RPC_ARB_LIST,  AAVE_ARB,  WALLET_EVM, "Arbitrum",
                                prices=prices, data_provider=AAVE_ARB_DATA_PROVIDER,
                                oracle_addr=AAVE_ARB_ORACLE)
    aave_base = fetch_aave_multi(RPC_BASE_LIST, AAVE_BASE, WALLET_EVM, "Base",
                                prices=prices, data_provider=AAVE_BASE_DATA_PROVIDER,
                                oracle_addr=AAVE_BASE_ORACLE)
    if aave_arb is None:
        fetch_errors["AAVE Arb"] = "todos los RPCs fallaron"
    if aave_base is None:
        fetch_errors["AAVE Base"] = "todos los RPCs fallaron"
    print("  AAVE Arbitrum   %s" % (fmt_usd(aave_arb["net_usd"])  if aave_arb  else "sin posicion / sin datos"))
    print("  AAVE Base       %s" % (fmt_usd(aave_base["net_usd"]) if aave_base else "sin posicion / sin datos"))

    # -- Track AAVE entry history + scan historial de depósitos (una sola vez) -
    update_aave_entries(pstate, aave_arb, aave_base)
    build_aave_deposit_history(pstate, prices)

    # -- Resumen de totales (consola) ------------------------------------------
    def _orca_val(pos):
        if "cur_value_usd" in pos:
            return float(pos["cur_value_usd"])
        # fallback: estimar con precios actuales (igual que make_dashboard)
        e = pos.get("entry", {})
        amt_a = float(e.get("amount_a") or 0); amt_b = float(e.get("amount_b") or 0)
        est = (amt_a * cg_price(e.get("sym_a", ""), prices)
               + amt_b * cg_price(e.get("sym_b", ""), prices))
        return est if est > 0 else float(e.get("value_usd") or 0)
    orca_total  = sum(_orca_val(pos) for pos in orca_data.get("positions", {}).values())
    kamino_total  = sum(k["net_usd"] for k in kamino_data)
    jup_total     = (sum(k["net_usd"] for k in jup_lend)
                    + sum(p["collateral"] + p["pnl_usd"] for p in jup_data))
    aave_total    = ((aave_arb["net_usd"]  if aave_arb  else 0)
                    + (aave_base["net_usd"] if aave_base else 0))
    loopings_total = kamino_total + jup_total + aave_total
    wallet_total_val = sum(float(t.get("usd", 0)) for t in wallet_tokens)
    grand_total    = orca_total + loopings_total + wallet_total_val
    print("\n%s" % ("-"*62))
    print("  Orca LP:   %s" % fmt_usd(orca_total))
    print("  Loopings:  %s  (Kamino %s  |  Jup %s  |  AAVE %s)"
          % (fmt_usd(loopings_total), fmt_usd(kamino_total),
             fmt_usd(jup_total), fmt_usd(aave_total)))
    print("  Wallets:   %s" % fmt_usd(wallet_total_val))
    print("  TOTAL:     %s" % fmt_usd(grand_total))
    print("%s\n" % ("-"*62))

    # -- Wallet token breakdown -------------------------------------------
    if wallet_tokens:
        for t in wallet_tokens:
            print("  %-10s %s @ %s = %s"
                  % (t["sym"], fmt_amount(t["amount"]), fmt_usd(t["price"]), fmt_usd(t["usd"])))


    # -- Totales para historial (ya calculados arriba) -----------------------
    # Métricas extra del día: desglose por protocolo, riesgo y rendimiento.
    _risk = portfolio_risk_metrics(kamino_data, jup_lend, aave_arb, aave_base)
    _apy  = compute_portfolio_apy(kamino_data, jup_lend, aave_arb, aave_base,
                                  pstate, grand_total)
    _sol  = cg_price("SOL", prices)
    # Un ciclo con algún protocolo caído daría un total incompleto: no se
    # guarda en el historial (Orca no cuenta: usa el estado del ciclo anterior).
    _hist_errors = [p for p in fetch_errors if p != "Orca"]
    if _hist_errors:
        print("  ! Historial no actualizado este ciclo (datos incompletos: %s)" % ", ".join(_hist_errors))
    else:
      update_history(pstate, grand_total, orca_total, loopings_total, extra={
          "kamino": round(kamino_total, 2),
          "jup":    round(jup_total, 2),
          "aave":   round(aave_total, 2),
          "wallet": round(wallet_total_val, 2),
          "ltv":    round(_risk["ltv_pct"], 2) if _risk else None,
          "hf_min": round(_risk["hf_min"], 3) if (_risk and _risk["hf_min"] is not None) else None,
          "apy":    round(_apy["apy"], 2) if _apy else None,
          "sol_px": round(_sol, 2) if _sol else None,
      })

    # Cabecera de todos los mensajes de Telegram (total, precios, HF)
    try:
        _hdr = build_alert_header(grand_total, pstate.get("history", []), kamino_data,
                                  jup_lend, aave_arb, aave_base, prices)
    except Exception as _e:
        print("  ! Cabecera de alertas: %s" % _e)
        _hdr = ""
    set_alert_header(_hdr)
    flush_telegram()
    # Pie del HTML enviado cada hora (caption de Telegram: máx. 1024 caracteres)
    try:
        _cap = _hdr if len(_hdr) <= 1000 else _hdr.split("\n\n")[0]
        with open(os.path.join(BASE_DIR, "alert_header.txt"), "w", encoding="utf-8") as _fh:
            _fh.write(_cap)
    except OSError:
        pass

    # Dashboard después de update_history: la gráfica incluye ya el punto de hoy
    html = make_dashboard(prices, orca_data, kamino_data, jup_lend, jup_data,
                          aave_arb, aave_base, pstate, wallet_tokens,
                          fetch_errors=fetch_errors, rewards=jup_rewards)
    with open(DASHBOARD_FILE, "w", encoding="utf-8") as fh:
        fh.write(html)
    print("  Dashboard: %s" % DASHBOARD_FILE)

    # -- Alertas (selección granular de tipos en pm_config) -------------------
    if ALERTS_PAUSED:
        print("  \U0001f515 Alertas Telegram en pausa (ALERTS_PAUSED=True en pm_config)")
    else:
        if ALERT_HF:
            check_kamino_alerts(pstate, kamino_data, jup_lend)
            check_aave_alerts(pstate, aave_arb, aave_base)
        if ALERT_TARGET:
            check_target_alerts(pstate, kamino_data, jup_lend, aave_arb, aave_base, prices)
        if ALERT_PORTFOLIO:
            check_portfolio_alerts(pstate, pstate.get("history", []), grand_total,
                                   ltv_pct=_risk["ltv_pct"] if _risk else None,
                                   apy=_apy["apy"] if _apy else None,
                                   kamino_data=kamino_data, jup_lend=jup_lend,
                                   aave_arb=aave_arb, aave_base=aave_base)

    # -- Vigilancia cada 15 min mientras haya HF crítico (GitHub Actions) -------
    # El workflow lee vigilancia.flag y activa/desactiva vigilancia.yml (*/15).
    _hf_min = _risk["hf_min"] if (_risk and _risk.get("hf_min") is not None) else None
    _crit   = _hf_min is not None and _hf_min < HEALTH_FACTOR_ALERT
    try:
        with open(os.path.join(BASE_DIR, "vigilancia.flag"), "w") as _fh:
            _fh.write("1" if _crit else "0")
    except OSError:
        pass
    if not ALERTS_PAUSED:
        if _crit and not pstate.get("vigilancia"):
            send_telegram("\U0001f50e Vigilancia activada: HF cr\u00edtico (%.3f). Compruebo cada 15 minutos "
                          "hasta que se recupere." % _hf_min)
        elif not _crit and pstate.get("vigilancia"):
            send_telegram("\u2705 Vigilancia desactivada: ning\u00fan HF cr\u00edtico (m\u00ednimo %s). "
                          "Vuelvo a comprobar cada hora." % (("%.3f" % _hf_min) if _hf_min else "\u2014"))
    pstate["vigilancia"] = _crit

    # -- Resumen del portfolio (1×/día si SUMMARY_ONCE_PER_DAY) ----------------
    if not ALERTS_PAUSED and ALERT_SUMMARY:
        _now_local = now_utc()                 # str "YYYY-MM-DD HH:MM:SS UTC+N"
        _today_str = _now_local[:10]
        _hour      = int(_now_local[11:13])
        # Hora local a partir de la cual se envía el resumen diario (env SUMMARY_HOUR, por defecto 8)
        SUMMARY_HOUR = int(os.environ.get("SUMMARY_HOUR", "8"))
        if not SUMMARY_ONCE_PER_DAY:
            send_daily_summary(pstate, grand_total, pstate.get("history", []), kamino_data, jup_lend,
                               aave_arb, aave_base, prices, orca_data=orca_data,
                               fetch_errors=fetch_errors, rewards=jup_rewards)
        elif pstate.get("last_summary_date") != _today_str and _hour < SUMMARY_HOUR:
            pass   # el resumen diario (con el dashboard adjunto) sale a partir de SUMMARY_HOUR
        elif pstate.get("last_summary_date") != _today_str:
            # Con datos incompletos se espera a un ciclo limpio; a partir de las
            # 20:00 se envía igualmente (marcando qué falló) para no quedarse sin resumen.
            if fetch_errors and _hour < SUMMARY_PARTIAL_AFTER_HOUR:
                print("  Resumen diario aplazado: datos incompletos (%s)" % ", ".join(fetch_errors))
            else:
                _ok = send_daily_summary(pstate, grand_total, pstate.get("history", []), kamino_data,
                                         jup_lend, aave_arb, aave_base, prices, orca_data=orca_data,
                                         fetch_errors=fetch_errors, rewards=jup_rewards)
                if _ok:
                    pstate["last_summary_date"] = _today_str
                    # El dashboard completo, adjunto para abrirlo desde el móvil
                    if send_telegram_document(DASHBOARD_FILE,
                                              "Dashboard %s" % _now_local[:16]):
                        # Aviso al workflow: el HTML ya se envió en este ciclo (evita duplicarlo)
                        with open("dashboard_enviado.flag", "w") as _f:
                            _f.write("1")
                else:
                    print("  ! Resumen diario no entregado — se reintentará en el próximo ciclo")

    save_portfolio_state(pstate)


if __name__ == "__main__":
    if _acquire_lock():
        try:
            main()
        finally:
            flush_telegram()      # nunca perder un aviso retenido, aunque falle algo
            _release_lock()
