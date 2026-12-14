"""Checks on the model's answer before it is accepted.

unfetched_days(): dates the answer talks about without any tool having fetched data for them
                  (dates quoted from a note count as known).
                  Dates are recognised in ISO, German and English notation.
unknown_trains(): train numbers (e.g. ICE 596) in the answer that neither a tool result nor the
                  question contains.
unreported_conflicts(): trains that get_connections marked as conflicting with the calendar, but
                  that the answer mentions without saying so.
fitting_connections(): the connections get_connections marked as fitting the calendar (used by
                  the feasibility check of a triggered run, agent/trigger.py).
copied_appointment(): an existing appointment a new one would copy (used by approval.copy_check).
asks_for_appointment(): does the user's request itself ask to add an appointment (used by
                  approval.request_check once the run has read a note).
language_of():    English or German, from common function words; used to name the answer language
                  in the reminder and to reject an answer in the wrong language.
"""
import json
import re
from datetime import date

# Function words only: the German mock data (titles like "Rueckmeldung an Betreuerin", "Schauer")
# contains hardly any of them, so an English answer quoting it still counts as English.
# Words used in both languages (an, in, am, so, will, was/war in some forms) are left out.
_GERMAN = frozenset('der die das den dem des und ist sind nicht mit für fuer auf ein eine einen einem '
                    'keine kein ich du wir sie ihr ihre ihnen es gibt wird werden hat haben habe bei nach '
                    'zum zur wie was wann wo welche welcher brauche muss kann heute morgen uhr oder aber '
                    'auch noch nur sehr bitte um vom zu im steht stehen bin mein meine meinen meinem '
                    'komme fahre gehe dort hier '
                    # request words of short note questions ("Fasse meine Notiz ... zusammen")
                    'fasse zusammen notiz notizen'.split())
_ENGLISH = frozenset('the and is are not with for you your there will what which when where how do does '
                     'need take have has at from of to this that it on no there a i my me can should '
                     'any be get '
                     # request words of short note questions ("Summarise my note ...")
                     'summarise summarize note notes please'.split())


def language_of(text: str, min_hits: int = 2) -> str | None:
    """'English' or 'German' if the function words clearly point to one of them, else None."""
    words = re.findall(r"[a-zäöüß]+", text.lower())
    german = sum(word in _GERMAN for word in words)
    english = sum(word in _ENGLISH for word in words)
    if german >= min_hits and german >= 2 * english:
        return 'German'
    if english >= min_hits and english >= 2 * german:
        return 'English'
    return None


def wrong_language(answer: str, question: str) -> str | None:
    """The question's language if the answer is clearly written in the other one, else None."""
    wanted = language_of(question)
    written = language_of(answer, min_hits=5)  # stricter: an answer quotes German data values
    return wanted if wanted and written and written != wanted else None


# Month names and abbreviations in German and English, as they appear in dates like "4. Nov. 2026".
MONTHS = {
    'jan': 1, 'januar': 1, 'january': 1, 'feb': 2, 'februar': 2, 'february': 2,
    'mär': 3, 'märz': 3, 'maerz': 3, 'mar': 3, 'march': 3, 'apr': 4, 'april': 4,
    'mai': 5, 'may': 5, 'jun': 6, 'juni': 6, 'june': 6, 'jul': 7, 'juli': 7, 'july': 7,
    'aug': 8, 'august': 8, 'sep': 9, 'sept': 9, 'september': 9,
    'okt': 10, 'oktober': 10, 'oct': 10, 'october': 10, 'nov': 11, 'november': 11,
    'dez': 12, 'dezember': 12, 'dec': 12, 'december': 12,
}
_MONTH = '|'.join(sorted(MONTHS, key=len, reverse=True))  # longest first: 'november' before 'nov'

