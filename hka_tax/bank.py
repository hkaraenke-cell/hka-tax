"""Bankumsätze einlesen (CSV oder CAMT.053) und offenen Rechnungen zuordnen (Ausziffern).

Ablauf:
1. Kontoauszug-Datei einlesen -> Liste von Umsätzen.
2. Jeder neue Umsatz wird gespeichert (Dubletten werden übersprungen).
3. Passt ein Umsatz zu einer offenen Rechnung, entsteht ein Ausgleichs-Vorschlag
   (z. B. Soll 3300 an Haben 1800). Sonst ein normaler Buchungsvorschlag
   über das Bankkonto (z. B. Bankgebühren 6855 an 1800).
Alle Vorschläge landen in „Prüfen & freigeben“.

Abgleichregeln (Reihenfolge, der erste Treffer gilt):
1. Voller Betrag: Zahlung = offener Rest einer Rechnung.
2. Sammelzahlung: Mehrere Rechnungsnummern im Verwendungszweck, deren Reste zusammen
   genau den Zahlbetrag ergeben.
3. Skonto: Zahlung liegt 0,5 % bis 3 % unter dem offenen Rest, und Rechnungsnummer oder
   Name passen. Die Differenz wird auf Skonto gebucht, die Steuer anteilig korrigiert.
4. Sammelzahlung ohne Rechnungsnummern: offene Rechnungen desselben Partners
   (2 bis 4 Stück), die zusammen genau den Zahlbetrag ergeben.
5. Teilzahlung: Zahlung kleiner als der Rest, Rechnungsnummer im Verwendungszweck
   (oder der Partner hat genau eine offene Rechnung). Der Rest bleibt offen.
Eine Zahlung über mehr als den offenen Rest (Überzahlung) wird nicht zugeordnet.

ANNAHMEN (bitte mit der Steuerberatung abgleichen):
- Skontokonten SKR04: erhaltene Skonti 5736 (19 %), 5731 (7 %), 5730 (ohne Steuer);
  gewährte Skonti 4736 (19 %), 4731 (7 %), 4730. Der Steuersatz kommt aus der Buchung
  der Rechnung. Rechnungen mit mehreren Steuersätzen gibt es im Programm noch nicht.
- Skonto wird im Monat der Zahlung gebucht und korrigiert dort die Vor- bzw. Umsatzsteuer.

ANNAHME: Die direkte Bank-Schnittstelle (FinTS/PSD2) folgt später. Bis dahin
lädt man den Kontoauszug im Online-Banking als CSV oder CAMT.053 (XML) herunter.
"""

import csv
import hashlib
import io
import re
import sqlite3
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import date
from itertools import combinations

from . import buchhaltung as bh
from .vorschlag import partner_schluessel


@dataclass
class Umsatz:
    datum: str          # ISO
    betrag_cent: int    # negativ = Abgang, positiv = Eingang
    name: str
    zweck: str
    iban: str = ""


# ---------- Einlesen ----------

def _datum(text: str) -> str:
    t = text.strip()
    if m := re.fullmatch(r"(\d{1,2})\.(\d{1,2})\.(\d{2,4})", t):
        tag, monat, jahr = m.groups()
        if len(jahr) == 2:
            jahr = "20" + jahr
        return f"{int(jahr):04d}-{int(monat):02d}-{int(tag):02d}"
    if m := re.fullmatch(r"(\d{4})-(\d{2})-(\d{2}).*", t):
        return "-".join(m.groups())
    raise bh.Fehler(f"Unbekanntes Datumsformat: „{text}“")


def _betrag(text: str) -> int:
    t = text.strip().replace("€", "").replace("EUR", "").replace(" ", "").replace("\xa0", "")
    negativ = t.startswith("-") or t.endswith("-")
    t = t.strip("+-")
    if not t:
        return 0
    cent = bh.parse_betrag(t) if t.strip("0,.") else 0
    return -cent if negativ else cent


SPALTEN = {
    "datum": ["buchungstag", "buchungsdatum", "datum", "valutadatum", "wertstellung"],
    "betrag": ["betrag (€)", "betrag (eur)", "betrag", "umsatz in eur", "umsatz"],
    "soll": ["soll", "belastung", "ausgang"],
    "haben": ["haben", "gutschrift", "eingang"],
    "name": ["beguenstigter/zahlungspflichtiger", "begünstigter/zahlungspflichtiger", "zahlungsempfänger*in",
             "zahlungsempfänger", "zahlungspflichtige*r", "auftraggeber / begünstigter", "auftraggeber/empfänger",
             "auftraggeber", "empfänger", "gegenpartei", "name"],
    "zweck": ["verwendungszweck", "zweck", "beschreibung", "buchungstext"],
    "iban": ["iban", "kontonummer/iban", "iban auftraggeber"],
}


