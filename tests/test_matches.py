"""Match highlights (the clips of one match) and goal alerts.

Usage: python3 tests/test_matches.py
"""
import os

import harness
from harness import FakeSession, settle

world = harness.install()

from SimplyScores import core, matchclips  # noqa: E402
from SimplyScores import plugin  # noqa: E402,F401  (defines config.plugins.simplyscores)
assert plugin
from SimplyScores.scorewatch import ScoreWatch, goal_text, short_name  # noqa: E402
from SimplyScores.ui_feed import SimplyScoresFeed  # noqa: E402
from SimplyScores.ui_matches import MatchPicker  # noqa: E402
import sample_data  # noqa: E402
from sample_data import H, NOW, _event  # noqa: E402

passed = []


def check(cond, label):
    assert cond, "FAILED: " + label
    passed.append(label)


# --------------------------------------------------------------------------- finding a match's clips
M = {"home": "Real Madrid", "away": "Barcelona", "home_names": ["Real Madrid", "RMA"],
     "away_names": ["Barcelona", "FC Barcelona", "BAR"], "kickoff": 100000, "state": "post", "hs": "2", "as": "1"}


def clip(cid, after, title, tags=()):
    return {"id": cid, "created": M["kickoff"] + after, "title": title, "tags": list(tags)}


videos = [
    clip("ar", 2 * H, "ملخص مباراة ريال مدريد وبرشلونة 2-1 | الكلاسيكو", ["الكلاسيكو"]),
    clip("abbr", 3 * H, "RMA 2-1 BAR | all goals"),
    clip("tags", 4 * H, "What a night", ["RealMadrid", "Barca"]),
    clip("one", 5 * H, "Barça fans after the Clásico"),
    clip("one_late", 3 * 86400, "Barcelona training"),
    clip("other", 2 * H, "Real Betis 1-0 Sevilla"),
    clip("embargo", 2 * H, "embargo on BARn owls"),
    clip("old", -2 * 86400, "Real Madrid v Barcelona: preview"),
    clip("later", 2 * 86400, "Real Madrid vs Barcelona tactical review"),
]
got = [v["id"] for v in matchclips.match_clips(videos, M)]
check(got == ["later", "one", "tags", "abbr", "ar"], "newest clips first (%s)" % got)
tie = [clip("t_one", 2 * H, "Barcelona fans"), clip("t_both", 2 * H, "Real Madrid v Barcelona goals")]
check([v["id"] for v in matchclips.match_clips(tie, M)] == ["t_both", "t_one"], "same upload time: both teams first")
check("ar" in got, "Arabic caption with the 'and' prefix (وبرشلونة) found")
check("abbr" in got and "tags" in got, "ESPN abbreviations in capitals and #hashtags found")
check("one" in got and "one_late" not in got, "clips naming one team only right after the match")
check(not {"other", "embargo", "old"} & set(got), "other matches, look-alike words and clips from before kick-off left out")
check(matchclips.title(M) == "Real Madrid 2-1 Barcelona" and
      matchclips.title(dict(M, state="pre")) == "Real Madrid v Barcelona", "match titles")
check(matchclips.normalize("Atlético أهداف #ريال_مدريد") == "atletico اهداف ريال مدريد", "text normalized for comparing")

# --------------------------------------------------------------------------- goals from the scoreboard
board = {"x": [{"id": "1", "home": "Bayern", "away": "Arsenal", "hs": "1", "as": "1", "state": "in", "kickoff": NOW - H,
                "goals": [{"side": "home", "name": "Kane", "minute": "12'"}]}]}
w = ScoreWatch()
check(w.fetch([{"name": "UCL", "code": "x"}], lambda code: ("", board[code])) == [], "first look announces nothing")
board["x"][0].update(hs="2", goals=board["x"][0]["goals"] + [{"side": "home", "name": "Musiala", "minute": "71'"}])
goals = w.fetch([{"name": "UCL", "code": "x"}], lambda code: ("", board[code]))
check(len(goals) == 1 and goals[0]["side"] == "home" and goals[0]["scorer"] == "Musiala", "new goal found")
check(goal_text(goals[0]).startswith("GOAL!  Bayern 2 - 1 Arsenal\nBayern: Musiala 71'"), "goal alert text")
board["x"][0].update(hs="1")
check(w.fetch([{"name": "UCL", "code": "x"}], lambda code: ("", board[code])) == [], "goal taken back: no alert")
check(w.live() and w.next_check() == 60, "checked every minute while a match is live")
check(short_name({"code": "uefa.europa.conf"}) == "UECL" and short_name({"code": "x.y", "name": "Saudi Pro League"}) == "SPL",
      "league short names")

# --------------------------------------------------------------------------- in the feed
world.espn_events = [
    _event("10", "Real Madrid", "Barcelona", "2", "1", "post", "FT", NOW - 3 * H),
    _event("11", "Liverpool", "Man City", "1", "0", "in", "60'", NOW - 2 * H, [("Salah", "30'", "home")]),
    _event("12", "Chelsea", "Napoli", "0", "0", "pre", "", NOW + 5 * H),
    _event("13", "Ajax", "Celtic", "0", "0", "post", "FT", NOW - 30 * H),
]
if os.path.exists(core.CONFIG_PATH):
    os.remove(core.CONFIG_PATH)
