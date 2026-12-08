"""Umsatzsteuer-Voranmeldung (UStVA): Werte je Kennzahl zum Abtippen in ELSTER.

Grundlage sind die freigegebenen Buchungen. Gerechnet wird je Buchungsvorschlag aus
Bruttobetrag und Steuerschlüssel, genau wie beim Freigeben (siehe buchhaltung.zeilen_berechnen).

ANNAHMEN (bitte mit der Steuerberatung abgleichen):
- Soll-Versteuerung (vereinbarte Entgelte): maßgeblich ist das Belegdatum, nicht der Zahlungseingang.
- Kennzahlen nach dem amtlichen Vordruck USt 1 A 2026 (BMF-Schreiben vom 29.12.2025). Der Aufbau
  ist gegenüber 2025 weitgehend gleich; neu ist vor allem Kennzahl 500 in Zeile 55 statt Kennzahl 23.
- In ELSTER werden Bemessungsgrundlagen in vollen Euro eingetragen (Cent abgerundet), die Steuer
  berechnet ELSTER daraus selbst. Vorsteuer und Vorauszahlung werden mit Cent eingetragen.
"""

import sqlite3
from dataclasses import dataclass, field
from datetime import date

from .buchhaltung import Fehler, steuer_aufteilen
from .skr04 import STEUERSCHLUESSEL

MONATE = ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August",
          "September", "Oktober", "November", "Dezember"]
QUARTALE = ["I. Quartal (Jan–Mär)", "II. Quartal (Apr–Jun)", "III. Quartal (Jul–Sep)", "IV. Quartal (Okt–Dez)"]


@dataclass
class Zeitraum:
    art: str      # "monat" oder "quartal"
    jahr: int
    nr: int       # Monat 1–12 bzw. Quartal 1–4

    @property
    def von(self) -> date:
        m = self.nr if self.art == "monat" else 3 * self.nr - 2
        return date(self.jahr, m, 1)

    @property
    def bis(self) -> date:
        m = self.nr if self.art == "monat" else 3 * self.nr
        return date(self.jahr + 1, 1, 1) if m == 12 else date(self.jahr, m + 1, 1)  # exklusiv

    @property
    def name(self) -> str:
        if self.art == "monat":
            return f"{MONATE[self.nr - 1]} {self.jahr}"
        return f"{QUARTALE[self.nr - 1].split(' (')[0]} {self.jahr}"

    @property
    def elster_zeitraum(self) -> str:
        """So heißt der Zeitraum in der Auswahl in ELSTER (Schlüssel 01–12 bzw. 41–44)."""
        if self.art == "monat":
            return f"{self.nr:02d} – {MONATE[self.nr - 1]}"
        return f"{40 + self.nr} – {QUARTALE[self.nr - 1].split(' (')[0]}"

    @property
    def frist(self) -> date:
        """Abgabe- und Zahlungsfrist ohne Dauerfristverlängerung: 10. des Folgemonats."""
        b = self.bis
        return date(b.year, b.month, 10)


def zeitraum_aus(art: str, jahr: int | str | None, nr: int | str | None, heute: date | None = None) -> Zeitraum:
    """Liest die Auswahl aus dem Formular. Ohne Angabe: der letzte abgeschlossene Monat/Quartal."""
    heute = heute or date.today()
    art = art if art in ("monat", "quartal") else "monat"
    if not jahr or not nr:
        if art == "monat":
            j, n = (heute.year - 1, 12) if heute.month == 1 else (heute.year, heute.month - 1)
        else:
            q = (heute.month - 1) // 3 + 1
            j, n = (heute.year - 1, 4) if q == 1 else (heute.year, q - 1)
        return Zeitraum(art, j, n)
    try:
        jahr, nr = int(jahr), int(nr)
    except ValueError:
        raise Fehler("Bitte einen gültigen Zeitraum wählen.") from None
    if not (2000 <= jahr <= 2100) or not (1 <= nr <= (12 if art == "monat" else 4)):
        raise Fehler("Bitte einen gültigen Zeitraum wählen.")
    return Zeitraum(art, jahr, nr)


@dataclass
class Kennzahl:
    abschnitt: str
    kz: str                       # Kennzahl der Bemessungsgrundlage bzw. des Betrags
    bezeichnung: str
    bemessung_cent: int | None = None   # Bemessungsgrundlage (netto)
    kz_steuer: str = ""           # Kennzahl der Steuer, falls ELSTER sie getrennt führt
    steuer_cent: int | None = None
    satz: int | None = None       # ELSTER rechnet die Steuer selbst aus (volle Euro × Satz)
    automatisch: bool = True      # False = kann das Programm noch nicht befüllen

    @property
    def bemessung_euro(self) -> int | None:
        """Was in ELSTER eingetragen wird: volle Euro, Cent abgerundet."""
        if self.bemessung_cent is None:
            return None
        return self.bemessung_cent // 100 if self.bemessung_cent >= 0 else -((-self.bemessung_cent) // 100)

    @property
    def steuer_elster_cent(self) -> int | None:
        """Steuer, wie ELSTER sie aus der Bemessungsgrundlage in vollen Euro errechnet."""
        if self.satz is not None and self.bemessung_euro is not None:
            return self.bemessung_euro * self.satz
        return self.steuer_cent

    @property
    def befuellt(self) -> bool:
        return bool(self.bemessung_cent or self.steuer_cent)


