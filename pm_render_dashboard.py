#!/usr/bin/env python3
"""pm_render_dashboard — make_dashboard y alertas de salud."""
import datetime as _dt
from pm_config          import ALERT_HF_CRITICAL_ONLY, ALERT_DIGEST
from pm_render_base     import *
from pm_render_base     import _fmt_axis_usd
from pm_utils           import _tok_color
from pm_render_orca     import render_orca, _orca_fee_usd
from pm_render_sections import (render_kamino, render_jupiter, render_aave,
                                render_token_distribution)

# ── Feature 9: Alert log helpers ─────────────────────────────────────────────

def _log_alert(pstate, msg):
    """Append alert message to pstate['alert_log'] (max 20 entries)."""
    log = pstate.setdefault("alert_log", [])
    log.append({"ts": now_utc(), "msg": msg})
    pstate["alert_log"] = log[-20:]

def _render_alert_log(pstate):
    """Render last 5 alert notifications as a compact block."""
    log = (pstate.get("alert_log") or [])[-5:]
    if not log:
        return ""
    rows = "".join(
        "<div style='display:flex;gap:12px;align-items:baseline;font-size:.82em;"
        "padding:5px 0;border-bottom:1px solid #1c2d42'>"
        "<span style='color:#546e7a;white-space:nowrap;font-size:.88em;"
        "font-family:var(--mono)'>%s</span>"
        "<span style='color:#cbd5e1'>%s</span></div>"
        % (e["ts"], e["msg"])
        for e in reversed(log))
    return (
        "<div style='margin-top:20px;background:#0c1220;border:1px solid #1c2d42;"
        "border-radius:10px;padding:14px 16px'>"
        "<div style='font-size:.83em;font-weight:600;letter-spacing:.05em;"
        "color:#546e7a;text-transform:uppercase;margin-bottom:8px'>"
        "&#128276;&nbsp;&#218;ltimas alertas</div>"
        "%s</div>") % rows


# ── APY neto del portfolio ────────────────────────────────────────────────────

def _capital_start_date(entry: dict) -> str:
    """Fecha desde la que se mide el capital invertido: la apertura real si la
    posición está conciliada on-chain, si no la fecha de inicio del seguimiento.
    Debe coincidir con la base de invested_usd para anualizar bien el ROI."""
    if not entry:
        return ""
    if entry.get("reconciled_onchain"):
        dates = [ev.get("date", "") for ev in (entry.get("dep_events") or [])]
        for t in (entry.get("tokens") or {}).values():
            dates += [ev.get("date", "") for ev in (t.get("dep_events") or [])]
        dates = [x for x in dates if x]
        if dates:
            return min(dates)
    return entry.get("first_seen", "")

def compute_portfolio_apy(kamino_data, jup_lend, aave_arb, aave_base, pstate, grand_total):
    """Estima el APY neto anualizado del portfolio completo.
    Combina APY explícito de AAVE con estimación de coste de Kamino/Jup vía interés acumulado."""
    import datetime
    today = _dt.date.today()
    earn_year = 0.0   # ingresos por supply anualizados (USD)
    cost_year = 0.0   # coste de deuda anualizado (USD)
    has_data  = False

    # AAVE — tenemos APY explícito por token
    for aave in [aave_arb, aave_base]:
        if not aave:
            continue
        for t in (aave.get("dep_tokens") or []):
            sapy = t.get("supply_apy")
            if sapy is not None:
                has_data = True
                earn_year += float(t.get("usd", 0)) * float(sapy) / 100
        for t in (aave.get("bor_tokens") or []):
            bapy = t.get("borrow_apy")
            if bapy is not None:
                cost_year += float(t.get("usd", 0)) * float(bapy) / 100

    # Kamino + Jupiter Lend — estimamos tasa de interés desde el acumulado
    kam_entries = pstate.get("kamino_entries", {})
    for k in list(kamino_data or []) + list(jup_lend or []):
        pk         = k.get("pubkey", "")
        entry      = kam_entries.get(pk, {})
        entry_bor  = float(entry.get("entry_bor_usd") or 0)
        cur_bor    = float(k.get("borrowed_usd", 0))
        first_seen = entry.get("first_seen", "")   # entry_bor_usd se guardó en first_seen
        # Tipos reales de la posición (Jupiter Portfolio): ingresos del colateral
        # y coste de la deuda. Solo si faltan se usa la estimación por interés acumulado.
        if k.get("supply_apy") is not None or k.get("borrow_apy") is not None:
            earn_year += float(k.get("deposited_usd") or 0) * float(k.get("supply_apy") or 0) / 100
            cost_year += cur_bor * float(k.get("borrow_apy") or 0) / 100
            has_data = True
            continue
        if entry_bor > 0 and cur_bor > 0 and first_seen:
            try:
                dt0  = _dt.date.fromisoformat(first_seen)
                days = max((_dt.date.today() - dt0).days, 1)
                interest_paid = max(0.0, cur_bor - entry_bor)
                if interest_paid > 0:
                    annual_rate = interest_paid / entry_bor / days * 365
                    cost_year  += entry_bor * annual_rate
                has_data = True
            except Exception as e:
                print("  ! APY calc %s: %s" % (pk[:8] if pk else "?", e))

    if not has_data or grand_total <= 0:
        return None
    net_annual = earn_year - cost_year
    net_apy    = net_annual / grand_total * 100
    return {"earn": earn_year, "cost": cost_year, "net": net_annual, "apy": net_apy}


# ── Capital efficiency por posición ───────────────────────────────────────────

def _render_capital_efficiency(kamino_data, jup_lend, aave_arb, aave_base, pstate, prices):
    """Sección de tabla comparativa: ROI% y ROI anualizado por posición."""
    import datetime
    today = _dt.date.today()
    rows = []

    # Kamino + Jupiter Lend
    kam_entries = pstate.get("kamino_entries", {})
    _kam_ids    = set(id(k) for k in (kamino_data or []))
    for k in list(kamino_data or []) + list(jup_lend or []):
        pk         = k.get("pubkey", "")
        entry      = kam_entries.get(pk, {})
        entry_net  = invested_usd(entry)
        if entry_net <= 0:
            continue
        net_usd    = float(k.get("net_usd", 0))
        first_seen = _capital_start_date(entry)   # misma base temporal que el capital invertido
        try:
            days = max((today - _dt.date.fromisoformat(first_seen)).days, 1)
        except Exception:
            days = None
        proto = "Kamino" if id(k) in _kam_ids else "Jup Lend"
        sym   = entry.get("dep_token_sym", "?")
        if sym == "wSOL": sym = "SOL"
        delta   = net_usd - entry_net
        roi_pct = delta / abs(entry_net) * 100 if entry_net else 0
        roi_ann = (roi_pct / days * 365) if days else None

        # Colchón hasta liquidación: % de caída del colateral que liquida
        dep_toks = k.get("dep_tokens") or []
        tok0     = dep_toks[0] if dep_toks else {}
        cur_px   = float(tok0.get("price") or 0) or cg_price(sym, prices or {})
        liq_px   = float(k.get("liq_price") or 0)
        bor_usd  = float(k.get("borrowed_usd", 0))
        if liq_px <= 0 and sym not in STABLES and bor_usd > 0:
            _lt  = float(tok0.get("liquidation_ltv") or 0) or KAMINO_LT.get(sym, 0.75)
            _amt = float(tok0.get("amount") or 0)
            if _amt > 0 and _lt > 0:
                liq_px = bor_usd / (_amt * _lt)
        buf_pct = ((cur_px - liq_px) / cur_px * 100
                   if cur_px > 0 and liq_px > 0 else None)

        # Break-even: % que debe subir el colateral al mes para cubrir el
        # interés de la deuda (estimado del interés acumulado desde apertura)
        be_month = be_usd_month = None
        entry_bor = float(entry.get("entry_bor_usd") or 0)
        dep_usd   = float(k.get("deposited_usd", 0))
        if (k.get("borrow_apy") is not None or k.get("supply_apy") is not None) and dep_usd > 0:
            # Coste NETO al mes con los tipos reales (deuda − rendimiento del
            # colateral), igual que en AAVE → comparable entre protocolos.
            _cost_y = bor_usd * float(k.get("borrow_apy") or 0) / 100
            _earn_y = dep_usd * float(k.get("supply_apy") or 0) / 100
            be_usd_month = (_cost_y - _earn_y) / 12
            be_month     = be_usd_month / dep_usd * 100
        elif entry_bor > 0 and bor_usd > 0 and days and dep_usd > 0:
            interest = max(0.0, bor_usd - entry_bor)
            be_usd_month = interest / days * 30
            be_month     = be_usd_month / dep_usd * 100

        rows.append({"proto": proto, "sym": sym, "entry_net": entry_net,
                     "net_usd": net_usd, "delta": delta, "roi_pct": roi_pct,
                     "roi_ann": roi_ann, "days": days, "market": k.get("market",""),
                     "liq_px": liq_px if liq_px > 0 else None, "buf_pct": buf_pct,
                     "be_month": be_month, "be_usd_month": be_usd_month})

    # AAVE
    aave_entries = pstate.get("aave_entries", {})
    for chain, aave in [("Arbitrum", aave_arb), ("Base", aave_base)]:
        if not aave:
            continue
        entry      = aave_entries.get(chain, {})
        entry_net  = invested_usd(entry)
        if entry_net <= 0:
            continue
        net_usd    = float(aave.get("net_usd", 0))
        first_seen = _capital_start_date(entry)   # misma base temporal que el capital invertido
        try:
            days = max((today - _dt.date.fromisoformat(first_seen)).days, 1)
        except Exception:
            days = None
        delta   = net_usd - entry_net
        roi_pct = delta / abs(entry_net) * 100 if entry_net else 0
        roi_ann = (roi_pct / days * 365) if days else None

        # Colchón hasta liquidación vía HF: con deuda estable, HF cae a 1
        # cuando el colateral pierde (1 - 1/HF) de su valor.
        hf      = aave.get("health_factor")
        buf_pct = (1 - 1 / hf) * 100 if hf and hf > 1 else (0.0 if hf else None)

        # Break-even con APYs explícitos: coste neto (deuda − supply) al mes
        be_month = be_usd_month = None
        col_usd  = float(aave.get("collateral_usd", 0))
        cost_y   = sum(float(t.get("usd", 0)) * float(t.get("borrow_apy") or 0) / 100
                       for t in (aave.get("bor_tokens") or []))
        earn_y   = sum(float(t.get("usd", 0)) * float(t.get("supply_apy") or 0) / 100
                       for t in (aave.get("dep_tokens") or []))
        if col_usd > 0 and (cost_y or earn_y):
            be_usd_month = (cost_y - earn_y) / 12
            be_month     = be_usd_month / col_usd * 100

        rows.append({"proto": "AAVE %s" % chain, "sym": "Multi", "market": chain,
                     "entry_net": entry_net, "net_usd": net_usd, "delta": delta,
                     "roi_pct": roi_pct, "roi_ann": roi_ann, "days": days,
                     "liq_px": None, "buf_pct": buf_pct,
                     "be_month": be_month, "be_usd_month": be_usd_month})

    if not rows:
        return ""

    rows.sort(key=lambda r: r["roi_pct"], reverse=True)

    tbl_rows = ""
    for r in rows:
        sign  = "+" if r["delta"] >= 0 else ""
        col   = "#34d399" if r["delta"] >= 0 else "#f87171"
        ann_s = ("%.1f%%" % r["roi_ann"]) if r["roi_ann"] is not None else "—"
        ann_c = "#34d399" if (r.get("roi_ann") or 0) >= 0 else "#f87171"
        days_s = ("%d d." % r["days"]) if r["days"] else "—"
        roi_bar_pct = max(0.0, min(100.0, abs(r["roi_pct"]))) if r["roi_pct"] >= 0 else 0.0
        roi_bar_col = col
        roi_bar = (
            "<span style='display:inline-flex;align-items:center;gap:5px'>"
            "<span style='display:inline-block;background:#0d1826;border:1px solid %s;"
            "border-radius:4px;height:7px;width:60px;overflow:hidden'>"
            "<span style='display:block;width:%.1f%%;height:100%%;background:%s;border-radius:4px'>"
            "</span></span>"
            "<span style='color:%s;font-family:var(--mono);font-size:.9em'>%s%.1f%%</span>"
            "</span>"
        ) % (roi_bar_col, roi_bar_pct, roi_bar_col, col, sign, r["roi_pct"])

        # Colchón hasta liquidación
        if r.get("buf_pct") is not None:
            _bp     = r["buf_pct"]
            _bp_col = "#34d399" if _bp >= 20 else ("#fbbf24" if _bp >= 10 else "#f87171")
            _liq_s  = ("<span style='color:#546e7a;font-size:.85em'> liq %s</span>"
                       % fmt_usd(r["liq_px"])) if r.get("liq_px") else ""
            buf_cell = ("<span style='color:%s;font-family:var(--mono);font-weight:600'>"
                        "&minus;%.1f%%</span>%s") % (_bp_col, _bp, _liq_s)
        else:
            buf_cell = "<span style='color:#475569'>&#8212;</span>"

        # Coste de la deuda / break-even mensual
        if r.get("be_month") is not None:
            _bm = r["be_month"]
            if _bm <= 0:
                be_cell = ("<span style='color:#34d399;font-family:var(--mono)'>0%</span>"
                           "<span style='color:#546e7a;font-size:.85em'> autofinanciado</span>")
            else:
                _bm_col = "#94a3b8" if _bm < 0.75 else ("#fbbf24" if _bm < 1.5 else "#f87171")
                be_cell = ("<span style='color:%s;font-family:var(--mono)'>+%.2f%%/mes</span>"
                           "<span style='color:#546e7a;font-size:.85em'> (%s/mes)</span>"
                           ) % (_bm_col, _bm, fmt_usd(abs(r.get("be_usd_month") or 0)))
        else:
            be_cell = "<span style='color:#475569'>&#8212;</span>"

        tbl_rows += (
            "<tr>"
            "<td style='color:#78909c;font-size:.85em'>%s</td>"
            "<td><strong>%s</strong></td>"
            "<td style='font-family:var(--mono);font-size:.9em'>%s</td>"
            "<td style='font-family:var(--mono);font-size:.9em'>%s</td>"
            "<td>%s</td>"
            "<td style='font-family:var(--mono);font-size:.9em;color:%s'>%s / año</td>"
            "<td>%s</td>"
            "<td>%s</td>"
            "<td style='color:#64748b;font-size:.85em'>%s</td>"
            "</tr>"
        ) % (
            r["proto"], r["sym"],
            fmt_usd(r["entry_net"]),
            fmt_usd(r["net_usd"]),
            roi_bar,
            ann_c, ann_s,
            buf_cell,
            be_cell,
            days_s
        )

    # Totales
    total_invested = sum(r["entry_net"] for r in rows)
    total_net      = sum(r["net_usd"] for r in rows)
    total_delta    = total_net - total_invested
    total_roi      = total_delta / abs(total_invested) * 100 if total_invested else 0
    tot_sign = "+" if total_delta >= 0 else ""
    tot_col  = "#34d399" if total_delta >= 0 else "#f87171"
    tbl_rows += (
        "<tr style='border-top:2px solid #253d58;font-weight:700'>"
        "<td colspan='2' style='color:#94a3b8'>TOTAL loopings</td>"
        "<td style='font-family:var(--mono);font-size:.9em'>%s</td>"
        "<td style='font-family:var(--mono);font-size:.9em'>%s</td>"
        "<td colspan='5' style='font-family:var(--mono);font-size:.9em;color:%s'>%s%s (%.1f%%)</td>"
        "</tr>"
    ) % (fmt_usd(total_invested), fmt_usd(total_net), tot_col, tot_sign, fmt_usd(total_delta), total_roi)

    return (
        "<!-- CAPITAL EFFICIENCY -->\n<div class='section' id='sec-eficiencia'>\n"
        "<h2>&#128200; Eficiencia del Capital por Posici&#243;n</h2>\n"
        "<table class='t' style='font-size:.92em'>"
        "<thead><tr>"
        "<th>Protocolo</th><th>Token</th>"
        "<th>Capital invertido %s</th>"
        "<th>Valor actual neto</th>"
        "<th>ROI</th>"
        "<th>ROI anualizado %s</th>"
        "<th>Colch&#243;n liq. %s</th>"
        "<th>Coste deuda %s</th>"
        "<th>D&#237;as</th>"
        "</tr></thead><tbody>%s</tbody></table>"
        "\n</div>\n"
    ) % (
        tip("Capital invertido en la posición", "Capital invertido = todo lo que has puesto de tu bolsillo desde la apertura real (colateral aportado − préstamos que te llevaste + repagos con fondos propios), reconstruido operación a operación desde la blockchain y valorado al precio de cada momento. Re-apalancar o desapalancar no cuenta como capital; las liquidaciones tampoco (su pérdida ya está en el neto)."),
        tip("ROI anualizado = ROI total / días × 365. Compara eficiencia entre posiciones de distinta antigüedad."),
        tip("Caída del colateral que liquida la posición",
            "Kamino/Jup: (precio_actual − precio_liq) / precio_actual. "
            "AAVE: 1 − 1/HF (deuda estable, colateral volátil)."),
        tip("Subida mensual del colateral necesaria para cubrir el interés de la deuda",
            "Todos los protocolos: (coste de la deuda − rendimiento del colateral) / 12, con los tipos "
            "actuales (AAVE desde sus contratos; Kamino y Jupiter Lend desde Jupiter Portfolio). "
            "'autofinanciado' = el supply rinde más que el coste de la deuda."),
        tbl_rows
    )


