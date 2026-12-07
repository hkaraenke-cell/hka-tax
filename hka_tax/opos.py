"""Offene-Posten-Listen (OPOS) für Debitoren (Kunden) und Kreditoren (Lieferanten).

Ein offener Posten ist ein Beleg mit Bezahlung „offen“, der noch nicht durch eine
freigegebene Zahlung ausgeglichen ist. Ausgeglichen wird beim Bankimport
(Ausziffern): Der Ausgleichs-Vorschlag verweist auf die Rechnung.

ANNAHMEN:
- Kein Fälligkeitsdatum auf dem Beleg erfasst. Überfällig heißt deshalb: älter als
  ZAHLUNGSZIEL_TAGE ab Rechnungsdatum.
- Belege, deren Buchung noch in „Prüfen & freigeben“ liegt, zählen schon mit
  (gekennzeichnet). Abgelehnte Belege zählen nicht.
- Freigegebene Teilzahlungen und Skonti mindern den offenen Betrag (offen_cent).
"""

import sqlite3

from .bank import ausgeglichen_sql
from dataclasses import dataclass, field
from datetime import date

ZAHLUNGSZIEL_TAGE = 30


@dataclass
class Liste:
    art: str  # ausgang = Debitoren, eingang = Kreditoren
    posten: list[dict] = field(default_factory=list)

    @property
    def summe(self) -> int:
        return sum(p["offen_cent"] for p in self.posten)

    @property
    def ueberfaellig(self) -> int:
        return sum(p["offen_cent"] for p in self.posten if p["ueberfaellig"])

    @property
    def partner(self) -> list[tuple[str, int, int]]:
        """(Partner, Anzahl, Summe) je Geschäftspartner, größte Summe zuerst."""
        s: dict[str, list[int]] = {}
        for p in self.posten:
            e = s.setdefault(p["partner"], [0, 0])
            e[0] += 1
            e[1] += p["offen_cent"]
        return sorted(((k, a, b) for k, (a, b) in s.items()), key=lambda x: -x[2])


def listen(con: sqlite3.Connection, stichtag: date | None = None) -> dict[str, Liste]:
    stichtag = stichtag or date.today()
    bezahlt = ausgeglichen_sql("'freigegeben'")
    rows = con.execute(
        "SELECT * FROM (SELECT b.id, b.belegnr, b.datum, b.art, b.partner, b.beschreibung, b.brutto_cent, b.datei,"
        f"       b.brutto_cent - {bezahlt} AS offen_cent,"
        "       v.status AS buchung_status,"
        "       (SELECT a.status FROM vorschlaege a WHERE a.ausgleich_beleg_id = b.id AND a.status = 'offen'"
        "        LIMIT 1) AS zahlung_wartet"
        " FROM belege b JOIN vorschlaege v ON v.beleg_id = b.id AND v.ausgleich_beleg_id IS NULL"
        " WHERE b.zahlungsart = 'offen' AND v.status IN ('offen', 'freigegeben')"
        ") WHERE offen_cent > 0 ORDER BY datum, id",
    ).fetchall()
    erg = {"ausgang": Liste("ausgang"), "eingang": Liste("eingang")}
    for r in rows:
        p = dict(r)
        p["tage"] = max(0, (stichtag - date.fromisoformat(p["datum"])).days)
        p["ueberfaellig"] = p["tage"] > ZAHLUNGSZIEL_TAGE
        erg[p["art"]].posten.append(p)
    return erg