def _spalte(kopf: list[str], art: str) -> int | None:
    normal = [k.strip().strip('"').lower() for k in kopf]
    for kandidat in SPALTEN[art]:
        for i, k in enumerate(normal):
            if k == kandidat:
                return i
    for kandidat in SPALTEN[art]:
        for i, k in enumerate(normal):
            if kandidat in k:
                return i
    return None


def lies_csv(daten: bytes) -> list[Umsatz]:
    """Liest gängige CSV-Exporte deutscher Banken (Sparkasse, Volksbank, DKB, Commerzbank, ING …)."""
    for kodierung in ("utf-8-sig", "cp1252"):
        try:
            text = daten.decode(kodierung)
            break
        except UnicodeDecodeError:
            continue
    zeilen = text.splitlines()

    # Kopfzeile suchen: manche Banken haben Vorspann-Zeilen (Kontonummer, Zeitraum …).
    for start, zeile in enumerate(zeilen[:40]):
        z = zeile.lower()
        if ("betrag" in z or "umsatz" in z or ("soll" in z and "haben" in z)) and ("buchung" in z or "datum" in z):
            break
    else:
        raise bh.Fehler("In der CSV-Datei wurde keine Kopfzeile mit Datum und Betrag gefunden.")

    trenner = ";" if zeilen[start].count(";") >= zeilen[start].count(",") else ","
    leser = csv.reader(io.StringIO("\n".join(zeilen[start:])), delimiter=trenner)
    kopf = next(leser)
    i_datum, i_betrag = _spalte(kopf, "datum"), _spalte(kopf, "betrag")
    i_soll, i_haben = _spalte(kopf, "soll"), _spalte(kopf, "haben")
    i_name, i_zweck, i_iban = _spalte(kopf, "name"), _spalte(kopf, "zweck"), _spalte(kopf, "iban")
    if i_datum is None or (i_betrag is None and (i_soll is None or i_haben is None)):
        raise bh.Fehler("Die Spalten für Datum und Betrag wurden nicht erkannt.")

    def feld(reihe, i):
        return reihe[i].strip() if i is not None and i < len(reihe) else ""

    umsaetze = []
    for reihe in leser:
        if not reihe or not feld(reihe, i_datum):
            continue
        try:
            datum = _datum(feld(reihe, i_datum))
        except bh.Fehler:
            continue  # Summenzeilen o. Ä.
        if i_betrag is not None:
            betrag = _betrag(feld(reihe, i_betrag))
        else:
            betrag = _betrag(feld(reihe, i_haben) or "0") - abs(_betrag(feld(reihe, i_soll) or "0"))
        if betrag == 0:
            continue
        umsaetze.append(Umsatz(datum, betrag, feld(reihe, i_name), " ".join(feld(reihe, i_zweck).split()),
                               feld(reihe, i_iban)))
    return umsaetze


def lies_camt(daten: bytes) -> list[Umsatz]:
    """Liest CAMT.053 (ISO 20022), das Standardformat für Kontoauszüge."""
    try:
        wurzel = ET.fromstring(daten)
    except ET.ParseError as e:
        raise bh.Fehler(f"Die XML-Datei ist nicht lesbar: {e}") from None

    def kinder(el, name):
        return [c for c in el.iter() if c.tag.split("}")[-1] == name]

    def text(el, *pfad):
        aktuell = [el]
        for name in pfad:
            aktuell = [c for e in aktuell for c in e if c.tag.split("}")[-1] == name]
            if not aktuell:
                return ""
        return (aktuell[0].text or "").strip()

    umsaetze = []
    for ntry in kinder(wurzel, "Ntry"):
        betrag = bh.parse_betrag(text(ntry, "Amt"))
        if text(ntry, "CdtDbtInd") == "DBIT":
            betrag = -betrag
        datum = text(ntry, "BookgDt", "Dt") or text(ntry, "BookgDt", "DtTm")[:10] or text(ntry, "ValDt", "Dt")
        gegen = "Cdtr" if betrag < 0 else "Dbtr"
        name = iban = ""
        zweck_teile = []
        for tx in kinder(ntry, "TxDtls"):
            name = name or text(tx, "RltdPties", gegen, "Nm") or text(tx, "RltdPties", gegen, "Pty", "Nm")
            iban = iban or text(tx, "RltdPties", gegen + "Acct", "Id", "IBAN")
            zweck_teile += [(u.text or "").strip() for u in kinder(tx, "Ustrd")]
        if not zweck_teile:
            zweck_teile = [text(ntry, "AddtlNtryInf")]
        umsaetze.append(Umsatz(_datum(datum), betrag, name, " ".join(" ".join(zweck_teile).split()), iban))
    return umsaetze


