# -*- coding: utf-8 -*-
"""TikTok-style vertical feed: one clip at a time, newest first, with live scores."""
import re
import threading
import time

from enigma import ePoint, eServiceReference, iPlayableService, iServiceInformation
from twisted.internet import reactor

from Components.ActionMap import ActionMap
from Components.Label import Label
from Components.Pixmap import Pixmap
from Components.ProgressBar import ProgressBar
from Components.ServiceEventTracker import ServiceEventTracker
from Components.config import config, configfile
from Screens.MessageBox import MessageBox
from Screens.Screen import Screen
from Tools.LoadPixmap import LoadPixmap

from .i18n import _, arabic
from . import api_scores, clipfilter, matchclips, transcode
from .scorewatch import ScoreWatch, goal_text
from .core import ChannelStore, fix_bidi, fmt_count, fmt_duration, is_rtl, log, playlog, time_ago
from .feed import ALL, FeedManager
from .proxy import StreamProxy
from .sources import LinkResolver, Sources, describe_stream
from .gui import (ACTION_WIDGETS, CENTER, FEED_SKIN, ICONS, LEFT, MCList, P, POST_WIDGETS,
                  RIGHT, RIGHT_WIDGETS, SCORE_WIDGETS, T, Timer, WRAP_LEFT, WRAP_RIGHT, s,
                  set_rtl)
from .images import HAVE_PIL, ImageCache

LABELS = ("goal_toast", "watched_badge", "card_scores", "score_tag", "score_title", "score_page", "card_post", "author", "meta",
          "badge", "caption", "tags", "music", "tab_cur", "tab_line", "tab_side", "pill",
          "center_msg", "likes", "comments", "shares", "views", "position", "credit", "card_next",
          "next_title", "status", "card_keys", "key_red_dot", "key_red", "key_green_dot",
          "key_green", "key_yellow_dot", "key_yellow", "key_blue_dot", "key_blue", "key_hint",
          "card_nav", "nav_up_txt", "nav_down_txt", "nav_side_txt")
PIXMAPS = ("cover", "avatar", "follow_icon", "like_icon", "comment_icon", "share_icon",
           "views_icon", "disc_icon", "music_icon", "pause_icon", "nav_up", "nav_down", "nav_left",
           "nav_right")
UPNEXT_ROWS = 2
MATCH_FRESH = 120
REMIND_BEFORE = 600
AUTO_JUMP_GRACE = 4           # s: after this, the first update no longer switches the clip           # kick-off reminders pop up this long before (s)             # match highlights: channels re-read when older than this (s)
# pop-ups of the image's InfoBar that must not cover the feed (seek bar, PVR/timeshift state)
OVERLAY_RE = re.compile(r"pvrstate|seekstate|seekbar|seek_?popup|timeshiftstate|ptsseek|infobarseek|movieplayerstate",
                        re.I)

SCORE_ROWS = 6
PANEL_VIEWS = ("scores", "table", "fixtures")
PANEL_TAGS = {"scores": "SCORES", "table": "TABLE", "fixtures": "NEXT"}
CAPTION_TOP, CAPTION_HEIGHT = 734, 166   # must match the skin
START_TIMEOUT = 25          # seconds before a clip that never starts counts as failed
LINK_TIMEOUT = 40           # seconds to wait for a clip's links from TikTok
PTS = 90000                 # player clock ticks per second
SOURCE_NAMES = {"tikwm": "TikWM", "tiktok": "TikTok direct"}


def short_problem(text, limit=150):
    """'TikWM: HTTP 403 Cloudflare challenge | TikTok: ...' -> one line per source."""
    lines = [part.strip() for part in (text or "").split(" | ") if part.strip()]
    out = "\n".join(line if len(line) <= 70 else line[:67] + "..." for line in lines[:2])
    return out[:limit]


def in_gui(fn, *args):
    """Run fn on the Enigma2 main thread (safe from worker threads)."""
    reactor.callFromThread(fn, *args)


