import json
import uuid

def save_jsonl(docs, path):
    with open(path, "w", encoding="utf-8") as f:
        for d in docs:
            f.write(json.dumps(d, ensure_ascii=False) + "\n")

def prepare_games_json(json_path, lang="en"):
    with open(json_path, "r", encoding="utf-8") as f:
        raw = json.load(f)

    docs = []

    for item in raw.get("data", []):
        title = item["assets"]["titles"].get(lang, "")
        description = item["assets"]["descriptions"].get(lang, "")
        skills = ", ".join(item.get("skills", []))

        platforms = []
        if item.get("android") == 1:
            platforms.append("Android")
        if item.get("iphone") == 1:
            platforms.append("iPhone")
        if item.get("ipad") == 1:
            platforms.append("iPad")

        text = (
            f"Game: {title}\n"
            f"Description: {description}\n"
            f"Skills: {skills}\n"
            f"Platforms: {', '.join(platforms)}"
        )

        docs.append({
            "id": str(uuid.uuid4()),
            "text": text,
            "metadata": {
                "game_key": item.get("key"),
                "lang": lang,
                "skills": item.get("skills", []),
                "android": item.get("android"),
                "iphone": item.get("iphone"),
                "ipad": item.get("ipad")
            }
        })

    return docs
