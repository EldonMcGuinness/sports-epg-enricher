import hashlib
import io
import json
import logging
import os
import re
import threading
import time
from pathlib import Path

import requests
from flask import Flask, jsonify, send_from_directory
from lxml import etree as ET
from PIL import Image, ImageDraw, ImageFont

app = Flask(__name__)
logging.basicConfig(level=logging.INFO)
DATA = Path(os.getenv("DATA_DIR", "/data"))
SOURCE_URL = os.getenv("XMLTV_URL", "")
BASE_URL = os.getenv("BASE_URL", "http://localhost:8085").rstrip("/")
INTERVAL = max(60, int(os.getenv("REFRESH_INTERVAL", "900")))
for directory in ("artwork", "logos", "teams"):
    (DATA / directory).mkdir(parents=True, exist_ok=True)

LEAGUES = {"nba": "basketball/nba", "wnba": "basketball/wnba",
           "nfl": "football/nfl", "mlb": "baseball/mlb",
           "nhl": "hockey/nhl", "mls": "soccer/usa.1",
           "college basketball": "basketball/mens-college-basketball",
           "college football": "football/college-football",
           "premier league": "soccer/eng.1", "la liga": "soccer/esp.1"}
ALIASES = {"la clippers": "los angeles clippers", "la lakers": "los angeles lakers"}
state = {"ready": False, "error": None}
lock = threading.Lock()


def atomic_write(path, data):
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_bytes(data)
    temporary.replace(path)


def fetch(url, limit=100_000_000):
    with requests.get(url, stream=True, timeout=(5, 30)) as response:
        response.raise_for_status()
        data = bytearray()
        for chunk in response.iter_content(65536):
            data.extend(chunk)
            if len(data) > limit:
                raise ValueError("Response exceeds size limit")
        return bytes(data)


def normalize(name):
    name = re.sub(r"[^a-z0-9 ]+", " ", (name or "").lower())
    name = " ".join(name.split())
    return ALIASES.get(name, name)


def league_from(text):
    text = normalize(text)
    for label in sorted(LEAGUES, key=len, reverse=True):
        if re.search(r"\b" + re.escape(label) + r"\b", text):
            return LEAGUES[label]
    return None


def parse_matchup(title, subtitle):
    for text in (subtitle, title):
        text = re.sub(r"\s*ᴸᶦᵛᵉ\s*$", "", text or "", flags=re.I).strip()
        parts = re.split(r"\s+(?:@|at|vs\.?|v\.|versus)\s+", text, maxsplit=1, flags=re.I)
        if len(parts) == 2 and all(parts):
            return tuple(map(str.strip, parts))
    return None


def register(teams, league, name, url, color=""):
    if league and name and url:
        teams.setdefault((league, normalize(name)), (name, url, color))


def load_espn(teams, league):
    cache = DATA / "teams" / (league.replace("/", "_") + ".json")
    try:
        if not cache.exists() or time.time() - cache.stat().st_mtime > 86400:
            url = "https://site.api.espn.com/apis/site/v2/sports/" + league + "/teams?limit=1000"
            raw = fetch(url, 10_000_000)
            json.loads(raw)
            atomic_write(cache, raw)
    except Exception as exc:
        logging.warning("ESPN lookup failed for %s: %s", league, exc)
    if not cache.exists():
        return
    try:
        response = json.loads(cache.read_bytes())
        for sport in response.get("sports", []):
            for group in sport.get("leagues", []):
                for wrapper in group.get("teams", []):
                    team = wrapper.get("team", {})
                    logos = team.get("logos", [])
                    if not logos:
                        continue
                    record = (team.get("displayName"), logos[0].get("href"), team.get("color", ""))
                    for label in ("displayName", "shortDisplayName", "abbreviation"):
                        register(teams, league, team.get(label), record[1], record[2])
                        if team.get(label):
                            teams[(league, normalize(team[label]))] = record
    except Exception:
        logging.exception("Invalid ESPN cache")


def logo_image(url):
    filename = hashlib.sha256(url.encode()).hexdigest() + ".png"
    path = DATA / "logos" / filename
    if not path.exists():
        with Image.open(io.BytesIO(fetch(url, 5_000_000))) as source:
            logo = source.convert("RGBA")
            logo.thumbnail((350, 350))
            output = io.BytesIO()
            logo.save(output, "PNG")
            atomic_write(path, output.getvalue())
    with Image.open(path) as cached:
        return cached.convert("RGBA")


