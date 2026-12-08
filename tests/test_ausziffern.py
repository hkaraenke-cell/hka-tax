"""Ausziffern mit Skonto, Teil- und Sammelzahlungen."""
from datetime import date

from hka_tax import bank, opos, ustva
from hka_tax import buchhaltung as bh
from hka_tax.db import verbinden


def rechnung(con, nr, art, partner, cent, datum="2026-10-20"):
    bid = bh.beleg_anlegen(con, bh.BelegEingabe(nr, datum, art, partner, "", cent, "offen", steuersatz=19))
    for v in bh.offene_vorschlaege(con):
        if v["beleg_id"] == bid:
            bh.freigeben(con, v["id"])
    con.commit()
    return bid


def alles_freigeben(con):
    for v in bh.offene_vorschlaege(con):
        bh.freigeben(con, v["id"])
    con.commit()


def journal(con, belegnr):
    return {(r["konto"], r["soll_cent"], r["haben_cent"]) for r in con.execute(
        "SELECT * FROM buchungen WHERE belegnr=?", (belegnr,))}


def test_skonto_lieferant_korrigiert_vorsteuer():
    con = verbinden(":memory:")
    rechnung(con, "ER-1", "eingang", "Papier Lange GmbH", 1190_00)
    erg = bank.importieren(con, [bank.Umsatz("2026-11-03", -1166_20, "Papier Lange GmbH", "ER-1 abzgl. 2% Skonto")], None)
    assert erg.zugeordnet == 1 and erg.skonto == 1
    vs = bh.offene_vorschlaege(con)
    assert [(v["soll"], v["haben"], v["bu"], v["brutto_cent"]) for v in vs] == [
        ("3300", "1800", "", 1166_20), ("3300", "5736", "9", 23_80)]
    assert vs[0]["sicherheit"] >= 90
    alles_freigeben(con)
    j = journal(con, "KA 2026-11-03")
    # 23,80 Skonto brutto = 20,00 netto + 3,80 Vorsteuerkorrektur
    assert ("5736", 0, 20_00) in j and ("1406", 0, 3_80) in j and ("3300", 23_80, 0) in j
    assert bank.offene_posten(con) == []
    assert opos.listen(con, date(2026, 11, 30))["eingang"].posten == []
    va = ustva.berechnen(con, ustva.Zeitraum("monat", 2026, 11))
    assert va.kz("66").steuer_cent == -3_80


def test_skonto_kunde_mindert_umsatzsteuer():
    con = verbinden(":memory:")
    rechnung(con, "AR-7", "ausgang", "Becker Handel KG", 595_00)
    bank.importieren(con, [bank.Umsatz("2026-11-04", 577_15, "Becker Handel KG", "Rechnung AR-7")], None)
    vs = bh.offene_vorschlaege(con)
    assert [(v["soll"], v["haben"], v["bu"], v["brutto_cent"]) for v in vs] == [
        ("1800", "1200", "", 577_15), ("4736", "1200", "3", 17_85)]
    alles_freigeben(con)
    j = journal(con, "KA 2026-11-04")
    assert ("4736", 15_00, 0) in j and ("3806", 2_85, 0) in j and ("1200", 0, 17_85) in j
    va = ustva.berechnen(con, ustva.Zeitraum("monat", 2026, 11))
    assert va.kz("81").bemessung_cent == -15_00 and va.kz("81").steuer_cent == -2_85


def test_teilzahlungen_bis_ausgeglichen():
    con = verbinden(":memory:")
    rechnung(con, "AR-4", "ausgang", "Schulz Logistik GmbH", 4760_00)
    erg = bank.importieren(con, [bank.Umsatz("2026-11-05", 2000_00, "Schulz Logistik", "Abschlag AR-4")], None)
    assert erg.teilzahlungen == 1
    v = bh.offene_vorschlaege(con)[0]
    assert v["brutto_cent"] == 2000_00 and "2.760,00 € der Rechnung AR-4 offen" in v["hinweise"][0]
    alles_freigeben(con)
    assert opos.listen(con, date(2026, 11, 30))["ausgang"].posten[0]["offen_cent"] == 2760_00
    # Restzahlung gleicht genau den Rest aus
    erg = bank.importieren(con, [bank.Umsatz("2026-11-20", 2760_00, "Schulz Logistik", "Rest AR-4")], None)
    assert erg.zugeordnet == 1 and erg.teilzahlungen == 0
    alles_freigeben(con)
    assert opos.listen(con, date(2026, 11, 30))["ausgang"].posten == []


