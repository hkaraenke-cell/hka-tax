"""SQLite-Datenbank. Eine Datei, keine Server-Installation nötig."""

import os
import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS belege (
    id            INTEGER PRIMARY KEY,
    belegnr       TEXT NOT NULL,
    datum         TEXT NOT NULL,               -- ISO yyyy-mm-dd
    art           TEXT NOT NULL CHECK (art IN ('eingang','ausgang')),
    partner       TEXT NOT NULL,
    beschreibung  TEXT NOT NULL DEFAULT '',
    brutto_cent   INTEGER NOT NULL CHECK (brutto_cent > 0),
    zahlungsart   TEXT NOT NULL CHECK (zahlungsart IN ('offen','bank','kasse')),
    datei         TEXT,
    erstellt_am   TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS vorschlaege (
    id            INTEGER PRIMARY KEY,
    beleg_id      INTEGER NOT NULL REFERENCES belege(id),
    soll          TEXT NOT NULL,
    haben         TEXT NOT NULL,
    bu            TEXT NOT NULL DEFAULT '',
    buchungstext  TEXT NOT NULL,
    begruendung   TEXT NOT NULL,
    hinweise      TEXT NOT NULL DEFAULT '',    -- zeilenweise getrennt
    sicherheit    INTEGER NOT NULL,
    status        TEXT NOT NULL DEFAULT 'offen' CHECK (status IN ('offen','freigegeben','abgelehnt')),
    geprueft_am   TEXT
);

-- Journal: festgeschriebene Buchungszeilen. Werden nie geändert, nur ergänzt.
CREATE TABLE IF NOT EXISTS buchungen (
    id            INTEGER PRIMARY KEY,
    buchungsnr    INTEGER NOT NULL,
    vorschlag_id  INTEGER NOT NULL REFERENCES vorschlaege(id),
    datum         TEXT NOT NULL,
    belegnr       TEXT NOT NULL,
    konto         TEXT NOT NULL,
    soll_cent     INTEGER NOT NULL DEFAULT 0,
    haben_cent    INTEGER NOT NULL DEFAULT 0,
    text          TEXT NOT NULL
);

-- Importierte Bankumsätze (Kontoauszug). schluessel verhindert doppelten Import.
CREATE TABLE IF NOT EXISTS bankumsaetze (
    id            INTEGER PRIMARY KEY,
    schluessel    TEXT NOT NULL UNIQUE,
    datum         TEXT NOT NULL,
    betrag_cent   INTEGER NOT NULL,             -- negativ = Abgang
    name          TEXT NOT NULL DEFAULT '',
    zweck         TEXT NOT NULL DEFAULT '',
    iban          TEXT NOT NULL DEFAULT '',
    beleg_id      INTEGER REFERENCES belege(id),
    zuordnung     TEXT NOT NULL DEFAULT 'vorschlag',  -- vorschlag | ausgleich | bereits_erfasst
    importiert_am TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Einstellungen zur Umsatzsteuer (Voranmeldungszeitraum, Dauerfristverlängerung, Soll/Ist ...).
CREATE TABLE IF NOT EXISTS ust_einstellungen (
    schluessel    TEXT PRIMARY KEY,
    wert          TEXT NOT NULL
);

-- Was beim Freigeben gelernt wurde: Partner -> Konto/Steuerschlüssel.
CREATE TABLE IF NOT EXISTS lernregeln (
    art           TEXT NOT NULL,
    partner_key   TEXT NOT NULL,
    konto         TEXT NOT NULL,
    bu            TEXT NOT NULL,
    anzahl        INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (art, partner_key)
);
"""


def db_pfad() -> Path:
    if "HKA_TAX_DB" in os.environ:
        return Path(os.environ["HKA_TAX_DB"])
    neu, alt = Path("daten/hka_tax.db"), Path("daten/datev_light.db")
    if alt.exists() and not neu.exists():
        alt.rename(neu)  # Datenbank aus der Zeit vor der Umbenennung übernehmen
    return neu


def verbinden(pfad: Path | None = None) -> sqlite3.Connection:
    pfad = pfad or db_pfad()
    if str(pfad) != ":memory:":
        Path(pfad).parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(pfad, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    con.executescript(SCHEMA)
    from .steuerrecht import tabellen_anlegen
    tabellen_anlegen(con)  # Steuer-Journal (Kategorie Steuerrecht)
    _migrieren(con)
    return con


def _migrieren(con: sqlite3.Connection) -> None:
    """Ergänzt Spalten in bestehenden Datenbanken älterer Versionen."""
    spalten = {r["name"] for r in con.execute("PRAGMA table_info(vorschlaege)")}
    if "ausgleich_beleg_id" not in spalten:
        # Gesetzt, wenn der Vorschlag eine offene Rechnung ausgleicht (Ausziffern).
        con.execute("ALTER TABLE vorschlaege ADD COLUMN ausgleich_beleg_id INTEGER REFERENCES belege(id)")
        con.commit()
    if "betrag_cent" not in spalten:
        # Gesetzt, wenn der Vorschlag nicht den ganzen Belegbetrag bucht (Skonto, Teil- oder Sammelzahlung).
        con.execute("ALTER TABLE vorschlaege ADD COLUMN betrag_cent INTEGER")
        con.commit()
    belege = {r["name"] for r in con.execute("PRAGMA table_info(belege)")}
    if "ohne_beleg_grund" not in belege:
        # Gesetzt, wenn bewusst kein eigener Beleg nötig ist (z. B. Bankgebühren laut Kontoauszug).
        con.execute("ALTER TABLE belege ADD COLUMN ohne_beleg_grund TEXT")
        con.commit()
    # Umsatzsteuer: Belegtyp, Bezug, USt-IdNr. des Partners, Fremdwährung.
    for spalte, typ in [
        ("belegtyp", "TEXT NOT NULL DEFAULT 'rechnung'"),  # rechnung | korrektur | anzahlung | schluss
        ("bezug_beleg_id", "INTEGER REFERENCES belege(id)"),  # korrigierte Rechnung bzw. verrechnete Anzahlung
        ("ust_idnr", "TEXT NOT NULL DEFAULT ''"),          # USt-IdNr. des Geschäftspartners
        ("waehrung", "TEXT NOT NULL DEFAULT 'EUR'"),
        ("betrag_fw_cent", "INTEGER"),                     # Bruttobetrag in Fremdwährung (Cent)
        ("kurs", "TEXT"),                                   # 1 EUR = kurs Fremdwährung
    ]:
        if spalte not in belege:
            con.execute(f"ALTER TABLE belege ADD COLUMN {spalte} {typ}")
            con.commit()
    buchungen = {r["name"] for r in con.execute("PRAGMA table_info(buchungen)")}
    if "ustva_kz" not in buchungen:
        # UStVA-Kennzahl der Zeile. NULL = vor dieser Version gebucht (Kennzahl dann nach Konto).
        con.execute("ALTER TABLE buchungen ADD COLUMN ustva_kz TEXT")
        con.commit()
    if "storno_zu" not in buchungen:
        # Bei Stornobuchungen: Nummer der Buchung, die damit rückgängig gemacht wird.
        con.execute("ALTER TABLE buchungen ADD COLUMN storno_zu INTEGER")
        con.commit()

    from . import lohn
    lohn.einrichten(con)
    from . import festschreibung
    festschreibung.einrichten(con)  # Sperren fürs Journal (GoBD), nach allen Spalten-Ergänzungen
    con.commit()
