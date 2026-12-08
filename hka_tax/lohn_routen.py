"""Seiten der Menü-Gruppe „Lohn“: Mitarbeiter, Lohnabrechnung, Lohnsteuer & SV-Beiträge."""

import uuid
from datetime import date, timedelta
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse

from . import buchhaltung as bh
from . import lohn

LEER = dict(art="angestellt", steuerklasse=1, kinderfreibetraege=0, konfession="", bundesland="NW",
            kv_art="gesetzlich", zusatzbeitrag=2.9, rv_pflicht=1, av_pflicht=1, hat_kinder=0, kinder_unter_25=0,
            u1_satz=1.6, u2_satz=0.44, brutto_cent=0, pkv_beitrag_cent=0, kv_zuschuss_cent=0)


def _arbeitstag_zurueck(tag: date, anzahl: int) -> date:
    """Geht vom Tag aus `anzahl` Arbeitstage (Mo–Fr) zurück. Feiertage sind nicht berücksichtigt."""
    while tag.weekday() >= 5:
        tag -= timedelta(days=1)
    for _ in range(anzahl):
        tag -= timedelta(days=1)
        while tag.weekday() >= 5:
            tag -= timedelta(days=1)
    return tag


def fristen(monat: str) -> dict:
    ende = date.fromisoformat(lohn.monat_ende(monat))
    sv = _arbeitstag_zurueck(ende, 2)          # drittletzter Bankarbeitstag
    nachweis = _arbeitstag_zurueck(sv, 2)      # Beitragsnachweis zwei Arbeitstage vorher
    j, m = int(monat[:4]), int(monat[5:7])
    lsta = date(j + (m == 12), m % 12 + 1, 10)
    return {"sv": sv.isoformat(), "nachweis": nachweis.isoformat(), "lsta": lsta.isoformat()}


