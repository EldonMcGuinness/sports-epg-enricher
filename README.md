# Sports EPG Enricher

A self-hosted XMLTV proxy for sports matchup poster artwork and normalized programme titles. **The source EPG URL is configured using `XMLTV_URL`**, not hardcoded.

Only recognized sporting `<programme>` entries are modified: `<title>` becomes `Away Team v. Home Team` and programme `<icon>` points to a cached generated 600×900 JPEG. Channel entries, descriptions, subtitles, scheduling and other metadata remain unchanged.

## Docker / Portainer

Set the environment variables in your stack or `.env`:

```dotenv
XMLTV_URL=https://your-dispatcharr.example/output/epg?cachedlogos=false
BASE_URL=http://your-docker-host:8085
REFRESH_INTERVAL=360
```

```bash
docker compose up -d --build
```

Use `http://your-docker-host:8085/xmltv.xml` as the EPG URL in Plex. `BASE_URL` **must be reachable from the Plex server**, not just inside Docker.

HTTP endpoints: `/xmltv.xml` (enriched feed), `/artwork/<filename>` (cached posters), `/health`, and `/api/status`.

A single background worker refreshes immediately at container startup and then at the configured interval. REFRESH_INTERVAL is a positive integer in minutes (default 360, six hours; 120 means two hours). HTTP requests never trigger regeneration: /xmltv.xml serves the last completed feed, including during refreshes or upstream failures. Until the first successful build it returns HTTP 503. The status endpoint reports refresh activity and interval.

A named volume mounted at `/data` retains original team logos, provider team data, rendered posters, and the last successfully transformed feed. A failed upstream request leaves the last successful feed available.

## Supported matching

- Team-specific Dispatcharr channels with team logo filenames such as `OrlandoMagic.nba.png`
- Programme title format `Orlando Magic @ Detroit Pistons`
- Zap2xml-style title plus matchup subtitle (`NBA Basketball` + `Orlando Magic at Detroit Pistons`)
- ESPN team discovery when missing teams require lookup; the ESPN endpoints are unofficial, and league availability varies

Initial league mappings: NBA, WNBA, NFL, MLB, NHL, MLS, NCAA basketball, NCAA football, Premier League, La Liga. Expandable in `LEAGUES`.

No Game Today, Signing Off and Next Game placeholders retain their titles and receive generic league artwork when the league is recognized.

## Development

```bash
pip install -r requirements.txt pytest
DATA_DIR=./data python -m pytest -q
```

## Caveats

Plex rendering of programme-level XMLTV `<icon>` metadata is **not verified**. Verify with a real Plex lineup before replacing the production feed. Live ESPN API access, full Docker runtime and all league mappings also require integration testing.

This initial version makes no outbound management endpoints and does not implement image-cache eviction.
