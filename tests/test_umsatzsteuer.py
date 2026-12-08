from datetime import date

import pytest
from fastapi.testclient import TestClient

from hka_tax import buchhaltung as bh
from hka_tax import pflichtangaben
from hka_tax import umsatzsteuer as ust
from hka_tax import ustva
from hka_tax.app import create_app
from hka_tax.db import verbinden


@pytest.fixture
def con(tmp_path):
    return verbinden(tmp_path / "t.db")


def _beleg(con, datum, art, partner, brutto, beschreibung="", zahlungsart="offen", freigeben=True, **extra):
    b = bh.BelegEingabe("R-1", datum, art, partner, beschreibung, brutto, zahlungsart,
                        steuersatz=extra.pop("steuersatz", None), hinweise=extra.pop("hinweise", []))
    for k, v in extra.items():
        setattr(b, k, v)
    bid = bh.beleg_anlegen(con, b)
    v = con.execute("SELECT * FROM vorschlaege WHERE beleg_id=?", (bid,)).fetchone()
    if freigeben:
        bh.freigeben(con, v["id"])
        con.commit()
    return bid, v


def _zeilen(con, bid):
    return {(r["konto"], r["soll_cent"], r["haben_cent"], r["ustva_kz"]) for r in con.execute(
        "SELECT z.* FROM buchungen z JOIN vorschlaege v ON v.id = z.vorschlag_id WHERE v.beleg_id=?", (bid,))}


NOV = ustva.Zeitraum("monat", 2026, 11)
DEZ = ustva.Zeitraum("monat", 2026, 12)


def test_reverse_charge_eu_software_wird_automatisch_gebucht(con):
    bid, v = _beleg(con, "2026-11-03", "eingang", "Adobe Systems Software Ireland Ltd", 10000, "Creative Cloud Abo",
                    steuersatz=0, ust_idnr="IE6364992H",
                    hinweise=["Auf der Rechnung steht Reverse-Charge (§ 13b UStG): Du schuldest die Umsatzsteuer."])
    assert v["bu"] == "94" and v["soll"] == "6837"
    assert "Reverse-Charge (§ 13b UStG): Du schuldest" in v["hinweise"]
    assert "Auf der Rechnung steht" not in v["hinweise"] and "angepasst" not in v["hinweise"]
    assert _zeilen(con, bid) == {("6837", 10000, 0, "46"), ("1407", 1900, 0, "67"),
                                 ("3300", 0, 10000, ""), ("3837", 0, 1900, "46")}
    va = ustva.berechnen(con, NOV)
    assert va.kz("46").bemessung_euro == 100 and va.kz("46").steuer_cent == 1900
    assert va.kz("67").steuer_cent == 1900
    assert va.vorauszahlung_cent == 0


def test_reverse_charge_drittland_und_bauleistung_kz_84(con):
    _beleg(con, "2026-11-04", "eingang", "Cloud Inc. USA", 5000, "Hosting", steuersatz=0,
           hinweise=["Auf der Rechnung steht Reverse-Charge (§ 13b UStG)"], ust_idnr="US123456789")
    bid, v = _beleg(con, "2026-11-05", "eingang", "Bau GmbH", 100000, "Dach", freigeben=False)
    bh.vorschlag_aendern(con, v["id"], "5920", "3300", "94", "Bauleistung")
    bh.freigeben(con, v["id"])
    va = ustva.berechnen(con, NOV)
    assert va.kz("84").bemessung_euro == 1050 and va.kz("84").steuer_cent == 19950
    assert va.kz("67").steuer_cent == 19950 and va.vorauszahlung_cent == 0


def test_innergemeinschaftlicher_erwerb(con):
    bid, v = _beleg(con, "2026-11-06", "eingang", "Holz Huber GmbH (Österreich)", 200000, "Material Holz",
                    steuersatz=0, ust_idnr="ATU12345678")
    assert v["bu"] == "19" and v["soll"] == "5425"
    va = ustva.berechnen(con, NOV)
    assert va.kz("89").bemessung_euro == 2000 and va.kz("89").steuer_elster_cent == 38000
    assert va.kz("61").steuer_cent == 38000 and va.vorauszahlung_cent == 0


def test_deutsche_rechnung_mit_ust_bleibt_normal(con):
    _, v = _beleg(con, "2026-11-06", "eingang", "Bürobedarf Müller", 11900, "Papier", steuersatz=19,
                  ust_idnr="DE123456789")
    assert v["bu"] == "9"