@dataclass
class Voranmeldung:
    zeitraum: Zeitraum
    kennzahlen: list[Kennzahl]
    hinweise: list[str] = field(default_factory=list)
    anzahl_buchungen: int = 0

    def kz(self, nr: str) -> Kennzahl:
        return next(k for k in self.kennzahlen if k.kz == nr)

    @property
    def umsatzsteuer_cent(self) -> int:
        return sum(k.steuer_elster_cent or 0 for k in self.kennzahlen
                   if k.abschnitt not in ("Abziehbare Vorsteuerbeträge", "Ergebnis"))

    @property
    def vorsteuer_cent(self) -> int:
        return sum(k.steuer_cent or 0 for k in self.kennzahlen if k.abschnitt == "Abziehbare Vorsteuerbeträge")

    @property
    def vorauszahlung_cent(self) -> int:
        """Kennzahl 83: positiv = Zahllast, negativ = Erstattung."""
        return self.umsatzsteuer_cent - self.vorsteuer_cent

    @property
    def gebuchte_differenz_cent(self) -> int:
        """Rundungsdifferenz zwischen gebuchter Umsatzsteuer und ELSTER-Berechnung (volle Euro)."""
        gebucht = sum(k.steuer_cent or 0 for k in self.kennzahlen if k.satz is not None)
        elster = sum(k.steuer_elster_cent or 0 for k in self.kennzahlen if k.satz is not None)
        return gebucht - elster


L = "Lieferungen und sonstige Leistungen"
IG = "Innergemeinschaftliche Erwerbe"
RC = "Leistungsempfänger als Steuerschuldner (§ 13b UStG)"
VST = "Abziehbare Vorsteuerbeträge"


def _formular() -> list[Kennzahl]:
    """Die gängigen Kennzahlen des Vordrucks USt 1 A 2026 (Auszug)."""
    return [
        Kennzahl(L, "81", "Steuerpflichtige Umsätze zum Steuersatz von 19 %", 0, satz=19),
        Kennzahl(L, "86", "Steuerpflichtige Umsätze zum Steuersatz von 7 %", 0, satz=7),
        Kennzahl(L, "35", "Umsätze zu anderen Steuersätzen", kz_steuer="36", automatisch=False),
        Kennzahl(L, "41", "Innergemeinschaftliche Lieferungen an Abnehmer mit USt-IdNr.", automatisch=False),
        Kennzahl(L, "43", "Weitere steuerfreie Umsätze mit Vorsteuerabzug (z. B. Ausfuhrlieferungen)",
                 automatisch=False),
        Kennzahl(L, "48", "Steuerfreie Umsätze ohne Vorsteuerabzug", automatisch=False),
        Kennzahl(L, "21", "Nicht steuerbare sonstige Leistungen an Unternehmer in anderen EU-Ländern",
                 automatisch=False),
        Kennzahl(L, "45", "Übrige nicht steuerbare Umsätze (Leistungsort nicht im Inland)", automatisch=False),
        Kennzahl(IG, "89", "Steuerpflichtige innergemeinschaftliche Erwerbe zu 19 %", satz=19, automatisch=False),
        Kennzahl(IG, "93", "Steuerpflichtige innergemeinschaftliche Erwerbe zu 7 %", satz=7, automatisch=False),
        Kennzahl(RC, "46", "Sonstige Leistungen von Unternehmern aus anderen EU-Ländern (z. B. Software-Abos)",
                 kz_steuer="47", automatisch=False),
        Kennzahl(RC, "73", "Umsätze, die unter das Grunderwerbsteuergesetz fallen", kz_steuer="74",
                 automatisch=False),
        Kennzahl(RC, "84", "Andere Leistungen (z. B. Bauleistungen, Leistungen ausländischer Unternehmer)",
                 kz_steuer="85", automatisch=False),
        Kennzahl(VST, "66", "Vorsteuerbeträge aus Rechnungen von anderen Unternehmern", steuer_cent=0),
        Kennzahl(VST, "61", "Vorsteuer aus innergemeinschaftlichen Erwerben", automatisch=False),
        Kennzahl(VST, "62", "Entstandene Einfuhrumsatzsteuer", automatisch=False),
        Kennzahl(VST, "67", "Vorsteuer aus Leistungen nach § 13b UStG (Reverse-Charge)", automatisch=False),
        Kennzahl("Sondervorauszahlung", "39", "Abzug der Sondervorauszahlung bei Dauerfristverlängerung "
                 "(nur in der Anmeldung für Dezember bzw. das IV. Quartal)", automatisch=False),
    ]


