"""Jahresabschluss: Bilanz und GuV im aktuellen Stand, auch unterjährig.

Gliederung angelehnt an § 266 HGB (Bilanz, verkürzt wie bei einer kleinen GmbH)
und § 275 Abs. 2 HGB (GuV nach dem Gesamtkostenverfahren). Grundlage sind die
freigegebenen Buchungen (Journal), Datum = Belegdatum.

Drei Sichten (Dropdown "Rechnungslegung"):
- Handelsrecht: Zahlen aus der Buchhaltung, wie gebucht.
- Steuerrecht: Handelsbilanz plus steuerliche Abweichungen. Die Abweichungen
  liefert später die Kategorie Steuerrecht über ABWEICHUNGS_QUELLEN (siehe unten).
- Einheitsbilanz: eine Bilanz für beide Zwecke. Geht nur, solange es keine
  steuerlichen Abweichungen gibt; sonst zeigt die Seite einen Hinweis.

ANNAHMEN (bitte mit der Steuerberatung abgleichen):
- Zuordnung nach SKR04-Kontenbereichen wie in BILANZ und GUV unten.
- Geschäftsjahr = Kalenderjahr.
- Bestandskonten (Klassen 0-3) werden über alle Jahre aufaddiert, es gibt keine
  gesonderten Saldenvorträge. Ergebnisse früherer Jahre erscheinen als
  Gewinn-/Verlustvortrag, solange sie nicht umgebucht sind.
- Vorsteuer und Umsatzsteuer werden verrechnet: Überhang als sonstige
  Verbindlichkeit bzw. sonstiger Vermögensgegenstand. Ein Bankkonto im Minus
  wird als Verbindlichkeit gegenüber Kreditinstituten gezeigt.
- Unterjährig fehlen Abschlussbuchungen (Abschreibungen, Rückstellungen,
  Abgrenzungen, Ertragsteuern), soweit sie nicht gebucht sind. Der Stand ist
  daher vorläufig.
"""

import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Callable, Iterable

from .skr04 import konto_name as _skr04_name


def konto_name(nr: str) -> str:
    """Kontoname; kennt auch Zusatzkonten der Kategorie Steuerrecht, falls vorhanden.
    (Bewusst kein Import von steuerrecht/db auf Modulebene, sonst Zirkelimport.)"""
    try:
        from .steuerrecht import konto_name as name  # type: ignore
        return name(nr)
    except ImportError:
        return _skr04_name(nr)

RECHNUNGSLEGUNGEN = {
    "handelsrecht": "Handelsrecht",
    "steuerrecht": "Steuerrecht",
    "einheitsbilanz": "Einheitsbilanz",
}

MONATE = ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli",
          "August", "September", "Oktober", "November", "Dezember"]


# ---------------------------------------------------------------------------
# Schnittstelle zur Kategorie Steuerrecht
# ---------------------------------------------------------------------------

@dataclass
class Abweichung:
    """Eine steuerliche Abweichungsbuchung (nur für die Steuerbilanz)."""
    datum: str          # yyyy-mm-dd
    konto: str          # SKR04-Konto
    soll_cent: int = 0
    haben_cent: int = 0
    text: str = ""


# Jede Quelle ist eine Funktion (con, bis) -> Abweichungen bis einschließlich
# Datum "bis". Die Kategorie Steuerrecht trägt sich hier ein, z. B.:
#     jahresabschluss.ABWEICHUNGS_QUELLEN.append(steuerrecht.abweichungen)
# Die Buchungen müssen je Buchungssatz ausgeglichen sein (Soll = Haben).
ABWEICHUNGS_QUELLEN: list[Callable[[sqlite3.Connection, str], Iterable[Abweichung]]] = []


def steuerliche_abweichungen(con: sqlite3.Connection, bis: str) -> list[Abweichung]:
    return [a for quelle in ABWEICHUNGS_QUELLEN for a in quelle(con, bis) if a.datum <= bis]


