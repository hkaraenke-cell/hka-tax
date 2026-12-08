"""Lohnabrechnung: Mitarbeiter, monatliche Abrechnung, Lohnbuchungen, Lohnsteuer- und SV-Übersicht.

Erste Version. ANNAHMEN (bitte von einem Lohnprofi prüfen lassen):
  - Rechenwerte 2026 (siehe unten). Lohnsteuer nach Programmablaufplan 2026 (lohnsteuer.py).
  - Nur laufender Monatslohn, keine Einmalzahlungen, Sachbezüge, Dienstwagen, Teilmonate.
  - SV-Beiträge je Zweig kaufmännisch auf Cent gerundet, AN- und AG-Anteil getrennt.
  - Übergangsbereich (Midijob 603,01–2.000 €) vereinfacht: PV-Zuschlag/-Abschläge auf die
    beitragspflichtige Einnahme, Rest nach den Formeln aus § 20 Abs. 2a SGB IV.
  - Minijob: gewerblich, gesetzlich krankenversichert, pauschale Lohnsteuer 2 % trägt der Arbeitgeber.
  - Gesellschafter-Geschäftsführer: sozialversicherungsfrei, Kranken-/Pflegeversicherung selbst bezahlt,
    steuerfreier Arbeitgeberzuschuss wird mit dem Gehalt ausgezahlt.
  - Keine elektronischen Meldungen (DEÜV, Beitragsnachweise, Lohnsteuer-Anmeldung über ELSTER).
"""

import json
import re
import sqlite3
from calendar import monthrange
from dataclasses import asdict, dataclass, field
from datetime import date
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal

from . import buchhaltung as bh
from .lohnsteuer import LStEingabe
from .lohnsteuer import berechnen as lst_berechnen

D = Decimal

SCHEMA = """
CREATE TABLE IF NOT EXISTS mitarbeiter (
    id                 INTEGER PRIMARY KEY,
    name               TEXT NOT NULL,
    anschrift          TEXT NOT NULL DEFAULT '',
    personalnr         TEXT NOT NULL DEFAULT '',
    geburtsdatum       TEXT NOT NULL DEFAULT '',
    eintritt           TEXT NOT NULL DEFAULT '',
    austritt           TEXT NOT NULL DEFAULT '',
    steuer_id          TEXT NOT NULL DEFAULT '',
    sv_nummer          TEXT NOT NULL DEFAULT '',
    iban               TEXT NOT NULL DEFAULT '',
    art                TEXT NOT NULL DEFAULT 'angestellt',   -- angestellt | minijob | gf
    steuerklasse       INTEGER NOT NULL DEFAULT 1,
    kinderfreibetraege REAL NOT NULL DEFAULT 0,
    konfession         TEXT NOT NULL DEFAULT '',             -- '' | ev | rk
    bundesland         TEXT NOT NULL DEFAULT 'NW',
    krankenkasse       TEXT NOT NULL DEFAULT '',
    kv_art             TEXT NOT NULL DEFAULT 'gesetzlich',   -- gesetzlich | freiwillig | privat
    zusatzbeitrag      REAL NOT NULL DEFAULT 2.9,
    rv_pflicht         INTEGER NOT NULL DEFAULT 1,
    av_pflicht         INTEGER NOT NULL DEFAULT 1,
    hat_kinder         INTEGER NOT NULL DEFAULT 0,
    kinder_unter_25    INTEGER NOT NULL DEFAULT 0,
    pkv_beitrag_cent   INTEGER NOT NULL DEFAULT 0,
    kv_zuschuss_cent   INTEGER NOT NULL DEFAULT 0,
    u1_satz            REAL NOT NULL DEFAULT 1.6,
    u2_satz            REAL NOT NULL DEFAULT 0.44,
    brutto_cent        INTEGER NOT NULL DEFAULT 0,
    erstellt_am        TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS lohnabrechnungen (
    id             INTEGER PRIMARY KEY,
    mitarbeiter_id INTEGER NOT NULL REFERENCES mitarbeiter(id),
    monat          TEXT NOT NULL,                 -- yyyy-mm
    ergebnis       TEXT NOT NULL,                 -- JSON der Berechnung
    beleg_id       INTEGER REFERENCES belege(id),
    datei          TEXT,
    erstellt_am    TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (mitarbeiter_id, monat)
);
"""

