"""Fachlogik: Belege erfassen, Vorschläge erzeugen, freigeben, Journal."""

import json
import re
import sqlite3
from dataclasses import dataclass, field

from .skr04 import KONTEN, KZ_FUER_KONTO, STEUERSCHLUESSEL
from .vorschlag import partner_schluessel, schlage_vor


class Fehler(ValueError):
    """Fachlicher Fehler, der dem Nutzer angezeigt wird."""


# ---------- Geldbeträge ----------

def parse_betrag(text: str) -> int:
    """'1.234,56' / '1234,56' / '1234.56' / '12' -> Cent."""
    t = text.strip().replace("€", "").replace(" ", "")
    if not t:
        raise Fehler("Bitte einen Betrag angeben.")
    if "," in t:
        t = t.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"\d{1,3}(\.\d{3})+", t):
        t = t.replace(".", "")
    try:
        wert = round(float(t) * 100)
    except ValueError:
        raise Fehler(f"„{text}“ ist kein gültiger Betrag.") from None
    if wert <= 0:
        raise Fehler("Der Betrag muss größer als 0 sein.")
    return wert


def euro(cent: int | None) -> str:
    if cent is None:
        return ""
    vz = "-" if cent < 0 else ""
    cent = abs(cent)
    ganz = f"{cent // 100:,}".replace(",", ".")
    return f"{vz}{ganz},{cent % 100:02d} €"


def steuer_aufteilen(brutto_cent: int, satz: int) -> tuple[int, int]:
    """Brutto -> (netto, steuer), kaufmännisch gerundet."""
    if satz == 0:
        return brutto_cent, 0
    netto = round(brutto_cent * 100 / (100 + satz))
    return netto, brutto_cent - netto


# ---------- Belege ----------

@dataclass
class BelegEingabe:
    belegnr: str
    datum: str
    art: str
    partner: str
    beschreibung: str
    brutto_cent: int
    zahlungsart: str
    datei: str | None = None
    steuersatz: int | None = None   # vom Beleg abgelesener USt-Satz (19, 7, 0), falls bekannt
    hinweise: list[str] = field(default_factory=list)  # z. B. Hinweise vom Auslesen
    ki: object | None = None   # ki.KiVorschlag: Kontovorschlag der KI (falls genutzt)
    belegtyp: str = "rechnung"  # rechnung | korrektur (Gutschrift/Rechnungskorrektur) | anzahlung | schluss
    bezug_beleg_id: int | None = None  # korrigierte Rechnung bzw. verrechnete Anzahlung
    ust_idnr: str = ""         # USt-IdNr. des Geschäftspartners
    waehrung: str = "EUR"
    betrag_fw_cent: int | None = None  # Bruttobetrag in Fremdwährung
    kurs: str | None = None    # 1 EUR = kurs Fremdwährung


BELEGTYPEN = {
    "rechnung": "Rechnung",
    "korrektur": "Gutschrift / Rechnungskorrektur",
    "anzahlung": "Anzahlung",
    "schluss": "Schlussrechnung (mit Anzahlung)",
}
ANZAHLUNGSKONTO = {"ausgang": "3250", "eingang": "1180"}


# Steuersatz laut Beleg -> passender Steuerschlüssel
BU_FUER_SATZ = {
    "eingang": {19: "9", 7: "8", 0: ""},
    "ausgang": {19: "3", 7: "2", 0: ""},
}


def bekannte_partner(con: sqlite3.Connection) -> list[str]:
    """Geschäftspartner aus früheren Belegen (zum Wiedererkennen beim Auslesen)."""
    return [r[0] for r in con.execute("SELECT DISTINCT partner FROM belege ORDER BY id DESC LIMIT 500")]


def satz_aus_bu(bu: str) -> int | None:
    sk = STEUERSCHLUESSEL.get(bu)
    return sk.satz if sk else None


def moegliche_doppel(con: sqlite3.Connection, b: "BelegEingabe", ohne_id: int | None = None) -> list[dict]:
    """Belege desselben Partners mit gleicher Belegnummer oder gleichem Betrag und Datum."""
    key = partner_schluessel(b.partner)
    nr = b.belegnr.strip()
    treffer = []
    for r in con.execute("SELECT id, belegnr, datum, partner, brutto_cent FROM belege WHERE art=?", (b.art,)):
        if r["id"] == ohne_id or partner_schluessel(r["partner"]) != key:
            continue
        gleiche_nr = nr and nr != "-" and r["belegnr"].strip().lower() == nr.lower()
        gleicher_betrag = r["brutto_cent"] == b.brutto_cent and r["datum"] == b.datum
        if gleiche_nr or gleicher_betrag:
            treffer.append(dict(r))
    return treffer