# ---------------------------------------------------------------------------
# Gliederung
# ---------------------------------------------------------------------------

# Bilanzposten: (Schlüssel, Seite, Gruppe, Bezeichnung, Kontenbereiche)
# Sonderfälle (saldenabhängig) regelt _bilanzposten().
BILANZ = [
    ("immateriell", "aktiv", "A. Anlagevermögen", "I. Immaterielle Vermögensgegenstände", [(0, 199)]),
    ("sachanlagen", "aktiv", "A. Anlagevermögen", "II. Sachanlagen", [(200, 799)]),
    ("finanzanlagen", "aktiv", "A. Anlagevermögen", "III. Finanzanlagen", [(800, 999)]),
    ("vorraete", "aktiv", "B. Umlaufvermögen", "I. Vorräte", [(1000, 1199)]),
    ("forderungen", "aktiv", "B. Umlaufvermögen", "II. Forderungen und sonstige Vermögensgegenstände", [(1200, 1499)]),
    ("wertpapiere", "aktiv", "B. Umlaufvermögen", "III. Wertpapiere", [(1500, 1599)]),
    ("liquide", "aktiv", "B. Umlaufvermögen", "IV. Kassenbestand, Guthaben bei Kreditinstituten", [(1600, 1899)]),
    ("arap", "aktiv", "C. Rechnungsabgrenzungsposten", "Aktive Rechnungsabgrenzung", [(1900, 1999)]),
    ("kapital", "passiv", "A. Eigenkapital", "I. Gezeichnetes Kapital", [(2900, 2919)]),
    ("kapitalruecklage", "passiv", "A. Eigenkapital", "II. Kapitalrücklage", [(2920, 2929)]),
    ("gewinnruecklagen", "passiv", "A. Eigenkapital", "III. Gewinnrücklagen", [(2930, 2969)]),
    ("vortrag", "passiv", "A. Eigenkapital", "IV. Gewinnvortrag / Verlustvortrag", [(2970, 2999), (2000, 2899)]),
    ("jahresergebnis", "passiv", "A. Eigenkapital", "V. Jahresüberschuss / Jahresfehlbetrag", []),
    ("rueckstellungen", "passiv", "B. Rückstellungen", "Rückstellungen", [(3000, 3099)]),
    ("verb_bank", "passiv", "C. Verbindlichkeiten", "Verbindlichkeiten gegenüber Kreditinstituten", [(3100, 3249)]),
    ("anzahlungen", "passiv", "C. Verbindlichkeiten", "Erhaltene Anzahlungen", [(3250, 3299)]),
    ("verb_lul", "passiv", "C. Verbindlichkeiten", "Verbindlichkeiten aus Lieferungen und Leistungen", [(3300, 3399)]),
    ("verb_sonstige", "passiv", "C. Verbindlichkeiten", "Sonstige Verbindlichkeiten", [(3400, 3899)]),
    ("prap", "passiv", "D. Rechnungsabgrenzungsposten", "Passive Rechnungsabgrenzung", [(3900, 3999)]),
]

# Vorsteuer- und Umsatzsteuerkonten, die miteinander verrechnet werden.
STEUER_VERRECHNUNG = [(1400, 1439), (3800, 3869)]
BANKKONTEN = [(1800, 1899)]