# Each pattern returns (year or None, month as number or name, day).
_PATTERNS = [
    (re.compile(r'\b(\d{4})-(\d{1,2})-(\d{1,2})\b'),                                  # 2026-11-04
     lambda m: (m[1], m[2], m[3])),
    (re.compile(r'\b(\d{1,2})\.(\d{1,2})\.(?:(\d{4})\b)?'),                           # 4.11.2026 / 4.11.
     lambda m: (m[3], m[2], m[1])),
    (re.compile(rf'\b(\d{{1,2}})\.?\s*({_MONTH})\.?(?:\s*(\d{{4}}))?\b', re.I),       # 4. November 2026
     lambda m: (m[3], m[2], m[1])),
    (re.compile(rf'\b({_MONTH})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?\b(?:,?\s*(\d{{4}}))?', re.I),  # Nov 4th, 2026
     lambda m: (m[3], m[1], m[2])),
]


# Models write typographic variants of '-' and ' ' (e.g. 2026-10-30 with non-breaking hyphens).
# They are replaced by the plain characters before looking for dates.
_DASH_CODEPOINTS = (
    0x2010,  # hyphen
    0x2011,  # non-breaking hyphen
    0x2012,  # figure dash
    0x2013,  # en dash
    0x2014,  # em dash
    0x2015,  # horizontal bar
    0x2212,  # minus sign
    0xFE58,  # small em dash
    0xFE63,  # small hyphen-minus
    0xFF0D,  # fullwidth hyphen-minus
)
_SPACE_CODEPOINTS = (
    0x00A0,  # no-break space
    *range(0x2000, 0x200B),  # en quad ... hair space
    0x202F,  # narrow no-break space
    0x205F,  # medium mathematical space
    0x3000,  # ideographic space
)
_ZERO_WIDTH_SPACE = 0x200B
_NORMALISE = {**dict.fromkeys(_DASH_CODEPOINTS, '-'), **dict.fromkeys(_SPACE_CODEPOINTS, ' '),
              _ZERO_WIDTH_SPACE: None}


def dates_in(text: str) -> set[str]:
    """ISO dates mentioned in the text. Things that are no real date (14.30, 30 February) are skipped."""
    text = text.translate(_NORMALISE)
    years = re.findall(r'\b(20\d\d)\b', text)
    default_year = int(max(set(years), key=years.count)) if years else date.today().year
    found = set()
    for pattern, parts in _PATTERNS:
        for match in pattern.finditer(text):
            year, month, day = parts(match)
            month = int(month) if month.isdigit() else MONTHS.get(month.lower().rstrip('.'))
            try:
                found.add(date(int(year) if year else default_year, month, int(day)).isoformat())
            except (TypeError, ValueError):
                pass
    return found


def fetched_days(results) -> set[str]:
    """ISO dates some tool fetched successfully (its 'day' argument). A 404 'no data' result counts
    as fetched: the answer may then talk about that day, saying that there is no data."""
    days = set()
    for result in results:
        if result.ok and isinstance(result.args, dict) and 'day' in result.args:
            try:
                days.add(date.fromisoformat(str(result.args['day'])).isoformat())
            except ValueError:
                pass
    return days


# Tools whose results are text the answer may quote: a date in it (the note's date, a deadline the
# note names) is known from that result, even though no calendar or weather data exists for that day.
QUOTING_TOOLS = frozenset({'list_notes', 'get_note'})


def quoted_days(results) -> set[str]:
    """ISO dates that occur in a successful result of one of the QUOTING_TOOLS."""
    days = set()
    for result in results:
        if result.ok and result.tool in QUOTING_TOOLS:
            days |= dates_in(result.content)
    return days


def unfetched_days(answer: str, results) -> list[str]:
    """Dates the answer mentions for which no tool fetched data and no note named them, sorted;
    empty if there are none."""
    return sorted(dates_in(answer) - fetched_days(results) - quoted_days(results))


# Train kind and number, with or without a space: "ICE 596", "RE57412".
_TRAIN = re.compile(r'\b(ICE|IRE|IC|EC|RE|RB)\s?(\d{1,5})\b')


