"""KI-Anbindung: ohne echte Anfragen an Anthropic (die Anfrage wird ersetzt)."""

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from hka_tax import ki
from hka_tax.app import create_app

BEISPIELE = Path(__file__).parent / "beispiele"

ANTWORT_ADOBE = {
    "ist_rechnung": True, "belegart": "eingang", "geschaeftspartner": "Adobe Systems Software Ireland Ltd",
    "rechnungsdatum": "2026-11-08", "rechnungsnummer": "IEN2026-3391", "beschreibung": "Creative Cloud Abo",
    "ust_id_geschaeftspartner": "IE6364992H", "waehrung": "EUR",
    "steuerzeilen": [{"satz": 0, "netto": 59.99, "steuer": 0}], "brutto": 59.99, "reverse_charge": True,
    "bezahlung": "bank", "konto": "6837", "steuerschluessel": "", "begruendung": "Software-Abo (Lizenz).",
    "hinweise": [], "sicherheit": 90,
}
ANTWORT_GEMISCHT = {
    **ANTWORT_ADOBE, "geschaeftspartner": "Hotel Adler", "rechnungsnummer": "H-5531", "reverse_charge": False,
    "ust_id_geschaeftspartner": "DE111222333", "bezahlung": "offen", "konto": "6650", "steuerschluessel": "8",
    "steuerzeilen": [{"satz": 7, "netto": 100, "steuer": 7}, {"satz": 19, "netto": 20, "steuer": 3.8}],
    "brutto": 130.8, "begruendung": "Übernachtung auf Geschäftsreise.", "beschreibung": "Übernachtung mit Frühstück",
}


@pytest.fixture
def app(tmp_path, monkeypatch):
    aufrufe = []

    def falsche_anfrage(e, daten_ordner, system, inhalt, schema):
        aufrufe.append((system, inhalt, schema))
        if "zuordnungen" in schema["properties"]:
            return {"zuordnungen": falsche_anfrage.bank}
        return falsche_anfrage.antwort

    falsche_anfrage.antwort = ANTWORT_ADOBE
    falsche_anfrage.bank = []
    monkeypatch.setattr(ki, "_anfrage", falsche_anfrage)
    c = TestClient(create_app(tmp_path / "t.db"))
    c.aufrufe, c.anfrage = aufrufe, falsche_anfrage
    return c


def test_ohne_schluessel_bleibt_regelbasiert(app):
    r = app.post("/belege/auslesen", files=[("dateien", ("b.pdf", (BEISPIELE / "buerobedarf_schmidt.pdf").read_bytes(),
                                                          "application/pdf"))])
    assert "1 Beleg(e) ausgelesen" in r.text
    assert app.aufrufe == []
    seite = app.get("/belege/neu").text
    assert "wird nur auf deinem Rechner ausgelesen" in seite and "KI" not in seite.split("<main>")[1]


def test_einstellungen_speichern_und_schluessel_nie_anzeigen(app, tmp_path):
    r = app.post("/einstellungen", data=dict(api_key="sk-ant-api03-" + "x" * 40 + "ABCD", modell="claude-sonnet-5-5",
                                             belege="1", firma_name="Muster GmbH"))
    assert "Einstellungen gespeichert" in r.text
    assert "x" * 40 not in r.text and "ABCD" in r.text  # nur gekürzt sichtbar
    e = ki.laden(tmp_path)
    assert e.fuer_belege and not e.fuer_bank and e.modell == "claude-sonnet-5-5" and e.firma == "Muster GmbH"
    # leer lassen = Schlüssel behalten
    app.post("/einstellungen", data=dict(api_key="", modell="claude-opus-5-5", belege="1"))
    assert ki.laden(tmp_path).hat_schluessel
    r = app.post("/einstellungen", data=dict(aktion="loeschen"))
    assert not ki.laden(tmp_path).hat_schluessel
    r = app.post("/einstellungen", data=dict(api_key="mein passwort"))
    assert "nicht wie ein API-Schlüssel" in r.text


def _ki_an(app):
    app.post("/einstellungen", data=dict(api_key="sk-ant-api03-" + "x" * 40, belege="1", bank_ki="1",
                                         firma_name="Muster GmbH"))


def test_beleg_mit_ki(app, tmp_path):
    _ki_an(app)
    pdf = (BEISPIELE / "adobe_reverse_charge.pdf").read_bytes()
    r = app.post("/belege/auslesen", files=[("dateien", ("adobe.pdf", pdf, "application/pdf"))])
    assert "1 Beleg(e) ausgelesen" in r.text
    assert "Mit KI (Claude) gelesen" in r.text and "KI-Vorschlag: Software-Abo" in r.text and "Reverse-Charge" in r.text
    assert 'value="6837"' in r.text
    system, inhalt, schema = app.aufrufe[0]
    assert "Muster GmbH" in system and inhalt[0]["type"] == "document"
    assert "6837" in schema["properties"]["konto"]["enum"]
    # Ergebnis wird gespeichert: Korrigieren löst keine neue Anfrage aus und behält das KI-Konto
    beleg_id = re.search(r"/belege/(\d+)/bearbeiten", r.text).group(1)
    r = app.post(f"/belege/{beleg_id}/bearbeiten", data=dict(
        datum="2026-11-08", art="eingang", partner="Adobe", betrag="59,99", zahlungsart="bank", steuersatz="0"))
    assert "Beleg korrigiert" in r.text and 'value="6837"' in r.text
    assert len(app.aufrufe) == 1


