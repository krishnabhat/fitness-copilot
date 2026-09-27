#!/usr/bin/env python3
"""
withings_sync.py — pull body measurements (weight, bodyfat %, lean/muscle mass) from
the Withings Cloud API into the local health_metrics store, so a wifi scale flows into
the coach daily with no manual entry or Apple Health export.

Withings uses OAuth2 (no personal-token shortcut), so there's a one-time setup:

  1) Register a free app at https://developer.withings.com  (Dashboard → "Create an app").
     - Application type: "Public / Development"
     - Note the CLIENT ID and CLIENT SECRET.
     - Set a Callback/redirect URI (any https URL you control works for a copy-paste flow;
       https://localhost is fine). Use the SAME value below.
  2) python3 withings_sync.py --setup-app <CLIENT_ID> <CLIENT_SECRET> --redirect https://localhost
  3) python3 withings_sync.py --auth-url        # open the printed URL, click Allow
     → your browser lands on <redirect>?code=XXXX&state=...  (the page may look blank/broken;
       that's fine — copy the value of code= from the address bar)
  4) python3 withings_sync.py --exchange <CODE>  # saves access + refresh tokens
  5) python3 withings_sync.py --sync             # pulls measurements; run nightly

Tokens live in profile/.withings_key (perms 600) and refresh themselves on each sync,
so after step 4 it's hands-off. Withings rotates the refresh token on every refresh — we
always save the new one.

Logged metrics (deduped by metric+date), stored in the athlete's units (lb):
  weight (lb), bodyfat (%), lean_mass (lb, fat-free), muscle_mass (lb)
"""

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import health_metrics  # noqa: E402

CFG_FILE = os.path.expanduser("~/.claude/skills/fitness-copilot/profile/.withings_key")

AUTHORIZE_URL = "https://account.withings.com/oauth2_user/authorize2"
TOKEN_URL = "https://wbsapi.withings.net/v2/oauth2"
MEASURE_URL = "https://wbsapi.withings.net/measure"
SCOPE = "user.metrics"

# Withings measure type -> (our metric key, convert fn). Values arrive as value*10**unit.
KG_TO_LB = 2.20462
TYPE_MAP = {
    1:  ("weight",      lambda kg: round(kg * KG_TO_LB, 1)),   # weight (kg)
    6:  ("bodyfat",     lambda pct: round(pct, 1)),            # fat ratio (%)
    5:  ("lean_mass",   lambda kg: round(kg * KG_TO_LB, 1)),   # fat-free mass (kg)
    76: ("muscle_mass", lambda kg: round(kg * KG_TO_LB, 1)),   # muscle mass (kg)
}


def load_cfg():
    if os.path.exists(CFG_FILE):
        try:
            return json.load(open(CFG_FILE))
        except Exception:
            pass
    return {}


def save_cfg(cfg):
    os.makedirs(os.path.dirname(CFG_FILE), exist_ok=True)
    with open(CFG_FILE, "w") as f:
        json.dump(cfg, f, indent=2)
    os.chmod(CFG_FILE, 0o600)


def _post_form(url, data, bearer=None):
    body = urllib.parse.urlencode(data).encode()
    req = urllib.request.Request(url, data=body)
    req.add_header("Content-Type", "application/x-www-form-urlencoded")
    if bearer:
        req.add_header("Authorization", f"Bearer {bearer}")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read().decode())
        except Exception:
            sys.exit(f"ERROR: Withings HTTP {e.code}")
    except Exception as e:
        sys.exit(f"ERROR: Withings request failed: {e}")


# ---------- OAuth ----------

def auth_url(cfg):
    need = [k for k in ("client_id", "redirect_uri") if not cfg.get(k)]
    if need:
        sys.exit("ERROR: run --setup-app first (missing: " + ", ".join(need) + ").")
    params = {
        "response_type": "code",
        "client_id": cfg["client_id"],
        "scope": SCOPE,
        "redirect_uri": cfg["redirect_uri"],
        "state": "fitnesscopilot",
    }
    return AUTHORIZE_URL + "?" + urllib.parse.urlencode(params)


def exchange_code(cfg, code):
    res = _post_form(TOKEN_URL, {
        "action": "requesttoken",
        "grant_type": "authorization_code",
        "client_id": cfg["client_id"],
        "client_secret": cfg["client_secret"],
        "code": code.strip(),
        "redirect_uri": cfg["redirect_uri"],
    })
    if res.get("status") != 0:
        sys.exit(f"ERROR: token exchange failed: {json.dumps(res)[:300]}")
    _store_tokens(cfg, res["body"])
    print("✓ Withings connected. Tokens saved (perms 600).")


def _store_tokens(cfg, body):
    cfg["access_token"] = body["access_token"]
    cfg["refresh_token"] = body["refresh_token"]
    cfg["userid"] = body.get("userid")
    cfg["expires_at"] = int(time.time()) + int(body.get("expires_in", 3600)) - 60
    save_cfg(cfg)