def lies_datei(dateiname: str, daten: bytes) -> list[Umsatz]:
    if dateiname.lower().endswith(".xml") or daten.lstrip()[:5] == b"<?xml":
        return lies_camt(daten)
    return lies_csv(daten)


# ---------- Offene Posten ----------

# Ausgeglichener Betrag einer Rechnung: Summe der Zahlungs- und Skonto-Vorschläge,
# die auf sie verweisen. status_liste wählt, ob noch ungeprüfte Vorschläge mitzählen.
def ausgeglichen_sql(status_liste: str) -> str:
    return ("(SELECT COALESCE(SUM(COALESCE(a.betrag_cent, ab.brutto_cent)), 0) FROM vorschlaege a"
            " JOIN belege ab ON ab.id = a.beleg_id"
            f" WHERE a.ausgleich_beleg_id = b.id AND a.status IN ({status_liste}))")


def offene_posten(con: sqlite3.Connection) -> list[dict]:
    """Rechnungen mit Bezahlung „offen“ (freigegeben oder noch in Prüfung), die noch nicht ganz ausgeglichen sind.

    rest_cent = Rechnungsbetrag minus schon zugeordnete Zahlungen und Skonti.
    """
    bezahlt = ausgeglichen_sql("'offen', 'freigegeben'")
    rows = con.execute(
        "SELECT * FROM (SELECT b.*, v.status AS vorschlag_status, v.bu AS rechnung_bu,"
        f"       b.brutto_cent - {bezahlt} AS rest_cent"
        " FROM belege b JOIN vorschlaege v ON v.beleg_id = b.id"
        " WHERE b.zahlungsart = 'offen' AND v.status IN ('offen', 'freigegeben') AND v.ausgleich_beleg_id IS NULL)"
        " WHERE rest_cent > 0 ORDER BY datum"
    ).fetchall()
    return [dict(r) for r in rows]


def _rest(p: dict) -> int:
    return p.get("rest_cent", p["brutto_cent"])


def _woerter(text: str) -> set[str]:
    return {w for w in partner_schluessel(text).split() if len(w) >= 3}


def _nr_passt(p: dict, u: Umsatz) -> bool:
    nr = p["belegnr"].strip()
    return bool(nr and nr != "-" and re.search(rf"(?<![\w]){re.escape(nr)}(?![\w])", u.zweck, re.I))


def _name_passt(p: dict, u: Umsatz) -> bool:
    return bool(_woerter(p["partner"]) & (_woerter(u.name) | _woerter(u.zweck)))


def finde_offenen_posten(u: Umsatz, posten: list[dict]) -> tuple[dict, int, str] | None:
    """Sucht die offene Rechnung, die zu diesem Umsatz passt. Gibt (Posten, Sicherheit, Begründung)."""
    art = "eingang" if u.betrag_cent < 0 else "ausgang"
    kandidaten = []
    for p in posten:
        if p["art"] != art or _rest(p) != abs(u.betrag_cent):
            continue
        punkte, gruende = 0, ["Betrag stimmt" if _rest(p) == p["brutto_cent"] else "Betrag stimmt mit dem Restbetrag"]
        if _nr_passt(p, u):
            punkte += 2
            gruende.append(f"Rechnungsnummer {p['belegnr'].strip()} im Verwendungszweck")
        if _name_passt(p, u):
            punkte += 1
            gruende.append("Name passt")
        kandidaten.append((punkte, p, gruende))
    if not kandidaten:
        return None
    kandidaten.sort(key=lambda k: (-k[0], k[1]["datum"]))
    punkte, p, gruende = kandidaten[0]
    eindeutig = len(kandidaten) == 1 or kandidaten[1][0] < punkte
    sicherheit = {0: 55, 1: 80, 2: 90}.get(punkte, 97)
    if not eindeutig:
        sicherheit = min(sicherheit, 45)
        gruende.append(f"{len(kandidaten)} Rechnungen mit gleichem Betrag, bitte prüfen")
    return p, sicherheit, ", ".join(gruende) + "."