def test_ig_lieferung_und_sonstige_leistung_mit_zm(con):
    _, v = _beleg(con, "2026-11-10", "ausgang", "Client SARL", 500000, "Lieferung Ware Maschine",
                  ust_idnr="FR12345678901")
    assert v["haben"] == "4125" and v["bu"] == ""
    _, v2 = _beleg(con, "2026-11-11", "ausgang", "Klant BV", 120050, "Beratung Projekt X", ust_idnr="NL123456789B01")
    assert v2["haben"] == "4336"
    _beleg(con, "2026-11-12", "ausgang", "Kunde ohne ID", 30000, "Lieferung Ware", freigeben=False)
    va = ustva.berechnen(con, NOV)
    assert va.kz("41").bemessung_euro == 5000 and va.kz("21").bemessung_euro == 1200
    assert va.vorauszahlung_cent == 0
    assert any("Zusammenfassende Meldung" in h for h in va.hinweise)

    zm = ust.zusammenfassende_meldung(con, NOV)
    assert [(z.land, z.ustidnr, z.art, z.betrag_euro) for z in zm.zeilen] == [
        ("FR", "12345678901", "L", 5000), ("NL", "123456789B01", "S", 1200)]
    csv = ust.zm_csv(zm)
    assert csv.splitlines() == ["#v1.1", "Laenderkennzeichen,USt-IdNr.,Betrag(EUR),Art der Leistung",
                                "FR,12345678901,5000,L", "NL,123456789B01,1200,S"]


def test_zm_hinweis_ohne_ustidnr(con):
    _, v = _beleg(con, "2026-11-10", "ausgang", "Ohne ID", 10000, "x", freigeben=False)
    bh.vorschlag_aendern(con, v["id"], "1200", "4125", "", "x")
    bh.freigeben(con, v["id"])
    zm = ust.zusammenfassende_meldung(con, NOV)
    assert not zm.zeilen and "Ohne gültige EU-USt-IdNr." in zm.hinweise[0]


def test_ungueltige_ustidnr(con):
    with pytest.raises(bh.Fehler, match="keine gültige USt-IdNr"):
        _beleg(con, "2026-11-10", "ausgang", "X", 100, ust_idnr="12345")


def test_rechnungskorrektur_mindert_umsatz_und_uebernimmt_konto(con):
    rechnung, _ = _beleg(con, "2026-11-02", "ausgang", "Kunde AG", 119000, "Beratung")
    bid, v = _beleg(con, "2026-12-03", "ausgang", "Kunde AG", 11900, "Gutschrift Nachlass",
                    belegtyp="korrektur", bezug_beleg_id=rechnung)
    assert v["haben"] == "4400" and v["bu"] == "3"
    assert _zeilen(con, bid) == {("1200", 0, 11900, ""), ("4400", 10000, 0, "81"), ("3806", 1900, 0, "81")}
    dez = ustva.berechnen(con, DEZ)
    assert dez.kz("81").bemessung_cent == -10000 and dez.vorauszahlung_cent == -1900
    assert ustva.berechnen(con, NOV).kz("81").bemessung_euro == 1000


def test_eingangsgutschrift_mindert_vorsteuer(con):
    bid, _ = _beleg(con, "2026-11-20", "eingang", "Telekom", 1190, "Gutschrift", steuersatz=19, belegtyp="korrektur")
    assert ("1406", 0, 190, "66") in _zeilen(con, bid)
    assert ustva.berechnen(con, NOV).kz("66").steuer_cent == -190


def test_anzahlung_und_schlussrechnung(con):
    anz, v = _beleg(con, "2026-11-15", "ausgang", "Bauherr GmbH", 119000, "Anzahlung Projekt", zahlungsart="bank",
                    belegtyp="anzahlung")
    assert v["haben"] == "3250" and v["bu"] == "3"
    assert _zeilen(con, anz) == {("1800", 119000, 0, ""), ("3250", 0, 100000, "81"), ("3806", 0, 19000, "81")}
    assert ustva.berechnen(con, NOV).kz("81").bemessung_euro == 1000

    schluss, v = _beleg(con, "2026-12-10", "ausgang", "Bauherr GmbH", 595000, "Schlussrechnung Projekt",
                        belegtyp="schluss", bezug_beleg_id=anz)
    assert "Offen bleiben 4.760,00 €" in v["hinweise"]
    assert _zeilen(con, schluss) == {("1200", 476000, 0, ""), ("4400", 0, 500000, "81"), ("3806", 0, 95000, "81"),
                                     ("3250", 100000, 0, "81"), ("3806", 19000, 0, "81")}
    dez = ustva.berechnen(con, DEZ)
    assert dez.kz("81").bemessung_euro == 4000 and dez.vorauszahlung_cent == 76000


