"""Weboberfläche (FastAPI + Jinja-Templates, kein JavaScript-Build nötig)."""

import csv
import io
import os
import re
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import bank
from . import buchhaltung as bh
from . import bwa
from . import lohn_routen
from . import opos
from . import pflichtangaben
from . import umsatzsteuer as ust
from . import ustva
from .auslesen import BILD_ENDUNGEN, rechnung_auslesen, text_aus_datei
from .db import db_pfad, verbinden
from . import ki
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

    def seite(request: Request, name: str, **ctx):
        ctx.setdefault("meldung", request.query_params.get("meldung", ""))
        ctx.setdefault("fehler", request.query_params.get("fehler", ""))
        ctx["offen_anzahl"] = bh.kennzahlen(con)["offen"]
        ctx.setdefault("ki_einst", ki.laden(daten_ordner))
        return tpl.TemplateResponse(request, name, ctx)

    def weiter(url: str, **params) -> RedirectResponse:
        from urllib.parse import urlencode
        q = urlencode({k: v for k, v in params.items() if v})
        return RedirectResponse(f"{url}?{q}" if q else url, status_code=303)

    # ---------- Übersicht ----------
    @app.get("/", response_class=HTMLResponse)
    def uebersicht(request: Request, bwa_monat: str = ""):
        monate = bwa.monate_mit_buchungen(con)
        if bwa_monat not in monate:
            bwa_monat = ""
        return seite(request, "uebersicht.html", k=bh.kennzahlen(con), aktiv="uebersicht",
                     b=bwa.berechnen(con, bwa_monat or None), bwa_monate=monate,
                     anteil=bwa.anteil, monat_name=bwa.monat_name, fehlend=bank.fehlende_belege(con))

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
            teile.append(f"{erg.zugeordnet} offenen Rechnungen zugeordnet")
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
                     summe=summe, konten=bh.gebuchte_konten(con), csv_q=q, gefiltert=bool(q))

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

    # ---------- Offene Posten ----------
    @app.get("/opos", response_class=HTMLResponse)
    def opos_seite(request: Request, liste: str = "debitoren"):
        liste = liste if liste in ("debitoren", "kreditoren") else "debitoren"
        listen = opos.listen(con)
        return seite(request, "opos.html", aktiv="opos", listen=listen, liste=liste,
                     l=listen["ausgang" if liste == "debitoren" else "eingang"],
                     ziel=opos.ZAHLUNGSZIEL_TAGE, stichtag=date.today().isoformat())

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
]


def BEISPIEL_KONTOAUSZUG() -> str:
    """Passt zu den Beispielbelegen: zeigt Ausziffern, „schon erfasst“ und neue Buchungen."""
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
    ]
    return "\r\n".join(zeilen) + "\r\n"