def _pruefen(b: BelegEingabe) -> None:
    if b.art not in ("eingang", "ausgang"):
        raise Fehler("Unbekannte Belegart.")
    if b.zahlungsart not in ("offen", "bank", "kasse"):
        raise Fehler("Unbekannte Zahlungsart.")
    if not b.partner.strip():
        raise Fehler("Bitte Lieferant bzw. Kunde angeben.")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", b.datum):
        raise Fehler("Bitte ein gültiges Datum angeben.")
    if b.belegtyp not in BELEGTYPEN:
        raise Fehler("Unbekannter Belegtyp.")
    b.ust_idnr = re.sub(r"[\s.\-]", "", b.ust_idnr or "").upper()[:20]
    if b.ust_idnr and not re.fullmatch(r"[A-Z]{2}[0-9A-Z]{2,13}", b.ust_idnr):
        raise Fehler(f"„{b.ust_idnr}“ ist keine gültige USt-IdNr. (Länderkürzel + Nummer, z. B. ATU12345678).")
    if b.belegtyp == "schluss" and not b.bezug_beleg_id:
        raise Fehler("Bitte bei der Schlussrechnung die Anzahlung auswählen, die verrechnet wird.")
    if b.waehrung and b.waehrung != "EUR" and (not b.betrag_fw_cent or not b.kurs):
        raise Fehler("Bei Fremdwährung bitte Betrag in Fremdwährung und Umrechnungskurs angeben.")


def _bezug_pruefen(con: sqlite3.Connection, b: BelegEingabe) -> None:
    if not b.bezug_beleg_id:
        return
    r = con.execute("SELECT art, belegtyp, brutto_cent FROM belege WHERE id=?", (b.bezug_beleg_id,)).fetchone()
    if not r or r["art"] != b.art:
        raise Fehler("Der Bezugsbeleg passt nicht (andere Belegart oder nicht gefunden).")
    if b.belegtyp == "schluss":
        if r["belegtyp"] != "anzahlung":
            raise Fehler("Bei einer Schlussrechnung muss der Bezug eine Anzahlung sein.")
        if r["brutto_cent"] > b.brutto_cent:
            raise Fehler("Die Anzahlung ist höher als die Schlussrechnung. Bitte den Gesamtbetrag "
                         "der Schlussrechnung (vor Abzug der Anzahlung) eintragen.")


def fremdwaehrung_umrechnen(betrag_fw_cent: int, kurs: str) -> int:
    """Fremdwährung -> Euro-Cent. kurs wie bei EZB/BMF: 1 EUR = kurs Fremdwährung."""
    try:
        k = float(kurs.replace(",", "."))
    except (AttributeError, ValueError):
        raise Fehler(f"„{kurs}“ ist kein gültiger Kurs.") from None
    if k <= 0:
        raise Fehler("Der Kurs muss größer als 0 sein.")
    return round(betrag_fw_cent / k)


def beleg_anlegen(con: sqlite3.Connection, b: BelegEingabe, vorschlag: bool = True) -> int:
    """Speichert den Beleg und erzeugt (standardmäßig) sofort einen Buchungsvorschlag."""
    _pruefen(b)
    _bezug_pruefen(con, b)
    doppel = moegliche_doppel(con, b)
    cur = con.execute(
        "INSERT INTO belege (belegnr, datum, art, partner, beschreibung, brutto_cent, zahlungsart, datei,"
        " belegtyp, bezug_beleg_id, ust_idnr, waehrung, betrag_fw_cent, kurs)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (b.belegnr.strip() or "-", b.datum, b.art, b.partner.strip(), b.beschreibung.strip(),
         b.brutto_cent, b.zahlungsart, b.datei, b.belegtyp, b.bezug_beleg_id, b.ust_idnr,
         b.waehrung or "EUR", b.betrag_fw_cent, b.kurs),
    )
    beleg_id = cur.lastrowid
    if not vorschlag:
        return beleg_id  # z. B. Kontoauszug mit Ausgleichs-Vorschlag, den bank.py selbst anlegt
    _vorschlag_erzeugen(con, beleg_id, b, doppel)
    con.commit()
    return beleg_id


def beleg_laden(con: sqlite3.Connection, beleg_id: int) -> dict:
    """Beleg mit seinem offenen Vorschlag (nur offene Belege sind änderbar)."""
    r = con.execute(
        "SELECT b.*, v.bu FROM belege b JOIN vorschlaege v ON v.beleg_id = b.id"
        " WHERE b.id=? AND v.status='offen' AND v.zeilen_json IS NULL"
        "   AND NOT EXISTS (SELECT 1 FROM bankumsaetze u WHERE u.beleg_id = b.id)", (beleg_id,)).fetchone()
    if not r:
        raise Fehler("Beleg nicht gefunden oder schon geprüft.")
    return dict(r)


def beleg_aendern(con: sqlite3.Connection, beleg_id: int, b: BelegEingabe) -> None:
    """Korrigiert Belegdaten vor der Freigabe und erzeugt den Vorschlag neu."""
    beleg_laden(con, beleg_id)
    _pruefen(b)
    if b.bezug_beleg_id == beleg_id:
        raise Fehler("Ein Beleg kann sich nicht auf sich selbst beziehen.")
    _bezug_pruefen(con, b)
    doppel = moegliche_doppel(con, b, ohne_id=beleg_id)
    con.execute(
        "UPDATE belege SET belegnr=?, datum=?, art=?, partner=?, beschreibung=?, brutto_cent=?, zahlungsart=?,"
        " belegtyp=?, bezug_beleg_id=?, ust_idnr=?, waehrung=?, betrag_fw_cent=?, kurs=? WHERE id=?",
        (b.belegnr.strip() or "-", b.datum, b.art, b.partner.strip(), b.beschreibung.strip(),
         b.brutto_cent, b.zahlungsart, b.belegtyp, b.bezug_beleg_id, b.ust_idnr, b.waehrung or "EUR",
         b.betrag_fw_cent, b.kurs, beleg_id),
    )
    con.execute("DELETE FROM vorschlaege WHERE beleg_id=? AND status='offen'", (beleg_id,))
    _vorschlag_erzeugen(con, beleg_id, b, doppel)
    con.commit()