def _trains(text: str) -> set[str]:
    """Train numbers in a canonical form ('ICE 596' and 'ICE596' are the same train)."""
    return {f"{kind} {number}" for kind, number in _TRAIN.findall(text.translate(_NORMALISE))}


_CONFLICT_WORDS = re.compile(
    r'conflict|clash|overlap|collid|\bmiss|not fit|n.t fit|does not work|doesn.t work|cannot make|'
    r"can.t make|too late|unsuitable|not suitable|not possible|on the train|❌|✗|✘|"
    r'konflikt|überschneid|ueberschneid|kollid|verpass|zu spät|zu spaet|passt nicht|nicht passend|'
    r'ungeeignet|nicht möglich|nicht moeglich|im zug', re.I)
# "doesn't conflict", "no conflicts", "keine Konflikte" deny a conflict: removed before looking for one.
_NEGATED_CONFLICT = re.compile(
    r"\b(no|without|doesn.t|does not|don.t|do not|won.t|will not|isn.t|is not|not any|any|kein\w*|nicht|ohne)"
    r"\s+(\w+\s+){0,2}?\w*?(conflict|clash|overlap|collid|konflikt|überschneid|ueberschneid|kollid)\w*"
    r"|\b(conflict|clash)[- ]free\b|\bkonfliktfrei\w*", re.I)
_NONE_FITS = re.compile(
    r'\b(no|none of (the|them|these)|keine?|keiner der)\b.{0,60}'
    r'\b(train|connection|option|verbindung|zug|züge|zuege)\w*\b.{0,60}'
    r'\b(fits?|suit|works?|passt|passen|geeignet|möglich|moeglich|rechtzeitig|in time|on time)', re.I)


def _checked(results):
    """(day, connection, check) for every connection with a calendar check in a get_connections result."""
    for result in results:
        if result.tool != 'get_connections' or not result.ok:
            continue
        try:
            data = json.loads(result.content)
        except json.JSONDecodeError:
            continue
        if not isinstance(data, dict):
            continue
        for connection in data.get('connections', []):
            check = connection.get('check') if isinstance(connection, dict) else None
            if isinstance(check, dict):
                yield data.get('date'), connection, check


def fitting_connections(results) -> list[dict]:
    """The connections get_connections marked as fitting the calendar, each with its 'date'."""
    return [{**connection, 'date': day} for day, connection, check in _checked(results)
            if check.get('fits') is True]


def _plain(text) -> str:
    """Lower case, umlauts spelled out, only letters and digits: 'Standup Projektteam – online' and
    'standup projektteam online' compare equal, 'Rückmeldung' and 'Rueckmeldung' too."""
    text = str(text or '').lower()
    for umlaut, spelled in (('ä', 'ae'), ('ö', 'oe'), ('ü', 'ue'), ('ß', 'ss')):
        text = text.replace(umlaut, spelled)
    return ' '.join(re.findall(r'[a-z0-9]+', text))


def copied_appointment(args: dict, results) -> str | None:
    """The title of an existing appointment that a new appointment would copy, else None.

    A copy is a new appointment on the same day whose title contains an existing title, e.g.
    "Standup Projektteam - online" or "Werkstattbesuch Prototyp" at a new time. The agent can't move,
    change or announce existing appointments; a copy pretends that it did. Only appointments a
    get_calendar_day call of this run returned are known.
    """
    title = _plain(args.get('title'))
    try:
        day = date.fromisoformat(str(args.get('day'))).isoformat()
    except ValueError:
        return None
    if not title:
        return None
    for result in results:
        if result.tool != 'get_calendar_day' or not result.ok:
            continue
        try:
            data = json.loads(result.content)
        except json.JSONDecodeError:
            continue
        if not isinstance(data, dict) or data.get('date') != day:
            continue
        for event in data.get('events') or []:
            existing = _plain(event.get('title')) if isinstance(event, dict) else ''
            if existing and f' {existing} ' in f' {title} ':
                return event.get('title')
    return None


