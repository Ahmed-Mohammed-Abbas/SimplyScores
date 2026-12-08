# -*- coding: utf-8 -*-
"""What the feed shows: clip filters, repeated clips and watched clips."""
import json
import os
import re
import threading
import time

from . import core
from .core import log
from .matchclips import ALIASES, normalize

# --------------------------------------------------------------------------- filters
FOOTBALL_WORDS = {
    # English and others
    "football", "soccer", "futbol", "futebol", "fussball", "calcio", "goal", "goals", "gol", "golazo",
    "match", "matches", "highlights", "highlight", "summary", "league", "cup", "derby",
    "striker", "keeper", "goalkeeper", "penalty", "penalties", "var", "offside", "assist", "hattrick",
    "skills", "dribble", "freekick", "kick", "transfer", "coach", "manager", "fifa", "uefa", "ucl",
    "uel", "laliga", "premierleague", "seriea", "bundesliga", "ligue1", "championsleague", "worldcup",
    "elclasico", "clasico", "messi", "ronaldo", "cr7", "mbappe", "haaland", "salah", "neymar",
    "vinicius", "bellingham", "yamal", "kane", "lewandowski", "benzema", "modric",
    # Arabic (normalized: ة -> ه, أ/إ/آ -> ا, ى -> ي)
    "كره", "كرة", "القدم", "هدف", "اهداف", "الهدف", "مباراه", "المباراه", "ملخص", "دوري", "الدوري",
    "كاس", "بطوله", "البطوله", "ركله", "جزاء", "حارس", "مهاجم", "لاعب", "اللاعب", "منتخب", "المنتخب",
    "الكلاسيكو", "ديربي", "ميسي", "رونالدو", "صلاح", "مبابي", "هالاند", "نيمار", "فينيسيوس",
}
_TEAM_WORDS = set()
for _english, _others in ALIASES:
    for _name in _english + _others:
        _TEAM_WORDS.add(normalize(_name))
_SCORE_RE = re.compile(r"(?<!\d)\d{1,2}\s*[-:]\s*\d{1,2}(?!\d)")


def looks_like_football(video):
    """Caption or hashtags with a football word, a big club's name or a score like 2-1."""
    raw = " ".join([video.get("title") or ""] + ["#" + t for t in video.get("tags") or []])
    if _SCORE_RE.search(raw):
        return True
    text = " %s " % normalize(raw)
    words = set(text.split())
    if words & FOOTBALL_WORDS:
        return True
    joined = set(w for w in words if len(w) > 5)
    for word in joined:                       # hashtags like #footballedits #premierleaguehighlights
        if any(k in word for k in ("football", "soccer", "goal", "league", "highlight", "كره", "دوري")):
            return True
    return any(" %s " % t in text for t in _TEAM_WORDS if t)


def keep(video, min_len=0, max_len=0, football_only=False):
    d = int(video.get("duration") or 0)
    if d and min_len and d < min_len:
        return False
    if d and max_len and d > max_len:
        return False
    if football_only and not looks_like_football(video):
        return False
    return True


# --------------------------------------------------------------------------- repeated clips
GENERIC = {"fyp", "foryou", "foryoupage", "viral", "trending", "explore", "tiktok", "fy", "fypシ", "xyzbca",
           "football", "soccer", "futbol", "sports", "sport", "edit", "edits", "goal", "goals", "highlights",
           "the", "a", "and", "of", "in", "vs", "v", "x", "ضد", "و", "في", "من", "على"}
SAME_WINDOW = 6 * 3600        # reposts of one goal come within a few hours
SAME_LENGTH = 2               # seconds
SAME_WORDS = 0.6              # share of caption words in common


def _words(video):
    raw = " ".join([video.get("title") or ""] + list(video.get("tags") or []))
    return set(w for w in normalize(raw).split() if w not in GENERIC)


def same_clip(a, b, wa=None, wb=None):
    if a.get("user") == b.get("user"):
        return False
    if abs(a.get("created", 0) - b.get("created", 0)) > SAME_WINDOW:
        return False
    da, db = int(a.get("duration") or 0), int(b.get("duration") or 0)
    if da and db and abs(da - db) > SAME_LENGTH:
        return False
    wa = _words(a) if wa is None else wa
    wb = _words(b) if wb is None else wb
    if len(wa) < 2 or len(wb) < 2:
        return False
    return len(wa & wb) >= SAME_WORDS * len(wa | wb)


def dedupe(videos, preferred=(), keep_id=None):
    """One clip per group of repeats (newest-first list in, same order out). The one kept is
    from a preferred channel if any, else the most played; it carries "repeats": how many
    other channels posted it."""
    groups = []                    # [first index, [videos], [word sets]]
    for v in videos:
        w = _words(v)
        found = None
        for g in reversed(groups):
            if abs(g[1][0].get("created", 0) - v.get("created", 0)) > SAME_WINDOW:
                break              # the list is newest first: older groups are too far away
            if any(same_clip(v, o, w, ow) for o, ow in zip(g[1], g[2])):
                found = g
                break
        if found:
            found[1].append(v)
            found[2].append(w)
        else:
            groups.append([len(groups), [v], [w]])
    out = []
    for _, members, _ in groups:
        best = max(members, key=lambda m: (m["id"] == keep_id,          # the clip playing stays
                                           m.get("user") in preferred, m.get("plays") or 0, m.get("likes") or 0))
        best["repeats"] = len(members) - 1     # the clip dicts are the feed's own: links stay on them
        out.append(best)
    return out


# --------------------------------------------------------------------------- watched clips
WATCHED_MAX = 4000
WATCHED_AFTER = 15            # seconds played (or 70% of a shorter clip)


class Watched(object):
    """Ids of clips the user watched, kept next to the channel list."""

    def __init__(self, path=None):
        self.path = path or os.path.join(os.path.dirname(core.CONFIG_PATH), "simplyscores_watched.json")
        self.ids = {}
        self.dirty = False
        self.saved = 0.0
        self._lock = threading.Lock()
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                self.ids = dict((str(k), int(v)) for k, v in data.items())
        except (IOError, OSError, ValueError, TypeError):
            pass

    def __contains__(self, vid):
        return vid in self.ids

    def add(self, vid):
        if vid in self.ids:
            return False
        self.ids[vid] = int(time.time())
        if len(self.ids) > WATCHED_MAX:
            for old in sorted(self.ids, key=self.ids.get)[:len(self.ids) - WATCHED_MAX]:
                del self.ids[old]
        self.dirty = True
        if time.time() - self.saved > 60:
            self.save()
        return True

    def save(self):
        if not self.dirty:
            return
        with self._lock:
            tmp = self.path + ".tmp"
            try:
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(self.ids, f)
                os.replace(tmp, self.path)
                self.dirty = False
                self.saved = time.time()
            except (IOError, OSError) as e:
                log("couldn't save watched clips:", e)

    def clear(self):
        self.ids = {}
        self.dirty = True
        self.save()


def watched_enough(pos_s, length_s):
    return pos_s >= WATCHED_AFTER or (length_s > 0 and pos_s >= 0.7 * length_s)