# GuV-Posten (§ 275 Abs. 2 HGB): (Schlüssel, Bezeichnung, Bereiche, Vorzeichen)
# Vorzeichen +1: Ertrag (Haben - Soll), -1: Aufwand (Soll - Haben)
GUV = [
    ("umsatz", "1. Umsatzerlöse", [(4000, 4799)], +1),
    ("bestand", "2. Bestandsveränderungen", [(4800, 4819)], +1),
    ("eigenleistung", "3. Andere aktivierte Eigenleistungen", [(4820, 4829)], +1),
    ("sonst_ertrag", "4. Sonstige betriebliche Erträge", [(4830, 4999)], +1),
    ("material", "5. Materialaufwand", [(5000, 5999)], -1),
    ("personal", "6. Personalaufwand", [(6000, 6199)], -1),
    ("abschreibung", "7. Abschreibungen", [(6200, 6299)], -1),
    ("sonst_aufwand", "8. Sonstige betriebliche Aufwendungen", [(6300, 6999)], -1),
    ("beteiligung", "9. Erträge aus Beteiligungen", [(7000, 7099)], +1),
    ("zinsertrag", "10. Sonstige Zinsen und ähnliche Erträge", [(7100, 7199)], +1),
    ("abschr_finanz", "11. Abschreibungen auf Finanzanlagen", [(7200, 7299)], -1),
    ("zinsaufwand", "12. Zinsen und ähnliche Aufwendungen", [(7300, 7599)], -1),
    ("ertragsteuern", "13. Steuern vom Einkommen und vom Ertrag", [(7600, 7649)], -1),
    ("sonst_steuern", "15. Sonstige Steuern", [(7650, 7699)], -1),
]


def _in(nr: int, bereiche) -> bool:
    return any(a <= nr <= b for a, b in bereiche)


def ist_erfolgskonto(konto: str) -> bool:
    return konto.isdigit() and 4000 <= int(konto) <= 7999


def guv_posten(konto: str) -> str | None:
    if not konto.isdigit():
        return None
    nr = int(konto)
    return next((k for k, _, bereiche, _ in GUV if _in(nr, bereiche)), None)


def _bilanzposten(konto: str, saldo: int) -> str | None:
    """Bilanzposten für ein Bestandskonto. saldo = Soll - Haben."""
    nr = int(konto)
    if _in(nr, BANKKONTEN) and saldo < 0:
        return "verb_bank"
    return next((k for k, _, _, _, bereiche in BILANZ if _in(nr, bereiche)), None)


# ---------------------------------------------------------------------------
# Ergebnis-Datenstrukturen
# ---------------------------------------------------------------------------

@dataclass
class KontoSaldo:
    konto: str
    name: str
    betrag: int  # positiv = so, wie der Posten ausgewiesen wird


@dataclass
class Posten:
    schluessel: str
    name: str
    betrag: int = 0
    konten: list[KontoSaldo] = field(default_factory=list)
    art: str = "posten"  # posten | zwischen | ergebnis
    erklaerung: str = ""


@dataclass
class Gruppe:
    name: str
    posten: list[Posten]

    @property
    def summe(self) -> int:
        return sum(p.betrag for p in self.posten)


@dataclass
class Abschluss:
    rechnungslegung: str
    stichtag: str            # yyyy-mm-dd
    aktiva: list[Gruppe]
    passiva: list[Gruppe]
    guv: list[Posten]
    jahresergebnis: int
    hat_daten: bool
    abweichungen: list[Abweichung]
    nicht_zugeordnet: list[KontoSaldo]
    hinweise: list[str]

    @property
    def summe_aktiva(self) -> int:
        return sum(g.summe for g in self.aktiva)

    @property
    def summe_passiva(self) -> int:
        return sum(g.summe for g in self.passiva)

    @property
    def ausgeglichen(self) -> bool:
        return self.summe_aktiva == self.summe_passiva

    @property
    def jahr(self) -> int:
        return int(self.stichtag[:4])

    @property
    def zeitraum(self) -> str:
        bis = self.stichtag
        return f"01.01.{bis[:4]} – {bis[8:10]}.{bis[5:7]}.{bis[:4]}"

    @property
    def stichtag_text(self) -> str:
        s = self.stichtag
        return f"{s[8:10]}.{s[5:7]}.{s[:4]}"

    @property
    def rechnungslegung_name(self) -> str:
        return RECHNUNGSLEGUNGEN[self.rechnungslegung]


# ---------------------------------------------------------------------------
# Berechnung
# ---------------------------------------------------------------------------

