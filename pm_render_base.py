#!/usr/bin/env python3
"""pm_render_base — CSS, helpers SVG y funciones compartidas."""
import json, math, datetime, time
from pm_config import *
from pm_utils  import fmt_usd, fmt_pct, fmt_amount, now_utc, send_telegram, cg_price
from pm_utils  import (TOKEN_COLORS, _TC_FALLBACKS, _SOL_ALIASES, _tok_color, _canon_sym,
                       aggregate_lending_tokens)
from pm_fetch  import avg_entry_price

def make_pie_svg(slices, fmt=None, center_label="TOTAL", center_value=None):
    """Donut chart con leyenda.
    slices: list of (label, value, color)
    fmt: función de formato para los valores (default: fmt_usd).
         Para donuts de cantidad usar fmt_amount.
    center_value: texto fijo para el centro (override de fmt(total)).
                  Útil cuando el total no tiene sentido (e.g. suma de tokens mixtos)."""
    if fmt is None:
        fmt = fmt_usd
    valid = [(l, v, c) for l, v, c in slices if v and v > 0]
    total = sum(v for _, v, _ in valid)
    if not valid or total == 0:
        return ("<svg width='220' height='60' xmlns='http://www.w3.org/2000/svg'>"
                "<text x='110' y='35' text-anchor='middle' fill='#475569' font-size='13'>"
                "Sin datos</text></svg>")
    cx, cy, R, r_hole = 110, 110, 90, 52   # donut: outer R, inner hole r
    parts = []
    if len(valid) == 1:
        label, value, color = valid[0]
        parts.append(
            "<circle class='ds' data-l='%s' data-v='%s' cx='%d' cy='%d' r='%d' fill='%s' opacity='.92'>"
            "<title>%s: %s (100%%)</title></circle>"
            "<circle cx='%d' cy='%d' r='%d' fill='#0d1420' pointer-events='none'/>"
            % (label, fmt(value), cx, cy, R, color, label, fmt(value), cx, cy, r_hole))
    else:
        angle = -math.pi / 2
        for label, value, color in valid:
            sweep = 2 * math.pi * value / total
            # outer arc
            ox1 = cx + R * math.cos(angle)
            oy1 = cy + R * math.sin(angle)
            angle += sweep
            ox2 = cx + R * math.cos(angle)
            oy2 = cy + R * math.sin(angle)
            # inner arc (reverse)
            ix2 = cx + r_hole * math.cos(angle - sweep)
            iy2 = cy + r_hole * math.sin(angle - sweep)
            ix1 = cx + r_hole * math.cos(angle)
            iy1 = cy + r_hole * math.sin(angle)
            large = 1 if sweep > math.pi else 0
            path = ("M%.2f,%.2f A%d,%d 0 %d,1 %.2f,%.2f "
                    "L%.2f,%.2f A%d,%d 0 %d,0 %.2f,%.2f Z") % (
                ox1, oy1, R, R, large, ox2, oy2,
                ix1, iy1, r_hole, r_hole, large, ix2, iy2)
            pct = 100 * value / total
            parts.append(
                "<path class='ds' data-l='%s' data-v='%s' d='%s' fill='%s' opacity='.92' "
                "stroke='#0d1420' stroke-width='1.5'>"
                "<title>%s: %s (%.1f%%)</title></path>"
                % (label, fmt(value), path, color, label, fmt(value), pct))
    # Center label
    cv = center_value if center_value is not None else fmt(total)
    parts.append(
        "<text class='dcl' x='%d' y='%d' text-anchor='middle' fill='#94a3b8' font-size='9' font-family='Inter,Segoe UI,sans-serif'>%s</text>"
        "<text class='dcv' x='%d' y='%d' text-anchor='middle' fill='#e2e8f0' font-size='12' font-weight='600' font-family='Inter,Segoe UI,sans-serif'>%s</text>"
        % (cx, cy - 4, center_label, cx, cy + 11, cv))
    # Legend rows
    legend = []
    for i, (label, value, color) in enumerate(valid):
        ly  = 220 + i * 22
        pct = 100 * value / total
        legend.append(
            "<rect x='8' y='%d' width='10' height='10' rx='2' fill='%s' opacity='.9'/>"
            "<text x='24' y='%d' font-size='11' fill='#94a3b8' font-family='Inter,Segoe UI,sans-serif'>"
            "<tspan font-weight='500' fill='#cbd5e1'>%s</tspan>"
            "  %s  <tspan fill='#64748b'>%.1f%%</tspan></text>"
            % (ly, color, ly + 9, label, fmt(value), pct))
    svg_h = 222 + len(valid) * 22 + 4
    return ("<svg width='220' height='%d' xmlns='http://www.w3.org/2000/svg'>"
            "%s%s</svg>" % (svg_h, "".join(parts), "".join(legend)))

