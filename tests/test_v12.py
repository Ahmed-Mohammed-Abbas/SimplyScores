"""1.2: repeated clips, watched clips, Arabic interface, tables/fixtures/reminders,
preloading the next clip, channel health and clip filters.

Usage: python3 tests/test_v12.py
"""
import json
import os
import re

import harness
from harness import FakeSession, fire, settle

world = harness.install()

import requests  # noqa: E402
from SimplyScores import api_scores, clipfilter, core, scorewatch  # noqa: E402
from SimplyScores import plugin  # noqa: E402,F401  (defines config.plugins.simplyscores)
assert plugin
from Components.config import config  # noqa: E402
from SimplyScores.feed import FeedManager  # noqa: E402
from SimplyScores.i18n import _  # noqa: E402
from SimplyScores.proxy import StreamProxy  # noqa: E402
from SimplyScores.sources import Sources  # noqa: E402
from SimplyScores.ui_feed import SimplyScoresFeed  # noqa: E402
from SimplyScores.ui_manage import ChannelsScreen  # noqa: E402
from SimplyScores.ui_update import PluginMenu  # noqa: E402
from sample_data import H, NOW, _event  # noqa: E402

cfg = config.plugins.simplyscores
passed = []


def check(cond, label):
    assert cond, "FAILED: " + label
    passed.append(label)


def clip(vid, user, title, created, duration=40, plays=0, tags=()):
    return {"id": vid, "user": user, "title": title, "tags": list(tags), "created": created,
            "duration": duration, "plays": plays}


# --------------------------------------------------------------------------- clip filters
F = clipfilter.looks_like_football
check(F(clip("1", "a", "ملخص مباراة الهلال والنصر", 0)), "Arabic summary looks like football")
check(F(clip("2", "a", "What a night", 0, tags=["footballedits"])), "#footballedits looks like football")
check(F(clip("3", "a", "Real Madrid fans going crazy", 0)), "a big club's name looks like football")
check(F(clip("4", "a", "Unbelievable 2-1", 0)), "a score looks like football")
check(not F(clip("5", "a", "My cat dancing #fyp", 0, tags=["fyp", "cat"])), "a cat video doesn't")
check(not clipfilter.keep(clip("6", "a", "x", 0, duration=7), min_len=10) and clipfilter.keep(clip("7", "a", "x", 0, 12), min_len=10),
      "too short clips hidden")
check(not clipfilter.keep(clip("8", "a", "x", 0, duration=400), max_len=300), "too long clips hidden")

# --------------------------------------------------------------------------- repeated clips
same = "Vinicius goal vs Barcelona incredible solo run"
vids = [clip("r1", "ch1", same + " #fyp", NOW - 1 * H, 31, plays=500),
        clip("r2", "ch2", same, NOW - 1 * H - 600, 30, plays=9000),
        clip("r3", "ch3", "VINICIUS GOAL vs Barcelona!! incredible solo run", NOW - 2 * H, 31, plays=100),
        clip("r4", "ch4", same, NOW - 2 * H, 95, plays=99999),            # other length: another clip
        clip("r5", "ch1", "Kane hat-trick for Bayern", NOW - 3 * H, 30)]
out = clipfilter.dedupe(vids)
check([v["id"] for v in out] == ["r2", "r4", "r5"], "one clip per repeat group (%s)" % [v["id"] for v in out])
check(out[0]["repeats"] == 2 and out[1]["repeats"] == 0, "kept clip knows how many channels repeated it")
out = clipfilter.dedupe(vids, preferred={"ch3"})
check(out[0]["id"] == "r3", "a preferred channel's copy is the one kept")
check(clipfilter.dedupe(vids, keep_id="r1")[0]["id"] == "r1", "the clip playing is the copy kept")
check(len(clipfilter.dedupe([clip("s1", "ch1", same, NOW, 30), clip("s2", "ch1", same, NOW - 60, 30)])) == 2,
      "the same channel posting twice is not merged")

# --------------------------------------------------------------------------- watched clips
wpath = os.path.join(harness.TMP, "watched.json")
w = clipfilter.Watched(wpath)
check(w.add("a1") and not w.add("a1") and "a1" in w, "clip marked watched once")
w.save()
check("a1" in clipfilter.Watched(wpath) and json.load(open(wpath)).get("a1"), "watched clips kept across restarts")
old_max = clipfilter.WATCHED_MAX
clipfilter.WATCHED_MAX = 5
for i in range(10):
    w.ids["x%d" % i] = i