def _vorschlag_erzeugen(con: sqlite3.Connection, beleg_id: int, b: BelegEingabe, doppel: list[dict]) -> None:
    gelernt = con.execute(
        "SELECT konto, bu, anzahl FROM lernregeln WHERE art=? AND partner_key=?",
        (b.art, partner_schluessel(b.partner)),
    ).fetchone()
    v = schlage_vor(b.art, b.partner, b.beschreibung, b.zahlungsart, dict(gelernt) if gelernt else None)
    _ki_einarbeiten(v, b, gelernt is not None)

    # Steuersatz vom Beleg hat Vorrang vor Stichwort-Regel bzw. Gelerntem.
    if b.steuersatz is not None and b.steuersatz in BU_FUER_SATZ[b.art]:
        bu_beleg = BU_FUER_SATZ[b.art][b.steuersatz]
        if bu_beleg != v.bu:
            alt = STEUERSCHLUESSEL[v.bu].name if v.bu in STEUERSCHLUESSEL else v.bu
            v.hinweise.insert(0, f"Steuerschlüssel an den Beleg angepasst: dort stehen {b.steuersatz} % "
                                 f"(Vorschlag war „{alt}“).")
            v.bu = bu_beleg
        else:
            v.sicherheit = min(99, v.sicherheit + 10)
    # Doppelte Reverse-Charge-Hinweise (Beleg + Stichwort) vermeiden
    if any("Reverse-Charge" in h for h in b.hinweise):
        v.hinweise = [h for h in v.hinweise if "Reverse-Charge" not in h]
    v.hinweise = list(b.hinweise) + v.hinweise
    for d in doppel:
        v.hinweise.insert(0, f"Möglicher Doppelbeleg: {d['partner']}, Beleg {d['belegnr']} vom "
                             f"{d['datum'][8:10]}.{d['datum'][5:7]}.{d['datum'][:4]} über {euro(d['brutto_cent'])} "
                             "ist schon erfasst.")
        v.sicherheit = min(v.sicherheit, 20)
    _umsatzsteuer_einarbeiten(con, v, b)
    con.execute(
        "INSERT INTO vorschlaege (beleg_id, soll, haben, bu, buchungstext, begruendung, hinweise, sicherheit)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (beleg_id, v.soll, v.haben, v.bu, v.buchungstext, v.begruendung, "\n".join(v.hinweise), v.sicherheit),
    )


WAREN = re.compile(r"\b(ware|waren|material|lieferung|artikel|stück|stk|ersatzteil|hardware|maschine|gerät)", re.I)


def _rc_erkannt(v, b: BelegEingabe) -> bool:
    """Eingangsrechnung ohne deutsche Umsatzsteuer von einem ausländischen Unternehmer?"""
    if b.art != "eingang" or b.steuersatz not in (None, 0):
        return False
    text = " ".join(list(b.hinweise) + list(v.hinweise))
    auslaendisch = bool(b.ust_idnr) and not b.ust_idnr.startswith("DE")
    auf_rechnung = "Auf der Rechnung steht Reverse-Charge" in text
    return auf_rechnung or (auslaendisch and b.steuersatz == 0) or (auslaendisch and "Reverse-Charge" in text)


