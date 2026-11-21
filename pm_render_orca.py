#!/usr/bin/env python3
"""pm_render_orca — Sección de pools de liquidez Orca."""
import datetime
from pm_render_base import *

# Token decimals on Solana (for fee_owed raw -> UI amount conversion)
_ORCA_DECIMALS = {
    "SOL": 9, "wSOL": 9, "mSOL": 9, "stSOL": 9, "jitoSOL": 9, "bSOL": 9,
    "ORCA": 6, "USDC": 6, "USDT": 6,
    "cbBTC": 8, "BTC": 8, "WBTC": 8,
    "ETH": 8, "WETH": 8,
    "JLP": 6, "JUP": 6,
}

def _orca_fee_usd(raw_amount, sym, prices):
    """Convert raw fee_owed (u64 integer) to USD."""
    if not raw_amount or not sym:
        return 0.0
    dec = _ORCA_DECIMALS.get(sym, 6)
    ui  = raw_amount / (10 ** dec)
    return ui * cg_price(sym, prices or {})

def render_orca(orca_data, prices=None):
    def cur_px(sym):
        if not sym: return 0
        return cg_price(sym, prices or {})

    positions = orca_data.get("positions", {})
    if not positions:
        return "<p class='nd'>Sin posiciones activas en orca_state.json</p>"

    rows = ""
    for key, pos in positions.items():
        pair     = pos.get("pair", "—")
        e        = pos.get("entry", {})
        entry_v  = e.get("value_usd", 0) or 0
        harvests = pos.get("harvests", [])
        harv_v   = sum(h.get("value_usd", 0) for h in harvests)
        status   = pos.get("status", "—")
        _in_range_saved = pos.get("in_range")

        sym_a = e.get("sym_a", "")
        amt_a = float(e.get("amount_a") or 0)
        p_a   = float(e.get("price_a_usd") or 0)
        sym_b = e.get("sym_b", "")
        amt_b = float(e.get("amount_b") or 0)
        p_b   = float(e.get("price_b_usd") or 0)

        # Pending fees = fee_owed + accrued from fee_growth (full formula)
        # Falls back to fee_owed_a_raw if full calculation not available
        fee_raw_a = pos.get("pending_fee_a_raw") or pos.get("fee_owed_a_raw", 0) or 0
        fee_raw_b = pos.get("pending_fee_b_raw") or pos.get("fee_owed_b_raw", 0) or 0
        unclaimed_a_usd = _orca_fee_usd(fee_raw_a, sym_a, prices)
        unclaimed_b_usd = _orca_fee_usd(fee_raw_b, sym_b, prices)
        unclaimed_usd   = unclaimed_a_usd + unclaimed_b_usd

        # Valor actual: cur_value_usd del monitor tiene PRIORIDAD — es el valor real
        # on-chain de la posición (tokens actuales × precios en el momento del scan).
        # Para posiciones CLMM out-of-range los token amounts cambian respecto a la
        # entrada, por lo que amt_a_entrada × precio_live daría el valor HODL (erróneo).
        # Solo se usa la estimación entrada×precio como último recurso (sin datos on-chain).
        cp_a = cur_px(sym_a)
        cp_b = cur_px(sym_b) if sym_b else 0.0
        cur_v_approx = False
        if pos.get("cur_value_usd"):
            cur_v = pos["cur_value_usd"]
        elif cp_a > 0:
            cur_v = amt_a * cp_a + amt_b * cp_b
            cur_v_approx = True
        else:
            cur_v = entry_v

        total_fees_usd = harv_v + unclaimed_usd
        pnl = cur_v - entry_v + total_fees_usd

        cur_v_approx_badge = (
            " <span title='Aprox: precios CG x tokens entrada (sin datos on-chain)'"
            " style='color:#546e7a;font-size:0.8em'>&asymp;</span>"
        ) if cur_v_approx else ""

        if sym_a and amt_a:
            entry_tok = (
                "<br><span style='font-size:0.88em;color:#607d8b'>"
                "%s %s @ %s &nbsp;+&nbsp; %s %s @ %s</span>"
            ) % (fmt_amount(amt_a), sym_a, fmt_usd(p_a),
                 fmt_amount(amt_b), sym_b, fmt_usd(p_b))
            entry_tok += tip("Desglose por token al precio de entrada",
                             "cant_A x precio_A_entrada + cant_B x precio_B_entrada")
        else:
            entry_tok = ""

        if _in_range_saved is not None:
            in_range  = _in_range_saved
            dot_color = "#52d97f" if in_range else "#ff6b6b"
            range_lbl = "En rango" if in_range else "Fuera de rango"
        elif status in ("IN_RANGE", "OUT_OF_RANGE", "NEAR_EDGE", "CLOSED"):
            in_range  = status == "IN_RANGE"
            dot_color = "#52d97f" if in_range else "#ff6b6b"
            range_lbl = "En rango" if in_range else "Fuera de rango"
        else:
            in_range  = None
            dot_color = "#546e7a"
            range_lbl = "Estado pendiente"

        range_dot = (
            "<span style='display:inline-block;width:9px;height:9px;border-radius:50%%;"
            "background:%s;margin-right:5px;vertical-align:middle'></span>"
        ) % dot_color

        # ── Feature 7: Orca range bar ─────────────────────────────────────────
        tick_current = pos.get("tick_current")
        tick_lower   = pos.get("tick_lower")
        tick_upper   = pos.get("tick_upper")
        range_bar_html = ""
        if tick_current is not None and tick_lower is not None and tick_upper is not None:
            span = tick_upper - tick_lower
            if span > 0:
                raw_pct = (tick_current - tick_lower) / span * 100
                pct     = max(0.0, min(100.0, raw_pct))
                bar_color  = "#52d97f" if in_range else "#ff6b6b"
                fill_color = "#34d399" if in_range else "#f87171"
                pct_label_color = "#52d97f" if in_range else "#ff6b6b"
                # clamp marker so it stays fully visible inside the bar
                marker_left = max(1.0, min(95.0, pct))
                # fill from left edge to current position (capped at 100%)
                fill_pct = min(100.0, max(0.0, raw_pct))
                _bar_tip = (
                    "title='Posicion dentro del rango de precio. "
                    "Verde = generando fees; Rojo = fuera de rango. "
                    "%.0f%% = precio actual esta al %.0f%% del rango inferior al superior'"
                    % (pct, pct))
                range_bar_html = (
                    "<div style='display:flex;align-items:center;gap:7px;margin-top:6px;width:100%%'>"
                    "<span style='font-size:.82em;color:#546e7a;white-space:nowrap'>rng</span>"
                    "<div %s style='position:relative;flex:1;height:9px;"
                    "background:#0d1826;border-radius:5px;"
                    "border:1px solid #1c3350;min-width:60px'>"
                    # colored fill strip
                    "<div style='position:absolute;top:0;left:0;width:%.1f%%;height:100%%;"
                    "background:%s;border-radius:5px;opacity:.50'></div>"
                    # current-tick marker — slightly taller for visibility, glowing
                    "<div style='position:absolute;top:-1px;left:%.1f%%;width:4px;"
                    "height:calc(100%% + 2px);background:%s;border-radius:2px;"
                    "box-shadow:0 0 5px %s'></div>"
                    "</div>"
                    "<span style='font-size:.82em;color:%s;font-weight:700;min-width:32px'>%.0f%%</span>"
                    "</div>"
                ) % (_bar_tip,
                     fill_pct, fill_color,
                     marker_left, bar_color, bar_color,
                     pct_label_color, pct)

        # Token breakdown para Valor Actual
        cur_tok_html = ""
        if sym_a and amt_a and prices:
            cp_a = cur_px(sym_a)
            cur_tok_html = (
                "<br><span style='font-size:0.88em;color:#607d8b'>"
                "~%s %s @ %s"
            ) % (fmt_amount(amt_a), sym_a, fmt_usd(cp_a))
            if sym_b and amt_b:
                cp_b = cur_px(sym_b)
                cur_tok_html += " &nbsp;+&nbsp; ~%s %s @ %s" % (
                    fmt_amount(amt_b), sym_b, fmt_usd(cp_b))
            cur_tok_html += "</span>"
            cur_tok_html += tip("Tokens estimados en la posicion al precio actual",
                                "Aprox. cant. entrada x precio actual de cada token")

        # IL neto: IL puro (guardado por orca_monitor) + fees totales (cosechadas + pendientes).
        # Responde a "¿supera el LP al HODL una vez descontadas/sumadas las comisiones?"
        il_html = ""
        _il_usd  = pos.get("il_usd")
        _hodl_v  = pos.get("hodl_usd")
        if _il_usd is not None and _hodl_v and _hodl_v > 0 and in_range is not None:
            il_net_usd = _il_usd + total_fees_usd   # fees ya incluye cosechadas + pendientes
            il_pct = il_net_usd / _hodl_v * 100
            il_cls = "pg" if il_net_usd >= 0 else "pr"
            il_html = (
                "<br><span style='font-size:0.88em'>"
                "HODL: %s &nbsp;"
                "IL neto: <span class='%s'>%s (%.1f%%)</span>"
                "%s</span>"
            ) % (fmt_usd(_hodl_v), il_cls, fmt_usd(il_net_usd), il_pct,
                 tip("IL neto = (Valor LP + Fees totales) &minus; Valor HODL",
                     "Fees totales = cosechadas + pendientes on-chain. "
                     "Positivo = el LP supera al HODL. "
                     "HODL = cant. entrada A &times; P_A_hoy + cant. entrada B &times; P_B_hoy."))

        # ── Fees: cosechadas (harvested) vs pendientes (unclaimed) ──────────
        _fee_rows = []

        if harv_v > 0.001:
            _fee_rows.append(
                "<span style='display:inline-flex;align-items:center;gap:5px;"
                "background:#052e1c;border:1px solid rgba(52,211,153,.25);"
                "border-radius:20px;padding:2px 9px;font-size:.85em'>"
                "<span style='color:#34d399;font-weight:700'>&#10003;</span>"
                "<span style='color:#94a3b8'>Cosechadas</span>"
                "<span style='color:#34d399;font-weight:600;font-family:var(--mono)'>%s</span>"
                "</span>"
                % fmt_usd(harv_v)
            )

        if unclaimed_usd > 0.001:
            _unc_toks = []
            if fee_raw_a and sym_a:
                _ui_a = fee_raw_a / (10 ** _ORCA_DECIMALS.get(sym_a, 6))
                _unc_toks.append("~%s %s" % (fmt_amount(_ui_a), sym_a))
            if fee_raw_b and sym_b:
                _ui_b = fee_raw_b / (10 ** _ORCA_DECIMALS.get(sym_b, 6))
                _unc_toks.append("~%s %s" % (fmt_amount(_ui_b), sym_b))
            _tok_str = (" <span style='color:#78909c;font-size:.85em'>(%s)</span>"
                        % " + ".join(_unc_toks)) if _unc_toks else ""
            _fee_rows.append(
                "<span style='display:inline-flex;align-items:center;gap:5px;"
                "background:#2d2010;border:1px solid rgba(251,191,36,.25);"
                "border-radius:20px;padding:2px 9px;font-size:.85em'>"
                "<span style='color:#fbbf24;font-weight:700'>&#8987;</span>"
                "<span style='color:#94a3b8'>Pendientes</span>"
                "<span style='color:#fbbf24;font-weight:600;font-family:var(--mono)'>%s</span>"
                "</span>%s"
                % (fmt_usd(unclaimed_usd), _tok_str)
            )

        if len(_fee_rows) == 2:
            fees_html = (
                "<strong style='font-family:var(--mono)'>%s</strong>"
                "<br><span style='display:block;margin-top:5px;line-height:2'>%s<br>%s</span>"
            ) % (fmt_usd(total_fees_usd), _fee_rows[0], _fee_rows[1])
        elif _fee_rows:
            fees_html = _fee_rows[0]
        else:
            fees_html = "<span style='color:#475569'>—</span>"

        # ── APR estimado ────────────────────────────────────────────────────
        # Base: capital invertido (entry_v), no valor actual de mercado (volátil).
        # Fees: solo las cosechadas/acumuladas DESDE entry_ts para evitar inflar
        # el APR cuando el monitor detecta una posición ya abierta con harvests previos.
        apr_html = ""
        entry_ts = e.get("ts", "")
        if entry_ts:
            try:
                dt_entry  = datetime.datetime.strptime(entry_ts, "%Y-%m-%d %H:%M:%S UTC")
                days_open = max((datetime.datetime.utcnow() - dt_entry).days, 1)
                if entry_v > 0:
                    # Solo harvests que ocurrieron en/después de entry_ts
                    harv_since = sum(
                        h.get("value_usd", 0)
                        for h in harvests
                        if datetime.datetime.utcfromtimestamp(h.get("time", 0)) >= dt_entry
                    )
                    fees_since = harv_since + unclaimed_usd
                    if fees_since > 0:
                        apr = (fees_since / entry_v) / days_open * 365 * 100
                        apr_c = "pg" if apr > 0 else ""
                        apr_html = (
                            "<br><span style='font-size:0.88em;color:#78909c'>"
                            "APR est.: <span class='%s'>%.1f%%</span>"
                            " (%d d&#237;a(s))</span>"
                        ) % (apr_c, apr, days_open)
            except Exception as e:
                print("  ! APR Orca %s: %s" % (key[:8], e))

        fees_tip = tip("Fees totales = Cosechadas (ya recolectadas) + Pendientes (acumuladas on-chain, sin recolectar)",
                       "Cosechadas = suma historica de harvests. Pendientes = fee_owed on-chain en este ciclo.")
        apr_tip  = tip("APR anualizado estimado",
                       "APR est. = Fees desde apertura / Capital invertido / Dias abierto x 365. "
                       "Solo fees registradas desde first_seen; base = valor de entrada.")
        fees_cell = fees_html + fees_tip + apr_html + (apr_tip if apr_html else "")

        rows += (
            "<tr>"
            "<td>%s%s %s<br><span style='font-size:0.88em;color:%s'>%s</span> %s%s</td>"
            "<td>%s %s%s</td>"
            "<td>%s%s %s%s%s</td>"
            "<td>%s</td>"
            "<td class='%s'>%s %s</td>"
            "</tr>"
        ) % (
            range_dot, pair,
            tip("Par de tokens en la posicion LP"),
            dot_color, range_lbl,
            tip("Verde = precio actual dentro del rango, la posicion genera fees. "
                "Rojo = fuera de rango, sin generacion de fees"),
            range_bar_html,
            fmt_usd(entry_v),
            tip("Valor USD total de los tokens al abrir la posicion"),
            entry_tok,
            fmt_usd(cur_v), cur_v_approx_badge,
            tip("Valor LP actual. HODL = si hubieras mantenido sin hacer LP",
                "IL neto = Valor LP + Fees totales - Valor HODL"),
            cur_tok_html, il_html,
            fees_cell,
            pnl_cls(pnl), fmt_usd(pnl),
            tip("P&amp;L = Valor actual + Fees totales - Valor entrada")
        )
    _fees_th = "<th>Fees %s</th>" % tip(
        "&#10003; Cosechadas = ya recolectadas (suma de harvests). "
        "&#8987; Pendientes = acumuladas on-chain, sin recolectar todav&#237;a.")
    return (
        "<table class='t'><thead><tr>"
        "<th>Par / Estado</th>"
        "<th>Valor entrada</th>"
        "<th>Valor Actual</th>"
        + _fees_th +
        "<th>P&amp;L Total</th>"
        "</tr></thead><tbody>"
        + rows +
        "</tbody></table>"
    )


# Token palette for exposure chart
from pm_utils import TOKEN_COLORS, _TC_FALLBACKS, _SOL_ALIASES, _tok_color, _canon_sym, aggregate_lending_tokens
