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
    assert "Laufende Buchhaltung" in s and "Monatsabschluss" in s
    # Konten steht unten in der Seitenleiste, nach den Gruppen
    assert s.index('href="/journal"') < s.index('leiste-unten') < s.index('href="/konten"')
    # Die UStVA gehört zum Monatsabschluss
    assert s.index("Monatsabschluss") < s.index('href="/ustva"')
    # Gruppen ohne eingebaute Seiten erscheinen nicht
    from hka_tax import navigation
    for gruppe, _, eintraege in navigation.GRUPPEN:
        pfade = {r.path for r in c.app.routes}
        if not any(url in pfade for _, url, _ in eintraege):
            assert f'data-gruppe="{gruppe}"' not in s


def test_zeitraum_und_checkliste(tmp_path):
    import re
    from datetime import date
    c = TestClient(create_app(tmp_path / "t.db"))
    c.post("/beispieldaten")  # Beispielbelege im laufenden Monat
    s = c.get("/").text
    monat = f"{date.today():%Y-%m}"
    assert f'value="{monat}" selected' in s  # Vormonat leer, also laufender Monat
    assert "1. Belege &amp; Freigabe" in s and re.search(r">\d+ offen<", s)
    ids = re.findall(r'name="auswahl" value="(\d+)"', c.get("/pruefen").text)
    c.post("/pruefen", data={"auswahl": ids})
    s = c.get("/").text
    assert "Belege &amp; Freigabe</div>\n    <div class=\"wert\">erledigt" in s
    # Zeitraum umstellen gilt für alle Seiten (Cookie)
    r = c.get("/zeitraum", params={"monat": "2025-03", "zurueck": "/ustva"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/ustva"
    assert "März 2025" in c.get("/ustva").text
    assert "noch keine Belege" in c.get("/").text
    # Rücksprung nur innerhalb des Programms
    r = c.get("/zeitraum", params={"monat": "2025-03", "zurueck": "https://example.com"}, follow_redirects=False)
    assert r.headers["location"] == "/"


def test_suche(tmp_path):
    c = TestClient(create_app(tmp_path / "t.db"))
    c.post("/beispieldaten")
    s = c.get("/suche", params={"q": "Telekom"}).text
    assert "Belege (1)" in s and "RE-2024-118" in s
    assert "Hotel Adler" in c.get("/suche", params={"q": "128,40"}).text
    assert "Konten" in c.get("/suche", params={"q": "Telefon"}).text
    assert "Nichts gefunden" in c.get("/suche", params={"q": "gibtsnicht"}).text


def test_bwa_auf_uebersicht(tmp_path):
    import re
    c = TestClient(create_app(tmp_path / "t.db"))
    assert "Noch keine freigegebenen Buchungen" in c.get("/").text
    c.post("/beispieldaten")
    ids = re.findall(r'name="auswahl" value="(\d+)"', c.get("/pruefen").text)
    c.post("/pruefen", data={"auswahl": ids})
    s = c.get("/").text
    assert "Rohertrag" in s and "Betriebsergebnis" in s and "% Umsatz" in s