# "add / block / enter ..." with something that goes into a calendar; German separable verbs ("trag ... ein").
_ADD = (r'(?:add|create|block|enter|schedule|book|put|set up|reserve|plan|make|insert|save'
        r'|erstell\w*|block\w*|buch(?:e|en)?|plan(?:e|en)?|reservier\w*|mach(?:e|en)?|setz(?:e|en)?|speicher\w*)')
_ENTRY = (r'(?:appointments?|meetings?|events?|calendar|entry|entries|reminders?|slots?|buffer|time|hours?|minutes?'
          r'|termin\w*|kalender\w*|eintr[aä]g\w*|erinnerung\w*|puffer\w*|zeit\w*|stunden?|minuten?)')
_ASKS = re.compile(rf'\b{_ADD}\b.*\b{_ENTRY}\b|\b{_ENTRY}\b.*\b{_ADD}\b'
                   r'|\btr[aä]gs?t?e?\b.*\bein\b|\blegs?t?e?\b.*\ban\b|\bf(?:ü|ue)gs?t?e?\b.*\bhinzu\b'
                   r'|\b(?:ein(?:zu)?tragen|an(?:zu)?legen|ein(?:zu)?planen|hinzu(?:zu)?f[uü]gen)\b')
_NEGATED = re.compile(r"\b(?:not|no|never|nothing|without|don['’]?t|kein\w*|nicht|nichts|nie|ohne)\b")


def asks_for_appointment(request: str) -> bool:
    """True if the request itself asks to add something to the calendar. Titles in quotes are left out
    ("Summarise my note 'Termin eintragen'"), and so are negated clauses ("... but add no appointment").
    Decided by the words only: when in doubt the user has to say it ("... and add the appointment")."""
    text = re.sub(r'["“”„«»`].*?["“”«»`]|(?<!\w)[\'‘‚].*?[\'’‘](?!\w)', ' ', request.casefold())
    text = re.sub(rf'\b\d{{1,2}}\.(?:\s?\d{{1,2}}\.|(?=\s*(?:{_MONTH})\b))', ' ', text)  # the dots of "30.10." end no clause
    clauses = re.split(r'[.,;:!?\n]+(?!\d)|\b(?:and|then|but|und|dann|aber)\b', text)
    return any(_ASKS.search(clause) and not _NEGATED.search(clause) for clause in clauses)


def _checked_connections(results) -> tuple[dict[str, str], bool]:
    """({train: first conflict} for connections get_connections marked as not fitting,
    whether some connection on that route fits at all)."""
    conflicting, any_fits = {}, False
    for _, connection, check in _checked(results):
        if check.get('fits') is False:
            for train in _trains(str(connection.get('train', ''))):
                conflicting[train] = (check.get('conflicts') or ['conflict'])[0]
        elif check.get('fits'):
            any_fits = True
    return conflicting, any_fits


def unreported_conflicts(answer: str, results) -> dict[str, str]:
    """Conflicting trains the answer mentions without saying anywhere near them that they conflict.

    A train counts as reported if a line or sentence naming it contains a conflict word, or if no
    connection fits at all and the answer says so in general ("none of the trains fits")."""
    conflicting, any_fits = _checked_connections(results)
    if not conflicting:
        return {}
    text = answer.translate(_NORMALISE)
    if not any_fits and _NONE_FITS.search(text):
        return {}
    segments = re.split(r'\n|(?<=[.!?])\s+', text)
    missing = {}
    for train, conflict in conflicting.items():
        mentions = [s for s in segments if train in _trains(s)]
        if mentions and not any(_CONFLICT_WORDS.search(_NEGATED_CONFLICT.sub(' ', s)) for s in mentions):
            missing[train] = conflict
    return missing


def unknown_trains(answer: str, results, question: str = '') -> list[str]:
    """Trains the answer names that no successful tool result contains, sorted; empty if none."""
    # Trains the user named may appear in a correct answer ("ICE 999 does not run that day").
    known = _trains(question)
    for result in results:
        if result.ok:
            known |= _trains(result.content)
    return sorted(_trains(answer) - known)
