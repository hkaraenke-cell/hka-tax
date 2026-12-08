"""Monatliche Festschreibung des Journals (GoBD).

Wer einen Monat festschreibt, sperrt alle Buchungen bis einschließlich dieses Monats endgültig:
- Journalbuchungen lassen sich nie ändern oder löschen (gilt immer, nicht erst nach der Festschreibung).
- In einen festgeschriebenen Monat kann nichts mehr gebucht werden.
- Die Festschreibung selbst kann nicht zurückgenommen werden.

Durchgesetzt wird das in der Datenbank selbst (SQLite-Trigger), nicht nur in der Oberfläche.
Zusätzlich wird bei jeder Festschreibung eine Prüfsumme (SHA-256) über alle bis dahin
festgeschriebenen Buchungen gespeichert. Wird die Datei außerhalb des Programms verändert,
zeigt die Seite „Festschreibung“ das an.

Korrekturen nach der Festschreibung: Storno und Neubuchung landen im ersten offenen Monat
(Buchungsdatum = heute), das Belegdatum bleibt unverändert sichtbar.

ANNAHMEN:
- Festgeschrieben wird immer „bis einschließlich Monat X“ (wie bei DATEV), keine Lücken.
- Der laufende Monat und künftige Monate können nicht festgeschrieben werden.
- Offene Vorschläge mit Belegdatum im Monat blockieren die Festschreibung (erst freigeben oder ablehnen).
"""

import hashlib
import sqlite3
from datetime import date

from .buchhaltung import Fehler

MONATE = ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August",
          "September", "Oktober", "November", "Dezember"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS festschreibungen (
    id            INTEGER PRIMARY KEY,
    bis_monat     TEXT NOT NULL UNIQUE,          -- yyyy-mm, einschließlich
    zeitpunkt     TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    anzahl        INTEGER NOT NULL,              -- Buchungszeilen bis einschließlich bis_monat
    pruefsumme    TEXT NOT NULL
);

-- Journal: nie ändern, nie löschen (Korrektur nur per Storno).
CREATE TRIGGER IF NOT EXISTS buchungen_nicht_aendern BEFORE UPDATE ON buchungen
BEGIN SELECT RAISE(ABORT, 'Journalbuchungen können nicht geändert werden. Bitte stornieren.'); END;
CREATE TRIGGER IF NOT EXISTS buchungen_nicht_loeschen BEFORE DELETE ON buchungen
BEGIN SELECT RAISE(ABORT, 'Journalbuchungen können nicht gelöscht werden. Bitte stornieren.'); END;

-- Nichts mehr in festgeschriebene Monate buchen.
CREATE TRIGGER IF NOT EXISTS buchungen_festgeschrieben BEFORE INSERT ON buchungen
WHEN substr(NEW.datum, 1, 7) <= (SELECT MAX(bis_monat) FROM festschreibungen)
BEGIN SELECT RAISE(ABORT, 'Dieser Monat ist festgeschrieben, dort kann nicht mehr gebucht werden.'); END;

-- Die Festschreibung ist endgültig.
CREATE TRIGGER IF NOT EXISTS festschreibung_nicht_aendern BEFORE UPDATE ON festschreibungen
BEGIN SELECT RAISE(ABORT, 'Eine Festschreibung kann nicht geändert werden.'); END;
CREATE TRIGGER IF NOT EXISTS festschreibung_nicht_loeschen BEFORE DELETE ON festschreibungen
BEGIN SELECT RAISE(ABORT, 'Eine Festschreibung kann nicht zurückgenommen werden.'); END;