@dataclass
class Teil:
    posten: dict
    zahlung_cent: int
    skonto_cent: int = 0


@dataclass
class Ausgleich:
    art: str            # voll | skonto | teilzahlung | sammelzahlung
    teile: list[Teil]
    sicherheit: int
    begruendung: str
    hinweise: list[str] = field(default_factory=list)


SKONTO_MIN, SKONTO_MAX = 0.005, 0.0305   # 0,5 % bis 3 % (gerundet)
SAMMEL_MAX = 4


def finde_ausgleich(u: Umsatz, posten: list[dict]) -> Ausgleich | None:
    """Wendet die Abgleichregeln (siehe oben) nacheinander an."""
    betrag = abs(u.betrag_cent)
    art = "eingang" if u.betrag_cent < 0 else "ausgang"
    eigene = [p for p in posten if p["art"] == art]

    voll = finde_offenen_posten(u, eigene)
    if voll:
        p, sicherheit, begr = voll
        return Ausgleich("voll", [Teil(p, _rest(p))], sicherheit, begr)

    # Sammelzahlung mit Rechnungsnummern
    genannt = [p for p in eigene if _nr_passt(p, u)]
    if len(genannt) >= 2 and sum(_rest(p) for p in genannt) == betrag:
        nrn = ", ".join(p["belegnr"] for p in genannt)
        return Ausgleich("sammelzahlung", [Teil(p, _rest(p)) for p in genannt], 90,
                         f"Sammelzahlung: Rechnungen {nrn} im Verwendungszweck, Summe stimmt.")

    # Skonto
    kandidaten = []
    for p in eigene:
        rest = _rest(p)
        diff = rest - betrag
        if diff <= 0 or not (SKONTO_MIN <= diff / rest <= SKONTO_MAX):
            continue
        nr, name = _nr_passt(p, u), _name_passt(p, u)
        if nr or name:
            kandidaten.append((2 * nr + name, p, diff))
    if kandidaten:
        kandidaten.sort(key=lambda k: (-k[0], k[1]["datum"]))
        punkte, p, diff = kandidaten[0]
        prozent = f"{diff / _rest(p) * 100:.1f}".replace(".", ",")
        gruende = [f"Zahlung {bh.euro(diff)} ({prozent} %) unter dem Rechnungsbetrag, vermutlich Skonto"]
        gruende.append(f"Rechnungsnummer {p['belegnr']} im Verwendungszweck" if punkte >= 2 else "Name passt")
        sicherheit = 85 if punkte >= 2 else 65
        hinweise = []
        if len(kandidaten) > 1 and kandidaten[1][0] == punkte:
            sicherheit = 45
            hinweise.append("Mehrere Rechnungen kommen in Frage. Bitte prüfen.")
        if "skonto" in u.zweck.lower():
            sicherheit = min(95, sicherheit + 10)
            gruende.append("„Skonto“ im Verwendungszweck")
        return Ausgleich("skonto", [Teil(p, betrag, diff)], sicherheit, ", ".join(gruende) + ".", hinweise)

    # Sammelzahlung ohne Rechnungsnummern: Rechnungen desselben Partners
    vom_partner = [p for p in eigene if _name_passt(p, u)][:12]
    treffer = [c for n in range(2, min(SAMMEL_MAX, len(vom_partner)) + 1)
               for c in combinations(vom_partner, n) if sum(_rest(p) for p in c) == betrag]
    if treffer:
        c = treffer[0]
        nrn = ", ".join(p["belegnr"] for p in c)
        hinweise = [] if len(treffer) == 1 else [
            f"{len(treffer)} Kombinationen offener Rechnungen ergeben denselben Betrag. Bitte prüfen."]
        return Ausgleich("sammelzahlung", [Teil(p, _rest(p)) for p in c], 70 if len(treffer) == 1 else 40,
                         f"Sammelzahlung: Rechnungen {nrn} desselben Partners ergeben zusammen genau den Betrag.",
                         hinweise)

    # Teilzahlung
    kleiner = [p for p in eigene if _rest(p) > betrag]
    mit_nr = [p for p in kleiner if _nr_passt(p, u)]
    if len(mit_nr) == 1:
        p, sicherheit, grund = mit_nr[0], 75, f"Rechnungsnummer {mit_nr[0]['belegnr']} im Verwendungszweck"
    elif not mit_nr and len(vom_partner) == 1 and vom_partner[0] in kleiner:
        p, sicherheit, grund = vom_partner[0], 50, "Name passt, einzige offene Rechnung dieses Partners"
    else:
        return None
    rest = _rest(p) - betrag
    return Ausgleich("teilzahlung", [Teil(p, betrag)], sicherheit,
                     f"Teilzahlung: {grund}.",
                     [f"Teilzahlung. Danach bleiben {bh.euro(rest)} der Rechnung {p['belegnr']} offen."])


