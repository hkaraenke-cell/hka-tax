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

from .buchhaltung import Fehler
from .skr04 import KONTEN, KZ_ALT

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
    versteuerung: str = "soll"
    frist: date | None = None

    def kz(self, nr: str) -> Kennzahl:
        return next(k for k in self.kennzahlen if k.kz == nr)

    @property
    def umsatzsteuer_cent(self) -> int:
        return sum(k.steuer_elster_cent or 0 for k in self.kennzahlen
                   if k.abschnitt not in (VST, SVZ, "Ergebnis"))

    @property
    def vorsteuer_cent(self) -> int:
        return sum(k.steuer_cent or 0 for k in self.kennzahlen if k.abschnitt == VST)

    @property
    def sondervorauszahlung_cent(self) -> int:
        return sum(k.steuer_cent or 0 for k in self.kennzahlen if k.abschnitt == SVZ)

    @property
    def vorauszahlung_cent(self) -> int:
        """Kennzahl 83: positiv = Zahllast, negativ = Erstattung."""
        return self.umsatzsteuer_cent - self.vorsteuer_cent - self.sondervorauszahlung_cent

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
SVZ = "Sondervorauszahlung"


def _formular() -> list[Kennzahl]:
    """Die gängigen Kennzahlen des Vordrucks USt 1 A 2026 (Auszug)."""
    return [
        Kennzahl(L, "81", "Steuerpflichtige Umsätze zum Steuersatz von 19 %", 0, satz=19),
        Kennzahl(L, "86", "Steuerpflichtige Umsätze zum Steuersatz von 7 %", 0, satz=7),
        Kennzahl(L, "35", "Umsätze zu anderen Steuersätzen", kz_steuer="36", automatisch=False),
        Kennzahl(L, "41", "Innergemeinschaftliche Lieferungen an Abnehmer mit USt-IdNr.", 0),
        Kennzahl(L, "43", "Weitere steuerfreie Umsätze mit Vorsteuerabzug (z. B. Ausfuhrlieferungen)", 0),
        Kennzahl(L, "48", "Steuerfreie Umsätze ohne Vorsteuerabzug", 0),
        Kennzahl(L, "21", "Nicht steuerbare sonstige Leistungen an Unternehmer in anderen EU-Ländern", 0),
        Kennzahl(L, "45", "Übrige nicht steuerbare Umsätze (Leistungsort nicht im Inland)", 0),
        Kennzahl(IG, "89", "Steuerpflichtige innergemeinschaftliche Erwerbe zu 19 %", 0, satz=19),
        Kennzahl(IG, "93", "Steuerpflichtige innergemeinschaftliche Erwerbe zu 7 %", 0, satz=7),
        Kennzahl(RC, "46", "Sonstige Leistungen von Unternehmern aus anderen EU-Ländern (z. B. Software-Abos)",
                 kz_steuer="47", bemessung_cent=0, steuer_cent=0),
        Kennzahl(RC, "73", "Umsätze, die unter das Grunderwerbsteuergesetz fallen", kz_steuer="74",
                 automatisch=False),
        Kennzahl(RC, "84", "Andere Leistungen (z. B. Bauleistungen, Leistungen ausländischer Unternehmer)",
                 kz_steuer="85", bemessung_cent=0, steuer_cent=0),
        Kennzahl(VST, "66", "Vorsteuerbeträge aus Rechnungen von anderen Unternehmern", steuer_cent=0),
        Kennzahl(VST, "61", "Vorsteuer aus innergemeinschaftlichen Erwerben", steuer_cent=0),
        Kennzahl(VST, "62", "Entstandene Einfuhrumsatzsteuer", automatisch=False),
        Kennzahl(VST, "67", "Vorsteuer aus Leistungen nach § 13b UStG (Reverse-Charge)", steuer_cent=0),
        Kennzahl(SVZ, "39", "Abzug der festgesetzten Sondervorauszahlung bei Dauerfristverlängerung "
                 "(nur in der letzten Anmeldung des Jahres)", steuer_cent=0),
    ]


# Kennzahlen, deren Bemessungsgrundlage im Haben entsteht (Umsätze); sonst im Soll (Erwerbe, § 13b).
UMSATZ_KZ = {"81", "86", "41", "43", "48", "21", "45", "35"}
VORSTEUER_KZ = {"66", "61", "62", "67"}
# Kennzahl der Bemessungsgrundlage -> Kennzahl, unter der die Steuer steht (wenn ELSTER sie getrennt führt)
STEUER_KZ = {"46": "47", "84": "85", "73": "74", "35": "36"}


