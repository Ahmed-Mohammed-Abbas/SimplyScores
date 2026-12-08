# -*- coding: utf-8 -*-
"""Finding the clips of one match: captions and hashtags that name both teams.

Captions come in English, Arabic, Spanish, French... ESPN gives the English team
names, so big clubs also have a list of other spellings (Arabic first of all).
"""
import re
import unicodedata

# Other names of well-known teams. Each entry: names ESPN may use (English),
# then the other spellings fans write. All are compared after normalize().
ALIASES = [
    (("real madrid",), ("ريال مدريد", "الريال", "الملكي", "realmadrid")),
    (("barcelona", "fc barcelona"), ("برشلونة", "البارسا", "برشلونه", "barca", "fcbarcelona")),
    (("atletico madrid", "atletico", "atletico de madrid", "atlético madrid"),
     ("اتلتيكو مدريد", "اتلتيكو", "atleti", "atleticodemadrid")),
    (("manchester united", "man united", "man utd"), ("مانشستر يونايتد", "اليونايتد", "manutd", "manchesterunited")),
    (("manchester city", "man city"), ("مانشستر سيتي", "السيتي", "mancity", "manchestercity")),
    (("liverpool",), ("ليفربول", "lfc")),
    (("arsenal",), ("ارسنال", "الارسنال", "الغانرز")),
    (("chelsea",), ("تشيلسي", "تشلسي")),
    (("tottenham hotspur", "tottenham", "spurs"), ("توتنهام", "توتنام")),
    (("newcastle united", "newcastle"), ("نيوكاسل",)),
    (("aston villa",), ("استون فيلا", "astonvilla")),
    (("bayern munich", "bayern", "fc bayern munchen", "bayern munchen"),
     ("بايرن ميونخ", "بايرن ميونيخ", "البايرن", "fcbayern")),
    (("borussia dortmund", "dortmund"), ("دورتموند", "بوروسيا دورتموند", "bvb")),
    (("bayer leverkusen", "leverkusen"), ("ليفركوزن", "باير ليفركوزن")),
    (("paris saint germain", "psg", "paris sg"), ("باريس سان جيرمان", "باريس", "psg")),
    (("marseille", "olympique de marseille"), ("مارسيليا",)),
    (("monaco", "as monaco"), ("موناكو",)),
    (("juventus",), ("يوفنتوس", "اليوفي", "juve")),
    (("internazionale", "inter milan", "inter"), ("انتر ميلان", "الانتر", "انتر", "intermilan")),
    (("ac milan", "milan"), ("ميلان", "acmilan")),
    (("napoli",), ("نابولي",)),
    (("as roma", "roma"), ("روما",)),
    (("lazio",), ("لاتسيو",)),
    (("atalanta",), ("اتالانتا",)),
    (("sevilla",), ("اشبيلية", "اشبيليه")),
    (("real betis", "betis"), ("ريال بيتيس", "بيتيس")),
    (("villarreal",), ("فياريال",)),
    (("real sociedad",), ("ريال سوسيداد", "سوسيداد")),
    (("athletic club", "athletic bilbao"), ("اتلتيك بلباو", "بلباو")),
    (("benfica",), ("بنفيكا",)),
    (("porto", "fc porto"), ("بورتو",)),
    (("sporting cp", "sporting"), ("سبورتنج", "سبورتينغ")),
    (("ajax",), ("اياكس",)),
    (("psv eindhoven", "psv"), ("ايندهوفن",)),
    (("galatasaray",), ("جالطة سراي", "غلطة سراي", "غلطه سراي")),
    (("fenerbahce",), ("فنربخشة", "فنربخشه")),
    (("celtic",), ("سلتيك",)),
    (("club brugge",), ("كلوب بروج", "بروج")),
    (("al hilal",), ("الهلال",)),
    (("al nassr",), ("النصر",)),
    (("al ittihad",), ("الاتحاد",)),
    (("al ahli",), ("الاهلي",)),
]

# words that name no team on their own
WEAK = {"fc", "cf", "sc", "ac", "as", "club", "united", "city", "real", "sporting club", "the", "de",
        "athletic", "olympique", "saint", "st", "sport", "vs", "v"}

