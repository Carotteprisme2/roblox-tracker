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
PAUSE = 0.2
NOW_ISO = datetime.now(timezone.utc).isoformat()
failed = []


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


def ok(r):
    return r is not None and r.status_code == 200


def js(r):
    try:
        return r.json()
    except Exception:
        return None


def write(table, rows, conflict=None, chunk=200):
    """Écrit des lignes dans Supabase. conflict = colonne clé pour mettre à jour au lieu de dupliquer."""
    if not rows:
        print(f"{table:13}: rien à écrire")
        return
    url = f"{SUPABASE_URL}/rest/v1/{table}"
    headers = dict(HEADERS)
    if conflict:
        url += f"?on_conflict={conflict}"
        headers["Prefer"] = "resolution=merge-duplicates"
    for i in range(0, len(rows), chunk):
        r = requests.post(url, headers=headers, json=rows[i:i + chunk], timeout=60)
        print(f"{table:13}:", r.status_code, r.text[:150])
        if r.status_code >= 300:
            failed.append(table)
            return


# --- Jeux mesurés récemment dans ta base ---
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

# --- Images : par paquets de 50 jeux ---
icon_rows, thumb_rows = [], []
for i in range(0, len(ids), 50):
    chunk = ",".join(str(u) for u in ids[i:i + 50])

    r = get("https://thumbnails.roblox.com/v1/games/icons",
            params={"universeIds": chunk, "returnPolicy": "PlaceHolder",
                    "size": "256x256", "format": "Png", "isCircular": "false"})
    if ok(r):
        for x in (js(r) or {}).get("data", []):
            if x.get("state") == "Completed" and x.get("imageUrl"):
                icon_rows.append({"universe_id": x["targetId"], "icon_url": x["imageUrl"]})
    time.sleep(PAUSE)

    r = get("https://thumbnails.roblox.com/v1/games/multiget/thumbnails",
            params={"universeIds": chunk, "countPerUniverse": 1,
                    "size": "768x432", "format": "Png", "isCircular": "false"})
    if ok(r):
        for x in (js(r) or {}).get("data", []):
            for t in x.get("thumbnails") or []:
                if t.get("state") == "Completed" and t.get("imageUrl"):
                    thumb_rows.append({"universe_id": x["universeId"], "thumbnail_url": t["imageUrl"]})
                    break
    time.sleep(PAUSE)

print("Images :", len(icon_rows), "icônes,", len(thumb_rows), "miniatures")

# --- Un jeu à la fois : badges, game passes, événements, langues ---
extra_rows, pass_rows, event_rows, lang_rows = [], [], [], []
stat = {k: Counter() for k in ("badges", "passes", "events", "langues")}

for u in ids:
    row = {"universe_id": u}

    # Badges
    r = get(f"https://badges.roblox.com/v1/universes/{u}/badges",
            params={"limit": 100, "sortOrder": "Asc"})
    row["badges_status"] = r.status_code if r is not None else None
    stat["badges"][row["badges_status"]] += 1
    if ok(r):
        items = (js(r) or {}).get("data", [])
        stats = [(b.get("statistics") or {}) for b in items]
        row["badge_count"] = len(items)
        row["badge_awarded_total"] = sum(s.get("awardedCount") or 0 for s in stats)
        row["badge_awarded_24h"] = sum(s.get("pastDayAwardedCount") or 0 for s in stats)
    time.sleep(PAUSE)

    # Game passes (avec les prix)
    r = get(f"https://apis.roblox.com/game-passes/v1/universes/{u}/game-passes",
            params={"passView": "Full", "pageSize": 50})
    row["passes_status"] = r.status_code if r is not None else None
    stat["passes"][row["passes_status"]] += 1
    if ok(r):
        items = (js(r) or {}).get("gamePasses", [])
        prices = [p.get("price") for p in items if p.get("price") is not None]
        row["pass_count"] = len(items)
        row["pass_min_price"] = min(prices) if prices else None
        row["pass_max_price"] = max(prices) if prices else None
        for p in items:
            if p.get("id") is None:
                continue
            pass_rows.append({
                "pass_id": p["id"], "universe_id": u,
                "name": p.get("displayName") or p.get("name"),
                "price": p.get("price"), "is_for_sale": p.get("isForSale"),
                "created_at": p.get("created"), "updated_at": p.get("updated"),
                "last_seen_at": NOW_ISO,
            })
    time.sleep(PAUSE)

    # Événements (passés, en cours et à venir)
    r = get(f"https://apis.roblox.com/virtual-events/v1/universes/{u}/virtual-events")
    stat["events"][r.status_code if r is not None else None] += 1
    if ok(r):
        for e in (js(r) or {}).get("data", []):
            if not e.get("id"):
                continue
            t = e.get("eventTime") or {}
            cats = e.get("eventCategories") or []
            event_rows.append({
                "event_id": str(e["id"]), "universe_id": u,
                "title": e.get("title"), "subtitle": e.get("subtitle"),
                "description": e.get("description"), "status": e.get("eventStatus"),
                "category": cats[0].get("category") if cats else None,
                "start_utc": t.get("startUtc"), "end_utc": t.get("endUtc"),
                "created_utc": e.get("createdUtc"), "updated_utc": e.get("updatedUtc"),
                "last_seen_at": NOW_ISO,
            })
    time.sleep(PAUSE)

    # Langues
    r = get(f"https://gameinternationalization.roblox.com/v1/supported-languages/games/{u}")
    stat["langues"][r.status_code if r is not None else None] += 1
    if ok(r):
        codes = [x.get("languageCode") for x in (js(r) or {}).get("data", []) if x.get("languageCode")]
        if codes:
            lang_rows.append({"universe_id": u, "languages": ",".join(codes), "language_count": len(codes)})
    time.sleep(PAUSE)

    extra_rows.append(row)

for k, c in stat.items():
    print(f"Statuts {k:8}:", dict(c))

# --- Écriture ---
cols = ["universe_id", "badge_count", "badge_awarded_total", "badge_awarded_24h",
        "pass_count", "pass_min_price", "pass_max_price", "badges_status", "passes_status"]
write("game_extra", [{c: row.get(c) for c in cols} for row in extra_rows])
write("game_passes", pass_rows, conflict="pass_id")
write("game_events", event_rows, conflict="event_id")
write("game_profile", icon_rows, conflict="universe_id")
write("game_profile", thumb_rows, conflict="universe_id")
write("game_profile", lang_rows, conflict="universe_id")

if failed:
    raise SystemExit("Écritures échouées : " + ", ".join(sorted(set(failed))))
print("OK")
