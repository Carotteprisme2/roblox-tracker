import os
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

# --- Jeux à suivre (universeId) ---
UNIVERSE_IDS = [1686885941, 383310974]
ids = ",".join(str(u) for u in UNIVERSE_IDS)

# --- Lecture chez Roblox ---
games = requests.get(f"https://games.roblox.com/v1/games?universeIds={ids}", timeout=30)
games.raise_for_status()
games = games.json()["data"]

votes = requests.get(f"https://games.roblox.com/v1/games/votes?universeIds={ids}", timeout=30)
votes.raise_for_status()
votes = {v["id"]: v for v in votes.json()["data"]}

# --- Préparation des lignes ---
game_rows = []
snap_rows = []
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

# --- Écriture dans Supabase ---
r = requests.post(
    f"{SUPABASE_URL}/rest/v1/games?on_conflict=universe_id",
    headers={**HEADERS, "Prefer": "resolution=merge-duplicates"},
    json=game_rows, timeout=30,
)
print("games    :", r.status_code, r.text[:200])
r.raise_for_status()

r = requests.post(
    f"{SUPABASE_URL}/rest/v1/snapshots",
    headers=HEADERS, json=snap_rows, timeout=30,
)
print("snapshots:", r.status_code, r.text[:200])
r.raise_for_status()