w.add("newest")
check(len(w.ids) == 5 and "newest" in w, "only the latest watched clips are kept")
clipfilter.WATCHED_MAX = old_max
check(clipfilter.watched_enough(15, 60) and clipfilter.watched_enough(8, 10) and not clipfilter.watched_enough(5, 60),
      "watched after 15 s, or most of a short clip")

# --------------------------------------------------------------------------- channel health
store = core.ChannelStore(os.path.join(harness.TMP, "health.json"))
for _i in range(3):
    store.note_health("laliga", error="HTTP 403")
store.note_health("premierleague", newest=NOW - 45 * 86400)
store.note_health("kayfa1x_2", newest=NOW - 3600)
store.save()
again = core.ChannelStore(os.path.join(harness.TMP, "health.json"))
states = dict((c["username"], core.channel_health(c)[0]) for c in again.channels)
check(states["laliga"] == "broken" and states["premierleague"] == "quiet" and states["kayfa1x_2"] == "ok",
      "broken and quiet channels found, kept across restarts")
again.note_health("laliga", newest=NOW)
check(core.channel_health(again.get("laliga"))[0] == "ok", "a working update clears the failures")
again.note_health("laliga", error="x")
again.note_health("laliga", error="x")
again.note_health("laliga", error="HTTP 403")
again.save()
session = FakeSession()
ch = session.open(ChannelsScreen, again, FeedManager(os.path.join(harness.TMP, "fm_h")), Sources())
check("2 channels look broken or quiet" in ch["status"].getText(), "manager says which channels need a look")
rows = dict((r[0], r) for r in ch["list"].list)
check(rows["laliga"][-1][1]["text"].startswith("BROKEN: 3 failed updates in a row: HTTP 403")
      and rows["premierleague"][-1][1]["text"].startswith("QUIET: no upload for 45 days"), "rows show the health")
base = "http://127.0.0.1:%d" % ch.page.port
page = requests.get(base + "/").text
check("2 switched-on channels look broken or quiet" in page and "BROKEN: 3 failed" in page, "phone page shows the health")
ch["actions"].actions["info"]()
box = session.dialogs[-1]
check("@laliga: 3 failed updates" in box.text and "Switch them off?" in box.text, "INFO asks before switching off")
box.callback(True)
check(not again.get("laliga")["enabled"] and not again.get("premierleague")["enabled"] and ch.changed,
      "flagged channels switched off")
again.toggle("laliga")
requests.post(base + "/tidy", data={"user": ""})
settle(lambda: not again.get("laliga")["enabled"])
check(not again.get("laliga")["enabled"], "phone page 'Switch them off' works")
ch["actions"].actions["cancel"]()

# --------------------------------------------------------------------------- preloading the next clip
data = bytes(range(256)) * 8000          # 2 MB "clip"
world.media["pre.mp4"] = data
relay = StreamProxy(Sources(), audio_mode=lambda: "original")
v = {"id": "7001", "user": "t", "src": "tikwm", "links_from": "tikwm",
     "streams": [[world.base + "/media/pre.mp4", "h264", 576, 1024, 0, ""]]}
relay.preload(v)
settle(lambda: "7001" in relay.heads, 20)
check(len(relay.heads["7001"]["data"]) == 768 * 1024 and relay.heads["7001"]["total"] == len(data),
      "start of the next clip loaded ahead")
got = requests.get(relay.url(v)).content
check(got == data, "clip served from the preloaded start plus the rest, byte for byte")
check(any("started from the 768 KB loaded ahead" in line for line in core.playlog_tail(30)), "noted in the activity log")
r = requests.get(relay.url(v), headers={"Range": "bytes=1000000-"})
check(r.status_code == 206 and r.content == data[1000000:], "seeking still goes to the CDN")
r = requests.get(relay.url(v), headers={"Range": "bytes=0-"})
check(r.status_code == 206 and r.headers["Content-Range"] == "bytes 0-%d/%d" % (len(data) - 1, len(data))
      and r.content == data, "player's Range 0- answered from the preloaded start")
world.media["pre.mp4"] = data[:-10]                      # the CDN now has another file under that link
r = requests.get(relay.url(v), stream=True)
got = b""
try:
    for chunk in r.raw.stream(65536, decode_content=False):
        got += chunk
except Exception:
    pass                                                   # the relay ends the answer early
check(len(got) == 768 * 1024 and "7001" not in relay.heads, "a mismatching rest is noticed and the start dropped")
relay.stop()

