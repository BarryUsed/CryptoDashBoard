#!/usr/bin/env python3
"""pm_render_sections — render_kamino, render_aave, render_jupiter, etc."""
from pm_render_base import *
from pm_utils import _tok_color

# ─────────────────────────────────────────────────────────────────────────────
# _make_progress_chip — chip visual de progreso hacia el objetivo +75%
# ─────────────────────────────────────────────────────────────────────────────
def _make_progress_chip(pct):
    """Devuelve un chip HTML inline con barra + etiqueta para mostrar el progreso
    desde precio de entrada hasta objetivo +75%.

    Colores:
      verde  → ≥100% (objetivo superado)
      ámbar  → 75-99% (muy cerca)
      azul   → 0-74% (en camino)
      rojo   → <0% (precio por debajo de entrada)
    """
    cap  = max(0.0, min(100.0, pct))
    if pct >= 100:
        col   = "#34d399"   # verde
        label = "SUPERADO"
    elif pct >= 75:
        col   = "#fbbf24"   # naranja
        label = "%.0f%%" % pct
    elif pct >= 0:
        col   = "#38bdf8"   # azul
        label = "%.0f%%" % pct
    else:
        col   = "#f87171"   # rojo
        label = "%.0f%%" % pct   # e.g. "-35%"

    return (
        "<span style='display:inline-flex;align-items:center;gap:5px;"
        "vertical-align:middle;margin-right:7px;"
        "background:#0a1520;border:1px solid %s;border-radius:20px;"
        "padding:1px 7px 1px 5px'>"
        # barra — borde siempre visible aunque el fill sea 0%%
        "<span style='display:inline-block;background:#111e30;"
        "border:1px solid %s;border-radius:3px;height:6px;width:52px;"
        "overflow:hidden;flex-shrink:0;box-sizing:border-box'>"
        "<span style='display:block;width:%.1f%%;height:100%%;"
        "background:%s;border-radius:2px'></span></span>"
        # etiqueta
        "<span style='font-size:.80em;font-weight:600;color:%s;"
        "font-family:var(--mono);white-space:nowrap'>%s</span>"
        "</span>"
    ) % (col, col, cap, col, col, label)



# ─────────────────────────────────────────────────────────────────────────────
# _avg_badge — fiabilidad del precio medio de entrada (∅)
# ─────────────────────────────────────────────────────────────────────────────
def _liq_badge(evs) -> str:
    """Aviso de liquidaciones registradas en la posición."""
    liqs = [e for e in (evs or []) if e.get("kind") == "liquidation"]
    if not liqs:
        return ""
    amt   = sum(-float(e.get("amt") or 0) for e in liqs)
    est   = any(e.get("estimated") for e in liqs)
    fechas = ", ".join(sorted({e["date"] for e in liqs}))
    return (" <span style='color:#f87171;font-size:.85em;font-weight:600'>&#9888;&nbsp;%d liquidaci%s (&minus;%s)</span>"
            % (len(liqs), "ón" if len(liqs) == 1 else "ones", fmt_amount(amt))
            + tip("Liquidaciones en esta posición: %s" % fechas,
                  "Colateral retirado por liquidadores (deuda repagada con tu colateral + penalización). "
                  "Se descuenta al coste medio, así que no altera el &#8709; de entrada."
                  + (" Cantidad estimada (Jupiter Lend no deja transacción en la posición)." if est else "")))

def _avg_badge(entry_like: dict) -> str:
    """Badge junto al ∅ entrada:
      ✎ manual  → precio fijado en entry_overrides.json
      ⚠ ±N%     → Σ depósitos registrados EXCEDE la cantidad real (>2%):
                  el ∅ pondera depósitos que ya no están — incertidumbre real
      ◦ ±N%     → Σ registrada por DEBAJO de la real (>2%): normalmente interés
                  del colateral acumulado, que no debe entrar en el coste medio
    Mismo criterio en Kamino, Jupiter Lend y AAVE."""
    if entry_like.get("avg_override"):
        return (" <span style='color:#38bdf8;font-size:.85em'>&#9998;&nbsp;manual</span>"
                + tip("Precio medio fijado manualmente en entry_overrides.json",
                      "Elimina la clave del fichero para volver al c&aacute;lculo autom&aacute;tico."))
    evs     = entry_like.get("dep_events") or []
    sum_amt = sum(float(ev.get("amt") or 0) for ev in evs)
    real    = float(entry_like.get("last_dep_amt") or 0)
    liq_html = _liq_badge(evs)
    if sum_amt <= 0 or real <= 0:
        return liq_html
    if entry_like.get("reconciled_onchain") and -2.0 <= (sum_amt - real) / real * 100 <= 0:
        return liq_html
    dev = (sum_amt - real) / real * 100
    if abs(dev) <= 2.0:
        return liq_html
    if dev > 0:
        return liq_html + (" <span style='color:#fbbf24;font-size:.85em'>&#9888;&nbsp;&#177;%.0f%%</span>" % abs(dev)
                + tip("Conciliaci&oacute;n: los dep&oacute;sitos registrados superan la cantidad real depositada",
                      "&#931; eventos = %s vs real = %s (%+.1f%%). El &#8709; pondera dep&oacute;sitos que ya "
                      "no est&aacute;n en la posici&oacute;n (retiradas/redep&oacute;sitos no trazables) — "
                      "tr&aacute;talo con este margen de incertidumbre, o f&iacute;jalo en entry_overrides.json."
                      % (fmt_amount(sum_amt), fmt_amount(real), dev)))
    return liq_html + (" <span style='color:#64748b;font-size:.85em'>&#9702;&nbsp;&#177;%.0f%%</span>" % abs(dev)
            + tip("Conciliaci&oacute;n: la cantidad real supera los dep&oacute;sitos registrados",
                  "&#931; eventos = %s vs real = %s (%+.1f%%). Suele ser inter&eacute;s del colateral "
                  "acumulado, que correctamente NO forma parte del coste medio."
                  % (fmt_amount(sum_amt), fmt_amount(real), dev)))


# ─────────────────────────────────────────────────────────────────────────────
# _hodl_block — Feature 6: HODL comparison per position
# ─────────────────────────────────────────────────────────────────────────────
def _hodl_block(tok_entries, dep_tokens, entry_net, net_usd, colspan=5):
    """Return HTML for a HODL comparison row, or '' if insufficient data.

    Compares:
      - HODL gain: if you had held deposited tokens (total_deposited × current_price - total_cost)
      - Strategy gain: actual delta = net_usd - entry_net

    Uses dep_events to compute total_deposited (may include top-ups).
    """
    if not tok_entries or not dep_tokens:
        return ""

    hodl_cost    = 0.0   # what you paid in USD total
    hodl_cur_val = 0.0   # current value at today's prices
    n_tokens     = 0

    for sym, tok_entry_data in tok_entries.items():
        dep_evs = tok_entry_data.get("dep_events") or []
        if not dep_evs:
            continue
        # Find current price for this token
        cur_t = next((t for t in dep_tokens if t.get("sym") == sym), None)
        if cur_t is None:
            continue
        cur_px = float(cur_t.get("price") or 0)
        if cur_px <= 0:
            continue
        total_dep_amt = sum(float(ev.get("amt") or 0) for ev in dep_evs)
        total_dep_usd = sum(float(ev.get("usd") or 0) for ev in dep_evs)
        if total_dep_amt <= 0 or total_dep_usd <= 0:
            continue
        hodl_cost    += total_dep_usd
        hodl_cur_val += total_dep_amt * cur_px
        n_tokens     += 1

    if n_tokens == 0 or hodl_cost <= 0:
        return ""

    hodl_gain = hodl_cur_val - hodl_cost
    strat_gain = (net_usd - entry_net) if entry_net is not None else None

    hodl_sign  = "+" if hodl_gain >= 0 else ""
    hodl_color = "#34d399" if hodl_gain >= 0 else "#f87171"
    hodl_pct   = hodl_gain / hodl_cost * 100

    parts = [
        "HODL colateral: <span style='color:%s'>%s%s (%.1f%%)</span>"
        % (hodl_color, hodl_sign, fmt_usd(hodl_gain), hodl_pct)
    ]
    if strat_gain is not None:
        diff = strat_gain - hodl_gain
        diff_sign  = "+" if diff >= 0 else ""
        diff_color = "#34d399" if diff >= 0 else "#f87171"
        parts.append(
            "Estrategia vs HODL: <span style='color:%s'>%s%s</span>"
            % (diff_color, diff_sign, fmt_usd(diff))
        )

    return (
        "<tr><td colspan='%d' style='color:#78909c;font-size:.88em;"
        "padding-top:5px;border-top:1px solid #1a3a5c'>"
        "%s %s</td></tr>"
    ) % (colspan, " &nbsp;&#124;&nbsp; ".join(parts),
         tip("HODL = suma(cant. depositada) x precio actual - coste total de entrada. "
             "Estrategia vs HODL = ganancia real de la posicion menos la ganancia que "
             "hubiera dado simplemente mantener los tokens.",
             "Un valor positivo significa que el looping supera al HODL en ese periodo."))