# ---------- Rechenwerte 2026 ----------
BBG_KV = 581250            # Beitragsbemessungsgrenze KV/PV monatlich (Cent)
BBG_RV = 845000            # Beitragsbemessungsgrenze RV/ALV monatlich (Cent)
KV_SATZ = D("14.6")
PV_SATZ = D("3.6")
PV_AG_SACHSEN = D("1.3")
PV_ZUSCHLAG_KINDERLOS = D("0.6")
PV_ABSCHLAG_JE_KIND = D("0.25")
RV_SATZ = D("18.6")
AV_SATZ = D("2.6")
INSOLVENZ_SATZ = D("0.15")
MINIJOB_GRENZE = 60300
MIDIJOB_OBERGRENZE = 200000
MIDIJOB_F = D("0.6619")
MINIJOB_KV, MINIJOB_RV, MINIJOB_RV_AN, MINIJOB_STEUER = D(13), D(15), D("3.6"), D(2)
MINIJOB_U1, MINIJOB_U2 = D("0.8"), D("0.22")
KIST_8_PROZENT = {"BW", "BY"}

BUNDESLAENDER = {
    "BW": "Baden-Württemberg", "BY": "Bayern", "BE": "Berlin", "BB": "Brandenburg", "HB": "Bremen",
    "HH": "Hamburg", "HE": "Hessen", "MV": "Mecklenburg-Vorpommern", "NI": "Niedersachsen",
    "NW": "Nordrhein-Westfalen", "RP": "Rheinland-Pfalz", "SL": "Saarland", "SN": "Sachsen",
    "ST": "Sachsen-Anhalt", "SH": "Schleswig-Holstein", "TH": "Thüringen",
}
ARTEN = {
    "angestellt": "Angestellte(r), sozialversicherungspflichtig",
    "minijob": "Minijob (bis 603 € im Monat)",
    "gf": "Gesellschafter-Geschäftsführer(in), sozialversicherungsfrei",
}
KV_ARTEN = {"gesetzlich": "gesetzlich pflichtversichert", "freiwillig": "gesetzlich freiwillig (zahlt selbst)",
            "privat": "privat versichert"}

# SKR04-Konten der Lohnbuchung (ANNAHME, mit der Steuerberatung abgleichen)
KONTO_GEHALT = {"angestellt": "6020", "gf": "6024", "minijob": "6035"}
KONTO_SOZ_GESETZLICH = "6110"
KONTO_SOZ_FREIWILLIG = "6130"
KONTO_PAUSCHSTEUER = "6040"
KONTO_VERB_LOHN = "3720"
KONTO_VERB_STEUER = "3730"
KONTO_VERB_SV = "3740"

HINWEIS_PROFI = ("Vorläufige Berechnung: Bitte vor dem ersten echten Einsatz von einem Lohnprofi prüfen lassen. "
                 "Elektronische Meldungen (DEÜV, Beitragsnachweise, Lohnsteuer-Anmeldung über ELSTER) "
                 "macht das Programm noch nicht.")


def einrichten(con: sqlite3.Connection) -> None:
    con.executescript(SCHEMA)
    spalten = {r["name"] for r in con.execute("PRAGMA table_info(vorschlaege)")}
    if "zeilen_json" not in spalten:
        # Mehrzeilige Buchung (Splittbuchung), z. B. Lohnbuchung. Leer = normale Buchung.
        con.execute("ALTER TABLE vorschlaege ADD COLUMN zeilen_json TEXT")
    con.commit()


# ---------- Hilfen ----------

def _cent(basis_cent: int | Decimal, satz_prozent: Decimal) -> int:
    return int((D(basis_cent) * satz_prozent / 100).quantize(D(1), rounding=ROUND_HALF_UP))


