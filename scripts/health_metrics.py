#!/usr/bin/env python3
"""
health_metrics.py — track the athlete's top-value health/fitness metrics and flag
when each is due for re-measurement (like a good coach who keeps you accountable).

Stores a dated history per metric in profile/health_metrics.json and computes
trends, BMI (from weight + height), and a "what's due now" list based on each
metric's recommended cadence.

Usage:
  python3 health_metrics.py --log weight=160 --date 2026-07-01
  python3 health_metrics.py --log vo2max=42
  python3 health_metrics.py --log bp=120/80
  python3 health_metrics.py --summary        # latest values + trend
  python3 health_metrics.py --due            # metrics overdue for re-measurement
  python3 health_metrics.py --set-height 175 # cm, enables BMI

Known metrics (cadence in days): weight 7 · waist 30 · resting_hr 30 · hrv 30 ·
bp 90 · vo2max 90 · mile_time 90 · bodyfat_dexa 180 · bloodwork 180.
Unknown keys are still logged (no cadence/label).
"""

import argparse
import json
import os
from datetime import date, datetime

STORE = os.path.expanduser("~/.claude/skills/fitness-copilot/profile/health_metrics.json")

# key: (label, unit, cadence_days)
KNOWN = {
    "weight": ("Bodyweight", "lb", 7),
    "waist": ("Waist", "in", 30),
    "resting_hr": ("Resting HR", "bpm", 30),
    "hrv": ("HRV", "ms", 30),
    "bp": ("Blood pressure", "mmHg", 90),
    "vo2max": ("VO2max", "ml/kg/min", 90),
    "mile_time": ("1-mile time", "min", 90),
    "bodyfat_dexa": ("Body fat (DEXA)", "%", 180),
    "bloodwork": ("Bloodwork / labs", "panel", 180),
}


def load():
    if os.path.exists(STORE):
        try:
            with open(STORE) as f:
                return json.load(f)
        except Exception:
            pass
    return {"height_cm": None, "metrics": {}}


def save(data):
    with open(STORE, "w") as f:
        json.dump(data, f, indent=2)
    os.chmod(STORE, 0o600)


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def log_metric(data, key, value, when):
    series = data["metrics"].setdefault(key, [])
    series.append({"date": when, "value": value})
    series.sort(key=lambda e: e["date"])
    print(f"logged {key} = {value} @ {when}")


def bmi(data):
    h = data.get("height_cm")
    w = data["metrics"].get("weight")
    if not h or not w:
        return None
    last = _num(w[-1]["value"])
    if last is None:
        return None
    kg = last * 0.453592
    return round(kg / ((h / 100) ** 2), 1)


def rhr_trend(data, days=7, threshold=2.0):
    """Robust weekly resting-HR trend: median of the last `days` vs the prior `days`.
    Median resists single-day spikes (e.g. one poor night). Returns a dict describing
    the trend, or None if there isn't enough data. 'rising' means resting HR is creeping
    up week-over-week — an early over-reaching signal even when today's readiness is fine."""
    import statistics
    vals = []
    for e in data.get("metrics", {}).get("resting_hr", []):
        v = _num(e.get("value"))
        if v is not None:
            vals.append(v)
    if len(vals) < days + 3:
        return None
    last, prev = vals[-days:], vals[-2 * days:-days]
    if len(prev) < max(3, days - 3):
        return None
    ml, mp = statistics.median(last), statistics.median(prev)
    delta = ml - mp
    direction = "rising" if delta >= threshold else ("falling" if delta <= -threshold else "stable")
    return {"direction": direction, "delta": round(delta, 1),
            "last_median": round(ml, 1), "prev_median": round(mp, 1), "days": days}