# ─────────────────────────────────────────────────────────────────────────────
# render_kamino — tabla de obligaciones Kamino / Jupiter Lend
# ─────────────────────────────────────────────────────────────────────────────
def _kamino_dep_bor_rows(dep_tokens: list, bor_tokens: list) -> str:
    """Filas HTML para tokens depositados y prestados en una obligación Kamino."""
    html = ""
    for t in dep_tokens:
        sym = t.get("sym", "?")
        html += ("<tr><td><span class='g' style='padding:1px 5px;border-radius:3px;"
                 "font-size:.90em'>DEP</span> %s%s</td>"
                 "<td style='text-align:right'>%s</td>"
                 "<td style='text-align:right'>%s</td></tr>"
                 % (tok_avatar(sym, TOKEN_COLORS.get(sym, "#8899aa")), sym,
                    fmt_amount(t.get("amount", 0)), fmt_usd(t.get("usd", 0))))
    for t in bor_tokens:
        sym = t.get("sym", "?")
        html += ("<tr><td><span class='r' style='padding:1px 5px;border-radius:3px;"
                 "font-size:.90em'>BOR</span> %s%s</td>"
                 "<td style='text-align:right'>%s</td>"
                 "<td style='text-align:right;color:#f87171'>-%s</td></tr>"
                 % (tok_avatar(sym, TOKEN_COLORS.get(sym, "#8899aa")), sym,
                    fmt_amount(t.get("amount", 0)),
                    fmt_usd(t.get("usd", 0)).lstrip("$")))
    return html


def _be_dist_txt(cur_px: float, be_px: float) -> str:
    """Distancia del precio actual al breakeven, expresada sobre el precio actual."""
    if not cur_px or not be_px:
        return "—"
    d = (be_px - cur_px) / cur_px * 100
    if d <= 0:
        return "puede caer %.1f%% hasta breakeven" % (-d)
    return "necesita subir %.1f%%" % d


def _vol_debt_note(k: dict) -> str:
    """Aviso cuando la deuda no es estable (p.ej. cbBTC): los precios de
    breakeven/liquidación en el token del colateral suponen la deuda a su precio actual."""
    vol = sorted({t.get("sym") for t in (k.get("bor_tokens") or [])
                  if t.get("sym") and t.get("sym") not in STABLES})
    return (", con %s a precio actual" % "/".join(vol)) if vol else ""