def _journal_zeilen(con: sqlite3.Connection, von: str, bis: str) -> list[dict]:
    return [dict(r) for r in con.execute(
        "SELECT z.*, b.id AS beleg_id, b.art, b.zahlungsart, b.brutto_cent AS beleg_brutto, b.partner, b.belegnr AS bnr,"
        "       v.ausgleich_beleg_id"
        " FROM buchungen z LEFT JOIN vorschlaege v ON v.id = z.vorschlag_id LEFT JOIN belege b ON b.id = v.beleg_id"
        " WHERE z.datum >= ? AND z.datum < ?", (von, bis))]


def _kz(z: dict) -> str:
    if z["ustva_kz"] is not None:
        return z["ustva_kz"]
    return KZ_ALT.get(z["konto"], "")   # vor dieser Version gebucht


def _ist_zeilen(con: sqlite3.Connection, von: str, bis: str) -> list[dict]:
    """Ist-Versteuerung: Umsätze (Kz 81/86) aus offenen Ausgangsrechnungen zählen erst im Monat der Zahlung,
    anteilig bei Teilzahlungen. Liefert die Zeilen der im Zeitraum bezahlten Rechnungen, anteilig skaliert."""
    spalten = {r[1] for r in con.execute("PRAGMA table_info(vorschlaege)")}
    betrag = "COALESCE(a.betrag_cent, zb.brutto_cent)" if "betrag_cent" in spalten else "zb.brutto_cent"
    zahlungen = con.execute(
        f"SELECT a.ausgleich_beleg_id AS rechnung, {betrag} AS gezahlt"
        " FROM vorschlaege a JOIN belege zb ON zb.id = a.beleg_id"
        " WHERE a.ausgleich_beleg_id IS NOT NULL AND a.status = 'freigegeben'"
        "   AND EXISTS (SELECT 1 FROM buchungen z WHERE z.vorschlag_id = a.id AND z.datum >= ? AND z.datum < ?)",
        (von, bis)).fetchall()
    ergebnis = []
    for zlg in zahlungen:
        r = con.execute("SELECT brutto_cent FROM belege WHERE id=? AND art='ausgang'", (zlg["rechnung"],)).fetchone()
        if not r:
            continue
        anteil = min(1.0, zlg["gezahlt"] / r["brutto_cent"])
        for z in con.execute(
                "SELECT z.* FROM buchungen z JOIN vorschlaege v ON v.id = z.vorschlag_id"
                " WHERE v.beleg_id = ? AND v.ausgleich_beleg_id IS NULL", (zlg["rechnung"],)):
            z = dict(z)
            if _kz(z) in ("81", "86"):
                z["soll_cent"], z["haben_cent"] = round(z["soll_cent"] * anteil), round(z["haben_cent"] * anteil)
                ergebnis.append(z)
    return ergebnis


