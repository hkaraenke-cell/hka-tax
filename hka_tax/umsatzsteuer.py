"""Umsatzsteuer: Einstellungen (Zeitraum, Dauerfristverlängerung, Sondervorauszahlung, Soll/Ist)
und die Zusammenfassende Meldung (ZM) für innergemeinschaftliche Lieferungen und Leistungen.

ANNAHMEN (bitte mit der Steuerberatung abgleichen):
- Sondervorauszahlung = 1/11 der Summe der Vorauszahlungen des Vorjahres (§ 47 UStDV). Sie wird in der
  letzten Voranmeldung des Jahres (Dezember) in Kz 39 abgezogen. Quartalszahler brauchen keine.
- Zusammenfassende Meldung: monatlich; quartalsweise nur erlaubt, wenn die innergemeinschaftlichen
  Warenlieferungen im laufenden und in den vier vorangegangenen Quartalen je höchstens 50.000 € betrugen.
  Dreiecksgeschäfte (Art D) erkennt das Programm nicht.
"""

import csv
import io
import sqlite3
from dataclasses import dataclass, field

from .buchhaltung import EU_LAENDER, Fehler

STANDARD = {"zeitraum": "monat", "dauerfrist": "0", "versteuerung": "soll", "eigene_ustidnr": "",
            "zm_zeitraum": "monat"}


@dataclass
class Einstellungen:
    zeitraum: str = "monat"          # Voranmeldungszeitraum: monat | quartal
    dauerfrist: bool = False         # Dauerfristverlängerung: Abgabe einen Monat später
    versteuerung: str = "soll"       # soll (vereinbarte Entgelte) | ist (vereinnahmte Entgelte, § 20 UStG)
    eigene_ustidnr: str = ""
    zm_zeitraum: str = "monat"
    svz: dict[int, int] = field(default_factory=dict)   # Jahr -> Sondervorauszahlung in Cent

    def sondervorauszahlung(self, jahr: int) -> int:
        return self.svz.get(jahr, 0) if self.dauerfrist and self.zeitraum == "monat" else 0


def laden(con: sqlite3.Connection) -> Einstellungen:
    werte = dict(STANDARD)
    svz = {}
    for r in con.execute("SELECT schluessel, wert FROM ust_einstellungen"):
        if r[0].startswith("svz_"):
            svz[int(r[0][4:])] = int(r[1])
        else:
            werte[r[0]] = r[1]
    return Einstellungen(werte["zeitraum"], werte["dauerfrist"] == "1", werte["versteuerung"],
                         werte["eigene_ustidnr"], werte["zm_zeitraum"], svz)


def speichern(con: sqlite3.Connection, e: Einstellungen) -> None:
    if e.zeitraum not in ("monat", "quartal") or e.zm_zeitraum not in ("monat", "quartal"):
        raise Fehler("Bitte monatlich oder quartalsweise wählen.")
    if e.versteuerung not in ("soll", "ist"):
        raise Fehler("Bitte Soll- oder Ist-Versteuerung wählen.")
    werte = {"zeitraum": e.zeitraum, "dauerfrist": "1" if e.dauerfrist else "0", "versteuerung": e.versteuerung,
             "eigene_ustidnr": e.eigene_ustidnr.replace(" ", "").upper(), "zm_zeitraum": e.zm_zeitraum}
    werte.update({f"svz_{j}": str(c) for j, c in e.svz.items()})
    con.executemany("INSERT INTO ust_einstellungen (schluessel, wert) VALUES (?,?)"
                    " ON CONFLICT(schluessel) DO UPDATE SET wert = excluded.wert", werte.items())
    con.commit()


def sondervorauszahlung_vorschlag(con: sqlite3.Connection, jahr: int) -> int:
    """1/11 der Summe der Vorauszahlungen (Kz 83) des Vorjahres, aus den Buchungen berechnet.
    Erstattungsmonate mindern die Summe. Ergebnis auf volle Euro abgerundet."""
    from . import ustva
    einst = laden(con)
    einst.dauerfrist = False   # ohne Abzug einer Sondervorauszahlung rechnen
    summe = sum(ustva.berechnen(con, ustva.Zeitraum("monat", jahr - 1, m), einst).vorauszahlung_cent
                for m in range(1, 13))
    return max(0, summe // 11 // 100 * 100)


# ---------- Zusammenfassende Meldung ----------

ART_NAME = {"L": "Innergemeinschaftliche Warenlieferung", "S": "Sonstige Leistung (§ 3a Abs. 2 UStG)",
            "D": "Dreiecksgeschäft"}
KZ_ART = {"41": "L", "21": "S"}


@dataclass
class ZmZeile:
    land: str
    ustidnr: str           # ohne Länderkürzel
    art: str               # L, S
    betrag_cent: int
    partner: str

    @property
    def betrag_euro(self) -> int:
        """ZM wird in vollen Euro gemeldet (abgerundet)."""
        return self.betrag_cent // 100 if self.betrag_cent >= 0 else -((-self.betrag_cent) // 100)


@dataclass
class Zm:
    zeitraum: object
    zeilen: list[ZmZeile]
    hinweise: list[str] = field(default_factory=list)

    @property
    def summe_cent(self) -> int:
        return sum(z.betrag_cent for z in self.zeilen)


def zusammenfassende_meldung(con: sqlite3.Connection, zr) -> Zm:
    """Innergemeinschaftliche Lieferungen (Kz 41) und Leistungen (Kz 21) je USt-IdNr. des Kunden."""
    from .ustva import _kz
    von, bis = zr.von.isoformat(), zr.bis.isoformat()
    summen: dict[tuple[str, str], list] = {}
    ohne_id = []
    for z in con.execute(
            "SELECT z.*, b.ust_idnr, b.partner, b.belegnr AS bnr FROM buchungen z"
            " JOIN vorschlaege v ON v.id = z.vorschlag_id JOIN belege b ON b.id = v.beleg_id"
            " WHERE z.datum >= ? AND z.datum < ?", (von, bis)):
        art = KZ_ART.get(_kz(dict(z)))
        if not art:
            continue
        betrag = z["haben_cent"] - z["soll_cent"]
        uid = (z["ust_idnr"] or "").upper()
        if not uid or uid[:2] not in EU_LAENDER:
            ohne_id.append(f"{z['partner']} ({z['bnr']})")
            continue
        eintrag = summen.setdefault((uid, art), [0, z["partner"]])
        eintrag[0] += betrag
    zeilen = [ZmZeile(uid[:2], uid[2:], art, b, p) for (uid, art), (b, p) in sorted(summen.items()) if b]
    zm = Zm(zr, zeilen)
    if ohne_id:
        zm.hinweise.append("Ohne gültige EU-USt-IdNr. des Kunden: " + ", ".join(ohne_id) + ". Diese Umsätze "
                           "fehlen in der Meldung. Bitte die USt-IdNr. am Beleg nachtragen; ohne sie ist die "
                           "Lieferung nicht steuerfrei.")
    return zm


def zm_csv(zm: Zm) -> str:
    """CSV für den Import in das ZM-Formular in „Mein ELSTER“ bzw. im BZStOnline-Portal."""
    puffer = io.StringIO()
    puffer.write("#v1.1\n")
    puffer.write("Laenderkennzeichen,USt-IdNr.,Betrag(EUR),Art der Leistung\n")
    w = csv.writer(puffer, lineterminator="\n")
    for z in zm.zeilen:
        w.writerow([z.land, z.ustidnr, z.betrag_euro, z.art])
    return puffer.getvalue()