def test_schlussrechnung_braucht_anzahlung(con):
    rechnung, _ = _beleg(con, "2026-11-15", "ausgang", "X", 1000)
    with pytest.raises(bh.Fehler, match="Anzahlung auswählen"):
        _beleg(con, "2026-12-10", "ausgang", "X", 5000, belegtyp="schluss")
    with pytest.raises(bh.Fehler, match="muss der Bezug eine Anzahlung sein"):
        _beleg(con, "2026-12-10", "ausgang", "X", 5000, belegtyp="schluss", bezug_beleg_id=rechnung)


def test_fremdwaehrung(con):
    assert bh.fremdwaehrung_umrechnen(10825, "1,0825") == 10000
    with pytest.raises(bh.Fehler):
        bh.fremdwaehrung_umrechnen(100, "abc")
    _, v = _beleg(con, "2026-11-03", "eingang", "US Tool", 10000, "Software", waehrung="USD",
                  betrag_fw_cent=10825, kurs="1,0825", freigeben=False)
    assert "Rechnung in USD: 108,25 USD zum Kurs 1,0825" in v["hinweise"]
    with pytest.raises(bh.Fehler, match="Fremdwährung"):
        _beleg(con, "2026-11-03", "eingang", "US Tool", 10000, waehrung="USD")


def test_dauerfrist_und_sondervorauszahlung(con):
    for m in range(1, 13):
        _beleg(con, f"2025-{m:02d}-15", "ausgang", "Kunde", 119000)   # je 190 € Umsatzsteuer
    assert ust.sondervorauszahlung_vorschlag(con, 2026) == 20700    # 12 × 190 € / 11 = 207,27 € → 207 €
    e = ust.laden(con)
    assert (e.zeitraum, e.dauerfrist, e.versteuerung) == ("monat", False, "soll")
    e.dauerfrist, e.svz = True, {2026: 20700}
    ust.speichern(con, e)
    e = ust.laden(con)
    assert e.sondervorauszahlung(2026) == 20700
    nov, dez = ustva.berechnen(con, NOV), ustva.berechnen(con, DEZ)
    assert nov.frist == date(2027, 1, 10) and dez.frist == date(2027, 2, 10)
    assert nov.kz("39").steuer_cent == 0 and dez.kz("39").steuer_cent == 20700
    assert dez.vorauszahlung_cent == -20700
    e.zeitraum = "quartal"   # Quartalszahler: keine Sondervorauszahlung
    assert ustva.berechnen(con, ustva.Zeitraum("quartal", 2026, 4), e).kz("39").steuer_cent == 0


def test_ist_versteuerung_nach_zahlung(con):
    e = ust.laden(con)
    e.versteuerung = "ist"
    ust.speichern(con, e)
    rechnung, _ = _beleg(con, "2026-11-20", "ausgang", "Kunde", 119000)
    _beleg(con, "2026-11-21", "ausgang", "Barkunde", 11900, zahlungsart="bank")
    # Teilzahlung im Dezember (wie beim Bankimport: Ausgleichsvorschlag)
    zbid = bh.beleg_anlegen(con, bh.BelegEingabe("Bank", "2026-12-05", "ausgang", "Kunde", "", 59500, "bank"),
                            vorschlag=False)
    con.execute("INSERT INTO vorschlaege (beleg_id, soll, haben, bu, buchungstext, begruendung, sicherheit,"
                " ausgleich_beleg_id) VALUES (?,?,?,?,?,?,?,?)", (zbid, "1800", "1200", "", "Zahlung", "", 90, rechnung))
    vid = con.execute("SELECT id FROM vorschlaege WHERE beleg_id=?", (zbid,)).fetchone()[0]
    bh.freigeben(con, vid)
    nov, dez = ustva.berechnen(con, NOV), ustva.berechnen(con, DEZ)
    assert nov.kz("81").bemessung_euro == 100          # nur die sofort bezahlte Rechnung
    assert dez.kz("81").bemessung_euro == 500          # Hälfte der offenen Rechnung
    assert any("Ist-Versteuerung" in h for h in dez.hinweise)