def _kamino_analytical_rows(k: dict, entry: dict, net_usd: float,
                             bor_usd: float, prices: dict) -> str:
    """Filas analíticas: precio medio entrada, objetivo +75%, breakeven, liquidación e interés.
    Retorna string vacío si no hay suficientes datos de entrada registrados."""
    dep_evs    = entry.get("dep_events", [])
    avg_px_val = avg_entry_price(entry) if dep_evs else None

    avg_row = target_row = breakeven_row = liq_row = interest_row = ""

    if avg_px_val:
        sym_avg     = entry.get("dep_token_sym", "?")
        sym_display = {"wSOL": "SOL"}.get(sym_avg, sym_avg)
        n_evs       = sum(1 for _ev in dep_evs if float(_ev.get("amt") or 0) > 0)
        cnt_str     = " &nbsp;·&nbsp; %d dep." % n_evs if n_evs >= 1 else ""

        # Precio actual: oracle de plataforma > CoinGecko
        _dep_toks_live = k.get("dep_tokens") or []
        _platform_px   = float(_dep_toks_live[0].get("price") or 0) if _dep_toks_live else 0
        _cur_px        = _platform_px if _platform_px > 0 else cg_price(sym_avg, prices or {})
        _cur_px_str    = (
            " &nbsp;·&nbsp; precio actual: <strong style='color:#90caf9'>%s/%s</strong>"
            % (fmt_usd(_cur_px), sym_display)) if _cur_px > 0 else ""

        avg_row = ("<tr><td colspan='3' style='color:#78909c;font-size:.88em;"
                   "padding-top:5px;border-top:1px solid #1a3a5c'>"
                   "&#8709;&nbsp;entrada: <strong style='color:#90caf9'>%s/%s</strong>"
                   " %s%s%s%s</td></tr>") % (
            fmt_usd(avg_px_val), sym_display,
            tip("Precio medio ponderado de todas las entradas registradas",
                "sum(dep_usd) / sum(dep_amt) sobre todos los depositos"),
            _avg_badge(entry),
            cnt_str, _cur_px_str)

        last_dep_amt = float(entry.get("last_dep_amt") or 0)
        borrowed_usd = float(k.get("borrowed_usd", 0))

        if last_dep_amt > 0:
            target_px  = avg_px_val * (1 + ROI_TARGET)
            # Deuda volátil (p.ej. cbBTC) valorada a SU objetivo, no fija en USD
            _debt_tgt, _debt_note = debt_at_target(k.get("bor_tokens"), borrowed_usd)
            estado_obj = last_dep_amt * target_px - _debt_tgt
            entry_net  = invested_usd(entry)
            beneficio  = estado_obj - entry_net if entry_net > 0 else None

            _pct_km     = ((_cur_px - avg_px_val) / (target_px - avg_px_val) * 100
                           ) if (target_px > avg_px_val and _cur_px > 0) else 0.0
            _progbar_km = _make_progress_chip(_pct_km)

            total_dep_tokens = sum(float(ev.get("amt", 0)) for ev in dep_evs)
            tokens_at_close  = max(0.0, last_dep_amt - _debt_tgt / target_px) if target_px > 0 else 0.0
            _entry_bor_sol   = float(entry.get("entry_bor_usd") or 0) / avg_px_val if avg_px_val > 0 else 0.0
            tokens_gained    = tokens_at_close - max(0.0, total_dep_tokens - _entry_bor_sol)

            _b_html = ""
            if beneficio is not None:
                _b_sign  = "+" if beneficio >= 0 else ""
                _b_color = "#52d97f" if beneficio >= 0 else "#f87171"
                _b_html  = (
                    " &nbsp;&#183;&nbsp; ganancia vs entrada: "
                    "<strong style='color:%s'>%s%s</strong> %s"
                ) % (_b_color, _b_sign, fmt_usd(beneficio),
                     tip("Ganancia al cierre = Valor al cierre − capital invertido",
                         "Capital invertido = todo lo que has puesto de tu bolsillo desde la apertura real (colateral aportado − préstamos que te llevaste + repagos con fondos propios), reconstruido operación a operación desde la blockchain y valorado al precio de cada momento. Re-apalancar o desapalancar no cuenta como capital; las liquidaciones tampoco (su pérdida ya está en el neto)."))

            _tok_html = ""
            if total_dep_tokens > 0:
                _t_sign  = "+" if tokens_gained >= 0 else ""
                _t_color = "#52d97f" if tokens_gained >= 0 else "#f87171"
                _tok_html = (
                    " &nbsp;&#183;&nbsp; "
                    "<span style='color:%s;font-weight:600'>%s%s %s</span> %s"
                ) % (_t_color, _t_sign, fmt_amount(tokens_gained), sym_display,
                     tip("Tokens ganados al cierre = tokens netos al cerrar &minus; tokens netos al entrar",
                         "netos al cerrar = depositado &minus; deuda/precio_obj &nbsp;·&nbsp; "
                         "netos al entrar = depositado &minus; deuda_inicial/precio_entrada"))

            target_row = (
                "<tr><td colspan='3' style='color:#78909c;font-size:.88em;padding-top:3px'>"
                "%sObjetivo 75%%: <strong style='color:#52d97f'>%s/%s</strong> %s"
                " &nbsp;&rarr;&nbsp; valor al cierre: <strong style='color:#90caf9'>%s</strong> %s"
                "%s%s</td></tr>"
            ) % (_progbar_km, fmt_usd(target_px), sym_display,
                 tip("Precio objetivo = precio entrada x 1.75 (ROI +75%)"),
                 fmt_usd(estado_obj) + _debt_note,
                 tip("Valor neto al cerrar la posición a precio objetivo",
                     "cant. depositada &times; precio_objetivo &minus; deuda (deudas no estables, a su propio objetivo)"),
                 _tok_html, _b_html)

            # ── Breakeven ─────────────────────────────────────────────────────
            _be_net = invested_usd(entry)
            if _be_net > 0:
                _be_px   = (_be_net + borrowed_usd) / last_dep_amt
                _be_col  = "#34d399" if (_cur_px > 0 and _cur_px >= _be_px) else "#f87171"
                _be_pct  = (_cur_px - _be_px) / _be_px * 100 if _be_px > 0 and _cur_px > 0 else 0
                _be_sign = "+" if _be_pct >= 0 else ""
                _be_gl   = net_usd - _be_net
                _be_gl_sign = "+" if _be_gl >= 0 else ""
                _be_gl_html = (
                    " &nbsp;&#183;&nbsp; <span style='color:%s;font-weight:600'>%s%s</span>"
                ) % (_be_col, _be_gl_sign, fmt_usd(_be_gl))
                breakeven_row = (
                    "<tr><td colspan='3' style='color:#78909c;font-size:.88em;padding-top:2px'>"
                    "Breakeven: <strong style='color:%s'>%s/%s</strong>"
                    " <span style='font-size:.88em;color:%s'>(%s)</span>"
                    "%s %s</td></tr>"
                ) % (_be_col, fmt_usd(_be_px), sym_display,
                     _be_col, _be_dist_txt(_cur_px, _be_px) + _vol_debt_note(k), _be_gl_html,
                     tip("Precio al que recuperas todo el capital invertido",
                         "breakeven = (capital_invertido + deuda_actual) / cant_depositada · "
                         "G/P actual = neto_actual − capital_invertido. Capital invertido = todo lo que has puesto de tu bolsillo desde la apertura real (colateral aportado − préstamos que te llevaste + repagos con fondos propios), reconstruido operación a operación desde la blockchain y valorado al precio de cada momento. Re-apalancar o desapalancar no cuenta como capital; las liquidaciones tampoco (su pérdida ya está en el neto)."))

            # ── Liquidación ───────────────────────────────────────────────────
            _liq_px_api = float(k.get("liq_price") or 0)
            _live_toks  = k.get("dep_tokens") or []
            _live_tok0  = _live_toks[0] if _live_toks else {}
            _dep_amt_lq = float(_live_tok0.get("amount") or 0) or last_dep_amt
            _lt_api     = float(_live_tok0.get("liquidation_ltv") or 0)
            if (sym_avg not in STABLES and sym_avg != "?"
                    and _cur_px > 0 and borrowed_usd > 0
                    and (_liq_px_api > 0 or _dep_amt_lq > 0)):
                if _liq_px_api > 0:
                    liq_px = _liq_px_api
                else:
                    _lt    = _lt_api or KAMINO_LT.get(sym_avg, 0.75)
                    liq_px = borrowed_usd / (_dep_amt_lq * _lt)
                _buf     = _cur_px - liq_px
                _buf_pct = _buf / _cur_px * 100
                _liq_col = ("#34d399" if _buf_pct >= 20 else "#fbbf24" if _buf_pct >= 10 else "#f87171")
                _buf_sign = "" if _buf >= 0 else "&minus;"
                liq_row = (
                    "<tr><td colspan='3' style='color:#78909c;font-size:.88em;padding-top:2px'>"
                    "Liq.: <strong style='color:%s'>%s/%s</strong>"
                    " &nbsp;&#183;&nbsp; "
                    "Colch&oacute;n: <strong style='color:%s'>%.1f%%</strong>"
                    " <span style='font-size:.88em;color:%s'>(%s%s/%s hasta liq.%s)</span>"
                    "%s</td></tr>"
                ) % (
                    _liq_col, fmt_usd(liq_px), sym_display,
                    _liq_col, _buf_pct,
                    _liq_col, _buf_sign, fmt_usd(abs(_buf)), sym_display, _vol_debt_note(k),
                    tip("Precio al que HF&nbsp;=&nbsp;1 y la posici&oacute;n puede ser liquidada",
                        "P_liq&nbsp;=&nbsp;deuda_USD / (cant.&nbsp;tokens &times;&nbsp;umbral_liq)"
                        " &nbsp;&middot;&nbsp; "
                        "Colch&oacute;n&nbsp;= (precio_actual&nbsp;&minus;&nbsp;P_liq) / precio_actual"))

    # ── Interés acumulado (independiente de avg_px_val) ──────────────────────
    entry_bor = float(entry.get("entry_bor_usd") or 0)
    _ei = estimated_interest(bor_usd, k.get("borrow_apy"), entry.get("first_seen", ""))
    if _ei and bor_usd > 0:
        interest, _ei_days = _ei
        interest_row = (
            "<tr><td colspan='3' style='color:#78909c;font-size:.88em;"
            "padding-top:5px;border-top:1px solid #1a3a5c'>"
            "Interés pagado (est.): <span style='color:#f87171'>+%s</span>"
            " <span style='color:#546e7a'>en %d días &middot; deuda al %.2f%% &middot; "
            "colateral rinde %s</span>%s</td></tr>"
        ) % (fmt_usd(interest), _ei_days, float(k.get("borrow_apy") or 0),
             ("%.2f%%" % k["supply_apy"]) if k.get("supply_apy") is not None else "0%",
             tip("Interés estimado desde que empezó el seguimiento (%s) con el tipo actual de la deuda"
                 % entry.get("first_seen", "?"),
                 "Interés = deuda × (1 − (1+APY)^(−días/365)). Tipos de Jupiter Portfolio. "
                 "Antes se calculaba como deuda actual − deuda inicial, que mezclaba préstamos nuevos, "
                 "repagos y cambios de precio de deudas no estables."))
    elif entry_bor > 0 and bor_usd > 0:
        interest = bor_usd - entry_bor
        if abs(interest) > 0.01:
            sign_i  = "+" if interest >= 0 else ""
            color_i = "#f87171" if interest >= 0 else "#34d399"
            interest_row = (
                "<tr><td colspan='3' style='color:#78909c;font-size:.88em;"
                "padding-top:5px;border-top:1px solid #1a3a5c'>"
                "Interés acumulado: <span style='color:%s'>%s%s</span>"
                "%s</td></tr>"
            ) % (color_i, sign_i, fmt_usd(interest),
                 tip("Interés = deuda actual - deuda inicial. "
                     "Positivo = interés pagado (deuda ha crecido)."))

    return avg_row + target_row + breakeven_row + liq_row + interest_row


