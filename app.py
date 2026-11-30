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
from PIL import Image, ImageDraw, ImageFont, ImageFilter, ImageColor
from functools import lru_cache
import random

app = Flask(__name__)
logging.basicConfig(level=logging.INFO)
DATA = Path(os.getenv("DATA_DIR", "/data"))
SOURCE_URL = os.getenv("XMLTV_URL", "")
BASE_URL = os.getenv("BASE_URL", "http://localhost:8085").rstrip("/")
for directory in ("artwork", "logos", "teams"):
    (DATA / directory).mkdir(parents=True, exist_ok=True)

LEAGUES = {"nba": "basketball/nba", "wnba": "basketball/wnba",
           "nfl": "football/nfl", "mlb": "baseball/mlb",
           "nhl": "hockey/nhl", "mls": "soccer/usa.1",
           "college basketball": "basketball/mens-college-basketball",
           "college football": "football/college-football",
           "premier league": "soccer/eng.1", "la liga": "soccer/esp.1"}
ALIASES = {"la clippers": "los angeles clippers", "la lakers": "los angeles lakers"}
def refresh_interval_seconds():
    minutes = int(os.getenv("REFRESH_INTERVAL", "360"))
    if minutes < 1:
        raise ValueError("REFRESH_INTERVAL must be a positive integer in minutes")
    return minutes * 60