def print_autoregulation(data):
    """Emit the resting-HR trend line the planner reads to decide a trend-based back-off."""
    t = rhr_trend(data)
    if not t:
        return
    print()
    if t["direction"] == "rising":
        print(f"⚠ AUTOREGULATION — RESTING-HR TREND: RISING {t['delta']:+.1f} bpm "
              f"({t['days']}d median {t['prev_median']}→{t['last_median']} bpm). "
              f"→ BACK OFF today: cut volume ~30–40% and cap intensity (more Zone 2 / mobility), "
              f"EVEN IF today's readiness looks fine. A rising weekly resting HR is an early "
              f"over-reaching signal a single good readiness reading can mask.")
    else:
        print(f"Autoregulation — resting-HR {t['days']}d trend: {t['direction']} "
              f"({t['delta']:+.1f} bpm, median {t['prev_median']}→{t['last_median']}). "
              f"No trend-based back-off.")


APPLEHEALTH_STAMP = os.path.expanduser(
    "~/.claude/skills/fitness-copilot/profile/.applehealth_last_import")


def _age_days(series):
    """Days since the newest reading in a series, or None if there are none."""
    if not series:
        return None
    try:
        return (date.today() - datetime.fromisoformat(series[-1]["date"]).date()).days
    except (ValueError, TypeError, KeyError):
        return None


def readiness_check(data, max_age_days=2):
    """TODAY's recovery picture, with the age of every number that feeds it.

    This exists because a plan can sit in the queue for days behind the completion
    gate: on 2026-11-03 the athlete trained off a plan whose recovery panel was from
    2026-10-28. Any decision to re-send a queued plan OR to write a new one must be
    made against readings from today, so this returns both the values and their age.

    Verdicts: 'stale'   — readiness older than max_age_days; don't trust it, re-sync.
              'back_off' — fresh, but readiness low or resting HR trending up.
              'ok'      — fresh and clear to train as planned.
    """
    metrics = data.get("metrics", {})
    out = {"values": {}, "ages": {}, "verdict": "ok", "reasons": []}
    for key in ("readiness", "hrv", "resting_hr"):
        series = metrics.get(key) or []
        out["ages"][key] = _age_days(series)
        out["values"][key] = _num(series[-1]["value"]) if series else None

    r_age, r_val = out["ages"].get("readiness"), out["values"].get("readiness")
    if r_age is None:
        out["verdict"] = "stale"
        out["reasons"].append("no readiness reading has ever been logged")
    elif r_age > max_age_days:
        out["verdict"] = "stale"
        out["reasons"].append(f"readiness is {r_age}d old (want ≤{max_age_days}d) — "
                              "re-run oura_sync.py before deciding anything")

    trend = rhr_trend(data)
    out["rhr_trend"] = trend
    if out["verdict"] != "stale":
        if r_val is not None and r_val < 70:
            out["verdict"] = "back_off"
            out["reasons"].append(f"readiness {r_val:.0f} is below 70")
        if trend and trend["direction"] == "rising":
            out["verdict"] = "back_off"
            out["reasons"].append(
                f"resting HR trending up {trend['delta']:+.1f} bpm "
                f"({trend['prev_median']}→{trend['last_median']})")

    # Apple Health has NO cloud API — it only arrives via a manual export.zip import.
    # So "check Apple Health" can only mean: is the imported data still current?
    stamp = None
    if os.path.exists(APPLEHEALTH_STAMP):
        try:
            stamp = open(APPLEHEALTH_STAMP).read().strip()[:10]
        except OSError:
            stamp = None
    out["applehealth_last_import"] = stamp
    out["applehealth_age_days"] = (
        (date.today() - datetime.fromisoformat(stamp).date()).days if stamp else None)
    return out


