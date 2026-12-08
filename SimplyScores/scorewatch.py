# -*- coding: utf-8 -*-
"""Watches every league's scoreboard: goal alerts and the match list for match highlights."""
import time

from . import api_scores
from .core import log
from .i18n import _

LIVE_EVERY = 60            # seconds between checks while a match is live or about to start
IDLE_EVERY = 600           # otherwise
SHORT_NAMES = {"uefa.champions": "UCL", "uefa.europa": "UEL", "uefa.europa.conf": "UECL",
               "eng.1": "EPL", "esp.1": "LIGA", "ita.1": "SA", "ger.1": "BUN", "fra.1": "L1",
               "ksa.1": "SPL", "fifa.world": "WC"}


def short_name(league):
    code = league.get("code", "")
    if code in SHORT_NAMES:
        return SHORT_NAMES[code]
    words = [w for w in (league.get("name") or code).split() if w[:1].isalnum()]
    return "".join(w[0] for w in words[:4]).upper() or code[:4].upper()


class ScoreWatch(object):
    def __init__(self):
        self.data = {}           # code -> {"league": {...}, "matches": [...], "at": time}
        self.scores = {}         # match id -> (home goals, away goals)
        self.loaded = False

    def fetch(self, leagues, fetch=None):
        """Read every league (blocking, worker thread). Returns the goals scored since the last
        read: [{"league": ..., "match": ..., "side": "home"/"away", "scorer": ...}]."""
        fetch = fetch or api_scores.scoreboard
        goals = []
        for league in leagues:
            try:
                matches = fetch(league["code"])[1]
            except Exception as e:
                log("scores of %s: %s" % (league.get("code"), e))
                continue
            for m in matches:
                m["league"] = league["name"]
                m["league_code"] = league["code"]
                m["league_short"] = short_name(league)
                goals.extend(self._goals(league, m))
            self.data[league["code"]] = {"league": league, "matches": matches, "at": time.time()}
        self.loaded = True
        return goals

    def _goals(self, league, m):
        try:
            now = (int(m["hs"] or 0), int(m["as"] or 0))
        except ValueError:
            return []
        before = self.scores.get(m["id"])
        self.scores[m["id"]] = now
        if before is None or m["state"] == "pre" or not self.loaded:
            return []            # first look at this match: nothing to announce
        out = []
        for side, i in (("home", 0), ("away", 1)):
            if now[i] > before[i]:
                scorers = [g for g in m.get("goals") or [] if g["side"] == side]
                last = scorers[-1] if scorers else {}
                out.append({"league": league["name"], "match": m, "side": side,
                            "scorer": last.get("name", ""), "minute": last.get("minute", "")})
        return out

    def find(self, match_id):
        for entry in self.data.values():
            for m in entry["matches"]:
                if m["id"] == match_id:
                    return m
        return None

    def live(self, now=None):
        now = now or time.time()
        for entry in self.data.values():
            for m in entry["matches"]:
                if m["state"] == "in" or (m["state"] == "pre" and 0 <= (m["kickoff"] or 0) - now < 900):
                    return True
        return False

    def next_check(self):
        return LIVE_EVERY if self.live() else IDLE_EVERY

    def upcoming(self, codes, now=None, days=7):
        """Matches not started yet, soonest first."""
        now = now or time.time()
        out, seen = [], set()
        for code in codes:
            for m in (self.data.get(code) or {}).get("matches") or []:
                if m["id"] not in seen and m["state"] == "pre" and now - 600 < (m["kickoff"] or 0) < now + days * 86400:
                    seen.add(m["id"])
                    out.append(m)
        out.sort(key=lambda m: m["kickoff"])
        return out

    def recent(self, codes, now=None, days=4):
        """Live and finished matches of the last few days, live first, then newest kick-off."""
        now = now or time.time()
        out, seen = [], set()
        for code in codes:
            for m in (self.data.get(code) or {}).get("matches") or []:
                if m["id"] in seen:
                    continue
                seen.add(m["id"])
                if m["state"] == "in" or (m["state"] == "post" and now - (m["kickoff"] or now) < days * 86400):
                    out.append(m)
        out.sort(key=lambda m: (m["state"] != "in", -(m["kickoff"] or 0)))
        return out


def goal_text(goal):
    m = goal["match"]
    team = m["home"] if goal["side"] == "home" else m["away"]
    line = _("GOAL!  %s %s - %s %s") % (m["home"], m["hs"], m["as"], m["away"])
    who = " ".join(x for x in (goal.get("scorer"), goal.get("minute")) if x)
    return "%s\n%s%s  ·  %s" % (line, team, (": " + who) if who else "", m.get("league_short") or goal["league"])