session = FakeSession()
scr = session.open(SimplyScoresFeed)
check(scr.unskinned == [] and not scr["goal_toast"].visible, "goal pop-up and match key in the skin, pop-up hidden")
settle(lambda: not scr.refreshing and scr.watch.loaded, 60)
check("0 matches" in scr["key_hint"].getText(), "key 0 explained")
scr["actions"].actions["0"]()
picker = session.dialogs[-1]
check(isinstance(picker, MatchPicker) and picker.unskinned == [], "0 opens the match list")
rows = picker["list"].list
titles = [r[2][1]["text"] for r in rows]
check(titles[:2] == ["Liverpool 1-0 Man City", "Real Madrid 2-1 Barcelona"], "matches with clips first, live first (%s)" % titles)
check(titles[-1] == "Chelsea v Napoli" and rows[-1][1][1]["text"] == "SOON" and "remind me" in rows[-1][3][1]["text"],
      "matches not played yet at the end, offering a reminder")
check("LIVE" in rows[0][3][1]["text"] and "1 clip" in rows[0][3][1]["text"], "live match shows how many clips it has")
check("no clips yet" in rows[-2][3][1]["text"], "matches without clips say so")
picker["list"].moveToIndex(1)
picker["actions"].actions["ok"]()
keys = [matchclips.team_keys(scr.match["home_names"]), matchclips.team_keys(scr.match["away_names"])]
check(scr.match and scr.clips and "ريال مدريد وبرشلونة" in scr.clips[0]["title"]
      and all(any(matchclips.mentions(matchclips.clip_text(v), k) for k in keys) for v in scr.clips)
      and len(scr.clips) < 5, "feed shows only that match's clips, the summary first")
check(scr["tab_cur"].getText() == "Real Madrid 2-1 Barcelona" and "back to your tabs" in scr["tab_side"].getText(),
      "tab shows the match")
scr["actions"].actions["cancel"]()
check(scr.match is None and scr["tab_cur"].getText() == "For You" and len(scr.clips) > 3 and not scr.closed,
      "EXIT goes back to For You, the plugin stays open")
scr["actions"].actions["0"]()
picker = session.dialogs[-1]
picker["list"].moveToIndex(len(picker["list"].list) - 2)
picker["actions"].actions["ok"]()
check(scr.match is None and "No clips of Ajax 0-0 Celtic yet" in scr["center_msg"].getText(),
      "a match without clips says so and keeps the feed")
scr["actions"].actions["0"]()
picker = session.dialogs[-1]
picker["actions"].actions["ok"]()
check(scr.match is not None, "match chosen again")
# live match: new uploads come in at the top while it's on
from SimplyScores import ui_feed  # noqa: E402
scr["actions"].actions["right"]()
check(scr.match is None, "left/right also go back to the tabs")
scr["actions"].actions["0"]()
picker = session.dialogs[-1]
picker["list"].moveToIndex(0)
picker["actions"].actions["ok"]()
check(scr.match and scr.match["id"] == "11", "live match chosen")
settle(lambda: not scr.refreshing, 30)
before = [v["id"] for v in scr.clips]
sample_data.CAPTIONS["kayfa1x_2"].insert(0, (60, "هدف ليفربول الثاني ضد مانشستر سيتي الآن", 20))
ui_feed.MATCH_FRESH = 0
world.espn_events[1] = _event("11", "Liverpool", "Man City", "2", "0", "in", "70'", NOW - 2 * H,
                              [("Salah", "30'", "home"), ("Núñez", "69'", "home")])
scr.checkScores()
settle(lambda: not scr.watching and not scr.refreshing and len(scr.clips) > len(before), 30)
check(scr.clips[0]["title"].startswith("هدف ليفربول الثاني") and len(scr.clips) == len(before) + 1,
      "new clip of the live match at the top")
check(scr["tab_cur"].getText() == "Liverpool 2-0 Man City", "tab follows the live score")
ui_feed.MATCH_FRESH = 120
sample_data.CAPTIONS["kayfa1x_2"].pop(0)
check("Núñez 69'" in scr["goal_toast"].getText(), "goal alert for the live match too")
scr.goal_queue = []
scr.nextGoal()
scr["actions"].actions["cancel"]()
check(scr.match is None and not scr.closed, "EXIT leaves the match")

# goal alerts
world.espn_events[1] = _event("11", "Liverpool", "Man City", "1", "1", "in", "75'", NOW - 2 * H,
                              [("Salah", "30'", "home"), ("Haaland", "74'", "away")])
scr.checkScores()
settle(lambda: scr["goal_toast"].visible, 20)
text = scr["goal_toast"].getText()
check(text.startswith("GOAL!  Liverpool 1 - 1 Man City") and "Man City: Haaland 74'" in text, "goal alert while watching")
scr.nextGoal()
check(not scr["goal_toast"].visible, "alert goes away")
scr.cfg.goal_alerts.value = False
world.espn_events[1] = _event("11", "Liverpool", "Man City", "2", "1", "in", "80'", NOW - 2 * H)
scr.checkScores()
settle(lambda: not scr.watching, 20)
check(not scr["goal_toast"].visible and scr.watch.scores["11"] == (2, 1), "no alert when switched off in the settings")
scr.cfg.goal_alerts.value = True
scr["actions"].actions["cancel"]()
world.espn_events = None

print("All %d match checks passed." % len(passed))
