---
name: spanisch-vokabeln
description: Legt Spanisch-Vokabeln als Anki-Karten an, z. B. aus einem Foto von Unterrichtsnotizen. Verwenden, wenn der Nutzer spanische Vokabeln (Foto, Liste oder Text) in Anki speichern, suchen oder korrigieren will. Benötigt den Anki-MCP-Connector (Tools add_notes, search_notes, update_note, delete_notes).
---

# Spanisch-Vokabeln in Anki

## Ziel in Anki

- Notiztyp: `Spanisch-Vokabel`
- Deck: `Spanisch::Vokabeln`
- Felder:
  - `Spanisch`: Wort oder Wendung
  - `Deutsch`: Übersetzung
  - `Info`: optional
  - `Beispiel`: optional
- Tag: das heutige Datum im Format `JJJJ-MM-TT` (z. B. `2026-11-28`). Es wird über den Parameter `tags` gesetzt.

## Ablauf

1. Lies alle Vokabeln aus dem Foto oder Text.
2. **Unleserliches oder Unklares:** Frag vorher nach und rate nicht. Das gilt für Wörter, die du nicht sicher lesen kannst, für unklare Zuordnungen und für Übersetzungen, die fehlen. Lege erst an, wenn alles geklärt ist.
3. **Substantive immer mit Artikel**, im Spanischen und im Deutschen:
   - `el perro` → `der Hund`
   - `la canción` → `das Lied`
   - `los zapatos` → `die Schuhe`
   Steht der Artikel nicht in den Notizen, ergänze ihn.
4. **Info und Beispiel sind optional.** Fülle sie nur, wenn die Notizen etwas dazu hergeben:
   - `Info`: z. B. Genus-Ausnahmen (`el agua`, f.), unregelmäßige Formen, Plural, Register (ugs.)
   - `Beispiel`: ein spanischer Beispielsatz aus den Notizen
   Sonst lass die Felder weg und erfinde nichts dazu.
5. Lege alle Vokabeln mit **einem** `add_notes`-Aufruf an.
6. Berichte danach kurz:
   - wie viele Vokabeln angelegt wurden
   - welche als Duplikate übersprungen wurden, jeweils mit der vorhandenen Übersetzung
   Meldet das Tool einen Sync-Fehler, gib ihn wörtlich weiter.

## Korrigieren und Löschen

- Finde die Vokabel zuerst mit `search_notes`, z. B. `"note:Spanisch-Vokabel" nc:*cancion*` oder `tag:2026-11-28`.
- Ändere sie dann mit `update_note`.
- Löschen nur nach ausdrücklicher Bestätigung durch den Nutzer.