def monat_ende(monat: str) -> str:
    j, m = int(monat[:4]), int(monat[5:7])
    return f"{monat}-{monthrange(j, m)[1]:02d}"


def alter_am(geburtsdatum: str, stichtag: str) -> int | None:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", geburtsdatum or ""):
        return None
    g, s = date.fromisoformat(geburtsdatum), date.fromisoformat(stichtag)
    return s.year - g.year - ((s.month, s.day) < (g.month, g.day))


def kist_satz(bundesland: str) -> Decimal:
    return D(8) if bundesland in KIST_8_PROZENT else D(9)


# ---------- Mitarbeiter ----------

FELDER = ["name", "anschrift", "personalnr", "geburtsdatum", "eintritt", "austritt", "steuer_id", "sv_nummer",
          "iban", "art", "steuerklasse", "kinderfreibetraege", "konfession", "bundesland", "krankenkasse", "kv_art",
          "zusatzbeitrag", "rv_pflicht", "av_pflicht", "hat_kinder", "kinder_unter_25", "pkv_beitrag_cent",
          "kv_zuschuss_cent", "u1_satz", "u2_satz", "brutto_cent"]


def _zahl(text, name: str, ganz: bool = False, mini: float = 0, maxi: float = 1e9):
    t = str(text).strip().replace(",", ".") or "0"
    try:
        wert = int(t) if ganz else float(t)
    except ValueError:
        raise bh.Fehler(f"„{text}“ ist bei {name} keine gültige Zahl.") from None
    if not mini <= wert <= maxi:
        raise bh.Fehler(f"{name} muss zwischen {mini:g} und {maxi:g} liegen.")
    return wert


def _betrag(text: str, pflicht: bool = False) -> int:
    if not str(text).strip():
        if pflicht:
            raise bh.Fehler("Bitte das monatliche Bruttogehalt angeben.")
        return 0
    return bh.parse_betrag(str(text))


def mitarbeiter_aus_formular(f: dict) -> dict:
    """Prüft die Eingaben der Stammdaten-Maske und wandelt sie in Datenbankwerte um."""
    m = {k: str(f.get(k, "")).strip() for k in FELDER}
    if not m["name"]:
        raise bh.Fehler("Bitte den Namen angeben.")
    if m["art"] not in ARTEN:
        raise bh.Fehler("Unbekannte Beschäftigungsart.")
    if m["kv_art"] not in KV_ARTEN:
        raise bh.Fehler("Unbekannte Krankenversicherung.")
    if m["konfession"] not in ("", "ev", "rk"):
        raise bh.Fehler("Unbekannte Konfession.")
    if m["bundesland"] not in BUNDESLAENDER:
        raise bh.Fehler("Bitte das Bundesland der Betriebsstätte wählen.")
    for feld in ("geburtsdatum", "eintritt", "austritt"):
        if m[feld] and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", m[feld]):
            raise bh.Fehler("Bitte gültige Datumsangaben verwenden.")
    m["steuerklasse"] = _zahl(m["steuerklasse"] or 1, "Steuerklasse", True, 1, 6)
    m["kinderfreibetraege"] = _zahl(m["kinderfreibetraege"], "Kinderfreibeträge", False, 0, 20)
    if m["kinderfreibetraege"] * 2 != int(m["kinderfreibetraege"] * 2):
        raise bh.Fehler("Kinderfreibeträge gehen in halben Schritten (0,5 / 1 / 1,5 …).")
    m["zusatzbeitrag"] = _zahl(m["zusatzbeitrag"] or 2.9, "Zusatzbeitrag", False, 0, 10)
    m["u1_satz"] = _zahl(m["u1_satz"], "Umlage U1", False, 0, 10)
    m["u2_satz"] = _zahl(m["u2_satz"], "Umlage U2", False, 0, 10)
    m["kinder_unter_25"] = _zahl(m["kinder_unter_25"], "Kinder unter 25", True, 0, 20)
    for feld in ("rv_pflicht", "av_pflicht", "hat_kinder"):
        m[feld] = 1 if m[feld] in ("1", "on", "true") else 0
    if m["kinder_unter_25"]:
        m["hat_kinder"] = 1
    m["brutto_cent"] = _betrag(f.get("brutto", ""), pflicht=True)
    m["pkv_beitrag_cent"] = _betrag(f.get("pkv_beitrag", ""))
    m["kv_zuschuss_cent"] = _betrag(f.get("kv_zuschuss", ""))
    if m["art"] == "gf":
        m["rv_pflicht"] = m["av_pflicht"] = 0
        if m["kv_art"] == "gesetzlich":
            m["kv_art"] = "freiwillig"   # SV-freie GF sind nicht pflichtversichert
        m["u1_satz"] = m["u2_satz"] = 0
    if m["art"] == "minijob":
        m["av_pflicht"] = 0
        m["steuerklasse"] = 1
    return m