-- Gebuchte Vorschläge und ihre Belege bleiben erhalten (Belegfunktion).
CREATE TRIGGER IF NOT EXISTS vorschlag_gebucht_nicht_loeschen BEFORE DELETE ON vorschlaege
WHEN OLD.status = 'freigegeben'
BEGIN SELECT RAISE(ABORT, 'Ein gebuchter Vorschlag kann nicht gelöscht werden.'); END;
CREATE TRIGGER IF NOT EXISTS beleg_gebucht_nicht_loeschen BEFORE DELETE ON belege
WHEN EXISTS (SELECT 1 FROM vorschlaege WHERE beleg_id = OLD.id AND status = 'freigegeben')
BEGIN SELECT RAISE(ABORT, 'Ein gebuchter Beleg kann nicht gelöscht werden.'); END;
CREATE TRIGGER IF NOT EXISTS beleg_gebucht_nicht_aendern
BEFORE UPDATE OF belegnr, datum, art, partner, brutto_cent ON belege
WHEN EXISTS (SELECT 1 FROM vorschlaege WHERE beleg_id = OLD.id AND status = 'freigegeben')
BEGIN SELECT RAISE(ABORT, 'Ein gebuchter Beleg kann nicht geändert werden. Bitte erst stornieren.'); END;
"""


def einrichten(con: sqlite3.Connection) -> None:
    con.executescript(SCHEMA)


def monat_name(ym: str) -> str:
    return f"{MONATE[int(ym[5:7]) - 1]} {ym[:4]}" if ym else ""


def _vormonat(heute: date) -> str:
    return f"{heute.year - 1}-12" if heute.month == 1 else f"{heute.year}-{heute.month - 1:02d}"


def _naechster(ym: str) -> str:
    j, m = int(ym[:4]), int(ym[5:7])
    return f"{j + 1}-01" if m == 12 else f"{j}-{m + 1:02d}"


def festgeschrieben_bis(con: sqlite3.Connection) -> str:
    """Letzter festgeschriebener Monat (yyyy-mm) oder ''."""
    return con.execute("SELECT COALESCE(MAX(bis_monat), '') FROM festschreibungen").fetchone()[0]


def ist_festgeschrieben(con: sqlite3.Connection, datum: str) -> bool:
    bis = festgeschrieben_bis(con)
    return bool(bis) and datum[:7] <= bis


def buchungsdatum(con: sqlite3.Connection, belegdatum: str, heute: date | None = None) -> str:
    """Datum, mit dem gebucht wird: Belegdatum, oder heute, wenn dessen Monat festgeschrieben ist."""
    if not ist_festgeschrieben(con, belegdatum):
        return belegdatum
    return (heute or date.today()).isoformat()


def pruefsumme(con: sqlite3.Connection, bis_monat: str) -> tuple[int, str]:
    """(Anzahl Zeilen, SHA-256) über alle Buchungszeilen bis einschließlich bis_monat."""
    h = hashlib.sha256()
    n = 0
    for r in con.execute(
            "SELECT id, buchungsnr, vorschlag_id, datum, belegnr, konto, soll_cent, haben_cent, text, storno_zu"
            " FROM buchungen WHERE substr(datum, 1, 7) <= ? ORDER BY id", (bis_monat,)):
        h.update(("\x1f".join("" if v is None else str(v) for v in r) + "\x1e").encode())
        n += 1
    return n, h.hexdigest()


def moegliche_monate(con: sqlite3.Connection, heute: date | None = None) -> list[str]:
    """Monate, die als nächstes festgeschrieben werden können (bis einschließlich Vormonat), neueste zuerst."""
    heute = heute or date.today()
    letzter = _vormonat(heute)
    bis = festgeschrieben_bis(con)
    erster = con.execute(
        "SELECT MIN(m) FROM (SELECT MIN(substr(datum, 1, 7)) AS m FROM buchungen"
        " UNION ALL SELECT MIN(substr(datum, 1, 7)) FROM belege)").fetchone()[0] or letzter
    start = _naechster(bis) if bis else min(erster, letzter)
    monate, m = [], start
    while m <= letzter:
        monate.append(m)
        m = _naechster(m)
    return list(reversed(monate))


def offene_bis(con: sqlite3.Connection, bis_monat: str) -> list[dict]:
    """Offene Vorschläge mit Belegdatum bis einschließlich bis_monat (blockieren die Festschreibung)."""
    return [dict(r) for r in con.execute(
        "SELECT v.id, b.datum, b.belegnr, b.partner, b.brutto_cent FROM vorschlaege v"
        " JOIN belege b ON b.id = v.beleg_id"
        " WHERE v.status = 'offen' AND substr(b.datum, 1, 7) <= ? ORDER BY b.datum", (bis_monat,))]


def vorschau(con: sqlite3.Connection, bis_monat: str) -> dict:
    bis = festgeschrieben_bis(con)
    von = _naechster(bis) if bis else "0000-00"
    buchungen = con.execute(
        "SELECT COUNT(DISTINCT buchungsnr) FROM buchungen WHERE substr(datum, 1, 7) BETWEEN ? AND ?",
        (von, bis_monat)).fetchone()[0]
    return {"monat": bis_monat, "name": monat_name(bis_monat), "buchungen": buchungen,
            "offen": offene_bis(con, bis_monat)}


def festschreiben(con: sqlite3.Connection, bis_monat: str, heute: date | None = None) -> dict:
    """Schreibt alle Monate bis einschließlich bis_monat endgültig fest. Nicht umkehrbar."""
    if bis_monat not in moegliche_monate(con, heute):
        bis = festgeschrieben_bis(con)
        if bis and bis_monat <= bis:
            raise Fehler(f"{monat_name(bis_monat)} ist bereits festgeschrieben.")
        raise Fehler("Festschreiben geht nur für abgelaufene Monate (spätestens bis zum Vormonat).")
    offen = offene_bis(con, bis_monat)
    if offen:
        raise Fehler(f"Bis {monat_name(bis_monat)} warten noch {len(offen)} Vorschlag/Vorschläge unter "
                     "„Prüfen & freigeben“. Bitte erst freigeben oder ablehnen, dann festschreiben.")
    anzahl, summe = pruefsumme(con, bis_monat)
    con.execute("INSERT INTO festschreibungen (bis_monat, anzahl, pruefsumme) VALUES (?,?,?)",
                (bis_monat, anzahl, summe))
    return {"monat": bis_monat, "anzahl": anzahl, "pruefsumme": summe}


def protokoll(con: sqlite3.Connection) -> list[dict]:
    """Alle Festschreibungen, neueste zuerst, mit Kontrolle der Prüfsumme."""
    erg = []
    for r in con.execute("SELECT * FROM festschreibungen ORDER BY bis_monat DESC"):
        d = dict(r)
        anzahl, summe = pruefsumme(con, r["bis_monat"])
        d["name"] = monat_name(r["bis_monat"])
        d["unveraendert"] = anzahl == r["anzahl"] and summe == r["pruefsumme"]
        erg.append(d)
    return erg