def berechnen(con: sqlite3.Connection, zr: Zeitraum, einst: "Einstellungen | None" = None) -> Voranmeldung:
    """Rechnet die Voranmeldung aus den Journalzeilen des Zeitraums (Buchungsdatum).

    Jede Zeile trägt ihre Kennzahl (beim Freigeben gesetzt): Erlös- bzw. Kostenzeilen die Bemessungsgrundlage,
    Steuerzeilen die Steuer. So zählen auch Korrekturen, Storno, Skonto und Schlussrechnungen richtig.
    """
    from .umsatzsteuer import laden   # Einstellungen (Soll/Ist, Dauerfrist, Sondervorauszahlung)
    einst = einst or laden(con)
    kz = _formular()
    va = Voranmeldung(zr, kz, versteuerung=einst.versteuerung)
    nach_kz = {k.kz: k for k in kz}

    von, bis = zr.von.isoformat(), zr.bis.isoformat()
    zeilen = _journal_zeilen(con, von, bis)
    if einst.versteuerung == "ist":
        # Umsätze aus offenen Ausgangsrechnungen: nicht nach Rechnungsdatum, sondern nach Zahlung.
        def verschoben(z: dict) -> bool:
            return (z["art"] == "ausgang" and z["zahlungsart"] == "offen" and z["ausgleich_beleg_id"] is None
                    and _kz(z) in ("81", "86"))
        zeilen = [z for z in zeilen if not verschoben(z)] + _ist_zeilen(con, von, bis)

    buchungen, ausgang_mit_kz, ausgang_ohne = set(), set(), {}
    for z in zeilen:
        buchungen.add(z["buchungsnr"])
        k = _kz(z)
        if z.get("art") == "ausgang" and z.get("ausgleich_beleg_id") is None and z.get("beleg_id"):
            if k:
                ausgang_mit_kz.add(z["beleg_id"])
            elif KONTEN.get(z["konto"]) and KONTEN[z["konto"]].art == "ertrag":
                ausgang_ohne[z["beleg_id"]] = f"{z['partner']} ({z['bnr']})"
        if not k:
            continue
        konto = KONTEN.get(z["konto"])
        ist_steuer = konto is not None and konto.art == "steuer"
        haben = z["haben_cent"] - z["soll_cent"]
        if k in VORSTEUER_KZ:
            nach_kz[k].steuer_cent = (nach_kz[k].steuer_cent or 0) - haben
        elif ist_steuer:
            ziel = nach_kz.get(k)
            if ziel is not None:
                ziel.steuer_cent = (ziel.steuer_cent or 0) + haben
        elif k in nach_kz:
            ziel = nach_kz[k]
            ziel.bemessung_cent = (ziel.bemessung_cent or 0) + (haben if k in UMSATZ_KZ else -haben)
    va.anzahl_buchungen = len(buchungen)

    # Sondervorauszahlung: in der letzten Voranmeldung des Jahres abziehen.
    letzte = (zr.art == "monat" and zr.nr == 12) or (zr.art == "quartal" and zr.nr == 4)
    if einst.dauerfrist and letzte:
        va.kz("39").steuer_cent = einst.sondervorauszahlung(zr.jahr)
    va.frist = zr.frist
    if einst.dauerfrist:
        b = zr.bis
        va.frist = date(b.year + (b.month == 12), b.month % 12 + 1, 10)

    offen = con.execute(
        "SELECT COUNT(*) FROM vorschlaege v JOIN belege b ON b.id = v.beleg_id"
        " WHERE b.datum >= ? AND b.datum < ? AND v.status = 'offen'", (von, bis)).fetchone()[0]
    if offen:
        va.hinweise.append(f"{offen} Beleg(e) aus diesem Zeitraum warten noch auf Freigabe und sind "
                           "nicht enthalten. Am besten erst freigeben, dann abtippen.")
    nachgebucht = con.execute(
        "SELECT COUNT(DISTINCT v.id) FROM buchungen j JOIN vorschlaege v ON v.id = j.vorschlag_id"
        " JOIN belege b ON b.id = v.beleg_id"
        " WHERE j.datum >= ? AND j.datum < ? AND j.storno_zu IS NULL AND b.datum < ?", (von, bis, von)).fetchone()[0]
    if nachgebucht:
        va.hinweise.append(f"{nachgebucht} Beleg(e) aus einem früheren, schon festgeschriebenen Zeitraum wurden "
                           "erst jetzt gebucht oder korrigiert. Sie zählen in dieser Voranmeldung. Bitte prüfen, "
                           "ob stattdessen eine berichtigte Voranmeldung für den früheren Zeitraum nötig ist.")
    ohne = [t for bid, t in ausgang_ohne.items() if bid not in ausgang_mit_kz]
    if ohne:
        va.hinweise.append("Ausgangsrechnung(en) ohne Umsatzsteuer: " + ", ".join(ohne) +
                           ". Bitte prüfen, ob sie steuerfrei sind. Dann das passende Erlöskonto wählen: 4125 "
                           "(innergemeinschaftliche Lieferung, Kz 41), 4336 (Leistung an EU-Unternehmer, Kz 21), "
                           "4120 (Ausfuhr, Kz 43), 4338 (Drittland, Kz 45) oder 4100 (steuerfrei, Kz 48).")
    if einst.versteuerung == "ist":
        va.hinweise.append("Ist-Versteuerung: Umsätze aus Ausgangsrechnungen zählen erst im Monat des "
                           "Zahlungseingangs. Vorsteuer weiterhin nach Rechnungsdatum.")
    if va.kz("41").bemessung_cent or va.kz("21").bemessung_cent:
        va.hinweise.append("Es gibt innergemeinschaftliche Lieferungen oder Leistungen (Kz 41/21): Dafür ist "
                           "zusätzlich die Zusammenfassende Meldung abzugeben (Menü „Zusammenfassende Meldung“).")
    if va.kz("39").steuer_cent:
        va.hinweise.append("Die Sondervorauszahlung (Kz 39) aus den Einstellungen wird abgezogen. Bitte mit dem "
                           "Bescheid über die Sondervorauszahlung abgleichen.")
    return va
