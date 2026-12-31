import os
import random
import time
import uuid
from datetime import datetime, timezone

import requests

# --- Clés : variables d'environnement (GitHub) ou fichier .env (PC) ---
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

TOP_LIMIT = 100      # jeux du top, lus dans la liste "joueurs en ce moment"
EXTRA_LIMIT = 400    # autres jeux (petits, nouveautés...), cherchés 1 fois par heure
MAX_TRACKED = 800    # plafond de jeux mesurés à chaque passage

# Passage de 15 minutes. Le passage "complet" (découverte de nouveaux jeux
# + résumé par jour) a lieu une fois par heure : minute UTC < 15.
now = datetime.now(timezone.utc)
FULL_RUN = now.minute < 15
print("Mode :", "complet (découverte)" if FULL_RUN else "rapide (jeux déjà suivis)")


def get_with_retry(url, params=None, tries=5):
    r = None
    for attempt in range(tries):
        r = requests.get(url, params=params, timeout=30)
        if r.status_code == 429 or r.status_code >= 500:
            if attempt < tries - 1:
                time.sleep(min(2 ** attempt * 5, 40))  # 5, 10, 20, 40 secondes
            continue
        return r
    return r


def fetch_batch(url, ids, skipped):
    """Si Roblox refuse un paquet (400), on le coupe en deux pour isoler l'ID fautif."""
    if not ids:
        return []
    r = get_with_retry(url, params={"universeIds": ",".join(str(u) for u in ids)})
    if r.status_code == 200:
        return r.json()["data"]
    if r.status_code == 400:
        if len(ids) == 1:
            skipped.append(ids[0])
            return []
        time.sleep(1)
        mid = len(ids) // 2
        return fetch_batch(url, ids[:mid], skipped) + fetch_batch(url, ids[mid:], skipped)
    if r.status_code == 429:
        print("Roblox limite les demandes : paquet de", len(ids), "jeux reporté au prochain passage")
        return []
    r.raise_for_status()
    return []


BASE = "https://apis.roblox.com/explore-api/v1"
COMMON = {"sessionId": str(uuid.uuid4()), "device": "computer", "country": "all"}
INFO = {}  # universeId -> maturité, lue dans les listes Découvrir


def read_sort(sort_id, max_pages):
    ids, cursor = [], None
    for _ in range(max_pages):
        params = {**COMMON, "sortId": sort_id}
        if cursor:
            params["cursor"] = cursor
        r = get_with_retry(f"{BASE}/get-sort-content", params=params)
        if r.status_code != 200:
            break
        d = r.json()
        for g in d.get("games", []):
            u = g.get("universeId")
            if u and u not in ids:
                ids.append(u)
            if u and g.get("contentMaturity") is not None:
                INFO[u] = {
                    "content_maturity": g.get("contentMaturity"),
                    "min_age": g.get("minimumAge"),
                }
        cursor = d.get("nextPageCursor")
        if not cursor:
            break
        time.sleep(0.3)
    return ids


def discover():
    top = read_sort("top-playing-now", 10)[:TOP_LIMIT]
    extra = []
    r = get_with_retry(f"{BASE}/get-sorts", params=COMMON)
    sorts = r.json().get("sorts", []) if r.status_code == 200 else []
    for s in sorts:
        sid = s.get("sortId")
        if not sid or sid == "top-playing-now":
            continue
        try:
            got = read_sort(sid, 4)
        except Exception as e:
            print("  liste ignorée", sid, e)
            continue
        new = [u for u in got if u not in top and u not in extra]
        print(f"  liste {sid} : {len(got)} jeux, {len(new)} nouveaux")
        extra += new
        if len(extra) >= EXTRA_LIMIT:
            break
        time.sleep(0.3)
    return top + extra[:EXTRA_LIMIT]


def tracked_ids():
    """Jeux mesurés dans les dernières 24 h (vue tracked_ids dans Supabase)."""
    r = requests.get(
        f"{SUPABASE_URL}/rest/v1/tracked_ids?select=universe_id&limit=1000",
        headers=HEADERS, timeout=30,
    )
    r.raise_for_status()
    return [row["universe_id"] for row in r.json()]


def known_ids():
    """Tous les jeux déjà enregistrés : permet de reprendre ceux perdus après une panne."""
    ids = []
    while True:
        r = requests.get(
            f"{SUPABASE_URL}/rest/v1/games?select=universe_id&order=universe_id&limit=1000&offset={len(ids)}",
            headers=HEADERS, timeout=30,
        )
        r.raise_for_status()
        rows = r.json()
        ids += [row["universe_id"] for row in rows]
        if len(rows) < 1000:
            return ids


# --- Liste des jeux à mesurer ---
tracked = []
try:
    tracked = tracked_ids()
    print("Jeux déjà suivis :", len(tracked))
except Exception as e:
    print("Lecture des jeux suivis échouée :", e)

found = []
if FULL_RUN or not tracked:
    try:
        found = discover()
        print("Découverte :", len(found), "jeux")
    except Exception as e:
        print("Découverte échouée :", e)

known = []
try:
    known = known_ids()
    print("Jeux connus dans la base :", len(known))
except Exception as e:
    print("Lecture des jeux connus échouée :", e)