def _kamino_tok_table(k: dict, entry: dict, net_usd: float,
                      bor_usd: float, prices: dict) -> str:
    """Tabla HTML completa de tokens para una obligación Kamino."""
    dep_tok_rows = _kamino_dep_bor_rows(k.get("dep_tokens", []), k.get("bor_tokens", []))
    if not dep_tok_rows:
        return ""
    analytical = _kamino_analytical_rows(k, entry, net_usd, bor_usd, prices)
    return ("<table class='t' style='margin-top:8px;font-size:.90em'>"
            "<thead><tr><th>Token</th><th style='text-align:right'>Cantidad</th>"
            "<th style='text-align:right'>USD</th></tr></thead>"
            "<tbody>%s%s</tbody></table>") % (dep_tok_rows, analytical)


def render_kamino(kamino_data, pstate_entries=None, prices=None):
    """Genera HTML de la sección Kamino KLend: tabla de obligaciones con HF, ROI, breakeven y liquidación."""
    if not kamino_data:
        return "<p class='nd'>Sin posiciones activas</p>"

    entries = pstate_entries or {}
    rows = ""

    for k in kamino_data:
        pk       = k.get("pubkey", "")
        market   = k.get("market", "?")
        dep_usd  = k.get("deposited_usd", 0)
        bor_usd  = k.get("borrowed_usd",  0)
        net_usd  = k.get("net_usd", dep_usd - bor_usd)
        hf       = k.get("health_factor")
        hf_html  = hf_bar(hf, dep_usd, bor_usd)

        entry      = entries.get(pk, {})
        entry_net  = (invested_usd(entry) if "entry_net_usd" in entry else None)
        open_date  = entry.get("created_at") or entry.get("first_seen", "")

        delta_html = ""
        if entry_net is not None:
            delta   = net_usd - entry_net
            sign    = "+" if delta >= 0 else ""
            cls     = "g" if delta >= 0 else "r"
            roi_pct = delta / abs(entry_net) * 100 if entry_net != 0 else 0
            delta_html = (" <span class='%s' style='font-size:.8em;padding:2px 6px;"
                          "border-radius:4px;margin-left:6px'>%s%s (%.1f%%)</span> %s"
                          % (cls, sign, fmt_usd(delta), roi_pct,
                             tip("Ganancia o pérdida sobre el capital invertido",
                                 "G/P = neto_actual − capital_invertido · % = G/P / capital_invertido. Capital invertido = todo lo que has puesto de tu bolsillo desde la apertura real (colateral aportado − préstamos que te llevaste + repagos con fondos propios), reconstruido operación a operación desde la blockchain y valorado al precio de cada momento. Re-apalancar o desapalancar no cuenta como capital; las liquidaciones tampoco (su pérdida ya está en el neto).")))
        since_html = ("<span style='color:#546e7a;font-size:.88em'> desde %s</span>"
                      % open_date) if open_date else ""

        tok_table  = _kamino_tok_table(k, entry, net_usd, bor_usd, prices or {})

        rows += ("<tr>"
                 "<td><strong>%s</strong>%s</td>"
                 "<td style='text-align:right'>%s</td>"
                 "<td style='text-align:right;color:#f87171'>%s</td>"
                 "<td style='text-align:right'><strong>%s</strong> %s%s</td>"
                 "<td style='text-align:right'>%s</td>"
                 "</tr>"
                 % (market, since_html,
                    fmt_usd(dep_usd), fmt_usd(bor_usd), fmt_usd(net_usd),
                    tip("Valor neto actual = Colateral - Deuda"),
                    delta_html, hf_html))
        if tok_table:
            rows += ("<tr><td colspan='5' style='padding:0 8px 8px 24px'>"
                     "<details open><summary style='cursor:pointer;color:#546e7a;"
                     "font-size:.85em;user-select:none;padding:4px 0'>"
                     "Desglose y an&aacute;lisis</summary>%s</details></td></tr>"
                     % tok_table)

    return ("<table class='t'>"
            "<thead><tr>"
            "<th>Mercado</th>"
            "<th style='text-align:right'>Colateral %s</th>"
            "<th style='text-align:right'>Deuda %s</th>"
            "<th style='text-align:right'>Neto %s</th>"
            "<th style='text-align:right'>Health Factor %s</th>"
            "</tr></thead><tbody>%s</tbody></table>") % (
        tip("Valor USD total depositado como garantia en el protocolo"),
        tip("Valor USD total prestado (deuda activa)"),
        tip("Valor neto = Colateral - Deuda"),
        tip("Salud de la posicion. Por debajo de 1 la posicion puede ser liquidada",
            "La barra muestra el uso del límite de liquidación (100% = liquidación), igual que 'Position Health' en Jupiter. Uso = 1/HF."),
        rows)


# ─────────────────────────────────────────────────────────────────────────────
# render_jupiter — tabla de posiciones Perps
# ─────────────────────────────────────────────────────────────────────────────
def render_jupiter(jup_data):
    """Genera HTML de la sección Jupiter Perps: tabla de posiciones apalancadas."""
    if not jup_data:
        return "<p class='nd'>Sin posiciones activas</p>"

    rows = ""
    for p in jup_data:
        side  = p.get("side", "?").upper()
        cls   = "g" if side == "LONG" else "r"
        pnl   = p.get("pnl_usd", 0)
        pnl_cls = "g" if pnl >= 0 else "r"
        pnl_sign = "+" if pnl >= 0 else ""
        lev  = p.get("leverage", 0)
        rows += ("<tr>"
                 "<td><strong>%s</strong></td>"
                 "<td><span class='%s' style='padding:2px 8px;border-radius:4px'>%s</span></td>"
                 "<td style='text-align:right'>%s</td>"
                 "<td style='text-align:right'>%s</td>"
                 "<td style='text-align:right'><span class='%s' style='padding:2px 6px;"
                 "border-radius:4px'>%s%s</span></td>"
                 "<td style='text-align:right'>%.1fx</td>"
                 "</tr>"
                 % (p.get("market","?"),
                    cls, side,
                    fmt_usd(p.get("size_usd",0)),
                    fmt_usd(p.get("collateral",0)),
                    pnl_cls, pnl_sign, fmt_usd(pnl),
                    lev))

    return ("<table class='t'>"
            "<thead><tr><th>Mercado</th><th>Lado</th>"
            "<th style='text-align:right'>Tamaño</th>"
            "<th style='text-align:right'>Colateral</th>"
            "<th style='text-align:right'>PnL</th>"
            "<th style='text-align:right'>Apalancamiento</th>"
            "</tr></thead><tbody>%s</tbody></table>") % rows


# ─────────────────────────────────────────────────────────────────────────────
# render_aave — sección AAVE por chain (Arbitrum / Base)
# ─────────────────────────────────────────────────────────────────────────────
def _aave_net_apy_card(aave_data: dict, net_usd: float) -> str:
    """Tarjeta HTML con el APY neto del position AAVE. Retorna '' si no hay datos de APY."""
    dep_toks = aave_data.get("dep_tokens") or []
    bor_toks = aave_data.get("bor_tokens") or []
    if not any(t.get("supply_apy") is not None for t in dep_toks) or net_usd <= 0:
        return ""
    sup_earn = sum(float(t.get("usd", 0)) * (t.get("supply_apy") or 0) / 100 for t in dep_toks)
    bor_cost = sum(float(t.get("usd", 0)) * (t.get("borrow_apy") or 0) / 100 for t in bor_toks)
    net_apy  = (sup_earn - bor_cost) / net_usd * 100
    col      = "#34d399" if net_apy >= 0 else "#f87171"
    return (
        "<div style='background:linear-gradient(145deg,#101826,#0d1520);"
        "border:1px solid #1c2d42;border-top:2px solid #818cf8;border-radius:10px;"
        "padding:10px 16px;min-width:120px;box-shadow:0 2px 10px rgba(0,0,0,.25)'>"
        "<div class='lbl'>APY Neto %s</div>"
        "<div class='val' style='font-size:1.2em;color:%s'>%.2f%%</div></div>"
    ) % (tip("APY Neto = (Ganancias supply - Costes borrow) / Capital neto",
             "sum(dep_usd x supply_APY) - sum(bor_usd x borrow_APY) / net_usd"),
         col, net_apy)


