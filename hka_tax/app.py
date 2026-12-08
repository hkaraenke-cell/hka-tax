"""Weboberfläche (FastAPI + Jinja-Templates, kein JavaScript-Build nötig)."""

import csv
import io
import os
import re
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import bank
from . import buchhaltung as bh
from . import bwa
from . import lohn_routen
from . import festschreibung as fs
from . import jahresabschluss as ja
from . import opos
from . import steuerrecht as st
from . import pflichtangaben
from . import umsatzsteuer as ust
from . import ustva
from .auslesen import BILD_ENDUNGEN, rechnung_auslesen, text_aus_datei
from .db import db_pfad, verbinden
from . import ki
from . import schnittstelle
from . import monatsablauf
from . import navigation as nav
from .skr04 import KONTEN, STEUERSCHLUESSEL, konto_name

HIER = Path(__file__).parent
WAEHRUNGEN = ["EUR", "USD", "GBP", "CHF", "PLN", "CZK", "DKK", "SEK", "NOK", "JPY", "CAD", "AUD"]
MAX_DATEI = 20 * 1024 * 1024


def create_app(db_datei: Path | str | None = None) -> FastAPI:
    app = FastAPI(title="HKA Tax")
    con = verbinden(Path(db_datei) if db_datei else None)
    beleg_ordner = (Path(db_datei) if db_datei and str(db_datei) != ":memory:" else db_pfad()).parent / "belege"
    daten_ordner = beleg_ordner.parent

    app.mount("/static", StaticFiles(directory=HIER / "static"), name="static")
    tpl = Jinja2Templates(directory=HIER / "templates")
    tpl.env.filters["euro"] = bh.euro
    tpl.env.filters["datum"] = lambda iso: f"{iso[8:10]}.{iso[5:7]}.{iso[0:4]}" if iso else ""
    tpl.env.globals.update(KONTEN=KONTEN, STEUERSCHLUESSEL=STEUERSCHLUESSEL, konto_name=konto_name)

    def pfade() -> set[str]:
        return {r.path for r in app.routes if "GET" in (getattr(r, "methods", None) or ())}

    def zeitraum(request: Request) -> str:
        """Gewählter Monat (yyyy-mm) aus der Auswahl oben, sonst der Standard (meist Vormonat)."""
        m = request.cookies.get(nav.COOKIE, "")
        return m if nav.gueltig(m) else nav.standard_monat(con)

    def seite(request: Request, name: str, **ctx):
        ctx.setdefault("meldung", request.query_params.get("meldung", ""))
        ctx.setdefault("fehler", request.query_params.get("fehler", ""))
        ctx["offen_anzahl"] = bh.kennzahlen(con)["offen"]
        ctx["ohne_beleg_anzahl"] = len(bank.fehlende_belege(con))
        ctx.setdefault("ki_einst", ki.laden(daten_ordner))
        ctx["nav"] = nav.menue_bauen(pfade() if st.CHAT_AKTIV else pfade() - {"/steuerrecht/chat"})
        ctx["zr_monat"] = zr = zeitraum(request)
        ctx["zr_monate"] = nav.monat_auswahl(con, zr)
        ctx["zr_name"] = nav.monat_name
        ctx["such_q"] = ctx.get("such_q", "")
        return tpl.TemplateResponse(request, name, ctx)

    @app.get("/zeitraum")
    def zeitraum_setzen(request: Request, monat: str = "", zurueck: str = "/"):
        # Nur Pfade innerhalb des Programms als Rücksprung zulassen.
        if not zurueck.startswith("/") or zurueck.startswith("//"):
            zurueck = "/"
        antwort = RedirectResponse(zurueck, status_code=303)
        if nav.gueltig(monat):
            antwort.set_cookie(nav.COOKIE, monat, max_age=60 * 60 * 24 * 365, samesite="lax")
        return antwort

    @app.get("/suche", response_class=HTMLResponse)
    def suche(request: Request, q: str = ""):
        q = q.strip()
        belege, konten, buchungen = [], [], []
        if q:
            like = f"%{q}%"
            try:
                cent = bh.parse_betrag(q)
            except bh.Fehler:
                cent = None
            belege = [dict(r) for r in con.execute(
                "SELECT b.id, b.belegnr, b.datum, b.art, b.partner, b.beschreibung, b.brutto_cent, b.datei,"
                "       v.status FROM belege b LEFT JOIN vorschlaege v ON v.beleg_id = b.id"
                " WHERE b.partner LIKE ? OR b.belegnr LIKE ? OR b.beschreibung LIKE ? OR b.brutto_cent = ?"
                " ORDER BY b.datum DESC LIMIT 50", (like, like, like, cent if cent else -1))]
            ql = q.lower()
            konten = [(nr, k) for nr, k in KONTEN.items() if nr.startswith(q) or ql in k.name.lower()][:20]
            buchungen = [dict(r) for r in con.execute(
                "SELECT datum, belegnr, konto, soll_cent, haben_cent, text FROM buchungen"
                " WHERE text LIKE ? OR belegnr LIKE ? OR soll_cent = ? OR haben_cent = ?"
                " ORDER BY datum DESC, id DESC LIMIT 50", (like, like, cent or -1, cent or -1))]
        return seite(request, "suche.html", aktiv="suche", such_q=q, belege=belege, konten=konten,
                     buchungen=buchungen)

    def weiter(url: str, **params) -> RedirectResponse:
        from urllib.parse import urlencode
        q = urlencode({k: v for k, v in params.items() if v})
        return RedirectResponse(f"{url}?{q}" if q else url, status_code=303)

    # ---------- Übersicht ----------
    @app.get("/", response_class=HTMLResponse)
    def uebersicht(request: Request, bwa_monat: str = ""):
        monat = bwa_monat if nav.gueltig(bwa_monat) else zeitraum(request)
        return seite(request, "uebersicht.html", k=bh.kennzahlen(con), aktiv="uebersicht", monat=monat,
                     schritte=monatsablauf.schritte(con, monat, festschreibung_da="/festschreibung" in pfade()),
                     faellig=monatsablauf.faellig(con, monat),
                     b=bwa.berechnen(con, monat), anteil=bwa.anteil, monat_name=bwa.monat_name,
                     fehlend=bank.fehlende_belege(con))

    @app.post("/belege/{beleg_id}/datei")
    async def beleg_datei_anhaengen(beleg_id: int, datei: UploadFile = File(...)):
        try:
            if not datei.filename:
                raise bh.Fehler("Bitte eine Datei auswählen.")
            bank.datei_anhaengen(con, beleg_id, await datei_ablegen(datei))
        except bh.Fehler as e:
            return weiter("/", fehler=str(e))
        return RedirectResponse("/?meldung=Beleg+angeh%C3%A4ngt.#fehlende-belege", status_code=303)

    @app.post("/belege/{beleg_id}/ohne-beleg")
    def beleg_verzicht(beleg_id: int, grund: str = Form("")):
        try:
            bank.ohne_beleg(con, beleg_id, grund)
        except bh.Fehler as e:
            return weiter("/", fehler=str(e))
        return RedirectResponse("/?meldung=Als+%E2%80%9Ekein+Beleg+n%C3%B6tig%E2%80%9C+vermerkt.#fehlende-belege",
                                status_code=303)

    # ---------- Belege hochladen / erfassen ----------
    erlaubte_endungen = BILD_ENDUNGEN | {".pdf"}

    def ist_pdf(name: str | None) -> bool:
        return bool(name and name.lower().endswith(".pdf"))

    async def datei_ablegen(datei: UploadFile) -> str:
        endung = Path(datei.filename or "").suffix.lower()
        if endung not in erlaubte_endungen:
            raise bh.Fehler(f"„{datei.filename}“: bitte ein PDF oder Foto (JPG, PNG …) hochladen.")
        inhalt = await datei.read()
        if len(inhalt) > MAX_DATEI:
            raise bh.Fehler(f"„{datei.filename}“ ist größer als 20 MB.")
        beleg_ordner.mkdir(parents=True, exist_ok=True)
        sicher = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(datei.filename).name)[-80:]
        ziel = beleg_ordner / f"{date.today():%Y%m%d}_{uuid.uuid4().hex[:8]}_{sicher}"
        ziel.write_bytes(inhalt)
        return ziel.name

    def vorhandene_datei(name: str) -> str | None:
        if not name:
            return None
        pfad = beleg_ordner / Path(name).name
        return pfad.name if pfad.is_file() else None

    def firma(einst: ki.Einstellungen) -> str:
        return einst.firma or os.environ.get("HKA_TAX_FIRMA", "")

    def auslesen(name: str, bekannte: list[str] | None = None):
        """Liest einen Beleg: mit KI, falls eingeschaltet, sonst (oder bei Fehlern) regelbasiert.
        Gibt (Erkannt, Hinweise, KiVorschlag oder None) zurück."""
        bekannte = bh.bekannte_partner(con) if bekannte is None else bekannte
        einst = ki.laden(daten_ordner)
        ki_hinweis = ""
        if einst.fuer_belege or ki.gespeichertes_ergebnis(beleg_ordner / name):
            try:
                roh = ki.beleg_lesen(einst, daten_ordner, beleg_ordner / name, bekannte)
                e, vorschlag = ki.zu_erkannt(roh)
                text = text_aus_datei(beleg_ordner / name)[0] if ist_pdf(name) else ""
                return e, list(e.hinweise) + pflicht_hinweise(e, text, vorschlag.art if vorschlag else "eingang"), vorschlag
            except ki.KiFehler as err:
                ki_hinweis = f"KI-Auslesen nicht möglich ({err}). Regelbasiert ausgelesen."
        text, hinweis = text_aus_datei(beleg_ordner / name)
        e = rechnung_auslesen(text, bekannte, firma(einst))
        hinweise = ([ki_hinweis] if ki_hinweis else []) + ([hinweis] if hinweis else []) + e.hinweise
        if text and e.leer:
            hinweise.insert(0, "Aus dieser Datei konnten keine Rechnungsdaten erkannt werden.")
        return e, hinweise + pflicht_hinweise(e, text, "eingang"), None

    def eigene_ustidnr_entfernen(e) -> None:
        """Steht nur die eigene USt-IdNr. auf dem Beleg, ist es nicht die des Partners."""
        eigene = ust.laden(con).eigene_ustidnr
        if eigene and e.ust_id.upper() == eigene:
            e.ust_id = ""

    def pflicht_hinweise(e, text: str, art: str) -> list[str]:
        """Pflichtangaben nach § 14 UStG prüfen (nur Eingangsrechnungen: davon hängt die Vorsteuer ab)."""
        if art != "eingang":
            return []
        eigene_ustidnr_entfernen(e)
        rc = bool(e.ust_id) and not e.ust_id.upper().startswith("DE") and e.steuersatz in (0, None)
        return pflichtangaben.pruefen(text, e.brutto_cent, firma(ki.laden(daten_ordner)), reverse_charge=rc)

    def ki_vorschlag_fuer(datei: str | None):
        """Gespeicherter KI-Kontovorschlag zu einer Belegdatei (kostet nichts, kein neuer Aufruf)."""
        roh = ki.gespeichertes_ergebnis(beleg_ordner / datei) if datei else None
        return ki.zu_erkannt(roh)[1] if roh else None

    def werte_aus(e, vorschlag=None) -> dict:
        return dict(
            art=vorschlag.art if vorschlag else "eingang", datum=e.datum or date.today().isoformat(), belegnr=e.belegnr, partner=e.partner,
            beschreibung=e.beschreibung, betrag=bh.euro(e.brutto_cent).replace(" €", "") if e.brutto_cent else "",
            zahlungsart=e.zahlungsart or "offen",
            steuersatz="" if e.steuersatz is None else str(e.steuersatz), ust_idnr=e.ust_id,
        )

    def ust_felder(b: bh.BelegEingabe, betrag: str, belegtyp: str, bezug: str, ust_idnr: str, waehrung: str,
                   betrag_fw: str, kurs: str) -> bh.BelegEingabe:
        """Formularfelder zu Belegtyp, USt-IdNr. und Fremdwährung übernehmen; Euro-Betrag ggf. umrechnen."""
        b.belegtyp = belegtyp if belegtyp in bh.BELEGTYPEN else "rechnung"
        b.bezug_beleg_id = int(bezug) if bezug.strip().isdigit() else None
        b.ust_idnr = ust_idnr
        b.waehrung = (waehrung or "EUR").strip().upper()[:3]
        if b.waehrung != "EUR":
            b.betrag_fw_cent = bh.parse_betrag(betrag_fw)
            b.kurs = kurs.strip()
            b.brutto_cent = bh.fremdwaehrung_umrechnen(b.betrag_fw_cent, b.kurs)
        else:
            b.brutto_cent = bh.parse_betrag(betrag)
        return b

    def beleg_formular_ctx() -> dict:
        """Auswahllisten fürs Belegformular: Belegtypen und mögliche Bezugsbelege."""
        bezug = [dict(r) for r in con.execute(
            "SELECT id, belegnr, datum, partner, art, belegtyp, brutto_cent FROM belege"
            " WHERE ohne_beleg_grund IS NULL AND NOT EXISTS (SELECT 1 FROM bankumsaetze u WHERE u.beleg_id = belege.id)"
            " ORDER BY datum DESC, id DESC LIMIT 200")]
        return dict(BELEGTYPEN=bh.BELEGTYPEN, bezugsbelege=bezug, WAEHRUNGEN=WAEHRUNGEN)

    @app.get("/belege/neu", response_class=HTMLResponse)
    def beleg_form(request: Request):
        return seite(request, "beleg_neu.html", heute=date.today().isoformat(), werte={}, aktiv="beleg",
                     von_hand=request.query_params.get("von_hand") == "1", **beleg_formular_ctx())

    @app.post("/belege/auslesen")
    async def belege_auslesen(dateien: list[UploadFile] = File(...)):
        """Ein oder mehrere Belege hochladen. Vollständig erkannte gehen direkt zur Prüfung,
        bei den übrigen werden die fehlenden Angaben nachgefragt."""
        dateien = [d for d in dateien if d.filename]
        if not dateien:
            return weiter("/belege/neu", fehler="Bitte eine Datei auswählen.")
        fertig, nachtragen, fehler, namen = 0, [], [], []
        for d in dateien:
            try:
                namen.append(await datei_ablegen(d))
            except bh.Fehler as e:
                fehler.append(str(e))
        # Auslesen parallel (bei KI spart das Wartezeit), außerhalb des Server-Threads.
        bekannte = bh.bekannte_partner(con)
        with ThreadPoolExecutor(max_workers=4) as pool:
            ergebnisse = await run_in_threadpool(lambda: list(pool.map(lambda n: auslesen(n, bekannte), namen)))
        for name, (e, hinweise, vorschlag) in zip(namen, ergebnisse):
            if not (e.datum and e.partner and e.brutto_cent and e.brutto_cent > 0):
                nachtragen.append(name)
                continue
            try:
                bh.beleg_anlegen(con, bh.BelegEingabe(
                    e.belegnr, e.datum, vorschlag.art if vorschlag else "eingang", e.partner, e.beschreibung,
                    e.brutto_cent, e.zahlungsart or "offen", name, e.steuersatz,
                    [("Mit KI (Claude) gelesen." if vorschlag else "Automatisch vom Beleg gelesen.")
                     + " Bitte kurz mit dem Beleg vergleichen."]
                    + [h for h in hinweise if "Briefkopf" not in h], vorschlag, ust_idnr=e.ust_id))
                fertig += 1
            except bh.Fehler:
                nachtragen.append(name)
        meldung = f"{fertig} Beleg(e) ausgelesen und zur Prüfung bereit." if fertig else ""
        if nachtragen:
            return weiter("/belege/nachtragen", dateien=",".join(nachtragen), meldung=meldung,
                          fehler=" ".join(fehler))
        if fertig:
            return weiter("/pruefen", meldung=meldung, fehler=" ".join(fehler))
        return weiter("/belege/neu", fehler=" ".join(fehler))

    @app.get("/belege/nachtragen", response_class=HTMLResponse)
    def beleg_nachtragen(request: Request, dateien: str = ""):
        offen = [n for n in (vorhandene_datei(x) for x in dateien.split(",")) if n]
        if not offen:
            return weiter("/pruefen")
        name, rest = offen[0], offen[1:]
        e, hinweise, vorschlag = auslesen(name)
        werte = werte_aus(e, vorschlag)
        hinweise.insert(0, ("Mit KI (Claude) gelesen, aber nicht alles war erkennbar. " if vorschlag else
                            "Nicht alles konnte gelesen werden. ") + "Bitte die leeren Felder ergänzen."
                        + (f" Danach folgen noch {len(rest)} weitere(r) Beleg(e)." if rest else ""))
        return seite(request, "beleg_neu.html", heute=werte["datum"], werte=werte, aktiv="beleg",
                     datei_name=name, ist_pdf=ist_pdf(name), erkannt=e, auslese_hinweise=hinweise,
                     weitere=",".join(rest), **beleg_formular_ctx())

    @app.post("/belege/neu")
    async def beleg_speichern(
        request: Request,
        belegnr: str = Form(""),
        datum: str = Form(...),
        art: str = Form(...),
        partner: str = Form(...),
        beschreibung: str = Form(""),
        betrag: str = Form(""),
        zahlungsart: str = Form("offen"),
        steuersatz: str = Form(""),
        belegtyp: str = Form("rechnung"), bezug_beleg_id: str = Form(""), ust_idnr: str = Form(""),
        waehrung: str = Form("EUR"), betrag_fw: str = Form(""), kurs: str = Form(""),
        datei_gespeichert: str = Form(""),
        weitere: str = Form(""),
        datei: UploadFile | None = File(None),
    ):
        werte = dict(belegnr=belegnr, datum=datum, art=art, partner=partner, beschreibung=beschreibung,
                     betrag=betrag, zahlungsart=zahlungsart, steuersatz=steuersatz, belegtyp=belegtyp,
                     bezug_beleg_id=bezug_beleg_id, ust_idnr=ust_idnr, waehrung=waehrung, betrag_fw=betrag_fw,
                     kurs=kurs)
        schon_da = vorhandene_datei(datei_gespeichert)
        try:
            gespeichert = schon_da
            if datei is not None and datei.filename:
                gespeichert = await datei_ablegen(datei)
            satz = int(steuersatz) if steuersatz.strip().isdigit() else None
            bh.beleg_anlegen(con, ust_felder(bh.BelegEingabe(
                belegnr, datum, art, partner, beschreibung, 0, zahlungsart, gespeichert, satz,
                ki=ki_vorschlag_fuer(gespeichert)), betrag, belegtyp, bezug_beleg_id, ust_idnr, waehrung,
                betrag_fw, kurs))
        except bh.Fehler as e:
            return seite(request, "beleg_neu.html", heute=datum, werte=werte, fehler=str(e), aktiv="beleg",
                         datei_name=schon_da, ist_pdf=ist_pdf(schon_da), von_hand=not schon_da, weitere=weitere,
                         **beleg_formular_ctx())
        meldung = "Beleg gespeichert. Der Buchungsvorschlag wartet auf deine Freigabe."
        if weitere:
            return weiter("/belege/nachtragen", dateien=weitere, meldung=meldung)
        return weiter("/pruefen" if schon_da else "/belege/neu", meldung=meldung)

    # ---------- Beleg korrigieren (vor der Freigabe) ----------
    @app.get("/belege/{beleg_id}/bearbeiten", response_class=HTMLResponse)
    def beleg_bearbeiten(request: Request, beleg_id: int):
        try:
            b = bh.beleg_laden(con, beleg_id)
        except bh.Fehler as e:
            return weiter("/pruefen", fehler=str(e))
        satz = bh.satz_aus_bu(b["bu"])
        werte = dict(belegnr="" if b["belegnr"] == "-" else b["belegnr"], datum=b["datum"], art=b["art"],
                     partner=b["partner"], beschreibung=b["beschreibung"],
                     betrag=bh.euro(b["brutto_cent"]).replace(" €", ""), zahlungsart=b["zahlungsart"],
                     steuersatz="" if satz is None else str(satz), belegtyp=b["belegtyp"],
                     bezug_beleg_id=str(b["bezug_beleg_id"] or ""), ust_idnr=b["ust_idnr"], waehrung=b["waehrung"],
                     betrag_fw=bh.euro(b["betrag_fw_cent"]).replace(" €", "") if b["betrag_fw_cent"] else "",
                     kurs=b["kurs"] or "")
        if satz is None and b["bu"] in ("94", "91", "19", "18"):
            werte["steuersatz"] = "0"
        return seite(request, "beleg_neu.html", heute=b["datum"], werte=werte, aktiv="pruefen",
                     datei_name=b["datei"], ist_pdf=ist_pdf(b["datei"]), beleg_id=beleg_id, **beleg_formular_ctx())

    @app.post("/belege/{beleg_id}/bearbeiten")
    async def beleg_bearbeiten_speichern(
        request: Request, beleg_id: int,
        belegnr: str = Form(""), datum: str = Form(...), art: str = Form(...), partner: str = Form(...),
        beschreibung: str = Form(""), betrag: str = Form(""), zahlungsart: str = Form("offen"),
        steuersatz: str = Form(""),
        belegtyp: str = Form("rechnung"), bezug_beleg_id: str = Form(""), ust_idnr: str = Form(""),
        waehrung: str = Form("EUR"), betrag_fw: str = Form(""), kurs: str = Form(""),
    ):
        werte = dict(belegnr=belegnr, datum=datum, art=art, partner=partner, beschreibung=beschreibung,
                     betrag=betrag, zahlungsart=zahlungsart, steuersatz=steuersatz, belegtyp=belegtyp,
                     bezug_beleg_id=bezug_beleg_id, ust_idnr=ust_idnr, waehrung=waehrung, betrag_fw=betrag_fw,
                     kurs=kurs)
        try:
            alt = bh.beleg_laden(con, beleg_id)
            satz = int(steuersatz) if steuersatz.strip().isdigit() else None
            bh.beleg_aendern(con, beleg_id, ust_felder(bh.BelegEingabe(
                belegnr, datum, art, partner, beschreibung, 0, zahlungsart,
                alt["datei"], satz, ki=ki_vorschlag_fuer(alt["datei"])), betrag, belegtyp, bezug_beleg_id,
                ust_idnr, waehrung, betrag_fw, kurs))
        except bh.Fehler as e:
            datei = con.execute("SELECT datei FROM belege WHERE id=?", (beleg_id,)).fetchone()
            datei = datei[0] if datei else None
            return seite(request, "beleg_neu.html", heute=datum, werte=werte, fehler=str(e), aktiv="pruefen",
                         datei_name=datei, ist_pdf=ist_pdf(datei), beleg_id=beleg_id, **beleg_formular_ctx())
        return weiter("/pruefen", meldung="Beleg korrigiert, der Vorschlag wurde neu berechnet.")

    @app.get("/belege/datei/{name}")
    def beleg_datei(name: str):
        pfad = (beleg_ordner / Path(name).name).resolve()
        if not pfad.is_file() or pfad.parent != beleg_ordner.resolve():
            return HTMLResponse("Datei nicht gefunden", status_code=404)
        return FileResponse(pfad)

    # ---------- Review ----------
    @app.get("/pruefen", response_class=HTMLResponse)
    def pruefen(request: Request):
        return seite(request, "pruefen.html", vorschlaege=bh.offene_vorschlaege(con), aktiv="pruefen")

    @app.post("/pruefen")
    async def pruefen_absenden(request: Request):
        form = await request.form()
        ids = [int(i) for i in form.getlist("auswahl")]
        if form.get("einzeln"):
            ids = [int(form["einzeln"])]
        abgelehnt = form.get("ablehnen")

        # Änderungen an allen offenen Zeilen übernehmen (auch wenn nicht ausgewählt).
        for key in form.keys():
            if key.startswith("soll_"):
                vid = int(key[5:])
                try:
                    bh.vorschlag_aendern(con, vid, form[f"soll_{vid}"], form[f"haben_{vid}"],
                                         form.get(f"bu_{vid}", ""), form.get(f"text_{vid}", ""))
                except bh.Fehler:
                    pass
        con.commit()

        if abgelehnt:
            try:
                bh.ablehnen(con, int(abgelehnt))
                con.commit()
                return weiter("/pruefen", meldung="Vorschlag abgelehnt.")
            except bh.Fehler as e:
                return weiter("/pruefen", fehler=str(e))

        if not ids:
            return weiter("/pruefen", meldung="Änderungen gespeichert.")

        ok, fehler = [], []
        for vid in ids:
            try:
                ok.append(bh.freigeben(con, vid))
                con.commit()
            except bh.Fehler as e:
                con.rollback()
                fehler.append(str(e))
        meldung = f"{len(ok)} Buchung(en) freigegeben und ins Journal geschrieben." if ok else ""
        return weiter("/pruefen", meldung=meldung, fehler=" ".join(fehler))

    # ---------- Bank ----------
    @app.get("/bank", response_class=HTMLResponse)
    def bank_seite(request: Request):
        return seite(request, "bank.html", aktiv="bank", vormonat=bank.vormonat(), heute_monat=f"{date.today():%Y-%m}",
                     posten=bank.offene_posten(con), umsaetze=bank.letzte_umsaetze(con))

    @app.post("/bank/import")
    async def bank_import(datei: UploadFile = File(...), zeitraum: str = Form("vormonat")):
        daten = await datei.read()
        if not daten:
            return weiter("/bank", fehler="Bitte eine Kontoauszug-Datei auswählen.")
        monat = bank.vormonat() if zeitraum == "vormonat" else (zeitraum if re.fullmatch(r"\d{4}-\d{2}", zeitraum) else None)
        try:
            umsaetze = bank.lies_datei(datei.filename or "", daten)
            einst = ki.laden(daten_ordner)
            helfer = (lambda us, ps: ki.bank_zuordnen(einst, daten_ordner, us, ps)) if einst.fuer_bank else None
            erg = await run_in_threadpool(bank.importieren, con, umsaetze, monat, helfer)
        except bh.Fehler as e:
            con.rollback()
            return weiter("/bank", fehler=str(e))
        teile = [f"{erg.neu} Umsätze eingelesen"]
        if erg.zugeordnet:
            arten = [f"{n} {t}" for n, t in ((erg.skonto, "mit Skonto"), (erg.teilzahlungen, "Teilzahlung(en)"),
                                             (erg.sammelzahlungen, "Sammelzahlung(en)")) if n]
            teile.append(f"{erg.zugeordnet} offenen Rechnungen zugeordnet" + (f" (davon {', '.join(arten)})" if arten else ""))
        if erg.bereits_erfasst:
            teile.append(f"{erg.bereits_erfasst} waren schon als Beleg erfasst")
        if erg.doppelt:
            teile.append(f"{erg.doppelt} schon früher importiert")
        if erg.ausserhalb:
            teile.append(f"{erg.ausserhalb} außerhalb des Zeitraums übersprungen")
        if erg.ki_zugeordnet or erg.ki_konten:
            teile.append(f"die KI hat {erg.ki_zugeordnet} weitere Zahlung(en) zugeordnet und "
                         f"{erg.ki_konten} Konto-Vorschläge gemacht")
        if erg.ki_fehler:
            teile.append(f"KI-Hilfe nicht verfügbar: {erg.ki_fehler}")
        ziel = "/pruefen" if erg.neu - erg.bereits_erfasst > 0 else "/bank"
        return weiter(ziel, meldung=", ".join(teile) + ".")

    @app.get("/bank/beispiel.csv")
    def bank_beispiel():
        return StreamingResponse(iter([BEISPIEL_KONTOAUSZUG().encode("cp1252")]), media_type="text/csv",
                                 headers={"Content-Disposition": "attachment; filename=beispiel-kontoauszug.csv"})

    # ---------- Journal ----------
    def journal_filter(konto: str, von: str, bis: str, zeitraum: str) -> tuple[str, str, str]:
        heute = date.today()
        if zeitraum == "monat":
            naechster = date(heute.year + heute.month // 12, heute.month % 12 + 1, 1)
            von, bis = f"{heute:%Y-%m}-01", (naechster - timedelta(days=1)).isoformat()
        elif zeitraum == "vormonat":
            vm = bank.vormonat(heute)
            von, bis = f"{vm}-01", (date(heute.year, heute.month, 1) - timedelta(days=1)).isoformat()
        elif zeitraum == "jahr":
            von, bis = f"{heute.year}-01-01", f"{heute.year}-12-31"
        iso = re.compile(r"\d{4}-\d{2}-\d{2}")
        von = von if iso.fullmatch(von) else ""
        bis = bis if iso.fullmatch(bis) else ""
        konto = konto if konto.isdigit() else ""
        return konto, von, bis

    @app.get("/journal", response_class=HTMLResponse)
    def journal(request: Request, konto: str = "", von: str = "", bis: str = "", zeitraum: str = ""):
        konto, von, bis = journal_filter(konto, von, bis, zeitraum)
        buchungen = bh.journal(con, konto, von, bis)
        summe = None
        if konto:
            zeilen = [z for g in buchungen for z in g["zeilen"] if z["konto"] == konto]
            soll, haben = sum(z["soll_cent"] for z in zeilen), sum(z["haben_cent"] for z in zeilen)
            summe = dict(soll=soll, haben=haben, saldo=soll - haben)
        from urllib.parse import urlencode
        q = urlencode({k: v for k, v in dict(konto=konto, von=von, bis=bis).items() if v})
        return seite(request, "journal.html", buchungen=buchungen, aktiv="journal", konto=konto, von=von, bis=bis,
                     summe=summe, konten=bh.gebuchte_konten(con), csv_q=q, gefiltert=bool(q),
                     fest_bis=fs.festgeschrieben_bis(con), fest_bis_name=fs.monat_name(fs.festgeschrieben_bis(con)))

    @app.post("/journal/{nr}/stornieren")
    def journal_stornieren(request: Request, nr: int):
        try:
            neu = bh.stornieren(con, nr)
            con.commit()
        except bh.Fehler as e:
            con.rollback()
            return weiter("/journal", fehler=str(e))
        spaeter = con.execute("SELECT MIN(datum) <> MAX(datum) FROM buchungen WHERE buchungsnr IN (?,?)",
                              (nr, neu)).fetchone()[0]
        hinweis = (" Weil der Monat festgeschrieben ist, steht das Storno mit heutigem Datum im laufenden Monat."
                   if spaeter else "")
        return weiter("/journal", meldung=f"Buchung {nr} storniert (Gegenbuchung Nr. {neu}).{hinweis} "
                      "Der Beleg liegt wieder unter „Prüfen & freigeben“: korrigieren und neu freigeben oder ablehnen.")

    # ---------- Festschreibung ----------
    @app.get("/festschreibung", response_class=HTMLResponse)
    def festschreibung(request: Request, monat: str = ""):
        monate = fs.moegliche_monate(con)
        if monat not in monate:
            monat = monate[0] if monate else ""
        return seite(request, "festschreibung.html", aktiv="festschreibung", monate=monate, monat=monat,
                     vorschau=fs.vorschau(con, monat) if monat else None, protokoll=fs.protokoll(con),
                     bis=fs.festgeschrieben_bis(con), monat_name=fs.monat_name)

    @app.post("/festschreibung")
    def festschreibung_ausfuehren(monat: str = Form(""), bestaetigt: str = Form("")):
        if not bestaetigt:
            return weiter("/festschreibung", monat=monat,
                          fehler="Bitte bestätigen, dass die Festschreibung nicht rückgängig gemacht werden kann.")
        try:
            erg = fs.festschreiben(con, monat)
            con.commit()
        except bh.Fehler as e:
            con.rollback()
            return weiter("/festschreibung", monat=monat, fehler=str(e))
        return weiter("/festschreibung", meldung=f"Festgeschrieben bis einschließlich {fs.monat_name(erg['monat'])}. "
                      "Buchungen bis dahin können nicht mehr geändert oder gelöscht werden.")

    @app.get("/journal.csv")
    def journal_csv(konto: str = "", von: str = "", bis: str = "", zeitraum: str = ""):
        konto, von, bis = journal_filter(konto, von, bis, zeitraum)
        puffer = io.StringIO()
        w = csv.writer(puffer, delimiter=";")
        w.writerow(["Buchungsnr", "Datum", "Belegnr", "Konto", "Kontoname", "Soll", "Haben", "Text"])
        for g in reversed(bh.journal(con, konto, von, bis)):
            for z in g["zeilen"]:
                w.writerow([g["nr"], z["datum"], z["belegnr"], z["konto"], konto_name(z["konto"]),
                            f"{z['soll_cent']/100:.2f}".replace(".", ","),
                            f"{z['haben_cent']/100:.2f}".replace(".", ","), z["text"]])
        return StreamingResponse(
            iter(["﻿" + puffer.getvalue()]), media_type="text/csv",
            headers={"Content-Disposition": "attachment; filename=journal.csv"})

    # ---------- Umsatzsteuervoranmeldung ----------
    @app.get("/ustva", response_class=HTMLResponse)
    def ustva_seite(request: Request, art: str = "", jahr: str = "", monat: str = "", quartal: str = ""):
        einst = ust.laden(con)
        art = art or einst.zeitraum
        if not jahr and not monat and not quartal:  # ohne Auswahl: Monat bzw. Quartal aus der Kopfzeile
            zr_m = zeitraum(request)
            jahr, monat = zr_m[:4], str(int(zr_m[5:7]))
            quartal = str((int(monat) - 1) // 3 + 1)
        try:
            zr = ustva.zeitraum_aus(art, jahr, quartal if art == "quartal" else monat)
        except bh.Fehler as e:
            zr, fehler = ustva.zeitraum_aus(art, None, None), str(e)
        else:
            fehler = ""
        heute = date.today()
        return seite(request, "ustva.html", va=ustva.berechnen(con, zr, einst), zr=zr, aktiv="ustva", einst=einst,
                     jahre=list(range(heute.year - 3, heute.year + 1)), MONATE=ustva.MONATE,
                     QUARTALE=ustva.QUARTALE, **({"fehler": fehler} if fehler else {}))

    # ---------- Jahresabschluss ----------
    def abschluss_seite(request: Request, ansicht: str, monat: str, rl: str):
        monate = ja.stichtage(con)
        if monat not in monate:
            monat = monate[0]
        if rl not in ja.RECHNUNGSLEGUNGEN:
            rl = "handelsrecht"
        a = ja.berechnen(con, monat, rl)
        from urllib.parse import urlencode
        return seite(request, "jahresabschluss.html", a=a, ansicht=ansicht, aktiv=ansicht, monat=monat,
                     monate=monate, monat_name=ja.monat_name, RECHNUNGSLEGUNGEN=ja.RECHNUNGSLEGUNGEN,
                     q=urlencode(dict(monat=monat, rl=rl)),
                     ueberleitung=ja.ueberleitung(con, monat) if rl == "steuerrecht" else None)

    @app.get("/jahresabschluss/bilanz", response_class=HTMLResponse)
    def bilanz_seite(request: Request, monat: str = "", rl: str = "handelsrecht"):
        return abschluss_seite(request, "bilanz", monat, rl)

    @app.get("/jahresabschluss/guv", response_class=HTMLResponse)
    def guv_seite(request: Request, monat: str = "", rl: str = "handelsrecht"):
        return abschluss_seite(request, "guv", monat, rl)

    @app.get("/jahresabschluss")
    def jahresabschluss_start():
        return RedirectResponse("/jahresabschluss/bilanz", status_code=303)
    @app.get("/ustva/einstellungen", response_class=HTMLResponse)
    def ust_einstellungen(request: Request, svz_jahr: str = ""):
        einst = ust.laden(con)
        jahr = int(svz_jahr) if svz_jahr.isdigit() else date.today().year
        return seite(request, "ust_einstellungen.html", aktiv="ustva", einst=einst, svz_jahr=jahr,
                     svz_vorschlag=ust.sondervorauszahlung_vorschlag(con, jahr),
                     jahre=list(range(date.today().year - 2, date.today().year + 2)))

    @app.post("/ustva/einstellungen")
    def ust_einstellungen_speichern(
        zeitraum: str = Form("monat"), dauerfrist: str = Form(""), versteuerung: str = Form("soll"),
        eigene_ustidnr: str = Form(""), zm_zeitraum: str = Form("monat"), svz_jahr: str = Form(""),
        svz_betrag: str = Form(""),
    ):
        einst = ust.laden(con)
        einst.zeitraum, einst.dauerfrist, einst.versteuerung = zeitraum, bool(dauerfrist), versteuerung
        einst.eigene_ustidnr, einst.zm_zeitraum = eigene_ustidnr, zm_zeitraum
        try:
            if svz_jahr.isdigit():
                einst.svz[int(svz_jahr)] = bh.parse_betrag(svz_betrag) if svz_betrag.strip() not in ("", "0") else 0
            ust.speichern(con, einst)
        except bh.Fehler as e:
            return weiter("/ustva/einstellungen", fehler=str(e), svz_jahr=svz_jahr)
        return weiter("/ustva/einstellungen", meldung="Einstellungen zur Umsatzsteuer gespeichert.", svz_jahr=svz_jahr)

    # ---------- Zusammenfassende Meldung ----------
    def zm_zeitraum(art: str, jahr: str, monat: str, quartal: str):
        art = art or ust.laden(con).zm_zeitraum
        try:
            return ustva.zeitraum_aus(art, jahr, quartal if art == "quartal" else monat), ""
        except bh.Fehler as e:
            return ustva.zeitraum_aus(art, None, None), str(e)

    @app.get("/zm", response_class=HTMLResponse)
    def zm_seite(request: Request, art: str = "", jahr: str = "", monat: str = "", quartal: str = ""):
        zr, fehler = zm_zeitraum(art, jahr, monat, quartal)
        heute = date.today()
        return seite(request, "zm.html", zm=ust.zusammenfassende_meldung(con, zr), zr=zr, aktiv="zm",
                     ART_NAME=ust.ART_NAME, jahre=list(range(heute.year - 3, heute.year + 1)),
                     MONATE=ustva.MONATE, QUARTALE=ustva.QUARTALE, **({"fehler": fehler} if fehler else {}))

    @app.get("/zm.csv")
    def zm_csv(art: str = "", jahr: str = "", monat: str = "", quartal: str = ""):
        zr, _ = zm_zeitraum(art, jahr, monat, quartal)
        name = f"zm_{zr.jahr}_{zr.art}_{zr.nr:02d}.csv"
        return StreamingResponse(iter([ust.zm_csv(ust.zusammenfassende_meldung(con, zr))]), media_type="text/csv",
                                 headers={"Content-Disposition": f"attachment; filename={name}"})

    # ---------- Einstellungen (KI) ----------
    @app.get("/einstellungen", response_class=HTMLResponse)
    def einstellungen(request: Request):
        return seite(request, "einstellungen.html", aktiv="einstellungen", e=ki.laden(daten_ordner),
                     MODELLE=ki.MODELLE)

    @app.post("/einstellungen")
    def einstellungen_speichern(
        api_key: str = Form(""), modell: str = Form(ki.STANDARD_MODELL), belege: str = Form(""),
        bank_ki: str = Form(""), firma_name: str = Form(""), aktion: str = Form("speichern"),
    ):
        e = ki.laden(daten_ordner)
        if aktion == "loeschen":
            e.api_key = ""
            ki.speichern(daten_ordner, e)
            return weiter("/einstellungen", meldung="API-Schlüssel gelöscht. Belege werden wieder nur lokal gelesen.")
        neu = api_key.strip()
        if neu and not re.fullmatch(r"[A-Za-z0-9_\-]{20,300}", neu):
            return weiter("/einstellungen", fehler="Das sieht nicht wie ein API-Schlüssel aus (beginnt mit „sk-ant-“).")
        if neu:
            e.api_key = neu
        e.modell = modell if modell in ki.MODELLE else ki.STANDARD_MODELL
        e.belege, e.bank, e.firma = bool(belege), bool(bank_ki), firma_name.strip()[:120]
        ki.speichern(daten_ordner, e)
        if aktion == "testen":
            try:
                return weiter("/einstellungen", meldung=ki.verbindung_testen(e))
            except ki.KiFehler as err:
                return weiter("/einstellungen", fehler=str(err))
        return weiter("/einstellungen", meldung="Einstellungen gespeichert.")

    # ---------- Schnittstelle (für spätere Anbindungen, z. B. Langdock) ----------
    @app.get("/schnittstelle", response_class=HTMLResponse)
    def schnittstelle_seite(request: Request):
        return seite(request, "schnittstelle.html", aktiv="schnittstelle", s=schnittstelle.laden(daten_ordner),
                     RECHTE=schnittstelle.RECHTE, protokoll=schnittstelle.protokoll(con),
                     adresse=f"{request.base_url}".rstrip("/") + schnittstelle.PRAEFIX)

    @app.post("/schnittstelle")
    async def schnittstelle_speichern(request: Request):
        form = await request.form()
        s = schnittstelle.laden(daten_ordner)
        aktion = form.get("aktion", "speichern")
        if aktion == "neuer_schluessel":
            s.schluessel = schnittstelle.neuer_schluessel()
            meldung = "Neuer Zugangsschlüssel erzeugt. Der alte gilt nicht mehr."
        else:
            s.aktiv = bool(form.get("aktiv"))
            for r in schnittstelle.RECHTE:
                setattr(s, r, bool(form.get(f"recht_{r}")))
            if s.aktiv and not s.schluessel:
                s.schluessel = schnittstelle.neuer_schluessel()
            meldung = "Schnittstelle eingeschaltet." if s.aktiv else "Schnittstelle ist ausgeschaltet."
        schnittstelle.speichern(daten_ordner, s)
        return weiter("/schnittstelle", meldung=meldung)

    app.mount(schnittstelle.PRAEFIX, schnittstelle.erstellen(con, daten_ordner, SimpleNamespace(
        datei_ablegen=datei_ablegen, auslesen=auslesen, vorhandene_datei=vorhandene_datei,
        ki_vorschlag_fuer=ki_vorschlag_fuer)))

    # ---------- Offene Posten ----------
    @app.get("/opos", response_class=HTMLResponse)
    def opos_seite(request: Request, liste: str = "debitoren"):
        liste = liste if liste in ("debitoren", "kreditoren") else "debitoren"
        listen = opos.listen(con)
        return seite(request, "opos.html", aktiv="opos", listen=listen, liste=liste,
                     l=listen["ausgang" if liste == "debitoren" else "eingang"],
                     ziel=opos.ZAHLUNGSZIEL_TAGE, stichtag=date.today().isoformat())

    # ---------- Steuerrecht ----------
    def steuer_jahr(jahr: str) -> str:
        return jahr if re.fullmatch(r"\d{4}", jahr or "") else str(date.today().year)

    def steuer_ctx(jahr: str) -> dict:
        return dict(jahr=jahr, jahre=st.jahre(con), st=st, ST_KONTEN=st.konten())

    @app.get("/steuerrecht", response_class=HTMLResponse)
    def steuer_journal(request: Request, jahr: str = ""):
        jahr = steuer_jahr(jahr)
        alle = st.eintraege(con, jahr)
        return seite(request, "steuer_journal.html", aktiv="steuer_journal", u=st.ueberleitung(con, jahr),
                     entwuerfe=[s for s in alle if s["status"] == "entwurf"],
                     gebucht=[s for s in alle if s["status"] == "gebucht"],
                     offene_vorschlaege=[v for v in st.vorschlaege(con, jahr) if v["offen"]], **steuer_ctx(jahr))

    @app.get("/steuerrecht/erfassen", response_class=HTMLResponse)
    def steuer_erfassen(request: Request, jahr: str = "", id: int = 0):
        jahr = steuer_jahr(jahr)
        werte = dict(datum=f"{jahr}-12-31" if jahr != str(date.today().year) else date.today().isoformat(),
                     art="ausserbilanziell", richtung="hinzurechnung", kategorie="", soll="", haben="",
                     betrag="", text="", begruendung="")
        if id:
            try:
                s = st.laden(con, id)
                if s["status"] != "entwurf":
                    raise bh.Fehler("Gebuchte Einträge können nicht geändert werden. Bitte stornieren.")
            except bh.Fehler as e:
                return weiter("/steuerrecht", jahr=jahr, fehler=str(e))
            jahr = s["jahr"]
            werte = {**s, "betrag": bh.euro(s["betrag_cent"]).replace(" €", "")}
        return seite(request, "steuer_erfassen.html", aktiv="steuer_erfassen", werte=werte, bearbeiten_id=id,
                     vorschlaege=st.vorschlaege(con, jahr), **steuer_ctx(jahr))

    @app.post("/steuerrecht/erfassen")
    def steuer_speichern(
        request: Request, datum: str = Form(...), art: str = Form(...), betrag: str = Form(""),
        text: str = Form(""), soll: str = Form(""), haben: str = Form(""), richtung: str = Form(""),
        kategorie_b: str = Form(""), kategorie_a: str = Form(""), begruendung: str = Form(""),
        bearbeiten_id: int = Form(0), aktion: str = Form("buchen"),
    ):
        werte = dict(datum=datum, art=art, betrag=betrag, text=text, soll=soll, haben=haben, richtung=richtung,
                     kategorie=kategorie_b if art == "bilanz" else kategorie_a, begruendung=begruendung)
        try:
            e = st.Eingabe(datum=datum, art=art, betrag_cent=bh.parse_betrag(betrag), text=text,
                           soll=soll.strip(), haben=haben.strip(), richtung=richtung,
                           kategorie=werte["kategorie"], begruendung=begruendung)
            if bearbeiten_id:
                alt = st.laden(con, bearbeiten_id)
                e.herkunft, e.quelle = alt["herkunft"], alt["quelle"]
                st.aendern(con, bearbeiten_id, e)
                sid = bearbeiten_id
            else:
                sid = st.anlegen(con, e)
            if aktion == "buchen":
                nr = st.buchen(con, sid)
                meldung = f"Steuerbuchung S-{nr} gebucht."
            else:
                meldung = "Als Entwurf gespeichert."
        except bh.Fehler as err:
            jahr = steuer_jahr(datum[:4])
            return seite(request, "steuer_erfassen.html", aktiv="steuer_erfassen", werte=werte, fehler=str(err),
                         bearbeiten_id=bearbeiten_id, vorschlaege=st.vorschlaege(con, jahr), **steuer_ctx(jahr))
        return weiter("/steuerrecht", jahr=datum[:4], meldung=meldung)

    @app.post("/steuerrecht/uebernehmen")
    def steuer_uebernehmen(jahr: str = Form(...), regel: str = Form(...), zurueck: str = Form("")):
        jahr = steuer_jahr(jahr)
        ziel = "/steuerrecht/erfassen" if zurueck == "erfassen" else "/steuerrecht"
        try:
            st.uebernehmen(con, jahr, regel)
        except bh.Fehler as e:
            return weiter(ziel, jahr=jahr, fehler=str(e))
        return weiter("/steuerrecht", jahr=jahr, meldung="Aus der Buchhaltung übernommen (als Entwurf). Bitte prüfen und buchen.")

    @app.post("/steuerrecht/{sid}/aktion")
    def steuer_aktion(sid: int, aktion: str = Form(...)):
        try:
            jahr = st.laden(con, sid)["jahr"]
            if aktion == "buchen":
                meldung = f"Steuerbuchung S-{st.buchen(con, sid)} gebucht."
            elif aktion == "loeschen":
                st.loeschen(con, sid)
                meldung = "Entwurf gelöscht."
            elif aktion == "stornieren":
                st.stornieren(con, sid)
                meldung = "Storniert: die Gegenbuchung steht im Journal."
            else:
                raise bh.Fehler("Unbekannte Aktion.")
        except bh.Fehler as e:
            con.rollback()
            return weiter("/steuerrecht", fehler=str(e))
        return weiter("/steuerrecht", jahr=jahr, meldung=meldung)

    @app.post("/steuerrecht/alle-buchen")
    def steuer_alle_buchen(jahr: str = Form(...)):
        jahr = steuer_jahr(jahr)
        try:
            n = st.alle_buchen(con, jahr)
        except bh.Fehler as e:
            con.rollback()
            return weiter("/steuerrecht", jahr=jahr, fehler=str(e))
        return weiter("/steuerrecht", jahr=jahr, meldung=f"{n} Entwurf/Entwürfe gebucht.")

    @app.get("/steuerrecht.csv")
    def steuer_csv(jahr: str = ""):
        jahr = steuer_jahr(jahr)
        puffer = io.StringIO()
        w = csv.writer(puffer, delimiter=";")
        w.writerow(["Nr", "Datum", "Art", "Soll", "Haben", "Hinzurechnung/Kürzung", "Kategorie", "Betrag",
                    "Wirkung auf Einkommen", "Text", "Begründung", "Herkunft", "Storno"])
        for s in reversed(st.eintraege(con, jahr, "gebucht")):
            w.writerow([f"S-{s['nr']}", s["datum"], "Steuerbilanz" if s["art"] == "bilanz" else "außerbilanziell",
                        s["soll"], s["haben"], s["richtung"], s["kategorie_name"],
                        f"{s['betrag_cent']/100:.2f}".replace(".", ","), f"{s['wirkung']/100:.2f}".replace(".", ","),
                        s["text"], s["begruendung"], s["herkunft"],
                        "storniert" if s["storniert_durch"] else ("Storno" if s["storno_von"] else "")])
        return StreamingResponse(
            iter(["\ufeff" + puffer.getvalue()]), media_type="text/csv",
            headers={"Content-Disposition": f"attachment; filename=steuer-journal-{jahr}.csv"})

    @app.get("/steuerrecht/chat", response_class=HTMLResponse)
    def steuer_chat(request: Request, jahr: str = ""):
        jahr = steuer_jahr(jahr)
        return seite(request, "steuer_chat.html", aktiv="steuer_chat", verlauf=st.chat_verlauf(con, jahr),
                     entwuerfe=st.eintraege(con, jahr, "entwurf"), **steuer_ctx(jahr))

    @app.post("/steuerrecht/chat")
    async def steuer_chat_senden(jahr: str = Form(...), nachricht: str = Form(""), aktion: str = Form("senden")):
        jahr = steuer_jahr(jahr)
        if aktion == "leeren":
            st.chat_leeren(con, jahr)
            return weiter("/steuerrecht/chat", jahr=jahr, meldung="Chat geleert. Die Einträge im Journal bleiben.")
        try:
            erg = await run_in_threadpool(st.chat_senden, con, jahr, nachricht, ki.laden(daten_ordner), daten_ordner)
        except (bh.Fehler, ki.KiFehler) as e:
            con.rollback()
            return weiter("/steuerrecht/chat", jahr=jahr, fehler=str(e))
        return RedirectResponse(f"/steuerrecht/chat?jahr={jahr}#ende", status_code=303)

    # ---------- Konten ----------
    @app.get("/konten", response_class=HTMLResponse)
    def konten(request: Request):
        return seite(request, "konten.html", aktiv="konten")

    # ---------- Lohn ----------
    lohn_routen.einbinden(app, con, seite, weiter, beleg_ordner)

    # ---------- Beispieldaten ----------
    @app.post("/beispieldaten")
    def beispieldaten():
        for b in BEISPIELE:
            bh.beleg_anlegen(con, bh.BelegEingabe(*b))
        return weiter("/pruefen", meldung=f"{len(BEISPIELE)} Beispielbelege angelegt.")

    app.state.con = con
    return app


_m = f"{date.today():%Y-%m}"
BEISPIELE = [
    ("RE-2024-118", f"{_m}-02", "eingang", "Telekom Deutschland GmbH", "Mobilfunk Rechnung", 5949, "bank"),
    ("4711", f"{_m}-03", "eingang", "Büro Schmidt KG", "Toner und Papier", 11900, "offen"),
    ("A-889", f"{_m}-05", "eingang", "Aral Tankstelle", "Diesel", 8450, "kasse"),
    ("2024-77", f"{_m}-06", "eingang", "Kanzlei Weber Steuerberater", "Lohnbuchhaltung Oktober", 35700, "offen"),
    ("INV-3391", f"{_m}-08", "eingang", "Adobe Systems Software Ireland", "Creative Cloud Abo", 7139, "bank"),
    ("H-5531", f"{_m}-10", "eingang", "Hotel Adler", "Übernachtung Messe", 12840, "bank"),
    ("AR-1001", f"{_m}-12", "ausgang", "Müller Maschinenbau GmbH", "Beratungsleistung November", 595000, "offen"),
    ("X-1", f"{_m}-14", "eingang", "Hausmeister Krause", "Sonstiges", 4000, "bank"),
    # Für Skonto, Sammel- und Teilzahlung im Beispiel-Kontoauszug
    ("PL-552", f"{_m}-04", "eingang", "Papier Lange GmbH", "Kopierpapier", 59500, "offen"),
    ("AR-1002", f"{_m}-05", "ausgang", "Becker Handel KG", "Schulung Teil 1", 119000, "offen"),
    ("AR-1003", f"{_m}-07", "ausgang", "Becker Handel KG", "Schulung Teil 2", 238000, "offen"),
    ("AR-1004", f"{_m}-09", "ausgang", "Schulz Logistik GmbH", "Projekt Lagerplanung", 476000, "offen"),
]


def BEISPIEL_KONTOAUSZUG() -> str:
    """Passt zu den Beispielbelegen: zeigt Ausziffern (auch Skonto, Sammel- und Teilzahlung),
    „schon erfasst“ und neue Buchungen."""
    m = date.today()
    d = lambda tag: f"{tag:02d}.{m.month:02d}.{m.year}"
    zeilen = [
        "Kontoauszug Geschäftskonto;DE00 1234 5678 9012 3456 78",
        "",
        "Buchungstag;Valutadatum;Beguenstigter/Zahlungspflichtiger;Verwendungszweck;Betrag;Waehrung",
        f"{d(2)};{d(2)};Telekom Deutschland GmbH;Rechnung RE-2024-118 Mobilfunk;-59,49;EUR",
        f"{d(9)};{d(9)};Büro Schmidt KG;Rechnung 4711;-119,00;EUR",
        f"{d(10)};{d(10)};Hotel Adler;Übernachtung;-128,40;EUR",
        f"{d(15)};{d(15)};Kanzlei Weber;Honorar 2024-77;-357,00;EUR",
        f"{d(20)};{d(20)};Müller Maschinenbau GmbH;AR-1001 Beratung;5.950,00;EUR",
        f"{d(28)};{d(28)};;Kontoführungsentgelt;-9,90;EUR",
        f"{d(28)};{d(28)};Stadtwerke Musterstadt;Abschlag Strom;-85,00;EUR",
        f"{d(16)};{d(16)};Papier Lange GmbH;Rg. PL-552 abzgl. 2 % Skonto;-583,10;EUR",
        f"{d(18)};{d(18)};Becker Handel KG;AR-1002 AR-1003;3.570,00;EUR",
        f"{d(22)};{d(22)};Schulz Logistik GmbH;Abschlag zu AR-1004;2.000,00;EUR",
    ]
    return "\r\n".join(zeilen) + "\r\n"
