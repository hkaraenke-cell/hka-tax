"""Fachlogik: Belege erfassen, Vorschläge erzeugen, freigeben, Journal."""

import json
import re
import sqlite3
from dataclasses import dataclass, field

from .skr04 import KONTEN, STEUERSCHLUESSEL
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


def beleg_anlegen(con: sqlite3.Connection, b: BelegEingabe, vorschlag: bool = True) -> int:
    """Speichert den Beleg und erzeugt (standardmäßig) sofort einen Buchungsvorschlag."""
    _pruefen(b)
    doppel = moegliche_doppel(con, b)
    cur = con.execute(
        "INSERT INTO belege (belegnr, datum, art, partner, beschreibung, brutto_cent, zahlungsart, datei)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (b.belegnr.strip() or "-", b.datum, b.art, b.partner.strip(), b.beschreibung.strip(),
         b.brutto_cent, b.zahlungsart, b.datei),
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
    doppel = moegliche_doppel(con, b, ohne_id=beleg_id)
    con.execute(
        "UPDATE belege SET belegnr=?, datum=?, art=?, partner=?, beschreibung=?, brutto_cent=?, zahlungsart=?"
        " WHERE id=?",
        (b.belegnr.strip() or "-", b.datum, b.art, b.partner.strip(), b.beschreibung.strip(),
         b.brutto_cent, b.zahlungsart, beleg_id),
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
    con.execute(
        "INSERT INTO vorschlaege (beleg_id, soll, haben, bu, buchungstext, begruendung, hinweise, sicherheit)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (beleg_id, v.soll, v.haben, v.bu, v.buchungstext, v.begruendung, "\n".join(v.hinweise), v.sicherheit),
    )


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


# Personen-, Bank- und Kassenkonten: tragen nie die Steuer.
GEGENKONTEN = {"1200", "1600", "1800", "3300"}


def zeilen_berechnen(soll: str, haben: str, bu: str, brutto_cent: int) -> list[Zeile]:
    """Zerlegt einen Buchungssatz (Brutto, Soll, Haben, BU) in Journalzeilen.

    Beispiel Eingangsrechnung 119 € Bürobedarf, BU 9:
      Soll 6815  100,00   Soll 1406  19,00   Haben 3300  119,00
    """
    for nr in (soll, haben):
        if nr not in KONTEN:
            raise Fehler(f"Konto {nr} ist im Kontenrahmen nicht angelegt.")
    if soll == haben:
        raise Fehler("Soll- und Haben-Konto dürfen nicht gleich sein.")
    sk = STEUERSCHLUESSEL.get(bu)
    if sk is None:
        raise Fehler(f"Steuerschlüssel „{bu}“ ist unbekannt.")

    netto, steuer = steuer_aufteilen(brutto_cent, sk.satz)
    seite = sk.seite
    # Steuer gehört zum Sachkonto. Steht das Sachkonto auf der anderen Seite (z. B. Skonto:
    # Soll 3300 an Haben 5736), wird die Steuer dort korrigiert (Vorsteuer im Haben).
    if seite == "soll" and soll in GEGENKONTEN and haben not in GEGENKONTEN:
        seite = "haben"
    elif seite == "haben" and haben in GEGENKONTEN and soll not in GEGENKONTEN:
        seite = "soll"
    if seite == "soll":
        zeilen = [Zeile(soll, netto, 0), Zeile(sk.steuerkonto, steuer, 0), Zeile(haben, 0, brutto_cent)]
    elif seite == "haben":
        zeilen = [Zeile(soll, brutto_cent, 0), Zeile(haben, 0, netto), Zeile(sk.steuerkonto, 0, steuer)]
    else:
        zeilen = [Zeile(soll, brutto_cent, 0), Zeile(haben, 0, brutto_cent)]
    return [z for z in zeilen if z.soll_cent or z.haben_cent]


def vorschlag_zeilen(v) -> list[Zeile]:
    """Journalzeilen eines Vorschlags: fest vorgegeben (Splittbuchung, z. B. Lohn) oder berechnet."""
    if v["zeilen_json"]:
        return [Zeile(k, s, h) for k, s, h in json.loads(v["zeilen_json"])]
    return zeilen_berechnen(v["soll"], v["haben"], v["bu"], v["brutto_cent"])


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
        "SELECT v.*, b.datum, b.belegnr, COALESCE(v.betrag_cent, b.brutto_cent) AS brutto_cent, b.art, b.partner"
        " FROM vorschlaege v JOIN belege b ON b.id = v.beleg_id WHERE v.id=?",
        (vid,),
    ).fetchone()
    if not v:
        raise Fehler("Vorschlag nicht gefunden.")
    if v["status"] != "offen":
        raise Fehler("Dieser Vorschlag wurde bereits geprüft.")

    from .festschreibung import buchungsdatum
    zeilen = vorschlag_zeilen(v)
    datum = buchungsdatum(con, v["datum"])  # Belegmonat festgeschrieben -> im offenen Monat buchen
    nr = con.execute("SELECT COALESCE(MAX(buchungsnr), 0) + 1 FROM buchungen").fetchone()[0]
    con.executemany(
        "INSERT INTO buchungen (buchungsnr, vorschlag_id, datum, belegnr, konto, soll_cent, haben_cent, text)"
        " VALUES (?,?,?,?,?,?,?,?)",
        [(nr, vid, datum, v["belegnr"], z.konto, z.soll_cent, z.haben_cent, v["buchungstext"]) for z in zeilen],
    )
    con.execute("UPDATE vorschlaege SET status='freigegeben', geprueft_am=datetime('now') WHERE id=?", (vid,))

    if v["ausgleich_beleg_id"] is not None or v["zeilen_json"]:
        return nr  # Zahlungsausgleich bzw. Lohnbuchung: nichts zu lernen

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
        "INSERT INTO buchungen (buchungsnr, vorschlag_id, datum, belegnr, konto, soll_cent, haben_cent, text, storno_zu)"
        " VALUES (?,?,?,?,?,?,?,?,?)",
        [(neu, z["vorschlag_id"], buchungsdatum(con, z["datum"]), z["belegnr"], z["konto"], z["haben_cent"], z["soll_cent"],
          f"Storno zu Nr. {nr}: {z['text']}"[:120], nr) for z in zeilen],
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
            d["zeilen"] = vorschlag_zeilen(d)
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