def _umsatzsteuer_einarbeiten(con: sqlite3.Connection, v, b: BelegEingabe) -> None:
    """Sonderfälle der Umsatzsteuer: Reverse-Charge, EU-Umsätze, Anzahlungen, Korrekturen, Fremdwährung."""
    eingang = b.art == "eingang"

    def sachkonto_setzen(konto: str) -> None:
        if eingang:
            v.soll = konto
        else:
            v.haben = konto

    sachkonto = v.soll if eingang else v.haben

    # Korrektur einer bestimmten Rechnung: deren Konto und Steuerschlüssel übernehmen.
    if b.belegtyp == "korrektur" and b.bezug_beleg_id:
        alt = con.execute("SELECT soll, haben, bu FROM vorschlaege WHERE beleg_id=? AND status='freigegeben'"
                          " AND ausgleich_beleg_id IS NULL ORDER BY id DESC", (b.bezug_beleg_id,)).fetchone()
        if alt:
            sachkonto_setzen(alt["soll"] if eingang else alt["haben"])
            v.bu = alt["bu"]
            sachkonto = v.soll if eingang else v.haben
            v.begruendung = "Konto und Steuerschlüssel wie bei der korrigierten Rechnung."
            v.sicherheit = max(v.sicherheit, 85)

    # § 13b / innergemeinschaftlicher Erwerb
    if _rc_erkannt(v, b) and v.bu not in ("94", "91", "19", "18"):
        eu = bool(b.ust_idnr) and b.ust_idnr[:2] in EU_LAENDER
        if eu and (sachkonto.startswith("5") or WAREN.search(b.beschreibung)) and sachkonto != "5925":
            v.bu = "18" if b.steuersatz == 7 else "19"
            sachkonto_setzen("5425")
            v.hinweise.insert(0, "Innergemeinschaftlicher Erwerb (Ware aus einem anderen EU-Land): Umsatzsteuer "
                                 "und Vorsteuer werden automatisch gebucht (Kz 89 und 61). Bitte prüfen.")
        else:
            v.bu = "94"
            kz = rc_kennzahl(sachkonto, b.ust_idnr)
            v.hinweise.insert(0, "Reverse-Charge (§ 13b UStG): Du schuldest die Umsatzsteuer. Sie wird mit "
                                 f"19 % automatisch gebucht und gleich wieder als Vorsteuer abgezogen (Kz {kz}, "
                                 f"{'47' if kz == '46' else '85'} und 67). Bitte prüfen.")
        v.hinweise = [h for h in v.hinweise if "prüfen, ob Reverse-Charge" not in h
                      and "Steuerschlüssel 94 wählen" not in h and "Steuerschlüssel an den Beleg angepasst" not in h
                      and "Auf der Rechnung steht Reverse-Charge" not in h]
        v.sicherheit = min(v.sicherheit, 70)

    # Ausgangsrechnung an Unternehmer in einem anderen EU-Land
    if (not eingang and b.ust_idnr and b.ust_idnr[:2] in EU_LAENDER and b.belegtyp != "korrektur"
            and v.bu in ("3", "2", "")):
        if WAREN.search(b.beschreibung):
            sachkonto_setzen("4125")
            v.hinweise.insert(0, "Innergemeinschaftliche Lieferung (steuerfrei, Kz 41): kommt in die "
                                 "Zusammenfassende Meldung. Auf der Rechnung müssen beide USt-IdNrn. und der "
                                 "Hinweis „steuerfreie innergemeinschaftliche Lieferung“ stehen; Gelangensbestätigung "
                                 "aufbewahren.")
        else:
            sachkonto_setzen("4336")
            v.hinweise.insert(0, "Sonstige Leistung an einen Unternehmer im EU-Ausland (Kz 21): kommt in die "
                                 "Zusammenfassende Meldung. Auf der Rechnung muss „Steuerschuldnerschaft des "
                                 "Leistungsempfängers“ stehen. Ist es eine Warenlieferung, Konto 4125 wählen.")
        v.bu = ""

    if b.belegtyp == "anzahlung":
        sachkonto_setzen(ANZAHLUNGSKONTO[b.art])
        if v.bu == "" and not b.ust_idnr:
            v.bu = "9" if eingang else "3"
        v.begruendung = ("Geleistete Anzahlung: Vorsteuer ist abziehbar, sobald gezahlt und eine Rechnung da ist."
                         if eingang else
                         "Erhaltene Anzahlung: Die Umsatzsteuer entsteht schon mit dem Geldeingang (§ 13 Abs. 1 "
                         "Nr. 1a Satz 4 UStG).")
        if b.zahlungsart == "offen":
            v.hinweise.insert(0, "Anzahlungsrechnung noch nicht bezahlt: Anzahlungen erst buchen, wenn das Geld "
                                 "geflossen ist. Sonst Zahlungsart auf Bank oder Kasse stellen.")
    elif b.belegtyp == "schluss":
        anz = con.execute("SELECT belegnr, brutto_cent FROM belege WHERE id=?", (b.bezug_beleg_id,)).fetchone()
        if anz:
            v.hinweise.insert(0, f"Schlussrechnung: Die Anzahlung {anz['belegnr']} über {euro(anz['brutto_cent'])} "
                                 "wird verrechnet. Offen bleiben "
                                 f"{euro(b.brutto_cent - anz['brutto_cent'])}.")
    elif b.belegtyp == "korrektur":
        v.hinweise.insert(0, ("Gutschrift / Rechnungskorrektur: Die Buchung wird umgekehrt. Sie mindert "
                              + ("Kosten und Vorsteuer" if eingang else "Erlös und Umsatzsteuer")
                              + " im Monat der Korrektur (§ 17 UStG)."))
    if b.waehrung and b.waehrung != "EUR":
        fw = euro(b.betrag_fw_cent).replace(" €", "")
        v.hinweise.append(f"Rechnung in {b.waehrung}: {fw} {b.waehrung} zum Kurs {b.kurs} "
                          f"= {euro(b.brutto_cent)}. Für die Umsatzsteuer gilt der Monatsdurchschnittskurs des BMF "
                          "(§ 16 Abs. 6 UStG). Weicht die Zahlung später ab, ist die Differenz eine Kursdifferenz "
                          "(4840 Ertrag bzw. 6880 Aufwand).")


