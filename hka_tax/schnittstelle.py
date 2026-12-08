"""Lokale Schnittstelle (JSON-API) für spätere Anbindungen, z. B. Langdock.

Grundsätze:
- Standardmäßig AUS. Solange sie aus ist, beantwortet jede Anfrage an /api/v1 nur
  „Schnittstelle ist ausgeschaltet“ – es werden keine Daten herausgegeben.
- Das Programm läuft nur auf 127.0.0.1, ist also von außen ohnehin nicht erreichbar.
  Eine echte Verbindung (z. B. Langdock in der Cloud) braucht später zusätzlich einen
  Tunnel oder Server. Das ist bewusst noch nicht eingebaut.
- Jede Anfrage braucht den Zugangsschlüssel: Header „Authorization: Bearer <schlüssel>“.
- Rechte einzeln schaltbar: Belege einreichen, Daten lesen, Vorschläge bearbeiten,
  Vorschläge freigeben. Freigeben ist standardmäßig aus: die Freigabe bleibt bei dir.
- Jede Anfrage wird protokolliert (Tabelle api_protokoll).

Die Beschreibung der Schnittstelle im OpenAPI-Format liegt (wenn eingeschaltet) unter
/api/v1/openapi.json. Diese Datei kann man später z. B. in Langdock als Integration einlesen.
"""

from __future__ import annotations

import hmac
import json
import secrets
import sqlite3
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Literal

from fastapi import FastAPI, File, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from . import buchhaltung as bh
from . import bwa, opos, ustva
from .skr04 import KONTEN, STEUERSCHLUESSEL, konto_name

VERSION = "1"
PRAEFIX = f"/api/v{VERSION}"

RECHTE = {
    "belege": "Belege einreichen (Datei oder Belegdaten), landen unter „Prüfen & freigeben“",
    "lesen": "Daten lesen: Vorschläge, Journal, UStVA, BWA, offene Posten, Konten",
    "bearbeiten": "Buchungsvorschläge ändern oder ablehnen",
    "freigeben": "Buchungsvorschläge freigeben, also ins Journal schreiben",
}


# ---------- Einstellungen (daten/schnittstelle.json, nie im Repository) ----------

@dataclass
class Einstellungen:
    aktiv: bool = False
    schluessel: str = ""
    belege: bool = True
    lesen: bool = True
    bearbeiten: bool = False
    freigeben: bool = False

    def darf(self, recht: str) -> bool:
        return bool(getattr(self, recht, False))

    @property
    def rechte(self) -> list[str]:
        return [r for r in RECHTE if self.darf(r)]

    @property
    def schluessel_kurz(self) -> str:
        return f"{self.schluessel[:8]}…{self.schluessel[-4:]}" if self.schluessel else ""


def pfad(daten_ordner: Path) -> Path:
    return daten_ordner / "schnittstelle.json"


