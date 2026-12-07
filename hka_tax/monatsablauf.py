"""Monats-Checkliste für die Übersicht: Was ist im gewählten Monat noch zu tun?

Vier Schritte in der Reihenfolge des Monatsabschlusses:
1. Belege & Freigabe   – offene Buchungsvorschläge mit Belegdatum im Monat
2. Bank ausziffern     – Kontoauszug importiert? Bankbuchungen ohne Beleg?
3. UStVA               – Zahllast/Erstattung und Frist
4. Festschreiben       – nur, wenn die Funktion Festschreibung eingebaut ist

Dazu eine kurze Liste „Demnächst fällig“.

ANNAHMEN:
- UStVA monatlich, Frist ohne Dauerfristverlängerung (10. des Folgemonats).
- Überfällig bei offenen Posten wie in opos.py (älter als 30 Tage).
"""

import sqlite3
from dataclasses import dataclass
from datetime import date

from . import bank, opos, ustva
from .buchhaltung import euro
from .navigation import monat_name

try:  # kommt mit der Funktion „Festschreibung“
    from . import festschreibung as _fs
except ImportError:  # pragma: no cover - je nach Ausbaustand
    _fs = None


@dataclass
class Schritt:
    nr: int
    titel: str
    wert: str
    status: str          # "ok" | "offen" | "neutral" | "gesperrt"
    link: str = ""
    link_text: str = ""
    zusatz: str = ""


@dataclass
class Faellig:
    text: str
    wann: str
    link: str = ""
    dringend: bool = False


def _offene_vorschlaege(con: sqlite3.Connection, monat: str) -> tuple[int, int]:
    """(offen im Monat, offen in früheren Monaten)."""
    r = con.execute(
        "SELECT SUM(substr(b.datum, 1, 7) = ?), SUM(substr(b.datum, 1, 7) < ?)"
        " FROM vorschlaege v JOIN belege b ON b.id = v.beleg_id WHERE v.status = 'offen'",
        (monat, monat)).fetchone()
    return (r[0] or 0, r[1] or 0)


def schritte(con: sqlite3.Connection, monat: str, heute: date | None = None,
             festschreibung_da: bool = False) -> list[Schritt]:
    heute = heute or date.today()
    erg: list[Schritt] = []

    # 1. Belege & Freigabe
    offen, frueher = _offene_vorschlaege(con, monat)
    belege = con.execute("SELECT COUNT(*) FROM belege WHERE substr(datum, 1, 7) = ?", (monat,)).fetchone()[0]
    if offen:
        s1 = Schritt(1, "Belege & Freigabe", f"{offen} offen", "offen", "/pruefen", "Jetzt prüfen →")
    elif belege:
        s1 = Schritt(1, "Belege & Freigabe", "erledigt", "ok", "/belege/neu", "Weitere Belege →")
    else:
        s1 = Schritt(1, "Belege & Freigabe", "noch keine Belege", "neutral", "/belege/neu", "Belege hochladen →")
    if frueher:
        s1.zusatz = f"Dazu {frueher} offen aus früheren Monaten"
    erg.append(s1)

    # 2. Bank ausziffern
    umsaetze = con.execute("SELECT COUNT(*) FROM bankumsaetze WHERE substr(datum, 1, 7) = ?", (monat,)).fetchone()[0]
    fehlend = [f for f in bank.fehlende_belege(con) if f["datum"][:7] == monat]
    if not umsaetze:
        erg.append(Schritt(2, "Bank ausziffern", "kein Kontoauszug", "offen" if monat < f"{heute:%Y-%m}" else "neutral",
                           "/bank", "Kontoauszug einlesen →"))
    elif fehlend:
        erg.append(Schritt(2, "Bank ausziffern", f"{len(fehlend)} ohne Beleg", "offen",
                           "/#fehlende-belege", "Belege zuordnen →"))
    else:
        erg.append(Schritt(2, "Bank ausziffern", "erledigt", "ok", "/bank", "Ansehen →",
                           zusatz=f"{umsaetze} Umsätze eingelesen"))

    # 3. UStVA
    zr = ustva.Zeitraum("monat", int(monat[:4]), int(monat[5:7]))
    va = ustva.berechnen(con, zr)
    link = f"/ustva?art=monat&jahr={zr.jahr}&monat={zr.nr}"
    if not va.anzahl_buchungen:
        erg.append(Schritt(3, "UStVA", "keine Umsätze", "neutral", link, "Ansehen →"))
    else:
        betrag = va.vorauszahlung_cent
        wert = f"{euro(abs(betrag))} {'Erstattung' if betrag < 0 else 'Zahllast'}"
        erg.append(Schritt(3, "UStVA", wert, "neutral" if offen else "ok", link, "Ansehen →",
                           zusatz=("vorläufig, Freigaben fehlen · " if offen else "") + f"Frist {zr.frist:%d.%m.%Y}"))

    # 4. Festschreiben
    if not (festschreibung_da and _fs):
        erg.append(Schritt(4, "Festschreiben", "kommt noch", "gesperrt",
                           zusatz="Die Festschreibung ist noch nicht eingebaut"))
    else:
        bis = _fs.festgeschrieben_bis(con)
        if bis and bis >= monat:
            erg.append(Schritt(4, "Festschreiben", "festgeschrieben", "ok", "/festschreibung", "Protokoll →"))
        elif monat >= f"{heute:%Y-%m}":
            erg.append(Schritt(4, "Festschreiben", "gesperrt", "gesperrt", zusatz="erst nach Monatsende"))
        elif offen or frueher or fehlend or not umsaetze:
            erg.append(Schritt(4, "Festschreiben", "gesperrt", "gesperrt", zusatz="erst nach Schritt 1 und 2"))
        else:
            erg.append(Schritt(4, "Festschreiben", "bereit", "offen", "/festschreibung", "Festschreiben →"))
    return erg


def faellig(con: sqlite3.Connection, monat: str, heute: date | None = None) -> list[Faellig]:
    heute = heute or date.today()
    erg: list[Faellig] = []
    zr = ustva.Zeitraum("monat", int(monat[:4]), int(monat[5:7]))
    if zr.frist >= heute or monat < f"{heute:%Y-%m}":
        erg.append(Faellig(f"UStVA {monat_name(monat)} abgeben", f"{zr.frist:%d.%m.}",
                           f"/ustva?art=monat&jahr={zr.jahr}&monat={zr.nr}",
                           dringend=0 <= (zr.frist - heute).days <= 5))
    listen = opos.listen(con, heute)
    for art, text in (("ausgang", "Kundenrechnung{} überfällig"), ("eingang", "Lieferantenrechnung{} überfällig")):
        n = sum(1 for p in listen[art].posten if p["ueberfaellig"])
        if n:
            erg.append(Faellig(f"{n} {text.format('en' if n != 1 else '')}",
                               euro(listen[art].ueberfaellig), f"/opos?liste={'debitoren' if art == 'ausgang' else 'kreditoren'}",
                               dringend=True))
    alle_offen = con.execute("SELECT COUNT(*) FROM vorschlaege WHERE status = 'offen'").fetchone()[0]
    if alle_offen:
        erg.append(Faellig(f"{alle_offen} Buchung{'en' if alle_offen != 1 else ''} warten auf Freigabe",
                           "insgesamt", "/pruefen"))
    return erg