# ── Umbrales de desapalancamiento (gestión de la cola izquierda) ─────────────

def _position_buffers(kamino_data, jup_lend, aave_arb, aave_base):
    """Colchón de liquidación y plan de desapalancamiento por posición.

    Regla: si el colchón cae bajo DELEVERAGE_BUFFER_MIN, repagar deuda hasta
    devolverlo a DELEVERAGE_BUFFER_TARGET. Con deuda estable el repago al tocar
    el umbral es una fracción fija de la deuda: 1 − (1−target)/(1−min).
    Devuelve dicts: label, buffer_pct, act_px/act_drop_pct, dist_pct,
    repay_usd, triggered, sym."""
    m = DELEVERAGE_BUFFER_MIN / 100
    t = DELEVERAGE_BUFFER_TARGET / 100
    frac_trigger = 1 - (1 - t) / (1 - m)
    out = []

    _kam_ids = set(id(k) for k in (kamino_data or []))
    for k in list(kamino_data or []) + list(jup_lend or []):
        deps = k.get("dep_tokens") or []
        bors = k.get("bor_tokens") or []
        if not deps:
            continue
        tok0   = deps[0]
        sym    = tok0.get("sym", "?")
        cur_px = float(tok0.get("price") or 0)
        liq_px = float(k.get("liq_price") or 0)
        debt   = float(k.get("borrowed_usd", 0))
        if liq_px <= 0 and sym not in STABLES and debt > 0:
            _lt  = float(tok0.get("liquidation_ltv") or 0) or KAMINO_LT.get(sym, 0.75)
            _amt = float(tok0.get("amount") or 0)
            if _amt > 0 and _lt > 0:
                liq_px = debt / (_amt * _lt)
        if liq_px <= 0 or cur_px <= 0 or debt <= 0:
            continue
        proto  = "Kamino" if id(k) in _kam_ids else "Jup Lend"
        label  = "%s %s/%s" % (proto, {"wSOL": "SOL"}.get(sym, sym),
                               bors[0].get("sym", "?") if bors else "—")
        buffer = (cur_px - liq_px) / cur_px * 100
        act_px = liq_px / (1 - m)
        triggered = buffer < DELEVERAGE_BUFFER_MIN
        repay = (debt * (1 - cur_px * (1 - t) / liq_px) if triggered
                 else debt * frac_trigger)
        out.append({"label": label, "pk": (k.get("pubkey") or "")[:8], "sym": {"wSOL": "SOL"}.get(sym, sym),
                    "buffer_pct": buffer, "act_px": act_px,
                    "dist_pct": (cur_px - act_px) / cur_px * 100,
                    "act_drop_pct": None, "repay_usd": max(0.0, repay),
                    "triggered": triggered})

    hf_trigger = 1 / (1 - m)
    for chain, aave in [("Arb", aave_arb), ("Base", aave_base)]:
        if not aave:
            continue
        hf   = aave.get("health_factor")
        debt = float(aave.get("debt_usd", 0))
        if not hf or hf <= 0 or debt <= 0:
            continue
        buffer    = max(0.0, (1 - 1 / hf) * 100)
        triggered = hf <= hf_trigger
        repay = (debt * (1 - hf * (1 - t)) if triggered else debt * frac_trigger)
        out.append({"label": "AAVE %s" % chain, "sym": None,
                    "buffer_pct": buffer, "act_px": None,
                    "dist_pct": None,
                    "act_drop_pct": (1 - hf_trigger / hf) * 100 if not triggered else 0.0,
                    "repay_usd": max(0.0, repay), "triggered": triggered})

    out.sort(key=lambda r: r["buffer_pct"])
    return out


def _render_deleverage_table(buffers):
    """Tabla de umbrales de desapalancamiento (dentro de la sección Stress)."""
    if not buffers:
        return ""
    rows = ""
    for b in buffers:
        if b["triggered"]:
            badge = "<span class='r' style='padding:2px 8px;border-radius:4px;font-weight:700'>ACTUAR</span>"
        elif b["buffer_pct"] < DELEVERAGE_BUFFER_MIN + 5:
            badge = "<span class='y' style='padding:2px 8px;border-radius:4px;font-weight:600'>VIGILAR</span>"
        else:
            badge = "<span class='g' style='padding:2px 8px;border-radius:4px'>OK</span>"
        b_col = ("#f87171" if b["triggered"]
                 else "#fbbf24" if b["buffer_pct"] < DELEVERAGE_BUFFER_MIN + 5 else "#34d399")
        if b["act_px"] is not None:
            _debt_sym = b["label"].rsplit("/", 1)[-1] if "/" in b["label"] else ""
            _vnote = ((", con %s a precio actual" % _debt_sym)
                      if _debt_sym and _debt_sym not in STABLES and not b["label"].startswith("AAVE") else "")
            act_s = ("<strong style='font-family:var(--mono)'>%s/%s</strong>"
                     "<span style='color:#546e7a;font-size:.85em'> (a &minus;%.1f%% de aqu&#237;%s)</span>"
                     % (fmt_usd(b["act_px"]), b["sym"], max(0.0, b["dist_pct"]), _vnote))
        else:
            act_s = ("<strong style='font-family:var(--mono)'>colateral &minus;%.1f%%</strong>"
                     % max(0.0, b["act_drop_pct"]))
        rows += (
            "<tr>"
            "<td><strong>%s</strong></td>"
            "<td style='font-family:var(--mono);color:%s;font-weight:600'>%.1f%%</td>"
            "<td>%s</td>"
            "<td style='font-family:var(--mono)'>%s</td>"
            "<td>%s</td>"
            "</tr>"
        ) % (b["label"], b_col, b["buffer_pct"], act_s,
             fmt_usd(b["repay_usd"]), badge)

    return (
        "<h3 style='margin-top:22px'>Umbrales de desapalancamiento %s</h3>"
        "<p style='color:#546e7a;font-size:.88em;margin-bottom:10px'>"
        "Regla: si el colch&oacute;n cae bajo el <strong>%.0f%%</strong>, repagar deuda "
        "hasta devolverlo al <strong>%.0f%%</strong> &mdash; salida parcial elegida "
        "antes de que la liquidaci&oacute;n decida por ti.</p>"
        "<table class='t' style='font-size:.92em'>"
        "<thead><tr>"
        "<th>Posici&#243;n</th><th>Colch&#243;n actual</th>"
        "<th>Umbral de acci&#243;n</th><th>Repago al activarse %s</th><th>Estado</th>"
        "</tr></thead><tbody>%s</tbody></table>"
    ) % (
        tip("Precio del colateral al que el colchón toca el mínimo del %.0f%%"
            % DELEVERAGE_BUFFER_MIN,
            "P_acción = P_liq / (1 − %.2f). En AAVE se expresa como caída del colateral "
            "(HF ≤ %.3f)." % (DELEVERAGE_BUFFER_MIN / 100, 1 / (1 - DELEVERAGE_BUFFER_MIN / 100))),
        DELEVERAGE_BUFFER_MIN, DELEVERAGE_BUFFER_TARGET,
        tip("Deuda a repagar en el umbral para devolver el colchón al %.0f%%"
            % DELEVERAGE_BUFFER_TARGET,
            "Repago = deuda × (1 − (1−%.2f)/(1−%.2f)) ≈ %.1f%% de la deuda. "
            "Alternativa: añadir colateral (≈ 1.8× el repago para el mismo efecto)."
            % (DELEVERAGE_BUFFER_TARGET / 100, DELEVERAGE_BUFFER_MIN / 100,
               (1 - (1 - DELEVERAGE_BUFFER_TARGET / 100) / (1 - DELEVERAGE_BUFFER_MIN / 100)) * 100)),
        rows,
    )


# ── Stress test: portfolio ante caídas del colateral volátil ─────────────────

def _render_stress_test(kamino_data, jup_lend, aave_arb, aave_base,
                        wallet_tokens, orca_data, prices, grand_total):
    """Tabla de escenarios: valor del portfolio si el colateral volátil cae
    −10/−20/−30/−50%. Deuda en estables constante; la deuda volátil (p.ej.
    cbBTC prestado) también se reescala. Posiciones con liq_price conocido se
    marcan LIQ cuando el precio sacudido lo cruza; AAVE cuando HF' ≤ 1.
    Valores teóricos: no descuentan penalización ni slippage de liquidación."""
    positions = []   # cada una: label, dep[(sym,usd)], bor[(sym,usd)], hf, liq_px, cur_px

    _kam_ids = set(id(k) for k in (kamino_data or []))
    for k in list(kamino_data or []) + list(jup_lend or []):
        deps = [(t.get("sym", "?"), float(t.get("usd", 0))) for t in (k.get("dep_tokens") or [])]
        bors = [(t.get("sym", "?"), float(t.get("usd", 0))) for t in (k.get("bor_tokens") or [])]
        if not deps:
            continue
        proto = "Kamino" if id(k) in _kam_ids else "Jup Lend"
        label = "%s %s/%s" % (proto, deps[0][0], bors[0][0] if bors else "—")
        tok0  = (k.get("dep_tokens") or [{}])[0]
        positions.append({
            "label": label, "dep": deps, "bor": bors,
            "hf": k.get("health_factor"),
            "liq_px": float(k.get("liq_price") or 0) or None,
            "cur_px": float(tok0.get("price") or 0) or None,
        })
    for chain, aave in [("Arb", aave_arb), ("Base", aave_base)]:
        if not aave:
            continue
        deps = [(t.get("sym", "?"), float(t.get("usd", 0))) for t in (aave.get("dep_tokens") or [])]
        bors = [(t.get("sym", "?"), float(t.get("usd", 0))) for t in (aave.get("bor_tokens") or [])]
        if not deps:
            continue
        positions.append({"label": "AAVE %s" % chain, "dep": deps, "bor": bors,
                          "hf": aave.get("health_factor"),
                          "liq_px": None, "cur_px": None})
    if not positions:
        return ""

    wallet_v = [(t.get("sym", "?"), float(t.get("usd", 0))) for t in (wallet_tokens or [])]
    orca_now = sum(_orca_pos_value(p, prices) for p in (orca_data or {}).get("positions", {}).values())
    # Orca LP por token (cantidades actuales): solo se reescala la parte volátil.
    # Aproximación: no modela el rebalanceo del LP dentro del rango.
    orca_toks = []
    for _p in (orca_data or {}).get("positions", {}).values():
        _e = _p.get("entry", {})
        for _sd in ("a", "b"):
            _s = _e.get("sym_" + _sd, "")
            _a = float(_p.get("cur_amount_" + _sd, _e.get("amount_" + _sd)) or 0)
            if _s and _a > 0:
                orca_toks.append((_s, _a * cg_price(_s, prices)))
    sol_now  = cg_price("SOL", prices)

    def _scaled(toks, f):
        return sum(usd * (f if sym not in STABLES else 1.0) for sym, usd in toks)

    rows = ""
    for shock in (-0.10, -0.20, -0.30, -0.50):
        f = 1.0 + shock
        total_f, hf_list, liq_labels = 0.0, [], []
        for p in positions:
            col0, bor0 = sum(u for _, u in p["dep"]), sum(u for _, u in p["bor"])
            col_f, bor_f = _scaled(p["dep"], f), _scaled(p["bor"], f)
            total_f += col_f - bor_f
            hf_f = None
            if p["hf"] and col0 > 0 and bor_f > 0:
                hf_f = p["hf"] * (col_f / col0) / (bor_f / bor0 if bor0 > 0 else 1.0)
                hf_list.append(hf_f)
            # Si la deuda es volátil (p.ej. cbBTC) también se reescala: el precio
            # de liquidación (calculado con la deuda fija) no aplica y solo
            # cuenta el HF estimado del escenario.
            _bor_volatile = any(sym not in STABLES for sym, _ in p["bor"])
            liq = (((not _bor_volatile) and p["liq_px"] and p["cur_px"]
                    and p["cur_px"] * f <= p["liq_px"])
                   or (hf_f is not None and hf_f <= 1.0))
            if liq:
                liq_labels.append(p["label"])
        total_f += _scaled(wallet_v, f) + _scaled(orca_toks, f)
        hf_min_f = min(hf_list) if hf_list else None

        delta   = total_f - grand_total
        d_pct   = delta / grand_total * 100 if grand_total else 0
        hf_col  = ("#f87171" if (hf_min_f or 9) < HEALTH_FACTOR_ALERT
                   else "#fbbf24" if (hf_min_f or 9) < HEALTH_FACTOR_WARNING else "#34d399")
        liq_html = ("<span style='color:#f87171;font-weight:600'>%d</span>"
                    "<span style='color:#78909c;font-size:.85em'> — %s</span>"
                    % (len(liq_labels), ", ".join(liq_labels))
                    if liq_labels else "<span style='color:#34d399'>ninguna</span>")
        rows += (
            "<tr>"
            "<td><strong style='color:#f87171'>&minus;%.0f%%</strong></td>"
            "<td style='font-family:var(--mono);font-size:.9em'>%s</td>"
            "<td style='font-family:var(--mono)'><strong>%s</strong></td>"
            "<td style='font-family:var(--mono);color:#f87171'>&minus;%s (%.1f%%)</td>"
            "<td style='font-family:var(--mono);color:%s'>%s</td>"
            "<td>%s</td>"
            "</tr>"
        ) % (
            abs(shock) * 100,
            fmt_usd(sol_now * f) if sol_now else "—",
            fmt_usd(total_f),
            fmt_usd(abs(delta)), d_pct,
            hf_col, ("%.2f" % hf_min_f) if hf_min_f is not None else "—",
            liq_html,
        )

    return (
        "<!-- STRESS TEST -->\n<div class='section' id='sec-stress'>\n"
        "<h2>&#129514; Stress Test &#8212; ca&#237;da del colateral vol&#225;til</h2>\n"
        "<p style='color:#546e7a;font-size:.88em;margin-bottom:12px'>"
        "Todo el colateral y deuda no-estable se reescala con la ca&#237;da; la deuda "
        "en estables se mantiene. Valores te&#243;ricos sin penalizaci&#243;n de "
        "liquidaci&#243;n &mdash; el da&#241;o real al cruzar un umbral LIQ es mayor.</p>"
        "<table class='t' style='font-size:.92em'>"
        "<thead><tr>"
        "<th>Ca&#237;da</th><th>Precio SOL</th><th>Valor portfolio %s</th>"
        "<th>&#916; vs hoy</th><th>HF m&#237;n. est. %s</th>"
        "<th>Posiciones liquidadas %s</th>"
        "</tr></thead><tbody>%s</tbody></table>\n"
        "%s\n</div>\n"
    ) % (
        tip("Colateral y deuda volátil × (1 − caída) − deuda estable, + wallets y LP reescalados"),
        tip("HF estimado = HF actual × (colateral'/colateral) ÷ (deuda'/deuda)",
            "Aproximación lineal: asume umbrales de liquidación constantes."),
        tip("Kamino/Jup: precio sacudido ≤ precio de liquidación. AAVE: HF estimado ≤ 1."),
        rows,
        _render_deleverage_table(
            _position_buffers(kamino_data, jup_lend, aave_arb, aave_base)),
    )