def berechnen(con: sqlite3.Connection, zr: Zeitraum) -> Voranmeldung:
    kz = _formular()
    va = Voranmeldung(zr, kz)
    k81, k86, k66 = va.kz("81"), va.kz("86"), va.kz("66")
    k81.steuer_cent = k86.steuer_cent = 0

    von, bis = zr.von.isoformat(), zr.bis.isoformat()
    rows = con.execute(
        "SELECT v.*, b.art, b.brutto_cent AS beleg_brutto_cent, b.partner, b.belegnr"
        " FROM vorschlaege v JOIN belege b ON b.id = v.beleg_id"
        " WHERE b.datum >= ? AND b.datum < ? AND v.status IN ('offen','freigegeben')",
        (von, bis)).fetchall()
    # Spalte aus dem Bankimport (ab PR „Bankimport“), falls vorhanden: Zahlungsausgleiche sind keine Umsätze.
    spalten = {r[1] for r in con.execute("PRAGMA table_info(vorschlaege)")}
    ausgleich = set()
    if "ausgleich_beleg_id" in spalten:
        ausgleich = {r[0] for r in con.execute("SELECT id FROM vorschlaege WHERE ausgleich_beleg_id IS NOT NULL")}

    offen, ohne_ust, reverse = 0, [], []
    for r in rows:
        # Zahlungsausgleiche sind keine Umsätze. Ausnahme Skonto (Ausgleich mit Steuerschlüssel):
        # mindert im Zahlungsmonat die Umsatzsteuer bzw. Vorsteuer (§ 17 UStG).
        skonto = r["id"] in ausgleich and r["bu"]
        if r["id"] in ausgleich and not skonto:
            continue
        if r["status"] == "offen":
            offen += 1
            continue
        va.anzahl_buchungen += 1
        sk = STEUERSCHLUESSEL.get(r["bu"])
        if sk is None:
            continue
        brutto = r["betrag_cent"] if "betrag_cent" in r.keys() and r["betrag_cent"] else r["beleg_brutto_cent"]
        netto, steuer = steuer_aufteilen(brutto, sk.satz)
        if skonto:
            netto, steuer = -netto, -steuer
        if r["bu"] == "3":
            k81.bemessung_cent += netto
            k81.steuer_cent += steuer
        elif r["bu"] == "2":
            k86.bemessung_cent += netto
            k86.steuer_cent += steuer
        elif r["bu"] in ("9", "8"):
            k66.steuer_cent += steuer
        elif r["art"] == "ausgang" and not skonto:
            ohne_ust.append(f"{r['partner']} ({r['belegnr']})")
        if r["art"] == "eingang" and "Reverse-Charge" in (r["hinweise"] or ""):
            reverse.append(f"{r['partner']} ({r['belegnr']})")

    nachgebucht = con.execute(
        "SELECT COUNT(DISTINCT v.id) FROM vorschlaege v JOIN belege b ON b.id = v.beleg_id"
        " JOIN buchungen j ON j.vorschlag_id = v.id"
        " WHERE b.datum >= ? AND b.datum < ? AND v.status = 'freigegeben' AND j.storno_zu IS NULL"
        "   AND substr(j.datum, 1, 7) <> substr(b.datum, 1, 7)", (von, bis)).fetchone()[0]
    if nachgebucht:
        va.hinweise.append(f"{nachgebucht} Beleg(e) aus diesem Zeitraum wurden erst nach der Festschreibung "
                           "(im laufenden Monat) gebucht oder korrigiert. Sie sind hier enthalten. Wurde die "
                           "Voranmeldung schon abgegeben, bitte prüfen, ob eine berichtigte Anmeldung nötig ist.")
    if offen:
        va.hinweise.append(f"{offen} Beleg(e) aus diesem Zeitraum warten noch auf Freigabe und sind "
                           "nicht enthalten. Am besten erst freigeben, dann abtippen.")
    if ohne_ust:
        va.hinweise.append("Ausgangsrechnung(en) ohne Umsatzsteuer: " + ", ".join(ohne_ust) +
                           ". Bitte prüfen, in welche Kennzahl sie gehören (z. B. 41, 43, 21 oder 45). "
                           "Das rechnet das Programm noch nicht automatisch.")
    if reverse:
        va.hinweise.append("Bei " + ", ".join(reverse) + " gab es einen Reverse-Charge-Hinweis (§ 13b UStG). "
                           "Falls zutreffend, gehört der Nettobetrag in Kennzahl 46 bzw. 84, die Steuer in "
                           "47 bzw. 85 und dieselbe Steuer als Vorsteuer in 67. Das ist unten noch nicht enthalten.")
    return va
