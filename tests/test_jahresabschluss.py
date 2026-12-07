from datetime import date

from fastapi.testclient import TestClient

from hka_tax import jahresabschluss as ja
from hka_tax.app import create_app
from hka_tax.db import verbinden


def buchen(con, datum, *zeilen):
    for konto, soll, haben in zeilen:
        con.execute(
            "INSERT INTO buchungen (buchungsnr, vorschlag_id, datum, belegnr, konto, soll_cent, haben_cent, text) "
            "VALUES (1, 0, ?, 'B', ?, ?, ?, 't')", (datum, konto, soll, haben))


def beispiel():
    con = verbinden(":memory:")
    con.execute("PRAGMA foreign_keys = OFF")
    buchen(con, "2025-03-01", ("1800", 2_500_000, 0), ("2900", 0, 2_500_000))  # Stammkapital
    buchen(con, "2025-06-01", ("1200", 119_000, 0), ("4400", 0, 100_000), ("3806", 0, 19_000))  # Vorjahr
    buchen(con, "2026-02-10", ("1200", 238_000, 0), ("4400", 0, 200_000), ("3806", 0, 38_000))
    buchen(con, "2026-02-12", ("6815", 10_000, 0), ("1406", 1_900, 0), ("1800", 0, 11_900))
    buchen(con, "2026-03-05", ("6310", 80_000, 0), ("3300", 0, 80_000))
    buchen(con, "2026-12-01", ("4400", 0, 50_000), ("1200", 50_000, 0))  # nach dem Stichtag
    return con


def posten(gruppen, key):
    return next(p for g in gruppen for p in g.posten if p.schluessel == key)


def test_bilanz_und_guv_unterjaehrig():
    a = ja.berechnen(beispiel(), "2026-03")
    assert a.stichtag == "2026-03-31"
    assert a.jahresergebnis == 200_000 - 10_000 - 80_000
    assert a.ausgeglichen
    assert posten(a.aktiva, "forderungen").betrag == 119_000 + 238_000
    assert posten(a.aktiva, "liquide").betrag == 2_500_000 - 11_900
    assert posten(a.passiva, "kapital").betrag == 2_500_000
    assert posten(a.passiva, "vortrag").betrag == 100_000  # Ergebnis 2025
    assert posten(a.passiva, "jahresergebnis").betrag == 110_000
    # USt 19.000 + 38.000 minus Vorsteuer 1.900, verrechnet als sonstige Verbindlichkeit
    assert posten(a.passiva, "verb_sonstige").betrag == 55_100
    g = {p.schluessel: p for p in a.guv}
    assert g["umsatz"].betrag == 200_000 and g["sonst_aufwand"].betrag == 90_000
    assert g["betriebsergebnis"].betrag == 110_000


def test_bank_im_minus_ist_verbindlichkeit():
    con = verbinden(":memory:")
    con.execute("PRAGMA foreign_keys = OFF")
    buchen(con, "2026-01-05", ("6310", 50_000, 0), ("1800", 0, 50_000))
    a = ja.berechnen(con, "2026-01")
    assert posten(a.passiva, "verb_bank").betrag == 50_000
    assert posten(a.passiva, "jahresergebnis").betrag == -50_000
    assert a.ausgeglichen and a.summe_aktiva == 0


def test_steuerrecht_und_einheitsbilanz():
    con = beispiel()
    ja.ABWEICHUNGS_QUELLEN.append(lambda con, bis: [
        ja.Abweichung("2026-03-31", "6640", 0, 3_000, "Bewirtung nicht abziehbar"),
        ja.Abweichung("2026-03-31", "2970", 3_000, 0, "Gegenbuchung"),
    ])
    try:
        h = ja.berechnen(con, "2026-03", "handelsrecht")
        s = ja.berechnen(con, "2026-03", "steuerrecht")
        e = ja.berechnen(con, "2026-03", "einheitsbilanz")
        assert s.jahresergebnis == h.jahresergebnis + 3_000 and s.ausgeglichen
        assert e.jahresergebnis == h.jahresergebnis and e.hinweise
        assert ja.ueberleitung(con, "2026-03")["differenz"] == 3_000
    finally:
        ja.ABWEICHUNGS_QUELLEN.clear()


def test_stichtage():
    con = beispiel()
    m = ja.stichtage(con, date(2026, 12, 7))
    assert m[0] == "2026-12" and m[-1] == "2025-03"


def test_seiten(tmp_path):
    c = TestClient(create_app(tmp_path / "t.db"))
    assert "noch keine freigegebenen Buchungen" in c.get("/jahresabschluss/bilanz").text
    c.post("/beispieldaten")
    seite = c.get("/pruefen").text
    import re
    ids = re.findall(r'name="auswahl" value="(\d+)"', seite)
    daten = {"auswahl": ids}
    for i in ids:
        for f in ("soll", "haben", "bu", "text"):
            m = re.search(rf'name="{f}_{i}"[^>]*value="([^"]*)"', seite) or \
                re.search(rf'name="{f}_{i}".*?<option value="([^"]*)" selected', seite, re.S)
            if m:
                daten[f"{f}_{i}"] = m.group(1)
    c.post("/pruefen", data=daten)
    for rl in ja.RECHNUNGSLEGUNGEN:
        r = c.get(f"/jahresabschluss/bilanz?rl={rl}")
        assert r.status_code == 200 and "Aktiva" in r.text and "Passiva" in r.text
        r = c.get(f"/jahresabschluss/guv?rl={rl}")
        assert r.status_code == 200 and "Umsatzerlöse" in r.text
    assert "Aktiva und Passiva stimmen überein" in c.get("/jahresabschluss/bilanz").text
    assert "Gewinn- und Verlustrechnung" in c.get("/").text  # im Menü