def test_sammelzahlung_mit_rechnungsnummern():
    con = verbinden(":memory:")
    for nr, cent in (("AR-2", 1190_00), ("AR-3", 2380_00), ("AR-9", 500_00)):
        rechnung(con, nr, "ausgang", "Becker Handel KG", cent)
    erg = bank.importieren(con, [bank.Umsatz("2026-11-06", 3570_00, "Becker", "AR-2, AR-3")], None)
    assert erg.sammelzahlungen == 1
    vs = bh.offene_vorschlaege(con)
    assert sorted(v["ausgleich_nr"] for v in vs) == ["AR-2", "AR-3"]
    assert [p["belegnr"] for p in bank.offene_posten(con)] == ["AR-9"]


def test_sammelzahlung_nur_ueber_partner():
    con = verbinden(":memory:")
    for nr, cent in (("R1", 100_00), ("R2", 250_00), ("R3", 70_00)):
        rechnung(con, nr, "eingang", "Druckerei Kunz", cent)
    bank.importieren(con, [bank.Umsatz("2026-11-06", -320_00, "Druckerei Kunz", "Sammelüberweisung")], None)
    vs = bh.offene_vorschlaege(con)
    assert sorted(v["ausgleich_nr"] for v in vs) == ["R2", "R3"] and vs[0]["sicherheit"] == 70


def test_ueberzahlung_und_fremde_betraege_nicht_zuordnen():
    con = verbinden(":memory:")
    rechnung(con, "R5", "eingang", "Druckerei Kunz", 100_00)
    rechnung(con, "R6", "eingang", "Druckerei Kunz", 300_00)
    erg = bank.importieren(con, [
        bank.Umsatz("2026-11-06", -150_00, "Druckerei Kunz", "R5"),     # Überzahlung
        bank.Umsatz("2026-11-07", -90_00, "Stadtwerke", "Abschlag"),     # anderer Partner
    ], None)
    assert erg.zugeordnet == 0


def test_skonto_ohne_namen_oder_nummer_nicht():
    posten = [{"id": 1, "art": "eingang", "brutto_cent": 100_00, "belegnr": "Q1", "partner": "Alpha AG",
               "datum": "2026-11-01"}]
    assert bank.finde_ausgleich(bank.Umsatz("2026-11-05", -98_00, "Beta", "Zahlung"), posten) is None
    a = bank.finde_ausgleich(bank.Umsatz("2026-11-05", -98_00, "Alpha AG", "Zahlung"), posten)
    assert a.art == "skonto" and a.teile[0].skonto_cent == 2_00


def test_steuerseite_folgt_dem_sachkonto():
    z = bh.zeilen_berechnen("3300", "5736", "9", 119_00)
    assert [(x.konto, x.soll_cent, x.haben_cent) for x in z] == [
        ("3300", 119_00, 0), ("5736", 0, 100_00), ("1406", 0, 19_00)]
    z = bh.zeilen_berechnen("6815", "3300", "9", 119_00)  # unverändert
    assert ("1406", 19_00, 0) in [(x.konto, x.soll_cent, x.haben_cent) for x in z]


def test_ablehnen_trifft_alle_teile():
    con = verbinden(":memory:")
    rechnung(con, "ER-8", "eingang", "Papier Lange GmbH", 1190_00)
    bank.importieren(con, [bank.Umsatz("2026-11-03", -1166_20, "Papier Lange GmbH", "ER-8")], None)
    bh.ablehnen(con, bh.offene_vorschlaege(con)[0]["id"])
    assert bh.offene_vorschlaege(con) == []
    assert [p["belegnr"] for p in bank.offene_posten(con)] == ["ER-8"]