SKONTO_KONTEN = {
    "eingang": {"9": "5736", "8": "5731", "": "5730"},
    "ausgang": {"3": "4736", "2": "4731", "": "4730"},
}


def skonto_konto(art: str, rechnung_bu: str | None) -> tuple[str, str]:
    """(Skontokonto, Steuerschlüssel) passend zur Buchung der Rechnung."""
    bu = rechnung_bu or ""
    konten = SKONTO_KONTEN[art]
    return (konten[bu], bu) if bu in konten else (konten[""], "")


def bereits_erfasste(con: sqlite3.Connection) -> list[dict]:
    """Belege, die schon als „per Bank bezahlt“ erfasst wurden und noch keinem Umsatz zugeordnet sind."""
    rows = con.execute(
        "SELECT b.* FROM belege b JOIN vorschlaege v ON v.beleg_id = b.id"
        " WHERE b.zahlungsart = 'bank' AND v.status IN ('offen', 'freigegeben')"
        "   AND NOT EXISTS (SELECT 1 FROM bankumsaetze u WHERE u.beleg_id = b.id)"
        " ORDER BY b.datum"
    ).fetchall()
    return [dict(r) for r in rows]


def finde_bereits_erfasst(u: Umsatz, belege: list[dict], tage: int = 14) -> dict | None:
    """Gleicher Betrag, gleiche Richtung, Datum höchstens `tage` auseinander."""
    art = "eingang" if u.betrag_cent < 0 else "ausgang"
    ud = date.fromisoformat(u.datum)
    passend = [b for b in belege if b["art"] == art and b["brutto_cent"] == abs(u.betrag_cent)
               and abs((date.fromisoformat(b["datum"]) - ud).days) <= tage]
    passend.sort(key=lambda b: abs((date.fromisoformat(b["datum"]) - ud).days))
    return passend[0] if passend else None


# ---------- Import ----------

@dataclass
class ImportErgebnis:
    neu: int = 0
    zugeordnet: int = 0
    skonto: int = 0
    teilzahlungen: int = 0
    sammelzahlungen: int = 0
    bereits_erfasst: int = 0
    doppelt: int = 0
    ausserhalb: int = 0
    ki_zugeordnet: int = 0      # davon von der KI zugeordnet
    ki_konten: int = 0          # Kontovorschläge der KI für die übrigen Umsätze
    ki_fehler: str = ""


def _schluessel(u: Umsatz, nr: int) -> str:
    roh = f"{u.datum}|{u.betrag_cent}|{u.name}|{u.zweck}|{u.iban}|{nr}"
    return hashlib.sha256(roh.encode()).hexdigest()


