#!/usr/bin/env python3
"""pm_state — Gestión del estado persistente del portfolio."""
import json, os, datetime, shutil
from pm_config import PORTFOLIO_STATE

def load_portfolio_state() -> dict:
    bak = PORTFOLIO_STATE + ".bak"
    for path in [PORTFOLIO_STATE, bak]:
        if not os.path.exists(path):
            continue
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if path == bak:
                print("  ! portfolio_state.json corrupto — usando backup .bak")
            return data
        except (json.JSONDecodeError, OSError) as e:
            print("  ! No se pudo cargar %s: %s" % (os.path.basename(path), e))
    print("  ! Sin estado previo — iniciando desde cero")
    return {"history": [], "last_notified_hf": {}}

def save_portfolio_state(state: dict) -> None:
    tmp = PORTFOLIO_STATE + ".tmp"
    bak = PORTFOLIO_STATE + ".bak"
    try:
        # 1. Serialise to string first — catches any non-serialisable values
        payload = json.dumps(state, indent=2)
        # 2. Write to .tmp
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(payload)
            f.flush()
            try:
                os.fsync(f.fileno())
            except (OSError, AttributeError):
                pass  # fsync not supported on all platforms/FS; flush is enough
        # 3. Verify .tmp is valid JSON before replacing
        with open(tmp, "r", encoding="utf-8") as f:
            json.load(f)
        # 4. Backup current file then atomically replace
        if os.path.exists(PORTFOLIO_STATE):
            try:
                shutil.copy2(PORTFOLIO_STATE, bak)
            except OSError:
                pass
        os.replace(tmp, PORTFOLIO_STATE)
    except Exception as e:
        print("  ! save_portfolio_state error: %s (state NOT saved)" % e)
        raise

def update_history(pstate: dict, total: float, orca: float, loopings: float,
                   extra: dict | None = None) -> None:
    """extra: métricas opcionales del día (kamino/jup/aave/wallet, ltv, hf_min,
    apy, sol_px). Las claves con valor None se omiten; las entradas antiguas
    del historial simplemente no las tienen — los lectores deben usar .get()."""
    today   = datetime.datetime.now().strftime("%Y-%m-%d")   # fecha local (como el resumen diario)
    history = pstate.get("history", [])

    # Guardia anti-corrupción: si el total es < 40% del último valor guardado
    # (excluyendo la entrada de hoy), probablemente hubo fallos de API.
    # En ese caso no sobreescribimos para no contaminar el historial.
    prev_entries = [e for e in history if e["date"] < today]
    if prev_entries:
        last_total = prev_entries[-1]["total"]
        if last_total > 0 and total < last_total * 0.40:
            print("  ! update_history: total $%.0f es <40%% del anterior $%.0f — "
                  "posible fallo de API, entrada descartada." % (total, last_total))
            return

    payload = {"total": total, "orca": orca, "loopings": loopings}
    for k, v in (extra or {}).items():
        if v is not None:
            payload[k] = v
    for entry in history:
        if entry["date"] == today:
            entry.update(payload)
            break
    else:
        history.append({"date": today, **payload})
    pstate["history"] = sorted(history, key=lambda x: x["date"])[-90:]