def _ki_einarbeiten(v, b: BelegEingabe, gelernt: bool) -> None:
    """Kontovorschlag der KI übernehmen. Was du selbst schon freigegeben hast (gelernt), hat Vorrang."""
    k = b.ki
    if k is None or not getattr(k, "konto", "") or k.konto not in KONTEN or getattr(k, "art", b.art) != b.art:
        return
    sachkonto = v.soll if b.art == "eingang" else v.haben
    if gelernt:
        if k.konto != sachkonto:
            v.hinweise.append(f"Die KI hätte {k.konto} vorgeschlagen: {k.begruendung}")
        return
    if k.konto != sachkonto:
        # Stichwort-Hinweise passen dann nicht mehr; Reverse-Charge-Warnung bleibt.
        v.hinweise = [h for h in v.hinweise if "Reverse-Charge" in h]
    if b.art == "eingang":
        v.soll = k.konto
    else:
        v.haben = k.konto
    if k.bu in STEUERSCHLUESSEL:
        v.bu = k.bu
    v.begruendung = f"KI-Vorschlag: {k.begruendung}" if k.begruendung else "KI-Vorschlag."
    v.sicherheit = max(10, min(k.sicherheit, 85))  # bleibt unter „gelernt“


# ---------- Buchungszeilen ----------

@dataclass
class Zeile:
    konto: str
    soll_cent: int
    haben_cent: int
    kz: str = ""   # UStVA-Kennzahl (Bemessungsgrundlage bzw. Steuer), leer = nicht umsatzsteuerrelevant


# Personen-, Bank- und Kassenkonten: tragen nie die Steuer.
GEGENKONTEN = {"1200", "1600", "1800", "3300"}


EU_LAENDER = {"AT", "BE", "BG", "CY", "CZ", "DK", "EE", "EL", "ES", "FI", "FR", "HR", "HU", "IE", "IT", "LT",
              "LU", "LV", "MT", "NL", "PL", "PT", "RO", "SE", "SI", "SK", "XI"}


def rc_kennzahl(konto: str, ust_idnr: str = "") -> str:
    """UStVA-Kennzahl für § 13b: 46 = sonstige Leistung eines Unternehmers aus einem anderen EU-Land,
    84 = alle übrigen Fälle (Drittland, Bauleistungen, Gebäudereinigung usw.)."""
    if konto == "5920":
        return "84"
    land = ust_idnr.strip().upper()[:2]
    if not land or land in EU_LAENDER:
        return "46"
    return "84"


def steuer_zeilen(konto: str, betrag_cent: int, bu: str, seite: str, rc_kz: str = "") -> list[Zeile]:
    """Eine Sachkonto-Zeile mit Steuerschlüssel in Journalzeilen zerlegen.

    seite = "soll" oder "haben": Seite der Sachkonto-Zeile. Vorsteuer und Umsatzsteuer stehen auf
    derselben Seite wie die Zeile (Haben-Zeile mit Vorsteuer = Korrektur). Bei Reverse-Charge
    (§ 13b, ig. Erwerb) ist der Betrag netto: Vorsteuer auf der Seite der Zeile, die selbst geschuldete
    Umsatzsteuer auf der Gegenseite. Sonst ist der Betrag brutto.
    """
    sk = STEUERSCHLUESSEL.get(bu)
    if sk is None:
        raise Fehler(f"Steuerschlüssel „{bu}“ ist unbekannt.")

    def z(k: str, cent: int, s: str, kz: str) -> Zeile:
        return Zeile(k, cent, 0, kz) if s == "soll" else Zeile(k, 0, cent, kz)

    gegen = "haben" if seite == "soll" else "soll"
    if sk.seite == "rc":
        steuer = round(betrag_cent * sk.satz / 100)
        kz = rc_kz or sk.kz
        zeilen = [z(konto, betrag_cent, seite, kz), z(sk.steuerkonto, steuer, seite, sk.kz_vorsteuer),
                  z(sk.ust_konto, steuer, gegen, kz)]
    elif sk.seite:
        netto, steuer = steuer_aufteilen(betrag_cent, sk.satz)
        kz_steuer = sk.kz or sk.kz_vorsteuer
        zeilen = [z(konto, netto, seite, sk.kz or KZ_FUER_KONTO.get(konto, "")),
                  z(sk.steuerkonto, steuer, seite, kz_steuer)]
    else:
        zeilen = [z(konto, betrag_cent, seite, KZ_FUER_KONTO.get(konto, ""))]
    return [x for x in zeilen if x.soll_cent or x.haben_cent]


