import os
import time
from collections import Counter
from datetime import datetime, timedelta, timezone

import requests

env = dict(os.environ)
if os.path.exists(".env"):
    with open(".env", encoding="utf-8-sig") as f:
        for line in f:
            if "=" in line:
                k, v = line.strip().split("=", 1)
                env.setdefault(k, v)

SUPABASE_URL = env["SUPABASE_URL"].strip().rstrip("/")
HEADERS = {
    "apikey": env["SUPABASE_KEY"].strip(),
    "Content-Type": "application/json",
}
MAX_GAMES = 600


def get(url, params=None, tries=3):
    r = None
    for attempt in range(tries):
        try:
            r = requests.get(url, params=params, timeout=30)
        except Exception:
            time.sleep(2)
            continue
        if r.status_code == 429 or r.status_code >= 500:
            time.sleep(2 ** attempt * 2)
            continue
        return r
    return r


# Jeux mesurés récemment dans ta base
since = (datetime.now(timezone.utc) - timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
r = requests.get(
    f"{SUPABASE_URL}/rest/v1/snapshots",
    headers=HEADERS,
    params={"select": "universe_id,playing", "ts": f"gte.{since}",
            "order": "playing.desc", "limit": "5000"},
    timeout=60,
)
r.raise_for_status()
ids = []
for row in r.json():
    if row["universe_id"] not in ids:
        ids.append(row["universe_id"])
ids = ids[:MAX_GAMES]
print("Jeux à enrichir :", len(ids))

rows = []
b_stat, p_stat = Counter(), Counter()
for u in ids:
    row = {"universe_id": u}

    # --- Badges ---
    r = get(f"https://badges.roblox.com/v1/universes/{u}/badges",
            params={"limit": 100, "sortOrder": "Asc"})
    row["badges_status"] = r.status_code if r is not None else None
    b_stat[row["badges_status"]] += 1
    if r is not None and r.status_code == 200:
        try:
            items = r.json().get("data", [])
            stats = [(b.get("statistics") or {}) for b in items]
            row["badge_count"] = len(items)
            row["badge_awarded_total"] = sum(s.get("awardedCount") or 0 for s in stats)
            row["badge_awarded_24h"] = sum(s.get("pastDayAwardedCount") or 0 for s in stats)
        except Exception as e:
            print("badges illisibles", u, e)
    time.sleep(0.3)

    # --- Game passes ---
    r = get(f"https://games.roblox.com/v1/games/{u}/game-passes",
            params={"limit": 100, "sortOrder": "Asc"})
    row["passes_status"] = r.status_code if r is not None else None
    p_stat[row["passes_status"]] += 1
    if r is not None and r.status_code == 200:
        try:
            items = r.json().get("data", [])
            prices = [p.get("price") for p in items if p.get("price") is not None]
            row["pass_count"] = len(items)
            row["pass_min_price"] = min(prices) if prices else None
            row["pass_max_price"] = max(prices) if prices else None
        except Exception as e:
            print("game passes illisibles", u, e)
    time.sleep(0.3)

    rows.append(row)

print("Statuts badges     :", dict(b_stat))
print("Statuts game passes:", dict(p_stat))

if not rows:
    raise SystemExit("Rien à écrire")

# Toutes les lignes doivent avoir les mêmes colonnes
cols = ["universe_id", "badge_count", "badge_awarded_total", "badge_awarded_24h",
        "pass_count", "pass_min_price", "pass_max_price", "badges_status", "passes_status"]
rows = [{c: row.get(c) for c in cols} for row in rows]

for i in range(0, len(rows), 200):
    r = requests.post(f"{SUPABASE_URL}/rest/v1/game_extra",
                      headers=HEADERS, json=rows[i:i + 200], timeout=60)
    print("game_extra :", r.status_code, r.text[:200])
    r.raise_for_status()
print("OK :", len(rows), "lignes")