def _aave_summary(col_usd: float, deb_usd: float, net_usd: float,
                  hf_html: str, delta_html: str, since_html: str,
                  net_apy_html: str) -> str:
    """Fila de tarjetas resumen AAVE: colateral, deuda, neto, HF, APY."""
    _card = ("background:linear-gradient(145deg,#101826,#0d1520);"
             "border:1px solid #1c2d42;border-radius:10px;padding:10px 16px;"
             "min-width:120px;box-shadow:0 2px 10px rgba(0,0,0,.25)")
    return (
        "<div style='display:flex;gap:10px;flex-wrap:wrap;margin-bottom:14px'>"
        "<div style='%s;border-top:2px solid #0ea5e9'>"
        "<div class='lbl'>Colateral</div><div class='val' style='font-size:1.2em'>%s</div></div>"
        "<div style='%s;border-top:2px solid #f87171'>"
        "<div class='lbl'>Deuda</div><div class='val' style='font-size:1.2em;color:#f87171'>%s</div></div>"
        "<div style='%s;border-top:2px solid #34d399;flex:2'>"
        "<div class='lbl'>Neto%s</div><div class='val' style='font-size:1.2em'>%s%s</div></div>"
        "<div style='%s;border-top:2px solid #fbbf24;min-width:160px'>"
        "<div class='lbl'>Health Factor</div><div style='margin-top:6px'>%s</div></div>"
        "%s</div>"
    ) % (_card, fmt_usd(col_usd),
         _card, fmt_usd(deb_usd),
         _card, since_html, fmt_usd(net_usd), delta_html,
         _card, hf_html,
         net_apy_html)


def _aave_sup_token_rows(t: dict, tok_entry: dict, entry: dict,
                         prices: dict, col_usd: float, deb_usd: float) -> str:
    """Filas analíticas para un token supply de AAVE: entrada, objetivo, breakeven, liquidación."""
    sym         = t.get("sym", "?")
    dep_tok_usd = float(t.get("usd", 0))
    dep_evs     = tok_entry.get("dep_events", [])
    avg_px_val  = avg_entry_price(tok_entry) if dep_evs else None

    # Determinar si se debe mostrar el análisis de entrada
    _first_ev_date    = dep_evs[0]["date"] if dep_evs else ""
    _hist_done        = tok_entry.get("dep_history_fetched", False)
    _is_fresh_snapshot = (not _hist_done and len(dep_evs) == 1
                          and _first_ev_date == tok_entry.get("first_seen", ""))
    if not avg_px_val or avg_px_val <= 0 or sym in STABLES or _is_fresh_snapshot:
        return ""

    rows = ""
    n_evs        = sum(1 for _ev in dep_evs if float(_ev.get("amt") or 0) > 0)
    cnt_str      = " &nbsp;·&nbsp; %d dep." % n_evs if n_evs >= 1 else ""
    _cur_px      = float(t.get("price") or 0) or cg_price(sym, prices or {})
    _cur_px_str  = (
        " &nbsp;·&nbsp; precio actual: <strong style='color:#90caf9'>%s/%s</strong>"
        % (fmt_usd(_cur_px), sym)) if _cur_px > 0 else ""

    rows += ("<tr><td colspan='4' style='color:#78909c;font-size:.88em;"
             "padding-top:5px;border-top:1px solid #1a3a5c'>"
             "&#8709;&nbsp;entrada: <strong style='color:#90caf9'>%s/%s</strong>"
             " %s%s%s%s</td></tr>") % (
        fmt_usd(avg_px_val), sym,
        tip("Precio medio ponderado de todas las entradas registradas",
            "sum(dep_usd) / sum(dep_amt) sobre todos los depositos"),
        _avg_badge(tok_entry),
        cnt_str, _cur_px_str)

    last_dep_amt   = float(tok_entry.get("last_dep_amt") or t.get("amount", 0))
    target_px      = avg_px_val * (1 + ROI_TARGET)
    debt_portion   = (dep_tok_usd / col_usd * deb_usd) if col_usd > 0 else 0
    estado_obj     = last_dep_amt * target_px - debt_portion
    _en_total      = invested_usd(entry)
    _entry_net_tok = (_en_total * dep_tok_usd / col_usd) if (col_usd > 0 and _en_total > 0) else 0
    beneficio      = estado_obj - _entry_net_tok if _entry_net_tok > 0 else None

    total_dep_toks   = sum(float(ev.get("amt", 0)) for ev in dep_evs)
    tokens_at_close  = max(0.0, last_dep_amt - debt_portion / target_px) if target_px > 0 else 0.0
    _entry_debt_usd  = float(entry.get("entry_debt_usd") or 0)
    _entry_bor_tok   = (_entry_debt_usd * dep_tok_usd / col_usd / avg_px_val) if (col_usd > 0 and avg_px_val > 0) else 0.0
    tokens_gained    = tokens_at_close - max(0.0, total_dep_toks - _entry_bor_tok)

    _pct     = ((_cur_px - avg_px_val) / (target_px - avg_px_val) * 100
                ) if (target_px > avg_px_val and _cur_px > 0) else 0.0
    _progbar = _make_progress_chip(_pct)

    _b_html = ""
    if beneficio is not None:
        _b_sign  = "+" if beneficio >= 0 else ""
        _b_color = "#52d97f" if beneficio >= 0 else "#f87171"
        _b_html  = (
            " &nbsp;&#183;&nbsp; ganancia vs entrada: <strong style='color:%s'>%s%s</strong> %s"
        ) % (_b_color, _b_sign, fmt_usd(beneficio),
             tip("Ganancia al cierre = Valor al cierre &minus; capital invertido proporcional",
                 "Capital proporcional = capital invertido de la cadena &times; (col_token / col_total). Capital invertido = todo lo que has puesto de tu bolsillo desde la apertura real (colateral aportado − préstamos que te llevaste + repagos con fondos propios), reconstruido operación a operación desde la blockchain y valorado al precio de cada momento. Re-apalancar o desapalancar no cuenta como capital; las liquidaciones tampoco (su pérdida ya está en el neto)."))

    _tok_html = ""
    if total_dep_toks > 0:
        _t_sign  = "+" if tokens_gained >= 0 else ""
        _t_color = "#52d97f" if tokens_gained >= 0 else "#f87171"
        _tok_html = (
            " &nbsp;&#183;&nbsp; <span style='color:%s;font-weight:600'>%s%s %s</span> %s"
        ) % (_t_color, _t_sign, fmt_amount(tokens_gained), sym,
             tip("Tokens ganados al cierre = tokens netos al cerrar &minus; tokens netos al entrar",
                 "netos al cerrar = depositado &minus; deuda/precio_obj &nbsp;·&nbsp; "
                 "netos al entrar = depositado &minus; deuda_inicial/precio_entrada"))

    rows += (
        "<tr><td colspan='4' style='color:#78909c;font-size:.88em;padding-top:3px'>"
        "%sObjetivo 75%%: <strong style='color:#52d97f'>%s/%s</strong> %s"
        " &nbsp;&rarr;&nbsp; valor al cierre: <strong style='color:#90caf9'>%s</strong> %s"
        "%s%s</td></tr>"
    ) % (_progbar, fmt_usd(target_px), sym,
         tip("Precio objetivo = precio entrada x 1.75 (ROI +75%)"),
         fmt_usd(estado_obj),
         tip("Valor neto al cerrar la posición a precio objetivo",
             "cant. depositada &times; precio_objetivo &minus; deuda proporcional"),
         _tok_html, _b_html)

    # ── Breakeven ─────────────────────────────────────────────────────────────
    # Precio de ESTE token al que la cadena AAVE vuelve a valer lo invertido,
    # manteniendo el resto del colateral y la deuda a sus valores actuales:
    #   amt × P_be + (colateral_resto) − deuda = capital_invertido
    # (antes se prorrateaba la inversión por peso y salía el mismo % en todos
    # los tokens, p.ej. ARB con breakeven $0.16 estando +45%).
    _amt_now = float(t.get("amount") or 0) or last_dep_amt
    if _en_total > 0 and _amt_now > 0:
        _other_col = max(col_usd - dep_tok_usd, 0.0)
        _be_px     = (_en_total + deb_usd - _other_col) / _amt_now
        _be_gl     = (col_usd - deb_usd) - _en_total      # G/P de toda la cadena
        _be_gl_col = "#34d399" if _be_gl >= 0 else "#f87171"
        _be_gl_html = (" &nbsp;&#183;&nbsp; G/P cadena: <span style='color:%s;font-weight:600'>%s%s</span>"
                       % (_be_gl_col, "+" if _be_gl >= 0 else "\u2212", fmt_usd(abs(_be_gl))))
        if _be_px <= 0:
            rows += (
                "<tr><td colspan='4' style='color:#78909c;font-size:.88em;padding-top:2px'>"
                "Breakeven: <strong style='color:#34d399'>no aplica</strong>"
                " <span style='font-size:.88em;color:#546e7a'>(aunque %s cayera a 0, el resto de la "
                "cadena cubre lo invertido)</span>%s %s</td></tr>"
            ) % (sym, _be_gl_html,
                 tip("Precio de %s al que la cadena vuelve a valer lo invertido" % sym,
                     "breakeven = (capital_invertido + deuda − resto_del_colateral) / cantidad. "
                     "Supone el resto de tokens y la deuda a su valor actual."))
        else:
            _be_col = "#34d399" if (_cur_px > 0 and _cur_px >= _be_px) else "#f87171"
            rows += (
                "<tr><td colspan='4' style='color:#78909c;font-size:.88em;padding-top:2px'>"
                "Breakeven: <strong style='color:%s'>%s/%s</strong>"
                " <span style='font-size:.88em;color:%s'>(%s)</span>"
                "%s %s</td></tr>"
            ) % (_be_col, fmt_usd(_be_px), sym, _be_col, _be_dist_txt(_cur_px, _be_px),
                 _be_gl_html,
                 tip("Precio de %s al que la cadena vuelve a valer lo invertido" % sym,
                     "breakeven = (capital_invertido + deuda − resto_del_colateral) / cantidad. "
                     "Supone el resto de tokens y la deuda a su valor actual."))
    return rows