# Les jeux découverts d'abord (le top passe en premier), puis les jeux déjà suivis,
# puis les jeux connus qui ne sont plus suivis, tant qu'il reste de la place
current = list(dict.fromkeys(found + tracked))
seen = set(current)
missing = [u for u in known if u not in seen]
# Reprise en douceur : 100 jeux perdus au maximum par passage, tirés au hasard
back = random.sample(missing, min(100, len(missing)))
universe_ids = (current + back)[:MAX_TRACKED]
if not universe_ids:
    raise SystemExit("Aucun jeu à collecter")
print("Jeux à mesurer :", len(universe_ids))

# --- Lecture chez Roblox, par paquets de 100 ---
games, votes, skipped = [], {}, []
for i in range(0, len(universe_ids), 100):
    chunk = universe_ids[i:i + 100]
    games += fetch_batch("https://games.roblox.com/v1/games", chunk, skipped)
    for v in fetch_batch("https://games.roblox.com/v1/games/votes", chunk, []):
        votes[v["id"]] = v
    time.sleep(2)

if skipped:
    print("IDs ignorés (refusés par Roblox) :", skipped)
print("Stats récupérées pour", len(games), "jeux")

# --- Préparation des lignes ---
game_rows, snap_rows = [], []
for g in games:
    uid = g["id"]
    creator = g.get("creator") or {}
    row = {
        "universe_id": uid,
        "root_place_id": g.get("rootPlaceId"),
        "name": g["name"],
        "creator_id": creator.get("id"),
        "creator_name": creator.get("name"),
        "creator_type": creator.get("type"),
        "genre": g.get("genre"),
        "genre_l1": g.get("genre_l1"),
        "genre_l2": g.get("genre_l2"),
        "created_at": g.get("created"),
        "updated_at": g.get("updated"),
        "description": g.get("description"),
        "max_players": g.get("maxPlayers"),
        "price": g.get("price"),
        "copying_allowed": g.get("copyingAllowed"),
    }
    info = INFO.get(uid)
    if info:
        row["content_maturity"] = info["content_maturity"]
        row["min_age"] = info["min_age"]
    game_rows.append(row)
    v = votes.get(uid, {})
    snap_rows.append({
        "universe_id": uid,
        "playing": g.get("playing"),
        "visits": g.get("visits"),
        "favorites": g.get("favoritedCount"),
        "likes": v.get("upVotes"),
        "dislikes": v.get("downVotes"),
    })

# Sécurité : un même jeu ne doit apparaître qu'une fois par envoi (sinon Supabase refuse tout le paquet)
n_before = len(game_rows)
game_rows = list({x["universe_id"]: x for x in game_rows}.values())
snap_rows = list({x["universe_id"]: x for x in snap_rows}.values())
if len(game_rows) != n_before:
    print("Doublons retirés :", n_before - len(game_rows))

if not game_rows:
    raise SystemExit("Aucune donnée récupérée")

# --- Écriture dans Supabase ---
# Les lignes avec et sans maturité sont envoyées séparément, pour ne jamais écraser une valeur par du vide
with_info = [x for x in game_rows if "content_maturity" in x]
without_info = [x for x in game_rows if "content_maturity" not in x]
for rows in (with_info, without_info):
    if not rows:
        continue
    r = requests.post(
        f"{SUPABASE_URL}/rest/v1/games?on_conflict=universe_id",
        headers={**HEADERS, "Prefer": "resolution=merge-duplicates"},
        json=rows, timeout=90,
    )
    print("games    :", r.status_code, r.text[:200])
    r.raise_for_status()

r = requests.post(
    f"{SUPABASE_URL}/rest/v1/snapshots",
    headers=HEADERS, json=snap_rows, timeout=90,
)
print("snapshots:", r.status_code, r.text[:200])
r.raise_for_status()
print("OK :", len(snap_rows), "mesures enregistrées")

# --- Total des joueurs de ce passage (une ligne toutes les 15 min) ---
try:
    values = [s["playing"] for s in snap_rows if s["playing"] is not None]
    total, count = sum(values), len(values)
    if count >= 0.9 * len(universe_ids):
        r = requests.post(
            f"{SUPABASE_URL}/rest/v1/totals",
            headers=HEADERS,
            json={"total_playing": total, "games_count": count}, timeout=30,
        )
        print("totals   :", r.status_code, "total", total, "sur", count, "jeux", r.text[:150])
    else:
        print(f"totals   : ignoré, seulement {count} jeux mesurés sur {len(universe_ids)} attendus")
except Exception as e:
    print("totals   : erreur (sans gravité) :", e)

# --- Résumé par jour (une fois par heure) ---
if FULL_RUN:
    try:
        r = requests.post(
            f"{SUPABASE_URL}/rest/v1/rpc/rollup_daily",
            headers=HEADERS, json={}, timeout=120,
        )
        print("résumé jour :", r.status_code, r.text[:150])
    except Exception as e:
        print("résumé jour : erreur (sans gravité) :", e)

# --- Résumé par heure (une fois par heure) : sert aux "heures de pointe" de la fiche de jeu ---
if FULL_RUN:
    try:
        r = requests.post(
            f"{SUPABASE_URL}/rest/v1/rpc/rollup_hourly",
            headers=HEADERS, json={}, timeout=120,
        )
        print("résumé heure :", r.status_code, r.text[:150])
    except Exception as e:
        print("résumé heure : erreur (sans gravité) :", e)