def ensure_token(cfg):
    """Return a valid access token, refreshing (and persisting the rotated refresh token)
    if the current one is missing or within a minute of expiry."""
    if not cfg.get("refresh_token"):
        sys.exit("ERROR: not connected yet. Run --auth-url then --exchange <CODE>.")
    if cfg.get("access_token") and int(time.time()) < int(cfg.get("expires_at", 0)):
        return cfg["access_token"]
    res = _post_form(TOKEN_URL, {
        "action": "requesttoken",
        "grant_type": "refresh_token",
        "client_id": cfg["client_id"],
        "client_secret": cfg["client_secret"],
        "refresh_token": cfg["refresh_token"],
    })
    if res.get("status") != 0:
        sys.exit(f"ERROR: token refresh failed (re-auth may be needed): {json.dumps(res)[:200]}")
    _store_tokens(cfg, res["body"])
    return cfg["access_token"]


# ---------- measurements ----------

def collect(cfg, days):
    """Return {metric_key: {YYYY-MM-DD: value}} from Withings for the last `days`."""
    token = ensure_token(cfg)
    startdate = int(time.time()) - days * 86400
    res = _post_form(MEASURE_URL, {
        "action": "getmeas",
        "meastypes": ",".join(str(t) for t in TYPE_MAP),
        "category": 1,                 # 1 = real measurements (not user goals)
        "startdate": startdate,
        "enddate": int(time.time()),
    }, bearer=token)
    if res.get("status") != 0:
        sys.exit(f"ERROR: getmeas failed: {json.dumps(res)[:200]}")
    out = {}
    for grp in res.get("body", {}).get("measuregrps", []):
        day = datetime.fromtimestamp(grp.get("date", 0)).date().isoformat()
        for m in grp.get("measures", []):
            spec = TYPE_MAP.get(m.get("type"))
            if not spec:
                continue
            key, conv = spec
            real = m["value"] * (10 ** m["unit"])
            # latest group of the day wins (groups arrive newest-first)
            out.setdefault(key, {}).setdefault(day, conv(real))
    return out


def write_metrics(collected, dry_run):
    store = health_metrics.load()
    writes = []
    for key, byday in collected.items():
        existing = {e["date"] for e in store.get("metrics", {}).get(key, [])}
        for day, val in sorted(byday.items()):
            if day not in existing:
                writes.append((key, val, day))
    print("Withings sync " + ("(dry-run) " if dry_run else "") + "→ " +
          (", ".join(f"{k}×{len(v)}d" for k, v in collected.items()) or "no data"))
    print(f"  new readings to log: {len(writes)}")
    for k, v, d in writes[-10:]:
        print(f"    {d}  {k} = {v}")
    if dry_run or not writes:
        return
    for key, val, day in writes:
        store["metrics"].setdefault(key, []).append({"date": day, "value": val})
    for key in store["metrics"]:
        store["metrics"][key].sort(key=lambda e: e["date"])
    health_metrics.save(store)
    print(f"  ✓ logged {len(writes)} Withings readings.")


def status(cfg):
    if not cfg.get("client_id"):
        print("Withings: no app configured. Run --setup-app <ID> <SECRET> --redirect <URI>.")
        return
    connected = bool(cfg.get("refresh_token"))
    print(f"Withings app: client_id set, redirect={cfg.get('redirect_uri')}")
    print(f"  connected: {connected}" + (f", userid {cfg.get('userid')}" if connected else
          " — run --auth-url then --exchange <CODE>"))
    if connected:
        exp = int(cfg.get("expires_at", 0))
        print(f"  access token {'valid' if time.time() < exp else 'expired (auto-refreshes on sync)'}")


def main():
    p = argparse.ArgumentParser(description="Sync Withings body metrics into health_metrics.")
    p.add_argument("--setup-app", nargs=2, metavar=("CLIENT_ID", "CLIENT_SECRET"))
    p.add_argument("--redirect", default="https://localhost",
                   help="callback URI registered on the Withings app (default https://localhost)")
    p.add_argument("--auth-url", action="store_true", help="print the consent URL to open")
    p.add_argument("--exchange", metavar="CODE", help="exchange the auth code for tokens")
    p.add_argument("--sync", action="store_true", help="pull measurements into health_metrics")
    p.add_argument("--days", type=int, default=30)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--status", action="store_true")
    args = p.parse_args()

    cfg = load_cfg()

    if args.setup_app:
        cfg["client_id"], cfg["client_secret"] = args.setup_app
        cfg["redirect_uri"] = args.redirect
        save_cfg(cfg)
        print("✓ Withings app saved. Next: python3 withings_sync.py --auth-url")
        return
    if args.auth_url:
        print(auth_url(cfg))
        return
    if args.exchange:
        exchange_code(cfg, args.exchange)
        return
    if args.sync:
        write_metrics(collect(cfg, args.days), args.dry_run)
        return
    status(cfg)


if __name__ == "__main__":
    main()