def importieren(con: sqlite3.Connection, umsaetze: list[Umsatz], monat: str | None,
                ki_helfer=None) -> ImportErgebnis:
    """monat: 'JJJJ-MM' -> nur Umsätze dieses Monats; None -> alle.

    ki_helfer: optional Funktion (umsaetze, posten) -> Zuordnungen (siehe ki.bank_zuordnen),
    die für Umsätze ohne Treffer eine Rechnung oder ein Konto vorschlägt.
    """
    erg = ImportErgebnis()
    ohne_treffer: list[tuple[int, Umsatz]] = []
    gesehen: dict[str, int] = {}
    posten = offene_posten(con)
    bank_belege = bereits_erfasste(con)

    for u in umsaetze:
        if monat and not u.datum.startswith(monat):
            erg.ausserhalb += 1
            continue
        basis = f"{u.datum}|{u.betrag_cent}|{u.name}|{u.zweck}"
        gesehen[basis] = gesehen.get(basis, 0) + 1
        schluessel = _schluessel(u, gesehen[basis])
        if con.execute("SELECT 1 FROM bankumsaetze WHERE schluessel=?", (schluessel,)).fetchone():
            erg.doppelt += 1
            continue

        # Schon als „per Bank bezahlt“ erfasst? Dann nur verknüpfen, nicht doppelt buchen.
        erfasst = finde_bereits_erfasst(u, bank_belege)
        if erfasst:
            bank_belege.remove(erfasst)
            con.execute(
                "INSERT INTO bankumsaetze (schluessel, datum, betrag_cent, name, zweck, iban, beleg_id, zuordnung)"
                " VALUES (?,?,?,?,?,?,?, 'bereits_erfasst')",
                (schluessel, u.datum, u.betrag_cent, u.name, u.zweck, u.iban, erfasst["id"]),
            )
            erg.neu += 1
            erg.bereits_erfasst += 1
            continue

        art = "eingang" if u.betrag_cent < 0 else "ausgang"
        partner = u.name or "Bank"
        treffer = finde_ausgleich(u, posten)

        # Der Kontoauszug ist der Beleg für diese Buchung.
        beleg_id = bh.beleg_anlegen(con, bh.BelegEingabe(
            belegnr=f"KA {u.datum}", datum=u.datum, art=art, partner=partner,
            beschreibung=u.zweck[:200], brutto_cent=abs(u.betrag_cent), zahlungsart="bank"),
            vorschlag=treffer is None)

        if treffer:
            _ausgleich_buchen(con, beleg_id, art, treffer)
            for t in treffer.teile:
                t.posten["rest_cent"] = _rest(t.posten) - t.zahlung_cent - t.skonto_cent
                if t.posten["rest_cent"] <= 0:
                    posten.remove(t.posten)
            erg.zugeordnet += 1
            erg.skonto += treffer.art == "skonto"
            erg.teilzahlungen += treffer.art == "teilzahlung"
            erg.sammelzahlungen += treffer.art == "sammelzahlung"
        else:
            ohne_treffer.append((beleg_id, u))
        if not treffer and art == "ausgang":
            # Geldeingang ohne passende Rechnung: Vorschlag mit Hinweis abschwächen.
            con.execute(
                "UPDATE vorschlaege SET sicherheit = MIN(sicherheit, 40),"
                " hinweise = TRIM(hinweise || char(10) || ?) WHERE beleg_id = ?",
                ("Geldeingang ohne passende offene Rechnung. Ist die Ausgangsrechnung schon erfasst?", beleg_id),
            )

        con.execute(
            "INSERT INTO bankumsaetze (schluessel, datum, betrag_cent, name, zweck, iban, beleg_id, zuordnung)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (schluessel, u.datum, u.betrag_cent, u.name, u.zweck, u.iban, beleg_id,
             ("ausgleich" if treffer.art == "voll" else treffer.art) if treffer else "vorschlag"),
        )
        erg.neu += 1

    if ki_helfer and ohne_treffer:
        _ki_nacharbeiten(con, ohne_treffer, posten, ki_helfer, erg)
    con.commit()
    return erg


def _ausgleich_buchen(con: sqlite3.Connection, beleg_id: int, art: str, a: Ausgleich) -> None:
    """Ein Vorschlag je Rechnung (Zahlung) und, bei Skonto, einer für die Skonto-Buchung."""
    soll, haben = ("3300", "1800") if art == "eingang" else ("1800", "1200")
    hinweise = "\n".join(a.hinweise)
    for t in a.teile:
        p = t.posten
        text = {"teilzahlung": "Teilzahlung", "sammelzahlung": "Sammelzahlung"}.get(a.art, "Zahlung")
        con.execute(
            "INSERT INTO vorschlaege (beleg_id, soll, haben, bu, buchungstext, begruendung, hinweise,"
            " sicherheit, ausgleich_beleg_id, betrag_cent) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (beleg_id, soll, haben, "", f"{text} {p['belegnr']} {p['partner']}"[:60],
             f"Ausgleich der offenen Rechnung {p['belegnr']} von {p['partner']}: {a.begruendung}",
             hinweise, a.sicherheit, p["id"], t.zahlung_cent),
        )
        if t.skonto_cent:
            konto, bu = skonto_konto(art, p.get("rechnung_bu"))
            s_soll, s_haben = ("3300", konto) if art == "eingang" else (konto, "1200")
            con.execute(
                "INSERT INTO vorschlaege (beleg_id, soll, haben, bu, buchungstext, begruendung, hinweise,"
                " sicherheit, ausgleich_beleg_id, betrag_cent) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (beleg_id, s_soll, s_haben, bu, f"Skonto {p['belegnr']} {p['partner']}"[:60],
                 f"Skonto zur Rechnung {p['belegnr']} von {p['partner']}: {a.begruendung}",
                 "Gehört zur Zahlung darüber. Wird eine der beiden abgelehnt, gilt das für beide.",
                 a.sicherheit, p["id"], t.skonto_cent),
            )


