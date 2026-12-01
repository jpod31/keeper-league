"""Latest news on a player for the scout's dossier (2026-12-01).

Uses the site's OpenAI key (the Responses API with web search) to find the
most recent reporting on a player's role, what coaches and recruiters have
said, and injuries, returned as checked JSON with the page for every quote.
Cached per player in scout_news; refreshed by scripts/scout_news.py, never
on a page view (a search takes about ten seconds).
"""

import json
import logging
import os
from datetime import datetime, timezone

import requests

from models.database import db, AflPlayer

log = logging.getLogger(__name__)
MODEL = "gpt-5.4-mini"

SCHEMA = {"type": "object", "additionalProperties": False,
          "required": ["summary", "role", "injury", "quotes", "sources"],
          "properties": {
              "summary": {"type": "string"},
              "role": {"type": "string"},
              "injury": {"type": ["string", "null"]},
              "quotes": {"type": "array", "items": {"type": "object", "additionalProperties": False,
                         "required": ["text", "who", "url", "date"],
                         "properties": {"text": {"type": "string"}, "who": {"type": "string"},
                                        "url": {"type": "string"}, "date": {"type": ["string", "null"]}}}},
              "sources": {"type": "array", "items": {"type": "object", "additionalProperties": False,
                          "required": ["title", "url"],
                          "properties": {"title": {"type": "string"}, "url": {"type": "string"}}}}}}


def _prompt(p):
    how = f", {p.draft_note}" if p.draft_note else ""
    return (
        f"Research the AFL player {p.name} ({p.afl_team}{how}, age {p.age}). "
        "Find the most recent reporting on: where his club plans to play him and his likely role next season, "
        "what coaches, recruiters, team-mates or he himself have said, injuries, and his chances of playing "
        "senior games soon. Use only what the sources say and nothing from memory. If there is little or "
        "nothing on him, say so plainly in the summary and return empty lists. "
        "summary: 3 to 4 plain sentences. role: one short phrase. "
        "quotes: up to 4 words actually spoken by a person (a coach, recruiter, team-mate or the player), "
        "never a journalist's own sentence, each with who said it and the page it is on. "
        "injury: one sentence, or null if none is reported. sources: every page used."
    )


def fetch(player):
    key = os.environ.get("OPENAI_API_KEY")
    if not key:
        return None
    r = requests.post("https://api.openai.com/v1/responses", timeout=150,
                      headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                      json={"model": MODEL, "tools": [{"type": "web_search"}], "input": _prompt(player),
                            "text": {"format": {"type": "json_schema", "name": "scout", "schema": SCHEMA,
                                                "strict": True}}})
    if r.status_code != 200:
        log.warning("scout news %s: %s %s", player.name, r.status_code, r.text[:200])
        return None
    d = r.json()
    txt = next((c.get("text") for o in d.get("output", []) if o.get("type") == "message"
                for c in o.get("content", []) if c.get("type") == "output_text"), None)
    try:
        data = json.loads(txt or "")
    except ValueError:
        return None
    # Keep only quotes whose page is among the sources or at least a real link.
    data["quotes"] = [q for q in data.get("quotes", []) if str(q.get("url", "")).startswith("http")][:4]
    data["sources"] = [s for s in data.get("sources", []) if str(s.get("url", "")).startswith("http")][:8]
    return data


def save(player_id, data):
    from models.database import ScoutNews
    row = ScoutNews.query.filter_by(player_id=player_id).first() or ScoutNews(player_id=player_id)
    row.data = json.dumps(data)
    row.model = MODEL
    row.generated_at = datetime.now(timezone.utc)
    db.session.add(row)
    db.session.commit()


def cached(player_id):
    from models.database import ScoutNews
    row = ScoutNews.query.filter_by(player_id=player_id).first()
    if not row:
        return None
    try:
        data = json.loads(row.data)
    except ValueError:
        return None
    data["as_of"] = row.generated_at.isoformat() if row.generated_at else None
    return _clean(data)


def _clean(data):
    """The site's copy has no em or en dashes; the model's text does."""
    def fix(t):
        return t.replace(" — ", ", ").replace("—", ", ").replace(" – ", ", ").replace("–", "-") if isinstance(t, str) else t
    for k in ("summary", "role", "injury"):
        data[k] = fix(data.get(k))
    for q in data.get("quotes", []):
        q["text"] = fix(q.get("text"))
    return data
