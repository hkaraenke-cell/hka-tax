from fastapi.testclient import TestClient

from hka_tax.app import create_app


def test_durchlauf(tmp_path):
    c = TestClient(create_app(tmp_path / "t.db"))
    assert c.get("/").status_code == 200

    r = c.post("/belege/neu", data=dict(belegnr="A1", datum="2026-11-02", art="eingang",
                                         partner="Telekom", beschreibung="Mobilfunk",
                                         betrag="59,49", zahlungsart="bank"),
               files={"datei": ("rechnung.pdf", b"%PDF-1.4 test", "application/pdf")})
    assert r.status_code == 200 and "Beleg gespeichert" in r.text

    seite = c.get("/pruefen").text
    assert "Telekom" in seite and "6805" in seite and "Beleg ansehen" in seite

    r = c.post("/pruefen", data={"auswahl": "1", "soll_1": "6805", "haben_1": "1800", "bu_1": "9", "text_1": "Telekom"})
    assert "1 Buchung(en) freigegeben" in r.text

    j = c.get("/journal").text
    assert "1406" in j and "9,50 €" in j
    csv = c.get("/journal.csv").text
    assert "6805;Telefon;49,99" in csv


def test_fehleingabe_bleibt_im_formular(tmp_path):
    c = TestClient(create_app(tmp_path / "t.db"))
    r = c.post("/belege/neu", data=dict(datum="2026-11-02", art="eingang", partner="X", betrag="abc"))
    assert "kein gültiger Betrag" in r.text and 'value="X"' in r.text


def test_beispieldaten(tmp_path):
    c = TestClient(create_app(tmp_path / "t.db"))
    r = c.post("/beispieldaten")
    assert "12 Beispielbelege" in r.text
    for p in ("/", "/journal", "/konten"):
        assert c.get(p).status_code == 200


def test_bankimport_mit_beispielen(tmp_path):
    c = TestClient(create_app(tmp_path / "t.db"))
    c.post("/beispieldaten")
    # Offene Beispielbelege freigeben
    seite = c.get("/pruefen").text
    import re
    ids = re.findall(r'name="auswahl" value="(\d+)"', seite)
    c.post("/pruefen", data={"auswahl": ids})
    csv = c.get("/bank/beispiel.csv").content
    r = c.post("/bank/import", data={"zeitraum": "alle"}, files={"datei": ("auszug.csv", csv, "text/csv")})
    assert r.status_code == 200
    assert "10 Umsätze eingelesen" in r.text
    assert "6 offenen Rechnungen zugeordnet (davon 1 mit Skonto, 1 Teilzahlung(en), 1 Sammelzahlung(en))" in r.text
    assert "2 waren schon als Beleg erfasst" in r.text
    assert "gleicht Rechnung 4711" in r.text
    b = c.get("/bank").text
    assert "schon erfasst" in b and "Rechnung AR-1001" in b
    assert "Rechnung PL-552 mit Skonto" in b and "Teilzahlung AR-1004" in b
    assert "Sammelzahlung AR-1002, AR-1003" in b


def test_menue_gruppen(tmp_path):
    c = TestClient(create_app(tmp_path / "t.db"))
    s = c.get("/konten").text
    assert "Buchhaltung" in s and "Allgemein" in s
    # Konten steht in der Gruppe Allgemein, nicht bei der Buchhaltung
    assert s.index('menue-titel">Allgemein') < s.index('href="/konten"')
    assert s.index('href="/journal"') < s.index('menue-titel">Allgemein')


def test_bwa_auf_uebersicht(tmp_path):
    import re
    c = TestClient(create_app(tmp_path / "t.db"))
    assert "Noch keine freigegebenen Buchungen" in c.get("/").text
    c.post("/beispieldaten")
    ids = re.findall(r'name="auswahl" value="(\d+)"', c.get("/pruefen").text)
    c.post("/pruefen", data={"auswahl": ids})
    s = c.get("/").text
    assert "Rohertrag" in s and "Betriebsergebnis" in s and "% Umsatz" in s