def _ki_nacharbeiten(con: sqlite3.Connection, ohne_treffer: list[tuple[int, Umsatz]], posten: list[dict],
                     ki_helfer, erg: ImportErgebnis) -> None:
    """Fragt die KI zu Umsätzen ohne Treffer: passende offene Rechnung oder sonst ein Konto."""
    from .skr04 import KONTEN, STEUERSCHLUESSEL
    try:
        antworten = ki_helfer(
            [dict(nr=i, datum=u.datum, betrag_cent=u.betrag_cent, name=u.name, zweck=u.zweck)
             for i, (_, u) in enumerate(ohne_treffer)], posten)
    except Exception as e:  # KI ist nur eine Hilfe; der Import gilt trotzdem
        erg.ki_fehler = str(e) or "KI nicht erreichbar."
        return
    nach_id = {p["id"]: p for p in posten}
    for a in antworten:
        try:
            beleg_id, u = ohne_treffer[int(a.get("nr", -1))]
        except (IndexError, TypeError, ValueError):
            continue
        art = "eingang" if u.betrag_cent < 0 else "ausgang"
        begr = (a.get("begruendung") or "").strip()[:300]
        v = con.execute("SELECT id, begruendung FROM vorschlaege WHERE beleg_id=? AND status='offen'",
                        (beleg_id,)).fetchone()
        if not v:
            continue
        p = nach_id.get(a.get("rechnung_id") or 0)
        if p and p["art"] == art:
            if _rest(p) == abs(u.betrag_cent):
                soll, haben = ("3300", "1800") if art == "eingang" else ("1800", "1200")
                con.execute(
                    "UPDATE vorschlaege SET soll=?, haben=?, bu='', buchungstext=?, begruendung=?, hinweise='',"
                    " sicherheit=60, ausgleich_beleg_id=?, betrag_cent=? WHERE id=?",
                    (soll, haben, f"Zahlung {p['belegnr']} {p['partner']}"[:60],
                     f"KI-Zuordnung: Ausgleich der offenen Rechnung {p['belegnr']} von {p['partner']}. {begr}",
                     p["id"], abs(u.betrag_cent), v["id"]))
                con.execute("UPDATE bankumsaetze SET zuordnung='ausgleich' WHERE beleg_id=?", (beleg_id,))
                del nach_id[p["id"]]
                erg.zugeordnet += 1
                erg.ki_zugeordnet += 1
            elif abs(u.betrag_cent) < _rest(p):
                # Weniger gezahlt: Skonto (bis 3 %) oder Teilzahlung, wie bei den Regeln.
                betrag, rest = abs(u.betrag_cent), _rest(p)
                diff = rest - betrag
                skonto = SKONTO_MIN <= diff / rest <= SKONTO_MAX
                art_a = "skonto" if skonto else "teilzahlung"
                hinweise = [] if skonto else [f"Teilzahlung. Danach bleiben {bh.euro(diff)} der Rechnung "
                                              f"{p['belegnr']} offen."]
                con.execute("DELETE FROM vorschlaege WHERE id=?", (v["id"],))
                _ausgleich_buchen(con, beleg_id, art, Ausgleich(
                    art_a, [Teil(p, betrag, diff if skonto else 0)], 55,
                    f"KI-Zuordnung, {'vermutlich Skonto' if skonto else 'Teilzahlung'} "
                    f"(Differenz {bh.euro(diff)}). {begr}", hinweise))
                con.execute("UPDATE bankumsaetze SET zuordnung=? WHERE beleg_id=?", (art_a, beleg_id))
                p["rest_cent"] = 0 if skonto else diff
                if skonto:
                    del nach_id[p["id"]]
                erg.zugeordnet += 1
                erg.ki_zugeordnet += 1
                erg.skonto += skonto
                erg.teilzahlungen += not skonto
            else:
                diff = bh.euro(abs(u.betrag_cent) - _rest(p))
                con.execute(
                    "UPDATE vorschlaege SET hinweise = TRIM(hinweise || char(10) || ?) WHERE id=?",
                    (f"Laut KI vermutlich Zahlung zur Rechnung {p['belegnr']} von {p['partner']}, aber "
                     f"{diff} zu viel gezahlt. Das bitte noch von Hand buchen. {begr}", v["id"]))
            continue
        konto = a.get("konto") or ""
        if konto not in KONTEN or konto in ("1800", "1600", "1200", "3300") or v["begruendung"].startswith("Gelernt"):
            continue
        bu = a.get("steuerschluessel") if a.get("steuerschluessel") in STEUERSCHLUESSEL else ""
        soll, haben = (konto, "1800") if art == "eingang" else ("1800", konto)
        con.execute("UPDATE vorschlaege SET soll=?, haben=?, bu=?, begruendung=?, sicherheit=MAX(sicherheit, 60)"
                    " WHERE id=?", (soll, haben, bu, f"KI-Vorschlag: {begr}" if begr else "KI-Vorschlag.", v["id"]))
        erg.ki_konten += 1