def mitarbeiter_speichern(con: sqlite3.Connection, daten: dict, mid: int | None = None) -> int:
    werte = [daten[k] for k in FELDER]
    if mid:
        con.execute(f"UPDATE mitarbeiter SET {', '.join(k + '=?' for k in FELDER)} WHERE id=?", werte + [mid])
    else:
        mid = con.execute(f"INSERT INTO mitarbeiter ({', '.join(FELDER)}) VALUES ({', '.join('?' * len(FELDER))})",
                          werte).lastrowid
    con.commit()
    return mid


def mitarbeiter_liste(con: sqlite3.Connection) -> list[dict]:
    return [dict(r) for r in con.execute("SELECT * FROM mitarbeiter ORDER BY austritt != '', name")]


def mitarbeiter_laden(con: sqlite3.Connection, mid: int) -> dict:
    r = con.execute("SELECT * FROM mitarbeiter WHERE id=?", (mid,)).fetchone()
    if not r:
        raise bh.Fehler("Mitarbeiter nicht gefunden.")
    return dict(r)


def aktiv_im_monat(m: dict, monat: str) -> bool:
    return (not m["eintritt"] or m["eintritt"] <= monat_ende(monat)) and \
           (not m["austritt"] or m["austritt"] >= f"{monat}-01")


# ---------- Berechnung ----------

@dataclass
class Abrechnung:
    monat: str
    name: str
    art: str
    brutto: int
    lohnsteuer: int = 0
    soli: int = 0
    kirchensteuer: int = 0
    konfession: str = ""
    kv_an: int = 0
    pv_an: int = 0
    rv_an: int = 0
    av_an: int = 0
    kv_ag: int = 0
    pv_ag: int = 0
    rv_ag: int = 0
    av_ag: int = 0
    u1: int = 0
    u2: int = 0
    insolvenz: int = 0
    pausch_steuer: int = 0       # Minijob: 2 % pauschale Lohnsteuer (Arbeitgeber)
    kv_zuschuss: int = 0         # steuerfreier AG-Zuschuss zur KV/PV (wird ausgezahlt)
    pkv_beitrag: int = 0
    krankenkasse: str = ""
    hinweise: list[str] = field(default_factory=list)

    @property
    def steuern_an(self) -> int:
        return self.lohnsteuer + self.soli + self.kirchensteuer

    @property
    def sv_an(self) -> int:
        return self.kv_an + self.pv_an + self.rv_an + self.av_an

    @property
    def sv_ag(self) -> int:
        return self.kv_ag + self.pv_ag + self.rv_ag + self.av_ag + self.u1 + self.u2 + self.insolvenz

    @property
    def netto(self) -> int:
        return self.brutto - self.steuern_an - self.sv_an

    @property
    def auszahlung(self) -> int:
        return self.netto + self.kv_zuschuss

    @property
    def gesamtkosten(self) -> int:
        return self.brutto + self.sv_ag + self.pausch_steuer + self.kv_zuschuss

    def als_dict(self) -> dict:
        d = asdict(self)
        for k in ("steuern_an", "sv_an", "sv_ag", "netto", "auszahlung", "gesamtkosten"):
            d[k] = getattr(self, k)
        return d

    @classmethod
    def aus_dict(cls, d: dict) -> "Abrechnung":
        felder = cls.__dataclass_fields__
        return cls(**{k: v for k, v in d.items() if k in felder})