# ── Concentración por clase de activo ────────────────────────────────────────

_CLASS_DEFS = [
    ("SOL eco",  {"SOL", "wSOL", "mSOL", "stSOL", "jitoSOL", "bSOL"}, "#9945ff"),
    ("BTC",      {"BTC", "WBTC", "cbBTC"},                            "#f7931a"),
    ("ETH",      {"ETH", "WETH", "wstETH", "cbETH", "rETH", "weETH"}, "#627eea"),
    ("Estables", None,   "#26a17b"),   # None → usa STABLES de pm_config
    ("Otros",    None,   "#64748b"),   # resto
]

def _render_concentration(wallet_tokens, orca_data, kamino_data, jup_lend,
                          aave_arb, aave_base, prices):
    """Barra apilada de exposición neta por clase (SOL eco / BTC / ETH /
    Estables / Otros) + chips con valores. Estables netas negativas = posición
    corta en estables (deuda de los loopings) — se resalta como aviso."""
    net = {name: 0.0 for name, _, _ in _CLASS_DEFS}

    def _cls(sym):
        for name, syms, _ in _CLASS_DEFS[:3]:
            if sym in syms:
                return name
        return "Estables" if sym in STABLES else "Otros"

    def _add(sym, usd):
        net[_cls(sym)] += usd

    for t in (wallet_tokens or []):
        _add(t.get("sym", "?"), float(t.get("usd", 0)))
    for pos in (orca_data or {}).get("positions", {}).values():
        e = pos.get("entry", {})
        for side in ("a", "b"):
            sym = e.get("sym_" + side, "")
            amt = float(pos.get("cur_amount_" + side, e.get("amount_" + side)) or 0)
            if sym and amt > 0:
                _add(sym, amt * cg_price(sym, prices))
    for k in list(kamino_data or []) + list(jup_lend or []):
        for t in (k.get("dep_tokens") or []):
            _add(t.get("sym", "?"), float(t.get("usd", 0)))
        for t in (k.get("bor_tokens") or []):
            _add(t.get("sym", "?"), -float(t.get("usd", 0)))
    for aave in (aave_arb, aave_base):
        if not aave:
            continue
        for t in (aave.get("dep_tokens") or []):
            _add(t.get("sym", "?"), float(t.get("usd", 0)))
        for t in (aave.get("bor_tokens") or []):
            _add(t.get("sym", "?"), -float(t.get("usd", 0)))

    pos_total = sum(v for v in net.values() if v > 0)
    if pos_total <= 0:
        return ""

    colors = {name: c for name, _, c in _CLASS_DEFS}
    bar = "".join(
        "<span style='display:block;height:100%%;float:left;width:%.2f%%;"
        "background:%s' title='%s: %s (%.1f%%)'></span>"
        % (v / pos_total * 100, colors[name], name, fmt_usd(v), v / pos_total * 100)
        for name, v in net.items() if v > 0)

    chips = ""
    for name, v in net.items():
        if abs(v) < 0.01:
            continue
        neg   = v < 0
        v_col = "#f87171" if neg else "#cbd5e1"
        extra = (" <span style='color:#f87171;font-size:.85em'>(corto)</span>"
                 if neg and name == "Estables" else "")
        pct_s = (" &nbsp;%.1f%%" % (v / pos_total * 100)) if not neg else ""
        chips += (
            "<span style='display:inline-flex;align-items:center;gap:6px;"
            "background:#101826;border:1px solid #1c2d42;border-radius:8px;"
            "padding:5px 12px;font-size:.88em'>"
            "<span style='display:inline-block;width:9px;height:9px;border-radius:2px;"
            "background:%s'></span><span style='color:#94a3b8'>%s</span>"
            "<span style='font-family:var(--mono);color:%s'>%s%s</span>"
            "<span style='color:#546e7a;font-size:.88em'>%s</span>%s</span>"
        ) % (colors[name], name, v_col,
             "&minus;" if neg else "", fmt_usd(abs(v)), pct_s, extra)

    return (
        "<h3 style='margin-top:24px'>Concentraci&#243;n por clase de activo %s</h3>"
        "<div style='height:14px;border-radius:7px;overflow:hidden;"
        "background:#0d1826;margin-bottom:10px'>%s</div>"
        "<div style='display:flex;gap:8px;flex-wrap:wrap'>%s</div>"
    ) % (
        tip("Exposición neta por clase = depósitos − deuda, en todos los protocolos + wallets",
            "Estables en negativo = posición corta: la deuda de los loopings supera tus estables. "
            "La barra reparte solo las exposiciones positivas."),
        bar, chips,
    )


# ── Daily Telegram summary ────────────────────────────────────────────────────

def _vs_note(vs_date, days):
    """' (vs dd/mm)' si el registro comparado no es exactamente de hace `days` días."""
    if not vs_date:
        return ""
    if vs_date == (_dt.date.today() - _dt.timedelta(days=days)).isoformat():
        return ""
    return " (vs %s/%s)" % (vs_date[8:10], vs_date[5:7])

def build_alert_header(grand_total, history, kamino_data, jup_lend,
                       aave_arb, aave_base, prices):
    """Bloque con el que empieza SIEMPRE cualquier mensaje de Telegram:
    total (24h / 7d), precios y health factors de todas las posiciones."""
    d24h, p24h, _v24 = _hist_delta_ex(history, 1, grand_total)
    d7d,  p7d,  _v7  = _hist_delta_ex(history, 7, grand_total)

    def _signed(v, pct):
        if v is None:
            return "n/d"
        sign     = "+" if v >= 0 else ""
        pct_sign = "+" if v >= 0 else "-"
        return "%s%s (%s%.1f%%)" % (sign, fmt_usd(v), pct_sign, abs(pct or 0))

    if True:
        # ── Precios de tokens relevantes ─────────────────────────────────────────
        # Lista fija siempre visible + tokens extra de posiciones activas
        _FIXED_PRICES = [
            ("BTC",  "bitcoin"),
            ("ETH",  "ethereum"),
            ("SOL",  "solana"),
            ("ARB",  "arbitrum"),
            ("ORCA", "orca"),
            ("JLP",  "jupiter-perpetuals-liquidity-provider-token"),
        ]
        _seen_syms = {}  # display_name -> price  (orden: fijos primero)
        for _label, _cg_id in _FIXED_PRICES:
            px = (prices or {}).get(_cg_id, 0.0)
            if px > 0:
                _seen_syms[_label] = px

        # Añadir tokens extra de posiciones que no estén ya cubiertos
        _DISPLAY = {"wSOL": "SOL", "mSOL": "SOL", "stSOL": "SOL", "jitoSOL": "SOL",
                    "bSOL": "SOL", "cbBTC": "BTC", "WBTC": "BTC", "WETH": "ETH",
                    "cbETH": "ETH", "rETH": "ETH", "wstETH": "ETH"}
        all_pos_tokens = []
        for k in list(kamino_data or []) + list(jup_lend or []):
            all_pos_tokens += (k.get("dep_tokens") or []) + (k.get("bor_tokens") or [])
        for aave in [aave_arb, aave_base]:
            if aave:
                all_pos_tokens += (aave.get("dep_tokens") or []) + (aave.get("bor_tokens") or [])
        for t in all_pos_tokens:
            sym = t.get("sym", "")
            if not sym or sym in STABLES:
                continue
            label = _DISPLAY.get(sym, sym)
            if label not in _seen_syms:
                px = cg_price(sym, prices or {})
                if px > 0:
                    _seen_syms[label] = px

        price_lines = []
        for label, px in _seen_syms.items():
            price_lines.append("  %s: %s" % (label, fmt_usd(px)))


    all_hf = []
    _kam_ids = set(id(k) for k in (kamino_data or []))
    for k in list(kamino_data or []) + list(jup_lend or []):
        hf = k.get("health_factor")
        if hf is not None:
            deps = [t["sym"] for t in (k.get("dep_tokens") or []) if t.get("sym")]
            bors = [t["sym"] for t in (k.get("bor_tokens") or []) if t.get("sym")]
            proto = "Kamino" if id(k) in _kam_ids else "Jup Lend"
            all_hf.append((hf, proto + (" %s/%s" % (deps[0], bors[0]) if (deps and bors) else "")))
    for ch, aave in [("Arb", aave_arb), ("Base", aave_base)]:
        if aave and aave.get("health_factor") is not None:
            all_hf.append((aave["health_factor"], "AAVE %s" % ch))
    all_hf.sort()

    out = [
        "\U0001f4b0 Total: <b>%s</b>" % fmt_usd(grand_total),
        "└ 24h: %s%s" % (_signed(d24h, p24h), _vs_note(_v24, 1)),
        "└ 7d: %s%s" % (_signed(d7d, p7d), _vs_note(_v7, 7)),
    ]
    if _seen_syms:
        out += ["", "\U0001f7e2 Precios:"]
        out += ["%s: %s" % (lbl, fmt_usd(px)) for lbl, px in _seen_syms.items()]
    if all_hf:
        out += ["", "❤️ Health Factors:"]
        for hf, lbl in all_hf:
            icon = "\U0001f6a8" if hf < HEALTH_FACTOR_ALERT else ("⚠️" if hf < HEALTH_FACTOR_WARNING else "✅")
            out.append("%s %s: %.3f" % (icon, lbl, hf))
    return "\n".join(out)


