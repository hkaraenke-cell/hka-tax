"""Kategorie Steuerrecht: Steuer-Journal, Übernahme aus der Buchhaltung, Steuer-Chat (KI ersetzt)."""

import pytest
from fastapi.testclient import TestClient

from hka_tax import ki
from hka_tax import steuerrecht as st
from hka_tax.app import create_app


@pytest.fixture
def c(tmp_path, monkeypatch):
    aufrufe = []

    def falsche_anfrage(e, daten_ordner, system, inhalt, schema):
        aufrufe.append((system, inhalt, schema))
        return falsche_anfrage.antwort

    falsche_anfrage.antwort = {"antwort": "Ok.", "buchungen": []}
    monkeypatch.setattr(ki, "_anfrage", falsche_anfrage)
    client = TestClient(create_app(tmp_path / "t.db"))
    client.aufrufe, client.anfrage = aufrufe, falsche_anfrage
    return client


def buchen_handel(c, partner, beschreibung, betrag, konto, bu="9", datum="2026-05-10"):
    c.post("/belege/neu", data=dict(belegnr="X", datum=datum, art="eingang", partner=partner,
                                     beschreibung=beschreibung, betrag=betrag, zahlungsart="bank"))
    vid = c.app.state.con.execute("SELECT MAX(id) FROM vorschlaege").fetchone()[0]
    c.post("/pruefen", data={"auswahl": str(vid), f"soll_{vid}": konto, f"haben_{vid}": "1800",
                             f"bu_{vid}": bu, f"text_{vid}": beschreibung})


def test_seiten_und_menue(c):
    for url in ("/steuerrecht", "/steuerrecht/erfassen", "/steuerrecht/chat"):
        r = c.get(url)
        assert r.status_code == 200
        assert "Steuerrecht" in r.text and "Steuerbuchung erfassen" in r.text


def test_chat_ist_vorerst_ganz_aus(c):
    c.post("/einstellungen", data=dict(api_key="sk-ant-api03-" + "x" * 40, modell="claude-opus-5-5"))
    assert 'href="/steuerrecht/chat"' not in c.get("/steuerrecht").text
    assert "noch ausgeschaltet" in c.get("/steuerrecht/chat").text
    r = c.post("/steuerrecht/chat", data=dict(jahr="2026", nachricht="Hallo"))
    assert "noch nicht eingeschaltet" in r.text and c.aufrufe == []


def test_manuell_hinzurechnung_und_ueberleitung(c):
    buchen_handel(c, "Gasthaus Krone", "Bewirtung Kunde", "119,00", "6640")
    r = c.post("/steuerrecht/erfassen", data=dict(datum="2026-06-01", art="ausserbilanziell", betrag="80",
                                                  text="Bußgeld Falschparken", richtung="hinzurechnung",
                                                  kategorie_a="bussgelder", aktion="buchen"))
    assert "Steuerbuchung S-1 gebucht" in r.text
    u = st.ueberleitung(c.app.state.con, "2026")
    assert u["handel"] == -10000          # 100 € Aufwand netto
    assert u["hinzurechnungen"] == 8000
    assert u["einkommen"] == -2000
    assert "Geldbußen" in r.text


def test_steuerbilanz_buchungssatz_wirkt_auf_ergebnis(c):
    c.post("/steuerrecht/erfassen", data=dict(datum="2026-12-31", art="bilanz", betrag="1.000,00",
                                              text="Drohverlustrückstellung auflösen", soll="3070", haben="6960",
                                              kategorie_b="rueckstellung", aktion="buchen"))
    u = st.ueberleitung(c.app.state.con, "2026")
    assert u["bilanz"] == 100000 and u["steuerbilanz"] == 100000
    zeilen = list(st.steuerbilanz_abweichungen(c.app.state.con, "2026-12-31"))
    assert [(z[1], z[2], z[3]) for z in zeilen] == [("3070", 100000, 0), ("6960", 0, 100000)]
    assert list(st.steuerbilanz_abweichungen(c.app.state.con, "2026-06-30")) == []


def test_fehler_bleibt_im_formular(c):
    r = c.post("/steuerrecht/erfassen", data=dict(datum="2026-12-31", art="bilanz", betrag="10",
                                                  text="x", soll="3070", haben="3070", aktion="buchen"))
    assert "dürfen nicht gleich sein" in r.text and 'value="3070"' in r.text


def test_entwurf_aendern_loeschen_buchen_stornieren(c):
    con = c.app.state.con
    c.post("/steuerrecht/erfassen", data=dict(datum="2026-03-01", art="ausserbilanziell", betrag="50",
                                              text="Geschenk", richtung="hinzurechnung", kategorie_a="geschenke",
                                              aktion="entwurf"))
    sid = con.execute("SELECT MAX(id) FROM steuer_buchungen").fetchone()[0]
    assert "Entwurf ändern" in c.get(f"/steuerrecht/erfassen?id={sid}").text
    c.post("/steuerrecht/erfassen", data=dict(datum="2026-03-01", art="ausserbilanziell", betrag="60",
                                              text="Geschenk", richtung="hinzurechnung", kategorie_a="geschenke",
                                              bearbeiten_id=sid, aktion="entwurf"))
    assert st.laden(con, sid)["betrag_cent"] == 6000
    c.post(f"/steuerrecht/{sid}/aktion", data=dict(aktion="buchen"))
    assert st.laden(con, sid)["status"] == "gebucht"
    r = c.post(f"/steuerrecht/{sid}/aktion", data=dict(aktion="loeschen"))
    assert "nicht gelöscht werden" in r.text
    with pytest.raises(Exception):
        st.aendern(con, sid, st.Eingabe("2026-03-01", "ausserbilanziell", 1, "x", richtung="kuerzung"))
    c.post(f"/steuerrecht/{sid}/aktion", data=dict(aktion="stornieren"))
    assert st.ueberleitung(con, "2026")["hinzurechnungen"] == 0
    assert st.laden(con, sid)["storniert_durch"]
    r = c.post(f"/steuerrecht/{sid}/aktion", data=dict(aktion="stornieren"))
    assert "schon storniert" in r.text