def berechnen(m: dict, monat: str, brutto_cent: int | None = None) -> Abrechnung:
    brutto = m["brutto_cent"] if brutto_cent is None else brutto_cent
    a = Abrechnung(monat=monat, name=m["name"], art=m["art"], brutto=brutto, konfession=m["konfession"],
                   krankenkasse=m["krankenkasse"])
    if brutto <= 0:
        raise bh.Fehler(f"{m['name']}: Bruttogehalt fehlt.")

    if m["art"] == "minijob":
        _minijob(m, a)
        return a

    gesetzlich = m["kv_art"] == "gesetzlich" and m["art"] == "angestellt"
    alter = alter_am(m["geburtsdatum"], monat_ende(monat))
    kinderlos_zuschlag = gesetzlich and not m["hat_kinder"] and (alter is None or alter >= 23)
    if gesetzlich and not m["hat_kinder"] and alter is None:
        a.hinweise.append("Geburtsdatum fehlt: Kinderlosenzuschlag zur Pflegeversicherung wurde angenommen.")
    abschlaege = min(max(m["kinder_unter_25"] - 1, 0), 4) if m["hat_kinder"] else 0

    # Lohnsteuer, Soli, Kirchensteuer (PAP 2026)
    privat = m["kv_art"] == "privat"
    lst = lst_berechnen(LStEingabe(
        re4_cent=brutto, stkl=m["steuerklasse"], zkf=D(str(m["kinderfreibetraege"])),
        r=1 if m["konfession"] else 0, krv=0 if m["rv_pflicht"] else 1, alv=0 if m["av_pflicht"] else 1,
        pkv=1 if privat else 0, kvz=D(str(m["zusatzbeitrag"])), pvs=1 if m["bundesland"] == "SN" else 0,
        pvz=1 if kinderlos_zuschlag else 0, pva=D(abschlaege),
        pkpv_cent=m["pkv_beitrag_cent"] if privat else 0, pkpvagz_cent=m["kv_zuschuss_cent"] if privat else 0))
    a.lohnsteuer, a.soli = lst.lst_cent, lst.solz_cent
    if m["konfession"]:
        a.kirchensteuer = int((D(lst.bk_cent) * kist_satz(m["bundesland"]) / 100).quantize(D(1), rounding=ROUND_DOWN))

    # Sozialversicherung
    midijob = m["art"] == "angestellt" and MINIJOB_GRENZE < brutto <= MIDIJOB_OBERGRENZE
    if midijob:
        g, o = D(MINIJOB_GRENZE), D(MIDIJOB_OBERGRENZE)
        be_ges = MIDIJOB_F * g + (o / (o - g) - g / (o - g) * MIDIJOB_F) * (D(brutto) - g)
        be_an = o / (o - g) * (D(brutto) - g)
        a.hinweise.append("Übergangsbereich (Midijob): reduzierte Arbeitnehmerbeiträge, vereinfacht berechnet.")
    else:
        be_ges = be_an = None

    def zweig(bbg: int, satz_an: Decimal, satz_ag: Decimal, zuschlag_an: Decimal = D(0)) -> tuple[int, int]:
        if be_ges is not None:
            gesamt = _cent(be_ges, satz_an + satz_ag)
            an = _cent(be_an, satz_an)
            return an + _cent(be_ges, zuschlag_an), gesamt - an
        basis = min(brutto, bbg)
        return _cent(basis, satz_an + zuschlag_an), _cent(basis, satz_ag)

    if gesetzlich:
        kv_halb = KV_SATZ / 2 + D(str(m["zusatzbeitrag"])) / 2
        a.kv_an, a.kv_ag = zweig(BBG_KV, kv_halb, kv_halb)
        pv_ag = PV_AG_SACHSEN if m["bundesland"] == "SN" else PV_SATZ / 2
        pv_an = PV_SATZ - pv_ag
        zuschlag = PV_ZUSCHLAG_KINDERLOS if kinderlos_zuschlag else -PV_ABSCHLAG_JE_KIND * abschlaege
        a.pv_an, a.pv_ag = zweig(BBG_KV, pv_an, pv_ag, zuschlag)
    else:
        a.kv_zuschuss = m["kv_zuschuss_cent"]
        a.pkv_beitrag = m["pkv_beitrag_cent"]
        if m["art"] == "angestellt":
            a.hinweise.append("Kranken-/Pflegeversicherung zahlt der Mitarbeiter selbst; "
                              "der Arbeitgeberzuschuss wird steuerfrei mit ausgezahlt.")
    if m["rv_pflicht"]:
        a.rv_an, a.rv_ag = zweig(BBG_RV, RV_SATZ / 2, RV_SATZ / 2)
    if m["av_pflicht"]:
        a.av_an, a.av_ag = zweig(BBG_RV, AV_SATZ / 2, AV_SATZ / 2)
    if m["art"] == "angestellt":
        basis = min(brutto, BBG_RV)
        a.u1 = _cent(basis, D(str(m["u1_satz"])))
        a.u2 = _cent(basis, D(str(m["u2_satz"])))
        a.insolvenz = _cent(basis, INSOLVENZ_SATZ)
    if m["art"] == "gf":
        a.hinweise.append("Sozialversicherungsfrei angenommen (Gesellschafter-Geschäftsführer). "
                          "Den Status sollte die Deutsche Rentenversicherung per Statusfeststellung bestätigt haben.")
    return a