# --------------------------------------------------------------------------- feed: resume, watched, filters
world.espn_events = [_event("21", "Chelsea", "Napoli", "0", "0", "pre", "", NOW + 20 * 60),
                     _event("22", "Ajax", "Celtic", "1", "0", "post", "FT", NOW - 3 * H)]
if os.path.exists(core.CONFIG_PATH):
    os.remove(core.CONFIG_PATH)
first = SimplyScoresFeed  # noqa: N806
session = FakeSession()
scr = session.open(SimplyScoresFeed)
settle(lambda: not scr.refreshing, 60)
ids = [c["id"] for c in scr.clips]
check(scr.unskinned == [] and len(ids) > 5, "feed loaded")
scr.watched.add(ids[0])
scr.watched.add(ids[1])
scr.watched.save()
scr["actions"].actions["cancel"]()
session = FakeSession()
scr = session.open(SimplyScoresFeed)
settle(lambda: not scr.refreshing, 60)
check(scr.index == 2, "reopens at the newest clip not watched yet (index %d)" % scr.index)
check(not scr["watched_badge"].visible, "current clip has no WATCHED badge")
scr["actions"].actions["up"]()
check(scr.index == 1 and scr["watched_badge"].visible and scr["watched_badge"].getText() == "WATCHED",
      "watched clip shows WATCHED")
# the player plays 20 s of a clip: it counts as watched
scr["actions"].actions["down"]()
scr["actions"].actions["down"]()
fire(scr.playTimer)
settle(lambda: scr.pending_links is None and session.nav.service is not None, 30)
session.nav.service.pos = 90000
fire(scr.tickTimer)                                   # playback starts: next clip loads ahead
settle(lambda: scr.clips[scr.index + 1]["id"] in scr.proxy.heads, 30)
check(scr.clips[scr.index + 1]["id"] in scr.proxy.heads, "while a clip plays, the next one's start loads ahead")
session.nav.service.pos = 20 * 90000
fire(scr.tickTimer)
check(scr.clips[scr.index]["id"] in scr.watched and not scr["watched_badge"].visible,
      "played clip marked watched, without a badge while it plays")
# the first update after opening must not cut the clip being watched
import time as _time  # noqa: E402
playing_id = scr.clips[scr.index]["id"]
scr.jump_top, scr.auto_jump, scr.resume_pending = True, True, True
scr.started, scr.waiting = _time.time() - 20, False
scr.finishRefresh()
check(scr.clips[scr.index]["id"] == playing_id, "first update keeps the clip being watched (no jump)")
scr.jump_top, scr.auto_jump, scr.resume_pending = True, True, True
scr.started, scr.waiting = _time.time(), True
scr.finishRefresh()
check(scr.index == scr.startIndex() and scr.clips[scr.index]["id"] not in scr.watched_at_open,
      "while a clip is still loading the first update may move to the newest unwatched clip")
check(playing_id not in scr.watched_at_open, "clips watched during this visit don't move the start")
scr.index = 3
scr.updateAll()
scr.started, scr.waiting = _time.time() - 20, False
scr.startRefresh(jump_top=True)
settle(lambda: not scr.refreshing, 30)
check(scr.index == 0, "RED / UP at the top still jumps to the newest clip while playing")

cfg.skip_watched.value = True
scr.rebuild()
check(all(c["id"] not in scr.watched or c["id"] == scr.current()["id"] for c in scr.clips), "watched clips hidden when asked")
cfg.skip_watched.value = False
cfg.min_len.value = "30"
scr.rebuild()
check(all((c.get("duration") or 99) >= 30 for c in scr.clips if c["id"] != scr.current()["id"]), "short clips hidden")
cfg.min_len.value = "0"
scr.rebuild()