def test_uebernahme_aus_buchhaltung(c):
    con = c.app.state.con
    buchen_handel(c, "Gasthaus Krone", "Bewirtung Kunde", "119,00", "6640")
    v = {x["key"]: x for x in st.vorschlaege(con, "2026")}
    assert v["bewirtung"]["betrag"] == 3000 and v["bewirtung"]["offen"]
    assert "30 % der Bewirtungskosten" in c.get("/steuerrecht?jahr=2026").text
    r = c.post("/steuerrecht/uebernehmen", data=dict(jahr="2026", regel="bewirtung"))
    assert "Aus der Buchhaltung übernommen" in r.text
    assert not {x["key"]: x for x in st.vorschlaege(con, "2026")}["bewirtung"]["offen"]
    # Neue Bewirtung danach: nur die Differenz wird vorgeschlagen
    buchen_handel(c, "Gasthaus Krone", "Bewirtung Kunde 2", "238,00", "6640", datum="2026-07-01")
    assert {x["key"]: x for x in st.vorschlaege(con, "2026")}["bewirtung"]["betrag"] == 6000
    st.uebernehmen(con, "2026", "bewirtung")
    assert st.alle_buchen(con, "2026") == 2
    assert st.ueberleitung(con, "2026")["hinzurechnungen"] == 9000


def test_chat_ohne_schluessel_ist_aus(c, monkeypatch):
    monkeypatch.setattr(st, "CHAT_AKTIV", True)
    assert "Der Steuer-Chat ist aus" in c.get("/steuerrecht/chat").text
    r = c.post("/steuerrecht/chat", data=dict(jahr="2026", nachricht="Hallo"))
    assert "API-Schlüssel" in r.text and c.aufrufe == []


def test_chat_legt_entwuerfe_an_und_korrigiert(c, monkeypatch):
    monkeypatch.setattr(st, "CHAT_AKTIV", True)
    con = c.app.state.con
    c.post("/einstellungen", data=dict(api_key="sk-ant-api03-" + "x" * 40, modell="claude-opus-5-5"))
    buchen_handel(c, "Gasthaus Krone", "Bewirtung Kunde", "119,00", "6640")
    c.anfrage.antwort = {"antwort": "Bußgelder sind nicht abziehbar.", "buchungen": [
        {"aktion": "neu", "id": 0, "art": "ausserbilanziell", "datum": "2026-08-01", "soll": "", "haben": "",
         "richtung": "hinzurechnung", "kategorie": "bussgelder", "betrag": 150, "text": "Bußgeld Falschparken",
         "begruendung": "§ 4 Abs. 5 Nr. 8 EStG"},
        {"aktion": "neu", "id": 0, "art": "bilanz", "datum": "2025-01-01", "soll": "1", "haben": "2",
         "richtung": "", "kategorie": "sonstige", "betrag": 1, "text": "falsch", "begruendung": ""},
    ]}
    r = c.post("/steuerrecht/chat", data=dict(jahr="2026", nachricht="150 € Bußgeld als Aufwand gebucht"))
    assert "Bußgelder sind nicht abziehbar" in r.text and "1 Entwurf" in r.text and "Nicht angelegt" in r.text
    system, inhalt, schema = c.aufrufe[-1]
    assert "6640" in inhalt[0]["text"] and "Bußgeld" in inhalt[0]["text"]  # Kontext + Nachricht
    s = st.eintraege(con, "2026", "entwurf")[0]
    assert s["herkunft"] == "ki" and s["betrag_cent"] == 15000
    st.buchen(con, s["id"])

    # Korrektur eines gebuchten Eintrags: Storno-Entwurf + neuer Entwurf
    c.anfrage.antwort = {"antwort": "Korrigiert.", "buchungen": [
        {"aktion": "aendern", "id": s["id"], "art": "ausserbilanziell", "datum": "2026-08-01", "soll": "",
         "haben": "", "richtung": "hinzurechnung", "kategorie": "bussgelder", "betrag": 240,
         "text": "Bußgeld Falschparken", "begruendung": ""}]}
    c.post("/steuerrecht/chat", data=dict(jahr="2026", nachricht="Korrigiere S-1 auf 240 €"))
    entw = st.eintraege(con, "2026", "entwurf")
    assert len(entw) == 2 and any(e["storno_von"] == s["id"] for e in entw)
    st.alle_buchen(con, "2026")
    assert st.ueberleitung(con, "2026")["hinzurechnungen"] == 24000
    assert len(st.chat_verlauf(con, "2026")) == 4
    c.post("/steuerrecht/chat", data=dict(jahr="2026", aktion="leeren"))
    assert st.chat_verlauf(con, "2026") == []


def test_csv_export(c):
    c.post("/steuerrecht/erfassen", data=dict(datum="2026-06-01", art="ausserbilanziell", betrag="80",
                                              text="Bußgeld", richtung="hinzurechnung", kategorie_a="bussgelder",
                                              aktion="buchen"))
    t = c.get("/steuerrecht.csv?jahr=2026").text
    assert "S-1;2026-06-01;außerbilanziell" in t and "80,00" in t