def _minijob(m: dict, a: Abrechnung) -> None:
    b = a.brutto
    if b > MINIJOB_GRENZE:
        a.hinweise.append("Achtung: mehr als 603 € im Monat. Das ist kein Minijob mehr (Übergangsbereich).")
    a.krankenkasse = "Minijob-Zentrale"
    if m["kv_art"] == "gesetzlich":
        a.kv_ag = _cent(b, MINIJOB_KV)
    a.rv_ag = _cent(b, MINIJOB_RV)
    if m["rv_pflicht"]:
        a.rv_an = _cent(b, MINIJOB_RV_AN)
    a.u1 = _cent(b, MINIJOB_U1)
    a.u2 = _cent(b, MINIJOB_U2)
    a.insolvenz = _cent(b, INSOLVENZ_SATZ)
    a.pausch_steuer = _cent(b, MINIJOB_STEUER)
    a.hinweise.append("Minijob: pauschale Abgaben gehen gesammelt an die Minijob-Zentrale.")


# ---------- Buchungssatz ----------

def buchungszeilen(a: Abrechnung) -> list[bh.Zeile]:
    """Lohnbuchung nach SKR04 als Splittbuchung (eine Buchungsnummer)."""
    gehalt = KONTO_GEHALT[a.art]
    zeilen = [bh.Zeile(gehalt, a.brutto, 0)]
    soz_konto = KONTO_SOZ_GESETZLICH if a.art == "angestellt" else KONTO_SOZ_FREIWILLIG
    if a.kv_zuschuss:
        zeilen.append(bh.Zeile(soz_konto, a.kv_zuschuss, 0))
    if a.sv_ag:
        zeilen.append(bh.Zeile(KONTO_SOZ_GESETZLICH, a.sv_ag, 0))
    if a.pausch_steuer:
        zeilen.append(bh.Zeile(KONTO_PAUSCHSTEUER, a.pausch_steuer, 0))
    zeilen.append(bh.Zeile(KONTO_VERB_LOHN, 0, a.auszahlung))
    if a.steuern_an:
        zeilen.append(bh.Zeile(KONTO_VERB_STEUER, 0, a.steuern_an))
    sv_gesamt = a.sv_an + a.sv_ag + a.pausch_steuer
    if sv_gesamt:
        zeilen.append(bh.Zeile(KONTO_VERB_SV, 0, sv_gesamt))
    soll = sum(z.soll_cent for z in zeilen)
    haben = sum(z.haben_cent for z in zeilen)
    if soll != haben:
        raise bh.Fehler("Lohnbuchung geht nicht auf (Soll ≠ Haben).")
    return [z for z in zeilen if z.soll_cent or z.haben_cent]


