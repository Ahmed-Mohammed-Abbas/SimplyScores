# -*- coding: utf-8 -*-
"""SimplyScores - TikTok-style football highlights & live scores for Enigma2. Author: reali22."""
from Components.config import (ConfigInteger, ConfigSelection, ConfigSubsection, ConfigYesNo,
                               config)
from Plugins.Plugin import PluginDescriptor

from .i18n import _

config.plugins.simplyscores = ConfigSubsection()
_cfg = config.plugins.simplyscores
# first: the choices below are shown in this language (a change shows after a GUI restart)
_cfg.language = ConfigSelection(default="auto", choices=[
    ("auto", _("Same as the receiver")), ("en", "English"), ("ar", "العربية")])
_cfg.source = ConfigSelection(default="auto", choices=[
    ("auto", _("Automatic (TikWM, else TikTok)")),
    ("tikwm", _("TikWM only")),
    ("tiktok", _("TikTok direct only"))])
_cfg.player = ConfigSelection(default="4097", choices=[
    ("4097", "GStreamer (4097)"),
    ("5002", "ServiceApp exteplayer3 (5002)"),
    ("5001", "ServiceApp gstplayer (5001)")])
_cfg.codec = ConfigSelection(default="auto", choices=[
    ("auto", _("H.264 first, H.265 if a clip has nothing else")),
    ("h264", _("H.264 only (receivers without H.265)"))])
_cfg.audio = ConfigSelection(default="fix", choices=[
    ("fix", _("Fix TikTok's HE-AAC sound for this receiver")),
    ("convert", _("Convert the sound with ffmpeg (MP2)")),
    ("original", _("Leave the sound as it is"))])
_cfg.hd = ConfigYesNo(default=False)
_cfg.on_end = ConfigSelection(default="next", choices=[
    ("next", _("Play the next video")),
    ("loop", _("Replay it (TikTok style)")),
    ("stop", _("Stop"))])
_cfg.max_age = ConfigSelection(default="7", choices=[
    ("1", _("Last 24 hours")), ("3", _("Last 3 days")), ("7", _("Last 7 days")),
    ("14", _("Last 14 days")), ("30", _("Last 30 days")), ("0", _("Any time"))])
_cfg.per_channel = ConfigSelection(default="20", choices=[("10", "10"), ("20", "20"), ("30", "30")])
_cfg.cache_minutes = ConfigSelection(default="15", choices=[
    ("5", _("5 minutes")), ("15", _("15 minutes")), ("30", _("30 minutes")), ("60", _("1 hour"))])
_cfg.show_scores = ConfigYesNo(default=True)
_cfg.show_hashtags = ConfigYesNo(default=True)
_cfg.landscape_clean = ConfigYesNo(default=True)
_cfg.arabic_fix = ConfigYesNo(default=False)
_cfg.update_check = ConfigYesNo(default=True)
_cfg.goal_alerts = ConfigYesNo(default=True)
_cfg.dedupe = ConfigYesNo(default=True)
_cfg.skip_watched = ConfigYesNo(default=False)
_cfg.min_len = ConfigSelection(default="0", choices=[
    ("0", _("Off")), ("10", _("10 seconds")), ("20", _("20 seconds")), ("30", _("30 seconds"))])
_cfg.max_len = ConfigSelection(default="0", choices=[
    ("0", _("Off")), ("180", _("3 minutes")), ("300", _("5 minutes")), ("600", _("10 minutes"))])
_cfg.football_only = ConfigYesNo(default=False)
_cfg.league_index = ConfigInteger(default=0, limits=(0, 99))


def main(session, **kwargs):
    try:
        from .ui_feed import SimplyScoresFeed
    except Exception as e:
        import traceback
        traceback.print_exc()
        from Screens.MessageBox import MessageBox
        session.open(MessageBox, "SimplyScores could not start:\n%s" % e, MessageBox.TYPE_ERROR)
        return
    session.open(SimplyScoresFeed)


def menu_icon():
    """150x60 icon for FHD skins, 100x40 for HD skins (the plugin browser's icon box)."""
    try:
        from enigma import getDesktop
        if getDesktop(0).size().width() >= 1920:
            return "plugin_fhd.png"
    except Exception:
        pass
    return "plugin.png"


def Plugins(**kwargs):
    description = "TikTok-style football highlights & live scores, by reali22"
    return [
        PluginDescriptor(name="SimplyScores", description=description,
                         where=PluginDescriptor.WHERE_PLUGINMENU, icon=menu_icon(), fnc=main),
        PluginDescriptor(name="SimplyScores", description=description,
                         where=PluginDescriptor.WHERE_EXTENSIONSMENU, fnc=main),
    ]
