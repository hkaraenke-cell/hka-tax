"""Lohnabrechnung als PDF (reportlab)."""

import os
from io import BytesIO
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from .buchhaltung import euro
from .lohn import ARTEN, BUNDESLAENDER, HINWEIS_PROFI, KV_ARTEN, Abrechnung, monat_name

GRAU = colors.HexColor("#5b6472")
LINIE = colors.HexColor("#d7dce3")


def _datum(iso: str) -> str:
    return f"{iso[8:10]}.{iso[5:7]}.{iso[:4]}" if iso else "–"


def erzeugen(m: dict, a: Abrechnung) -> bytes:
    puffer = BytesIO()
    doc = SimpleDocTemplate(puffer, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=16 * mm,
                            bottomMargin=16 * mm, title=f"Lohnabrechnung {monat_name(a.monat)} {a.name}",
                            author="HKA Tax")
    st = getSampleStyleSheet()
    normal = st["Normal"]
    normal.fontSize, normal.leading = 9.5, 12.5
    klein = st["Normal"].clone("klein", fontSize=8, leading=10.5, textColor=GRAU)
    titel = st["Title"].clone("titel", fontSize=16, leading=20, alignment=0, spaceAfter=2)
    teile = []

    firma = os.environ.get("HKA_TAX_FIRMA", "").strip() or "Arbeitgeber"
    teile += [Paragraph(f"Lohn- und Gehaltsabrechnung {monat_name(a.monat)}", titel),
              Paragraph(escape(firma), klein), Spacer(1, 6 * mm)]

    kopf = [
        ["Mitarbeiter", m["name"], "Personalnummer", m["personalnr"] or "–"],
        ["Anschrift", Paragraph(escape(m["anschrift"] or "–").replace("\n", "<br/>"), normal), "Eintritt",
         _datum(m["eintritt"])],
        ["Beschäftigung", ARTEN.get(a.art, a.art), "Geburtsdatum", _datum(m["geburtsdatum"])],
        ["Steuerklasse", str(m["steuerklasse"]) if a.art != "minijob" else "pauschal 2 %", "Kinderfreibeträge",
         f"{m['kinderfreibetraege']:g}".replace(".", ",")],
        ["Konfession", {"ev": "evangelisch", "rk": "römisch-katholisch"}.get(m["konfession"], "keine"),
         "Steuer-ID", m["steuer_id"] or "–"],
        ["Krankenkasse", a.krankenkasse or "–", "SV-Nummer", m["sv_nummer"] or "–"],
        ["Krankenversicherung", KV_ARTEN.get(m["kv_art"], ""), "Bundesland",
         BUNDESLAENDER.get(m["bundesland"], "")],
    ]
    kopf = [[Paragraph(escape(z), normal) if isinstance(z, str) and i % 2 else z for i, z in enumerate(r)]
            for r in kopf]
    t = Table(kopf, colWidths=[34 * mm, 62 * mm, 30 * mm, 48 * mm])
    t.setStyle(TableStyle([("FONTSIZE", (0, 0), (-1, -1), 9), ("TEXTCOLOR", (0, 0), (0, -1), GRAU),
                           ("TEXTCOLOR", (2, 0), (2, -1), GRAU), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                           ("BOTTOMPADDING", (0, 0), (-1, -1), 2), ("TOPPADDING", (0, 0), (-1, -1), 2)]))
    teile += [t, Spacer(1, 6 * mm)]

    zeilen = [["Bezüge", "", "Betrag"], ["Gehalt / Lohn", "", euro(a.brutto)],
              ["Gesamtbrutto", "", euro(a.brutto)], ["", "", ""], ["Gesetzliche Abzüge", "", ""]]
    if a.art != "minijob":
        zeilen += [["Lohnsteuer", "", euro(-a.lohnsteuer)], ["Solidaritätszuschlag", "", euro(-a.soli)]]
        if a.konfession:
            zeilen.append([f"Kirchensteuer ({a.konfession})", "", euro(-a.kirchensteuer)])
    for name, wert in (("Krankenversicherung", a.kv_an), ("Pflegeversicherung", a.pv_an),
                       ("Rentenversicherung", a.rv_an), ("Arbeitslosenversicherung", a.av_an)):
        if wert:
            zeilen.append([name, "", euro(-wert)])
    zeilen.append(["Nettobezug", "", euro(a.netto)])
    if a.kv_zuschuss:
        zeilen.append(["Arbeitgeberzuschuss Kranken-/Pflegeversicherung (steuerfrei)", "", euro(a.kv_zuschuss)])
    zeilen.append(["Auszahlungsbetrag", "", euro(a.auszahlung)])
    fett = {i for i, z in enumerate(zeilen) if z[0] in ("Gesamtbrutto", "Nettobezug", "Auszahlungsbetrag")}
    t = Table(zeilen, colWidths=[110 * mm, 24 * mm, 40 * mm])
    stil = [("FONTSIZE", (0, 0), (-1, -1), 9.5), ("ALIGN", (2, 0), (2, -1), "RIGHT"),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"), ("LINEBELOW", (0, 0), (-1, 0), 0.6, LINIE),
            ("FONTNAME", (0, 4), (0, 4), "Helvetica-Bold")]
    for i in fett:
        stil += [("FONTNAME", (0, i), (-1, i), "Helvetica-Bold"), ("LINEABOVE", (0, i), (-1, i), 0.6, LINIE)]
    t.setStyle(TableStyle(stil))
    teile += [t, Spacer(1, 6 * mm)]

    ag = [["Arbeitgeberanteile (nur zur Information)", "", "Betrag"]]
    for name, wert in (("Krankenversicherung", a.kv_ag), ("Pflegeversicherung", a.pv_ag),
                       ("Rentenversicherung", a.rv_ag), ("Arbeitslosenversicherung", a.av_ag),
                       ("Umlage U1", a.u1), ("Umlage U2", a.u2), ("Insolvenzgeldumlage", a.insolvenz),
                       ("Pauschale Lohnsteuer 2 %", a.pausch_steuer)):
        if wert:
            ag.append([name, "", euro(wert)])
    ag.append(["Gesamtkosten Arbeitgeber", "", euro(a.gesamtkosten)])
    t = Table(ag, colWidths=[110 * mm, 24 * mm, 40 * mm])
    t.setStyle(TableStyle([("FONTSIZE", (0, 0), (-1, -1), 9), ("TEXTCOLOR", (0, 1), (-1, -2), GRAU),
                           ("ALIGN", (2, 0), (2, -1), "RIGHT"), ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                           ("LINEBELOW", (0, 0), (-1, 0), 0.6, LINIE), ("LINEABOVE", (0, -1), (-1, -1), 0.6, LINIE),
                           ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold")]))
    teile += [t, Spacer(1, 6 * mm)]

    if m["iban"]:
        teile.append(Paragraph(escape(f"Überweisung auf IBAN {m['iban']}"), normal))
        teile.append(Spacer(1, 3 * mm))
    for h in a.hinweise:
        teile.append(Paragraph(escape(h), klein))
    teile += [Spacer(1, 4 * mm), Paragraph(f"Erstellt mit HKA Tax. {HINWEIS_PROFI}", klein)]
    doc.build(teile)
    return puffer.getvalue()