# ---------- Abrechnen ----------

def abrechnung_anlegen(con: sqlite3.Connection, mid: int, monat: str, brutto_cent: int | None,
                       pdf_erzeugen=None) -> int:
    """Rechnet einen Mitarbeiter für einen Monat ab und legt die Lohnbuchung zur Freigabe vor."""
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", monat):
        raise bh.Fehler("Bitte einen gültigen Monat wählen.")
    m = mitarbeiter_laden(con, mid)
    alt = con.execute("SELECT id FROM lohnabrechnungen WHERE mitarbeiter_id=? AND monat=?", (mid, monat)).fetchone()
    if alt:
        raise bh.Fehler(f"{m['name']} ist für {monat_name(monat)} schon abgerechnet. "
                        "Zum Neuberechnen die Abrechnung erst löschen.")
    a = berechnen(m, monat, brutto_cent)
    zeilen = buchungszeilen(a)
    datei = pdf_erzeugen(m, a) if pdf_erzeugen else None
    belegnr = f"LA-{monat}-{m['personalnr'] or mid}"
    beleg_id = con.execute(
        "INSERT INTO belege (belegnr, datum, art, partner, beschreibung, brutto_cent, zahlungsart, datei)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (belegnr, monat_ende(monat), "eingang", f"Lohn {m['name']}", f"Lohnabrechnung {monat_name(monat)}",
         a.gesamtkosten, "kasse", datei)).lastrowid
    hinweise = [HINWEIS_PROFI] + a.hinweise
    con.execute(
        "INSERT INTO vorschlaege (beleg_id, soll, haben, bu, buchungstext, begruendung, hinweise, sicherheit,"
        " zeilen_json) VALUES (?,?,?,?,?,?,?,?,?)",
        (beleg_id, zeilen[0].konto, KONTO_VERB_LOHN, "", f"Lohn {monat[5:7]}/{monat[:4]} {m['name']}"[:60],
         "Lohnbuchung aus der Lohnabrechnung", "\n".join(hinweise), 80,
         json.dumps([[z.konto, z.soll_cent, z.haben_cent] for z in zeilen])))
    lid = con.execute(
        "INSERT INTO lohnabrechnungen (mitarbeiter_id, monat, ergebnis, beleg_id, datei) VALUES (?,?,?,?,?)",
        (mid, monat, json.dumps(a.als_dict()), beleg_id, datei)).lastrowid
    con.commit()
    return lid


def abrechnung_loeschen(con: sqlite3.Connection, lid: int) -> None:
    r = con.execute(
        "SELECT l.beleg_id, (SELECT status FROM vorschlaege v WHERE v.beleg_id = l.beleg_id) AS status"
        " FROM lohnabrechnungen l WHERE l.id=?", (lid,)).fetchone()
    if not r:
        raise bh.Fehler("Lohnabrechnung nicht gefunden.")
    if r["status"] == "freigegeben":
        raise bh.Fehler("Die Lohnbuchung ist schon freigegeben und steht im Journal. Löschen geht nicht mehr.")
    if r["beleg_id"] and con.execute(
            "SELECT 1 FROM buchungen b JOIN vorschlaege v ON v.id = b.vorschlag_id WHERE v.beleg_id=?",
            (r["beleg_id"],)).fetchone():
        raise bh.Fehler("Diese Lohnbuchung war schon im Journal und wurde storniert. Bitte unter „Prüfen & freigeben“ "
                        "korrigieren und neu freigeben oder ablehnen, statt die Abrechnung zu löschen.")
    con.execute("DELETE FROM lohnabrechnungen WHERE id=?", (lid,))
    if r["beleg_id"]:
        con.execute("DELETE FROM vorschlaege WHERE beleg_id=?", (r["beleg_id"],))
        con.execute("DELETE FROM belege WHERE id=?", (r["beleg_id"],))
    con.commit()