def vormonat(heute: date | None = None) -> str:
    h = heute or date.today()
    return f"{h.year - 1}-12" if h.month == 1 else f"{h.year}-{h.month - 1:02d}"


def letzte_umsaetze(con: sqlite3.Connection, anzahl: int = 200) -> list[dict]:
    # Mehrere Vorschläge je Umsatz (Skonto, Sammelzahlung): zusammengefasst, „offen“ gewinnt.
    rows = con.execute(
        "SELECT u.*, CASE WHEN SUM(v.status = 'offen') > 0 THEN 'offen' ELSE MAX(v.status) END AS status,"
        "       GROUP_CONCAT(DISTINCT ob.belegnr) AS ausgleich_nr,"
        "       b.belegnr AS beleg_nr, b.partner AS beleg_partner"
        " FROM bankumsaetze u"
        " LEFT JOIN belege b ON b.id = u.beleg_id"
        " LEFT JOIN vorschlaege v ON v.beleg_id = u.beleg_id"
        " LEFT JOIN belege ob ON ob.id = v.ausgleich_beleg_id"
        " GROUP BY u.id ORDER BY u.datum DESC, u.id DESC LIMIT ?",
        (anzahl,),
    ).fetchall()
    return [dict(r) for r in rows]


# ---------- Fehlende Belege ----------

def fehlende_belege(con: sqlite3.Connection) -> list[dict]:
    """Bankumsätze, zu denen keine Rechnung/Quittung als Datei vorliegt.

    Maßgeblich ist bei einem Ausgleich die ausgeglichene Rechnung, sonst der Beleg,
    der zum Umsatz gehört. Abgelehnte Vorschläge und Belege mit Verzicht-Grund
    zählen nicht.
    """
    rows = con.execute(
        "SELECT u.id AS umsatz_id, u.datum, u.betrag_cent, u.name, u.zweck,"
        "       COALESCE(v.ausgleich_beleg_id, u.beleg_id) AS beleg_id, v.status,"
        "       z.belegnr AS ziel_nr, z.partner AS ziel_partner"
        " FROM bankumsaetze u"
        " LEFT JOIN vorschlaege v ON v.beleg_id = u.beleg_id"
        " JOIN belege z ON z.id = COALESCE(v.ausgleich_beleg_id, u.beleg_id)"
        " WHERE z.datei IS NULL AND z.ohne_beleg_grund IS NULL"
        "   AND COALESCE(v.status, 'offen') <> 'abgelehnt'"
        " GROUP BY u.id, z.id"
        " ORDER BY u.datum DESC, u.id DESC"
    ).fetchall()
    return [dict(r) for r in rows]


def datei_anhaengen(con: sqlite3.Connection, beleg_id: int, datei: str) -> None:
    if not con.execute("SELECT 1 FROM belege WHERE id=?", (beleg_id,)).fetchone():
        raise bh.Fehler("Diesen Beleg gibt es nicht.")
    con.execute("UPDATE belege SET datei=?, ohne_beleg_grund=NULL WHERE id=?", (datei, beleg_id))
    con.commit()


def ohne_beleg(con: sqlite3.Connection, beleg_id: int, grund: str) -> None:
    grund = grund.strip()
    if not grund:
        raise bh.Fehler("Bitte kurz angeben, warum kein Beleg nötig ist.")
    con.execute("UPDATE belege SET ohne_beleg_grund=? WHERE id=?", (grund[:200], beleg_id))
    con.commit()
