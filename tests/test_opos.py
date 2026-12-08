import re
from datetime import date

from fastapi.testclient import TestClient

from hka_tax import opos
from hka_tax import buchhaltung as bh
from hka_tax.app import create_app
from hka_tax.db import verbinden


def beleg(con, nr, datum, art, partner, cent, zahlung="offen"):
    return bh.beleg_anlegen(con, bh.BelegEingabe(nr, datum, art, partner, "", cent, zahlung))


def test_listen_und_alter():
    con = verbinden(":memory:")
    beleg(con, "AR-1", "2026-10-01", "ausgang", "Kunde A", 119_00)
    beleg(con, "ER-1", "2026-11-20", "eingang", "Lieferant B", 59_50)
    beleg(con, "ER-2", "2026-11-21", "eingang", "Tankstelle", 50_00, "kasse")  # sofort bezahlt
    l = opos.listen(con, date(2026, 12, 4))
    assert [p["belegnr"] for p in l["ausgang"].posten] == ["AR-1"]
    assert [p["belegnr"] for p in l["eingang"].posten] == ["ER-1"]
    a = l["ausgang"].posten[0]
    assert a["tage"] == 64 and a["ueberfaellig"]
    assert not l["eingang"].posten[0]["ueberfaellig"]
    assert l["ausgang"].ueberfaellig == 119_00 and l["eingang"].ueberfaellig == 0


def test_abgelehnt_zaehlt_nicht():
    con = verbinden(":memory:")
    bid = beleg(con, "ER-9", "2026-11-01", "eingang", "X", 10_00)
    vid = con.execute("SELECT id FROM vorschlaege WHERE beleg_id=?", (bid,)).fetchone()[0]
    bh.ablehnen(con, vid)
    assert opos.listen(con, date(2026, 12, 4))["eingang"].posten == []


def test_bankzahlung_gleicht_aus(tmp_path):
    c = TestClient(create_app(tmp_path / "t.db"))
    c.post("/beispieldaten")
    ids = re.findall(r'name="auswahl" value="(\d+)"', c.get("/pruefen").text)
    c.post("/pruefen", data={"auswahl": ids})
    s = c.get("/opos?liste=kreditoren").text
    assert "4711" in s and "Kanzlei Weber" in s
    assert "AR-1001" in c.get("/opos").text
    c.post("/bank/import", data={"zeitraum": "alle"},
           files={"datei": ("auszug.csv", c.get("/bank/beispiel.csv").content, "text/csv")})
    s = c.get("/opos?liste=kreditoren").text
    assert "Zahlung gefunden" in s  # Ausgleich vorgeschlagen, noch nicht freigegeben
    ids = re.findall(r'name="auswahl" value="(\d+)"', c.get("/pruefen").text)
    c.post("/pruefen", data={"auswahl": ids})
    s = c.get("/opos").text
    assert "AR-1001" not in s and "AR-1002" not in s and "AR-1003" not in s
    assert "AR-1004" in s and "2.760,00 €" in s and "von 4.760,00 €" in s  # Rest nach Teilzahlung
    assert "PL-552" not in c.get("/opos?liste=kreditoren").text  # mit Skonto ausgeglichen
    assert "4711" not in c.get("/opos?liste=kreditoren").text
    assert 'href="/opos"' in c.get("/").text  # im Menü


def test_fehlende_belege(tmp_path):
    c = TestClient(create_app(tmp_path / "t.db"))
    c.post("/beispieldaten")
    ids = re.findall(r'name="auswahl" value="(\d+)"', c.get("/pruefen").text)
    c.post("/pruefen", data={"auswahl": ids})
    assert "ohne Beleg" not in c.get("/").text  # noch kein Bankimport
    c.post("/bank/import", data={"zeitraum": "alle"},
           files={"datei": ("auszug.csv", c.get("/bank/beispiel.csv").content, "text/csv")})
    s = c.get("/").text
    n = int(re.search(r"(\d+) Bankbuchung", s).group(1))
    assert n == 11  # Beispielbelege haben keine Dateien; Sammelzahlung zählt je Rechnung
    ziele = re.findall(r'action="/belege/(\d+)/datei"', s)
    r = c.post(f"/belege/{ziele[0]}/datei", files={"datei": ("rechnung.pdf", b"%PDF-1.4 test", "application/pdf")})
    assert r.status_code == 200 and "Beleg angehängt" in r.text
    assert f"{n - 1} Bankbuchung" in r.text
    r = c.post(f"/belege/{ziele[1]}/ohne-beleg", data={"grund": ""})
    assert "kurz angeben" in r.text
    r = c.post(f"/belege/{ziele[1]}/ohne-beleg", data={"grund": "Bankgebühr"})
    assert f"{n - 2} Bankbuchung" in r.text
    r = c.post("/belege/1/datei", files={"datei": ("x.exe", b"MZ", "application/octet-stream")})
    assert "PDF oder Foto" in r.text