def abrechnungen(con: sqlite3.Connection, monat: str) -> list[dict]:
    rows = con.execute(
        "SELECT l.*, m.name, m.art, (SELECT status FROM vorschlaege v WHERE v.beleg_id = l.beleg_id) AS status"
        " FROM lohnabrechnungen l JOIN mitarbeiter m ON m.id = l.mitarbeiter_id WHERE l.monat=? ORDER BY m.name",
        (monat,)).fetchall()
    erg = []
    for r in rows:
        d = dict(r)
        d["a"] = Abrechnung.aus_dict(json.loads(r["ergebnis"]))
        erg.append(d)
    return erg


def abrechnung_laden(con: sqlite3.Connection, lid: int) -> tuple[dict, Abrechnung]:
    r = con.execute("SELECT * FROM lohnabrechnungen WHERE id=?", (lid,)).fetchone()
    if not r:
        raise bh.Fehler("Lohnabrechnung nicht gefunden.")
    return dict(r), Abrechnung.aus_dict(json.loads(r["ergebnis"]))


# ---------- Übersicht: Lohnsteuer-Anmeldung und SV-Beiträge ----------

@dataclass
class Monatsuebersicht:
    monat: str
    zahl_arbeitnehmer: int = 0
    abrechnungen: int = 0
    lohnsteuer: int = 0
    soli: int = 0
    kist_ev: int = 0
    kist_rk: int = 0
    pauschsteuer_minijob: int = 0
    sv_je_kasse: dict = field(default_factory=dict)   # Kasse -> {kv, pv, rv, av, u1, u2, insolvenz, pausch, summe}
    nicht_freigegeben: int = 0

    @property
    def lsta_gesamt(self) -> int:
        return self.lohnsteuer + self.soli + self.kist_ev + self.kist_rk

    @property
    def sv_gesamt(self) -> int:
        return sum(k["summe"] for k in self.sv_je_kasse.values())


def uebersicht(con: sqlite3.Connection, monat: str) -> Monatsuebersicht:
    u = Monatsuebersicht(monat)
    for r in abrechnungen(con, monat):
        a = r["a"]
        if r["status"] != "freigegeben":
            u.nicht_freigegeben += 1
        if a.art != "minijob":   # Minijobs mit 2 % Pauschsteuer laufen über die Minijob-Zentrale
            u.zahl_arbeitnehmer += 1
        u.abrechnungen += 1
        u.lohnsteuer += a.lohnsteuer
        u.soli += a.soli
        if a.konfession == "ev":
            u.kist_ev += a.kirchensteuer
        elif a.konfession == "rk":
            u.kist_rk += a.kirchensteuer
        u.pauschsteuer_minijob += a.pausch_steuer
        if a.sv_an or a.sv_ag or a.pausch_steuer:
            k = u.sv_je_kasse.setdefault(a.krankenkasse or "(Krankenkasse fehlt)", dict.fromkeys(
                ("kv", "pv", "rv", "av", "u1", "u2", "insolvenz", "pausch", "summe"), 0))
            k["kv"] += a.kv_an + a.kv_ag
            k["pv"] += a.pv_an + a.pv_ag
            k["rv"] += a.rv_an + a.rv_ag
            k["av"] += a.av_an + a.av_ag
            k["u1"] += a.u1
            k["u2"] += a.u2
            k["insolvenz"] += a.insolvenz
            k["pausch"] += a.pausch_steuer
            k["summe"] += a.sv_an + a.sv_ag + a.pausch_steuer
    return u


MONATE = ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober",
          "November", "Dezember"]


def monat_name(monat: str) -> str:
    return f"{MONATE[int(monat[5:7]) - 1]} {monat[:4]}"


def letzte_monate(anzahl: int = 15) -> list[str]:
    h = date.today()
    j, m = (h.year + 1, 1) if h.month == 12 else (h.year, h.month + 1)   # inkl. nächster Monat
    erg = []
    for _ in range(anzahl):
        erg.append(f"{j}-{m:02d}")
        m -= 1
        if m == 0:
            j, m = j - 1, 12
    return erg