def zeilen_berechnen(soll: str, haben: str, bu: str, brutto_cent: int, umkehren: bool = False,
                     rc_kz: str = "") -> list[Zeile]:
    """Zerlegt einen Buchungssatz (Brutto, Soll, Haben, BU) in Journalzeilen.

    Beispiel Eingangsrechnung 119 € Bürobedarf, BU 9:
      Soll 6815  100,00   Soll 1406  19,00   Haben 3300  119,00
    Reverse-Charge (BU 94), Software 100 € netto aus Irland:
      Soll 6837  100,00   Soll 1408  19,00   Haben 3300  100,00   Haben 3835  19,00
    umkehren=True: Gutschrift bzw. Rechnungskorrektur, alle Zeilen mit vertauschten Seiten.
    """
    for nr in (soll, haben):
        if nr not in KONTEN:
            raise Fehler(f"Konto {nr} ist im Kontenrahmen nicht angelegt.")
    if soll == haben:
        raise Fehler("Soll- und Haben-Konto dürfen nicht gleich sein.")
    sk = STEUERSCHLUESSEL.get(bu)
    if sk is None:
        raise Fehler(f"Steuerschlüssel „{bu}“ ist unbekannt.")

    # Steuer gehört zum Sachkonto. Steht das Sachkonto auf der anderen Seite (z. B. Skonto:
    # Soll 3300 an Haben 5736), wird die Steuer dort korrigiert (Vorsteuer im Haben).
    seite = sk.seite
    if seite == "soll" and soll in GEGENKONTEN and haben not in GEGENKONTEN:
        seite = "haben"
    elif seite == "haben" and haben in GEGENKONTEN and soll not in GEGENKONTEN:
        seite = "soll"
    if seite == "haben":    # Umsatzsteuer hängt am Erlöskonto (Haben)
        zeilen = [Zeile(soll, brutto_cent, 0)] + steuer_zeilen(haben, brutto_cent, bu, "haben")
    elif seite:               # Vorsteuer bzw. Reverse-Charge hängt am Kostenkonto (Soll)
        zeilen = steuer_zeilen(soll, brutto_cent, bu, "soll", rc_kz) + [Zeile(haben, 0, brutto_cent)]
    else:
        zeilen = [Zeile(soll, brutto_cent, 0, KZ_FUER_KONTO.get(soll, "")),
                  Zeile(haben, 0, brutto_cent, KZ_FUER_KONTO.get(haben, ""))]
    if umkehren:
        zeilen = [Zeile(z.konto, z.haben_cent, z.soll_cent, z.kz) for z in zeilen]
    return [z for z in zeilen if z.soll_cent or z.haben_cent]


def vorschlag_zeilen(con: sqlite3.Connection, v) -> list[Zeile]:
    """Journalzeilen eines Vorschlags inkl. Belegtyp (Korrektur, Schlussrechnung) und § 13b-Kennzahl.

    v braucht: soll, haben, bu, brutto_cent, art; optional belegtyp, bezug_beleg_id, ust_idnr.
    """
    k = v.keys() if hasattr(v, "keys") else v
    if "zeilen_json" in k and v["zeilen_json"]:   # fest vorgegeben (Splittbuchung, z. B. Lohn)
        return [Zeile(z[0], z[1], z[2], KZ_FUER_KONTO.get(z[0], "")) for z in json.loads(v["zeilen_json"])]
    typ = v["belegtyp"] if "belegtyp" in k and v["belegtyp"] else "rechnung"
    ust_idnr = v["ust_idnr"] if "ust_idnr" in k and v["ust_idnr"] else ""
    ausgleich = "ausgleich_beleg_id" in k and v["ausgleich_beleg_id"] is not None
    sachkonto = v["soll"] if v["art"] == "eingang" else v["haben"]
    zeilen = zeilen_berechnen(v["soll"], v["haben"], v["bu"], v["brutto_cent"],
                              umkehren=(typ == "korrektur" and not ausgleich),
                              rc_kz=rc_kennzahl(sachkonto, ust_idnr) if v["bu"] in ("94", "91") else "")
    if typ != "schluss" or ausgleich or not v["bezug_beleg_id"]:
        return zeilen
    anz = con.execute("SELECT brutto_cent FROM belege WHERE id=?", (v["bezug_beleg_id"],)).fetchone()
    if not anz:
        return zeilen
    a = anz["brutto_cent"]
    if a > v["brutto_cent"]:
        raise Fehler("Die Anzahlung ist höher als die Schlussrechnung.")
    # Gegenkonto (Forderung bzw. Verbindlichkeit) nur um den Restbetrag; die Anzahlung wird aufgelöst und
    # ihre Steuer gegengerechnet, damit Umsatz- bzw. Vorsteuer nicht doppelt angemeldet werden.
    if v["art"] == "ausgang":
        zeilen[0] = Zeile(zeilen[0].konto, zeilen[0].soll_cent - a, 0, zeilen[0].kz)
        zeilen += steuer_zeilen(ANZAHLUNGSKONTO["ausgang"], a, v["bu"], "soll")
    else:
        zeilen[-1] = Zeile(zeilen[-1].konto, 0, zeilen[-1].haben_cent - a, zeilen[-1].kz)
        zeilen += steuer_zeilen(ANZAHLUNGSKONTO["eingang"], a, v["bu"], "haben")
    return [z for z in zeilen if z.soll_cent or z.haben_cent]


# ---------- Review / Freigabe ----------

def vorschlag_aendern(con: sqlite3.Connection, vid: int, soll: str, haben: str, bu: str, text: str) -> None:
    row = con.execute("SELECT status FROM vorschlaege WHERE id=?", (vid,)).fetchone()
    if not row:
        raise Fehler("Vorschlag nicht gefunden.")
    if row["status"] != "offen":
        raise Fehler("Bereits geprüfte Vorschläge können nicht mehr geändert werden.")
    con.execute(
        "UPDATE vorschlaege SET soll=?, haben=?, bu=?, buchungstext=? WHERE id=?",
        (soll.strip(), haben.strip(), bu.strip(), text.strip()[:60], vid),
    )


