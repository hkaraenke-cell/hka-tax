"""Belege auslesen: aus PDF (oder Foto mit OCR) die Rechnungsdaten erkennen.

Ablauf:
1. text_aus_datei(): Text aus der Datei holen.
   - PDF mit Textebene (die meisten digitalen Rechnungen): pypdf
   - Foto oder eingescanntes PDF: nur wenn Tesseract-OCR installiert ist (optional)
2. rechnung_auslesen(): Felder per Muster erkennen (Datum, Rechnungsnr., Lieferant,
   Brutto, Netto, USt-Satz und -Betrag, USt-IdNr., Zahlungsart) und auf
   Plausibilität prüfen.

Alles läuft lokal, es werden keine Daten verschickt. Erkannte Werte sind nur
Vorschläge: Der Nutzer sieht sie im Formular neben dem Beleg und bestätigt sie.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from .vorschlag import partner_schluessel

# ---------- Text aus Datei ----------

BILD_ENDUNGEN = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp", ".heic"}


def text_aus_datei(pfad: Path) -> tuple[str, str]:
    """Gibt (text, hinweis) zurück. hinweis ist leer, wenn alles geklappt hat."""
    endung = pfad.suffix.lower()
    if endung == ".pdf":
        text = _pdf_text(pfad)
        if len(text.strip()) >= 20:
            return text, ""
        ocr = _ocr_pdf(pfad)
        if ocr is not None:
            return ocr, "Eingescanntes PDF, per Texterkennung gelesen. Bitte besonders genau prüfen."
        return "", ("Das PDF enthält keinen Text (eingescannt). Für Scans und Fotos die optionale "
                    "Texterkennung installieren (siehe README) oder die Felder von Hand ausfüllen.")
    if endung in BILD_ENDUNGEN:
        ocr = _ocr_bild(pfad)
        if ocr is not None:
            return ocr, "Foto per Texterkennung gelesen. Bitte besonders genau prüfen."
        return "", ("Fotos können erst gelesen werden, wenn die optionale Texterkennung (Tesseract) "
                    "installiert ist (siehe README). Bitte die Felder von Hand ausfüllen.")
    return "", "Dateityp wird nicht ausgelesen. Bitte PDF oder Foto hochladen."


def _pdf_text(pfad: Path) -> str:
    try:
        from pypdf import PdfReader
        reader = PdfReader(str(pfad))
        teile = []
        for seite in reader.pages[:5]:
            try:  # Layout-Modus hält Beschriftung und Betrag in einer Zeile
                teile.append(seite.extract_text(extraction_mode="layout") or "")
            except Exception:
                teile.append(seite.extract_text() or "")
        return "\n".join(teile)
    except Exception:  # defektes oder verschlüsseltes PDF
        return ""


def _tesseract():
    try:
        import pytesseract
        pytesseract.get_tesseract_version()
        return pytesseract
    except Exception:
        return None


def _ocr_bild(pfad: Path) -> str | None:
    tess = _tesseract()
    if tess is None:
        return None
    try:
        from PIL import Image
        return tess.image_to_string(Image.open(pfad), lang="deu+eng")
    except Exception:
        try:
            from PIL import Image
            return tess.image_to_string(Image.open(pfad))
        except Exception:
            return None


def _ocr_pdf(pfad: Path) -> str | None:
    tess = _tesseract()
    if tess is None:
        return None
    try:
        import pypdfium2 as pdfium
        doc = pdfium.PdfDocument(str(pfad))
        seiten = [doc[i].render(scale=300 / 72).to_pil() for i in range(min(len(doc), 3))]
        return "\n".join(tess.image_to_string(s, lang="deu+eng") for s in seiten)
    except Exception:
        return None


# ---------- Felder erkennen ----------

@dataclass
class Erkannt:
    datum: str = ""            # ISO yyyy-mm-dd
    belegnr: str = ""
    partner: str = ""
    beschreibung: str = ""
    brutto_cent: int | None = None
    netto_cent: int | None = None
    steuer_cent: int | None = None
    steuersatz: int | None = None   # 19, 7, 0 oder None (unbekannt / gemischt)
    ust_id: str = ""
    zahlungsart: str = ""      # '', 'bank', 'kasse'
    hinweise: list[str] = field(default_factory=list)
    gefunden: set[str] = field(default_factory=set)   # Namen der erkannten Felder

    @property
    def leer(self) -> bool:
        return not self.gefunden


BETRAG = r"-?(?:\d{1,3}(?:[.  ]\d{3})+,\d{2}|\d{1,3}(?:,\d{3})+\.\d{2}|\d+[.,]\d{2})(?!\d)"
_BETRAG_RE = re.compile(rf"(?<![\d.,])({BETRAG})\s*(?:€|EUR|Euro)?", re.I)

MONATE = {
    "januar": 1, "jan": 1, "februar": 2, "feb": 2, "märz": 3, "maerz": 3, "mär": 3, "mrz": 3,
    "april": 4, "apr": 4, "mai": 5, "juni": 6, "jun": 6, "juli": 7, "jul": 7, "august": 8, "aug": 8,
    "september": 9, "sep": 9, "sept": 9, "oktober": 10, "okt": 10, "november": 11, "nov": 11,
    "dezember": 12, "dez": 12,
    "january": 1, "february": 2, "march": 3, "may": 5, "june": 6, "july": 7, "october": 10,
    "oct": 10, "december": 12, "dec": 12,
}

RECHTSFORM = re.compile(
    r"\b(GmbH|AG|KG|KGaA|UG|SE|OHG|GbR|e\.\s?K\.|e\.\s?V\.|mbH|Ltd\.?|Limited|Inc\.?|LLC|S\.?A\.?R?\.?L?\.?|B\.V\.|S\.r\.l\.|Steuerberater|Rechtsanw\w*|Kanzlei)\b"
)


def betrag_zu_cent(text: str) -> int:
    t = text.replace(" ", "").replace(" ", "")
    neg = t.startswith("-")
    t = t.lstrip("-")
    if re.fullmatch(r"\d{1,3}(?:,\d{3})+\.\d{2}", t):        # 1,234.56 (englisch)
        t = t.replace(",", "")
    elif "," in t:                                           # 1.234,56 (deutsch)
        t = t.replace(".", "").replace(",", ".")
    cent = round(float(t) * 100)
    return -cent if neg else cent


def _betraege(zeile: str) -> list[int]:
    werte = []
    for m in _BETRAG_RE.finditer(zeile):
        # Prozentangaben wie "19,00 %" überspringen
        rest = zeile[m.end():m.end() + 3]
        if rest.lstrip().startswith("%"):
            continue
        werte.append(betrag_zu_cent(m.group(1)))
    return werte


def _zeilen(text: str) -> list[str]:
    return [re.sub(r"[ \t ]+", " ", z).strip() for z in text.splitlines() if z.strip()]


def _betrag_nach_label(zeilen: list[str], labels: str, ausschluss: str | None = None) -> int | None:
    """Betrag in der Zeile mit dem Label (letzter Betrag der Zeile) oder in der Folgezeile."""
    muster = re.compile(labels, re.I)
    aus = re.compile(ausschluss, re.I) if ausschluss else None
    for i, z in enumerate(zeilen):
        m = muster.search(z)
        if not m or (aus and aus.search(z)):
            continue
        werte = _betraege(z[m.end():]) or _betraege(z)
        if not werte and i + 1 < len(zeilen):
            werte = _betraege(zeilen[i + 1])
        if werte:
            return werte[-1]
    return None


def _datum_parsen(s: str) -> str:
    s = s.strip()
    m = re.fullmatch(r"(\d{1,2})\.(\d{1,2})\.(\d{2}|\d{4})", s)
    if m:
        t, mo, j = int(m[1]), int(m[2]), int(m[3])
    elif m := re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", s):
        j, mo, t = int(m[1]), int(m[2]), int(m[3])
    elif m := re.fullmatch(r"(\d{1,2})\.?\s+([A-Za-zäÄ]+)\.?\s+(\d{4})", s):
        t, mo, j = int(m[1]), MONATE.get(m[2].lower(), 0), int(m[3])
    elif m := re.fullmatch(r"([A-Za-z]+)\.?\s+(\d{1,2}),?\s+(\d{4})", s):
        mo, t, j = MONATE.get(m[1].lower(), 0), int(m[2]), int(m[3])
    else:
        return ""
    if j < 100:
        j += 2000
    try:
        return date(j, mo, t).isoformat()
    except ValueError:
        return ""


DATUM = (r"(\d{1,2}\.\d{1,2}\.(?:\d{4}|\d{2})(?!\d)|\d{4}-\d{2}-\d{2}|\d{1,2}\.?\s+[A-Za-zäÄ]{3,9}\.?\s+\d{4}"
         r"|[A-Z][a-z]{2,8}\.?\s+\d{1,2},?\s+\d{4})")


def _datum(zeilen: list[str]) -> str:
    label = re.compile(r"(rechnungsdatum|belegdatum|datum der rechnung|invoice date|date of issue|ausstellungsdatum|datum)\b", re.I)
    for i, z in enumerate(zeilen):
        m = label.search(z)
        if not m:
            continue
        if re.search(r"liefer|leistungs|fällig|zahlbar|due", z[:m.start()] + m.group(0), re.I):
            continue
        for kandidat in (z[m.end():], zeilen[i + 1] if i + 1 < len(zeilen) else ""):
            d = re.search(DATUM, kandidat)
            if d and (iso := _datum_parsen(d.group(1))):
                return iso
    # Fallback: erstes Datum, das nicht Fälligkeit/Leistung ist
    for z in zeilen:
        if re.search(r"fällig|zahlbar bis|due|leistungszeitraum|geburt", z, re.I):
            continue
        d = re.search(DATUM, z)
        if d and (iso := _datum_parsen(d.group(1))):
            return iso
    return ""


def _belegnr(zeilen: list[str]) -> str:
    label = re.compile(
        r"(rechnungs?\s*-?\s*(?:nummer|nr\.?)|rechnung\s+nr\.?|rg\.?\s*-?\s*nr\.?|beleg\s*-?\s*(?:nummer|nr\.?)"
        r"|invoice\s*(?:number|no\.?|#)|quittung\s*(?:nr\.?)?|bon\s*-?\s*nr\.?)\s*[:#.]?\s*", re.I)
    for i, z in enumerate(zeilen):
        m = label.search(z)
        if not m:
            continue
        for kandidat in (z[m.end():], zeilen[i + 1] if i + 1 < len(zeilen) else ""):
            n = re.match(r"\s*([A-Z0-9][A-Z0-9\-/_.]{0,30}[A-Z0-9])\b", kandidat, re.I)
            if n and re.search(r"\d", n.group(1)) and not _datum_parsen(n.group(1)):
                return n.group(1)
    return ""


def _partner(zeilen: list[str], bekannte: list[str], eigene_firma: str) -> tuple[str, bool]:
    """Lieferant: (name, sicher). Bekannte Partner aus früheren Belegen haben Vorrang."""
    eigen = partner_schluessel(eigene_firma) if eigene_firma else ""
    text_key = " " + partner_schluessel(" ".join(zeilen)) + " "
    treffer = [p for p in bekannte if (k := partner_schluessel(p)) and k != eigen and f" {k} " in text_key]
    if treffer:
        return max(treffer, key=len), True

    for z in zeilen[:25]:
        # Absenderzeile "Firma GmbH · Straße 1 · 12345 Ort" -> erstes Stück
        teil = re.split(r"\s+[·•|]\s+|\s+-\s+|,\s+(?=\D*\d)", z)[0].strip()
        if not RECHTSFORM.search(teil) or len(teil) > 60:
            continue
        if eigen and partner_schluessel(teil) == eigen:
            continue
        if re.search(r"(rechnung|invoice|an:|empfänger|kunde|bank|iban|registergericht|amtsgericht|geschäftsführ)", teil, re.I):
            continue
        return teil, False
    return "", False


def _beschreibung(zeilen: list[str]) -> str:
    for z in zeilen:
        m = re.match(r"(betreff|leistung|verwendungszweck|subject|description)\s*:\s*(.+)", z, re.I)
        if m:
            return _ohne_betraege(m.group(2))
    kopf = re.compile(r"\b(bezeichnung|beschreibung|artikel|leistung|description|produkt)\b", re.I)
    for i, z in enumerate(zeilen):
        if kopf.search(z) and len(z) < 80:
            for nachfolger in zeilen[i + 1:i + 4]:
                t = _ohne_betraege(nachfolger)
                t = re.sub(r"^\d{1,3}\s+", "", t)  # Positionsnummer
                nur_kopf = re.fullmatch(r"(?i)(betrag|menge|preis|einzelpreis|gesamt|summe|anzahl|ep|gp|eur|€|\s)+", t)
                if re.search(r"[A-Za-zÄÖÜäöü]{3}", t) and not nur_kopf and not re.search(r"summe|netto|gesamt|ust|mwst", t, re.I):
                    return t
    return ""


def _ohne_betraege(s: str) -> str:
    s = re.sub(rf"(?:\s+{BETRAG}\s*(?:€|EUR|Euro)?)+\s*$", "", s, flags=re.I)   # Beträge am Zeilenende
    s = re.sub(r"\b\d+(?:[.,]\d+)?\s*(?:%|stk\.?|stück)(?!\w)", "", s, flags=re.I)
    return " ".join(s.split())[:60].strip(" -·,")


def rechnung_auslesen(text: str, bekannte_partner: list[str] | None = None, eigene_firma: str = "") -> Erkannt:
    e = Erkannt()
    zeilen = _zeilen(text)
    if not zeilen:
        return e

    e.datum = _datum(zeilen)
    e.belegnr = _belegnr(zeilen)
    e.partner, partner_sicher = _partner(zeilen, bekannte_partner or [], eigene_firma)
    e.beschreibung = _beschreibung(zeilen)

    e.brutto_cent = _betrag_nach_label(
        zeilen,
        r"(gesamtbetrag|rechnungsbetrag|endbetrag|gesamtsumme|bruttobetrag|summe\s+brutto|gesamt\s*\(?brutto"
        r"|brutto(?:summe|betrag)?|zu\s+zahlen(?:der\s+betrag)?|zahlbetrag|amount\s+due|total\s+due|grand\s+total"
        r"|total(?:\s+amount)?|gesamt|summe)",
        ausschluss=r"netto|zwischensumme|subtotal|ohne\s+mwst|excl|vat\b|ust\b|mwst\b",
    )
    e.netto_cent = _betrag_nach_label(
        zeilen, r"(nettobetrag|summe\s+netto|netto\s*summe|gesamt\s+netto|zwischensumme|subtotal|net\s+amount|netto)"
    )

    # Steuersätze und -beträge
    saetze: set[int] = set()
    steuer = 0
    steuer_gefunden = False
    st_re = re.compile(r"(ust|mwst|umsatzsteuer|mehrwertsteuer|vat|tax)", re.I)
    for i, z in enumerate(zeilen):
        if not st_re.search(z) or re.search(r"ust-?id|vat\s*(id|reg|no)|steuernummer|st\.?-?nr", z, re.I):
            continue
        p = re.search(r"(\d{1,2})(?:[.,]0+)?\s*%", z)
        if p and int(p.group(1)) in (0, 7, 19, 5, 16, 20, 21, 23, 25):
            saetze.add(int(p.group(1)))
            werte = _betraege(z[p.end():]) or [w for w in _betraege(z) if w != int(p.group(1)) * 100]
            if not werte and i + 1 < len(zeilen) and not re.search(r"[A-Za-z]{3}", _BETRAG_RE.sub("", zeilen[i + 1])):
                werte = _betraege(zeilen[i + 1])
            if werte:
                steuer += werte[-1]
                steuer_gefunden = True
    if steuer_gefunden:
        e.steuer_cent = steuer
    if len(saetze) == 1:
        e.steuersatz = saetze.pop()
    elif len(saetze) > 1:
        e.hinweise.append(
            "Die Rechnung enthält mehrere Steuersätze ("
            + ", ".join(f"{s} %" for s in sorted(saetze))
            + "). Diese Version bucht nur einen Satz. Bitte ggf. aufteilen.")
    if re.search(r"steuerschuldnerschaft des leistungsempfängers|reverse\s*charge|§\s*13b", text, re.I):
        e.steuersatz = 0
        e.hinweise.append("Auf der Rechnung steht Reverse-Charge (§ 13b UStG): Du schuldest die Umsatzsteuer. "
                          "Das Programm bucht Vorsteuer und Umsatzsteuer dafür automatisch.")
    elif e.steuersatz is None and re.search(r"umsatzsteuerfrei|steuerfrei|§\s*4\s*nr|kleinunternehmer|§\s*19\s*ustg", text, re.I):
        e.steuersatz = 0
        e.hinweise.append("Rechnung ohne Umsatzsteuer (steuerfrei oder Kleinunternehmer).")

    # Brutto ergänzen, wenn nur Netto + Steuer da sind
    if e.brutto_cent is None and e.netto_cent and e.steuer_cent is not None:
        e.brutto_cent = e.netto_cent + e.steuer_cent
    if e.brutto_cent is None:
        alle = [w for z in zeilen for w in _betraege(z) if w > 0]
        if alle:
            e.brutto_cent = max(alle)
            e.hinweise.append("Gesamtbetrag nicht eindeutig beschriftet: der größte Betrag wurde übernommen.")

    # USt-IdNr. des Lieferanten
    ids = re.findall(r"\b((?:DE|AT|IE|NL|LU|FR|BE|IT|ES|PL|CZ|DK|SE|FI|PT|CH)\s?[0-9A-Z]{8,12})\b", text)
    ids = [i.replace(" ", "") for i in ids if re.search(r"\d{6}", i)]
    if ids:
        e.ust_id = ids[0]
        if not ids[0].startswith("DE") and "Reverse-Charge" not in " ".join(e.hinweise):
            e.hinweise.append(f"Ausländische USt-IdNr. ({ids[0]}): prüfen, ob Reverse-Charge (§ 13b UStG) gilt.")

    if re.search(r"bereits\s+(bezahlt|beglichen)|betrag\s+(dankend\s+)?erhalten|wird\s+(von\s+ihrem\s+konto\s+)?abgebucht"
                 r"|per\s+lastschrift|sepa-?lastschrift|kreditkarte|paypal|paid\b|bezahlt\s+mit|ec-?karte|girocard", text, re.I):
        e.zahlungsart = "bank"
    elif re.search(r"\bbar\b\s*(bezahlt|erhalten)?|barzahlung|gegeben\s+bar", text, re.I):
        e.zahlungsart = "kasse"

    # Plausibilität
    if e.brutto_cent and e.netto_cent and e.steuer_cent is not None:
        if abs(e.netto_cent + e.steuer_cent - e.brutto_cent) > 2:
            e.hinweise.append("Netto + Steuer ergeben nicht den Gesamtbetrag. Bitte Beträge prüfen.")
    if e.brutto_cent and e.netto_cent and e.steuersatz is None and e.netto_cent < e.brutto_cent:
        quote = round((e.brutto_cent / e.netto_cent - 1) * 100)
        if quote in (7, 19):
            e.steuersatz = quote
    if e.brutto_cent and e.steuersatz in (7, 19) and e.netto_cent:
        erwartet = round(e.netto_cent * (100 + e.steuersatz) / 100)
        if abs(erwartet - e.brutto_cent) > 2 and len(saetze) <= 1:
            e.hinweise.append(f"Brutto passt nicht zu {e.steuersatz} % auf den Nettobetrag. Bitte prüfen.")

    for name, wert in (("datum", e.datum), ("belegnr", e.belegnr), ("partner", e.partner),
                       ("beschreibung", e.beschreibung), ("betrag", e.brutto_cent),
                       ("zahlungsart", e.zahlungsart), ("steuersatz", e.steuersatz is not None)):
        if wert:
            e.gefunden.add(name)
    if e.partner and not partner_sicher:
        e.hinweise.append(f"Lieferant „{e.partner}“ aus dem Briefkopf übernommen. Bitte prüfen.")
    if not e.datum:
        e.hinweise.append("Rechnungsdatum nicht gefunden.")
    if not e.brutto_cent:
        e.hinweise.append("Gesamtbetrag nicht gefunden.")
    return e