def laden(daten_ordner: Path) -> Einstellungen:
    e = Einstellungen()
    try:
        roh = json.loads(pfad(daten_ordner).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return e
    for k, v in roh.items():
        if hasattr(e, k) and isinstance(v, type(getattr(e, k))):
            setattr(e, k, v)
    return e


def speichern(daten_ordner: Path, e: Einstellungen) -> None:
    daten_ordner.mkdir(parents=True, exist_ok=True)
    tmp = pfad(daten_ordner).with_suffix(".tmp")
    tmp.write_text(json.dumps(asdict(e), indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(pfad(daten_ordner))


def neuer_schluessel() -> str:
    return "hka_" + secrets.token_urlsafe(32)


# ---------- Protokoll ----------

PROTOKOLL_SCHEMA = """
CREATE TABLE IF NOT EXISTS api_protokoll (
    id       INTEGER PRIMARY KEY,
    zeit     TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    methode  TEXT NOT NULL,
    pfad     TEXT NOT NULL,
    status   INTEGER NOT NULL,
    notiz    TEXT NOT NULL DEFAULT ''
);
"""


def protokoll(con: sqlite3.Connection, anzahl: int = 25) -> list[dict]:
    con.executescript(PROTOKOLL_SCHEMA)
    return [dict(r) for r in con.execute("SELECT * FROM api_protokoll ORDER BY id DESC LIMIT ?", (anzahl,))]


# ---------- Datenformen ----------

def _eur(cent: int | None) -> float | None:
    return None if cent is None else round(cent / 100, 2)


def _vorschlag_json(v: dict) -> dict:
    return {
        "id": v["id"], "beleg_id": v["beleg_id"], "status": v.get("status", "offen"),
        "beleg": {"belegnr": v["belegnr"], "datum": v["datum"], "art": v["art"], "partner": v["partner"],
                  "beschreibung": v["beschreibung"], "brutto": _eur(v["brutto_cent"]),
                  "zahlungsart": v["zahlungsart"], "hat_datei": bool(v.get("datei"))},
        "soll": v["soll"], "soll_name": konto_name(v["soll"]),
        "haben": v["haben"], "haben_name": konto_name(v["haben"]),
        "steuerschluessel": v["bu"], "buchungstext": v["buchungstext"],
        "begruendung": v["begruendung"], "sicherheit": v["sicherheit"], "hinweise": v["hinweise"],
        "zeilen": [{"konto": z.konto, "konto_name": konto_name(z.konto), "soll": _eur(z.soll_cent),
                    "haben": _eur(z.haben_cent)} for z in v["zeilen"]],
        "fehler": v.get("fehler", ""),
    }


class BelegDaten(BaseModel):
    """Belegdaten, z. B. von einer KI bereits ausgelesen. Ergibt einen Buchungsvorschlag zur Prüfung."""
    datum: str = Field(description="Belegdatum im Format JJJJ-MM-TT", examples=["2026-11-02"])
    art: Literal["eingang", "ausgang"] = Field(description="eingang = Eingangsrechnung, ausgang = Ausgangsrechnung")
    partner: str = Field(description="Lieferant bzw. Kunde", max_length=80)
    brutto: str = Field(description="Bruttobetrag in Euro, z. B. \"59,49\" oder \"59.49\"")
    belegnr: str = Field("", max_length=40)
    beschreibung: str = Field("", max_length=60)
    zahlungsart: Literal["offen", "bank", "kasse"] = "offen"
    steuersatz: int | None = Field(None, description="USt-Satz laut Beleg: 19, 7 oder 0")
    datei: str = Field("", description="Name einer vorher per /belege/datei hochgeladenen Datei (optional)")


class VorschlagAenderung(BaseModel):
    soll: str | None = Field(None, description="Soll-Konto (SKR04)")
    haben: str | None = Field(None, description="Haben-Konto (SKR04)")
    steuerschluessel: str | None = Field(None, description="9 = 19 % Vorsteuer, 8 = 7 % Vorsteuer, 3 = 19 % USt, 2 = 7 % USt, leer = ohne")
    buchungstext: str | None = Field(None, max_length=60)


class ApiFehler(Exception):
    def __init__(self, status: int, text: str):
        self.status, self.text = status, text


# ---------- Die Schnittstelle selbst ----------

def erstellen(con: sqlite3.Connection, daten_ordner: Path, w: SimpleNamespace) -> FastAPI:
    """Baut die Unter-App für /api/v1.

    w enthält Hilfsfunktionen aus app.py, damit Belege genauso verarbeitet werden wie
    in der Oberfläche: datei_ablegen (async), auslesen, vorhandene_datei, ki_vorschlag_fuer.
    """
    con.executescript(PROTOKOLL_SCHEMA)
    api = FastAPI(
        title="HKA Tax Schnittstelle", version=VERSION, docs_url=None, redoc_url=None,
        description="Lokale Schnittstelle von HKA Tax. Belege einreichen, Buchungsvorschläge und Journal "
                    "lesen, Vorschläge bearbeiten und (falls erlaubt) freigeben. Beträge in Euro. "
                    "Anmeldung: Header Authorization: Bearer <Zugangsschlüssel>.",
    )

    def recht(name: str) -> None:
        if not laden(daten_ordner).darf(name):
            raise ApiFehler(403, f"Recht „{name}“ ist in HKA Tax unter Allgemein › Schnittstelle nicht freigeschaltet.")

    @api.exception_handler(ApiFehler)
    async def _api_fehler(request: Request, err: ApiFehler):
        return JSONResponse({"fehler": err.text}, status_code=err.status)

    @api.exception_handler(bh.Fehler)
    async def _fach_fehler(request: Request, err: bh.Fehler):
        return JSONResponse({"fehler": str(err)}, status_code=400)

    @api.middleware("http")
    async def zugang(request: Request, call_next):
        e = laden(daten_ordner)
        pfad_ = request.url.path
        if not e.aktiv:
            antwort = JSONResponse({"fehler": "Schnittstelle ist ausgeschaltet."}, status_code=503)
        elif pfad_.endswith("/openapi.json"):
            antwort = await call_next(request)  # nur die Beschreibung, keine Daten
        else:
            kopf = request.headers.get("authorization", "")
            gegeben = kopf[7:].strip() if kopf.lower().startswith("bearer ") else ""
            if not (e.schluessel and gegeben and hmac.compare_digest(gegeben, e.schluessel)):
                antwort = JSONResponse({"fehler": "Zugangsschlüssel fehlt oder ist falsch."}, status_code=401,
                                       headers={"WWW-Authenticate": "Bearer"})
            else:
                antwort = await call_next(request)
        con.execute("INSERT INTO api_protokoll (methode, pfad, status) VALUES (?,?,?)",
                    (request.method, pfad_.removeprefix(PRAEFIX) or "/", antwort.status_code))
        con.commit()
        return antwort

    def vorschlag_zu_beleg(beleg_id: int) -> dict | None:
        for v in bh.offene_vorschlaege(con):
            if v["beleg_id"] == beleg_id:
                return _vorschlag_json(v)
        return None

    # ----- Allgemein -----
    @api.get("/status", summary="Verbindung prüfen: Programm, erlaubte Rechte, offene Vorschläge")
    def status():
        e = laden(daten_ordner)
        return {"programm": "HKA Tax", "schnittstelle": VERSION, "rechte": e.rechte,
                "offene_vorschlaege": bh.kennzahlen(con)["offen"], "heute": date.today().isoformat()}

    @api.get("/konten", summary="Kontenplan (SKR04-Auszug) und Steuerschlüssel")
    def konten():
        recht("lesen")
        return {"konten": [{"nr": k.nr, "name": k.name, "art": k.art} for k in KONTEN.values()],
                "steuerschluessel": [{"schluessel": s, "bezeichnung": b.name, "satz": b.satz} for s, b in STEUERSCHLUESSEL.items()]}

    # ----- Belege -----
    @api.post("/belege/datei", summary="Beleg als Datei (PDF/Foto) einreichen und auslesen lassen")
    async def beleg_datei(datei: UploadFile = File(...)):
        """Liest den Beleg wie die Upload-Fläche aus. Vollständig erkannt: Vorschlag liegt zur Prüfung bereit.
        Sonst: status „unvollstaendig“ mit den erkannten Werten; fehlende Angaben per POST /belege mit
        demselben Dateinamen nachreichen."""
        recht("belege")
        name = await w.datei_ablegen(datei)
        e, hinweise, ki_vorschlag = await run_in_threadpool(w.auslesen, name)
        erkannt = {"datum": e.datum, "partner": e.partner, "belegnr": e.belegnr, "beschreibung": e.beschreibung,
                   "brutto": _eur(e.brutto_cent), "zahlungsart": e.zahlungsart or "offen",
                   "steuersatz": e.steuersatz, "art": ki_vorschlag.art if ki_vorschlag else "eingang"}
        fehlt = [f for f in ("datum", "partner", "brutto") if not erkannt[f]]
        if fehlt:
            return {"status": "unvollstaendig", "datei": name, "erkannt": erkannt, "fehlt": fehlt, "hinweise": hinweise}
        beleg_id = bh.beleg_anlegen(con, bh.BelegEingabe(
            e.belegnr, e.datum, erkannt["art"], e.partner, e.beschreibung, e.brutto_cent, erkannt["zahlungsart"],
            name, e.steuersatz, ["Über die Schnittstelle eingereicht. Bitte kurz mit dem Beleg vergleichen."]
            + [h for h in hinweise if "Briefkopf" not in h], ki_vorschlag))
        return {"status": "zur_pruefung", "datei": name, "beleg_id": beleg_id, "vorschlag": vorschlag_zu_beleg(beleg_id)}

    @api.post("/belege", summary="Beleg aus Daten anlegen (ohne oder mit vorher hochgeladener Datei)")
    def beleg_daten(b: BelegDaten):
        recht("belege")
        datei = w.vorhandene_datei(b.datei) if b.datei else None
        if b.datei and not datei:
            raise ApiFehler(404, "Datei nicht gefunden. Erst per /belege/datei hochladen.")
        beleg_id = bh.beleg_anlegen(con, bh.BelegEingabe(
            b.belegnr, b.datum, b.art, b.partner, b.beschreibung, bh.parse_betrag(b.brutto), b.zahlungsart,
            datei, b.steuersatz, ["Über die Schnittstelle eingereicht."], w.ki_vorschlag_fuer(datei)))
        return {"status": "zur_pruefung", "beleg_id": beleg_id, "vorschlag": vorschlag_zu_beleg(beleg_id)}

    # ----- Buchungsvorschläge -----
    @api.get("/vorschlaege", summary="Offene Buchungsvorschläge (warten auf Freigabe)")
    def vorschlaege():
        recht("lesen")
        return {"vorschlaege": [_vorschlag_json(v) for v in bh.offene_vorschlaege(con)]}

    def offener(vid: int) -> dict:
        v = next((x for x in bh.offene_vorschlaege(con) if x["id"] == vid), None)
        if not v:
            raise ApiFehler(404, "Offener Vorschlag nicht gefunden (evtl. schon freigegeben oder abgelehnt).")
        return v

    @api.patch("/vorschlaege/{vid}", summary="Konten, Steuerschlüssel oder Buchungstext eines Vorschlags ändern")
    def vorschlag_aendern(vid: int, a: VorschlagAenderung):
        recht("bearbeiten")
        v = offener(vid)
        soll = a.soll if a.soll is not None else v["soll"]
        haben = a.haben if a.haben is not None else v["haben"]
        bu = a.steuerschluessel if a.steuerschluessel is not None else v["bu"]
        bh.zeilen_berechnen(soll, haben, bu, v["brutto_cent"])  # prüft Konten/Schlüssel, wirft Fehler
        bh.vorschlag_aendern(con, vid, soll, haben, bu,
                             a.buchungstext if a.buchungstext is not None else v["buchungstext"])
        con.commit()
        return {"vorschlag": _vorschlag_json(offener(vid))}

    @api.post("/vorschlaege/{vid}/ablehnen", summary="Vorschlag ablehnen")
    def vorschlag_ablehnen(vid: int):
        recht("bearbeiten")
        bh.ablehnen(con, vid)
        con.commit()
        return {"status": "abgelehnt", "id": vid}

    @api.post("/vorschlaege/{vid}/freigeben", summary="Vorschlag freigeben und ins Journal schreiben")
    def vorschlag_freigeben(vid: int):
        recht("freigeben")
        try:
            nr = bh.freigeben(con, vid)
            con.commit()
        except bh.Fehler:
            con.rollback()
            raise
        return {"status": "freigegeben", "id": vid, "buchungsnr": nr}

    # ----- Auswertungen -----
    @api.get("/buchungen", summary="Journal: freigegebene Buchungen, optional gefiltert")
    def buchungen(konto: str = "", von: str = "", bis: str = ""):
        """konto = nur Buchungen, die dieses Konto berühren; von/bis = Belegdatum JJJJ-MM-TT (einschließlich)."""
        recht("lesen")
        return {"buchungen": [
            {"buchungsnr": g["nr"], "datum": g["datum"], "belegnr": g["belegnr"], "text": g["text"],
             "zeilen": [{"konto": z["konto"], "konto_name": konto_name(z["konto"]), "soll": _eur(z["soll_cent"]),
                         "haben": _eur(z["haben_cent"])} for z in g["zeilen"]]}
            for g in bh.journal(con, konto, von, bis)]}

    @api.get("/ustva", summary="Umsatzsteuervoranmeldung (Kennzahlen) für einen Monat oder ein Quartal")
    def ustva_(art: Literal["monat", "quartal"] = "monat", jahr: int | None = None, nr: int | None = None):
        """Ohne jahr/nr: der letzte abgeschlossene Monat bzw. das letzte Quartal."""
        recht("lesen")
        zr = ustva.zeitraum_aus(art, jahr, nr)
        va = ustva.berechnen(con, zr)
        return {"zeitraum": zr.name, "von": zr.von.isoformat(), "bis_ausschliesslich": zr.bis.isoformat(),
                "frist": zr.frist.isoformat(), "anzahl_buchungen": va.anzahl_buchungen,
                "kennzahlen": [{"kz": k.kz, "bezeichnung": k.bezeichnung, "bemessung": _eur(k.bemessung_cent),
                                "kz_steuer": k.kz_steuer, "steuer": _eur(k.steuer_elster_cent)}
                               for k in va.kennzahlen if k.befuellt],
                "umsatzsteuer": _eur(va.umsatzsteuer_cent), "vorsteuer": _eur(va.vorsteuer_cent),
                "vorauszahlung": _eur(va.vorauszahlung_cent), "hinweise": va.hinweise}

    @api.get("/bwa", summary="Kurz-BWA für einen Monat (JJJJ-MM) mit Jahreswerten")
    def bwa_(monat: str = ""):
        recht("lesen")
        b = bwa.berechnen(con, monat or None)
        return {"monat": b.monat, "hat_daten": b.hat_daten,
                "zeilen": [{"posten": z.name, "art": z.art, "monat": _eur(z.monat), "jahr": _eur(z.jahr)}
                           for z in b.zeilen]}

    @api.get("/offene-posten", summary="Offene Forderungen (Debitoren) und Verbindlichkeiten (Kreditoren)")
    def offene_posten():
        recht("lesen")
        l = opos.listen(con)
        def liste(x):
            return {"summe": _eur(x.summe), "ueberfaellig": _eur(x.ueberfaellig), "posten": [
                {"beleg_id": p["id"], "belegnr": p["belegnr"], "datum": p["datum"], "partner": p["partner"],
                 "beschreibung": p["beschreibung"], "brutto": _eur(p["brutto_cent"]), "tage": p["tage"],
                 "ueberfaellig": p["ueberfaellig"]} for p in x.posten]}
        return {"debitoren": liste(l["ausgang"]), "kreditoren": liste(l["eingang"])}

    return api
