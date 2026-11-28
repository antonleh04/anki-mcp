"""Note operations on an open Anki collection (no syncing, no locking).

Values coming from / going to the MCP client are plain text. They are HTML-escaped
when written into Anki fields and converted back to plain text when read.
"""

from __future__ import annotations

import html
import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass, field

from anki.collection import Collection
from anki.errors import SearchError
from anki.models import NotetypeDict
from anki.notes import Note, NoteId

from .errors import NotFoundError, ValidationError

MAX_LIMIT = 200


# --- text helpers --------------------------------------------------------------


def to_field(text: str) -> str:
    """Plain text -> Anki field HTML."""
    return html.escape(text.strip(), quote=False).replace("\n", "<br>")


def from_field(value: str) -> str:
    """Anki field HTML -> plain text."""
    value = re.sub(r"(?i)<br\s*/?>|</div>\s*<div[^>]*>", "\n", value)
    value = re.sub(r"(?s)<!--.*?-->|<[^>]+>", "", value)
    return html.unescape(value).replace("\xa0", " ").strip()


def dup_key(text: str) -> str:
    """Duplicate-check key for plain text: case and whitespace insensitive, accents matter."""
    return " ".join(unicodedata.normalize("NFC", text).casefold().split())


def field_key(value: str) -> str:
    """Like dup_key, but for a stored Anki field (HTML)."""
    return dup_key(from_field(value))


def search_quote(term: str) -> str:
    """Quote a value for use in an Anki search ("note:<name>")."""
    escaped = term.replace("\\", "\\\\").replace('"', '\\"').replace("*", "\\*").replace("_", "\\_")
    return f'"{escaped}"'


# --- scope ---------------------------------------------------------------------


@dataclass(frozen=True)
class Scope:
    """Optional restriction of all tools to a set of note types (ANKI_ALLOWED_NOTE_TYPES)."""

    allowed_note_types: frozenset[str] | None = None

    def allows(self, note_type: str) -> bool:
        return self.allowed_note_types is None or note_type in self.allowed_note_types

    def search_clause(self) -> str:
        if self.allowed_note_types is None:
            return ""
        terms = " OR ".join(search_quote(f"note:{n}") for n in sorted(self.allowed_note_types))
        return f"({terms})"


# --- note types ----------------------------------------------------------------


def field_names(model: NotetypeDict) -> list[str]:
    return [f["name"] for f in model["flds"]]


def get_note_type(col: Collection, scope: Scope, name: str) -> NotetypeDict:
    model = col.models.by_name(name) if scope.allows(name) else None
    if model is None:
        available = [m.name for m in col.models.all_names_and_ids() if scope.allows(m.name)]
        raise NotFoundError(f"Note type '{name}' not found. Available note types: {available}")
    return model


def list_note_types(col: Collection, scope: Scope) -> dict:
    note_types = []
    for entry in col.models.all_names_and_ids():
        if not scope.allows(entry.name):
            continue
        model = col.models.get(entry.id)
        names = field_names(model)
        note_types.append(
            {
                "name": entry.name,
                "fields": names,
                "duplicate_check_field": names[0],
                "card_templates": [t["name"] for t in model["tmpls"]],
            }
        )
    decks = sorted(d.name for d in col.decks.all_names_and_ids(include_filtered=False))
    return {"note_types": note_types, "decks": decks}


def create_note_type(col: Collection, name: str, fields: list[str], reverse: bool = False) -> NotetypeDict:
    """Create a simple note type: card 1 asks field 1, the back shows all other fields.
    With reverse=True a second card asks field 2 and shows field 1 plus the rest."""
    fields = [f.strip() for f in fields if f.strip()]
    if not name.strip():
        raise ValidationError("Note type name must not be empty.")
    if len(fields) < 2:
        raise ValidationError("A note type needs at least two fields.")
    if len({f.casefold() for f in fields}) != len(fields):
        raise ValidationError("Field names must be unique.")
    if col.models.by_name(name) is not None:
        raise ValidationError(f"Note type '{name}' already exists.")

    mm = col.models
    model = mm.new(name)
    for f in fields:
        mm.add_field(model, mm.new_field(f))

    def back(answer: str, rest: list[str]) -> str:
        extras = "".join(f"{{{{#{f}}}}}<div class=extra>{{{{{f}}}}}</div>{{{{/{f}}}}}" for f in rest)
        return f"{{{{FrontSide}}}}<hr id=answer>{{{{{answer}}}}}{extras}"

    first, second, rest = fields[0], fields[1], fields[2:]
    cards = [(f"{first} → {second}", f"{{{{{first}}}}}", back(second, rest))]
    if reverse:
        cards.append((f"{second} → {first}", f"{{{{{second}}}}}", back(first, rest)))
    for tname, qfmt, afmt in cards:
        tmpl = mm.new_template(tname)
        tmpl["qfmt"], tmpl["afmt"] = qfmt, afmt
        mm.add_template(model, tmpl)
    model["css"] = (
        ".card { font-family: system-ui, sans-serif; font-size: 24px; text-align: center; }\n"
        ".extra { font-size: 18px; color: #777; margin-top: 12px; }\n"
    )
    mm.add_dict(model)
    created = mm.by_name(name)
    assert created is not None
    return created


# --- notes ---------------------------------------------------------------------


@dataclass
class NoteInput:
    fields: dict[str, str]
    tags: list[str] = field(default_factory=list)


def validate_tags(tags: Iterable[str]) -> list[str]:
    out = []
    for tag in tags:
        tag = tag.strip()
        if not tag:
            continue
        if any(c.isspace() for c in tag):
            raise ValidationError(f"Tags must not contain spaces: '{tag}' (use '_' or '::' instead).")
        out.append(tag)
    return list(dict.fromkeys(out))