def einbinden(app: FastAPI, con, seite, weiter, beleg_ordner: Path) -> None:
    def monat_aus(text: str) -> str:
        if text in lohn.letzte_monate(36):
            return text
        h = date.today()
        return f"{h.year}-{h.month:02d}"

    def formular_werte(m: dict) -> dict:
        w = dict(m)
        w["brutto"] = bh.euro(m["brutto_cent"]).replace(" €", "") if m.get("brutto_cent") else ""
        w["pkv_beitrag"] = bh.euro(m["pkv_beitrag_cent"]).replace(" €", "") if m.get("pkv_beitrag_cent") else ""
        w["kv_zuschuss"] = bh.euro(m["kv_zuschuss_cent"]).replace(" €", "") if m.get("kv_zuschuss_cent") else ""
        return w

    def pdf_ablegen(m: dict, a: lohn.Abrechnung) -> str:
        from . import lohn_pdf
        beleg_ordner.mkdir(parents=True, exist_ok=True)
        name = f"{date.today():%Y%m%d}_{uuid.uuid4().hex[:8]}_Lohnabrechnung_{a.monat}_{m['id']}.pdf"
        (beleg_ordner / name).write_bytes(lohn_pdf.erzeugen(m, a))
        return name

    ctx = dict(ARTEN=lohn.ARTEN, KV_ARTEN=lohn.KV_ARTEN, BUNDESLAENDER=lohn.BUNDESLAENDER,
               HINWEIS_PROFI=lohn.HINWEIS_PROFI, monat_name=lohn.monat_name)

    # ---------- Mitarbeiter ----------
    @app.get("/lohn/mitarbeiter", response_class=HTMLResponse)
    def mitarbeiter(request: Request):
        return seite(request, "lohn_mitarbeiter.html", aktiv="mitarbeiter", liste=lohn.mitarbeiter_liste(con), **ctx)

    @app.get("/lohn/mitarbeiter/neu", response_class=HTMLResponse)
    def mitarbeiter_neu(request: Request):
        return seite(request, "lohn_mitarbeiter_form.html", aktiv="mitarbeiter", w=formular_werte(LEER), mid=None,
                     **ctx)

    @app.get("/lohn/mitarbeiter/{mid}", response_class=HTMLResponse)
    def mitarbeiter_bearbeiten(request: Request, mid: int):
        try:
            m = lohn.mitarbeiter_laden(con, mid)
        except bh.Fehler as e:
            return weiter("/lohn/mitarbeiter", fehler=str(e))
        return seite(request, "lohn_mitarbeiter_form.html", aktiv="mitarbeiter", w=formular_werte(m), mid=mid, **ctx)

    async def speichern(request: Request, mid: int | None):
        form = dict(await request.form())
        try:
            daten = lohn.mitarbeiter_aus_formular(form)
            lohn.mitarbeiter_speichern(con, daten, mid)
        except bh.Fehler as e:
            return seite(request, "lohn_mitarbeiter_form.html", aktiv="mitarbeiter", w={**formular_werte(LEER), **form}, mid=mid,
                         fehler=str(e), **ctx)
        return weiter("/lohn/mitarbeiter", meldung=f"{daten['name']} gespeichert.")

    @app.post("/lohn/mitarbeiter/neu")
    async def mitarbeiter_anlegen(request: Request):
        return await speichern(request, None)

    @app.post("/lohn/mitarbeiter/{mid}")
    async def mitarbeiter_aendern(request: Request, mid: int):
        return await speichern(request, mid)

    # ---------- Abrechnung ----------
    @app.get("/lohn", response_class=HTMLResponse)
    def lohn_seite(request: Request, monat: str = ""):
        monat = monat_aus(monat)
        fertig = lohn.abrechnungen(con, monat)
        erledigt = {r["mitarbeiter_id"] for r in fertig}
        offen = [m for m in lohn.mitarbeiter_liste(con)
                 if lohn.aktiv_im_monat(m, monat) and m["id"] not in erledigt]
        # Vorschau, damit man vor dem Abrechnen sieht, was herauskommt
        for m in offen:
            try:
                m["vorschau"] = lohn.berechnen(m, monat)
            except bh.Fehler as e:
                m["vorschau"], m["fehler"] = None, str(e)
        return seite(request, "lohn.html", aktiv="lohn", monat=monat, monate=lohn.letzte_monate(),
                     offen=offen, fertig=fertig, gibt_mitarbeiter=bool(lohn.mitarbeiter_liste(con)), **ctx)

    @app.post("/lohn/abrechnen")
    async def abrechnen(request: Request):
        form = await request.form()
        monat = monat_aus(str(form.get("monat", "")))
        ids = [int(i) for i in form.getlist("auswahl")]
        if not ids:
            return weiter("/lohn", monat=monat, fehler="Bitte mindestens einen Mitarbeiter auswählen.")
        ok, fehler = 0, []
        for mid in ids:
            try:
                text = str(form.get(f"brutto_{mid}", "")).strip()
                brutto = bh.parse_betrag(text) if text else None
                lohn.abrechnung_anlegen(con, mid, monat, brutto, pdf_ablegen)
                ok += 1
            except bh.Fehler as e:
                con.rollback()
                fehler.append(str(e))
        meldung = (f"{ok} Lohnabrechnung(en) für {lohn.monat_name(monat)} erstellt. "
                   "Die Lohnbuchungen warten unter „Prüfen & freigeben“.") if ok else ""
        return weiter("/lohn", monat=monat, meldung=meldung, fehler=" ".join(fehler))

    @app.post("/lohn/{lid}/loeschen")
    def loeschen(lid: int):
        try:
            r, _ = lohn.abrechnung_laden(con, lid)
            lohn.abrechnung_loeschen(con, lid)
        except bh.Fehler as e:
            return weiter("/lohn", fehler=str(e))
        return weiter("/lohn", monat=r["monat"], meldung="Lohnabrechnung gelöscht. Du kannst sie neu erstellen.")

    # ---------- Lohnsteuer & SV-Beiträge ----------
    @app.get("/lohn/abgaben", response_class=HTMLResponse)
    def abgaben(request: Request, monat: str = ""):
        monat = monat_aus(monat)
        return seite(request, "lohn_abgaben.html", aktiv="lohnabgaben", monat=monat, monate=lohn.letzte_monate(),
                     u=lohn.uebersicht(con, monat), f=fristen(monat), **ctx)
