import re
from pathlib import Path

from fastapi.testclient import TestClient

from hka_tax.app import create_app
from hka_tax import schnittstelle

BEISPIEL_PDF = Path(__file__).parent / "beispiele" / "buerobedarf_schmidt.pdf"


def _client(tmp_path, **rechte):
    c = TestClient(create_app(tmp_path / "t.db"))
    daten = {"aktiv": "1"} | {f"recht_{r}": "1" for r, an in rechte.items() if an}
    c.post("/schnittstelle", data=daten)
    s = schnittstelle.laden(tmp_path)
    return c, {"Authorization": f"Bearer {s.schluessel}"}


def test_standardmaessig_aus(tmp_path):
    c = TestClient(create_app(tmp_path / "t.db"))
    assert not schnittstelle.laden(tmp_path).aktiv
    r = c.get("/api/v1/status")
    assert r.status_code == 503 and "ausgeschaltet" in r.json()["fehler"]
    assert c.get("/api/v1/openapi.json").status_code == 503
    seite = c.get("/schnittstelle").text
    assert "Schnittstelle ist aus" in seite and "Schnittstelle</a>" in seite


def test_schluessel_noetig(tmp_path):
    c, kopf = _client(tmp_path, belege=True, lesen=True)
    assert c.get("/api/v1/status").status_code == 401
    assert c.get("/api/v1/status", headers={"Authorization": "Bearer falsch"}).status_code == 401
    r = c.get("/api/v1/status", headers=kopf)
    assert r.status_code == 200 and r.json()["rechte"] == ["belege", "lesen"]
    # OpenAPI-Beschreibung ohne Schlüssel, aber nur wenn eingeschaltet
    spec = c.get("/api/v1/openapi.json").json()
    assert "/vorschlaege/{vid}/freigeben" in spec["paths"] and "/journal" not in spec["paths"]
    # Neuer Schlüssel macht den alten ungültig
    c.post("/schnittstelle", data={"aktion": "neuer_schluessel"})
    assert c.get("/api/v1/status", headers=kopf).status_code == 401
    # Protokoll auf der Seite
    seite = c.get("/schnittstelle").text
    assert "GET /status" in seite and "abgelehnt (401)" in seite


def test_beleg_einreichen_bearbeiten_freigeben(tmp_path):
    c, kopf = _client(tmp_path, belege=True, lesen=True)
    r = c.post("/api/v1/belege", headers=kopf, json=dict(
        datum="2026-11-02", art="eingang", partner="Telekom Deutschland GmbH", brutto="59,49",
        belegnr="RE-1", beschreibung="Mobilfunk", zahlungsart="bank", steuersatz=19))
    assert r.status_code == 200, r.text
    v = r.json()["vorschlag"]
    assert v["soll"] == "6805" and v["haben"] == "1800" and v["beleg"]["brutto"] == 59.49
    assert {"konto": "1406", "konto_name": "Abziehbare Vorsteuer 19 %", "soll": 9.5, "haben": 0.0} in v["zeilen"]
    # erscheint in der Oberfläche zur Prüfung
    assert "Telekom" in c.get("/pruefen").text

    # Ohne Rechte: nicht ändern, nicht freigeben
    assert c.patch(f"/api/v1/vorschlaege/{v['id']}", headers=kopf, json={"soll": "6800"}).status_code == 403
    assert c.post(f"/api/v1/vorschlaege/{v['id']}/freigeben", headers=kopf).status_code == 403

    c.post("/schnittstelle", data={"aktiv": "1", "recht_lesen": "1", "recht_bearbeiten": "1", "recht_freigeben": "1"})
    r = c.patch(f"/api/v1/vorschlaege/{v['id']}", headers=kopf, json={"buchungstext": "Telekom November"})
    assert r.json()["vorschlag"]["buchungstext"] == "Telekom November" and r.json()["vorschlag"]["soll"] == "6805"
    assert c.patch(f"/api/v1/vorschlaege/{v['id']}", headers=kopf, json={"soll": "9999"}).status_code == 400

    r = c.post(f"/api/v1/vorschlaege/{v['id']}/freigeben", headers=kopf)
    assert r.json() == {"status": "freigegeben", "id": v["id"], "buchungsnr": 1}
    assert c.post(f"/api/v1/vorschlaege/{v['id']}/freigeben", headers=kopf).status_code == 400

    b = c.get("/api/v1/buchungen", headers=kopf, params={"konto": "6805"}).json()["buchungen"]
    assert len(b) == 1 and b[0]["text"] == "Telekom November"
    assert sum(z["soll"] for z in b[0]["zeilen"]) == sum(z["haben"] for z in b[0]["zeilen"]) == 59.49

    u = c.get("/api/v1/ustva", headers=kopf, params={"art": "monat", "jahr": 2026, "nr": 11}).json()
    assert u["vorsteuer"] == 9.5 and u["zeitraum"] == "November 2026"
    assert c.get("/api/v1/bwa", headers=kopf, params={"monat": "2026-11"}).json()["hat_daten"]
    assert "debitoren" in c.get("/api/v1/offene-posten", headers=kopf).json()
    assert any(k["nr"] == "1800" for k in c.get("/api/v1/konten", headers=kopf).json()["konten"])


def test_beleg_als_datei(tmp_path):
    c, kopf = _client(tmp_path, belege=True, lesen=True)
    r = c.post("/api/v1/belege/datei", headers=kopf,
               files={"datei": ("rechnung.pdf", BEISPIEL_PDF.read_bytes(), "application/pdf")})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["status"] == "zur_pruefung" and d["vorschlag"]["beleg"]["hat_datei"]
    assert c.get("/api/v1/vorschlaege", headers=kopf).json()["vorschlaege"][0]["beleg_id"] == d["beleg_id"]


def test_unvollstaendige_datei_nachreichen(tmp_path):
    c, kopf = _client(tmp_path, belege=True, lesen=True)
    r = c.post("/api/v1/belege/datei", headers=kopf, files={"datei": ("foto.pdf", b"%PDF-1.4 leer", "application/pdf")})
    d = r.json()
    assert d["status"] == "unvollstaendig" and "brutto" in d["fehlt"]
    assert not c.get("/api/v1/vorschlaege", headers=kopf).json()["vorschlaege"]
    r = c.post("/api/v1/belege", headers=kopf, json=dict(
        datum="2026-11-05", art="eingang", partner="Aral", brutto="84.50", zahlungsart="kasse", datei=d["datei"]))
    assert r.json()["vorschlag"]["beleg"]["hat_datei"]
    r = c.post("/api/v1/belege", headers=kopf, json=dict(
        datum="2026-11-05", art="eingang", partner="Aral", brutto="1", datei="gibtsnicht.pdf"))
    assert r.status_code == 404


def test_ungueltige_daten(tmp_path):
    c, kopf = _client(tmp_path, belege=True)
    r = c.post("/api/v1/belege", headers=kopf, json=dict(datum="2.11.2026", art="eingang", partner="X", brutto="1"))
    assert r.status_code == 400 and "Datum" in r.json()["fehler"]
    assert c.post("/api/v1/belege", headers=kopf, json=dict(datum="2026-11-02", art="quatsch", partner="X",
                                                             brutto="1")).status_code == 422
    assert c.get("/api/v1/vorschlaege", headers=kopf).status_code == 403  # lesen ist aus
