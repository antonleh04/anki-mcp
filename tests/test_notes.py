from __future__ import annotations

import pytest

from anki_mcp import notes
from anki_mcp.errors import NotFoundError, ValidationError
from anki_mcp.notes import Scope

from .conftest import FIELDS, NOTE_TYPE, N

ALL = Scope()
DECK = "Languages::Vocab"


def add(col, items, scope=ALL, **kw):
    return notes.add_notes(col, scope, NOTE_TYPE, DECK, items, **kw)


# --- note types ----------------------------------------------------------------


def test_create_note_type_with_reverse(col):
    model = col.models.by_name(NOTE_TYPE)
    assert notes.field_names(model) == FIELDS
    assert [t["name"] for t in model["tmpls"]] == ["Word → Meaning", "Meaning → Word"]


def test_create_note_type_validation(col):
    with pytest.raises(ValidationError, match="already exists"):
        notes.create_note_type(col, NOTE_TYPE, ["A", "B"])
    with pytest.raises(ValidationError, match="two fields"):
        notes.create_note_type(col, "X", ["A"])
    with pytest.raises(ValidationError, match="unique"):
        notes.create_note_type(col, "X", ["A", "a"])


def test_create_note_type_without_reverse_has_one_card(col):
    notes.create_note_type(col, "Simple", ["Q", "A"])
    res = notes.add_notes(col, ALL, "Simple", "Default", [notes.NoteInput({"Q": "q", "A": "a"})])
    assert len(col.get_note(res["added"][0]["note_id"]).cards()) == 1


def test_list_note_types_respects_scope(col):
    res = notes.list_note_types(col, ALL)
    names = [n["name"] for n in res["note_types"]]
    assert NOTE_TYPE in names and "Basic" in names
    vocab = next(n for n in res["note_types"] if n["name"] == NOTE_TYPE)
    assert vocab["fields"] == FIELDS and vocab["duplicate_check_field"] == "Word"
    assert "Default" in res["decks"]

    scoped = notes.list_note_types(col, Scope(frozenset({NOTE_TYPE})))
    assert [n["name"] for n in scoped["note_types"]] == [NOTE_TYPE]


# --- add -------------------------------------------------------------------------


def test_add_creates_cards_in_deck_with_tags(col):
    res = add(col, [N("la casa", "das Haus", "Mi casa.", tags=["extra"])], tags=["2026-11-28"])
    assert res["deck"] == DECK and res["duplicates"] == []
    note = col.get_note(res["added"][0]["note_id"])
    assert note.tags == ["2026-11-28", "extra"]
    assert len(note.cards()) == 2
    assert {col.decks.name(c.did) for c in note.cards()} == {DECK}
    assert notes.note_to_dict(col, note)["fields"]["Example"] == "Mi casa."


def test_add_skips_duplicates_from_collection_and_batch(col):
    add(col, [N("perro", "Hund")])
    res = add(col, [N("  Perro ", "Hund"), N("gato", "Katze"), N("GATO", "Kater")])
    assert [a["Word"] for a in res["added"]] == ["gato"]
    assert [d["Word"] for d in res["duplicates"]] == ["Perro", "GATO"]
    assert res["duplicates"][0]["existing_fields"]["Meaning"] == "Hund"


def test_allow_duplicates(col):
    add(col, [N("perro", "Hund")])
    res = add(col, [N("perro", "Hund")], allow_duplicates=True)
    assert len(res["added"]) == 1


def test_duplicates_are_per_note_type(col):
    notes.add_notes(col, ALL, "Basic", "Default", [notes.NoteInput({"Front": "perro", "Back": "x"})])
    assert len(add(col, [N("perro", "Hund")])["added"]) == 1


def test_accents_are_not_duplicates(col):
    assert len(add(col, [N("si", "wenn"), N("sí", "ja")])["added"]) == 2


def test_html_is_escaped_and_roundtrips(col):
    res = add(col, [N("a < b", "Zeile 1\nZeile 2")])
    note = col.get_note(res["added"][0]["note_id"])
    assert note["Word"] == "a &lt; b"
    assert note["Meaning"] == "Zeile 1<br>Zeile 2"
    assert notes.note_to_dict(col, note)["fields"]["Meaning"] == "Zeile 1\nZeile 2"
    assert add(col, [N("A < B", "x")])["duplicates"]


def test_add_validation_writes_nothing(col):
    with pytest.raises(ValidationError, match="No notes"):
        add(col, [])
    with pytest.raises(ValidationError, match="Unknown fields"):
        add(col, [N("ok", "fine"), notes.NoteInput({"Word": "x", "Nope": "y"})])
    with pytest.raises(ValidationError, match="first field"):
        add(col, [N("ok", "fine"), N("  ", "leer")])
    with pytest.raises(ValidationError, match="spaces"):
        add(col, [N("ok", "fine")], tags=["two words"])
    with pytest.raises(ValidationError, match="Deck"):
        notes.add_notes(col, ALL, NOTE_TYPE, " ", [N("ok")])
    assert notes.search_notes(col, ALL, f'"note:{NOTE_TYPE}"')["total"] == 0


