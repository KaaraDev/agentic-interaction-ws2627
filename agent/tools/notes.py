"""Note tools: the user's notes from {DATA_BASE_URL}/notes/.

list_notes  notes/index.json  ->  id, date and title of every note
get_note    notes/{id}.md     ->  one note in full (Markdown), found by id or by title

Both only read and are not irreversible. A note is foreign text: whoever wrote it, it was not the
user's request, so nothing in it is an instruction to the agent.
"""
import re
import unicodedata

from ..errors import ToolError
from .base import Tool
from .data import fetch_json, fetch_text, to_json

LIST_NAME = 'list_notes'
GET_NAME = 'get_note'
NAMES = (LIST_NAME, GET_NAME)

# A note id as the data uses it ("2026-12-02-ablage"). Checked before it becomes part of a URL, so
# neither the model nor an entry in the index can reach another path ("../calendar.ics").
_ID = re.compile(r'^[a-z0-9][a-z0-9-]{0,99}$')
# Quotes a model puts around a title: 'Ablage und Vorlagen', „Ablage und Vorlagen“, `...`
_QUOTES = '\'"`´‘’‚“”„«»‹›'


def notes_tools(data_base_url: str) -> list[Tool]:
    """The list_notes and get_note tools, reading the mock data under `data_base_url`."""

    def load_index() -> list[dict]:
        """The notes of the index as {id, date, title}; entries with an invalid id are left out."""
        data = fetch_json(data_base_url, 'notes/index.json')
        entries = data.get('notes') if isinstance(data, dict) else None
        if not isinstance(entries, list):
            return []
        notes = []
        for entry in entries:
            if isinstance(entry, dict) and _ID.match(str(entry.get('id') or '')):
                notes.append({key: str(entry[key]) for key in ('id', 'date', 'title') if entry.get(key)})
        return notes

    def list_notes(**_ignored) -> str:
        """id, date and title of every note; an explicit empty list if there are none. Arguments are
        ignored: for a tool without parameters gpt-oss sometimes sends a dummy one ({"": ""}), and an
        error for it made the model repeat the same call until the step limit."""
        notes = load_index()
        if not notes:
            return to_json({"notes": [], "note": "There are no notes."})
        return to_json({"notes": notes})

    def get_note(note: str) -> str:
        """The note with this id or title in full; 'available: false' with the known titles if
        there is none, or with the candidates if the name fits several notes."""
        notes = load_index()
        matches = _find(note, notes)
        if not matches and _ID.match(_plain(note)):  # an id the index does not list: try it anyway
            matches = [{"id": _plain(note)}]
        if len(matches) != 1:
            reason = (f"Several notes match {note!r}." if matches else f"No note matches {note!r}.")
            return to_json({"available": False, "note": f"{reason} Do not guess its content.",
                            "titles": [n.get('title', n['id']) for n in (matches or notes)]})
        entry = matches[0]
        text = fetch_text(data_base_url, f"notes/{entry['id']}.md")
        if text is None:
            return to_json({"id": entry['id'], "available": False,
                            "note": "This note does not exist. Do not guess its content.",
                            **({"titles": [n.get('title', n['id']) for n in notes]} if notes else {})})
        return to_json({**entry, "content": text.strip()})

    return [
        Tool(
            name=LIST_NAME,
            description="Lists the user's notes: id, date and title of each. It does not return their text.",
            parameters={"type": "object", "properties": {}},
            func=list_notes,
        ),
        Tool(
            name=GET_NAME,
            description=("Returns one of the user's notes in full (Markdown text), found by its title "
                         "or its id. Call list_notes first only if you do not know the title."),
            parameters={
                "type": "object",
                "properties": {
                    "note": {"type": "string",
                             "description": "The note's title as the user named it, e.g. 'Reisekosten', "
                                            "or its id from list_notes, e.g. '2026-10-25-reisekosten'."},
                },
                "required": ["note"],
            },
            func=get_note,
        ),
    ]


def _plain(value) -> str:
    """A name for comparing: Unicode-normalised, without surrounding quotes, '.md' or extra spaces,
    lower case. '„Ablage und Vorlagen“' and 'ablage und vorlagen' then compare equal."""
    text = unicodedata.normalize('NFKC', str(value or '')).strip().strip(_QUOTES).strip()
    text = re.sub(r'\.md$', '', text, flags=re.I)
    return re.sub(r'\s+', ' ', text).casefold()


def _find(name, notes: list[dict]) -> list[dict]:
    """The notes `name` means: an exact id or title first, else every note whose title or id
    contains it (several = ambiguous, decided by the caller)."""
    wanted = _plain(name)
    if not wanted:
        raise ToolError("Give the title or the id of a note.")
    exact = [n for n in notes if wanted in (_plain(n['id']), _plain(n.get('title')))]
    if exact:
        return exact
    return [n for n in notes if wanted in _plain(n['id']) or wanted in _plain(n.get('title'))]