def render(league, away, home):
    key = hashlib.sha256(json.dumps(["v1", league, away[0], home[0]]).encode()).hexdigest()
    filename = key + ".jpg"
    path = DATA / "artwork" / filename
    if path.exists():
        return filename
    canvas = Image.new("RGB", (600, 900), "#182331")
    draw = ImageDraw.Draw(canvas)
    font_path = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
    def label(text, y, size):
        font = ImageFont.truetype(font_path, size)
        while draw.textlength(text, font=font) > 570 and size > 12:
            size -= 1
            font = ImageFont.truetype(font_path, size)
        draw.text((300, y), text, fill="white", font=font, anchor="mm")
    for i, team in enumerate((away, home)):
        color = (team[2] or "").lstrip("#")
        if not re.fullmatch("[a-fA-F0-9]{6}", color):
            color = "334155"
        draw.rectangle((0, i*450, 600, (i+1)*450), fill="#" + color)
        logo = logo_image(team[1])
        logo.thumbnail((290, 290))
        center = 215 if i == 0 else 675
        canvas.paste(logo, ((600-logo.width)//2, center-logo.height//2), logo)
    label(league.split("/")[-1].upper().replace("-", " "), 33, 27)
    label(away[0], 405, 30)
    label("V.", 453, 32)
    label(home[0], 835, 30)
    output = io.BytesIO()
    canvas.save(output, "JPEG", quality=90)
    atomic_write(path, output.getvalue())
    return filename


def transform(xml, painter=render, lookup=load_espn):
    parser = ET.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)
    root = ET.fromstring(xml, parser)
    teams, channel_leagues, queried = {}, {}, set()
    for channel in root.findall("channel"):
        name = channel.findtext("display-name")
        icon = channel.find("icon")
        url = icon.get("src", "") if icon is not None else ""
        match = re.search(r"\.([a-z]+)\.png(?:[?#]|$)", url, flags=re.I)
        league = LEAGUES.get(match.group(1).lower()) if match else None
        channel_leagues[channel.get("id")] = league
        register(teams, league, name, url)
    stats = {"programmes": 0, "enriched": 0, "unmatched": 0}
    for programme in root.findall("programme"):
        stats["programmes"] += 1
        title = programme.find("title")
        if title is None:
            continue
        original = title.text or ""
        if original.lower().startswith(("no game today", "signing off", "next game:")):
            continue
        description = programme.findtext("desc") or ""
        subtitle = programme.findtext("sub-title") or ""
        categories = " ".join(node.text or "" for node in programme.findall("category"))
        league = (league_from(original + " " + categories) or league_from(description)
                  or channel_leagues.get(programme.get("channel")))
        matchup = parse_matchup(original, subtitle)
        if not matchup or not league:
            continue
        away, home = (teams.get((league, normalize(name))) for name in matchup)
        if (not away or not home) and league not in queried:
            queried.add(league)
            lookup(teams, league)
            away, home = (teams.get((league, normalize(name))) for name in matchup)
        if not away or not home or normalize(away[0]) == normalize(home[0]):
            stats["unmatched"] += 1
            continue
        try:
            filename = painter(league, away, home)
        except Exception:
            logging.exception("Artwork failed for %s", original)
            stats["unmatched"] += 1
            continue
        title.text = away[0] + " v. " + home[0]
        for icon in programme.findall("icon"):
            programme.remove(icon)
        programme.append(ET.Element("icon", src=BASE_URL + "/artwork/" + filename,
                                    width="600", height="900"))
        stats["enriched"] += 1
    return ET.tostring(root.getroottree(), encoding="UTF-8", xml_declaration=True), stats


def refresh():
    with lock:
        try:
            if not SOURCE_URL:
                raise ValueError("XMLTV_URL must be set")
            xml = fetch(SOURCE_URL)
            if xml[:2] == b"\x1f\x8b":
                import gzip
                xml = gzip.decompress(xml)
            result, stats = transform(xml)
            atomic_write(DATA / "xmltv.xml", result)
            state.update(stats, ready=True, error=None, last_success=time.time())
        except Exception as exc:
            logging.exception("Refresh failed")
            state["error"] = str(exc)


@app.get("/xmltv.xml")
def epg():
    if not (DATA / "xmltv.xml").exists():
        return jsonify({"error": "No successful XMLTV refresh yet"}), 503
    return send_from_directory(DATA, "xmltv.xml", mimetype="application/xml")


@app.get("/artwork/<name>")
def artwork_route(name):
    return send_from_directory(DATA / "artwork", name, mimetype="image/jpeg")


@app.get("/health")
def health():
    return jsonify(state), (200 if (DATA / "xmltv.xml").exists() else 503)


@app.get("/api/status")
def status_route():
    return jsonify(state)


def polling():
    while True:
        refresh()
        time.sleep(INTERVAL)


if __name__ == "__main__":
    if os.getenv("DISABLE_POLLING") != "1":
        threading.Thread(target=polling, daemon=True).start()
    app.run(host="0.0.0.0", port=8080, threaded=True)
