from decimal import Decimal

from fastapi.testclient import TestClient

from hka_tax import lohn
from hka_tax.app import create_app
from hka_tax.lohnsteuer import LStEingabe, berechnen


def lst(re4, **kw):
    kw.setdefault("kvz", Decimal("2.9"))
    return berechnen(LStEingabe(re4_cent=re4, **kw))


def test_lohnsteuer_2026_von_hand_nachgerechnet():
    # 3.000 € StKl I, kinderlos: Jahreslohn 36.000, ANP 1.230, SAP 36,
    # Vorsorgepauschale RV 3.348 + KV/PV (7 % + 1,45 % + 2,4 %) 3.906 = 7.254
    # zvE 27.480 -> Tarif 2026 Zone 3: 3.517 € im Jahr -> 293,08 € im Monat
    e = lst(300000, stkl=1, pvz=1, r=1)
    assert (e.lst_cent, e.solz_cent, e.bk_cent) == (29308, 0, 29308)
    assert e.vsp == 7254


def test_lohnsteuer_klassen_und_soli():
    assert lst(300000, stkl=3, pvz=1).lst_cent == 3533
    assert lst(300000, stkl=6, pvz=1).lst_cent == 66500
    hoch = lst(800000, stkl=1, pvz=1)
    assert hoch.lst_cent == 181033 and hoch.solz_cent == 1362   # Milderungszone Soli
    # Unter dem Grundfreibetrag keine Steuer
    assert lst(100000, stkl=1).lst_cent == 0
    # Kinderfreibeträge ändern die Lohnsteuer nicht, aber Soli/Kirchensteuer-Basis
    mit = lst(800000, stkl=1, zkf=Decimal(1), r=1)
    ohne = lst(800000, stkl=1, r=1)
    assert mit.lst_cent == ohne.lst_cent and mit.bk_cent < ohne.bk_cent and mit.solz_cent < ohne.solz_cent


def mitarbeiter(**kw):
    m = dict(id=1, name="Anna Muster", art="angestellt", steuerklasse=1, kinderfreibetraege=0, konfession="ev",
             bundesland="NW", kv_art="gesetzlich", zusatzbeitrag=2.9, rv_pflicht=1, av_pflicht=1, hat_kinder=0,
             kinder_unter_25=0, pkv_beitrag_cent=0, kv_zuschuss_cent=0, u1_satz=1.6, u2_satz=0.44,
             brutto_cent=300000, geburtsdatum="1990-01-01", krankenkasse="TK", personalnr="", anschrift="",
             eintritt="", austritt="", steuer_id="", sv_nummer="", iban="")
    m.update(kw)
    return m


def test_sv_angestellt():
    a = lohn.berechnen(mitarbeiter(), "2026-11")
    assert a.kv_an == 26250 and a.kv_ag == 26250       # 8,75 % von 3.000
    assert a.pv_an == 7200 and a.pv_ag == 5400         # 1,8 % + 0,6 % kinderlos / 1,8 %
    assert a.rv_an == a.rv_ag == 27900
    assert a.av_an == a.av_ag == 3900
    assert a.kirchensteuer == 2637                      # 9 % von 293,08
    assert a.netto == 300000 - 29308 - 2637 - (26250 + 7200 + 27900 + 3900)
    zeilen = lohn.buchungszeilen(a)
    assert sum(z.soll_cent for z in zeilen) == sum(z.haben_cent for z in zeilen)
    assert {z.konto for z in zeilen} == {"6020", "6110", "3720", "3730", "3740"}


def test_sv_bemessungsgrenze_kinder_sachsen():
    a = lohn.berechnen(mitarbeiter(brutto_cent=900000, hat_kinder=1, kinder_unter_25=3, bundesland="SN"), "2026-11")
    assert a.kv_an == round(581250 * 0.0875)            # gedeckelt bei 5.812,50
    assert a.rv_an == round(845000 * 0.093)             # gedeckelt bei 8.450
    assert a.pv_ag == round(581250 * 0.013)             # Sachsen: AG 1,3 %
    assert a.pv_an == 10463                             # AN 2,3 % - 2 Abschläge = 1,8 %, 10.462,5 Cent aufgerundet


def test_minijob_und_gf():
    a = lohn.berechnen(mitarbeiter(art="minijob", brutto_cent=60300, av_pflicht=0), "2026-11")
    assert a.lohnsteuer == 0 and a.pausch_steuer == 1206 and a.kv_ag == 7839 and a.rv_ag == 9045
    assert a.rv_an == 2171 and a.netto == 60300 - 2171
    assert {z.konto for z in lohn.buchungszeilen(a)} >= {"6035", "6040", "6110", "3740"}

    gf = lohn.berechnen(mitarbeiter(art="gf", kv_art="privat", rv_pflicht=0, av_pflicht=0, u1_satz=0, u2_satz=0,
                                    brutto_cent=800000, pkv_beitrag_cent=70000, kv_zuschuss_cent=35000), "2026-11")
    assert gf.sv_an == 0 and gf.sv_ag == 0 and gf.auszahlung == gf.netto + 35000
    zeilen = lohn.buchungszeilen(gf)
    assert ("6024", 800000) in [(z.konto, z.soll_cent) for z in zeilen]
    assert ("6130", 35000) in [(z.konto, z.soll_cent) for z in zeilen]