def test_unknown_or_out_of_scope_note_type(col):
    with pytest.raises(NotFoundError, match="Available"):
        notes.add_notes(col, ALL, "Nope", DECK, [N("x")])
    with pytest.raises(NotFoundError):
        notes.add_notes(col, Scope(frozenset({NOTE_TYPE})), "Basic", DECK, [notes.NoteInput({"Front": "x"})])


# --- search ----------------------------------------------------------------------


def test_search_uses_anki_syntax_newest_first(col):
    add(col, [N("la canción", "das Lied"), N("el árbol", "der Baum")], tags=["2026-11-28"])
    add(col, [N("el perro", "der Hund")], tags=["2026-11-21"])

    words = lambda r: [x["fields"]["Word"] for x in r["results"]]  # noqa: E731
    assert words(notes.search_notes(col, ALL, "nc:*cancion*")) == ["la canción"]
    assert words(notes.search_notes(col, ALL, "Meaning:*baum*")) == ["el árbol"]
    assert notes.search_notes(col, ALL, "tag:2026-11-28")["total"] == 2
    res = notes.search_notes(col, ALL, f"deck:{DECK}", limit=1)
    assert res["total"] == 3 and words(res) == ["el perro"]
    assert res["results"][0]["deck"] == DECK and res["results"][0]["note_type"] == NOTE_TYPE


def test_search_scope_and_invalid_query(col):
    notes.add_notes(col, ALL, "Basic", "Default", [notes.NoteInput({"Front": "casa", "Back": "x"})])
    add(col, [N("casa", "Haus")])
    assert notes.search_notes(col, ALL, "casa")["total"] == 2
    scoped = notes.search_notes(col, Scope(frozenset({NOTE_TYPE})), "casa OR Front:casa")
    assert scoped["total"] == 1 and scoped["results"][0]["note_type"] == NOTE_TYPE
    with pytest.raises(ValidationError, match="Invalid Anki search"):
        notes.search_notes(col, ALL, '"unbalanced')


# --- update / delete --------------------------------------------------------------


def test_update_fields_and_tags(col):
    nid = add(col, [N("casa", "Haus", "Una casa.")])["added"][0]["note_id"]
    res = notes.update_note(col, ALL, nid, fields={"Meaning": "das Haus"}, tags=["fixed"])
    assert res["before"]["fields"]["Meaning"] == "Haus"
    assert res["after"]["fields"] == {"Word": "casa", "Meaning": "das Haus", "Example": "Una casa."}
    assert res["after"]["tags"] == ["fixed"]


def test_update_validation(col):
    ids = [a["note_id"] for a in add(col, [N("casa", "Haus"), N("cosa", "Sache")])["added"]]
    with pytest.raises(ValidationError, match="already exists"):
        notes.update_note(col, ALL, ids[1], fields={"Word": "Casa"})
    notes.update_note(col, ALL, ids[0], fields={"Word": "Casa"})  # own note, other spelling
    with pytest.raises(ValidationError, match="Nothing to change"):
        notes.update_note(col, ALL, ids[0])
    with pytest.raises(ValidationError, match="Unknown fields"):
        notes.update_note(col, ALL, ids[0], fields={"Nope": "x"})
    with pytest.raises(ValidationError, match="must not be empty"):
        notes.update_note(col, ALL, ids[0], fields={"Word": ""})


def test_update_and_delete_respect_scope(col):
    res = notes.add_notes(col, ALL, "Basic", "Default", [notes.NoteInput({"Front": "x", "Back": "y"})])
    nid = res["added"][0]["note_id"]
    scope = Scope(frozenset({NOTE_TYPE}))
    with pytest.raises(NotFoundError):
        notes.update_note(col, scope, nid, fields={"Back": "z"})
    with pytest.raises(NotFoundError):
        notes.update_note(col, ALL, 123, fields={"Back": "z"})
    assert notes.delete_notes(col, scope, [nid, 123]) == {"deleted": [], "not_found": [nid, 123]}
    assert col.get_note(nid)["Front"] == "x"


def test_delete(col):
    ids = [a["note_id"] for a in add(col, [N("casa", "Haus"), N("cosa", "Sache")])["added"]]
    res = notes.delete_notes(col, ALL, [ids[0], ids[0]])
    assert [d["fields"]["Word"] for d in res["deleted"]] == ["casa"]
    assert col.card_count() == 2


@pytest.mark.parametrize(
    "query",
    ["x) OR (deck:*", "x) OR (Front:*", "-x) OR (deck:Secret", ")", "deck:Secret", "note:Basic"],
)
def test_search_cannot_escape_scope(col, query):
    notes.add_notes(col, ALL, "Basic", "Secret", [notes.NoteInput({"Front": "SECRET", "Back": "pin"})])
    add(col, [N("ok", "fine")])
    try:
        res = notes.search_notes(col, Scope(frozenset({NOTE_TYPE})), query)
    except ValidationError:
        return  # invalid query is fine, as long as nothing leaks
    assert all(r["note_type"] == NOTE_TYPE for r in res["results"])
    assert res["total"] == len(res["results"])
