import os
import time
import uuid
import requests

# --- Lecture des clés : variables d'environnement (GitHub) ou fichier .env (PC) ---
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

LIMIT = 100  # nombre de jeux à suivre


def get_with_retry(url, params=None, tries=4):
    """GET avec nouvelles tentatives si Roblox répond 429 ou 5xx."""
    r = None
    for attempt in range(tries):
        r = requests.get(url, params=params, timeout=30)
        if r.status_code == 429 or r.status_code >= 500:
            time.sleep(2 ** attempt * 2)
            continue
        return r
    return r


def fetch_batch(url, ids, skipped):
    """Interroge Roblox pour une liste d'IDs. Si un 400 survient,
    coupe la liste en deux pour isoler et ignorer l'ID fautif."""
    if not ids:
        return []
    r = get_with_retry(url, params={"universeIds": ",".join(str(u) for u in ids)})
    if r.status_code == 200:
        return r.json()["data"]
    if r.status_code == 400:
        if len(ids) == 1:
            skipped.append(ids[0])
            return []
        mid = len(ids) // 2
        return fetch_batch(url, ids[:mid], skipped) + fetch_batch(url, ids[mid:], skipped)
    r.raise_for_status()
    return []


def discover(limit):
    """Récupère le top des jeux par joueurs (API interne de Roblox, non documentée)."""
    base = "https://apis.roblox.com/explore-api/v1"
    common = {"sessionId": str(uuid.uuid4()), "device": "computer", "country": "all"}
    ids, cursor = [], None
    while len(ids) < limit:
        params = {**common, "sortId": "top-playing-now"}
        if cursor:
            params["cursor"] = cursor
        r = get_with_retry(f"{base}/get-sort-content", params=params)
        r.raise_for_status()
        d = r.json()
        for g in d.get("games", []):
            u = g.get("universeId")
            if u and u not in ids:
                ids.append(u)
        cursor = d.get("nextPageCursor")
        if not cursor:
            break
    return ids[:limit]


def known_ids():
    """Secours : les jeux déjà enregistrés dans ta base."""
    r = requests.get(
        f"{SUPABASE_URL}/rest/v1/games?select=universe_id&limit=1000",
        headers=HEADERS, timeout=30,
    )
    r.raise_for_status()
    return [row["universe_id"] for row in r.json()]


try:
    universe_ids = discover(LIMIT)
    print("Découverte :", len(universe_ids), "jeux")
except Exception as e:
    print("Découverte échouée :", e)
    universe_ids = known_ids()
    print("Secours :", len(universe_ids), "jeux déjà connus")

if not universe_ids:
    raise SystemExit("Aucun jeu à collecter")

# --- Lecture chez Roblox, par paquets de 100 ---
games, votes, skipped = [], {}, []
for i in range(0, len(universe_ids), 100):
    chunk = universe_ids[i:i + 100]
    games += fetch_batch("https://games.roblox.com/v1/games", chunk, skipped)
    for v in fetch_batch("https://games.roblox.com/v1/games/votes", chunk, []):
        votes[v["id"]] = v

if skipped:
    print("IDs ignorés (refusés par Roblox) :", skipped)
print("Stats récupérées pour", len(games), "jeux")

# --- Préparation des lignes ---
game_rows, snap_rows = [], []
for g in games:
    uid = g["id"]
    creator = g.get("creator") or {}
    game_rows.append({
        "universe_id": uid,
        "root_place_id": g.get("rootPlaceId"),
        "name": g["name"],
        "creator_name": creator.get("name"),
        "creator_type": creator.get("type"),
        "genre": g.get("genre"),
                "created_at": g.get("created"),
        "updated_at": g.get("updated"),
        "description": g.get("description"),
        "max_players": g.get("maxPlayers"),
        "price": g.get("price"),
        "copying_allowed": g.get("copyingAllowed"),
    })
    v = votes.get(uid, {})
    snap_rows.append({
        "universe_id": uid,
        "playing": g.get("playing"),
        "visits": g.get("visits"),
        "favorites": g.get("favoritedCount"),
        "likes": v.get("upVotes"),
        "dislikes": v.get("downVotes"),
    })

if not game_rows:
    raise SystemExit("Aucune donnée récupérée")

# --- Écriture dans Supabase ---
r = requests.post(
    f"{SUPABASE_URL}/rest/v1/games?on_conflict=universe_id",
    headers={**HEADERS, "Prefer": "resolution=merge-duplicates"},
    json=game_rows, timeout=60,
)
print("games    :", r.status_code, r.text[:200])
r.raise_for_status()

r = requests.post(
    f"{SUPABASE_URL}/rest/v1/snapshots",
    headers=HEADERS, json=snap_rows, timeout=60,
)
print("snapshots:", r.status_code, r.text[:200])
r.raise_for_status()
print("OK :", len(snap_rows), "mesures enregistrées")