def _check_fields(model: NotetypeDict, values: dict[str, str]) -> None:
    names = field_names(model)
    unknown = [k for k in values if k not in names]
    if unknown:
        raise ValidationError(f"Unknown fields {unknown} for note type '{model['name']}'. Valid fields: {names}")


def note_to_dict(col: Collection, note: Note) -> dict:
    model = note.note_type()
    cards = note.cards()
    return {
        "note_id": int(note.id),
        "note_type": model["name"],
        "deck": col.decks.name(cards[0].did) if cards else None,
        "fields": {name: from_field(value) for name, value in note.items()},
        "tags": list(note.tags),
    }


def _first_field_index(col: Collection, model: NotetypeDict) -> dict[str, Note]:
    index: dict[str, Note] = {}
    first = field_names(model)[0]
    for nid in col.find_notes(search_quote(f"note:{model['name']}")):
        note = col.get_note(nid)
        index.setdefault(field_key(note[first]), note)
    return index


def _scoped_note(col: Collection, scope: Scope, note_id: int) -> Note | None:
    try:
        note = col.get_note(NoteId(note_id))
    except Exception:
        return None
    return note if scope.allows(note.note_type()["name"]) else None


def add_notes(
    col: Collection,
    scope: Scope,
    note_type: str,
    deck: str,
    notes: list[NoteInput],
    tags: list[str] | None = None,
    allow_duplicates: bool = False,
) -> dict:
    if not notes:
        raise ValidationError("No notes given.")
    if not deck.strip():
        raise ValidationError("Deck name must not be empty.")
    model = get_note_type(col, scope, note_type)
    first = field_names(model)[0]
    common_tags = validate_tags(tags or [])

    # validate everything before writing anything
    prepared = []
    for i, item in enumerate(notes, 1):
        _check_fields(model, item.fields)
        if not item.fields.get(first, "").strip():
            raise ValidationError(f"Note {i}: the first field '{first}' must not be empty.")
        prepared.append((item, validate_tags([*common_tags, *item.tags])))

    deck_id = col.decks.id(deck.strip(), create=True)
    existing = {} if allow_duplicates else _first_field_index(col, model)

    added, duplicates = [], []
    for item, note_tags in prepared:
        key = dup_key(item.fields[first])
        if not allow_duplicates and key in existing:
            other = existing[key]
            duplicates.append(
                {
                    first: item.fields[first].strip(),
                    "existing_note_id": int(other.id),
                    "existing_fields": {k: from_field(v) for k, v in other.items()},
                }
            )
            continue
        note = col.new_note(model)
        for name, value in item.fields.items():
            note[name] = to_field(value)
        note.tags = note_tags
        col.add_note(note, deck_id)
        if not allow_duplicates:
            existing[key] = note
        added.append({"note_id": int(note.id), first: item.fields[first].strip()})

    return {"note_type": model["name"], "deck": deck.strip(), "added": added, "duplicates": duplicates}


def search_notes(col: Collection, scope: Scope, query: str, limit: int = 20) -> dict:
    limit = max(1, min(limit, MAX_LIMIT))
    try:
        ids = col.find_notes(query.strip())
    except SearchError as e:
        raise ValidationError(f"Invalid Anki search '{query}': {e}") from e
    # Apply the scope as a separate filter. Joining it into the query string would let a
    # crafted query (e.g. "x) OR (deck:*") break out of it.
    if scope.allowed_note_types is not None:
        allowed = set(col.find_notes(scope.search_clause()))
        ids = [i for i in ids if i in allowed]
    ids = sorted(ids, reverse=True)  # newest first
    return {
        "total": len(ids),
        "results": [note_to_dict(col, col.get_note(nid)) for nid in ids[:limit]],
    }


def update_note(
    col: Collection,
    scope: Scope,
    note_id: int,
    fields: dict[str, str] | None = None,
    tags: list[str] | None = None,
) -> dict:
    note = _scoped_note(col, scope, note_id)
    if note is None:
        raise NotFoundError(f"No note with note_id {note_id}.")
    if not fields and tags is None:
        raise ValidationError("Nothing to change: give 'fields' and/or 'tags'.")
    model = note.note_type()
    fields = fields or {}
    _check_fields(model, fields)
    first = field_names(model)[0]

    if first in fields:
        new_first = fields[first]
        if not new_first.strip():
            raise ValidationError(f"The first field '{first}' must not be empty.")
        if dup_key(new_first) != field_key(note[first]):
            other = _first_field_index(col, model).get(dup_key(new_first))
            if other is not None and other.id != note.id:
                raise ValidationError(
                    f"'{new_first.strip()}' already exists (note_id {int(other.id)})."
                )

    before = note_to_dict(col, note)
    for name, value in fields.items():
        note[name] = to_field(value)
    if tags is not None:
        note.tags = validate_tags(tags)
    col.update_note(note)
    return {"before": before, "after": note_to_dict(col, col.get_note(note.id))}


def delete_notes(col: Collection, scope: Scope, note_ids: list[int]) -> dict:
    if not note_ids:
        raise ValidationError("No note_ids given.")
    deleted, not_found = [], []
    for nid in dict.fromkeys(note_ids):
        note = _scoped_note(col, scope, nid)
        if note is None:
            not_found.append(nid)
        else:
            deleted.append(note_to_dict(col, note))
    if deleted:
        col.remove_notes([NoteId(d["note_id"]) for d in deleted])
    return {"deleted": deleted, "not_found": not_found}