def freigeben(con: sqlite3.Connection, vid: int) -> int:
    """Schreibt den Vorschlag ins Journal fest. Gibt die Buchungsnummer zurück."""
    v = con.execute(
        "SELECT v.*, b.datum, b.belegnr, COALESCE(v.betrag_cent, b.brutto_cent) AS brutto_cent, b.art, b.partner,"
        " b.belegtyp, b.bezug_beleg_id, b.ust_idnr"
        " FROM vorschlaege v JOIN belege b ON b.id = v.beleg_id WHERE v.id=?",
        (vid,),
    ).fetchone()
    if not v:
        raise Fehler("Vorschlag nicht gefunden.")
    if v["status"] != "offen":
        raise Fehler("Dieser Vorschlag wurde bereits geprüft.")

    from .festschreibung import buchungsdatum
    zeilen = vorschlag_zeilen(con, v)
    datum = buchungsdatum(con, v["datum"])  # Belegmonat festgeschrieben -> im offenen Monat buchen
    nr = con.execute("SELECT COALESCE(MAX(buchungsnr), 0) + 1 FROM buchungen").fetchone()[0]
    con.executemany(
        "INSERT INTO buchungen (buchungsnr, vorschlag_id, datum, belegnr, konto, soll_cent, haben_cent, text,"
        " ustva_kz) VALUES (?,?,?,?,?,?,?,?,?)",
        [(nr, vid, datum, v["belegnr"], z.konto, z.soll_cent, z.haben_cent, v["buchungstext"], z.kz)
         for z in zeilen],
    )
    con.execute("UPDATE vorschlaege SET status='freigegeben', geprueft_am=datetime('now') WHERE id=?", (vid,))

    if v["ausgleich_beleg_id"] is not None or v["zeilen_json"] or v["belegtyp"] == "anzahlung":
        # Zahlungsausgleich, Lohnbuchung bzw. Anzahlung: nichts zu lernen
        # (sonst landet die Schlussrechnung auf 3250)
        return nr

    # Lernen: Sachkonto (nicht das Gegenkonto) für diesen Partner merken.
    sachkonto = v["soll"] if v["art"] == "eingang" else v["haben"]
    con.execute(
        "INSERT INTO lernregeln (art, partner_key, konto, bu, anzahl) VALUES (?,?,?,?,1)"
        " ON CONFLICT(art, partner_key) DO UPDATE SET"
        "   anzahl = CASE WHEN konto=excluded.konto AND bu=excluded.bu THEN anzahl+1 ELSE 1 END,"
        "   konto = excluded.konto, bu = excluded.bu",
        (v["art"], partner_schluessel(v["partner"]), sachkonto, v["bu"]),
    )
    return nr


def stornieren(con: sqlite3.Connection, nr: int) -> int:
    """Macht eine Journalbuchung rückgängig (Storno). Gibt die Nummer der Stornobuchung zurück.

    Nach GoBD wird nichts gelöscht: Es entsteht eine Gegenbuchung mit vertauschten
    Soll-/Haben-Seiten. Der Vorschlag geht zurück nach „Prüfen & freigeben“, damit er
    korrigiert und neu freigegeben oder abgelehnt werden kann.

    ANNAHME: Die Stornobuchung bekommt das Datum der Originalbuchung, damit sich
    Monat, BWA und UStVA dieses Zeitraums wieder ausgleichen. Wurde die UStVA für
    diesen Monat schon abgegeben, muss sie berichtigt werden.
    Ist der Monat der Originalbuchung festgeschrieben, wird das Storno mit dem
    heutigen Datum im offenen Monat gebucht.
    """
    from .festschreibung import buchungsdatum
    zeilen = con.execute("SELECT * FROM buchungen WHERE buchungsnr=? ORDER BY id", (nr,)).fetchall()
    if not zeilen:
        raise Fehler(f"Buchung {nr} gibt es nicht.")
    if zeilen[0]["storno_zu"] is not None:
        raise Fehler(f"Buchung {nr} ist selbst ein Storno und kann nicht storniert werden.")
    if con.execute("SELECT 1 FROM buchungen WHERE storno_zu=?", (nr,)).fetchone():
        raise Fehler(f"Buchung {nr} wurde bereits storniert.")
    neu = con.execute("SELECT COALESCE(MAX(buchungsnr), 0) + 1 FROM buchungen").fetchone()[0]
    con.executemany(
        "INSERT INTO buchungen (buchungsnr, vorschlag_id, datum, belegnr, konto, soll_cent, haben_cent, text, storno_zu,"
        " ustva_kz) VALUES (?,?,?,?,?,?,?,?,?,?)",
        [(neu, z["vorschlag_id"], buchungsdatum(con, z["datum"]), z["belegnr"], z["konto"], z["haben_cent"], z["soll_cent"],
          f"Storno zu Nr. {nr}: {z['text']}"[:120], nr, z["ustva_kz"]) for z in zeilen],
    )
    con.execute("UPDATE vorschlaege SET status='offen', geprueft_am=NULL WHERE id=?", (zeilen[0]["vorschlag_id"],))
    return neu


def ablehnen(con: sqlite3.Connection, vid: int) -> None:
    """Lehnt den Vorschlag ab. Gehört er zu einem aufgeteilten Bankumsatz (Skonto, Sammelzahlung),
    werden die anderen noch offenen Teile mit abgelehnt, damit nichts Halbes gebucht wird."""
    n = con.execute(
        "UPDATE vorschlaege SET status='abgelehnt', geprueft_am=datetime('now') WHERE id=? AND status='offen'",
        (vid,),
    ).rowcount
    if not n:
        raise Fehler("Vorschlag nicht gefunden oder bereits geprüft.")
    con.execute(
        "UPDATE vorschlaege SET status='abgelehnt', geprueft_am=datetime('now')"
        " WHERE status='offen' AND ausgleich_beleg_id IS NOT NULL"
        "   AND beleg_id = (SELECT beleg_id FROM vorschlaege WHERE id=? AND ausgleich_beleg_id IS NOT NULL)",
        (vid,))