def _aave_tok_table(aave_data: dict, entry: dict, prices: dict,
                    col_usd: float, deb_usd: float) -> str:
    """Tabla HTML completa de tokens para una posición AAVE."""
    dep_tokens  = aave_data.get("dep_tokens", [])
    bor_tokens  = aave_data.get("bor_tokens", [])
    tok_entries = entry.get("tokens", {})
    tok_rows    = ""

    for t in dep_tokens:
        sym      = t.get("sym", "?")
        _sapy    = t.get("supply_apy")
        _sapy_html = (
            " <span style='font-size:.83em;color:#34d399;margin-left:3px'>%.2f%% APY</span>"
            % _sapy) if _sapy is not None else ""
        tok_rows += ("<tr>"
                     "<td><span class='g' style='padding:1px 5px;border-radius:3px;"
                     "font-size:.90em'>SUP</span> <strong>%s</strong>%s</td>"
                     "<td style='text-align:right'>%s</td>"
                     "<td style='text-align:right'>%s</td>"
                     "<td style='text-align:right'>%s</td></tr>"
                     % (sym, _sapy_html,
                        fmt_amount(t.get("amount", 0)),
                        fmt_usd(t.get("price", 0)),
                        fmt_usd(float(t.get("usd", 0)))))
        tok_rows += _aave_sup_token_rows(t, tok_entries.get(sym, {}), entry,
                                         prices, col_usd, deb_usd)

        # Liquidación (siempre visible, no requiere historial).
        # Colateral mixto: el resto del colateral (stables u otros tokens)
        # mantiene su valor y aporta margen; solo cae el precio de este token.
        if sym not in STABLES and deb_usd > 0 and col_usd > 0:
            _cur_liq = float(t.get("price") or 0) or cg_price(sym, prices or {})
            _amt_liq = float(t.get("amount") or 0)
            if _cur_liq > 0 and _amt_liq > 0:
                _lt           = float(aave_data.get("liq_threshold") or 0.75)
                _tok_val      = min(_amt_liq * _cur_liq, col_usd)
                _other_margin = (col_usd - _tok_val) * _lt
                _rem_debt     = deb_usd - _other_margin
                if _rem_debt > 0:
                    liq_px   = _rem_debt / (_amt_liq * _lt)
                    _buf     = _cur_liq - liq_px
                    _buf_pct = _buf / _cur_liq * 100
                    _liq_col = ("#34d399" if _buf_pct >= 20 else "#fbbf24" if _buf_pct >= 10 else "#f87171")
                    _buf_sign = "" if _buf >= 0 else "&minus;"
                    tok_rows += (
                        "<tr><td colspan='4' style='color:#78909c;font-size:.88em;padding-top:2px'>"
                        "Liq.: <strong style='color:%s'>%s/%s</strong>"
                        " &nbsp;&#183;&nbsp; Colch&oacute;n: <strong style='color:%s'>%.1f%%</strong>"
                        " <span style='font-size:.88em;color:%s'>(%s%s/%s hasta liq.)</span>"
                        "%s</td></tr>"
                    ) % (_liq_col, fmt_usd(liq_px), sym,
                         _liq_col, _buf_pct,
                         _liq_col, _buf_sign, fmt_usd(abs(_buf)), sym,
                         tip("Precio al que HF&nbsp;=&nbsp;1 y la posici&oacute;n puede ser liquidada, "
                             "si solo cae este token y el resto del colateral mantiene su valor",
                             "P_liq&nbsp;=&nbsp;(deuda &minus; resto_colateral &times; umbral_liq) / "
                             "(cant.&nbsp;tokens &times;&nbsp;umbral_liq) &nbsp;&middot;&nbsp; "
                             "Colch&oacute;n&nbsp;= (precio_actual&nbsp;&minus;&nbsp;P_liq) / precio_actual"))
                else:
                    tok_rows += (
                        "<tr><td colspan='4' style='color:#78909c;font-size:.88em;padding-top:2px'>"
                        "Liq.: <span style='color:#34d399'>no alcanzable solo con la ca&iacute;da de %s</span>"
                        " <span style='font-size:.88em'>(el resto del colateral cubre la deuda)</span>%s</td></tr>"
                    ) % (sym,
                         tip("El margen del resto del colateral (&times; umbral_liq) supera la deuda total",
                             "Aunque %s cayera a 0, la posici&oacute;n no alcanzar&iacute;a HF&nbsp;=&nbsp;1" % sym))

    for t in bor_tokens:
        _bapy = t.get("borrow_apy")
        _bapy_html = (
            " <span style='font-size:.83em;color:#f87171;margin-left:3px'>%.2f%% APY</span>"
            % _bapy) if _bapy is not None else ""
        tok_rows += ("<tr>"
                     "<td><span class='r' style='padding:1px 5px;border-radius:3px;"
                     "font-size:.90em'>BOR</span> <strong>%s</strong>%s</td>"
                     "<td style='text-align:right;color:#f87171'>%s</td>"
                     "<td style='text-align:right'>%s</td>"
                     "<td style='text-align:right;color:#f87171'>-%s</td></tr>"
                     % (t.get("sym", "?"), _bapy_html,
                        fmt_amount(t.get("amount", 0)),
                        fmt_usd(t.get("price", 0)),
                        fmt_usd(t.get("usd", 0)).lstrip("$")))

    # Interés acumulado
    entry_debt = float(entry.get("entry_debt_usd") or 0)
    _b_apys = [(float(t.get("usd") or 0), t.get("borrow_apy")) for t in (bor_tokens or [])]
    _b_w    = sum(u for u, a in _b_apys if a is not None)
    _b_apy  = (sum(u * a for u, a in _b_apys if a is not None) / _b_w) if _b_w > 0 else None
    _ei = estimated_interest(deb_usd, _b_apy, entry.get("first_seen", ""))
    if _ei and deb_usd > 0:
        interest, _ei_days = _ei
        tok_rows += (
            "<tr><td colspan='4' style='color:#78909c;font-size:.88em;"
            "padding-top:5px;border-top:1px solid #1a3a5c'>"
            "Interés pagado (est.): <span style='color:#f87171'>+%s</span>"
            " <span style='color:#546e7a'>en %d días &middot; deuda al %.2f%%</span>%s</td></tr>"
        ) % (fmt_usd(interest), _ei_days, _b_apy,
             tip("Interés estimado desde que empezó el seguimiento (%s) con el tipo actual de la deuda"
                 % entry.get("first_seen", "?"),
                 "Interés = deuda × (1 − (1+APY)^(−días/365)). No descuenta lo que rinde el colateral."))
    elif entry_debt > 0 and deb_usd > 0 and bor_tokens:
        interest = deb_usd - entry_debt
        if abs(interest) > 0.01:
            sign_i  = "+" if interest >= 0 else ""
            color_i = "#f87171" if interest >= 0 else "#34d399"
            tok_rows += (
                "<tr><td colspan='4' style='color:#78909c;font-size:.88em;"
                "padding-top:5px;border-top:1px solid #1a3a5c'>"
                "Interés acumulado: <span style='color:%s'>%s%s</span>%s</td></tr>"
            ) % (color_i, sign_i, fmt_usd(interest),
                 tip("Interés = deuda actual - deuda inicial. "
                     "Positivo = interés pagado (deuda ha crecido)."))

    if tok_rows:
        return ("<table class='t'><thead><tr><th>Token</th>"
                "<th style='text-align:right'>Cantidad</th>"
                "<th style='text-align:right'>Precio</th>"
                "<th style='text-align:right'>USD</th>"
                "</tr></thead><tbody>%s</tbody></table>") % tok_rows
    return ("<p style='color:#546e7a;font-size:.90em'>"
            "Desglose por token no disponible (DataProvider sin datos)</p>")