REFRESH_INTERVAL = refresh_interval_seconds()
state = {"ready": (DATA / "xmltv.xml").exists(), "error": None,
         "refreshing": False, "refresh_interval_minutes": REFRESH_INTERVAL // 60}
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


@lru_cache(maxsize=1)
def stadium():
    rng = random.Random(42)
    canvas = Image.new("RGB", (600, 900))
    pixels = canvas.load()
    for y in range(900):
        for x in range(600):
            glow = max(0, 1 - ((x-300)/420)**2 - ((y-100)/500)**2)
            n = rng.randrange(0, 9)
            pixels[x,y] = (int(5+10*glow+n), int(12+22*glow+n), int(22+37*glow+n))
    lights = Image.new("RGBA", canvas.size)
    d = ImageDraw.Draw(lights)
    for x in (45, 95, 145, 455, 505, 555):
        y = 40 + int(35*(1-abs(x-300)/300))
        d.polygon([(x-6,y),(x+6,y),(x+100,360),(x-100,360)], fill=(100,180,255,18))
        d.ellipse((x-13,y-13,x+13,y+13), fill=(160,210,255,240))
    canvas = Image.alpha_composite(canvas.convert("RGBA"), lights.filter(ImageFilter.GaussianBlur(16)))
    d = ImageDraw.Draw(canvas)
    for x in (45,95,145,455,505,555):
        y = 40 + int(35*(1-abs(x-300)/300))
        d.rounded_rectangle((x-8,y-5,x+8,y+5), radius=2, fill="white")
    return canvas


LEAGUE_COLORS = dict(zip(LEAGUES.values(), ("1765c1","f05a24","c8102e","1765c1","a5acaf","c8102e","007ac9","007ac9","7724ad","ff3838")))


def cover_background(colors):
    canvas = stadium().copy()
    overlay = Image.new("RGBA", canvas.size)
    d = ImageDraw.Draw(overlay)
    for i, color in enumerate(colors):
        rgb = ImageColor.getrgb("#"+color)
        x = 80 + i*290
        d.ellipse((x-200,620,x+200,1050), fill=rgb+(115,))
    canvas = Image.alpha_composite(canvas, overlay.filter(ImageFilter.GaussianBlur(75)))
    d = ImageDraw.Draw(canvas)
    for i, color in enumerate(colors):
        x = 25 + i*290
        d.polygon([(x,900),(x+38,900),(x+310,650),(x+272,650)], fill="#"+color)
    return canvas


def cover_label(canvas, text, x, y, width, size):
    draw = ImageDraw.Draw(canvas)
    path = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
    words = text.upper().split()
    lines = [" ".join(words)]
    if len(words) > 1 and width < 350:
        split = min(range(1,len(words)), key=lambda i: abs(len(" ".join(words[:i]))-len(" ".join(words[i:]))))
        lines = [" ".join(words[:split]), " ".join(words[split:])]
    font = ImageFont.truetype(path,size)
    while max(draw.textlength(line,font=font) for line in lines) > width and size > 12:
        size -= 1
        font = ImageFont.truetype(path,size)
    for i,line in enumerate(lines):
        draw.text((x,y+i*(size+5)),line,font=font,fill="white",anchor="mt",stroke_width=1,stroke_fill="#07101b")


def place_logo(canvas, logo, x, y, size):
    logo.thumbnail((size,size))
    canvas.paste(logo,(x-logo.width//2,y-logo.height//2),logo)


def league_logo(league):
    cache = DATA / "teams" / ("league-"+league.replace("/","-")+".json")
    if not cache.exists():
        raw = fetch("https://site.api.espn.com/apis/site/v2/sports/"+league+"/scoreboard",10_000_000)
        data = json.loads(raw)
        url = data["leagues"][0]["logos"][0]["href"]
        atomic_write(cache,json.dumps(url).encode())
    return logo_image(json.loads(cache.read_bytes()))


def league_label(league):
    return next((k.upper() for k,v in LEAGUES.items() if v == league),league.upper())


def save_cover(canvas,path):
    output = io.BytesIO()
    canvas.convert("RGB").save(output,"JPEG",quality=92)
    atomic_write(path,output.getvalue())


def render_generic(league):
    filename = "league-"+league.replace("/","-")+"-v2.jpg"
    path = DATA / "artwork" / filename
    if not path.exists():
        canvas = cover_background([LEAGUE_COLORS.get(league,"1765c1")])
        place_logo(canvas,league_logo(league),300,390,350)
        cover_label(canvas,league_label(league),300,620,550,52)
        save_cover(canvas,path)
    return filename


def render(league, away, home):
    key = hashlib.sha256(json.dumps(["v2",league,away[0],home[0]]).encode()).hexdigest()
    filename = key+".jpg"
    path = DATA / "artwork" / filename
    if path.exists():
        return filename
    logos = [logo_image(team[1]) for team in (away,home)]
    colors = []
    for team,logo in zip((away,home),logos):
        color = (team[2] or "").lstrip("#")
        if not re.fullmatch("[a-fA-F0-9]{6}",color):
            candidates = logo.getdata()
            rgb = max(candidates,key=lambda p: (max(p[:3])-min(p[:3])) if p[3]>200 else -1)
            color = "%02x%02x%02x" % rgb[:3]
        colors.append(color)
    canvas = cover_background(colors)
    try:
        place_logo(canvas,league_logo(league),300,195,155)
    except Exception:
        logging.warning("League logo unavailable for %s",league)
    cover_label(canvas,league_label(league),300,285,550,30)
    for x,team,logo in zip((150,450),(away,home),logos):
        place_logo(canvas,logo,x,445,235)
        cover_label(canvas,team[0],x,595,275,37)
    cover_label(canvas,"VS",300,530,100,44)
    save_cover(canvas,path)
    return filename


def set_programme_icon(programme, filename):
    for icon in programme.findall("icon"):
        programme.remove(icon)
    programme.append(ET.Element("icon",src=BASE_URL+"/artwork/"+filename,width="600",height="900"))


def transform(xml, painter=render, lookup=load_espn, generic_painter=render_generic):
    parser = ET.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)
    root = ET.fromstring(xml, parser)
    teams, channel_leagues, queried = {}, {}, set()
    channel_names = {}
    for channel in root.findall("channel"):
        name = channel.findtext("display-name")
        icon = channel.find("icon")
        url = icon.get("src", "") if icon is not None else ""
        match = re.search(r"\.([a-z]+)\.png(?:[?#]|$)", url, flags=re.I)
        league = LEAGUES.get(match.group(1).lower()) if match else None
        channel_names[channel.get("id")] = name
        channel_leagues[channel.get("id")] = league
        register(teams, league, name, url)
    stats = {"programmes": 0, "enriched": 0, "unmatched": 0}
    for programme in root.findall("programme"):
        stats["programmes"] += 1
        title = programme.find("title")
        if title is None:
            continue
        original = title.text or ""
        description = programme.findtext("desc") or ""
        subtitle = programme.findtext("sub-title") or ""
        categories = " ".join(node.text or "" for node in programme.findall("category"))
        league = (league_from(original + " " + categories) or league_from(description)
                  or channel_leagues.get(programme.get("channel")))
        if original.lower().strip().startswith(("no game today", "signing off", "next game:")):
            if not league:
                channel_id = programme.get("channel")
                name = normalize(channel_names.get(channel_id))
                if name:
                    # Resolve cached Dispatcharr logo URLs by exact team name.
                    for candidate in LEAGUES.values():
                        if candidate not in queried:
                            queried.add(candidate)
                            lookup(teams, candidate)
                    matches = {candidate for candidate in LEAGUES.values()
                               if (candidate, name) in teams}
                    if len(matches) == 1:
                        league = matches.pop()
                        channel_leagues[channel_id] = league
            if league:
                try:
                    set_programme_icon(programme,generic_painter(league))
                except Exception:
                    logging.exception("Generic artwork failed for %s",league)
            continue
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
        state.update(refreshing=True, last_attempt=time.time())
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
        finally:
            state["refreshing"] = False


def refresh_loop():
    while True:
        started = time.monotonic()
        refresh()
        time.sleep(max(0, REFRESH_INTERVAL - (time.monotonic() - started)))


@app.get("/xmltv.xml")
def epg():
    if not (DATA / "xmltv.xml").exists():
        return jsonify({"error": "No successful XMLTV refresh yet"}), 503
    response = send_from_directory(DATA, "xmltv.xml", mimetype="application/xml", conditional=False, etag=False)
    response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/artwork/<name>")
def artwork_route(name):
    return send_from_directory(DATA / "artwork", name, mimetype="image/jpeg")


@app.get("/health")
def health():
    return jsonify(state), (200 if (DATA / "xmltv.xml").exists() else 503)


@app.get("/api/status")
def status_route():
    return jsonify(state)


if __name__ == "__main__":
    threading.Thread(target=refresh_loop, name="xmltv-refresh", daemon=True).start()
    app.run(host="0.0.0.0", port=8080, threaded=True, use_reloader=False)