def test_midijob_reduzierter_an_anteil():
    a = lohn.berechnen(mitarbeiter(brutto_cent=100000), "2026-11")
    assert a.rv_an < round(100000 * 0.093) and a.rv_an + a.rv_ag > 0


def test_durchlauf_lohn(tmp_path):
    c = TestClient(create_app(tmp_path / "t.db"))
    for p in ("/lohn", "/lohn/mitarbeiter", "/lohn/mitarbeiter/neu", "/lohn/abgaben"):
        assert c.get(p).status_code == 200
    r = c.post("/lohn/mitarbeiter/neu", data=dict(
        name="Anna Muster", art="angestellt", brutto="3.000,00", steuerklasse="1", kinderfreibetraege="0",
        konfession="ev", bundesland="NW", krankenkasse="TK", kv_art="gesetzlich", zusatzbeitrag="2,9",
        rv_pflicht="1", av_pflicht="1", kinder_unter_25="0", u1_satz="1,6", u2_satz="0,44",
        geburtsdatum="1990-01-01"))
    assert "Anna Muster gespeichert" in r.text
    seite = c.get("/lohn?monat=2026-11").text
    assert "Noch abzurechnen" in seite and "Anna Muster" in seite

    r = c.post("/lohn/abrechnen", data={"monat": "2026-11", "auswahl": "1", "brutto_1": "3.000,00"})
    assert "1 Lohnabrechnung(en)" in r.text and "PDF" in r.text
    pdf = c.get("/lohn?monat=2026-11").text.split('/belege/datei/')[1].split('"')[0]
    assert c.get(f"/belege/datei/{pdf}").content.startswith(b"%PDF")

    # doppelt abrechnen geht nicht
    r = c.post("/lohn/abrechnen", data={"monat": "2026-11", "auswahl": "1"})
    assert "schon abgerechnet" in r.text

    p = c.get("/pruefen").text
    assert "Lohnabrechnung" in p and "3720" in p and "soll_" not in p

    abg = c.get("/lohn/abgaben?monat=2026-11").text
    assert "293,08 €" in abg and "noch nicht freigegeben" in abg

    vid = c.app.state.con.execute("SELECT id FROM vorschlaege").fetchone()[0]
    r = c.post("/pruefen", data={"auswahl": str(vid)})
    assert "1 Buchung(en) freigegeben" in r.text
    j = c.get("/journal").text
    assert "6020" in j and "3740" in j and "3.000,00 €" in j
    # freigegebene Abrechnung lässt sich nicht mehr löschen
    r = c.post("/lohn/1/loeschen")
    assert "schon freigegeben" in r.text
    assert "noch nicht freigegeben" not in c.get("/lohn/abgaben?monat=2026-11").text


def test_abrechnung_loeschen(tmp_path):
    c = TestClient(create_app(tmp_path / "t.db"))
    c.post("/lohn/mitarbeiter/neu", data=dict(name="Mini Job", art="minijob", brutto="500", bundesland="BY",
                                              kv_art="gesetzlich", rv_pflicht="1"))
    c.post("/lohn/abrechnen", data={"monat": "2026-11", "auswahl": "1"})
    assert c.app.state.con.execute("SELECT COUNT(*) FROM belege").fetchone()[0] == 1
    r = c.post("/lohn/1/loeschen")
    assert "gelöscht" in r.text
    assert c.app.state.con.execute("SELECT COUNT(*) FROM belege").fetchone()[0] == 0


def test_fehleingabe_mitarbeiter(tmp_path):
    c = TestClient(create_app(tmp_path / "t.db"))
    r = c.post("/lohn/mitarbeiter/neu", data=dict(name="X", art="angestellt", brutto="", bundesland="NW",
                                                  kv_art="gesetzlich"))
    assert "Bruttogehalt" in r.text and 'value="X"' in r.text


def test_stornierte_lohnbuchung_nicht_loeschbar():
    from hka_tax import buchhaltung as bh, lohn
    from hka_tax.db import verbinden
    con = verbinden(":memory:")
    daten = {k: v for k, v in mitarbeiter().items() if k != "id"}
    mid = lohn.mitarbeiter_speichern(con, daten)
    lid = lohn.abrechnung_anlegen(con, mid, "2026-11", None, pdf_erzeugen=lambda *a, **k: None)
    beleg_id = con.execute("SELECT beleg_id FROM lohnabrechnungen WHERE id=?", (lid,)).fetchone()[0]
    vid = con.execute("SELECT id FROM vorschlaege WHERE beleg_id=?", (beleg_id,)).fetchone()[0]
    nr = bh.freigeben(con, vid)
    bh.stornieren(con, nr)
    con.commit()
    import pytest
    with pytest.raises(bh.Fehler, match="storniert"):
        lohn.abrechnung_loeschen(con, lid)