# ---------- Auswertungen ----------

def offene_vorschlaege(con: sqlite3.Connection) -> list[dict]:
    from .festschreibung import buchungsdatum
    rows = con.execute(
        "SELECT v.*, b.datum, b.belegnr, b.partner, b.beschreibung, COALESCE(v.betrag_cent, b.brutto_cent) AS brutto_cent,"
        "       b.brutto_cent AS beleg_brutto_cent, b.art, b.zahlungsart, b.datei,"
        "       b.belegtyp, b.bezug_beleg_id, b.ust_idnr, b.waehrung, b.betrag_fw_cent, b.kurs,"
        "       EXISTS (SELECT 1 FROM bankumsaetze u WHERE u.beleg_id = b.id) AS aus_bank,"
        "       ob.belegnr AS ausgleich_nr, ob.datum AS ausgleich_datum"
        " FROM vorschlaege v JOIN belege b ON b.id = v.beleg_id"
        " LEFT JOIN belege ob ON ob.id = v.ausgleich_beleg_id"
        " WHERE v.status='offen' ORDER BY b.datum, v.id"
    ).fetchall()
    ergebnis = []
    for r in rows:
        d = dict(r)
        d["hinweise"] = [h for h in d["hinweise"].split("\n") if h]
        d["buchungsdatum"] = buchungsdatum(con, d["datum"])
        if d["buchungsdatum"] != d["datum"]:
            d["hinweise"].insert(0, "Der Monat dieses Belegs ist schon festgeschrieben. Die Buchung kommt deshalb "
                                    "mit dem heutigen Datum in den laufenden Monat (Belegdatum bleibt sichtbar).")
        try:
            d["zeilen"] = vorschlag_zeilen(con, d)
            d["fehler"] = ""
        except Fehler as e:
            d["zeilen"], d["fehler"] = [], str(e)
        ergebnis.append(d)
    return ergebnis


def journal(con: sqlite3.Connection, konto: str = "", von: str = "", bis: str = "") -> list[dict]:
    """Buchungen gruppiert nach Buchungsnummer, neueste zuerst.

    Filter: konto = nur Buchungen, die dieses Konto berühren (alle Zeilen der Buchung
    bleiben sichtbar); von/bis = Belegdatum (ISO, jeweils einschließlich).
    """
    bed, werte = [], []
    if von:
        bed.append("datum >= ?"); werte.append(von)
    if bis:
        bed.append("datum <= ?"); werte.append(bis)
    if konto:
        bed.append("buchungsnr IN (SELECT buchungsnr FROM buchungen WHERE konto = ?)"); werte.append(konto)
    wo = f" WHERE {' AND '.join(bed)}" if bed else ""
    rows = con.execute(f"SELECT * FROM buchungen{wo} ORDER BY buchungsnr DESC, id", werte).fetchall()
    storniert = dict(con.execute("SELECT storno_zu, buchungsnr FROM buchungen WHERE storno_zu IS NOT NULL").fetchall())
    from .festschreibung import festgeschrieben_bis
    fest_bis = festgeschrieben_bis(con)
    gruppen: dict[int, dict] = {}
    for r in rows:
        g = gruppen.setdefault(r["buchungsnr"], {
            "nr": r["buchungsnr"], "datum": r["datum"], "belegnr": r["belegnr"], "text": r["text"], "zeilen": [],
            "storno_zu": r["storno_zu"], "storniert_durch": storniert.get(r["buchungsnr"]),
            "festgeschrieben": bool(fest_bis) and r["datum"][:7] <= fest_bis})
        g["zeilen"].append(dict(r))
    return list(gruppen.values())


def gebuchte_konten(con: sqlite3.Connection) -> list[str]:
    return [r[0] for r in con.execute("SELECT DISTINCT konto FROM buchungen ORDER BY konto")]


def kennzahlen(con: sqlite3.Connection) -> dict:
    def saldo(konten: tuple[str, ...], seite: str) -> int:
        q = f"SELECT COALESCE(SUM(soll_cent - haben_cent), 0) FROM buchungen WHERE konto IN ({','.join('?'*len(konten))})"
        s = con.execute(q, konten).fetchone()[0]
        return s if seite == "soll" else -s

    status = dict(con.execute("SELECT status, COUNT(*) FROM vorschlaege GROUP BY status").fetchall())
    vorsteuer = saldo(("1401", "1406"), "soll")
    umsatzsteuer = saldo(("3801", "3806"), "haben")
    return {
        "offen": status.get("offen", 0),
        "freigegeben": status.get("freigegeben", 0),
        "abgelehnt": status.get("abgelehnt", 0),
        "vorsteuer": vorsteuer,
        "umsatzsteuer": umsatzsteuer,
        "zahllast": umsatzsteuer - vorsteuer,
    }