def monatsende(ym: str) -> str:
    j, m = int(ym[:4]), int(ym[5:7])
    naechster = date(j + m // 12, m % 12 + 1, 1)
    return (naechster - timedelta(days=1)).isoformat()


def stichtage(con: sqlite3.Connection, heute: date | None = None) -> list[str]:
    """Monate (yyyy-mm) zur Auswahl: vom ersten gebuchten Monat bis heute, neueste zuerst."""
    heute = heute or date.today()
    erster = con.execute("SELECT MIN(substr(datum, 1, 7)) FROM buchungen").fetchone()[0]
    letzter = con.execute("SELECT MAX(substr(datum, 1, 7)) FROM buchungen").fetchone()[0]
    bis = max(letzter or "", heute.strftime("%Y-%m"))
    von = erster or heute.strftime("%Y-%m")
    if int(bis[:4]) - int(von[:4]) > 10:  # Tippfehler im Datum nicht zu einer Riesenliste machen
        von = f"{int(bis[:4]) - 10}-01"
    monate, j, m = [], int(von[:4]), int(von[5:7])
    while f"{j:04d}-{m:02d}" <= bis:
        monate.append(f"{j:04d}-{m:02d}")
        j, m = (j + 1, 1) if m == 12 else (j, m + 1)
    return list(reversed(monate))


def _salden(con: sqlite3.Connection, bis: str, abweichungen: list[Abweichung]):
    """Salden (Soll - Haben) bis Stichtag: Bestandskonten gesamt, Erfolgskonten getrennt
    nach laufendem Jahr und Vorjahren."""
    jahr_beginn = f"{bis[:4]}-01-01"
    zeilen = [(r["datum"], r["konto"], r["soll_cent"] - r["haben_cent"]) for r in con.execute(
        "SELECT datum, konto, soll_cent, haben_cent FROM buchungen WHERE datum <= ?", (bis,))]
    zeilen += [(a.datum, a.konto, a.soll_cent - a.haben_cent) for a in abweichungen]
    bestand: dict[str, int] = defaultdict(int)
    erfolg_jahr: dict[str, int] = defaultdict(int)
    erfolg_vorjahre: dict[str, int] = defaultdict(int)
    for datum, konto, saldo in zeilen:
        if ist_erfolgskonto(konto):
            (erfolg_jahr if datum >= jahr_beginn else erfolg_vorjahre)[konto] += saldo
        else:
            bestand[konto] += saldo
    return bestand, erfolg_jahr, erfolg_vorjahre, bool(zeilen)


def guv_berechnen(erfolg: dict[str, int]) -> tuple[list[Posten], int, list[KontoSaldo]]:
    werte = {k: Posten(k, name) for k, name, _, _ in GUV}
    vorzeichen = {k: v for k, _, _, v in GUV}
    rest = []
    for konto, saldo in sorted(erfolg.items()):
        if not saldo:
            continue
        key = guv_posten(konto)
        if key is None:  # z. B. 7700-7999 Ergebnisverwendung
            rest.append(KontoSaldo(konto, konto_name(konto), -saldo))
            continue
        betrag = -saldo if vorzeichen[key] > 0 else saldo
        werte[key].betrag += betrag
        werte[key].konten.append(KontoSaldo(konto, konto_name(konto), betrag))

    def wert(k):
        return werte[k].betrag * vorzeichen[k]

    betrieb = sum(wert(k) for k in ["umsatz", "bestand", "eigenleistung", "sonst_ertrag",
                                    "material", "personal", "abschreibung", "sonst_aufwand"])
    finanz = sum(wert(k) for k in ["beteiligung", "zinsertrag", "abschr_finanz", "zinsaufwand"])
    nach_steuern = betrieb + finanz + wert("ertragsteuern")
    ergebnis = nach_steuern + wert("sonst_steuern") + sum(k.betrag for k in rest)

    def zeige(k):
        p = werte[k]
        return p.betrag or k in ("umsatz", "material", "personal", "abschreibung", "sonst_aufwand")

    zeilen = [werte[k] for k in ["umsatz", "bestand", "eigenleistung", "sonst_ertrag",
                                  "material", "personal", "abschreibung", "sonst_aufwand"] if zeige(k)]
    zeilen.append(Posten("betriebsergebnis", "Betriebsergebnis", betrieb, art="zwischen",
                         erklaerung="Posten 1 bis 8"))
    fin = [werte[k] for k in ["beteiligung", "zinsertrag", "abschr_finanz", "zinsaufwand"] if zeige(k)]
    if fin:
        zeilen += fin
        zeilen.append(Posten("finanzergebnis", "Finanzergebnis", finanz, art="zwischen",
                             erklaerung="Posten 9 bis 12"))
    if werte["ertragsteuern"].betrag:
        zeilen.append(werte["ertragsteuern"])
    zeilen.append(Posten("nach_steuern", "14. Ergebnis nach Steuern", nach_steuern, art="zwischen"))
    if werte["sonst_steuern"].betrag:
        zeilen.append(werte["sonst_steuern"])
    if rest:
        zeilen.append(Posten("rest", "Sonstige Erfolgskonten (nicht zugeordnet)", sum(k.betrag for k in rest),
                             konten=rest, erklaerung="Bitte prüfen, auf welchen GuV-Posten diese Konten gehören"))
    zeilen.append(Posten("jahresergebnis", "17. Jahresüberschuss / Jahresfehlbetrag", ergebnis, art="ergebnis"))
    return zeilen, ergebnis, rest


def berechnen(con: sqlite3.Connection, monat: str | None = None,
              rechnungslegung: str = "handelsrecht") -> Abschluss:
    """Bilanz zum Monatsende und GuV vom 1.1. bis dahin.

    Ohne Monat: der aktuelle Monat (bzw. der letzte gebuchte, falls später).
    """
    if rechnungslegung not in RECHNUNGSLEGUNGEN:
        rechnungslegung = "handelsrecht"
    monat = monat or stichtage(con)[0]
    bis = monatsende(monat)

    alle_abw = steuerliche_abweichungen(con, bis)
    abw = alle_abw if rechnungslegung == "steuerrecht" else []
    bestand, erfolg_jahr, erfolg_vorjahre, hat_daten = _salden(con, bis, abw)
    guv, ergebnis, _ = guv_berechnen(erfolg_jahr)

    posten = {k: Posten(k, name) for k, _, _, name, _ in BILANZ}
    nicht_zugeordnet = []

    def buchen(key: str, konto: str, name: str, saldo: int):
        seite = next(s for k, s, *_ in BILANZ if k == key)
        betrag = saldo if seite == "aktiv" else -saldo
        posten[key].betrag += betrag
        posten[key].konten.append(KontoSaldo(konto, name, betrag))

    steuer = 0
    steuer_konten = []
    for konto, saldo in sorted(bestand.items()):
        if not saldo:
            continue
        if not konto.isdigit() or int(konto) >= 8000:
            nicht_zugeordnet.append(KontoSaldo(konto, konto_name(konto), saldo))
            continue
        if _in(int(konto), STEUER_VERRECHNUNG):
            steuer += saldo
            steuer_konten.append(konto)
            continue
        key = _bilanzposten(konto, saldo)
        if key is None:
            nicht_zugeordnet.append(KontoSaldo(konto, konto_name(konto), saldo))
            continue
        buchen(key, konto, konto_name(konto), saldo)
    if steuer:
        name = "Umsatzsteuer-Verrechnung (" + ", ".join(steuer_konten) + ")"
        buchen("forderungen" if steuer > 0 else "verb_sonstige", "USt", name, steuer)

    vortrag = -sum(erfolg_vorjahre.values())
    if vortrag:
        posten["vortrag"].betrag += vortrag
        posten["vortrag"].konten.append(KontoSaldo("", "Ergebnis der Vorjahre (noch nicht umgebucht)", vortrag))
    posten["jahresergebnis"].betrag = ergebnis
    posten["jahresergebnis"].erklaerung = "aus der GuV"

    # Nicht zuordenbare Konten trotzdem zeigen, damit die Bilanz aufgeht.
    if nicht_zugeordnet:
        akt = [k for k in nicht_zugeordnet if k.betrag > 0]
        pas = [KontoSaldo(k.konto, k.name, -k.betrag) for k in nicht_zugeordnet if k.betrag < 0]
        if akt:
            posten["na_aktiv"] = Posten("na_aktiv", "Nicht zugeordnete Konten", sum(k.betrag for k in akt), akt)
        if pas:
            posten["na_passiv"] = Posten("na_passiv", "Nicht zugeordnete Konten", sum(k.betrag for k in pas), pas)

    def gruppen(seite: str) -> list[Gruppe]:
        res: dict[str, list[Posten]] = {}
        for k, s, gruppe, _, _ in BILANZ:
            if s != seite:
                continue
            p = posten[k]
            if p.betrag or p.konten or k in ("kapital", "jahresergebnis", "liquide"):
                res.setdefault(gruppe, []).append(p)
        na = posten.get("na_aktiv" if seite == "aktiv" else "na_passiv")
        if na:
            res["Prüfen"] = [na]
        return [Gruppe(n, p) for n, p in res.items()]

    hinweise = []
    if alle_abw and rechnungslegung == "einheitsbilanz":
        hinweise.append(f"Es gibt {len(alle_abw)} steuerliche Abweichungsbuchung(en). Eine Einheitsbilanz "
                        "setzt voraus, dass Handels- und Steuerbilanz gleich sind. Gezeigt wird die Handelsbilanz; "
                        "für die Steuerbilanz bitte \"Steuerrecht\" wählen.")
    if rechnungslegung == "steuerrecht" and not alle_abw:
        hinweise.append("Bisher gibt es keine steuerlichen Abweichungen. Die Steuerbilanz entspricht daher "
                        "der Handelsbilanz. Abweichungen kommen später aus der Kategorie Steuerrecht.")
    kasse_minus = [k.konto for k in posten["liquide"].konten if k.betrag < 0 and k.konto.isdigit() and int(k.konto) < 1800]
    if kasse_minus:
        hinweise.append(f"Die Kasse ({', '.join(kasse_minus)}) ist im Minus. Eine Kasse kann nicht weniger als 0 € "
                        "enthalten, bitte die Kassenbuchungen prüfen.")
    if hat_daten and not posten["kapital"].betrag:
        hinweise.append("Das Stammkapital ist noch nicht gebucht (Konto 2900 Gezeichnetes Kapital), "
                        "deshalb fehlt es im Eigenkapital.")
    if nicht_zugeordnet:
        hinweise.append("Einige Konten passen in keinen Bilanzposten (siehe \"Prüfen\"). "
                        "Bitte prüfen, ob die Kontonummern stimmen.")

    return Abschluss(
        rechnungslegung=rechnungslegung, stichtag=bis,
        aktiva=gruppen("aktiv"), passiva=gruppen("passiv"),
        guv=guv, jahresergebnis=ergebnis, hat_daten=hat_daten,
        abweichungen=abw if rechnungslegung == "steuerrecht" else alle_abw,
        nicht_zugeordnet=nicht_zugeordnet, hinweise=hinweise,
    )


def ueberleitung(con: sqlite3.Connection, monat: str) -> dict:
    """Handelsrechtliches Ergebnis -> steuerliches Ergebnis (für die Steuerrecht-Sicht)."""
    h = berechnen(con, monat, "handelsrecht").jahresergebnis
    s = berechnen(con, monat, "steuerrecht").jahresergebnis
    return dict(handelsrecht=h, steuerrecht=s, differenz=s - h)


def monat_name(ym: str) -> str:
    return f"{MONATE[int(ym[5:7]) - 1]} {ym[:4]}"