def test_alte_buchungen_ohne_kennzahl_zaehlen_nach_konto(con):
    _beleg(con, "2026-11-02", "ausgang", "Kunde", 11900)
    # Alte Buchungen nachstellen: Journal-Sperre (Festschreibung) dafür kurz aufheben.
    con.execute("DROP TRIGGER buchungen_nicht_aendern")
    con.execute("UPDATE buchungen SET ustva_kz = NULL")
    assert ustva.berechnen(con, NOV).kz("81").bemessung_euro == 100


def test_pflichtangaben():
    voll = ("Muster GmbH, Hauptstr. 1, 10115 Berlin  USt-IdNr. DE123456789\nRechnung an HKA GmbH\n"
            "Rechnungsnummer 2026-11  Datum 03.11.2026  Leistungsdatum 02.11.2026\n"
            "1 Stück Beratung netto 1.000,00  zzgl. 19 % USt 190,00  Gesamt 1.190,00")
    assert pflichtangaben.pruefen(voll, 119000, "HKA GmbH") == []
    luecken = "Muster GmbH\nDatum 03.11.2026\nBeratung 1.190,00 inkl. 19 % MwSt"
    h = pflichtangaben.pruefen(luecken, 119000, "HKA GmbH")
    assert len(h) == 1 and "Rechnungsnummer" in h[0] and "Steuernummer" in h[0] and "HKA GmbH" in h[0]
    assert pflichtangaben.pruefen(luecken, 11900, "HKA GmbH") == []   # Kleinbetragsrechnung bis 250 €
    assert "Steuerschuldnerschaft" in pflichtangaben.pruefen(voll.replace("19 % USt", "0 %"), 119000, "",
                                                             reverse_charge=True)[0]
    assert pflichtangaben.pruefen("", 100) == []


def test_oberflaeche(tmp_path):
    c = TestClient(create_app(tmp_path / "t.db"))
    r = c.post("/belege/neu", data=dict(datum="2026-11-03", art="eingang", partner="US Tool Inc", beschreibung="Abo",
                                        betrag="", zahlungsart="offen", steuersatz="0", belegtyp="rechnung",
                                        ust_idnr="", waehrung="USD", betrag_fw="108,25", kurs="1,0825"),
               follow_redirects=True)
    assert r.status_code == 200
    con = c.app.state.con if hasattr(c.app.state, "con") else None
    p = c.get("/pruefen").text
    assert "100,00 €" in p and "Rechnung in USD" in p
    assert "Sonderfälle: Gutschrift, Anzahlung, Fremdwährung" in c.get("/belege/neu?von_hand=1").text

    r = c.post("/ustva/einstellungen", data=dict(zeitraum="monat", dauerfrist="1", versteuerung="soll",
                                                 eigene_ustidnr="de 123456789", zm_zeitraum="monat",
                                                 svz_jahr="2026", svz_betrag="1.200,00"), follow_redirects=True)
    assert "gespeichert" in r.text and "DE123456789" in r.text and "1.200,00" in r.text
    u = c.get("/ustva?art=monat&jahr=2026&monat=12").text
    assert "Dauerfristverlängerung" in u and "1.200,00 €" in u and "10.02.2027" in u
    z = c.get("/zm?art=monat&jahr=2026&monat=11")
    assert z.status_code == 200 and "keine innergemeinschaftlichen" in z.text
    csv = c.get("/zm.csv?art=quartal&jahr=2026&quartal=4")
    assert csv.text.startswith("#v1.1")
    assert "Zusammenfassende Meldung" in c.get("/").text


def test_storno_hebt_umsatzsteuer_auf(con):
    _beleg(con, "2026-11-02", "ausgang", "Kunde", 11900)
    nr = con.execute("SELECT MAX(buchungsnr) FROM buchungen").fetchone()[0]
    assert ustva.berechnen(con, NOV).kz("81").bemessung_euro == 100
    bh.stornieren(con, nr)
    va = ustva.berechnen(con, NOV)
    assert va.kz("81").bemessung_euro == 0
    assert not va.kz("81").steuer_cent


def test_lohnbuchung_mit_festen_zeilen(con):
    import json
    bid, v = _beleg(con, "2026-11-30", "eingang", "Lohn", 100000, freigeben=False)
    con.execute("UPDATE vorschlaege SET zeilen_json=? WHERE id=?",
                (json.dumps([["6020", 100000, 0], ["3720", 0, 100000]]), v["id"]))
    bh.freigeben(con, v["id"])
    assert _zeilen(con, bid) == {("6020", 100000, 0, ""), ("3720", 0, 100000, "")}