def test_gelernt_hat_vorrang_vor_ki(app):
    _ki_an(app)
    from hka_tax import buchhaltung as bh
    con = app.app.state.con
    con.execute("INSERT INTO lernregeln (art, partner_key, konto, bu, anzahl) VALUES ('eingang', ?, '6815', '', 3)",
                (bh.partner_schluessel("Adobe Systems Software Ireland Ltd"),))
    con.commit()
    r = app.post("/belege/auslesen", files=[("dateien", ("a.pdf", b"%PDF-1.4", "application/pdf"))])
    assert 'value="6815"' in r.text and "Die KI hätte 6837 vorgeschlagen" in r.text


def test_mehrere_steuersaetze_und_ki_fehler(app, monkeypatch):
    _ki_an(app)
    app.anfrage.antwort = ANTWORT_GEMISCHT
    r = app.post("/belege/auslesen", files=[("dateien", ("h.pdf", b"%PDF-1.4", "application/pdf"))])
    assert "Mehrere Steuersätze" in r.text and "7 %: netto 100,00 €" in r.text

    def kaputt(*a, **k):
        raise ki.KiFehler("Keine Verbindung zu Anthropic.")
    monkeypatch.setattr(ki, "_anfrage", kaputt)
    pdf = (BEISPIELE / "buerobedarf_schmidt.pdf").read_bytes()
    r = app.post("/belege/auslesen", files=[("dateien", ("s.pdf", pdf, "application/pdf"))])
    assert "1 Beleg(e) ausgelesen" in r.text and "Regelbasiert ausgelesen" in r.text


def test_ausgangsrechnung_von_ki(app):
    _ki_an(app)
    app.anfrage.antwort = {**ANTWORT_ADOBE, "belegart": "ausgang", "geschaeftspartner": "Müller Maschinenbau GmbH",
                           "reverse_charge": False, "ust_id_geschaeftspartner": "", "bezahlung": "offen",
                           "steuerzeilen": [{"satz": 19, "netto": 5000, "steuer": 950}], "brutto": 5950,
                           "konto": "4400", "steuerschluessel": "3", "begruendung": "Beratungsleistung."}
    r = app.post("/belege/auslesen", files=[("dateien", ("ar.pdf", b"%PDF-1.4", "application/pdf"))])
    assert 'value="1200"' in r.text and 'value="4400"' in r.text


def test_bank_mit_ki(app):
    _ki_an(app)
    from hka_tax import buchhaltung as bh
    con = app.app.state.con
    bid = bh.beleg_anlegen(con, bh.BelegEingabe("R-99", "2026-11-04", "eingang", "Druckerei Kunz", "Flyer", 10000, "offen"))
    app.anfrage.bank = [
        {"nr": 0, "rechnung_id": bid, "konto": "", "steuerschluessel": "", "begruendung": "Skonto abgezogen."},
        {"nr": 1, "rechnung_id": 0, "konto": "6855", "steuerschluessel": "", "begruendung": "Kontoführung."},
        {"nr": 7, "rechnung_id": 0, "konto": "1800", "steuerschluessel": "", "begruendung": "ungültig"},
    ]
    csv = ("Buchungstag;Beguenstigter/Zahlungspflichtiger;Verwendungszweck;Betrag\n"
           "06.11.2026;K. Ltd;Rg 99 abzgl 2% Skonto;-98,00\n"
           "30.11.2026;;Entgelt;-9,90\n").encode()
    r = app.post("/bank/import", data={"zeitraum": "alle"}, files={"datei": ("a.csv", csv, "text/csv")})
    assert "die KI hat 1 weitere Zahlung(en) zugeordnet und 1 Konto-Vorschläge" in r.text
    assert "KI-Zuordnung, vermutlich Skonto (Differenz 2,00 €)" in r.text and 'value="5730"' in r.text
    assert "KI-Vorschlag: Kontoführung." in r.text and 'value="6855"' in r.text
    gesendet = app.aufrufe[-1][1][0]["text"]
    assert "Rg 99 abzgl 2% Skonto" in gesendet and "Druckerei Kunz" in gesendet
    assert bank_rest(con, bid) == 0


def bank_rest(con, bid):
    from hka_tax import bank
    return next((p["rest_cent"] for p in bank.offene_posten(con) if p["id"] == bid), 0)


def test_bank_ki_fehler_bricht_import_nicht_ab(app, monkeypatch):
    _ki_an(app)

    def kaputt(*a, **k):
        raise ki.KiFehler("Keine Verbindung zu Anthropic.")
    monkeypatch.setattr(ki, "_anfrage", kaputt)
    csv = "Buchungstag;Verwendungszweck;Betrag\n30.11.2026;Entgelt;-9,90\n".encode()
    r = app.post("/bank/import", data={"zeitraum": "alle"}, files={"datei": ("a.csv", csv, "text/csv")})
    assert "1 Umsätze eingelesen" in r.text and "KI-Hilfe nicht verfügbar: Keine Verbindung" in r.text


def test_zu_erkannt_robust():
    e, v = ki.zu_erkannt({"brutto": "x", "konto": "9999", "steuerzeilen": None, "rechnungsdatum": "2026-02-30"})
    assert e.datum == "" and e.brutto_cent is None and v.konto == "" and v.art == "eingang"