# -----------------------------------------------------------------------------
# SVG — SPARKLINE
# -----------------------------------------------------------------------------
def make_sparkline_svg(values, color="#38bdf8", width=320, height=72):
    if not values or len(values) < 2:
        return ("<svg width='%d' height='%d' xmlns='http://www.w3.org/2000/svg'>"
                "<text x='%d' y='%d' text-anchor='middle' fill='#475569' font-size='12'>"
                "Datos insuficientes</text></svg>"
                % (width, height, width // 2, height // 2 + 4))
    mn, mx = min(values), max(values)
    if mx == mn: mx = mn + 1
    pad_x, pad_y = 6, 10
    pts = []
    for i, v in enumerate(values):
        x = pad_x + (width - pad_x * 2) * i / (len(values) - 1)
        y = (height - pad_y) - (height - pad_y * 2) * (v - mn) / (mx - mn)
        pts.append((x, y))
    # Smooth polyline using quadratic bezier approximation
    def smooth_path(pts):
        if len(pts) < 2: return ""
        d = "M%.1f,%.1f" % pts[0]
        for i in range(1, len(pts)):
            px0, py0 = pts[i-1]
            px1, py1 = pts[i]
            mx2 = (px0 + px1) / 2
            d += " Q%.1f,%.1f %.1f,%.1f" % (px0, py0, mx2, (py0+py1)/2)
        d += " L%.1f,%.1f" % pts[-1]
        return d
    pts_str = " ".join("%.1f,%.1f" % p for p in pts)
    fill_pts = ("%.1f,%d " % (pts[0][0], height - 2)
                + pts_str
                + " %.1f,%d" % (pts[-1][0], height - 2))
    grad_id = "spk%d" % abs(hash(str(values)))
    # Last value dot
    lx, ly = pts[-1]
    trend_color = "#10b981" if values[-1] >= values[0] else "#f87171"
    return (
        "<svg width='%d' height='%d' xmlns='http://www.w3.org/2000/svg'>"
        "<defs>"
        "<linearGradient id='%s' x1='0' y1='0' x2='0' y2='1'>"
        "<stop offset='0%%' stop-color='%s' stop-opacity='0.25'/>"
        "<stop offset='100%%' stop-color='%s' stop-opacity='0.01'/>"
        "</linearGradient>"
        "</defs>"
        "<polygon points='%s' fill='url(#%s)'/>"
        "<polyline points='%s' fill='none' stroke='%s' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'/>"
        "<circle cx='%.1f' cy='%.1f' r='3.5' fill='%s' stroke='#0d1420' stroke-width='1.5'/>"
        "<text x='%d' y='%d' font-size='9' fill='#475569' font-family='Inter,Segoe UI,sans-serif'>%s</text>"
        "<text x='%d' y='%d' font-size='9' fill='#475569' font-family='Inter,Segoe UI,sans-serif' text-anchor='end'>%s</text>"
        "</svg>"
        % (width, height,
           grad_id, trend_color, trend_color,
           fill_pts, grad_id,
           pts_str, trend_color,
           lx, ly, trend_color,
           pad_x, height - 2, fmt_usd(mn),
           width - pad_x, pad_y + 9, fmt_usd(mx)))

# -----------------------------------------------------------------------------
# SVG — MINI SPARKLINE (sin etiquetas, para chips)
# -----------------------------------------------------------------------------
def make_mini_spark(values, color="#38bdf8", width=110, height=26):
    """Sparkline compacto para chips del hero. '' si hay <2 puntos."""
    values = [v for v in values if v is not None]
    if len(values) < 2:
        return ""
    mn, mx = min(values), max(values)
    if mx == mn: mx = mn + 1
    pts = " ".join(
        "%.1f,%.1f" % (2 + (width - 4) * i / (len(values) - 1),
                       (height - 3) - (height - 6) * (v - mn) / (mx - mn))
        for i, v in enumerate(values))
    return ("<svg width='%d' height='%d' xmlns='http://www.w3.org/2000/svg'>"
            "<polyline points='%s' fill='none' stroke='%s' stroke-width='1.5' "
            "stroke-linecap='round' stroke-linejoin='round' opacity='.85'/>"
            "</svg>" % (width, height, pts, color))


# -----------------------------------------------------------------------------
# AVATAR DE TOKEN (iniciales del ticker sobre su color)
# -----------------------------------------------------------------------------
def tok_avatar(sym, color):
    """Círculo con las iniciales del ticker — identidad visual en tablas."""
    initials = (sym or "?")[:3]
    return ("<span style='display:inline-flex;align-items:center;justify-content:center;"
            "width:20px;height:20px;border-radius:50%%;background:%s22;"
            "border:1.5px solid %s;color:%s;font-size:8px;font-weight:700;"
            "font-family:var(--mono);letter-spacing:0;vertical-align:middle;"
            "margin-right:6px'>%s</span>") % (color, color, color, initials)


# -----------------------------------------------------------------------------
# SVG — GRÁFICO DE EVOLUCIÓN MULTI-SERIE
# -----------------------------------------------------------------------------
def _fmt_axis_usd(v):
    if abs(v) >= 1_000_000: return "$%.2fM" % (v / 1_000_000)
    if abs(v) >= 1_000:     return "$%.1fk" % (v / 1_000)
    return "$%.0f" % v


def make_history_chart_svg(history, width=680, height=250):
    """Gráfico de evolución del portfolio: total, Orca y loopings con eje de
    fechas, gridlines con valores y tooltip por día (hover en bandas verticales).
    history: lista de dicts {date, total, orca, loopings, ...}."""
    if not history or len(history) < 2:
        return ("<svg width='%d' height='%d' xmlns='http://www.w3.org/2000/svg'>"
                "<text x='%d' y='%d' text-anchor='middle' fill='#475569' font-size='12'>"
                "Datos insuficientes</text></svg>"
                % (width, height, width // 2, height // 2 + 4))

    series = [
        ("Total",    [float(h.get("total")    or 0) for h in history], "#38bdf8", 2.2),
        ("Orca LP",  [float(h.get("orca")     or 0) for h in history], "#7c3aed", 1.4),
        ("Loopings", [float(h.get("loopings") or 0) for h in history], "#f59e0b", 1.4),
    ]
    dates = [h.get("date", "") for h in history]
    n     = len(history)

    _sol_overlay = [(i, float(h["sol_px"])) for i, h in enumerate(history)
                    if h.get("sol_px") is not None]
    ml, mr, mt, mb = 56, (48 if len(_sol_overlay) >= 2 else 14), 16, 30
    pw, ph = width - ml - mr, height - mt - mb
    all_v  = [v for _, vals, _, _ in series for v in vals]
    mn, mx = min(all_v), max(all_v)
    if mx == mn: mx = mn + 1
    mn, mx = mn - (mx - mn) * 0.05, mx + (mx - mn) * 0.04
    if min(all_v) >= 0:
        mn = max(mn, 0.0)   # sin valores negativos: el eje no baja de $0

    # Eje X proporcional a las FECHAS (no al índice): un hueco de semanas sin
    # datos ocupa su espacio real en vez de parecer un día.
    def _dord(s):
        try:
            return datetime.date.fromisoformat(s[:10]).toordinal()
        except Exception:
            return None
    _ords = [_dord(d) for d in dates]
    if all(o is not None for o in _ords) and _ords[-1] > _ords[0]:
        _span = _ords[-1] - _ords[0]
        _xpos = [(o - _ords[0]) / _span for o in _ords]
    else:
        _xpos = [i / (n - 1) for i in range(n)]
    def X(i): return ml + pw * _xpos[i]
    def Y(v): return mt + ph - ph * (v - mn) / (mx - mn)

    parts = []
    font = "font-family='Inter,Segoe UI,sans-serif'"

    # Huecos de más de 7 días sin datos: banda sombreada
    if all(o is not None for o in _ords):
        for i in range(1, n):
            if _ords[i] - _ords[i - 1] > 7:
                xa, xb = X(i - 1), X(i)
                parts.append("<rect x='%.1f' y='%d' width='%.1f' height='%d' fill='#64748b' "
                             "opacity='.10'/>" % (xa, mt, xb - xa, ph))
                parts.append("<text x='%.1f' y='%d' text-anchor='middle' font-size='9' "
                             "fill='#64748b' %s>sin datos (%d d)</text>"
                             % ((xa + xb) / 2, mt + 12, font, _ords[i] - _ords[i - 1]))

    # Gridlines horizontales + etiquetas $ del eje Y
    for g in range(5):
        gv = mn + (mx - mn) * g / 4
        gy = Y(gv)
        parts.append("<line x1='%d' y1='%.1f' x2='%d' y2='%.1f' stroke='#15233a' "
                     "stroke-width='1'%s/>"
                     % (ml, gy, ml + pw, gy,
                        " stroke-dasharray='3,4'" if g not in (0,) else ""))
        parts.append("<text x='%d' y='%.1f' text-anchor='end' font-size='10' "
                     "fill='#546e7a' %s>%s</text>"
                     % (ml - 7, gy + 3.5, font, _fmt_axis_usd(gv)))

    # Etiquetas de fecha del eje X (~5, sin repetir)
    seen_x = set()
    _lbl_idx = sorted({min(range(n), key=lambda j: abs(_xpos[j] - f))
                       for f in (0, .25, .5, .75, 1)})
    for i in _lbl_idx:
        d = dates[i]
        lbl = "%s/%s" % (d[8:10], d[5:7]) if len(d) >= 10 else d
        if lbl in seen_x: continue
        seen_x.add(lbl)
        parts.append("<text x='%.1f' y='%d' text-anchor='middle' font-size='10' "
                     "fill='#546e7a' %s>%s</text>"
                     % (X(i), height - 9, font, lbl))

    # Área bajo el total
    total_vals = series[0][1]
    area = ("M%.1f,%.1f " % (X(0), mt + ph)
            + " ".join("L%.1f,%.1f" % (X(i), Y(v)) for i, v in enumerate(total_vals))
            + " L%.1f,%.1f Z" % (X(n - 1), mt + ph))
    parts.append(
        "<defs><linearGradient id='histg' x1='0' y1='0' x2='0' y2='1'>"
        "<stop offset='0%' stop-color='#38bdf8' stop-opacity='0.18'/>"
        "<stop offset='100%' stop-color='#38bdf8' stop-opacity='0.01'/>"
        "</linearGradient></defs>")
    parts.append("<path d='%s' fill='url(#histg)'/>" % area)

    # Líneas (total la última, por encima)
    for name, vals, color, sw in reversed(series):
        pts = " ".join("%.1f,%.1f" % (X(i), Y(v)) for i, v in enumerate(vals))
        parts.append("<polyline points='%s' fill='none' stroke='%s' "
                     "stroke-width='%.1f' stroke-linecap='round' "
                     "stroke-linejoin='round'/>" % (pts, color, sw))
    # Punto sobre el último valor del total
    parts.append("<circle cx='%.1f' cy='%.1f' r='3.5' fill='#38bdf8' "
                 "stroke='#0d1420' stroke-width='1.5'/>"
                 % (X(n - 1), Y(total_vals[-1])))

    # Overlay precio SOL (escala propia, eje derecho) — solo días que lo tienen
    sol_pts  = _sol_overlay
    has_sol  = len(sol_pts) >= 2
    if has_sol:
        smn = min(v for _, v in sol_pts)
        smx = max(v for _, v in sol_pts)
        if smx == smn: smx = smn + 1
        smn2, smx2 = smn - (smx - smn) * 0.08, smx + (smx - smn) * 0.08
        def SY(v): return mt + ph - ph * (v - smn2) / (smx2 - smn2)
        spts = " ".join("%.1f,%.1f" % (X(i), SY(v)) for i, v in sol_pts)
        parts.append("<polyline points='%s' fill='none' stroke='#ec4899' "
                     "stroke-width='1.3' stroke-dasharray='4,4' "
                     "stroke-linecap='round' opacity='.8'/>" % spts)
        for v in (smn, smx):
            parts.append("<text x='%d' y='%.1f' font-size='9' fill='#ec4899' "
                         "opacity='.75' %s>%s</text>"
                         % (ml + pw + 3, SY(v) + 3, font, _fmt_axis_usd(v)))

    # Leyenda
    lx = ml + 6
    legend_items = [(name, color) for name, vals, color, _ in series]
    if has_sol:
        legend_items.append(("SOL (dcha)", "#ec4899"))
    for name, color in legend_items:
        parts.append("<circle cx='%d' cy='%d' r='4' fill='%s'/>" % (lx, mt - 4, color))
        parts.append("<text x='%d' y='%d' font-size='10' fill='#94a3b8' %s>%s</text>"
                     % (lx + 8, mt - 1, font, name))
        lx += 9 + 7 * len(name) + 22

    # Bandas hover con tooltip por día (encima de todo)
    for i in range(n):
        x0 = ml if i == 0 else (X(i - 1) + X(i)) / 2
        x1 = ml + pw if i == n - 1 else (X(i) + X(i + 1)) / 2
        rows = ["%s" % dates[i]] + [
            "%s: %s" % (name, fmt_usd(vals[i])) for name, vals, _, _ in series]
        extra = history[i]
        if extra.get("ltv") is not None:
            rows.append("LTV: %.1f%%" % float(extra["ltv"]))
        if extra.get("sol_px") is not None:
            rows.append("SOL: %s" % fmt_usd(float(extra["sol_px"])))
        parts.append("<rect class='hb' x='%.1f' y='%d' width='%.1f' height='%d' "
                     "fill='transparent'><title>%s</title></rect>"
                     % (x0, mt, max(x1 - x0, 1), ph, "&#10;".join(rows)))

    return ("<svg viewBox='0 0 %d %d' width='100%%' style='max-width:%dpx' "
            "xmlns='http://www.w3.org/2000/svg'>%s</svg>"
            % (width, height, width + 60, "".join(parts)))


# -----------------------------------------------------------------------------
# TOOLTIP
# -----------------------------------------------------------------------------
def tip(formula, note=""):
    tn = ("<br><span class='tn'>" + note + "</span>") if note else ""
    return ("<span class='tip'>i"
            "<span class='tipbox'><span class='f'>" + formula + "</span>"
            + tn + "</span></span>")

# -----------------------------------------------------------------------------
# CSS
# -----------------------------------------------------------------------------
CSS = """
@import url('https://fonts.googleapis.com/css2?family=Inter:wght@300;400;500;600;700&family=JetBrains+Mono:wght@400;500&display=swap');

:root {
  --bg:          #080c14;
  --bg-section:  #0c1220;
  --bg-card:     #101826;
  --bg-card2:    #131f30;
  --bg-row-alt:  #0e1828;
  --border:      #1c2d42;
  --border-hi:   #253d58;
  --accent:      #38bdf8;
  --accent2:     #818cf8;
  --green:       #34d399;
  --green-bg:    #052e1c;
  --red:         #f87171;
  --red-bg:      #2d1515;
  --yellow:      #fbbf24;
  --yellow-bg:   #2d2010;
  --text:        #e2e8f0;
  --text-2:      #94a3b8;
  --text-3:      #475569;
  --mono:        'JetBrains Mono', 'Fira Code', 'Consolas', monospace;
}

* { box-sizing: border-box; margin: 0; padding: 0; }

html { scroll-behavior: smooth; }

body {
  font-family: 'Inter', 'Segoe UI', sans-serif;
  background: var(--bg);
  background-image: radial-gradient(ellipse 100% 50% at 12% 0%, #0d1e38 0%, transparent 65%);
  color: var(--text);
  padding: 28px 24px;
  line-height: 1.6;
  max-width: 1400px;
  margin: 0 auto;
  font-size: 16px;
}

/* ── Typography ── */
h1 {
  font-size: 1.65em; font-weight: 700; letter-spacing: -.02em;
  background: linear-gradient(135deg, #38bdf8 0%, #818cf8 100%);
  -webkit-background-clip: text; -webkit-text-fill-color: transparent;
  background-clip: text; margin-bottom: 2px;
}
h2 {
  font-size: 0.92em; font-weight: 600; letter-spacing: .07em;
  text-transform: uppercase; color: var(--text-2);
  margin: 0 0 16px; padding-bottom: 10px;
  border-bottom: 1px solid var(--border);
}
h3 {
  font-size: 0.94em; font-weight: 600; letter-spacing: .04em;
  text-transform: uppercase; color: #64748b;
  margin: 20px 0 10px; padding-bottom: 6px;
  border-bottom: 1px solid var(--border);
}

/* ── Sticky nav ── */
.topnav {
  position: sticky; top: 0; z-index: 50;
  display: flex; align-items: center; gap: 4px 14px; flex-wrap: wrap;
  background: rgba(8,12,20,.90);
  -webkit-backdrop-filter: blur(8px); backdrop-filter: blur(8px);
  border-bottom: 1px solid var(--border);
  padding: 8px 6px; margin-bottom: 16px;
}
.topnav a {
  color: var(--text-2); text-decoration: none;
  font-size: .82em; font-weight: 600;
  text-transform: uppercase; letter-spacing: .05em;
  padding: 4px 11px; border-radius: 6px;
  transition: color .15s, background .15s;
}
.topnav a:hover { color: var(--text); background: #15233a; }
.section, .hero { scroll-margin-top: 54px; }

/* ── Hero header ── */
.hero {
  display: flex; flex-wrap: wrap; gap: 18px 40px; align-items: center;
  background: linear-gradient(135deg, #0d1c33 0%, #0c1220 65%);
  border: 1px solid var(--border-hi); border-radius: 14px;
  padding: 20px 28px; margin-bottom: 18px;
  box-shadow: 0 2px 18px rgba(0,0,0,.35);
}
.hero .hero-val {
  font-size: 2.4em; font-weight: 700; line-height: 1.15;
  font-family: var(--mono); font-variant-numeric: tabular-nums;
  color: #60d8ff;
}
.hero-chip {
  background: #101826; border: 1px solid #1c2d42; border-radius: 10px;
  padding: 9px 16px; min-width: 130px;
}
.hero-chip .sub { font-size: .80em; color: #64748b; margin-top: 3px; }

/* ── Gráfico de evolución: banda hover ── */
svg rect.hb:hover { fill: rgba(56,189,248,.07); }

/* ── Donuts: resaltar slice al pasar el ratón ── */
svg .ds { transition: opacity .15s; cursor: pointer; }
svg:has(.ds:hover) .ds { opacity: .30; }
svg .ds:hover { opacity: 1; }

/* ── Secciones plegables (toggle en h2 vía JS) ── */
.section > h2 { cursor: pointer; user-select: none; }
.section > h2::after {
  content: '\\25BE'; float: right; color: #475569;
  transition: transform .2s;
}
.section.collapsed > h2::after { transform: rotate(-90deg); }
.section.collapsed > *:not(h2) { display: none; }
.section.collapsed > h2 { margin-bottom: 0; padding-bottom: 0; border-bottom: none; }

/* ── Responsive móvil ── */
@media (max-width: 720px) {
  body { padding: 12px 10px; font-size: 14px; }
  h1 { font-size: 1.3em; }
  .hero { padding: 14px 16px; gap: 12px 18px; }
  .hero .hero-val { font-size: 1.7em; }
  .hero-chip { min-width: 104px; padding: 7px 11px; }
  .section { overflow-x: auto; }
  .grid > .card { flex: 1 1 100%; }
  .charts { flex-direction: column; gap: 18px; }
  table.t { font-size: .88em; }
  .topnav { gap: 2px 8px; }
  .topnav a { padding: 3px 7px; font-size: .78em; }
}

/* ── Timestamp / info bar ── */
.ts {
  color: var(--text-2); font-size: 0.92em; margin-bottom: 24px;
  padding: 12px 18px;
  background: linear-gradient(135deg, #0c1523 0%, #0e1826 100%);
  border: 1px solid var(--border-hi); border-radius: 12px;
  box-shadow: 0 2px 16px rgba(0,0,0,.3);
}
.ts code {
  font-family: var(--mono); color: #60a5fa; font-size: .93em;
  background: rgba(96,165,250,.07);
  padding: 1px 6px; border-radius: 4px;
  border: 1px solid rgba(96,165,250,.12);
}
.price-pill {
  display: inline-flex; align-items: center; gap: 5px;
  padding: 4px 13px;
  background: linear-gradient(135deg, #0d1829 0%, #0c1220 100%);
  border: 1px solid var(--border-hi); border-radius: 20px;
  font-size: 0.90em; color: var(--text-2); white-space: nowrap;
  transition: border-color .15s, box-shadow .15s;
  cursor: default;
}
.price-pill:hover {
  border-color: rgba(56,189,248,.45);
  box-shadow: 0 0 14px rgba(56,189,248,.1);
}
.price-pill strong {
  color: var(--text); font-weight: 600;
  font-family: var(--mono); font-size: 1.02em;
}

/* ── Sections ── */
@keyframes fadeUp {
  from { opacity: 0; transform: translateY(14px); }
  to   { opacity: 1; transform: translateY(0); }
}
.section {
  background: var(--bg-section);
  border: 1px solid var(--border);
  border-radius: 16px;
  padding: 22px 24px;
  margin-bottom: 20px;
  position: relative;
  overflow: hidden;
  box-shadow: 0 4px 28px rgba(0,0,0,.4), inset 0 1px 0 rgba(255,255,255,.025);
  animation: fadeUp .45s ease both;
}
.section:nth-child(2) { animation-delay: .07s; }
.section:nth-child(3) { animation-delay: .14s; }
.section:nth-child(4) { animation-delay: .21s; }
.section:nth-child(5) { animation-delay: .28s; }
.section::before {
  content: '';
  position: absolute; top: 0; left: 0;
  width: 3px; height: 100%;
  background: linear-gradient(180deg, #38bdf8 0%, #818cf8 60%, transparent 100%);
  border-radius: 3px 0 0 3px;
  opacity: .8;
}

/* ── KPI Cards ── */
.grid { display: flex; flex-wrap: wrap; gap: 12px; margin-bottom: 20px; }
.card {
  background: linear-gradient(145deg, #101826 0%, #0d1520 100%);
  border: 1px solid var(--border);
  border-radius: 12px;
  padding: 16px 20px;
  min-width: 180px; flex: 1;
  box-shadow: 0 2px 16px rgba(0,0,0,.3), inset 0 1px 0 rgba(255,255,255,.03);
  transition: border-color .2s, box-shadow .2s, transform .18s;
}
.card:hover {
  border-color: #2d4e7a;
  box-shadow: 0 8px 28px rgba(0,0,0,.5), 0 0 0 1px rgba(56,189,248,.06);
  transform: translateY(-2px);
}
.card .lbl, .hero .lbl {
  font-size: 0.80em; font-weight: 600; letter-spacing: .06em;
  text-transform: uppercase; color: #64748b;
  display: flex; align-items: center; gap: 4px;
}
.card .val {
  font-size: 1.7em; font-weight: 700; letter-spacing: -.02em;
  color: var(--text); margin-top: 6px;
  font-family: var(--mono);
  font-variant-numeric: tabular-nums;
}
.card .sub { font-size: 0.84em; color: #64748b; margin-top: 5px; }

/* ── Charts container ── */
.charts { display: flex; gap: 32px; flex-wrap: wrap; align-items: flex-start; }

/* ── Tables ── */
table.t {
  width: 100%; border-collapse: collapse;
  font-size: 0.95em; margin-top: 6px;
}
table.t thead { position: sticky; top: 0; z-index: 1; }
table.t th {
  background: rgba(13,20,38,.92);
  backdrop-filter: blur(12px);
  -webkit-backdrop-filter: blur(12px);
  color: #64748b;
  padding: 10px 13px;
  text-align: left; font-weight: 600;
  font-size: 0.84em; letter-spacing: .04em; text-transform: uppercase;
  white-space: nowrap;
  border-bottom: 1px solid var(--border-hi);
}
table.t td {
  padding: 10px 13px;
  border-bottom: 1px solid var(--border);
  vertical-align: top;
  color: var(--text);
  font-variant-numeric: tabular-nums;
}
table.t tr:last-child td { border-bottom: none; }
table.t tbody tr:hover td { background: var(--bg-row-alt); transition: background .1s; }
table.t tbody tr:nth-child(even) td { background: rgba(255,255,255,.012); }

/* ── Monetary values in tables — monospaced ── */
table.t td:nth-child(n+2) { font-family: var(--mono); font-size: .93em; }

/* ── Badges ── */
.badge { display: inline-block; padding: 2px 10px; border-radius: 20px;
         font-size: 0.84em; font-weight: 600; letter-spacing: .03em; }
.g  { background: var(--green-bg); color: var(--green);
      border: 1px solid rgba(52,211,153,.2); border-radius: 20px; }
.r  { background: var(--red-bg); color: var(--red);
      border: 1px solid rgba(248,113,113,.2); border-radius: 20px; }
.y  { background: var(--yellow-bg); color: var(--yellow);
      border: 1px solid rgba(251,191,36,.2); border-radius: 20px; }
.b  { background: #111e3a; color: #60a5fa;
      border: 1px solid rgba(96,165,250,.2); border-radius: 20px; }

/* ── P&L colors ── */
.hg { color: var(--green); font-weight: 600; font-family: var(--mono); }
.hw { color: var(--yellow); font-weight: 600; font-family: var(--mono); }
.hd { color: var(--red);   font-weight: 600; font-family: var(--mono); }
.pg { color: var(--green); font-family: var(--mono); }
.pr { color: var(--red);   font-family: var(--mono); }
.nd { color: var(--text-3); font-style: italic; }

/* ── Tooltips ── */
.tip {
  position: relative; display: inline-block; cursor: help;
  background: rgba(56,189,248,.12); color: #38bdf8;
  border: 1px solid rgba(56,189,248,.25);
  border-radius: 50%; width: 16px; height: 16px;
  font-size: 10px; font-weight: 700; text-align: center; line-height: 15px;
  margin-left: 5px; vertical-align: middle; flex-shrink: 0;
  user-select: none;
}
.tipbox {
  display: none; position: absolute; bottom: 130%; left: 50%;
  transform: translateX(-50%);
  background: #0f1e30; border: 1px solid var(--border-hi);
  border-radius: 8px; padding: 10px 13px; min-width: 240px; z-index: 200;
  font-size: 0.88em; line-height: 1.65; white-space: normal;
  color: var(--text-2);
  box-shadow: 0 8px 32px rgba(0,0,0,.5);
}
.tip:hover .tipbox { display: block; }
.tipbox .f { color: #38bdf8; font-family: var(--mono); font-size: .95em;
             display: block; margin-bottom: 3px; }
.tipbox .tn { color: var(--text-3); font-style: italic; font-size: .93em; }
.tipbox::after {
  content: ''; position: absolute; top: 100%; left: 50%;
  transform: translateX(-50%); border: 5px solid transparent;
  border-top-color: var(--border-hi);
}

/* ── Health Factor bar ── */
.hf-bar-wrap {
  display: inline-block; width: 82px; height: 8px;
  background: #0d1826; border: 1px solid #253d58;
  border-radius: 5px; vertical-align: middle;
  margin-left: 8px; overflow: hidden;
}
.hf-bar-fill { display: block; height: 100%; border-radius: 4px;
               transition: width .5s cubic-bezier(.4,0,.2,1); }

/* ── Scrollbar ── */
::-webkit-scrollbar { width: 5px; height: 5px; }
::-webkit-scrollbar-track { background: transparent; }
::-webkit-scrollbar-thumb { background: #1e3452; border-radius: 4px; }
::-webkit-scrollbar-thumb:hover { background: #2e4f7a; }

/* ── Pulse dot for "en rango" / live indicator ── */
@keyframes pulse-green {
  0%,100% { box-shadow: 0 0 0 0 rgba(52,211,153,.6); }
  50%      { box-shadow: 0 0 0 5px rgba(52,211,153,0); }
}
.dot-live {
  display: inline-block; width: 7px; height: 7px; border-radius: 50%;
  background: var(--green); vertical-align: middle; margin-right: 5px;
  animation: pulse-green 2.4s ease-in-out infinite;
}
.dot-out {
  display: inline-block; width: 7px; height: 7px; border-radius: 50%;
  background: var(--red); vertical-align: middle; margin-right: 5px;
}
"""

# -----------------------------------------------------------------------------
# HELPERS DE RENDERIZADO
# -----------------------------------------------------------------------------
def hf_cls(hf):
    """Alineado con los umbrales de alerta: rojo = crítico, amarillo = warning."""
    if hf is None: return ""
    if hf < HEALTH_FACTOR_ALERT:    return "hd"
    if hf < HEALTH_FACTOR_WARNING:  return "hw"
    return "hg"

def pnl_cls(v):
    return "pg" if (v or 0) >= 0 else "pr"

def hf_str(hf):
    if hf is None: return "&#8734;"   # ∞
    return "%.3f" % hf

def hf_risk_label(hf):
    """Etiqueta de riesgo (mismos niveles que Jupiter Lend 'Position Health')."""
    if hf is None:        return ("Sin deuda", "#4ade80")
    if hf < 1.2:          return ("Muy arriesgado", "#f87171")
    if hf < 1.5:          return ("Arriesgado", "#fb923c")
    if hf < 2.0:          return ("Moderado", "#fbbf24")
    return ("Seguro", "#4ade80")

def hf_bar(hf, collateral_usd=None, debt_usd=None):
    """HF + 'uso del límite' como en Jupiter: LTV actual / umbral de liquidación.
    La barra se llena hacia el límite (100% = liquidación). Uso = 1/HF; el
    umbral efectivo = LTV × HF (ponderado por todo el colateral)."""
    if hf is None:
        return "<span style='color:#546e7a'>&#8734;</span>"
    use_pct = min(100.0 / hf, 100.0) if hf > 0 else 100.0
    label, color = hf_risk_label(hf)
    ltv_html = ""
    if collateral_usd and debt_usd and collateral_usd > 0:
        ltv = debt_usd / collateral_usd * 100
        ltv_html = (" <span style='color:#94a3b8;font-size:.85em'>LTV %.1f%% / m&#225;x %.1f%%</span>"
                    % (ltv, ltv * hf))
    return (
        "<span style='font-weight:600;color:%s'>HF %.3f</span>"
        "<span class='hf-bar-wrap' style='border-color:%s' title='Uso del l&#237;mite de liquidaci&#243;n: %.1f%%'>"
        "<span class='hf-bar-fill' style='width:%.1f%%;background:%s'></span></span>"
        "<br><span style='color:%s;font-weight:700;font-size:.85em'>%s</span>"
        " <span style='color:%s;font-size:.85em'>&#183; uso del l&#237;mite %.1f%%</span>%s"
    ) % (color, hf, color, use_pct, use_pct, color, color, label, color, use_pct, ltv_html)


def invested_usd(entry: dict) -> float:
    """Capital invertido en una posición = neto (colateral − deuda) cuando el
    monitor empezó a seguirla (entry_net_usd, foto de first_seen) + los flujos
    de capital registrados DESPUÉS de esa fecha:
      · depósitos (+) y retiradas (−), netos de la deuda pedida o repagada en
        el mismo movimiento (capital_usd); re-apalancar o desapalancar ≈ 0.
      · eventos de deuda sin movimiento de colateral (pedir prestado y sacarlo
        de la posición = retirar capital; repagar con fondos propios = aportarlo).
    Eventos antiguos sin capital_usd: se cuenta su valor en USD (depósitos).
    AAVE: los eventos por token del mismo día en que se empezó a seguir el
    token son el saldo ya existente (incluido en la foto), no flujos nuevos."""
    if not entry:
        return 0.0
    if entry.get("reconciled_onchain"):
        # Historial reconstruido desde la blockchain desde la APERTURA: capital
        # propio = Σ (colateral × precio − deuda pedida) de cada operación.
        # Las liquidaciones no son flujo de capital (su pérdida ya está en el neto).
        if "capital_usd_onchain" in entry:
            # Capital conciliado hasta la fecha de conciliación + flujos que el
            # monitor detecte DESPUÉS (eventos sin 'src', creados en vivo).
            rd   = entry["reconciled_onchain"]
            cap  = float(entry["capital_usd_onchain"])
            def _live(ev):
                return (not ev.get("src") and ev.get("date", "") >= rd
                        and ev.get("kind") in ("deposit", "withdraw", "debt"))
            for ev in (entry.get("dep_events") or []):
                if _live(ev):
                    cap += float(ev.get("capital_usd") or 0)
            for tok in (entry.get("tokens") or {}).values():
                for ev in (tok.get("dep_events") or []):
                    if _live(ev):
                        cap += float(ev.get("capital_usd") or 0)
            for ev in (entry.get("flow_events") or []):
                if _live(ev):
                    cap += float(ev.get("capital_usd") or 0)
            return cap
        return sum(float(ev.get("capital_usd") or 0) for ev in (entry.get("dep_events") or [])
                   if ev.get("kind") != "liquidation")
    base = float(entry.get("entry_net_usd") or 0)
    if base <= 0:
        return base

    def _flow(ev):
        if "capital_usd" in ev:
            return float(ev.get("capital_usd") or 0)
        return float(ev.get("usd") or 0) if float(ev.get("amt") or 0) > 0 else 0.0

    added = 0.0
    fs = entry.get("first_seen", "")
    for ev in (entry.get("dep_events") or []):
        if ev.get("date", "") > fs:
            added += _flow(ev)
    for ev in (entry.get("flow_events") or []):
        if ev.get("date", "") > fs:
            added += _flow(ev)
    for tok in (entry.get("tokens") or {}).values():
        tfs = max(fs, tok.get("first_seen", ""))
        for ev in (tok.get("dep_events") or []):
            if ev.get("date", "") > tfs:
                added += _flow(ev)
    return base + added


def estimated_interest(borrowed_usd: float, borrow_apy_pct, since_date: str):
    """Interés estimado pagado desde since_date (YYYY-MM-DD) con el tipo de
    deuda actual: deuda × (1 − (1+apy)^(−días/365)). Sustituye a
    'deuda actual − deuda inicial', que mezclaba interés con nuevos préstamos,
    repagos, variaciones de precio de deudas no estables y, en Kamino, una
    deuda inicial guardada sin intereses. Devuelve (interés, días) o None."""
    if borrow_apy_pct is None or borrowed_usd <= 0 or not since_date:
        return None
    try:
        d0   = datetime.date.fromisoformat(since_date[:10])
        days = max((datetime.date.today() - d0).days, 0)
    except Exception:
        return None
    apy = float(borrow_apy_pct) / 100.0
    return borrowed_usd * (1.0 - (1.0 + apy) ** (-days / 365.0)), days


# ── Precio objetivo por token (para valorar deudas volátiles al objetivo) ─────
TARGET_PX = {}   # sym normalizado -> objetivo medio ponderado (lo rellena make_dashboard)

def _norm_sym(s):
    return {"wSOL": "SOL", "WBTC": "BTC", "cbBTC": "BTC", "WETH": "ETH"}.get(s, s)

def build_target_map(pstate: dict) -> dict:
    """Objetivo (+ROI_TARGET sobre el ∅ de entrada) por token, ponderado por la
    cantidad en cada posición. BTC agrupa WBTC/cbBTC y ETH agrupa WETH."""
    from pm_fetch import avg_entry_price
    acc = {}
    def _add(sym, avg, amt):
        if not sym or sym in STABLES or not avg or amt <= 0:
            return
        k = _norm_sym(sym)
        a = acc.setdefault(k, [0.0, 0.0])
        a[0] += avg * (1 + ROI_TARGET) * amt
        a[1] += amt
    for e in (pstate.get("kamino_entries") or {}).values():
        _add(e.get("dep_token_sym"), avg_entry_price(e), float(e.get("last_dep_amt") or 0))
    for ch in (pstate.get("aave_entries") or {}).values():
        for sym, te in (ch.get("tokens") or {}).items():
            _add(sym, avg_entry_price(te), float(te.get("last_dep_amt") or 0))
    TARGET_PX.clear()
    TARGET_PX.update({k: v[0] / v[1] for k, v in acc.items() if v[1] > 0})
    return TARGET_PX

def debt_at_target(bor_tokens, fallback_usd: float):
    """Deuda valorada en el escenario objetivo: estables a 1 $, volátiles (p.ej.
    cbBTC) a SU precio objetivo, igual que la 'Distribución al objetivo'.
    Devuelve (usd, nota) — nota vacía si toda la deuda es estable."""
    if not bor_tokens:
        return fallback_usd, ""
    usd, vol = 0.0, []
    for t in bor_tokens:
        s = t.get("sym") or "?"
        a = float(t.get("amount") or 0)
        if s in STABLES:
            usd += float(t.get("usd") or a)
        else:
            tp = TARGET_PX.get(_norm_sym(s))
            if tp:
                usd += a * tp
                vol.append("%s a %s" % (s, fmt_usd(tp)))
            else:
                usd += float(t.get("usd") or 0)
                vol.append("%s a precio actual" % s)
    return usd, (" (deuda: %s)" % ", ".join(vol)) if vol else ""