def send_daily_summary(pstate, grand_total, history, kamino_data, jup_lend,
                       aave_arb, aave_base, prices, orca_data=None, fetch_errors=None,
                       rewards=None):
    """Envía resumen de portfolio a Telegram en cada ejecución (cada 10 min)."""

    has_errors = bool(fetch_errors)

    # Cambio vs ayer
    d24h, p24h, _v24 = _hist_delta_ex(history, 1, grand_total)
    d7d,  p7d,  _v7  = _hist_delta_ex(history, 7, grand_total)

    def _signed(v, pct):
        if v is None:
            return "n/d"
        sign     = "+" if v >= 0 else ""
        pct_sign = "+" if v >= 0 else "-"
        return "%s%s (%s%.1f%%)" % (sign, fmt_usd(v), pct_sign, abs(pct))

    # HF mínimo
    all_hf = []
    _kam_ids = set(id(k) for k in (kamino_data or []))
    for k in list(kamino_data or []) + list(jup_lend or []):
        hf = k.get("health_factor")
        if hf is not None:
            deps = [t["sym"] for t in (k.get("dep_tokens") or []) if t.get("sym")]
            bors = [t["sym"] for t in (k.get("bor_tokens") or []) if t.get("sym")]
            proto = "Kamino" if id(k) in _kam_ids else "Jup Lend"
            label = proto + (" %s/%s" % (deps[0], bors[0]) if (deps and bors) else "")
            all_hf.append((hf, label))
    for ch, aave in [("Arb", aave_arb), ("Base", aave_base)]:
        if aave and aave.get("health_factor") is not None:
            all_hf.append((aave["health_factor"], "AAVE %s" % ch))

    hf_lines = []
    if all_hf:
        all_hf.sort()
        for hf, lbl in all_hf:
            icon = "\U0001f6a8" if hf < HEALTH_FACTOR_ALERT else ("⚠️" if hf < HEALTH_FACTOR_WARNING else "✅")
            hf_lines.append("  %s %s: %.3f" % (icon, lbl, hf))

    # Interés acumulado total
    total_interest = 0.0
    kam_entries = pstate.get("kamino_entries", {})
    for k in list(kamino_data or []) + list(jup_lend or []):
        pk    = k.get("pubkey", "")
        entry = kam_entries.get(pk, {})
        _ei = estimated_interest(float(k.get("borrowed_usd", 0)), k.get("borrow_apy"),
                                 entry.get("first_seen", ""))
        if _ei:
            total_interest += _ei[0]
        else:
            entry_bor = float(entry.get("entry_bor_usd") or 0)
            cur_bor   = float(k.get("borrowed_usd", 0))
            if entry_bor > 0 and cur_bor > entry_bor:
                total_interest += max(0.0, cur_bor - entry_bor)

    # Posiciones cerca del objetivo
    near_target = []
    aave_entries = pstate.get("aave_entries", {})
    from pm_fetch import avg_entry_price
    for k in list(kamino_data or []) + list(jup_lend or []):
        pk    = k.get("pubkey", "")
        entry = kam_entries.get(pk, {})
        sym   = entry.get("dep_token_sym", "")
        if not sym or sym in STABLES:
            continue
        dep_evs_nt = entry.get("dep_events") or []
        _hist_done_nt = entry.get("dep_history_fetched", False)
        if (not _hist_done_nt and len(dep_evs_nt) == 1
                and dep_evs_nt[0]["date"] == entry.get("first_seen", "")):
            continue
        avg_px = avg_entry_price(entry)
        if not avg_px or avg_px <= 0:
            continue
        cur_px = cg_price(sym, prices)
        if cur_px <= 0:
            continue
        target_px = avg_px * (1 + ROI_TARGET)
        pct_done  = (cur_px - avg_px) / (target_px - avg_px) * 100 if target_px > avg_px else 0
        if pct_done >= 70:
            sym_d = "SOL" if sym == "wSOL" else sym
            icon  = "\U0001f3af" if pct_done >= 100 else "\U0001f4c8"
            near_target.append("  %s %s %.0f%% del objetivo" % (icon, sym_d, pct_done))

    # ── Posiciones LP Orca ────────────────────────────────────────────────────
    def _lp_px(s):
        return cg_price(s, prices or {})

    lp_section = []
    if orca_data:
        positions = orca_data.get("positions", {})
        lp_total  = 0.0
        pos_lines = []
        for _, pos in positions.items():
            pair     = pos.get("pair", "—")
            e        = pos.get("entry", {})
            entry_v  = float(e.get("value_usd") or 0)
            sym_a    = e.get("sym_a", "")
            sym_b    = e.get("sym_b", "")
            harvests = pos.get("harvests", [])
            harv_v   = sum(float(h.get("value_usd") or 0) for h in harvests)
            fee_r_a  = pos.get("pending_fee_a_raw") or pos.get("fee_owed_a_raw", 0) or 0
            fee_r_b  = pos.get("pending_fee_b_raw") or pos.get("fee_owed_b_raw", 0) or 0
            unclaim  = (_orca_fee_usd(fee_r_a, sym_a, prices or {})
                        + _orca_fee_usd(fee_r_b, sym_b, prices or {}))

            # Valor actual
            if pos.get("cur_value_usd"):
                cur_v = float(pos["cur_value_usd"])
            else:
                amt_a = float(pos.get("cur_amount_a", e.get("amount_a")) or 0)
                amt_b = float(pos.get("cur_amount_b", e.get("amount_b")) or 0)
                est   = amt_a * _lp_px(sym_a) + amt_b * _lp_px(sym_b)
                cur_v = est if est > 0 else entry_v
            lp_total += cur_v

            # Estado / rango
            status   = pos.get("status", "")
            in_range = pos.get("in_range")
            if in_range is None:
                in_range = status == "IN_RANGE"
            near_edge = (status == "NEAR_EDGE")
            icon = "\U0001f7e2" if in_range else ("\U0001f7e1" if near_edge else "\U0001f534")

            # PnL total (valor actual + todas las fees - valor entrada)
            total_fees = harv_v + unclaim
            pnl       = cur_v - entry_v + total_fees
            pnl_sign     = "+" if pnl >= 0 else "\u2212"
            pnl_pct_sign = "+" if pnl >= 0 else "-"
            pnl_pct      = pnl / entry_v * 100 if entry_v > 0 else 0.0

            # Posición dentro del rango (%)
            rng_str = ""
            tc = pos.get("tick_current")
            tl = pos.get("tick_lower")
            tu = pos.get("tick_upper")
            if tc is not None and tl is not None and tu is not None:
                span = tu - tl
                if span > 0:
                    rng_pct = max(0.0, min(100.0, (tc - tl) / span * 100))
                    rng_str = " · Rng: %.0f%%" % rng_pct

            # Línea principal
            line1 = "%s <b>%s</b>  %s  PnL: %s%s (%s%.1f%%)" % (
                icon, pair, fmt_usd(cur_v),
                pnl_sign, fmt_usd(abs(pnl)),
                pnl_pct_sign, abs(pnl_pct),
            )
            if not in_range:
                line1 += "  ⚠️ Fuera de rango"

            # Línea de fees (solo si hay algo que mostrar)
            fee_parts = []
            if harv_v > 0.01:
                fee_parts.append("%s cosech." % fmt_usd(harv_v))
            if unclaim > 0.01:
                fee_parts.append("%s pend." % fmt_usd(unclaim))
            line2 = ""
            if fee_parts or rng_str:
                fee_txt = ("Fees: " + " + ".join(fee_parts)) if fee_parts else ""
                line2   = "     %s%s" % (fee_txt, rng_str)

            pos_lines.append("  " + line1)
            if line2:
                pos_lines.append("  " + line2)

        if pos_lines:
            lp_section.append("\U0001f3ca <b>LPs Orca</b>  %s" % fmt_usd(lp_total))
            lp_section.extend(pos_lines)

    # Construir mensaje
    # send_telegram usa parse_mode=HTML: negritas con <b>, no con *asteriscos*
    # Cabecera común a todos los mensajes (total, precios, health factors)
    lines = [
        build_alert_header(grand_total, history, kamino_data, jup_lend,
                           aave_arb, aave_base, prices),
        "",
        "\U0001f4ca <b>Resumen diario Portfolio DeFi</b>",
        "",
    ]
    if lp_section:
        lines.extend(lp_section)
        lines.append("")
    if near_target:
        lines.append("\U0001f3c6 Cerca del objetivo (+75%):")
        lines.extend(near_target)
        lines.append("")
    # Avisos agrupados (ALERT_DIGEST): todo lo que está en alerta, una vez al día
    if ALERT_DIGEST:
        _dg = []
        _n_warn = sum(1 for _h, _l in all_hf if HEALTH_FACTOR_ALERT <= _h < HEALTH_FACTOR_WARNING)
        if _n_warn:
            _dg.append("  \u2022 %d posici\u00f3n(es) con HF por debajo de %.1f (ver Health Factors)" % (_n_warn, HEALTH_FACTOR_WARNING))
        if history:
            _pk = max(h["total"] for h in history)
            _dd = (grand_total - _pk) / _pk * 100 if _pk > 0 else 0
            if _dd <= -DRAWDOWN_ALERT_PCT:
                _dg.append("  \u2022 Drawdown %.1f%% desde el m\u00e1ximo (%s)" % (_dd, fmt_usd(_pk)))
        _rk = portfolio_risk_metrics(kamino_data, jup_lend, aave_arb, aave_base)
        if _rk and _rk.get("ltv_pct") is not None and _rk["ltv_pct"] >= LTV_ALERT_PCT:
            _dg.append("  \u2022 LTV global %.1f%% (umbral %.0f%%)" % (_rk["ltv_pct"], LTV_ALERT_PCT))
        _apys = [h.get("apy") for h in (history or []) if h.get("apy") is not None]
        _st = 0
        for _v in reversed(_apys):
            if _v < 0:
                _st += 1
            else:
                break
        if _st >= APY_NEG_DAYS_ALERT:
            _dg.append("  \u2022 APY neto negativo %d d\u00edas seguidos (hoy %.1f%%)" % (_st, _apys[-1]))
        for _b in _position_buffers(kamino_data, jup_lend, aave_arb, aave_base):
            if _b["buffer_pct"] < DELEVERAGE_BUFFER_MIN + 5:
                _dg.append("  \u2022 %s: colch\u00f3n %.1f%% (umbral de acci\u00f3n %.0f%%)" % (_b["label"], _b["buffer_pct"], DELEVERAGE_BUFFER_MIN))
        if _dg:
            lines.append("\u26a0\ufe0f En alerta:")
            lines.extend(_dg)
            lines.append("")
    # G/P por posición desde la apertura (capital propio vs valor actual)
    _gp_lines, _gp_tot_n, _gp_tot_c = [], 0.0, 0.0
    _ke = pstate.get("kamino_entries", {})
    _kids = set(id(x) for x in (kamino_data or []))
    for k in list(kamino_data or []) + list(jup_lend or []):
        _e = _ke.get(k.get("pubkey", ""), {})
        _c = invested_usd(_e)
        if _c <= 0:
            continue
        _n = float(k.get("net_usd") or 0)
        _d = [t["sym"] for t in (k.get("dep_tokens") or []) if t.get("sym")]
        _b = [t["sym"] for t in (k.get("bor_tokens") or []) if t.get("sym")]
        _lbl = ("Kamino" if id(k) in _kids else "Jup") + (" %s/%s" % (_d[0], _b[0]) if _d and _b else "")
        _gp_lines.append("  %s %s: %s%s (%+.1f%%)" % ("\U0001f7e2" if _n >= _c else "\U0001f534", _lbl,
                         "+" if _n >= _c else "\u2212", fmt_usd(abs(_n - _c)), (_n - _c) / _c * 100))
        _gp_tot_n += _n; _gp_tot_c += _c
    for _ch, _a in [("Arbitrum", aave_arb), ("Base", aave_base)]:
        _c = invested_usd(pstate.get("aave_entries", {}).get(_ch, {}))
        if not _a or _c <= 0:
            continue
        _n = float(_a.get("net_usd") or 0)
        _gp_lines.append("  %s AAVE %s: %s%s (%+.1f%%)" % ("\U0001f7e2" if _n >= _c else "\U0001f534", _ch,
                         "+" if _n >= _c else "\u2212", fmt_usd(abs(_n - _c)), (_n - _c) / _c * 100))
        _gp_tot_n += _n; _gp_tot_c += _c
    if _gp_lines:
        lines.append("\U0001f4c8 G/P desde la apertura:")
        lines.extend(_gp_lines)
        _gt = _gp_tot_n - _gp_tot_c
        lines.append("  <b>Total: %s%s (%+.1f%%)</b> sobre %s invertidos" % (
            "+" if _gt >= 0 else "\u2212", fmt_usd(abs(_gt)), _gt / _gp_tot_c * 100, fmt_usd(_gp_tot_c)))
        lines.append("")
    if rewards:
        lines.append("\U0001f381 Recompensas por reclamar: <b>%s</b>" % fmt_usd(sum(r["usd"] for r in rewards)))
        for r in rewards:
            lines.append("  • %s: %s %s (%s)" % (r["platform"], fmt_amount(r["amount"]), r["sym"], fmt_usd(r["usd"])))
        lines.append("")
    if fetch_errors:
        lines.append("⚠️ Datos no disponibles (fallo API):")
        for proto, err in fetch_errors.items():
            lines.append("  • %s: %s" % (proto, err))
        lines.append("")
    lines.append("\U0001f550 %s" % now_utc())

    msg = "\n".join(lines)
    return send_telegram(msg, header=False)   # ya empieza con la cabecera


# ── Feature 8: P&L delta helpers ─────────────────────────────────────────────

def _hist_delta(history, days, current=None):
    """Compatibilidad: (delta, pct) sin la fecha comparada."""
    r = _hist_delta_ex(history, days, current)
    return r[0], r[1]