def print_readiness_check(data, max_age_days=2):
    """Compact block the nightly planner reads before it decides anything."""
    c = readiness_check(data, max_age_days)
    print("=== TODAY'S READINESS CHECK ===")
    for key, label in (("readiness", "Readiness"), ("hrv", "HRV"), ("resting_hr", "Resting HR")):
        v, a = c["values"].get(key), c["ages"].get(key)
        if v is None:
            print(f"  {label:11s} — never logged")
        else:
            age = "today" if a == 0 else ("yesterday" if a == 1 else f"{a}d old")
            flag = "  ⚠ STALE" if (a is not None and a > max_age_days) else ""
            print(f"  {label:11s} {v:g}   ({age}){flag}")
    ah_age = c["applehealth_age_days"]
    if ah_age is None:
        print("  Apple Health — never imported (manual export.zip only; no API)")
    else:
        print(f"  Apple Health — last import {ah_age}d ago"
              + ("  ⚠ export a fresh one" if ah_age > 14 else ""))
    print(f"  VERDICT: {c['verdict'].upper()}")
    for r in c["reasons"]:
        print(f"    • {r}")
    if c["verdict"] == "stale":
        print("  → Do NOT plan or re-send off these numbers. Re-sync first; if the sync "
              "cannot run, say so in the plan rather than presenting old data as current.")
    elif c["verdict"] == "back_off":
        print("  → Scale TODAY down (volume ~30-40% less, cap intensity) and say why in the plan.")
    return c


def summary(data):
    print("=== Health & fitness metrics ===")
    h = data.get("height_cm")
    if h:
        b = bmi(data)
        print(f"Height {h} cm" + (f" · BMI {b}" if b else ""))
    metrics = data.get("metrics", {})
    if not metrics:
        print("(nothing logged yet)")
        return
    for key, series in metrics.items():
        label = KNOWN.get(key, (key, "", None))[0]
        unit = KNOWN.get(key, (key, "", None))[1]
        latest = series[-1]
        line = f"• {label}: {latest['value']}{(' ' + unit) if unit else ''} ({latest['date']})"
        if len(series) >= 2:
            a, b_ = _num(series[0]["value"]), _num(latest["value"])
            if a is not None and b_ is not None and a != 0:
                delta = b_ - a
                line += f"   since {series[0]['date']}: {delta:+.1f} ({(delta/a*100):+.0f}%)"
        print(line)
    print_autoregulation(data)


def due(data, verbose=True):
    today = date.today()
    overdue = []
    metrics = data.get("metrics", {})
    for key, (label, unit, cadence) in KNOWN.items():
        if cadence is None:
            continue
        series = metrics.get(key)
        if not series:
            overdue.append((label, None, cadence))
            continue
        last = datetime.fromisoformat(series[-1]["date"]).date()
        age = (today - last).days
        if age >= cadence:
            overdue.append((label, age, cadence))
    if verbose:
        if not overdue:
            print("✅ All tracked metrics are up to date.")
        else:
            print("📋 Time to measure / update:")
            for label, age, cadence in overdue:
                if age is None:
                    print(f"   • {label} — never logged (recommended every {cadence}d)")
                else:
                    print(f"   • {label} — last {age}d ago (every {cadence}d)")
    return overdue


def main():
    p = argparse.ArgumentParser(description="Track health/fitness metrics.")
    p.add_argument("--log", metavar="KEY=VALUE", help="log a metric, e.g. vo2max=42 or bp=120/80")
    p.add_argument("--date", help="date for --log (YYYY-MM-DD, default today)")
    p.add_argument("--set-height", type=float, metavar="CM", help="set height in cm (enables BMI)")
    p.add_argument("--summary", action="store_true")
    p.add_argument("--due", action="store_true")
    p.add_argument("--readiness-check", action="store_true",
                   help="today's recovery numbers WITH their age + a train/back-off/stale verdict")
    args = p.parse_args()

    data = load()
    changed = False

    if args.set_height:
        data["height_cm"] = args.set_height
        changed = True
        print(f"height set to {args.set_height} cm")
    if args.log:
        if "=" not in args.log:
            p.error("--log must be KEY=VALUE")
        key, value = args.log.split("=", 1)
        when = args.date or date.today().isoformat()
        log_metric(data, key.strip(), value.strip(), when)
        changed = True
    if changed:
        save(data)
    if args.summary:
        summary(data)
    if args.due:
        due(data)
    if args.readiness_check:
        print_readiness_check(data)
    if not (args.log or args.set_height or args.summary or args.due
            or args.readiness_check):
        summary(data)
        print()
        due(data)


if __name__ == "__main__":
    main()