# --------------------------------------------------------------------------- tables, fixtures, reminders
settle(lambda: scr.watch.loaded, 20)
scr["actions"].actions["1"]()
settle(lambda: not scr.score_loading, 20)
check(scr["score_tag"].getText() == "TABLE" and scr.table and scr.table[0]["team"] == "Liverpool", "key 1: league table")
first_row = scr["score_list"].list[0]
texts = [c[1]["text"] for c in first_row[1:]]
check(texts[:5] == ["1", "Liverpool", "12", "+22", "30"] and "Arsenal" in texts, "two table lines per row")
check("page 1/2" in scr["score_page"].getText() and "1 fixtures" in scr["score_page"].getText(), "13 teams on two pages")
scr["actions"].actions["1"]()
settle(lambda: not scr.score_loading, 20)
check(scr["score_tag"].getText() == "NEXT" and [m["home"] for m in scr.matches] == ["Chelsea"], "key 1 again: fixtures")
scr["actions"].actions["1"]()
settle(lambda: not scr.score_loading, 20)
check(scr["score_tag"].getText() == "SCORES" and len(scr.matches) == 2, "and back to the scores")
scr["actions"].actions["0"]()
picker = session.dialogs[-1]
last = len(picker["list"].list) - 1
check(picker["list"].list[last][1][1]["text"] == "SOON", "upcoming match in the list")
picker["list"].moveToIndex(last)
picker["actions"].actions["ok"]()
check("21" in scr.store.extra["reminders"] and not picker.closed and "reminder set" in picker["list"].list[last][3][1]["text"],
      "OK sets a reminder, the list stays open")
picker["actions"].actions["cancel"]()
scr.checkReminders(now=NOW + 20 * 60 - 300)
check(scr["goal_toast"].visible and re.match(r"Kick-off in [45] min\nChelsea v Napoli", scr["goal_toast"].getText()),
      "reminder pops up before kick-off")
check("21" not in scr.store.extra["reminders"], "each reminder pops up once")
scr.goal_queue = []
scr.nextGoal()

# --------------------------------------------------------------------------- Arabic interface
check(_("For You") == "For You", "English by default")
cfg.language.value = "ar"
check(_("For You") == "لك" and _("Updating %d channel%s...") % (3, "s") == "جارٍ تحديث 3 قناة...",
      "Arabic text, English plural endings dropped")
check(core.time_ago(NOW - 2 * H, now=NOW) == "قبل 2 س" and api_scores.status_text({"state": "post", "detail": "FT"}) == "انتهت",
      "times and match states in Arabic")
goal = {"league": "UCL", "side": "home", "scorer": "Salah", "minute": "9'",
        "match": {"home": "Liverpool", "away": "Arsenal", "hs": "1", "as": "0", "league_short": "UCL"}}
check(scorewatch.goal_text(goal).startswith("هدف!  Liverpool 1 - 0 Arsenal"), "goal alert in Arabic")
scr["actions"].actions["menu"]()
menu = session.dialogs[-1]
check(isinstance(menu, PluginMenu) and menu["list"].list[0][2][1]["text"] == "ملخصات المباريات", "menu in Arabic")
menu["actions"].actions["cancel"]()
scr["actions"].actions["cancel"]()
session = FakeSession()
scr = session.open(SimplyScoresFeed)
settle(lambda: not scr.refreshing, 60)
check(scr["tab_cur"].getText() == "لك" and scr["nav_down_txt"].getText() == "المقطع التالي (الأقدم)"
      and scr["key_red"].getText() == "تحديث / الأحدث", "feed labels in Arabic")
cfg.language.value = "auto"
scr["actions"].actions["cancel"]()
world.espn_events = None

# every Arabic template keeps the English slots
slot = re.compile(r"%(?:\.0)?[sd]|%\+d")
from SimplyScores.i18n import AR  # noqa: E402
check(all([x.replace(".0", "") for x in slot.findall(k)] == [x.replace(".0", "") for x in slot.findall(t)]
          for k, t in AR.items()), "Arabic templates match their English ones")

# no plugin screen may reuse a name Enigma2's own Screen keeps (the 1.2 crash: "shown")
import inspect  # noqa: E402
from SimplyScores import ui_feed, ui_manage, ui_matches, ui_update  # noqa: E402
RESERVED = {"shown", "already_shown", "stand_alone", "keyboardMode", "instance", "desktop", "parent",
            "renderer", "summaries", "helpList", "screenPath", "active_components", "execing",
            "show", "hide", "close", "doClose", "execBegin", "execEnd", "applySkin", "createGUIScreen",
            "setTitle", "getTitle", "addSummary", "removeSummary", "setFocus", "layoutFinished"}
clash = []
for mod in (ui_feed, ui_manage, ui_matches, ui_update):
    for name, cls in inspect.getmembers(mod, inspect.isclass):
        if cls.__module__ == mod.__name__ and issubclass(cls, dict):
            clash += ["%s.%s" % (name, a) for a in vars(cls) if a in RESERVED]
check(not clash, "no plugin screen hides an Enigma2 Screen attribute (%s)" % clash)

print("All %d 1.2 checks passed." % len(passed))