_ARABIC_DIACRITICS = re.compile("[ؐ-ًؚ-ٰٟۖ-ۭـ]")


def normalize(text):
    """Lower case, no accents or Arabic vowel marks, one spelling of alef/yaa/taa marbuta,
    everything else that isn't a letter or digit turned into spaces."""
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = _ARABIC_DIACRITICS.sub("", text.lower())
    text = (text.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا").replace("ٱ", "ا")
            .replace("ى", "ي").replace("ة", "ه").replace("ß", "ss"))
    text = re.sub(r"[^\w]+", " ", text, flags=re.UNICODE).replace("_", " ")
    return " ".join(text.split())


def team_keys(names):
    """(phrases, hashtags, abbreviations) that point to this team in a caption."""
    phrases, tags, abbrevs = set(), set(), set()
    plain = [normalize(n) for n in names if n]
    for name, original in zip(plain, [n for n in names if n]):
        if re.match(r"^[A-Z0-9]{2,4}$", original.strip()):
            abbrevs.add(original.strip())            # "RMA", "BAR": only as capitals
            continue
        if name and name not in WEAK and len(name) >= 3:
            phrases.add(name)
            tags.add(name.replace(" ", ""))
    for english, others in ALIASES:
        eng = [normalize(e) for e in english]
        if any(p in eng for p in plain):
            for alias in list(eng) + [normalize(o) for o in others]:
                if alias and alias not in WEAK:
                    phrases.add(alias)
                    tags.add(alias.replace(" ", ""))
    # "Real Madrid" also as "#RealMadrid", "Man City" as "#ManCity"
    return phrases, set(t for t in tags if len(t) >= 4), abbrevs


_PREFIXES = ("و", "ب", "ل", "ف", "ك")


def _variants(text):
    """The normalized caption, and the same with Arabic one-letter prefixes taken off
    ("وبرشلونه" = "and Barcelona" -> "برشلونه")."""
    words = text.split()
    bare = [w[1:] if len(w) > 3 and w[0] in _PREFIXES else w for w in words]
    return [" %s " % " ".join(words), " %s " % " ".join(bare)]


def mentions(caption, keys):
    """Does the caption name the team?"""
    phrases, tags, abbrevs = keys
    texts = _variants(normalize(caption))
    if any(" %s " % p in t for p in phrases for t in texts):
        return True
    words = set(texts[0].split()) | set(texts[1].split())
    if words & tags:
        return True
    if abbrevs and any(re.search(r"(?<![A-Za-z])%s(?![A-Za-z])" % re.escape(a), caption or "") for a in abbrevs):
        return True
    return False


def clip_text(video):
    return " ".join([video.get("desc") or "", " ".join("#" + t for t in video.get("tags") or []),
                     video.get("title") or ""])


BEFORE = 2 * 3600          # summaries come after kick-off (a little slack for clock errors)
BOTH_AFTER = 5 * 86400     # clips naming both teams: up to 5 days after
ONE_AFTER = 36 * 3600      # clips naming one team: only right after the match


def match_clips(videos, match):
    """The clips of one match, newest first, so live goals and fresh summaries lead.
    Clips naming both teams count for 5 days after kick-off; clips naming only one team
    for 36 hours (they are about the match only right after it)."""
    home = team_keys(match.get("home_names") or [match.get("home", "")])
    away = team_keys(match.get("away_names") or [match.get("away", "")])
    kickoff = match.get("kickoff") or 0
    both, one = [], []
    for v in videos:
        created = v.get("created", 0)
        if kickoff and not (kickoff - BEFORE <= created <= kickoff + BOTH_AFTER):
            continue
        text = clip_text(v)
        h, a = mentions(text, home), mentions(text, away)
        if h and a:
            both.append(v)
        elif (h or a) and (not kickoff or created <= kickoff + ONE_AFTER):
            one.append(v)
    # newest first; at the same upload time a clip naming both teams goes first
    return sorted(both + one, key=lambda v: (v.get("created", 0), v in both, v.get("id", "")), reverse=True)


def title(match):
    if match.get("state") in ("in", "post") and match.get("hs") != "":
        return "%s %s-%s %s" % (match["home"], match["hs"], match["as"], match["away"])
    return "%s v %s" % (match["home"], match["away"])