def render_aave(aave_data, chain, entries=None, prices=None):
    """Genera HTML de la sección AAVE v3 para una chain (Arbitrum o Base): métricas, token breakdown y ROI."""
    if not aave_data:
        return "<p class='nd'>Sin posición activa en AAVE %s</p>" % chain

    col_usd = aave_data.get("collateral_usd", 0)
    deb_usd = aave_data.get("debt_usd",       0)
    net_usd = aave_data.get("net_usd", col_usd - deb_usd)
    hf_html = hf_bar(aave_data.get("health_factor"), col_usd, deb_usd)

    entry      = (entries or {}).get(chain, {})
    entry_net  = (invested_usd(entry) if "entry_net_usd" in entry else None)
    open_date  = entry.get("created_at") or min(
        [ev.get("date", "9999") for t in (entry.get("tokens") or {}).values()
         for ev in (t.get("dep_events") or [])] + [entry.get("first_seen", "") or "9999"])
    if open_date == "9999":
        open_date = ""

    delta_html = ""
    if entry_net is not None:
        delta   = net_usd - entry_net
        sign    = "+" if delta >= 0 else ""
        cls     = "g" if delta >= 0 else "r"
        roi_pct = delta / abs(entry_net) * 100 if entry_net != 0 else 0
        delta_html = (" <span class='%s' style='font-size:.85em;padding:2px 6px;"
                      "border-radius:4px'>%s%s (%.1f%%)</span> %s"
                      % (cls, sign, fmt_usd(delta), roi_pct,
                         tip("Ganancia o pérdida sobre el capital invertido",
                             "G/P = neto_actual − capital_invertido · % = G/P / capital_invertido. Capital invertido = todo lo que has puesto de tu bolsillo desde la apertura real (colateral aportado − préstamos que te llevaste + repagos con fondos propios), reconstruido operación a operación desde la blockchain y valorado al precio de cada momento. Re-apalancar o desapalancar no cuenta como capital; las liquidaciones tampoco (su pérdida ya está en el neto).")))
    since_html = (" <span style='color:#546e7a;font-size:.88em'>desde %s</span>"
                  % open_date) if open_date else ""

    summary  = _aave_summary(col_usd, deb_usd, net_usd, hf_html, delta_html,
                              since_html, _aave_net_apy_card(aave_data, net_usd))
    tok_table = _aave_tok_table(aave_data, entry, prices or {}, col_usd, deb_usd)
    return (summary
            + "<details open><summary style='cursor:pointer;color:#546e7a;"
              "font-size:.85em;user-select:none;padding:4px 0'>"
              "Desglose por token y an&aacute;lisis</summary>"
            + tok_table + "</details>")