def _hist_delta_ex(history, days, current=None):
    """Returns (delta_usd, pct) comparing current total to ~N days ago.
    Returns (None, None) if no entry exists within an acceptable window.

    Ventana de búsqueda: [target_date - tolerance, target_date]
    donde tolerance = max(3, days // 2) días.
    Esto evita comparar con entradas demasiado antiguas cuando hay huecos
    en el historial (p.ej. el monitor no corrió varios días seguidos).
    """
    # current: valor actual del portfolio. Si no se pasa, se usa el último
    # registro del historial (puede ir un ciclo por detrás del valor real).
    if not history:
        return None, None, None
    if current is None:
        if len(history) < 2:
            return None, None, None
        current = history[-1]["total"]
    now_dt      = _dt.datetime.now()      # fecha local, igual que el historial y el resumen
    target_dt   = now_dt - _dt.timedelta(days=days)
    target_date = target_dt.strftime("%Y-%m-%d")
    tolerance   = max(3, days // 2)          # ej: 24h→3d, 7d→3d, 30d→15d
    min_date    = (target_dt - _dt.timedelta(days=tolerance)).strftime("%Y-%m-%d")

    past = None
    for h in history:
        if min_date <= h["date"] <= target_date:
            past = h   # el más reciente dentro de la ventana (history está ordenado asc)

    if past is None or past["date"] >= now_dt.strftime("%Y-%m-%d"):
        return None, None, None
    delta = current - past["total"]
    pct   = delta / abs(past["total"]) * 100 if past["total"] else 0
    return delta, pct, past["date"]

def _delta_chip(delta, pct, vs_date=None, days=None):
    """Small HTML chip for a P&L delta value. Si el registro comparado no es
    exactamente de hace `days` días (huecos en el historial), indica la fecha."""
    _note = ""
    if vs_date and days:
        _exp = (_dt.date.today() - _dt.timedelta(days=days)).isoformat()
        if vs_date != _exp:
            _note = ("<span style='color:#64748b;font-size:.75em;margin-left:4px'>vs %s/%s</span>"
                     % (vs_date[8:10], vs_date[5:7]))
    if delta is None:
        return "<span style='color:#475569;font-family:var(--mono)'>&#8212;</span>"
    sign     = "+" if delta >= 0 else ""
    pct_sign = "+" if delta >= 0 else "-"
    color    = "#34d399" if delta >= 0 else "#f87171"
    return (
        "<span style='color:%s;font-family:var(--mono);font-weight:600'>%s%s</span>"
        "<span style='color:#546e7a;font-size:.82em;margin-left:4px'>(%s%.1f%%)</span>"
        % (color, sign, fmt_usd(delta), pct_sign, abs(pct))) + _note


# ── orca_pos_value ────────────────────────────────────────────────────────────

def _orca_pos_value(pos, prices):
    if "cur_value_usd" in pos:
        return pos["cur_value_usd"]
    e = pos.get("entry", {})
    amt_a = float(pos.get("cur_amount_a", e.get("amount_a")) or 0); amt_b = float(pos.get("cur_amount_b", e.get("amount_b")) or 0)
    est = (amt_a * cg_price(e.get("sym_a", ""), prices or {})
           + amt_b * cg_price(e.get("sym_b", ""), prices or {}))
    return est if est > 0 else (e.get("value_usd") or 0)


# ── _donuts_at_target ────────────────────────────────────────────────────────

def _donuts_at_target(rows, orca_data, kamino_data, jup_lend,
                      aave_arb, aave_base, wallet_tokens, prices):
    """Dos donuts idénticos a 'Distribución por tipo de token' pero usando
    precios objetivo en lugar de precios actuales para los tokens no-estables
    con objetivo conocido."""
    _MERGE = {"wSOL": "SOL"}
    # Objetivo POR POSICIÓN (cada posición tiene su propio precio de entrada).
    # Antes se usaba el objetivo más alto de cualquier posición para el token
    # y no casaban "SOL" y "wSOL", lo que inflaba/desinflaba el total.
    _pos_tpx = {}   # (clave_posición, sym_normalizado) -> target_px
    _tpx     = {}   # sym_normalizado -> objetivo medio ponderado (para deuda volátil / resto)
    _w       = {}
    for r in rows:
        s = _MERGE.get(r["sym"], r["sym"])
        pkey = r.get("pk") or r.get("proto", "")
        _pos_tpx[(pkey, s)] = r["target_px"]
        amt = float(r.get("dep_amt") or 0)
        if amt > 0:
            _tpx[s] = _tpx.get(s, 0.0) + r["target_px"] * amt
            _w[s]   = _w.get(s, 0.0) + amt
    for s in list(_tpx):
        _tpx[s] = _tpx[s] / _w[s]

    def _tgt(sym, pos_key=None):
        s = _MERGE.get(sym, sym)
        if s in STABLES or sym in STABLES: return 1.0
        if pos_key is not None and (pos_key, s) in _pos_tpx:
            return _pos_tpx[(pos_key, s)]
        if s in _tpx:  return _tpx[s]
        return cg_price(sym, prices)

    tokens_dict = {}
    def _norm(s): return _MERGE.get(s, s)
    def _add(sym, amt, pos_key=None):
        k = _norm(sym)
        if k not in tokens_dict: tokens_dict[k] = {"amount": 0.0, "usd": 0.0}
        tokens_dict[k]["amount"] += amt
        tokens_dict[k]["usd"]    += amt * _tgt(sym, pos_key)
    def _sub(sym, amt, pos_key=None):
        k = _norm(sym)
        if k not in tokens_dict: tokens_dict[k] = {"amount": 0.0, "usd": 0.0}
        tokens_dict[k]["amount"] -= amt
        tokens_dict[k]["usd"]    -= amt * _tgt(sym, pos_key)

    for t in (wallet_tokens or []):
        sym = t.get("sym", "")
        if sym: _add(sym, float(t.get("amount", 0)))

    for pos in (orca_data or {}).get("positions", {}).values():
        e = pos.get("entry", {})
        for side in ("a", "b"):
            sym = e.get("sym_" + side, "")
            amt = float(pos.get("cur_amount_" + side, e.get("amount_" + side)) or 0)
            if sym and amt > 0: _add(sym, amt)

    for pos in list(kamino_data or []) + list(jup_lend or []):
        for t in (pos.get("dep_tokens") or []):
            sym = t.get("sym", "")
            if sym: _add(sym, float(t.get("amount", 0)), pos.get("pubkey", ""))
        for t in (pos.get("bor_tokens") or []):
            sym = t.get("sym", "")
            if sym: _sub(sym, float(t.get("amount", 0)))

    for _ch, aave in [("Arbitrum", aave_arb), ("Base", aave_base)]:
        if not aave: continue
        for t in (aave.get("dep_tokens") or []):
            sym = t.get("sym", "")
            if sym: _add(sym, float(t.get("amount", 0)), "AAVE %s" % _ch)
        for t in (aave.get("bor_tokens") or []):
            sym = t.get("sym", "")
            if sym: _sub(sym, float(t.get("amount", 0)))

    if not tokens_dict:
        return "", "", 0.0

    net_usd_tgt = sum(float(d["usd"]) for d in tokens_dict.values())
    qty_data, usd_data, debt_total = [], [], 0.0
    _used_tgt = set()
    _sym_color_tgt = {}
    for sym in sorted(tokens_dict, key=lambda s: -abs(tokens_dict[s]["usd"])):
        c = _tok_color(sym, _used_tgt)
        _used_tgt.add(c)
        _sym_color_tgt[sym] = c
    for sym, data in tokens_dict.items():
        amt = float(data["amount"]); usd = float(data["usd"])
        color = _sym_color_tgt[sym]
        if amt > 0: qty_data.append((sym, amt, color))
        if abs(usd) < 0.01: continue
        if usd > 0: usd_data.append((sym, usd, color))
        else: debt_total += abs(usd)
    if debt_total > 0:
        usd_data.append(("Deuda", debt_total, "#f87171"))

    pie_qty = (make_pie_svg(qty_data, fmt=fmt_amount,
                            center_label="ACTIVOS", center_value=str(len(qty_data)))
               if qty_data else "")
    pie_usd = (make_pie_svg(usd_data, center_label="NETO",
                            center_value=fmt_usd(net_usd_tgt))
               if usd_data else "")
    return pie_qty, pie_usd, net_usd_tgt


# ── render_potenciales ───────────────────────────────────────────────────────

def render_potenciales(prices, orca_data, kamino_data, jup_lend, aave_arb, aave_base, pstate, grand_total, wallet_tokens=None):
    """Sección 'Potenciales Ganancias': proyección del portfolio a precio objetivo (+75% ROI).

    Muestra TODAS las posiciones con precio de entrada conocido hasta que se cierren:
      - Por debajo del objetivo: ganancia potencial restante hasta precio objetivo
      - Por encima del objetivo: badge 'SUPERADO' + ganancia acumulada vs entrada
    precio_objetivo = avg_entry_price × 1.75
    """
    rows = []

    # ── Orca LP ────────────────────────────────────────────────────────────────
    for key, pos in (orca_data.get("positions") or {}).items():
        e    = pos.get("entry", {})
        pair = pos.get("pair", key[:8])
        for sym, amt_key, price_key in [
            (e.get("sym_a",""), "amount_a", "price_a_usd"),
            (e.get("sym_b",""), "amount_b", "price_b_usd"),
        ]:
            if not sym or sym in STABLES: continue
            amt      = float(e.get(amt_key) or 0)
            entry_px = float(e.get(price_key) or 0)
            if amt <= 0 or entry_px <= 0: continue
            cur_px    = cg_price(sym, prices)
            if cur_px <= 0: continue
            target_px    = entry_px * (1 + ROI_TARGET)
            above_target = cur_px >= target_px
            pct_done     = (cur_px - entry_px) / (target_px - entry_px) * 100
            gain_to_tgt  = amt * (target_px - cur_px)   # negativo si ya superó
            actual_gain  = amt * (cur_px - entry_px)    # ganancia vs entrada hoy
            rows.append({
                "proto": "Orca LP", "label": pair, "sym": sym,
                "entry_px": entry_px, "cur_px": cur_px, "target_px": target_px,
                "pct_done": pct_done, "gain_to_tgt": gain_to_tgt,
                "actual_gain": actual_gain, "above_target": above_target,
            })

    # ── Kamino + Jupiter Lend ──────────────────────────────────────────────────
    kam_entries = pstate.get("kamino_entries", {})
    _kam_set    = set(id(k) for k in (kamino_data or []))
    for k in list(kamino_data or []) + list(jup_lend or []):
        pk    = k.get("pubkey", "")
        entry = kam_entries.get(pk, {})
        sym   = entry.get("dep_token_sym", "")
        if not sym or sym in STABLES: continue
        dep_evs = entry.get("dep_events") or []
        if not dep_evs: continue
        _hd_k = entry.get("dep_history_fetched", False)
        if not _hd_k and len(dep_evs) == 1 and dep_evs[0]["date"] == entry.get("first_seen", ""): continue
        avg_px = avg_entry_price(entry)
        if not avg_px or avg_px <= 0: continue
        cur_px = cg_price(sym, prices)
        if cur_px <= 0: continue
        dep_amt = float(entry.get("last_dep_amt") or 0)
        if dep_amt <= 0: continue
        target_px    = avg_px * (1 + ROI_TARGET)
        above_target = cur_px >= target_px
        pct_done     = (cur_px - avg_px) / (target_px - avg_px) * 100
        gain_to_tgt  = dep_amt * (target_px - cur_px)
        actual_gain  = dep_amt * (cur_px - avg_px)
        proto        = "Kamino" if id(k) in _kam_set else "Jup Lend"
        rows.append({
            "proto": proto, "label": k.get("market",""), "sym": sym, "pk": pk,
            "entry_px": avg_px, "cur_px": cur_px, "target_px": target_px,
            "pct_done": pct_done, "gain_to_tgt": gain_to_tgt,
            "actual_gain": actual_gain, "above_target": above_target,
            "dep_amt":  dep_amt,
            "debt_usd": float(k.get("borrowed_usd", 0)),
            "entry_net": invested_usd(entry),
            "entry_bor_usd": float(entry.get("entry_bor_usd") or 0),
            "total_dep_tokens": sum(float(ev.get("amt", 0)) for ev in dep_evs),
        })

    # ── AAVE (Arbitrum + Base) ─────────────────────────────────────────────────
    aave_entries = pstate.get("aave_entries", {})
    for chain, aave in [("Arbitrum", aave_arb), ("Base", aave_base)]:
        if not aave: continue
        entry       = aave_entries.get(chain, {})
        tok_entries = entry.get("tokens", {})
        _col_usd    = float(aave.get("collateral_usd") or 0)
        _deb_usd    = float(aave.get("debt_usd") or 0)
        _en_total   = invested_usd(entry)
        for t in (aave.get("dep_tokens") or []):
            sym = t.get("sym", "?")
            if sym in STABLES: continue
            tok_entry = tok_entries.get(sym, {})
            dep_evs   = tok_entry.get("dep_events") or []
            if not dep_evs: continue
            _hd_a = tok_entry.get("dep_history_fetched", False)
            if not _hd_a and len(dep_evs) == 1 and dep_evs[0]["date"] == tok_entry.get("first_seen", ""): continue
            avg_px = avg_entry_price(tok_entry)
            if not avg_px or avg_px <= 0: continue
            cur_px = float(t.get("price") or 0) or cg_price(sym, prices)
            if cur_px <= 0: continue
            dep_amt = float(tok_entry.get("last_dep_amt") or t.get("amount", 0))
            if dep_amt <= 0: continue
            _dep_tok_usd  = float(t.get("usd") or dep_amt * cur_px)
            _debt_portion = (_dep_tok_usd / _col_usd * _deb_usd) if _col_usd > 0 else 0
            _entry_net_tk = (_en_total * _dep_tok_usd / _col_usd) if (_col_usd > 0 and _en_total > 0) else 0
            target_px    = avg_px * (1 + ROI_TARGET)
            above_target = cur_px >= target_px
            pct_done     = (cur_px - avg_px) / (target_px - avg_px) * 100
            gain_to_tgt  = dep_amt * (target_px - cur_px)
            actual_gain  = dep_amt * (cur_px - avg_px)
            rows.append({
                "proto": "AAVE %s" % chain, "label": sym, "sym": sym,
                "entry_px": avg_px, "cur_px": cur_px, "target_px": target_px,
                "pct_done": pct_done, "gain_to_tgt": gain_to_tgt,
                "actual_gain": actual_gain, "above_target": above_target,
                "dep_amt":   dep_amt,
                "debt_usd":  _debt_portion,
                "entry_net": _entry_net_tk,
                "entry_bor_usd": (float(entry.get("entry_debt_usd") or 0) * _dep_tok_usd / _col_usd) if _col_usd > 0 else 0.0,
                "total_dep_tokens": sum(float(ev.get("amt", 0)) for ev in dep_evs),
            })

    if not rows:
        return ""

    # ── Totales ────────────────────────────────────────────────────────────────
    pending_gain = sum(r["gain_to_tgt"] for r in rows if not r["above_target"])
    proj_total   = grand_total + pending_gain
    proj_pct     = pending_gain / grand_total * 100 if grand_total else 0
    n_superado   = sum(1 for r in rows if r["above_target"])

    # Beneficio total al objetivo = estado_al_obj - inversión inicial
    # Solo para filas con entry_net conocido (loopings con historial de entrada)
    _rows_con_en = [r for r in rows if r.get("entry_net", 0) > 0]
    total_estado_obj = sum(
        r["dep_amt"] * r["target_px"] - r["debt_usd"]
        for r in _rows_con_en)
    total_beneficio  = sum(
        r["dep_amt"] * r["target_px"] - r["debt_usd"] - r["entry_net"]
        for r in _rows_con_en)
    n_con_en = len(_rows_con_en)

    # ── Mini-tarjetas resumen ──────────────────────────────────────────────────
    _b_color = "#34d399" if total_beneficio >= 0 else "#f87171"
    _b_sign  = "+" if total_beneficio >= 0 else ""

    summary_html = (
        "<div style='display:flex;gap:12px;flex-wrap:wrap;margin-bottom:20px'>"

        "<div style='background:linear-gradient(145deg,#101826,#0d1520);border:1px solid #1c2d42;"
        "border-top:2px solid #64748b;border-radius:10px;padding:14px 20px;flex:1;min-width:160px;"
        "box-shadow:0 2px 12px rgba(0,0,0,.3)'>"
        "<div class='lbl' style='margin-bottom:4px'>Portfolio actual</div>"
        "<div style='font-size:1.5em;font-weight:700;font-family:var(--mono);"
        "font-variant-numeric:tabular-nums'>%s</div>"
        "</div>"

        "<div style='background:linear-gradient(145deg,#101826,#0d1520);border:1px solid #253d58;"
        "border-top:2px solid #38bdf8;border-radius:10px;padding:14px 20px;flex:1;min-width:160px;"
        "box-shadow:0 2px 12px rgba(0,0,0,.3)'>"
        "<div class='lbl' style='margin-bottom:4px'>Valor al cierre (+75%%) %s</div>"
        "<div style='font-size:1.5em;font-weight:700;font-family:var(--mono);color:#38bdf8;"
        "font-variant-numeric:tabular-nums'>%s</div>"
        "<div style='font-size:.86em;color:#546e7a;margin-top:3px'>"
        "+%.1f%% vs hoy &nbsp;&#183;&nbsp; %d ya superaron</div>"
        "</div>"

        "<div style='background:linear-gradient(145deg,#0a1e14,#0d1520);border:1px solid #0d3a22;"
        "border-top:2px solid %s;border-radius:10px;padding:14px 20px;flex:1;min-width:160px;"
        "box-shadow:0 2px 12px rgba(0,0,0,.3)'>"
        "<div class='lbl' style='margin-bottom:4px'>Ganancia al cierre vs entrada %s</div>"
        "<div style='font-size:1.5em;font-weight:700;font-family:var(--mono);color:%s;"
        "font-variant-numeric:tabular-nums'>%s%s</div>"
        "<div style='font-size:.86em;color:#546e7a;margin-top:3px'>"
        "sobre %d posición(es) con entrada registrada</div>"
        "</div>"

        "</div>"
    ) % (
        fmt_usd(grand_total),
        tip("Valor neto total que recibirías al cerrar todas las posiciones si se alcanza el precio objetivo.",
            "Valor al cierre = dep_amt × precio_objetivo − deuda, sumado para todas las posiciones con entrada registrada."),
        fmt_usd(proj_total),
        abs(proj_pct), n_superado,
        _b_color,
        tip("Ganancia neta al cerrar − todo el capital que has puesto en cada posición.",
            "Ganancia = Valor al cierre (cantidad × precio_obj − deuda) − capital invertido. "
            "Capital invertido = todo lo que has puesto de tu bolsillo desde la apertura real (colateral aportado − préstamos que te llevaste + repagos con fondos propios), reconstruido operación a operación desde la blockchain y valorado al precio de cada momento. Re-apalancar o desapalancar no cuenta como capital; las liquidaciones tampoco (su pérdida ya está en el neto)."),
        _b_color, _b_sign, fmt_usd(total_beneficio),
        n_con_en,
    )

    # ── Donut de tokens ganados por looping ───────────────────────────────────
    _SYM_MERGE = {"wSOL": "SOL"}
    _tok_gain_by_sym = {}
    for r in rows:
        total_dep_toks = r.get("total_dep_tokens", 0)
        if total_dep_toks <= 0 or r["target_px"] <= 0: continue
        tokens_at_close = max(0.0, r["dep_amt"] - r["debt_usd"] / r["target_px"])
        _r_entry_bor_sol = r.get("entry_bor_usd", 0) / r["entry_px"] if r.get("entry_px", 0) > 0 else 0.0
        gained = tokens_at_close - max(0.0, total_dep_toks - _r_entry_bor_sol)
        sym = _SYM_MERGE.get(r["sym"], r["sym"])
        # En USD al precio objetivo: sumar unidades de tokens distintos no tiene sentido
        _tok_gain_by_sym[sym] = _tok_gain_by_sym.get(sym, 0.0) + gained * r["target_px"]

    _used_gain = set()
    _gain_pie_data = []
    for sym, amt in sorted(_tok_gain_by_sym.items(), key=lambda x: -abs(x[1])):
        # Un donut no puede mostrar valores negativos: solo tokens ganados (>0).
        # Los perdidos se excluyen en vez de dibujarse como ganancia con abs().
        if amt < 0.0001: continue
        c = _tok_color(sym, _used_gain)
        _used_gain.add(c)
        _gain_pie_data.append((sym, amt, c))
    _pie_gain_toks = (
        make_pie_svg(_gain_pie_data, fmt=fmt_usd,
                     center_label="GANADOS", center_value=_fmt_axis_usd(sum(a for _, a, _ in _gain_pie_data)))
        if _gain_pie_data else ""
    )

    # ── Donuts a precio objetivo ───────────────────────────────────────────────
    _pie_qty, _pie_usd, _net_tgt = _donuts_at_target(
        rows, orca_data, kamino_data, jup_lend,
        aave_arb, aave_base, wallet_tokens, prices)

    _gain_donut_html = ""
    if _pie_gain_toks:
        _gain_donut_html = (
            "<div style='text-align:center'>"
            "<h3 style='margin-top:0;font-size:.88em'>Tokens ganados por looping (USD al objetivo)</h3>"
            "%s"
            "</div>"
        ) % _pie_gain_toks

    donuts_html = (
        "<div style='margin-top:4px'>"
        "<h3 style='margin-top:0'>Distribución del portfolio al precio objetivo</h3>"
        "<p style='font-size:.88em;color:#546e7a;margin-bottom:14px'>"
        "Mismos activos y deudas que en la sección General, pero valorados a precio objetivo (+75%% vs entrada) "
        "para los tokens con seguimiento. Neto total al objetivo: "
        "<strong style='color:#38bdf8'>%s</strong></p>"
        "<div style='display:flex;gap:32px;flex-wrap:wrap;align-items:flex-start'>"
        "<div style='text-align:center'><h3 style='margin-top:0;font-size:.88em'>Valor USD al objetivo</h3>%s</div>"
        "%s"
        "</div></div>\n</div>\n"
    ) % (fmt_usd(_net_tgt), _pie_usd, _gain_donut_html)

    # ── Tabla de posiciones ordenadas por rendimiento ─────────────────────────
    _sorted_rows = sorted(rows, key=lambda r: (r["above_target"], r["pct_done"]), reverse=True)
    _tbl_rows = ""
    for r in _sorted_rows:
        _pct   = r["pct_done"]
        _above = r["above_target"]
        _pct_cap = max(0.0, min(100.0, _pct))
        if _above:
            _bar_col = "#34d399"; _bar_fill = 100.0
            _status = ("<span class='g' style='padding:2px 9px;border-radius:10px;"
                       "font-size:.82em;white-space:nowrap'>SUPERADO</span>")
        elif _pct >= 75:
            _bar_col = "#fbbf24"; _bar_fill = _pct_cap
            _status = ("<span class='y' style='padding:2px 9px;border-radius:10px;"
                       "font-size:.82em'>%.0f%%</span>" % _pct)
        elif _pct >= 0:
            _bar_col = "#38bdf8"; _bar_fill = _pct_cap
            _status = ("<span class='b' style='padding:2px 9px;border-radius:10px;"
                       "font-size:.82em'>%.0f%%</span>" % _pct)
        else:
            _bar_col = "#f87171"; _bar_fill = 0.0
            _status = ("<span class='r' style='padding:2px 9px;border-radius:10px;"
                       "font-size:.82em'>%.0f%%</span>" % _pct)
        _pbar = (
            "<div style='display:inline-flex;align-items:center;gap:6px'>"
            "<div style='background:#0d1826;border:1px solid %s;border-radius:4px;"
            "height:8px;width:90px;overflow:hidden;flex-shrink:0'>"
            "<div style='width:%.1f%%;height:100%%;background:%s;border-radius:4px'>"
            "</div></div>%s</div>"
        ) % (_bar_col, _bar_fill, _bar_col, _status)
        _ag_sign = "+" if r["actual_gain"] >= 0 else "\u2212"
        _ag_col  = "#34d399" if r["actual_gain"] >= 0 else "#f87171"
        _g2t_sign = "+" if r.get("gain_to_tgt", 0) <= 0 else ""
        _g2t_col  = "#34d399" if r.get("gain_to_tgt", 0) <= 0 else "#94a3b8"
        _tbl_rows += (
            "<tr>"
            "<td style='color:#78909c;font-size:.85em;white-space:nowrap'>%s</td>"
            "<td><strong>%s</strong></td>"
            "<td style='font-family:var(--mono);font-size:.88em'>"
            "%s &rarr; <strong>%s</strong> &rarr; <span style='color:#52d97f'>%s</span>"
            "</td>"
            "<td>%s</td>"
            "<td style='color:%s;font-family:var(--mono);font-size:.9em'>%s%s</td>"
            "</tr>"
        ) % (
            r["proto"], r["sym"],
            fmt_usd(r["entry_px"]), fmt_usd(r["cur_px"]), fmt_usd(r["target_px"]),
            _pbar,
            _ag_col, _ag_sign, fmt_usd(abs(r["actual_gain"]))
        )
    ranking_html = (
        "<h3 style='margin-top:0;margin-bottom:10px'>Posiciones en seguimiento</h3>"
        "<table class='t' style='margin-bottom:20px;font-size:.91em'>"
        "<thead><tr>"
        "<th>Protocolo</th>"
        "<th>Token</th>"
        "<th>Entrada &rarr; Actual &rarr; Objetivo</th>"
        "<th style='min-width:170px'>Progreso al +75%% %s</th>"
        "<th>G/P por precio vs entrada</th>"
        "</tr></thead><tbody>%s</tbody></table>"
    ) % (
        tip("Barra = progreso desde precio de entrada hasta objetivo +75%. "
            "Azul = en camino, Naranja = cerca (&gt;75%%), Verde = superado, Rojo = por debajo de entrada."),
        _tbl_rows
    )

    return (
        "<!-- POTENCIALES -->\n<div class='section' id='sec-potenciales'>\n"
        "<h2>&#127919; Potenciales Ganancias &mdash; Objetivo +75% ROI</h2>\n"
        + summary_html
        + ranking_html
        + donuts_html
    )


# ── make_dashboard helpers ────────────────────────────────────────────────────

def _portfolio_totals(orca_data: dict, kamino_data: list, jup_data: list, jup_lend: list,
                      aave_arb: dict | None, aave_base: dict | None,
                      wallet_tokens: list, prices: dict) -> dict:
    """Compute all portfolio value totals. Returns dict with orca/kamino/jup/aave/loopings/wallet/grand."""
    orca_total     = sum(_orca_pos_value(pos, prices) for pos in orca_data.get("positions", {}).values())
    kamino_total   = sum(k["net_usd"] for k in kamino_data)
    jup_total      = (sum(k["net_usd"] for k in jup_lend)
                      + sum(p["collateral"] + p["pnl_usd"] for p in jup_data))
    aave_total     = ((aave_arb["net_usd"]  if aave_arb  else 0)
                      + (aave_base["net_usd"] if aave_base else 0))
    loopings_total = kamino_total + jup_total + aave_total
    wallet_total   = sum(float(t.get("usd", 0)) for t in wallet_tokens)
    return {
        "orca":     orca_total,
        "kamino":   kamino_total,
        "jup":      jup_total,
        "aave":     aave_total,
        "loopings": loopings_total,
        "wallet":   wallet_total,
        "grand":    orca_total + loopings_total + wallet_total,
    }


def _wallet_sub_html(wallet_tokens: list) -> str:
    """HTML de desglose de tokens en wallet (para tarjeta 'Wallets')."""
    seen: dict[str, int] = {}
    for t in wallet_tokens:
        sym = t.get("sym", "?")
        seen[sym] = seen.get(sym, 0) + 1
    parts = []
    for t in wallet_tokens:
        usd = float(t.get("usd", 0))
        if usd < 0.01:
            continue
        sym   = t.get("sym", "?")
        label = ("%s(%s)" % (sym, t["chain"])) if (t.get("chain") and seen.get(sym, 1) > 1) else sym
        parts.append("%s %s" % (label, fmt_usd(usd)))
    return " &nbsp;&#124;&nbsp; ".join(parts) if parts else "Sin tokens"


def _prices_html(prices: dict) -> str:
    """Píldoras de precio para las monedas principales."""
    name_map = {"solana": "SOL", "ethereum": "ETH", "bitcoin": "BTC",
                "orca": "ORCA", "usd-coin": "USDC"}
    tags = []
    for cg_id, label in name_map.items():
        px = prices.get(cg_id)
        if px:
            tags.append("<span class='price-pill'>%s <strong>%s</strong></span>"
                        % (label, fmt_usd(px)))
    return "".join(tags) if tags else "<span style='color:#475569'>precios no disponibles</span>"


def _delta_drawdown_row(history: list, grand_total: float) -> str:
    """Fila HTML con chips de P&L a 24h/7d/30d y drawdown desde máximo histórico."""
    d24h, p24h, v24 = _hist_delta_ex(history, 1, grand_total)
    d7d,  p7d,  v7  = _hist_delta_ex(history, 7, grand_total)
    d30d, p30d, v30 = _hist_delta_ex(history, 30, grand_total)

    peak_val = max(h["total"] for h in history) if history else grand_total
    dd_usd   = grand_total - peak_val
    dd_pct   = dd_usd / peak_val * 100 if peak_val > 0 else 0
    dd_color = "#34d399" if dd_usd >= 0 else "#f87171"
    dd_sign  = "+" if dd_usd >= 0 else "\u2212"
    dd_pct_sign = "+" if dd_usd >= 0 else "-"
    if dd_usd >= 0:
        # Hoy aún no está en el historial: un valor por encima del pico es un
        # nuevo máximo, no una "distancia desde el máximo" positiva.
        dd_chip = ("<span style='color:#34d399;font-family:var(--mono);font-weight:600'>"
                   "En m&#225;ximos</span><span style='color:#546e7a;font-size:.82em;"
                   "margin-left:4px'>(0.0%)</span>")
    else:
      dd_chip = (
        "<span style='color:%s;font-family:var(--mono);font-weight:600'>%s%s</span>"
        "<span style='color:#546e7a;font-size:.82em;margin-left:4px'>(%s%.1f%%)</span>"
    ) % (dd_color, dd_sign, fmt_usd(abs(dd_usd)), dd_pct_sign, abs(dd_pct))

    _cell = ("background:#101826;border:1px solid #1c2d42;border-radius:8px;"
             "padding:9px 14px;flex:1;min-width:100px")
    _lbl  = "font-size:.80em;color:#64748b;text-transform:uppercase;letter-spacing:.06em;margin-bottom:4px"
    return (
        "<div style='display:flex;gap:10px;flex-wrap:wrap;margin-bottom:16px;margin-top:-4px'>"
        "<div style='%s'><div style='%s'>&#9651;&nbsp;24h</div>%s</div>"
        "<div style='%s'><div style='%s'>&#9651;&nbsp;7 d&#237;as</div>%s</div>"
        "<div style='%s'><div style='%s'>&#9651;&nbsp;30 d&#237;as</div>%s</div>"
        "<div style='%s'><div style='%s'>&#8600;&nbsp;Desde m&#225;x. %s</div>%s</div>"
        "</div>"
    ) % (
        _cell, _lbl, _delta_chip(d24h, p24h, v24, 1),
        _cell, _lbl, _delta_chip(d7d,  p7d,  v7, 7),
        _cell, _lbl, _delta_chip(d30d, p30d, v30, 30),
        _cell, _lbl,
        tip("Diferencia entre el valor actual del portfolio y su máximo histórico registrado",
            "Drawdown = valor_actual - pico_histórico. Un 0% significa que estamos en máximos."),
        dd_chip,
    )


def portfolio_risk_metrics(kamino_data: list, jup_lend: list,
                           aave_arb: dict | None, aave_base: dict | None) -> dict | None:
    """Métricas de riesgo consolidadas: LTV global, deuda/colateral totales y
    HF mínimo entre todas las posiciones. None si no hay colateral."""
    col_total = (
        (aave_arb.get("collateral_usd",  0) if aave_arb  else 0) +
        (aave_base.get("collateral_usd", 0) if aave_base else 0) +
        sum(k.get("deposited_usd", 0) for k in (kamino_data or [])) +
        sum(k.get("deposited_usd", 0) for k in (jup_lend or []))
    )
    if col_total <= 0:
        return None
    deb_total = (
        (aave_arb.get("debt_usd",  0) if aave_arb  else 0) +
        (aave_base.get("debt_usd", 0) if aave_base else 0) +
        sum(k.get("borrowed_usd", 0) for k in (kamino_data or [])) +
        sum(k.get("borrowed_usd", 0) for k in (jup_lend or []))
    )
    all_hf = [k.get("health_factor") for k in list(kamino_data or []) + list(jup_lend or [])]
    all_hf += [a.get("health_factor") for a in (aave_arb, aave_base) if a]
    all_hf = [h for h in all_hf if h is not None]
    return {
        "ltv_pct":   deb_total / col_total * 100,
        "deb_total": deb_total,
        "col_total": col_total,
        "hf_min":    min(all_hf) if all_hf else None,
    }


def _csv_export_button(kamino_data: list, jup_lend: list,
                       aave_arb: dict | None, aave_base: dict | None,
                       pstate: dict) -> str:
    """Botón HTML de exportación CSV con datos embebidos como data URI."""
    import urllib.parse as _urlparse
    from pm_fetch import avg_entry_price as _avp

    today_str    = _dt.datetime.utcnow().strftime("%Y-%m-%d")
    kam_entries  = pstate.get("kamino_entries", {})
    aave_entries = pstate.get("aave_entries", {})
    rows: list[list] = [["Protocolo", "Token", "Capital USD", "Valor Actual USD",
                          "Delta USD", "ROI%", "Dias", "Entry Px", "Target Px",
                          "Colateral USD", "Deuda USD"]]
    kam_ids = set(id(k) for k in kamino_data)
    for k in list(kamino_data) + list(jup_lend):
        pk    = k.get("pubkey", "")
        entry = kam_entries.get(pk, {})
        en    = invested_usd(entry)
        sym_r = entry.get("dep_token_sym", "?")
        if sym_r == "wSOL":
            sym_r = "SOL"
        nv    = float(k.get("net_usd", 0))
        delta = nv - en
        roi   = delta / abs(en) * 100 if en else 0
        fs    = entry.get("first_seen", "")
        try:    days = max((_dt.date.today() - _dt.date.fromisoformat(fs)).days, 1)
        except: days = ""
        avg   = _avp(entry) or 0 if entry.get("dep_events") else 0
        tgt   = avg * (1 + ROI_TARGET) if avg > 0 else 0
        proto = "Kamino" if id(k) in kam_ids else "Jup Lend"
        rows.append([proto, sym_r,
                     "%.2f" % en, "%.2f" % nv, "%.2f" % delta, "%.2f" % roi,
                     str(days), "%.4f" % avg, "%.4f" % tgt,
                     "%.2f" % k.get("deposited_usd", 0), "%.2f" % k.get("borrowed_usd", 0)])
    for chain, aave in [("Arbitrum", aave_arb), ("Base", aave_base)]:
        if not aave:
            continue
        entry = aave_entries.get(chain, {})
        en    = invested_usd(entry)
        nv    = float(aave.get("net_usd", 0))
        delta = nv - en
        roi   = delta / abs(en) * 100 if en else 0
        fs    = entry.get("first_seen", "")
        try:    days = max((_dt.date.today() - _dt.date.fromisoformat(fs)).days, 1)
        except: days = ""
        rows.append(["AAVE %s" % chain, "Multi",
                     "%.2f" % en, "%.2f" % nv, "%.2f" % delta, "%.2f" % roi,
                     str(days), "", "",
                     "%.2f" % aave.get("collateral_usd", 0), "%.2f" % aave.get("debt_usd", 0)])

    csv_text = "\r\n".join(
        ",".join('"%s"' % str(c).replace('"', '""') for c in row) for row in rows)
    # BOM UTF-8 percent-encoded para que Excel detecte la codificación
    csv_uri = "data:text/csv;charset=utf-8,%EF%BB%BF" + _urlparse.quote(csv_text)
    return (
        "<div style='text-align:right;margin-bottom:10px'>"
        "<a href='%s' download='portfolio_%s.csv' "
        "style='display:inline-block;background:#101826;border:1px solid #253d58;"
        "color:#64748b;padding:7px 16px;border-radius:8px;text-decoration:none;"
        "font-size:.88em;font-family:Inter,sans-serif;transition:all .2s'>"
        "&#11015;&nbsp;Exportar CSV</a></div>"
    ) % (csv_uri, today_str)


def _rewards_html(rewards, platform=None, compact=False):
    """Bloque HTML con recompensas pendientes de reclamar (no se suman al total)."""
    rs = [r for r in (rewards or []) if platform is None or r.get("platform") == platform]
    if not rs:
        return ""
    total = sum(r["usd"] for r in rs)
    items = " &nbsp;&#183;&nbsp; ".join(
        "<strong style='font-family:var(--mono)'>%s %s</strong> (%s)%s%s" % (
            fmt_amount(r["amount"]), r["sym"], fmt_usd(r["usd"]),
            "" if platform else " &#8212; %s" % r["platform"],
            " <span style='color:#34d399'>&#10003; reclamable</span>" if r.get("claimable") else "")
        for r in rs)
    title = ("Recompensas por reclamar" if platform is None
             else "Recompensas %s por reclamar" % platform)
    return (
        "<div style='background:#10241c;border:1px solid rgba(52,211,153,.35);"
        "border-radius:10px;padding:9px 16px;margin:%s;color:#cbd5e1;font-size:.9em'>"
        "&#127873;&nbsp;<strong>%s: %s</strong> &nbsp;&#8212;&nbsp; %s "
        "<span style='color:#64748b'>(no incluidas en el total hasta que las reclames)</span></div>"
    ) % ("0 0 16px 0" if compact else "8px 0 14px 0", title, fmt_usd(total), items)


def _loopings_sections_html(kamino_data: list, jup_lend: list, jup_data: list,
                             aave_arb: dict | None, aave_base: dict | None,
                             pstate: dict, prices: dict, rewards=None) -> str:
    """HTML de todas las subsecciones de loopings (Kamino, Jup Lend, Jup Perps, AAVE)."""
    aave_entries  = pstate.get("aave_entries", {})
    kam_entries   = pstate.get("kamino_entries", {})
    kamino_html   = render_kamino(kamino_data, kam_entries, prices)
    jup_lend_html = render_kamino(jup_lend, kam_entries, prices)
    jup_html      = render_jupiter(jup_data)
    aave_arb_h    = render_aave(aave_arb,  "Arbitrum", aave_entries, prices)
    aave_base_h   = render_aave(aave_base, "Base",     aave_entries, prices)
    parts = []
    if kamino_data:
        parts.append("<h3>Kamino Finance</h3>\n" + _rewards_html(rewards, "Kamino") + kamino_html)
    if jup_lend:
        parts.append("<h3 style='margin-top:20px'>Jupiter Lend</h3>\n" + _rewards_html(rewards, "Jupiter") + jup_lend_html)
    if jup_data:
        parts.append("<h3 style='margin-top:20px'>Jupiter Perpetuals</h3>\n" + jup_html)
    if aave_arb:
        parts.append("<h3 style='margin-top:20px'>AAVE v3 &#8212; Arbitrum</h3>\n" + aave_arb_h)
    if aave_base:
        parts.append("<h3 style='margin-top:20px'>AAVE v3 &#8212; Base</h3>\n" + aave_base_h)
    return "\n".join(parts) + "\n" if parts else "<p class='nd'>Sin posiciones activas</p>\n"


# ── make_dashboard ────────────────────────────────────────────────────────────

def make_dashboard(prices, orca_data, kamino_data, jup_lend, jup_data, aave_arb, aave_base,
                   pstate, wallet_tokens=None, fetch_errors=None, rewards=None):
    """Genera el HTML completo del dashboard del portfolio.
    Retorna string HTML listo para escribir a DASHBOARD_FILE.
    fetch_errors: dict protocolo→error; si no está vacío se muestra un banner
    de aviso (los totales pueden estar incompletos este ciclo)."""
    wallet_tokens = wallet_tokens or []

    error_banner = ""
    if fetch_errors:
        _err_items = " &nbsp;&#183;&nbsp; ".join(
            "<strong>%s</strong>: %s" % (p, e) for p, e in fetch_errors.items())
        error_banner = (
            "<div style='background:#2d1515;border:1px solid rgba(248,113,113,.45);"
            "border-radius:10px;padding:10px 16px;margin-bottom:16px;color:#f87171;"
            "font-size:.92em'>&#9888;&nbsp;<strong>Datos incompletos este ciclo</strong>"
            " &mdash; %s. <span style='color:#94a3b8'>Los totales pueden estar "
            "infravalorados hasta el pr&oacute;ximo ciclo.</span></div>"
        ) % _err_items
    error_banner += _rewards_html(rewards, compact=True)
    build_target_map(pstate)
    totals   = _portfolio_totals(orca_data, kamino_data, jup_data, jup_lend,
                                  aave_arb, aave_base, wallet_tokens, prices)
    grand_total    = totals["grand"]
    loopings_total = totals["loopings"]

    history   = pstate.get("history", [])
    spark     = make_history_chart_svg(history)
    pie       = make_pie_svg([
        ("Orca LP", totals["orca"],   "#7c3aed"),
        ("Kamino",  totals["kamino"], "#0ea5e9"),
        ("Jupiter", totals["jup"],    "#f59e0b"),
        ("AAVE",    totals["aave"],   "#10b981"),
        ("Wallets", totals["wallet"], "#ec4899"),
    ])
    token_dist_html    = render_token_distribution(
        wallet_tokens, orca_data, kamino_data, jup_lend, prices,
        aave_arb=aave_arb, aave_base=aave_base)
    orca_section_html  = (
        "<!-- ORCA LP -->\n<div class='section' id='sec-orca'>\n"
        "<h2>&#127754; Pools de Liquidez &#8212; Orca Whirlpools</h2>\n"
        + render_orca(orca_data, prices) + "\n</div>\n"
    ) if orca_data.get("positions") else ""
    loopings_html      = _loopings_sections_html(
        kamino_data, jup_lend, jup_data, aave_arb, aave_base, pstate, prices,
        rewards=rewards)
    capital_eff_html   = _render_capital_efficiency(
        kamino_data, jup_lend, aave_arb, aave_base, pstate, prices)
    potenciales_html   = render_potenciales(
        prices, orca_data, kamino_data, jup_lend,
        aave_arb, aave_base, pstate, grand_total, wallet_tokens)

    ts               = now_utc()
    sol_short        = WALLET_SOL[:6] + "..." + WALLET_SOL[-4:]
    evm_short        = WALLET_EVM[:6] + "..." + WALLET_EVM[-4:]
    delta_row_html   = _delta_drawdown_row(history, grand_total)
    csv_btn_html     = _csv_export_button(kamino_data, jup_lend, aave_arb, aave_base, pstate)

    # ── Hero: total grande + Δ24h + chips LTV / APY ───────────────────────────
    _d24h, _p24h = _hist_delta(history, 1, grand_total)
    _risk_m = portfolio_risk_metrics(kamino_data, jup_lend, aave_arb, aave_base)
    _apy_d  = compute_portfolio_apy(kamino_data, jup_lend, aave_arb, aave_base,
                                    pstate, grand_total)
    # Tendencias 30 días de las métricas guardadas en el historial (11-jun en
    # adelante; los días sin la clave se omiten del sparkline)
    _h30 = history[-30:]
    _spk_ltv = make_mini_spark([h.get("ltv")    for h in _h30], "#fbbf24")
    _spk_hf  = make_mini_spark([h.get("hf_min") for h in _h30], "#38bdf8")
    _spk_apy = make_mini_spark([h.get("apy")    for h in _h30], "#34d399")
    def _spk_div(s):
        return ("<div style='margin-top:3px'>%s</div>" % s) if s else ""

    hero_chips = (
        "<div class='hero-chip'><div class='lbl'>&#9651;&nbsp;24h</div>"
        "<div style='font-size:1.12em;margin-top:3px'>%s</div></div>"
    ) % _delta_chip(_d24h, _p24h)
    if _risk_m:
        _lc = ("#34d399" if _risk_m["ltv_pct"] < 50
               else "#fbbf24" if _risk_m["ltv_pct"] < 65 else "#f87171")
        hero_chips += (
            "<div class='hero-chip'><div class='lbl'>LTV Global %s</div>"
            "<div style='font-size:1.25em;font-weight:600;font-family:var(--mono);"
            "color:%s;margin-top:2px'>%.1f%%</div>"
            "<div class='sub'>%s deuda / %s colat.</div>%s</div>"
        ) % (
            tip("Loan-to-Value = Deuda total / Colateral total x 100",
                "LTV &lt;50% = conservador &nbsp;·&nbsp; 50-65% = moderado &nbsp;·&nbsp; &gt;65% = riesgo elevado"),
            _lc, _risk_m["ltv_pct"],
            fmt_usd(_risk_m["deb_total"]), fmt_usd(_risk_m["col_total"]),
            _spk_div(_spk_ltv),
        )
        if _risk_m["hf_min"] is not None:
            _hfm = _risk_m["hf_min"]
            _hc  = ("#f87171" if _hfm < HEALTH_FACTOR_ALERT
                    else "#fbbf24" if _hfm < HEALTH_FACTOR_WARNING else "#34d399")
            hero_chips += (
                "<div class='hero-chip'><div class='lbl'>HF m&#237;nimo %s</div>"
                "<div style='font-size:1.25em;font-weight:600;font-family:var(--mono);"
                "color:%s;margin-top:2px'>%.3f</div>"
                "<div class='sub'>peor posici&#243;n del portfolio</div>%s</div>"
            ) % (
                tip("Health Factor m&#225;s bajo entre todas las posiciones con deuda",
                    "&lt;%.2f = liquidaci&#243;n inminente &nbsp;·&nbsp; &lt;%.1f = riesgo elevado"
                    % (HEALTH_FACTOR_ALERT, HEALTH_FACTOR_WARNING)),
                _hc, _hfm, _spk_div(_spk_hf),
            )
    if _apy_d:
        _ac   = "#34d399" if _apy_d["apy"] >= 0 else "#f87171"
        _asgn = "+" if _apy_d["net"] >= 0 else "\u2212"   # signo menos visible también en el importe
        hero_chips += (
            "<div class='hero-chip'><div class='lbl'>APY Neto est. %s</div>"
            "<div style='font-size:1.25em;font-weight:600;font-family:var(--mono);"
            "color:%s;margin-top:2px'>%s%.1f%%</div>"
            "<div class='sub'>%s%s/a&#241;o</div>%s</div>"
        ) % (
            tip("APY Neto = (ingresos supply − coste deuda) / patrimonio total x 100",
                "Tipos actuales de cada posición: AAVE desde sus contratos; Kamino y Jupiter Lend desde "
                "Jupiter Portfolio. No incluye la revalorización del colateral (p.ej. JLP) ni recompensas."),
            _ac, _asgn, abs(_apy_d["apy"]),
            _asgn, fmt_usd(abs(_apy_d["net"])),
            _spk_div(_spk_apy),
        )
    hero_html = (
        "<div class='hero'>"
        "<div><div class='lbl'>Total Portfolio %s</div>"
        "<div class='hero-val'>%s</div></div>"
        "<div style='display:flex;gap:12px;flex-wrap:wrap'>%s</div>"
        "</div>\n"
    ) % (
        tip("Suma de todos los activos: LP + Loopings (neto colateral &#8722; deuda) + Wallets"),
        fmt_usd(grand_total), hero_chips,
    )

    # ── Stress test y concentración ───────────────────────────────────────────
    stress_html = _render_stress_test(
        kamino_data, jup_lend, aave_arb, aave_base,
        wallet_tokens, orca_data, prices, grand_total)
    conc_html   = _render_concentration(
        wallet_tokens, orca_data, kamino_data, jup_lend,
        aave_arb, aave_base, prices)

    # ── Sticky nav con anchors a secciones ────────────────────────────────────
    _nav_items = [("#sec-general", "General")]
    if stress_html:
        _nav_items.append(("#sec-stress", "Stress"))
    if orca_data.get("positions"):
        _nav_items.append(("#sec-orca", "Orca LP"))
    _nav_items.append(("#sec-loopings", "Loopings"))
    if capital_eff_html:
        _nav_items.append(("#sec-eficiencia", "Eficiencia"))
    if potenciales_html:
        _nav_items.append(("#sec-potenciales", "Potenciales"))
    nav_html = (
        "<div class='topnav'>"
        "<span style='font-weight:700;color:#60d8ff;font-family:var(--mono)'>%s</span>"
        "<span style='font-size:.84em'>%s</span>"
        "<span style='flex:1'></span>"
        "%s</div>\n"
    ) % (fmt_usd(grand_total), _delta_chip(_d24h, _p24h),
         "".join("<a href='%s'>%s</a>" % (h, t) for h, t in _nav_items))

    # ── Título de pestaña y favicon por estado ────────────────────────────────
    _t_arrow = ""
    if _d24h is not None:
        _t_arrow = " %s%.1f%%" % ("▲" if _d24h >= 0 else "▼", abs(_p24h))
    page_title = "Portfolio %s%s" % (_fmt_axis_usd(grand_total), _t_arrow)
    _fav = ("<link id='fav' rel='icon' href=\"data:image/svg+xml,"
            "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16'>"
            "<circle cx='8' cy='8' r='7' fill='%%23%s'/></svg>\">")
    favicon_html = _fav % "34d399"

    # V3: si el monitor deja de regenerar el HTML, el dot pasa a rojo con aviso
    # (el meta-refresh recarga la página, pero GEN_TS delata el dato viejo).
    # También cambia el favicon a rojo para verlo desde la pestaña.
    _stale_js = (
        "<script>(function(){var GEN_TS=%d;"
        "var d=document.getElementById('live-dot'),w=document.getElementById('stale-warn'),"
        "f=document.getElementById('fav');"
        "function c(){var m=(Date.now()-GEN_TS)/60000;if(m>15){"
        "if(d){d.className='dot-out';}"
        "if(f){f.href=f.href.replace('%%2334d399','%%23f87171');}"
        "if(w){w.innerHTML=' <span style=\"color:#f87171;font-weight:600\">&#9888; datos de hace '"
        "+Math.round(m)+' min &mdash; el monitor no est&aacute; actualizando</span>';}}}"
        "c();setInterval(c,30000);})();</script>"
    ) % int(time.time() * 1000)

    # ── JS de interfaz: secciones plegables (persistencia) + hover de donuts ──
    _ui_js = (
        "<script>(function(){"
        "document.querySelectorAll('.section > h2').forEach(function(h){"
        "var sec=h.parentElement,key='collapsed_'+(sec.id||h.textContent.trim());"
        "try{if(localStorage.getItem(key)==='1'){sec.classList.add('collapsed');}}catch(e){}"
        "h.addEventListener('click',function(){"
        "var c=sec.classList.toggle('collapsed');"
        "try{localStorage.setItem(key,c?'1':'0');}catch(e){}});});"
        "document.querySelectorAll('svg').forEach(function(s){"
        "var v=s.querySelector('.dcv'),l=s.querySelector('.dcl');"
        "if(!v){return;}"
        "var v0=v.textContent,l0=l?l.textContent:'';"
        "s.querySelectorAll('.ds').forEach(function(p){"
        "p.addEventListener('mouseenter',function(){"
        "v.textContent=p.getAttribute('data-v');"
        "if(l){l.textContent=p.getAttribute('data-l');}});"
        "p.addEventListener('mouseleave',function(){"
        "v.textContent=v0;if(l){l.textContent=l0;}});});});"
        "})();</script>"
    )

    html = (
        "<!DOCTYPE html>\n<html lang='es'>\n<head><meta charset='utf-8'>"
        "<meta http-equiv='refresh' content='300'>\n"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>\n"
        "<title>%s</title>\n%s\n<style>__PORTFOLIOCSS__</style>\n</head>\n<body>\n"
        "%s"
        "<h1>&#127891; Portfolio DeFi Monitor</h1>\n"
        "<div class='ts'>"
        "<div style='display:flex;flex-wrap:wrap;align-items:center;gap:5px 18px;margin-bottom:10px'>"
        "<span><span id='live-dot' class='dot-live'></span><span style='color:#475569'>Actualizado:</span>&nbsp;<strong>%s</strong><span id='stale-warn'></span></span>"
        "%s"
        "<span style='color:#1e3a5f'>&#124;</span>"
        "<span style='color:#546e7a'>SOL:&nbsp;<code>%s</code></span>"
        "<span style='color:#1e3a5f'>&#124;</span>"
        "<span style='color:#546e7a'>EVM:&nbsp;<code>%s</code></span>"
        "</div>"
        "<div style='display:flex;flex-wrap:wrap;align-items:center;gap:7px'>"
        "<span style='color:#22c55e;font-weight:700;font-size:1.05em;margin-right:2px'>$</span>"
        "<span style='color:#64748b;font-size:.88em;margin-right:6px'>Precios</span>"
        "%s</div></div>\n"
        "%s"
        "%s"
        "<!-- SECCIÓN GENERAL -->\n<div class='section' id='sec-general'>\n<h2>&#127760; Sección General</h2>\n<div class='grid'>\n"
        "  <div class='card' style='border-top:2px solid #7c3aed'><div class='lbl'>Pools de Liquidez %s</div><div class='val'>%s</div></div>\n"
        "  <div class='card' style='border-top:2px solid #f59e0b'><div class='lbl'>Loopings %s</div><div class='val'>%s</div><div class='sub'>Kamino %s &nbsp;&#124;&nbsp; Jup %s &nbsp;&#124;&nbsp; AAVE %s</div></div>\n"
        "  <div class='card' style='border-top:2px solid #34d399'><div class='lbl'>Wallets %s</div><div class='val'>%s</div><div class='sub'>%s</div></div>\n"
        "</div>\n%s<div class='charts' style='margin-top:4px'>\n"
        "  <div style='flex:0 0 auto'><h3>Distribución por protocolo</h3>%s</div>\n"
        "  <div style='flex:1;min-width:300px'><h3>Evolución del portfolio</h3>%s\n"
        "  <div style='font-size:.86em;color:#546e7a;margin-top:4px'>&#128200;&nbsp;%d d&#237;a(s) de historial</div></div>\n"
        "</div>\n"
        "<h3 style='margin-top:24px'>Distribución por tipo de token</h3>\n%s\n"
        "%s</div>\n"
        "%s"
        "%s"
        "<!-- LOOPINGS -->\n<div class='section' id='sec-loopings'>\n<h2>&#127909; Loopings</h2>\n%s</div>\n"
        "%s"
        "%s%s%s</body></html>"
    ) % (
        page_title, favicon_html,
        nav_html,
        ts,
        ("<span style='background:#2d2010;border:1px solid rgba(251,191,36,.4);"
         "border-radius:12px;padding:2px 10px;margin-left:10px;font-size:.85em;"
         "color:#fbbf24'>&#128277;&nbsp;Alertas en pausa</span>" if ALERTS_PAUSED else ""),
        sol_short, evm_short, _prices_html(prices),
        error_banner,
        hero_html,
        tip("Valor total en posiciones Orca Whirlpool"), fmt_usd(totals["orca"]),
        tip("Suma neta de todos los loopings: Kamino + Jupiter + AAVE"), fmt_usd(loopings_total),
        fmt_usd(totals["kamino"]), fmt_usd(totals["jup"]), fmt_usd(totals["aave"]),
        tip("Tokens en saldo directo de tus wallets (SOL + EVM)"),
        fmt_usd(totals["wallet"]), _wallet_sub_html(wallet_tokens),
        delta_row_html,
        pie, spark, len(history), token_dist_html,
        conc_html,
        stress_html,
        orca_section_html,
        loopings_html,
        capital_eff_html + csv_btn_html,
        potenciales_html,
        _stale_js, _ui_js,
    )
    return html.replace("__PORTFOLIOCSS__", CSS)

def check_target_alerts(pstate, kamino_data, jup_lend, aave_arb, aave_base, prices):
    """Fire Telegram alert when any looping token reaches or exceeds its 75% ROI target price.

    One message per token, grouping all pools where the condition is met:
      - Pool identification
      - Target price / current price / % vs entry
      - Estimated profit at current price

    Re-alerts only after the price drops back below the target (auto-reset).
    """
    # sym -> list of pool dicts that have HIT the target
    hit_pools  = {}
    # sym -> True/False per pool (for reset detection)
    seen_syms  = set()

    def _try_pool(sym, pool_label, avg_px, cur_px, last_dep_amt, debt_usd_portion, invested=None):
        """Register one pool's data; add to hit_pools if cur_px >= target."""
        if not sym or sym in STABLES or not avg_px or avg_px <= 0 or cur_px <= 0:
            return
        seen_syms.add(sym)
        target_px = avg_px * (1 + ROI_TARGET)
        if cur_px < target_px:
            return
        net_now      = last_dep_amt * cur_px - debt_usd_portion
        # Ganancia = neto actual − capital invertido (antes se mostraba el neto)
        profit       = (net_now - invested) if invested else None
        pct_vs_entry = (cur_px / avg_px - 1) * 100
        pct_vs_tgt   = (cur_px / target_px  - 1) * 100
        hit_pools.setdefault(sym, []).append({
            "pool":      pool_label,
            "sym":       sym,
            "avg_px":    avg_px,
            "target_px": target_px,
            "cur_px":    cur_px,
            "profit":    profit,
            "net":       net_now,
            "invested":  invested,
            "pct_entry": pct_vs_entry,
            "pct_tgt":   pct_vs_tgt,
        })

    # ── Kamino + Jupiter Lend ─────────────────────────────────────────────────
    kam_entries = pstate.get("kamino_entries", {})
    for k in list(kamino_data or []) + list(jup_lend or []):
        pk    = k.get("pubkey", "")
        entry = kam_entries.get(pk, {})
        sym   = entry.get("dep_token_sym", "")
        if not sym:
            continue
        dep_evs = entry.get("dep_events") or []
        if not dep_evs:
            continue
        # Skip auto-snapshots: single event on first_seen, only if history scan not yet done
        _hist_done_k = entry.get("dep_history_fetched", False)
        if (not _hist_done_k
                and len(dep_evs) == 1
                and dep_evs[0]["date"] == entry.get("first_seen", "")):
            continue
        avg_px       = avg_entry_price(entry)
        _plat_px     = next((float(t["price"]) for t in (k.get("dep_tokens") or [])
                             if t.get("sym") == sym and t.get("price")), None)
        cur_px       = _plat_px or cg_price(sym, prices)
        last_dep_amt = float(entry.get("last_dep_amt") or 0)
        borrowed_usd = float(k.get("borrowed_usd", 0))
        _try_pool(sym, k.get("market", "Kamino"), avg_px, cur_px, last_dep_amt, borrowed_usd,
                  invested=invested_usd(entry) or None)
        seen_syms.add(sym)

    # ── AAVE (Arbitrum + Base) ────────────────────────────────────────────────
    aave_entries = pstate.get("aave_entries", {})
    for chain, aave in [("Arbitrum", aave_arb), ("Base", aave_base)]:
        if not aave:
            continue
        entry       = aave_entries.get(chain, {})
        tok_entries = entry.get("tokens", {})
        col_usd     = float(aave.get("collateral_usd") or 0)
        deb_usd     = float(aave.get("debt_usd") or 0)

        for t in (aave.get("dep_tokens") or []):
            sym = t.get("sym", "?")
            if sym in STABLES:
                continue
            tok_entry = tok_entries.get(sym, {})
            dep_evs   = tok_entry.get("dep_events") or []
            if not dep_evs:
                continue
            _hist_done_a = tok_entry.get("dep_history_fetched", False)
            if (not _hist_done_a
                    and len(dep_evs) == 1
                    and dep_evs[0]["date"] == tok_entry.get("first_seen", "")):
                continue
            avg_px       = avg_entry_price(tok_entry)
            # Prefer on-chain price from data, fall back to CoinGecko
            cur_px       = float(t.get("price") or 0) or cg_price(sym, prices)
            last_dep_amt = float(tok_entry.get("last_dep_amt") or t.get("amount", 0))
            dep_tok_usd  = float(t.get("usd") or 0)
            # Attribute borrow proportionally to this token's share of collateral
            debt_portion = (dep_tok_usd / col_usd * deb_usd) if col_usd > 0 else 0
            _inv_ch = invested_usd(entry)
            _try_pool(sym, "AAVE %s" % chain, avg_px, cur_px, last_dep_amt, debt_portion,
                      invested=(_inv_ch * dep_tok_usd / col_usd) if (col_usd > 0 and _inv_ch > 0) else None)
            seen_syms.add(sym)

    # ── Fire mientras se cumpla la condición, con cooldown de 6h por token ────
    tgt_sent_ts = pstate.setdefault("last_target_alert_ts", {})
    _now_tgt    = _dt.datetime.now(_dt.timezone.utc)
    for sym in seen_syms:
        pools = hit_pools.get(sym, [])
        if not pools:
            continue
        try:
            _last_tgt = _dt.datetime.fromisoformat(tgt_sent_ts.get(sym, ""))
            if (_now_tgt - _last_tgt).total_seconds() < 6 * 3600:
                continue
        except (ValueError, TypeError):
            pass
        n = len(pools)
        lines = [
            "\U0001f3af <b>%s</b> — Objetivo 75%% alcanzado (%d pool%s)" % (
                sym, n, "s" if n != 1 else ""),
            "",
        ]
        for p in pools:
            _pf = p["profit"]
            sign_p = "+" if (_pf or 0) >= 0 else "\u2212"
            lines += [
                "\U0001f4cd <b>%s</b>" % p["pool"],
                "   Entrada prom.:   $%s / %s" % ("{:,.2f}".format(p["avg_px"]), sym),
                "   Precio objetivo: $%s" % "{:,.2f}".format(p["target_px"]),
                "   Precio actual:   $%s  (%+.1f%% vs objetivo)" % (
                    "{:,.2f}".format(p["cur_px"]), p["pct_tgt"]),
                ("   Ganancia est.:   %s$%s sobre $%s invertidos  (precio %+.1f%% vs entrada)" % (
                    sign_p, "{:,.0f}".format(abs(_pf)), "{:,.0f}".format(p["invested"]), p["pct_entry"]))
                if _pf is not None else
                ("   Neto actual:     $%s  (precio %+.1f%% vs entrada)" % (
                    "{:,.0f}".format(p["net"]), p["pct_entry"])),
                "",
            ]
        msg = "\n".join(lines).strip()
        send_telegram(msg)
        _log_alert(pstate, "\U0001f3af %s: Objetivo 75%% en %d pool(s)" % (sym, n))
        tgt_sent_ts[sym] = _now_tgt.isoformat()


def _check_hf_alert(pstate, key, label, hf):
    """DANGER y WARNING se notifican inmediatamente al entrar en el estado y
    luego se repiten con cooldown mientras persistan (DANGER cada 1h, WARNING
    cada 6h) para no inundar Telegram con el ciclo de 10 min.
    La recuperación (→ OK) se envía una única vez por transición."""
    notified = pstate.setdefault("last_notified_hf", {})
    sent_ts  = pstate.setdefault("last_notified_hf_ts", {})
    if hf is None:
        return
    prev = notified.get(key)
    now  = _dt.datetime.now(_dt.timezone.utc)

    def _cooldown_passed(level, hours):
        if prev != level:
            return True   # transición de estado: avisar siempre
        try:
            last = _dt.datetime.fromisoformat(sent_ts.get(key, ""))
        except (ValueError, TypeError):
            return True
        return (now - last).total_seconds() >= hours * 3600

    if hf < HEALTH_FACTOR_ALERT:
        if _cooldown_passed("DANGER", 0.2):   # ~cada ejecución: cada 15 min en vigilancia, cada hora si no
            msg = "\U0001f6a8 HF CRÍTICO en %s: %.3f — liquidación inminente (umbral %.2f)" % (
                label, hf, HEALTH_FACTOR_ALERT)
            send_telegram(msg)
            _log_alert(pstate, "\U0001f6a8 %s HF=%.3f CRÍTICO" % (label, hf))
            sent_ts[key] = now.isoformat()
        notified[key] = "DANGER"
    elif ALERT_DIGEST and hf < HEALTH_FACTOR_WARNING:
        # Modo agrupado: el aviso temprano (HF < 2.0) va en el resumen diario.
        if prev == "DANGER":
            send_telegram("\u2705 %s sale de la zona cr\u00edtica: HF %.3f (cr\u00edtico %.2f)" % (label, hf, HEALTH_FACTOR_ALERT))
            _log_alert(pstate, "\u2705 %s HF=%.3f fuera de cr\u00edtico" % (label, hf))
        notified[key] = "WARNING"
    elif (not ALERT_HF_CRITICAL_ONLY) and hf < HEALTH_FACTOR_WARNING:
        if _cooldown_passed("WARNING", 6):
            msg = "⚠️ HF en alerta en %s: %.3f — riesgo elevado (crítico %.2f)" % (
                label, hf, HEALTH_FACTOR_ALERT)
            send_telegram(msg)
            _log_alert(pstate, "⚠️ %s HF=%.3f ALERTA" % (label, hf))
            sent_ts[key] = now.isoformat()
        notified[key] = "WARNING"
    else:
        if prev == "DANGER" or (prev == "WARNING" and not ALERT_DIGEST):
            msg = "✅ HF recuperado en %s: %.3f" % (label, hf)
            send_telegram(msg)
            _log_alert(pstate, "✅ %s HF=%.3f OK" % (label, hf))
        notified[key] = "OK"


def check_kamino_alerts(pstate, kamino_data, jup_lend=None):
    _kam_ids = set(id(k) for k in (kamino_data or []))
    for k in list(kamino_data or []) + list(jup_lend or []):
        pubkey = k.get("pubkey", "?")
        source = "Kamino" if id(k) in _kam_ids else "Jup Lend"
        market = k.get("market", "")
        # Calcular tokens antes de la clave para usarlos en la clave estable de Jup Lend
        deps = [t["sym"] for t in (k.get("dep_tokens") or []) if t.get("sym") and t["sym"] != "?"]
        bors = [t["sym"] for t in (k.get("bor_tokens") or []) if t.get("sym") and t["sym"] != "?"]
        # Jup Lend: usar par de tokens como clave (estable). pubkey puede cambiar entre ejecuciones
        # (incluye int(amount) en el fallback sintético, y la API a veces no devuelve dirección).
        if source == "Jup Lend" and pubkey and not pubkey.startswith("jup_"):
            # pubkey = mint del NFT de la posición (estable). Antes se usaba el par
            # de tokens, que colisionaba con dos posiciones wSOL/USDC.
            key = "jup_lend_%s" % pubkey[:8]
        elif source == "Jup Lend" and deps and bors:
            key = "jup_lend_%s_%s" % (deps[0].lower(), bors[0].lower())
        else:
            key = "%s_%s" % (source.lower().replace(" ", "_"), pubkey[:8])
        # Jup Lend: market ya contiene el nombre completo de la plataforma, no concatenar
        if source == "Jup Lend":
            base_label = source
        else:
            base_label = ("%s %s" % (source, market)).strip()
        if deps and bors:
            base_label = "%s (%s/%s)" % (base_label, deps[0], bors[0])
        _check_hf_alert(pstate, key, base_label, k.get("health_factor"))


def check_aave_alerts(pstate, aave_arb, aave_base):
    for label, aave in [("Arbitrum", aave_arb), ("Base", aave_base)]:
        if not aave:
            continue
        _check_hf_alert(pstate, "aave_%s" % label.lower(), "AAVE %s" % label,
                         aave.get("health_factor"))


def check_portfolio_alerts(pstate, history, grand_total, ltv_pct=None, apy=None,
                           kamino_data=None, jup_lend=None,
                           aave_arb=None, aave_base=None):
    """Alertas Telegram a nivel de portfolio: drawdown desde máximo histórico,
    LTV global elevado, racha de días con APY neto negativo y colchón de
    liquidación bajo el umbral de desapalancamiento (por posición).
    Mismo patrón que _check_hf_alert: aviso al entrar en el estado, repetición
    con cooldown de 12h mientras persista, y un único aviso de recuperación."""
    st_state = pstate.setdefault("portfolio_alert_state", {})
    st_ts    = pstate.setdefault("portfolio_alert_ts", {})
    now      = _dt.datetime.now(_dt.timezone.utc)

    def _fire(key, active, msg_on, log_on, msg_off, cooldown_h=12):
        prev = st_state.get(key)
        if ALERT_DIGEST and not key.startswith("delev_"):
            st_state[key] = "ON" if active else "OFF"   # va agrupado en el resumen diario
            return
        def _cooldown_passed():
            if prev != "ON":
                return True
            try:
                last = _dt.datetime.fromisoformat(st_ts.get(key, ""))
            except (ValueError, TypeError):
                return True
            return (now - last).total_seconds() >= cooldown_h * 3600
        if active:
            if _cooldown_passed():
                if not send_telegram(msg_on):
                    return            # no entregado: se reintenta en la próxima ejecución
                _log_alert(pstate, log_on)
                st_ts[key] = now.isoformat()
            st_state[key] = "ON"
        else:
            if prev == "ON" and msg_off:
                send_telegram(msg_off)
                _log_alert(pstate, msg_off)
            st_state[key] = "OFF"

    # 1. Drawdown desde máximo histórico
    if history and grand_total > 0:
        peak = max(h["total"] for h in history)
        if peak > 0:
            dd_pct = (grand_total - peak) / peak * 100
            _fire(
                "drawdown", dd_pct <= -DRAWDOWN_ALERT_PCT,
                "\U0001f4c9 Drawdown del portfolio: %.1f%% desde el máximo "
                "(%s → %s). Umbral: −%.0f%%."
                % (dd_pct, fmt_usd(peak), fmt_usd(grand_total), DRAWDOWN_ALERT_PCT),
                "\U0001f4c9 Drawdown %.1f%% desde máximo" % dd_pct,
                "✅ Drawdown recuperado: el portfolio vuelve a menos de −%.0f%% "
                "del máximo (%s)." % (DRAWDOWN_ALERT_PCT, fmt_usd(grand_total)),
            )

    # 2. LTV global consolidado
    if ltv_pct is not None:
        _fire(
            "ltv", ltv_pct >= LTV_ALERT_PCT,
            "⚠️ LTV global elevado: %.1f%% (umbral %.0f%%). Considera reducir "
            "deuda o añadir colateral." % (ltv_pct, LTV_ALERT_PCT),
            "⚠️ LTV global %.1f%%" % ltv_pct,
            "✅ LTV global de vuelta bajo el %.0f%%: %.1f%%." % (LTV_ALERT_PCT, ltv_pct),
        )

    # 3. Racha de APY neto negativo (solo días con dato)
    apys = [h.get("apy") for h in (history or []) if h.get("apy") is not None]
    streak = 0
    for v in reversed(apys):
        if v < 0:
            streak += 1
        else:
            break
    _fire(
        "apy_neg", streak >= APY_NEG_DAYS_ALERT,
        "\U0001fa78 APY neto negativo %d días seguidos (hoy %.1f%%): la deuda "
        "cuesta más de lo que genera el portfolio."
        % (streak, apy if apy is not None else (apys[-1] if apys else 0)),
        "\U0001fa78 APY negativo %d días seguidos" % streak,
        "✅ APY neto de nuevo positivo tras la racha negativa.",
        cooldown_h=24,
    )

    # 4. Colchón de liquidación bajo el umbral de desapalancamiento
    for b in _position_buffers(kamino_data, jup_lend, aave_arb, aave_base):
        # clave por posición (pubkey): dos posiciones con el mismo par no se pisan
        key = "delev_%s" % (b.get("pk") or b["label"].lower().replace(" ", "_").replace("/", "_"))
        _fire(
            key, b["triggered"],
            "\U0001fa82 Desapalancar %s: colchón %.1f%% &lt; %.0f%%. Repagar ~%s "
            "para devolverlo al %.0f%% (o añadir ~%s de colateral)."
            % (b["label"], b["buffer_pct"], DELEVERAGE_BUFFER_MIN,
               fmt_usd(b["repay_usd"]), DELEVERAGE_BUFFER_TARGET,
               fmt_usd(b["repay_usd"] * 1.8)),
            "\U0001fa82 %s colchón %.1f%% — repagar ~%s"
            % (b["label"], b["buffer_pct"], fmt_usd(b["repay_usd"])),
            "✅ Colchón de %s recuperado: %.1f%% (sobre el %.0f%%)."
            % (b["label"], b["buffer_pct"], DELEVERAGE_BUFFER_MIN),
            cooldown_h=6,
        )