class SimplyScoresFeed(Screen):
    def __init__(self, session):
        Screen.__init__(self, session)
        self.skin = FEED_SKIN
        self.skinName = "SimplyScoresFeed"
        self.cfg = config.plugins.simplyscores
        self.store = ChannelStore()
        self.feed = FeedManager()
        self.images = ImageCache(self._imageReadyThread)
        self.sources = Sources(self.store.extra.get("net"), mode=lambda: self.cfg.source.value,
                               codec=lambda: self.cfg.codec.value)
        self.resolver = LinkResolver(self.sources, self._linksReadyThread)
        self.proxy = None
        self.used_sources = set()
        self.pending_links = None     # id of the clip waiting for its links
        self.links_started = 0.0
        self.converting = False       # current clip goes through ffmpeg
        self.ffmpeg_hint_shown = False
        self.alive = True

        self.tabs = []
        self.tab = 0
        self.clips = []
        self.index = 0
        self.playing = None          # id of the clip handed to the player
        self.waiting = False         # clip requested but no picture yet
        self.paused = False
        self.finished = False
        self.landscape = False
        self.clean = False
        self.started = 0.0
        self.refreshing = False
        self.jump_top = True         # jump to the newest clip when the first update lands
        self.resume_pending = True   # ...the newest one not watched yet
        self.auto_jump = True        # that jump was not asked for: never cut a clip being watched
        self.watched = clipfilter.Watched()
        self.watched_at_open = set(self.watched.ids)   # clips marked watched today don't move the start
        self.marked = None
        self.ticks = 0
        self.seen_top = 0            # newest upload time the viewer has reached
        self.prev_visit = self.store.last_visit
        self.opened = time.time()
        self.pix = {}
        self.matches = []
        self.panel = "scores"          # scores panel view: scores / table / fixtures
        self.table = []
        self.score_page = 0
        self.score_loading = False
        self.score_error = None
        self.player_at_open = None
        self.update_available = None   # newer version found on GitHub
        self.updater = None
        self.match = None              # match highlights: only the clips of this match
        self.match_refreshed = 0.0
        self.watch = ScoreWatch()      # all leagues: goal alerts + match list
        self.watching = False
        self.want_picker = False
        self.goal_queue = []

        for name in LABELS:
            self[name] = Label("")
        for name in PIXMAPS:
            self[name] = Pixmap()
        self["score_list"] = MCList((26, 22), 72)
        self["upnext"] = MCList((24, 22), 192)
        self["progress"] = ProgressBar()

        self["actions"] = ActionMap(
            ["OkCancelActions", "DirectionActions", "ColorActions", "MenuActions",
             "EPGSelectActions", "InfobarSeekActions", "NumberActions"],
            {
                "ok": self.togglePause,
                "cancel": self.keyExit,
                "0": self.openMatches,
                "1": self.nextPanelView,
                "up": self.prevVideo,
                "down": self.nextVideo,
                "nextBouquet": self.prevVideo,
                "prevBouquet": self.nextVideo,
                "left": self.prevTab,
                "right": self.nextTab,
                "red": self.keyRefresh,
                "green": self.nextLeague,
                "yellow": self.openLibrary,
                "blue": self.openChannels,
                "menu": self.openMenu,
                "info": self.toggleClean,
                "playpauseService": self.togglePause,
                "seekFwd": lambda: self.seekBy(10),
                "seekBack": lambda: self.seekBy(-10),
            }, -1)

        self.tracker = ServiceEventTracker(screen=self, eventmap={
            iPlayableService.evEOF: self.onEOF,
            iPlayableService.evVideoSizeChanged: self.onVideoInfo,
            iPlayableService.evUpdatedInfo: self.onVideoInfo,
            iPlayableService.evUser + 10: self.onAudioError,
            iPlayableService.evUser + 11: self.onVideoCodecError,
            iPlayableService.evUser + 12: self.onPlayerError,
        })

        self.playTimer = Timer(self.playCurrent)
        self.tickTimer = Timer(self.onTick)
        self.scoreTimer = Timer(self.loadScores)
        self.pageTimer = Timer(self.nextScorePage)
        self.refreshTimer = Timer(self.autoRefresh)
        self.msgTimer = Timer(self.hideMessage)
        self.imageTimer = Timer(self.applyImages)
        self.skipTimer = Timer(self.autoSkip)
        self.watchTimer = Timer(self.checkScores)
        self.goalTimer = Timer(self.nextGoal)
        self.timers = (self.playTimer, self.tickTimer, self.scoreTimer, self.pageTimer,
                       self.refreshTimer, self.msgTimer, self.imageTimer, self.skipTimer,
                       self.watchTimer, self.goalTimer)

        self.lastservice = self._currentService()
        self.onLayoutFinish.append(self.start)
        self.onClose.append(self.cleanup)

    # ------------------------------------------------------------------ setup
    def _currentService(self):
        nav = self.session.nav
        for name in ("getCurrentlyPlayingServiceOrGroup", "getCurrentlyPlayingServiceReference"):
            fn = getattr(nav, name, None)
            if fn:
                try:
                    return fn()
                except Exception:
                    pass
        return None

    def start(self):
        for name in ("score_list", "upnext"):
            inst = self[name].instance
            if inst is None:
                continue
            for call in (lambda: inst.setSelectionEnable(False), lambda: inst.allowNativeKeys(False)):
                try:
                    call()
                except Exception:
                    pass
        for name in ("pause_icon", "pill", "center_msg", "badge", "cover"):
            self[name].hide()
        self["score_tag"].setText(_("SCORES"))
        self["next_title"].setText(_("Up next"))
        self["key_red"].setText(_("Refresh / newest"))
        self["key_green"].setText(_("Next league"))
        self["key_yellow"].setText(_("Video list"))
        self["key_blue"].setText(_("Channels"))
        self["key_hint"].setText(_("OK pause   0 matches   INFO clean   MENU"))
        from . import AUTHOR, VERSION
        self["credit"].setText("SimplyScores v%s · by %s" % (VERSION, AUTHOR))
        self["nav_up_txt"].setText(_("Previous video (newer)"))
        self["nav_down_txt"].setText(_("Next video (older)"))
        self["nav_side_txt"].setText(_("Switch channel tab"))
        self.setPixmap("avatar", ICONS + "/avatar.png")
        self.applyVisibility()
        self.session.nav.stopService()
        try:
            self.proxy = StreamProxy(self.sources, audio_mode=lambda: self.cfg.audio.value)
        except Exception as e:
            log("stream relay unavailable, the player gets direct links:", e)
        self.buildTabs()
        self.feed.load_cache(self.store.usernames())
        self.rebuild(reset=True)
        if self.clips:
            self.schedulePlay(200)
        elif self.store.usernames():
            self.showMessage(_("Loading the latest videos..."), 0)
        self.startRefresh()
        self.resolvePendingLinks()
        self.autoUpdateCheck()
        self.tickTimer.start(500, False)
        self.loadScores()
        self["goal_toast"].hide()
        self.checkScores()

    def cleanup(self):
        self.alive = False
        for t in self.timers:
            t.stop()
        self.images.stop()
        self.resolver.stop()
        self.store.last_visit = int(time.time())
        self.store.extra["net"] = self.sources.state()
        self.store.save()
        self.watched.save()
        try:
            self.cfg.league_index.save()
            configfile.save()
        except Exception:
            pass
        self.session.nav.stopService()
        if self.proxy:
            self.proxy.stop()
        if self.lastservice:
            self.session.nav.playService(self.lastservice)

    # ------------------------------------------------------------------ tabs & feed
    def buildTabs(self):
        key = self.tabs[self.tab][0] if self.tabs else ALL
        self.tabs = [(ALL, _("For You"))] + [(c["username"], c["name"])
                                         for c in self.store.channels if c["enabled"]]
        keys = [t[0] for t in self.tabs]
        self.tab = keys.index(key) if key in keys else 0
        self.updateTabs()

    def updateTabs(self):
        if self.match:
            self["tab_cur"].setText(matchclips.title(self.match)[:40])
            self["tab_side"].setText(_("Match highlights   -   EXIT or < >: back to your tabs"))
            return
        n = len(self.tabs)
        self["tab_cur"].setText(self.tabs[self.tab][1])
        if n > 1:
            prev = self.tabs[(self.tab - 1) % n][1]
            nxt = self.tabs[(self.tab + 1) % n][1]
            self["tab_side"].setText("<  %s        %s  >" % (prev[:18], nxt[:18]))
        else:
            self["tab_side"].setText(_("BLUE: add TikTok channels"))

    def tabUsers(self):
        key = self.tabs[self.tab][0] if self.tabs else ALL
        return self.store.usernames() if key == ALL else [key]

    def current(self):
        if 0 <= self.index < len(self.clips):
            return self.clips[self.index]
        return None

    def isNew(self, video):
        return video.get("created", 0) > (self.prev_visit or time.time() - 86400)

    def rebuild(self, reset=False):
        cur = self.current()
        key = self.tabs[self.tab][0] if self.tabs else ALL
        if self.match:
            clips = matchclips.match_clips(self.feed.merged(self.store.usernames(), 0), self.match)
        else:
            clips = self.feed.merged(self.tabUsers(), int(self.cfg.max_age.value))
        self.clips = self.visibleClips(clips, several=bool(self.match) or key == ALL,
                                preferred=self.store.preferred() if key == ALL and not self.match else (),
                                keep_id=cur["id"] if cur else None)
        replay = False
        if reset or cur is None:
            self.index = self.startIndex() if self.resume_pending else 0
        else:
            ids = [v["id"] for v in self.clips]
            if cur["id"] in ids:
                self.index = ids.index(cur["id"])
            else:
                self.index = min(self.index, max(0, len(self.clips) - 1))
                replay = bool(self.clips)
        self.updateAll()
        if replay:
            self.schedulePlay()

    def visibleClips(self, clips, several, preferred=(), keep_id=None):
        """The clips the viewer gets: filters, one of each repeated clip, watched ones hidden
        if asked; newest first, preferred channels first (For You)."""
        cfg = self.cfg
        min_len, max_len = int(cfg.min_len.value), int(cfg.max_len.value)
        clips = [v for v in clips if v["id"] == keep_id or
                 clipfilter.keep(v, min_len, max_len, cfg.football_only.value and not self.match)]
        if several and cfg.dedupe.value:
            clips = clipfilter.dedupe(clips, self.store.preferred(), keep_id)
        else:
            for v in clips:
                v["repeats"] = 0
        if cfg.skip_watched.value:
            clips = [v for v in clips if v["id"] == keep_id or v["id"] not in self.watched]
        if preferred:
            clips.sort(key=lambda v: (v.get("user") in preferred, v.get("created", 0), v["id"]), reverse=True)
        return clips

    def startIndex(self):
        """Where the feed opens: the newest clip not watched before this visit (the top when
        all were). Clips watched during this visit don't count: the clip playing now gets
        marked after 15 s and must not push the start past itself."""
        for i, v in enumerate(self.clips):
            if v["id"] not in self.watched_at_open:
                return i
        return 0

    def watchingFor(self):
        """Seconds the current clip has been on screen (0 while it is still loading)."""
        if not self.playing or self.waiting or not self.started:
            return 0
        return time.time() - self.started

    def updateAll(self):
        self.updatePost()
        self.updatePosition()
        self.updatePill()
        self.applyImages()

    # ------------------------------------------------------------------ overlay
    def setText(self, name, text):
        rtl = is_rtl(text)
        if self.cfg.arabic_fix.value:
            text = fix_bidi(text)
        self[name].setText(text)
        set_rtl(self[name], rtl)

    def setPixmap(self, name, path):
        inst = self[name].instance
        if inst is None or not path or self.pix.get(name) == path:
            return
        try:
            ptr = LoadPixmap(path, cached=False)
        except Exception:
            ptr = None
        if ptr:
            inst.setPixmap(ptr)
            self.pix[name] = path

    def updatePost(self):
        v = self.current()
        if v is None:
            for name in ("author", "meta", "caption", "tags", "music", "likes", "comments",
                         "shares", "views"):
                self[name].setText("")
            self["badge"].hide()
            self["watched_badge"].hide()
            return
        ch = self.store.get(v["user"]) or {}
        self["author"].setText("@" + v["user"])
        meta = [v.get("author") or ch.get("name") or "", time_ago(v.get("created")),
                fmt_duration(v.get("duration"))]
        if v.get("pinned"):
            meta.append("pinned")
        if v.get("repeats"):
            meta.append(_("+%d other channel%s") % (v["repeats"], "s" if v["repeats"] > 1 else ""))
        self.setText("meta", "  ·  ".join(m for m in meta if m))
        self.setText("caption", v.get("title") or _("Match video"))
        tags = " ".join(v.get("tags") or [])[:160] if self.cfg.show_hashtags.value else ""
        self.setText("tags", tags)
        self.flowTags()
        self.setText("music", v.get("music") or _("original sound"))
        self["likes"].setText(fmt_count(v.get("likes")))
        self["comments"].setText(fmt_count(v.get("comments")))
        self["shares"].setText(fmt_count(v.get("shares")))
        self["views"].setText(fmt_count(v.get("plays")))
        self.updateBadge()

    def flowTags(self):
        """Put the hashtags right under the caption (TikTok style) when the box allows."""
        try:
            height = self["caption"].instance.calculateSize().height()
            top = s(CAPTION_TOP) + min(max(height, 0), s(CAPTION_HEIGHT)) + s(8)
            self["tags"].instance.move(ePoint(s(48), top))
        except Exception:
            pass

    def updateBadge(self):
        v = self.current()
        seen = bool(v) and v["id"] in self.watched and v["id"] != self.marked
        if v and seen and not self.panelsHidden():
            self["watched_badge"].setText(_("WATCHED"))
            self["watched_badge"].show()
        else:
            self["watched_badge"].hide()
        if v and not seen and self.isNew(v) and not self.panelsHidden():
            self["badge"].setText(_("NEW"))
            self["badge"].show()
        else:
            self["badge"].hide()

    def updatePosition(self):
        if not self.clips:
            self["position"].setText("")
            return
        new = sum(1 for v in self.clips if self.isNew(v))
        # "2/13" without spaces stays left-to-right inside Arabic text
        text = ("%d/%d" if arabic() else "%d / %d") % (self.index + 1, len(self.clips))
        if new:
            text += _("   %d new") % new
        self["position"].setText(text)

    def updatePill(self):
        newer = sum(1 for v in self.clips[:self.index] if v.get("created", 0) > self.seen_top)
        if newer and self.seen_top and not self.clean:
            self["pill"].setText(_("%d new  - press UP") % newer if newer > 1 else _("1 new  - press UP"))
            self["pill"].show()
        else:
            self["pill"].hide()

    def upnextEntry(self, v):
        entry = [v["id"]]
        thumb = self.images.get(v.get("cover"), s(96), s(170), "fill") if HAVE_PIL else None
        pix = P(0, 11, 96, 170, thumb)
        if pix:
            entry.append(pix)
        x = 112 if pix else 0
        w = 428 - x
        title = v.get("title") or " ".join(v.get("tags") or []) or _("Match video")
        if self.cfg.arabic_fix.value:
            title = fix_bidi(title)
        info = "@%s  ·  %s" % (v["user"], time_ago(v.get("created"), short=True))
        seen = v["id"] in self.watched
        if seen:
            info += _("  ·  watched")
        entry.append(T(x, 10, w, 32, 1, LEFT, info, 0x7A7A7A if seen else 0x25F4EE if self.isNew(v) else 0xA8A8A8))
        entry.append(T(x, 46, w, 136, 0, WRAP_RIGHT if is_rtl(title) else WRAP_LEFT, title))
        return entry

    def applyImages(self):
        if not self.alive:
            return
        v = self.current()
        avatar = v and self.images.get(v.get("avatar"), s(100), s(100), "circle")
        self.setPixmap("avatar", avatar or ICONS + "/avatar.png")
        if self.waiting and v:
            cover = self.images.get(v.get("cover"), s(608), s(1080), "cover")
            if cover:
                self.setPixmap("cover", cover)
                self["cover"].show()
                if self["center_msg"].getText() in (_("Loading video..."), _("Loading the latest videos...")):
                    self.hideMessage()
        self["upnext"].setList([self.upnextEntry(n) for n in self.clips[self.index + 1:self.index + 1 + UPNEXT_ROWS]])
        self["next_title"].setText(_("Up next") if self.index + 1 < len(self.clips) else _("Up next: end of feed"))
        for n in self.clips[self.index + 1:self.index + 3]:        # warm the cache for swipes
            self.images.get(n.get("cover"), s(608), s(1080), "cover")
            self.images.get(n.get("avatar"), s(100), s(100), "circle")

    def _imageReadyThread(self, path):
        in_gui(self._imageReady, path)

    def _imageReady(self, path):
        if self.alive:
            self.imageTimer.start(150, True)

    def panelsHidden(self):
        return self.clean or (self.landscape and self.cfg.landscape_clean.value)

    def applyVisibility(self):
        hidden = self.panelsHidden()
        scores = not hidden and self.cfg.show_scores.value
        for name in SCORE_WIDGETS:
            self.setVisible(name, scores)
        for name in POST_WIDGETS + ACTION_WIDGETS + RIGHT_WIDGETS:
            self.setVisible(name, not hidden)
        self.updateBadge()
        self.updatePill()

    def setVisible(self, name, flag):
        if flag:
            self[name].show()
        else:
            self[name].hide()

    def toggleClean(self):
        self.clean = not self.clean
        self.applyVisibility()

    def showMessage(self, text, timeout=3000):
        self["center_msg"].setText(text)
        self["center_msg"].show()
        if timeout:
            self.msgTimer.start(timeout, True)
        else:
            self.msgTimer.stop()

    def hideMessage(self):
        self["center_msg"].hide()
        self["center_msg"].setText("")

    def setStatus(self, text):
        self["status"].setText(text)

    # ------------------------------------------------------------------ playback
    def schedulePlay(self, delay=350):
        """Stop the old clip now, start the new one after a short debounce."""
        self.skipTimer.stop()
        self.session.nav.stopService()
        self.playing = None
        self.pending_links = None
        self.waiting = True
        self.paused = False
        self.finished = False
        self.landscape = False
        self["pause_icon"].hide()
        self["progress"].setValue(0)
        self.applyVisibility()
        self["cover"].hide()
        self.applyImages()
        if self.current() and not self["cover"].visible:
            self.showMessage(_("Loading video..."), 0)
        self.playTimer.start(delay, True)

    def neighbors(self):
        """The current clip and the next two: the ones worth having links for."""
        return [self.clips[i] for i in range(self.index, self.index + 3) if 0 <= i < len(self.clips)]

    def playCurrent(self):
        v = self.current()
        if v is None or not self.alive:
            return
        self.resolver.want(self.neighbors())
        if self.sources.needs_links(v):
            # Links come from the clip's TikTok page first; the player starts when
            # they are ready, so it never waits on TikTok and times out.
            self.pending_links = v["id"]
            self.links_started = time.time()
            return
        self._startPlayer(v)

    def _linksReadyThread(self, video, ok, error):
        in_gui(self._linksReady, video, ok, error)

    def _linksReady(self, video, ok, error):
        if not self.alive or self.pending_links != video["id"]:
            return                      # links fetched ahead of time for a later clip
        v = self.current()
        if v is None or v["id"] != video["id"]:
            return
        self.pending_links = None
        if ok:
            self._startPlayer(v)
        else:
            self.linkFailed(error)

    def linkFailed(self, error):
        self.waiting = False
        self.setStatus(_("Video link failed: ") + (error or "?")[:90])
        if self.cfg.on_end.value == "next" and self.index + 1 < len(self.clips):
            self.showMessage(_("Can't get this clip - skipping"), 0)
            self.skipTimer.start(2500, True)
        else:
            self.showMessage(_("Can't get this clip:\n%s") % short_problem(error, 110), 0)

    def wantConvert(self):
        """Use ffmpeg's MP2 conversion for this clip? (MENU -> Audio)"""
        if self.cfg.audio.value != "convert" or not self.proxy or self.proxy.convert_failed:
            return False
        if not transcode.ffmpeg_path():
            if not self.ffmpeg_hint_shown:
                self.ffmpeg_hint_shown = True
                self.setStatus(_("Audio conversion needs ffmpeg: MENU, then BLUE installs it"))
            return False
        return True

    def preloadNext(self):
        """While this clip plays, load the start of the next one so ▼ starts it at once."""
        if self.proxy and self.index + 1 < len(self.clips):
            self.proxy.preload(self.clips[self.index + 1], self.cfg.hd.value)

    def _startPlayer(self, v):
        hd = self.cfg.hd.value
        self.converting = self.wantConvert()
        if self.proxy:
            url = self.proxy.url(v, hd, self.converting)
        else:
            url = self.sources.direct_url(v, hd)
        if not url:
            self.playing = v["id"]
            self.onPlayError("no video link")
            return
        ref = eServiceReference(int(self.cfg.player.value), 0, url)
        ref.setName((v.get("title") or "@" + v["user"])[:80])
        self.playing = v["id"]
        self.started = time.time()
        self.waiting = True
        self.session.nav.playService(ref)
        self.hideImageOverlays()
        self.seen_top = max(self.seen_top, v.get("created", 0))
        self.updatePill()

    def hideImageOverlays(self):
        """The image's own InfoBar sits under the plugin and reacts to the clips it plays:
        Egami (and some other images) pop up their seek/PVR-state bar in the middle of
        the screen. Hide those pop-ups while the feed is open."""
        try:
            from Screens.InfoBar import InfoBar
            bar = InfoBar.instance
        except Exception:
            return
        if bar is None:
            return
        for name, dialog in list(vars(bar).items()):
            if dialog is self or not hasattr(dialog, "hide") or not getattr(dialog, "shown", False):
                continue
            kind = "%s %s %s" % (name, dialog.__class__.__name__, getattr(dialog, "skinName", ""))
            if OVERLAY_RE.search(kind):
                try:
                    dialog.hide()
                except Exception:
                    pass

    def onTick(self):
        if not self.alive:
            return
        self.hideImageOverlays()
        self.ticks += 1
        if self.ticks % 40 == 0:                  # every 20 s
            self.checkReminders()
        if self.pending_links and time.time() - self.links_started > LINK_TIMEOUT:
            self.pending_links = None
            self.linkFailed("TikTok didn't send the clip's links within %d s" % LINK_TIMEOUT)
            return
        if not self.playing:
            return
        service = self.session.nav.getCurrentService()
        seek = service and service.seek()
        if seek is None:
            if self.waiting and time.time() - self.started > START_TIMEOUT:
                self.onPlayError()
            return
        try:
            length = seek.getLength()
            pos = seek.getPlayPosition()
        except Exception:
            return
        length = length[1] if length and not length[0] else 0
        pos = pos[1] if pos and not pos[0] else 0
        v = self.current()
        if length <= 0 and v and v.get("duration"):
            length = int(v["duration"]) * PTS
        if length > 0:
            self["progress"].setValue(max(0, min(100, int(pos * 100 / length))))
        if v and v["id"] not in self.watched and clipfilter.watched_enough(pos / PTS, length / PTS):
            self.watched.add(v["id"])
            self.marked = v["id"]            # no "watched" badge while it is still playing
        if self.waiting:
            if pos > PTS * 3 // 10:
                self.waiting = False
                self["cover"].hide()
                if self["center_msg"].getText() in (_("Loading video..."), _("Loading the latest videos...")):
                    self.hideMessage()
                playlog("player %s: playing after %.1fs (%s)" % (
                    self.playing, time.time() - self.started,
                    describe_stream(self.sources.served.get(self.playing))))
                self.preloadNext()
            elif time.time() - self.started > START_TIMEOUT:
                self.onPlayError("no picture within %d s" % START_TIMEOUT)

    def onVideoInfo(self):
        self.hideImageOverlays()
        service = self.session.nav.getCurrentService()
        info = service and service.info()
        if not info:
            return
        w = info.getInfo(iServiceInformation.sVideoWidth)
        h = info.getInfo(iServiceInformation.sVideoHeight)
        if w > 0 and h > 0 and (w > h) != self.landscape:
            self.landscape = w > h
            self.applyVisibility()

    def onEOF(self):
        if not self.playing or time.time() - self.started < 1.5:
            return
        mode = self.cfg.on_end.value
        if mode == "loop":
            self.schedulePlay(0)
        elif mode == "next" and self.index + 1 < len(self.clips):
            self.index += 1
            self.updateAll()
            self.schedulePlay(50)
        else:
            self.finished = True
            self["pause_icon"].show()
            if self.index + 1 >= len(self.clips):
                self.showMessage(_("You're all caught up. OK replays, RED refreshes"), 0)

    def onAudioError(self):
        codec = self.serviceString(iServiceInformation.sTagAudioCodec)
        playlog("player %s: the receiver can't decode the audio (%s)" % (self.playing, codec or "?"))
        self.setStatus(_("The receiver can't decode this audio (%s): try MENU > Audio") % (codec or "?"))

    def serviceString(self, what):
        service = self.session.nav.getCurrentService()
        info = service and service.info()
        try:
            return (info.getInfoString(what) or "").strip() if info else ""
        except Exception:
            return ""

    def onVideoCodecError(self):
        codec = self.serviceString(iServiceInformation.sTagVideoCodec)
        self.onPlayError("this receiver can't decode %s video" % (codec or "this"), codec_error=True)

    def onPlayerError(self):
        self.onPlayError(self.serviceString(iServiceInformation.sUser + 12) or "player error")

    def onPlayError(self, reason=None, codec_error=False):
        if not self.playing:
            return
        vid = self.playing
        self.playing = None
        self.waiting = False
        self["cover"].hide()
        if self.converting and self.proxy and self.proxy.convert_failed:
            # ffmpeg didn't work on this box: play with the header fix instead
            playlog("player %s: %s - playing without conversion" % (vid, self.proxy.convert_failed))
            self.setStatus(_("Audio conversion failed (%s); playing without it") % self.proxy.convert_failed[:60])
            self.schedulePlay(100)
            return
        served = self.sources.served.get(vid)
        if codec_error and served and served[1] != "h264" and not self.sources.h264_wanted():
            # The box can't decode H.265: use H.264 links from now on and retry this clip.
            self.sources.h264_only = True
            playlog("player %s: %s (%s) - using H.264 links only" % (vid, reason, describe_stream(served)))
            self.setStatus(_("This receiver can't play H.265, using H.264 links only"))
            v = self.current()
            if v and v["id"] == vid and any(s[1] == "h264" for s in v.get("streams") or []):
                self.schedulePlay(100)
                return
        relay = self.proxy.error(vid) if self.proxy else None
        reason = relay or reason or "player error"
        playlog("player %s: can't play: %s%s" % (vid, reason, (" (%s)" % describe_stream(served)) if served else ""))
        self.setStatus(_("Can't play: ") + reason[:90])
        if self.cfg.on_end.value == "next" and self.index + 1 < len(self.clips):
            self.showMessage(_("Can't play this clip - skipping"), 0)
            self.skipTimer.start(2500, True)
        else:
            self.showMessage(_("Can't play this clip:\n%s") % short_problem(reason, 110), 0)

    def autoSkip(self):
        if self.alive and self.index + 1 < len(self.clips):
            self.index += 1
            self.updateAll()
            self.schedulePlay(50)

    def togglePause(self):
        if self.finished:
            self.schedulePlay(0)
            return
        service = self.session.nav.getCurrentService()
        pauseable = service and service.pause()
        if not pauseable:
            return
        if self.paused:
            pauseable.unpause()
            self.paused = False
            self["pause_icon"].hide()
        else:
            pauseable.pause()
            self.paused = True
            self["pause_icon"].show()

    def seekBy(self, seconds):
        service = self.session.nav.getCurrentService()
        seek = service and service.seek()
        if seek is None:
            return
        try:
            if not seek.isCurrentlySeekable():
                return
        except Exception:
            pass
        seek.seekRelative(1 if seconds > 0 else -1, abs(seconds) * PTS)

    # ------------------------------------------------------------------ navigation
    def move(self, delta):
        if not self.clips:
            return
        new = self.index + delta
        if new >= len(self.clips):
            self.showMessage(_("That's everything for now. RED checks for new videos"), 3000)
            return
        self.jump_top = False
        self.resume_pending = False
        self.index = new
        self.updateAll()
        self.schedulePlay()

    def nextVideo(self):
        self.move(1)

    def prevVideo(self):
        if self.index == 0:         # like pulling down at the top of TikTok
            self.showMessage(_("Checking for new videos..."), 2500)
            self.startRefresh(max_age=60, jump_top=True)
            return
        self.move(-1)

    # ------------------------------------------------------------------ match highlights
    def keyExit(self):
        if self.match:
            self.clearMatch()
        else:
            self.close()

    def openMatches(self):
        if not self.watch.loaded:
            self.want_picker = True
            self.showMessage(_("Loading matches..."), 0)
            self.checkScores()
            return
        from .ui_matches import MatchPicker
        codes = [lg["code"] for lg in self.store.leagues]
        matches = self.watch.recent(codes)
        videos = self.feed.merged(self.store.usernames(), 0)
        self.session.openWithCallback(self.matchChosen, MatchPicker, matches,
                                      lambda m: matchclips.match_clips(videos, m), self.watch.upcoming(codes),
                                      self.reminders(), self.toggleReminder)

    # ------------------------------------------------------------------ kick-off reminders
    def reminders(self):
        return self.store.extra.setdefault("reminders", {})

    def toggleReminder(self, m):
        rem = self.reminders()
        if m["id"] in rem:
            del rem[m["id"]]
        else:
            rem[m["id"]] = {"title": matchclips.title(m), "kickoff": int(m["kickoff"] or 0),
                            "league": m.get("league_short") or m.get("league", "")}
        self.store.save()

    def checkReminders(self, now=None):
        now = now or time.time()
        rem = self.reminders()
        due = [k for k, r in rem.items() if r["kickoff"] - now <= REMIND_BEFORE]
        for key in due:
            r = rem.pop(key)
            if r["kickoff"] > now - 1800:          # not for matches long gone (box was off)
                mins = max(0, int((r["kickoff"] - now + 30) // 60))
                self.goal_queue.append("%s\n%s  ·  %s" % (
                    _("Kick-off in %d min") % mins if mins else _("Kick-off now"), r["title"], r["league"]))
        if due:
            self.store.save()
            if not self["goal_toast"].visible:
                self.nextGoal()

    def matchChosen(self, match):
        if not self.alive or not match:
            return
        clips = matchclips.match_clips(self.feed.merged(self.store.usernames(), 0), match)
        if not clips:
            self.showMessage(_("No clips of %s yet.\nSummaries usually appear soon after the final whistle.")
                             % matchclips.title(match), 5000)
            return
        self.match = match
        self.jump_top = False
        self.updateTabs()
        self.rebuild(reset=True)
        self.hideMessage()
        self.schedulePlay(300)
        self.refreshMatch()

    def refreshMatch(self):
        """Fetch the channels again when their videos are older than two minutes, so the newest
        uploads about the match (goals of a live match, fresh summaries) come in at the top."""
        self.match_refreshed = time.time()
        self.startRefresh(max_age=MATCH_FRESH)

    def clearMatch(self):
        self.match = None
        self.updateTabs()
        self.rebuild(reset=True)
        if self.clips:
            self.schedulePlay(300)

    # ------------------------------------------------------------------ all leagues: goal alerts
    def checkScores(self):
        if not self.alive or self.watching or not self.store.leagues:
            return
        self.watching = True
        leagues = [dict(lg) for lg in self.store.leagues]

        def work():
            try:
                goals = self.watch.fetch(leagues)
            except Exception as e:
                log("score watch failed:", e)
                goals = []
            in_gui(self._scoresChecked, goals)
        t = threading.Thread(target=work)
        t.daemon = True
        t.start()

    def _scoresChecked(self, goals):
        self.watching = False
        if not self.alive:
            return
        self.watchTimer.start(self.watch.next_check() * 1000, True)
        if self.match:
            fresh = self.watch.find(self.match["id"])
            if fresh:
                self.match = fresh                       # new score in the tab title
                self.updateTabs()
            if self.match["state"] == "in" and time.time() - self.match_refreshed >= MATCH_FRESH:
                self.refreshMatch()                      # live: new clips every couple of minutes
        if self.cfg.goal_alerts.value and goals:
            self.goal_queue.extend(goals)
            if not self["goal_toast"].visible:
                self.nextGoal()
        if self.want_picker:
            self.want_picker = False
            self.hideMessage()
            self.openMatches()

    def nextGoal(self):
        if not self.alive:
            return
        if not self.goal_queue:
            self["goal_toast"].hide()
            return
        item = self.goal_queue.pop(0)
        self["goal_toast"].setText(item if isinstance(item, str) else goal_text(item))
        self["goal_toast"].show()
        self.goalTimer.start(10000, True)

    def switchTab(self, delta):
        if self.match:
            self.clearMatch()
            return
        if len(self.tabs) < 2:
            return
        self.jump_top = False
        self.tab = (self.tab + delta) % len(self.tabs)
        self.updateTabs()
        self.rebuild(reset=True)
        if self.clips:
            self.schedulePlay(500)
        else:
            self.playTimer.stop()
            self.session.nav.stopService()
            self.playing = None
            self.waiting = False
            self["cover"].hide()
            self["progress"].setValue(0)
            user = self.tabs[self.tab][0]
            err = self.feed.errors.get(user)
            self.showMessage(("@%s: %s" % (user, err)) if err else _("No recent videos here"), 0)

    def nextTab(self):
        self.switchTab(1)

    def prevTab(self):
        self.switchTab(-1)

    # ------------------------------------------------------------------ refresh
    def keyRefresh(self):
        self.showMessage(_("Refreshing..."), 2000)
        self.startRefresh(force=True, jump_top=True)
        self.loadScores()

    def autoRefresh(self):
        self.startRefresh()

    def startRefresh(self, force=False, max_age=None, jump_top=False):
        if jump_top:
            self.jump_top = True
            self.auto_jump = False     # asked for (RED, UP at the top): jump even while playing
        if self.refreshing:
            return
        users = self.store.usernames()
        if not users:
            self.setStatus(_("No channels yet. Press BLUE to add one"))
            self.showMessage(_("No TikTok channels. Press BLUE to add some"), 0)
            return
        if force:
            ttl = 0
        elif max_age is not None:
            ttl = max_age
        else:
            ttl = int(self.cfg.cache_minutes.value) * 60
        todo = self.feed.stale(users, ttl)
        if not todo:
            self.finishRefresh()
            return
        visible, preferred = self.tabUsers(), self.store.preferred()
        todo.sort(key=lambda u: (u not in visible, u not in preferred))  # visible tab, preferred first
        channels = [dict(self.store.get(u)) for u in todo if self.store.get(u)]
        self.refreshing = True
        self.used_sources = set()
        self.setStatus(_("Updating %d channel%s...") % (len(todo), "s" if len(todo) > 1 else ""))
        worker = threading.Thread(target=self._refreshWorker,
                                  args=(channels, int(self.cfg.per_channel.value)))
        worker.daemon = True
        worker.start()

    def resolvePendingLinks(self):
        """Share links in the preferred list: find their channel, add it as preferred."""
        links = list(self.store.extra.get("pending_links") or [])
        if not links:
            return

        def work():
            for url in links:
                try:
                    user, err = self.sources.link_owner(url), None
                except Exception as e:
                    user, err = None, str(e)
                in_gui(self._linkResolved, url, user, err)
        t = threading.Thread(target=work)
        t.daemon = True
        t.start()

    def _linkResolved(self, url, user, err):
        if not self.alive:
            return
        if not user:
            playlog("preferred link %s: %s (tried again next time)" % (url, err))
            return
        self.store.drop_pending_link(url)
        c = self.store.get(user)
        if c:
            if not c.get("preferred"):
                self.store.toggle_preferred(user)
            if not c["enabled"]:
                self.store.toggle(user)
        else:
            self.store.add(user, preferred=True)
        log("preferred link %s -> @%s" % (url, user))
        self.buildTabs()
        self.startRefresh()

    def _refreshWorker(self, channels, count):
        for i, channel in enumerate(channels):
            if not self.alive:
                return
            videos, err, meta = self.feed.fetch(channel, count, self.sources)
            in_gui(self._channelDone, channel["username"], videos, err, meta, i + 1, len(channels))
        in_gui(self._refreshDone)

    def _channelDone(self, user, videos, err, meta, i, total):
        if not self.alive:
            return
        self.feed.apply(user, videos, err, meta)
        self.store.note_health(user, max([v.get("created", 0) for v in videos or []] or [0]) or None,
                               None if videos is not None else (err or "error"))
        if meta.get("sec_uid"):
            self.store.set_sec_uid(user, meta["sec_uid"])
        c = self.store.get(user)
        author = next((v.get("author") for v in videos or [] if v.get("author")), "")
        if c and author and c["name"] == user:
            # added without a check (preferred list, share link): use the channel's real name
            self.store.rename(user, author)
            self.buildTabs()
        if err:
            self.setStatus("@%s: %s  (%d/%d)" % (user, err[:60], i, total))
        else:
            self.used_sources.add(meta.get("source"))
            self.setStatus("@%s: %d videos via %s  (%d/%d)" % (
                user, len(videos), SOURCE_NAMES.get(meta.get("source"), "?"), i, total))
        if user in self.tabUsers():
            was_empty = not self.clips
            self.rebuild()
            if was_empty and self.clips:
                self.hideMessage()
                self.schedulePlay(100)

    def _refreshDone(self):
        if not self.alive:
            return
        self.refreshing = False
        self.finishRefresh()

    def finishRefresh(self):
        target = self.startIndex() if self.resume_pending else 0
        if self.jump_top and self.auto_jump and self.watchingFor() > AUTO_JUMP_GRACE:
            self.jump_top = False      # the viewer is watching a clip: new ones wait above it (pill)
            playlog("first update: %d clips, kept the clip being watched" % len(self.clips))
        if self.jump_top and self.clips and self.index != target:
            self.index = target
            self.updateAll()
            self.schedulePlay(100)
        self.resume_pending = False
        self.auto_jump = False
        self.jump_top = False
        users = self.store.usernames()
        failed = [u for u in users if u in self.feed.errors]
        self.store.extra["net"] = self.sources.state()
        text = _("Updated %s   %d videos") % (time.strftime("%H:%M"), len(self.clips))
        used = sorted(SOURCE_NAMES.get(name, name) for name in self.used_sources if name)
        if used:
            text += _("\nvia ") + " + ".join(used)
        if failed:
            text += _("   %d channel%s failed") % (len(failed), "s" if len(failed) > 1 else "")
        self.setStatus(text)
        if not self.clips and users:
            if failed and len(failed) == len(self.tabUsers()):
                self.showMessage(_("Couldn't load videos\n%s\nMENU, then YELLOW: connection test")
                                 % short_problem(self.feed.errors[failed[0]]), 0)
            else:
                self.showMessage(_("No videos in this time range. Change it in MENU"), 0)
        self.refreshTimer.start(int(self.cfg.cache_minutes.value) * 60000, True)

    # ------------------------------------------------------------------ scores
    def league(self):
        if not self.store.leagues:
            return None
        return self.store.leagues[self.cfg.league_index.value % len(self.store.leagues)]

    def loadScores(self):
        lg = self.league()
        if not self.alive or not self.cfg.show_scores.value or lg is None or self.score_loading:
            return
        self.score_loading = True
        self["score_title"].setText(lg["name"])
        worker = threading.Thread(target=self._scoresWorker, args=(lg["code"], self.panel))
        worker.daemon = True
        worker.start()

    def _scoresWorker(self, code, view):
        try:
            if view == "table":
                matches = [r for g in api_scores.standings(code) for r in
                           ([{"header": g["name"]}] if g["name"] else []) + g["rows"]]
            elif view == "fixtures":
                matches = api_scores.fixtures(code)
            else:
                matches = api_scores.scoreboard(code)[1]
            err = None
        except Exception as e:
            matches, err = [], str(e) or "error"
        in_gui(self._scoresDone, code, matches, err, view)

    def _scoresDone(self, code, matches, err, view="scores"):
        self.score_loading = False
        if not self.alive:
            return
        lg = self.league()
        if lg is None or lg["code"] != code or view != self.panel:   # changed while loading
            self.loadScores()
            return
        if view == "table":
            # one group header is enough when the table has a single group
            if sum(1 for r in matches if "header" in r) == 1 and matches and "header" in matches[0]:
                matches = matches[1:]
            self.table = matches
            self.matches = []
        else:
            self.matches = matches
        self.score_error = err
        self.score_page = 0
        self.renderScores()
        live = view == "scores" and any(m.get("state") == "in" for m in matches)
        self.scoreTimer.start((60 if live else 300 if view == "scores" else 900) * 1000, True)
        if len(self.panelItems()) > SCORE_ROWS:
            self.pageTimer.start(8000, True)

    def scoreEntry(self, m):
        pre = m["state"] == "pre"
        live = m["state"] == "in"
        status = api_scores.status_text(m)
        entry = [m["id"],
                 T(0, 4, 184, 36, 0, RIGHT, m["home"]),
                 T(190, 4, 72, 36, 0, CENTER, "vs" if pre else "%s - %s" % (m["hs"], m["as"]),
                   0x8A8A8A if pre else 0xFFFFFF),
                 T(268, 4, 184, 36, 0, LEFT, m["away"]),
                 T(456, 4, 120, 36, 1, RIGHT, status,
                   0xFE2C55 if live else (0xFFFFFF if pre else 0x8A8A8A))]
        home, away = api_scores.scorers_text(m, 15, 26)
        if home:
            entry.append(T(0, 40, 184, 28, 1, RIGHT, home, 0x9A9A9A))
        if away:
            entry.append(T(268, 40, 308, 28, 1, LEFT, away, 0x9A9A9A))
        return entry

    def tableLine(self, r, y):
        if "header" in r:
            return [T(0, y, 576, 36, 1, LEFT, r["header"], 0x25F4EE)]
        return [T(0, y, 44, 36, 1, RIGHT, str(r["rank"]), 0x9A9A9A),
                T(60, y, 316, 36, 0, LEFT, r["team"]),
                T(380, y, 60, 36, 1, RIGHT, str(r["played"]), 0x9A9A9A),
                T(446, y, 66, 36, 1, RIGHT, "%+d" % r["gd"] if r["gd"] else "0", 0x9A9A9A),
                T(516, y, 60, 36, 0, RIGHT, str(r["points"]))]

    def panelItems(self):
        """Rows of the scores list: a match each, or two table lines each (same row height)."""
        if self.panel != "table":
            return self.matches
        return [self.table[i:i + 2] for i in range(0, len(self.table), 2)]

    def renderScores(self):
        items = self.panelItems()
        pages = max(1, (len(items) + SCORE_ROWS - 1) // SCORE_ROWS)
        self.score_page %= pages
        chunk = items[self.score_page * SCORE_ROWS:(self.score_page + 1) * SCORE_ROWS]
        what = {"table": _("Table"), "fixtures": _("Fixtures")}.get(self.panel, _("Scores"))
        if self.score_error:
            rows = [[None, T(0, 0, 576, 72, 1, WRAP_LEFT, _("%s unavailable: %s") % (what, self.score_error[:60]),
                             0x9A9A9A)]]
        elif not chunk:
            rows = [[None, T(0, 0, 576, 72, 1, LEFT, {"table": _("No table for this competition"),
                                                        "fixtures": _("No matches in the next 7 days")}.get(
                                                            self.panel, _("No matches in this round")), 0x9A9A9A)]]
        elif self.panel == "table":
            rows = []
            for pair in chunk:
                entry = [None]
                for k, r in enumerate(pair):
                    entry.extend(self.tableLine(r, k * 36))
                rows.append(entry)
        else:
            rows = [self.scoreEntry(m) for m in chunk]
        self["score_list"].setList(rows)
        self["score_tag"].setText(_(PANEL_TAGS[self.panel]))
        hint = _("GREEN next league   1 %s") % {"scores": _("table"), "table": _("fixtures"), "fixtures": _("scores")}[self.panel]
        if pages > 1:
            hint += _("   page %d/%d") % (self.score_page + 1, pages)
        self["score_page"].setText(hint)

    def nextPanelView(self):
        """Key 1: scores -> league table -> fixtures."""
        if not self.cfg.show_scores.value:
            self.showMessage(_("Scores are switched off. Turn them on in MENU"), 2500)
            return
        self.panel = PANEL_VIEWS[(PANEL_VIEWS.index(self.panel) + 1) % len(PANEL_VIEWS)]
        self.scoreTimer.stop()
        self.pageTimer.stop()
        self.score_error = None
        self.score_page = 0
        self["score_tag"].setText(_(PANEL_TAGS[self.panel]))
        self["score_list"].setList([[None, T(0, 0, 576, 72, 1, LEFT, _("Loading..."), 0x9A9A9A)]])
        self.loadScores()

    def nextScorePage(self):
        if not self.alive or len(self.panelItems()) <= SCORE_ROWS:
            return
        self.score_page += 1
        self.renderScores()
        self.pageTimer.start(8000, True)

    def nextLeague(self):
        if not self.cfg.show_scores.value:
            self.showMessage(_("Scores are switched off. Turn them on in MENU"), 2500)
            return
        if not self.store.leagues:
            return
        self.cfg.league_index.value = (self.cfg.league_index.value + 1) % len(self.store.leagues)
        self.scoreTimer.stop()
        self.pageTimer.stop()
        self.matches = []
        self.score_error = None
        self["score_title"].setText(self.league()["name"])
        self["score_list"].setList([[None, T(0, 0, 576, 72, 1, LEFT, _("Loading..."), 0x9A9A9A)]])
        self.loadScores()

    # ------------------------------------------------------------------ dialogs
    def openLibrary(self):
        if not self.clips:
            return
        from .ui_manage import LibraryScreen
        self.session.openWithCallback(self.libraryClosed, LibraryScreen, self.clips, self.index,
                                      self.tabs[self.tab][1], self.prev_visit)

    def libraryClosed(self, index=None):
        if not self.alive or index is None or not 0 <= index < len(self.clips):
            return
        if index != self.index:
            self.jump_top = False
            self.index = index
            self.updateAll()
            self.schedulePlay(50)

    def openChannels(self):
        from .ui_manage import ChannelsScreen
        self.session.openWithCallback(self.channelsClosed, ChannelsScreen, self.store, self.feed,
                                      self.sources)

    def channelsClosed(self, changed=False):
        if not self.alive or not changed:
            return
        self.buildTabs()
        self.rebuild()
        if self.clips and self.playing is None and not self.waiting:
            self.schedulePlay()
        elif not self.clips:
            self.session.nav.stopService()
            self.playing = None
        self.startRefresh()

    # ------------------------------------------------------------------ menu & updates
    def openMenu(self):
        from . import VERSION
        from .ui_update import PluginMenu
        self.session.openWithCallback(self.menuChosen, PluginMenu, VERSION, self.update_available)

    def menuChosen(self, key):
        if not self.alive or not key:
            return
        if key == "matches":
            self.openMatches()
        elif key == "settings":
            self.openSettings()
        elif key == "update":
            self.startUpdate(self.update_available)
        elif key == "test":
            from .ui_manage import DiagnoseScreen
            v = self.current()
            league = self.league()
            self.session.open(DiagnoseScreen, self.sources, v["user"] if v else "kayfa1x_2",
                              league["code"] if league else "eng.1")
        elif key == "about":
            from . import VERSION
            from .ui_update import about_text
            self.session.open(MessageBox, about_text(VERSION), MessageBox.TYPE_INFO)

    def startUpdate(self, latest=None):
        from . import VERSION
        from .ui_update import UpdateFlow
        if self.updater is None:
            self.updater = UpdateFlow(self.session, VERSION, say=self._updateSay)
        notes = self.store.extra.get("update_notes", "") if latest else ""
        self.updater.start(latest, notes)

    def _updateSay(self, text):
        if self.alive:
            self.setStatus(text)

    def autoUpdateCheck(self):
        """Once a day, in the background: is there a newer version on GitHub?"""
        from . import VERSION, updater
        if not self.cfg.update_check.value:
            return
        last = self.store.extra.get("update_checked") or 0
        known = self.store.extra.get("update_latest")
        if known and updater.is_newer(known, VERSION):
            self._updateFound(known)
        if time.time() - last < updater.CHECK_EVERY:
            return

        def work():
            try:
                latest, notes = updater.check()
            except Exception as e:
                log("update check failed:", e)
                return
            in_gui(self._updateChecked, latest, notes)
        t = threading.Thread(target=work)
        t.daemon = True
        t.start()

    def _updateChecked(self, latest, notes):
        from . import VERSION, updater
        self.store.extra.update({"update_checked": int(time.time()), "update_latest": latest,
                                 "update_notes": notes})
        self.store.save()
        if self.alive and updater.is_newer(latest, VERSION):
            self._updateFound(latest)

    def _updateFound(self, latest):
        if not self.alive:
            return
        self.update_available = latest
        self.setStatus(_("Update %s available: MENU > Update plugin") % latest)
        self["key_hint"].setText(_("OK pause   MENU: update %s available") % latest)
        self.showMessage(_("SimplyScores %s is available\nMENU > Update plugin") % latest, 6000)

    def openSettings(self):
        from .ui_manage import SettingsScreen
        self.player_at_open = (self.cfg.player.value, self.cfg.hd.value, self.cfg.source.value,
                               self.cfg.codec.value, self.cfg.audio.value)
        v = self.current()
        users = self.store.usernames()
        test_user = v["user"] if v else (users[0] if users else "kayfa1x_2")
        league = self.league()
        self.session.openWithCallback(self.settingsClosed, SettingsScreen, self.sources, test_user,
                                      league["code"] if league else "eng.1")

    def settingsClosed(self, saved=False):
        if not self.alive or not saved:
            return
        self.applyVisibility()
        if self.cfg.source.value != self.player_at_open[2]:
            self.sources.skip_until.clear()
            self.showMessage(_("Video source changed, reloading..."), 2500)
            self.startRefresh(force=True, jump_top=True)
        self.rebuild()
        if self.cfg.show_scores.value:
            if not self.matches:
                self.loadScores()
        else:
            self.scoreTimer.stop()
            self.pageTimer.stop()
        if self.cfg.codec.value != self.player_at_open[3]:
            self.sources.h264_only = False          # the user decides again
        if ((self.cfg.player.value, self.cfg.hd.value) != self.player_at_open[:2]
                or self.cfg.codec.value != self.player_at_open[3]
                or self.cfg.audio.value != self.player_at_open[4]) and self.clips:
            self.schedulePlay(100)
        self.refreshTimer.start(int(self.cfg.cache_minutes.value) * 60000, True)