# ─────────────────────────────────────────────────────────────────────────────
# render_token_distribution — sección "Distribución por tipo de token"
# ─────────────────────────────────────────────────────────────────────────────
def render_token_distribution(wallet_tokens, orca_data, kamino_data, jup_lend, prices,
                              aave_arb=None, aave_base=None):
    """Distribución de tokens: donut chart y tabla desglosada por protocolo (wallet, LP, colateral, deuda)."""
    if not any([wallet_tokens, orca_data, kamino_data, jup_lend, aave_arb, aave_base]):
        return '<p class="nd">Sin posiciones activas</p>'

    tokens_dict = {}

    # wSOL y SOL son el mismo activo — se consolidan bajo "SOL"
    _MERGE = {"wSOL": "SOL"}
    def _norm(s):
        return _MERGE.get(s, s)

    def _add(sym, amt, usd):
        sym = _norm(sym)
        if sym not in tokens_dict:
            tokens_dict[sym] = {"amount": 0, "usd": 0}
        tokens_dict[sym]["amount"] += amt
        tokens_dict[sym]["usd"]    += usd

    def _sub(sym, amt, usd):
        sym = _norm(sym)
        if sym not in tokens_dict:
            tokens_dict[sym] = {"amount": 0, "usd": 0}
        tokens_dict[sym]["amount"] -= amt
        tokens_dict[sym]["usd"]    -= usd

    # Wallet tokens (saldo directo en wallet)
    for t in (wallet_tokens or []):
        sym = t.get("sym", "")
        if sym:
            _add(sym, float(t.get("amount", 0)), float(t.get("usd", 0)))

    # Orca LP tokens
    for pos in (orca_data or {}).get("positions", {}).values():
        entry = pos.get("entry", {})
        for side in ("a", "b"):
            sym = entry.get("sym_" + side) or ""
            amt = float(pos.get("cur_amount_" + side, entry.get("amount_" + side)) or 0)
            if sym and amt > 0:
                _add(sym, amt, amt * cg_price(_norm(sym), prices))

    # Kamino + Jupiter Lend
    for pos in list(kamino_data or []) + list(jup_lend or []):
        dep_toks = pos.get("dep_tokens", [])
        bor_toks = pos.get("bor_tokens", [])
        if dep_toks or bor_toks:
            for t in dep_toks:
                sym = t.get("sym", "")
                if sym:
                    _add(sym, float(t.get("amount", 0)), float(t.get("usd", 0)))
            for t in bor_toks:
                sym = t.get("sym", "")
                if sym:
                    _sub(sym, float(t.get("amount", 0)), float(t.get("usd", 0)))
        else:
            # Sin breakdown por token — usar net_usd como entrada agregada
            net = float(pos.get("net_usd", 0))
            label = pos.get("market", "Lending")
            if abs(net) > 0.01:
                if label not in tokens_dict:
                    tokens_dict[label] = {"amount": 0, "usd": 0}
                tokens_dict[label]["usd"] += net

    # AAVE (Arbitrum y Base)
    for aave, chain_label in [(aave_arb, "AAVE-Arb"), (aave_base, "AAVE-Base")]:
        if not aave:
            continue
        dep_toks = aave.get("dep_tokens", [])
        bor_toks = aave.get("bor_tokens", [])
        if dep_toks or bor_toks:
            for t in dep_toks:
                sym = t.get("sym", "")
                if sym:
                    _add(sym, float(t.get("amount", 0)), float(t.get("usd", 0)))
            for t in bor_toks:
                sym = t.get("sym", "")
                if sym:
                    _sub(sym, float(t.get("amount", 0)), float(t.get("usd", 0)))
        else:
            # DataProvider no disponible — usar net_usd agregado como fallback
            net = float(aave.get("net_usd", 0))
            if abs(net) > 0.01:
                if chain_label not in tokens_dict:
                    tokens_dict[chain_label] = {"amount": 0, "usd": 0}
                tokens_dict[chain_label]["usd"] += net

    if not tokens_dict:
        return '<p class="nd">Sin tokens para mostrar</p>'

    # Colores por token — paleta sin duplicados
    color_map = {
        # SOL ecosystem — gama morada (wSOL agrupado bajo SOL)
        "SOL":      "#9945FF",   # Solana brand (incluye wSOL)
        "mSOL":     "#a78bfa",   # lavanda (Marinade)
        "stSOL":    "#c4b5fd",   # lavanda claro (Lido SOL)
        "jitoSOL":  "#5b21b6",   # púrpura profundo (Jito)
        "bSOL":     "#8b5cf6",   # violeta (BlazeStake)
        # Bitcoin — naranja/ámbar
        "BTC":      "#f7931a",   # Bitcoin naranja oficial
        "WBTC":     "#d96f0e",   # naranja tostado oscuro (Wrapped BTC)
        "cbBTC":    "#fbbf24",   # ámbar-amarillo (Coinbase BTC)
        # Ethereum — azul índigo y variantes distintas
        "ETH":      "#627eea",   # Ethereum azul oficial
        "WETH":     "#4a5fe0",   # índigo más oscuro (Wrapped ETH)
        "cbETH":    "#93c5fd",   # azul cielo claro (Coinbase ETH)
        "wstETH":   "#22d3ee",   # cian (Lido stETH — claramente distinto del azul)
        "rETH":     "#ef4444",   # rojo (Rocket Pool)
        # Stablecoins
        "USDC":     "#2775ca",   # USDC azul marino oficial
        "USDC.e":   "#1d5fa8",   # azul más oscuro (bridged)
        "USDT":     "#26a17b",   # Tether verde oficial
        "USDbC":    "#1e8a6e",   # verde oscuro
        "DAI":      "#f5ac37",   # DAI dorado
        # DeFi / otros
        "ORCA":     "#06b6d4",   # cian-teal (distinto de cbETH)
        "JLP":      "#f59e0b",   # ámbar Jupiter
        "JUP":      "#ff6b35",   # naranja-rojo Jupiter
        "ARB":      "#28a0f0",   # Arbitrum azul claro (brand)
        "LINK":     "#2c5282",   # azul marino oscuro (distinto de ARB)
        "AAVE-Arb": "#b6509e",   # AAVE magenta
        "AAVE-Base":"#e879f9",   # fucsia (distinto de AAVE-Arb)
        "Jupiter Lend": "#d97706", # ámbar oscuro
    }

    # Construir tabla — asignar colores únicos a cada símbolo (mayor USD primero)
    _used_dist = set()
    _sym_color_dist = {}
    for sym in sorted(tokens_dict.keys(), key=lambda s: -abs(tokens_dict[s]["usd"])):
        c = _tok_color(sym, _used_dist)
        _used_dist.add(c)
        _sym_color_dist[sym] = c

    row_parts = []
    total_usd = 0.0
    _BORROW_RED = "#f87171"

    for sym in sorted(tokens_dict.keys()):
        data = tokens_dict[sym]
        amt  = float(data["amount"])
        usd  = float(data["usd"])
        if abs(usd) < 0.01 and abs(amt) < 0.0001:
            continue
        total_usd += usd
        is_neg = usd < 0
        color  = _BORROW_RED if is_neg else _sym_color_dist.get(sym, "#888888")
        amt_str = (("-" if is_neg else "") + fmt_amount(abs(amt))) if amt != 0 else "0"
        usd_str = (("-" if is_neg else "") + fmt_usd(abs(usd)))
        usd_style = ' style="text-align:right;color:%s"' % _BORROW_RED if is_neg else ' style="text-align:right"'
        amt_style = ' style="text-align:right;color:%s"' % _BORROW_RED if is_neg else ' style="text-align:right"'
        row_parts.append(
            ('<tr><td>%s<strong>%s</strong></td>'
             '<td%s>%s</td>'
             '<td%s><strong>%s</strong></td></tr>') % (
             tok_avatar(sym, color), sym, amt_style, amt_str, usd_style, usd_str))

    total_str = (("-" if total_usd < 0 else "") + fmt_usd(abs(total_usd)))
    row_parts.append(
        '<tr style="border-top:2px solid #2e4a6a;font-weight:bold">'
        '<td>Total neto</td><td></td><td style="text-align:right">%s</td></tr>' % total_str)
    rows = "".join(row_parts)

    table = ('<table class="t"><thead><tr><th>Token</th>'
             '<th style="text-align:right">Cantidad</th>'
             '<th style="text-align:right">Valor USD</th></tr></thead>'
             '<tbody>%s</tbody></table>') % rows

    # Graficos de donut
    qty_data = []
    for sym, data in tokens_dict.items():
        amt = float(data["amount"])
        if amt <= 0: continue
        qty_data.append((sym, amt, _sym_color_dist.get(sym, "#888")))

    # USD: depósitos en color de token, deuda agrupada en rojo
    net_usd   = sum(float(d["usd"]) for d in tokens_dict.values())
    usd_data  = []
    debt_total = 0.0
    for sym, data in tokens_dict.items():
        usd = float(data["usd"])
        if abs(usd) < 0.01: continue
        if usd > 0:
            usd_data.append((sym, usd, _sym_color_dist.get(sym, "#888")))
        else:
            debt_total += abs(usd)
    if debt_total > 0:
        usd_data.append(("Deuda", debt_total, "#f87171"))

    pie_qty = make_pie_svg(qty_data, fmt=fmt_amount,
                           center_label="ACTIVOS",
                           center_value=str(len(qty_data))) if qty_data else ""
    pie_usd = make_pie_svg(usd_data,
                           center_label="NETO",
                           center_value=fmt_usd(net_usd)) if usd_data else ""

    tooltip_text = "Cantidad depositada (dep) - Cantidad prestada (bor) en todos los protocolos"
    html = ('<div style="display:flex;gap:32px;flex-wrap:wrap;align-items:flex-start;margin-bottom:18px">'
            '<div style="flex:3;min-width:280px">'
            '<h3 style="margin-top:0">Tokens por Tipo '
            '<span title="%s" style="cursor:help;font-size:0.8em;color:#0ea5e9">&#9432;</span></h3>'
            '%s</div>'
            '<div style="flex:1;min-width:220px;text-align:center">'
            '<h3 style="margin-top:0;font-size:1em">Valor USD</h3>'
            '%s</div>'
            '</div>') % (tooltip_text, table, pie_usd)
    # (Se quitó el donut "Cantidad": sumaba unidades de tokens distintos —SOL +
    #  JLP + BTC…— y sus porcentajes no significaban nada. Las cantidades siguen
    #  en la tabla.)

    return html
