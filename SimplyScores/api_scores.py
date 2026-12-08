# -*- coding: utf-8 -*-
"""Live scores from ESPN's public scoreboard JSON (no key needed).

GET https://site.api.espn.com/apis/site/v2/sports/soccer/<league>/scoreboard
League codes: eng.1, esp.1, ita.1, ger.1, fra.1, uefa.champions, ...
"""
import calendar
import re
import time

from .core import clean_text, http_get_json
from .i18n import _

URL = "https://site.api.espn.com/apis/site/v2/sports/soccer/%s/scoreboard"
HEADERS = {"Referer": "https://www.espn.com/", "Origin": "https://www.espn.com"}


def _epoch(text):
    if not text:
        return 0
    text = text.strip().replace("Z", "")
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M"):
        try:
            return calendar.timegm(time.strptime(text, fmt))
        except ValueError:
            pass
    return 0


def _team_name(competitor):
    team = competitor.get("team") or {}
    return clean_text(team.get("shortDisplayName") or team.get("displayName")
                      or team.get("abbreviation") or "?")


def _team_names(competitor):
    """Every name ESPN gives a team (for finding its clips): full, short, abbreviation..."""
    team = competitor.get("team") or {}
    names = []
    for key in ("displayName", "shortDisplayName", "name", "location", "abbreviation"):
        value = clean_text(team.get(key) or "")
        if value and value not in names:
            names.append(value)
    return names


def parse_scoreboard(data):
    league = ""
    leagues = data.get("leagues") or []
    if leagues:
        league = clean_text(leagues[0].get("name") or "")
    matches = []
    for ev in data.get("events") or []:
        comp = (ev.get("competitions") or [{}])[0]
        teams = comp.get("competitors") or []
        if len(teams) < 2:
            continue
        home = next((t for t in teams if t.get("homeAway") == "home"), teams[0])
        away = next((t for t in teams if t is not home), teams[1])
        status = comp.get("status") or ev.get("status") or {}
        stype = status.get("type") or {}
        home_id = (home.get("team") or {}).get("id")
        goals = []
        for d in comp.get("details") or []:
            if not d.get("scoringPlay"):
                continue
            athletes = d.get("athletesInvolved") or [{}]
            name = athletes[0].get("shortName") or athletes[0].get("displayName") or ""
            goals.append({
                "name": clean_text(name),
                "minute": (d.get("clock") or {}).get("displayValue", ""),
                "side": "home" if (d.get("team") or {}).get("id") == home_id else "away",
                "og": bool(d.get("ownGoal")),
                "pen": bool(d.get("penaltyKick")),
            })
        matches.append({
            "id": str(ev.get("id") or ""),
            "home": _team_name(home),
            "away": _team_name(away),
            "hs": str(home.get("score") if home.get("score") is not None else ""),
            "as": str(away.get("score") if away.get("score") is not None else ""),
            "state": stype.get("state") or "pre",
            "detail": stype.get("shortDetail") or "",
            "clock": status.get("displayClock") or "",
            "kickoff": _epoch(ev.get("date") or comp.get("date")),
            "home_names": _team_names(home),
            "away_names": _team_names(away),
            "goals": goals,
        })
    order = {"in": 0, "post": 1, "pre": 2}
    matches.sort(key=lambda m: (order.get(m["state"], 3),
                                -m["kickoff"] if m["state"] == "post" else m["kickoff"]))
    return league, matches


def scoreboard(code):
    """(league name, matches) for an ESPN league code. Blocking."""
    return parse_scoreboard(http_get_json(URL % code, headers=HEADERS, timeout=12))


STANDINGS_URL = "https://site.api.espn.com/apis/v2/sports/soccer/%s/standings"


def _stat(entry, *names):
    for stat in entry.get("stats") or []:
        if stat.get("name") in names or stat.get("type") in names:
            value = stat.get("value")
            if value is None:
                value = stat.get("displayValue")
            try:
                return int(float(value))
            except (TypeError, ValueError):
                pass
    return 0


def parse_standings(data):
    """[{"name": group or league, "rows": [{"rank", "team", "played", "gd", "points"}]}]"""
    groups = []

    def walk(node, name):
        entries = (node.get("standings") or {}).get("entries") or []
        if entries:
            rows = []
            for e in entries:
                team = e.get("team") or {}
                rows.append({"rank": _stat(e, "rank"), "played": _stat(e, "gamesPlayed"),
                             "gd": _stat(e, "pointDifferential", "goalDifference"),
                             "points": _stat(e, "points"),
                             "team": clean_text(team.get("shortDisplayName") or team.get("displayName")
                                                or team.get("abbreviation") or "?")})
            rows.sort(key=lambda r: (r["rank"] or 999, -r["points"]))
            for i, r in enumerate(rows):
                r["rank"] = r["rank"] or i + 1
            groups.append({"name": clean_text(node.get("name") or name or ""), "rows": rows})
        for child in node.get("children") or []:
            walk(child, child.get("name") or name)

    walk(data or {}, (data or {}).get("name") or "")
    return groups


def standings(code):
    """League table(s) for an ESPN league code. Blocking."""
    return parse_standings(http_get_json(STANDINGS_URL % code, headers=HEADERS, timeout=12))


def fixtures(code, days=7, now=None):
    """Matches not played yet in the next few days, soonest first. Blocking."""
    now = now or time.time()
    span = "%s-%s" % (time.strftime("%Y%m%d", time.gmtime(now)), time.strftime("%Y%m%d", time.gmtime(now + days * 86400)))
    data = http_get_json(URL % code + "?dates=" + span, headers=HEADERS, timeout=12)
    matches = [m for m in parse_scoreboard(data)[1] if m["state"] == "pre" and (m["kickoff"] or 0) >= now - 3600]
    matches.sort(key=lambda m: m["kickoff"] or 0)
    return matches


def status_text(match, now=None):
    state = match["state"]
    if state == "in":
        return _(match["detail"] or match["clock"] or "LIVE")
    if state == "post":
        return _(match["detail"] or "FT")
    if not match["kickoff"]:
        return match["detail"]
    lt = time.localtime(match["kickoff"])
    today = time.localtime(now or time.time())
    if (lt.tm_year, lt.tm_yday) == (today.tm_year, today.tm_yday):
        return time.strftime("%H:%M", lt)
    return time.strftime("%a %H:%M", lt)


def _compact(tokens, max_chars):
    out = ""
    for i, tok in enumerate(tokens):
        cand = tok if not out else out + ", " + tok
        if max_chars and out and len(cand) > max_chars:
            return "%s +%d" % (out, len(tokens) - i)
        out = cand
    return out


def scorers_text(match, home_chars=0, away_chars=0):
    """("Salah 23' 67'", "Haaland 81'") for the home and away columns.

    With a character budget, extra scorers collapse into "+N".
    """
    out = {}
    for side, budget in (("home", home_chars), ("away", away_chars)):
        names, minutes = [], {}
        for g in match["goals"]:
            if g["side"] != side:
                continue
            name = re.sub(r"^[A-Z]\.\s*", "", g["name"]) or "?"
            label = g["minute"] + (" og" if g["og"] else "") + (" p" if g["pen"] else "")
            if name not in minutes:
                names.append(name)
                minutes[name] = []
            minutes[name].append(label)
        out[side] = _compact(["%s %s" % (n, " ".join(minutes[n])) for n in names], budget)
    return out["home"], out["away"]
