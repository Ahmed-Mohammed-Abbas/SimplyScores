# -*- coding: utf-8 -*-
"""Match highlights: pick a live or finished match, the feed then shows only its clips."""
from Components.ActionMap import ActionMap
from Components.Label import Label
from Screens.Screen import Screen

from .i18n import _
from . import api_scores, matchclips
from .gui import ADD_SKIN, CENTER, LEFT, MCList, T


class MatchPicker(Screen):
    """Closes with the chosen match (a dict from the scoreboard) or None."""

    def __init__(self, session, matches, clips_of, upcoming=(), reminders=None, toggle=None):
        Screen.__init__(self, session)
        self.upcoming = list(upcoming)
        self.reminders = reminders if reminders is not None else {}
        self.toggle = toggle
        self.skin = ADD_SKIN
        self.skinName = "SimplyScoresAddChannel"
        self.matches = matches
        self.clips_of = clips_of
        self["title"] = Label(_("Match highlights"))
        self["subtitle"] = Label(_("Live and recent matches: OK shows their clips.  Coming up: OK sets a kick-off reminder"))
        self["list"] = MCList((30, 22), 76)
        self["hint"] = Label(_("OK show clips   EXIT back"))
        self["actions"] = ActionMap(["OkCancelActions"], {"ok": self.choose, "cancel": self.cancel}, -1)
        self.onLayoutFinish.append(self.fill)

    def rows(self):
        out = []
        for m in self.matches:
            n = len(self.clips_of(m))
            status = api_scores.status_text(m)
            if m["state"] == "in":
                status = _("LIVE ") + status
            found = _("%d clip%s") % (n, "" if n == 1 else "s") if n else _("no clips yet")
            out.append((m, m.get("league_short", ""), matchclips.title(m),
                        "%s   ·   %s   ·   %s" % (status, m.get("league", ""), found), n))
        # matches that have clips first, then the rest (each in the scoreboard's order)
        out.sort(key=lambda r: r[4] == 0)
        for m in self.upcoming:
            on = m["id"] in self.reminders
            out.append((m, _("SOON"), matchclips.title(m), "%s   ·   %s   ·   %s" % (
                api_scores.status_text(m), m.get("league", ""),
                _("reminder set (OK removes it)") if on else _("OK: remind me 10 min before")), -1 if on else -2))
        return out

    def fill(self):
        rows = self.rows()
        if not rows:
            self["list"].setList([[None, T(130, 0, 1150, 76, 0, LEFT,
                                           _("No live or recent matches in your leagues"), 0x9A9A9A)]])
            return
        self["list"].setList([[m, T(10, 0, 100, 76, 1, CENTER, tag, 0xFE2C55 if m["state"] == "in" or n == -1
                                    else 0x25F4EE),
                               T(130, 6, 1150, 38, 0, LEFT, name, 0xFFFFFF if n else 0x8A8A8A),
                               T(130, 44, 1150, 28, 1, LEFT, detail, 0xB0B0B0 if n else 0x6A6A6A)]
                              for m, tag, name, detail, n in rows])

    def choose(self):
        cur = self["list"].getCurrent()
        if not cur or not cur[0]:
            return
        if cur[0]["state"] == "pre":
            if self.toggle:
                self.toggle(cur[0])
                index = self["list"].getSelectionIndex()
                self.fill()
                self["list"].moveToIndex(index)
            return
        self.close(cur[0])

    def cancel(self):
        self.close(None)
