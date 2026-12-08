"""Prüfung der Pflichtangaben einer Rechnung nach § 14 Abs. 4 UStG (bzw. § 33 UStDV für Kleinbeträge).

Geprüft wird der ausgelesene Text der Rechnung mit einfachen Mustern. Das Ergebnis sind Hinweise,
keine Sperre: Fehlt eine Angabe wirklich, ist der Vorsteuerabzug gefährdet und eine berichtigte
Rechnung sollte angefordert werden.

ANNAHMEN:
- Kleinbetragsrechnung: Gesamtbetrag bis 250 € brutto (§ 33 UStDV). Dann reichen Name und Anschrift des
  Leistenden, Ausstellungsdatum, Menge und Art der Leistung sowie Bruttobetrag und Steuersatz.
- Erkennung per Text: Bei Fotos/Scans ohne gute Texterkennung lieber selbst prüfen.
"""

import re

KLEINBETRAG_CENT = 25000

_STEUERNR = re.compile(
    r"\b(?:DE\s?\d{9}|[A-Z]{2}\s?[0-9A-Z]{8,12})\b|steuer-?\s?nr|steuernummer|st\.?-?\s?nr|ust-?id|"
    r"\b\d{2,3}/\d{3,4}/\d{4,5}\b|vat\s?(?:id|no|reg)", re.I)
_RECHNUNGSNR = re.compile(r"rechnungs-?\s?(?:nr|nummer)|rg\.?-?\s?nr|beleg-?\s?nr|invoice\s?(?:no|number|#)|"
                          r"rechnung\s?(?:nr|#|:)|re-?\s?nr|bon-?\s?nr|quittungs-?nr", re.I)
_DATUM = re.compile(r"\b\d{1,2}\.\s?\d{1,2}\.\s?\d{2,4}\b|\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}\.\s?(?:jan|feb|mär|apr|mai|"
                    r"jun|jul|aug|sep|okt|nov|dez)", re.I)
_LEISTUNGSDATUM = re.compile(r"leistungs-?\s?(?:datum|zeitraum|zeitpunkt)|liefer-?\s?(?:datum|tag|zeitpunkt)|"
                             r"zeitraum|datum der (?:leistung|lieferung)|entspricht (?:dem )?rechnungsdatum|"
                             r"service period|billing period|abrechnungszeitraum|leistung erbracht|"
                             r"\b\d{1,2}\.\d{1,2}\.\d{2,4}\s?(?:-|–|bis)\s?\d{1,2}\.\d{1,2}\.\d{2,4}", re.I)
_STEUERSATZ = re.compile(r"\b(?:19|7|0|16|5)(?:[.,]0+)?\s?%|steuerfrei|reverse\s?charge|"
                         r"steuerschuldnerschaft|§\s?4\s?nr|§\s?19\s?ustg|kleinunternehmer", re.I)
_STEUERBETRAG = re.compile(r"mwst|mehrwertsteuer|umsatzsteuer|\bust\b|\bvat\b|steuerbetrag|"
                           r"steuerfrei|reverse\s?charge|steuerschuldnerschaft|kleinunternehmer", re.I)
_REVERSE = re.compile(r"steuerschuldnerschaft des leistungsempfängers|reverse\s?charge", re.I)


def pruefen(text: str, brutto_cent: int | None, eigene_firma: str = "", reverse_charge: bool = False,
            ig_lieferung: bool = False) -> list[str]:
    """Gibt Hinweise zu fehlenden Pflichtangaben zurück (leer = alles gefunden oder kein Text)."""
    if not text or len(text.strip()) < 20:
        return []
    klein = brutto_cent is not None and brutto_cent <= KLEINBETRAG_CENT and not reverse_charge
    fehlt = []
    if not _DATUM.search(text):
        fehlt.append("Rechnungsdatum")
    if not _STEUERSATZ.search(text):
        fehlt.append("Steuersatz bzw. Hinweis auf Steuerbefreiung")
    if not klein:
        if not _STEUERNR.search(text):
            fehlt.append("Steuernummer oder USt-IdNr. des Rechnungsstellers")
        if not _RECHNUNGSNR.search(text):
            fehlt.append("Rechnungsnummer")
        if not _LEISTUNGSDATUM.search(text):
            fehlt.append("Leistungsdatum bzw. -zeitraum (oder Hinweis „Leistungsdatum = Rechnungsdatum“)")
        if not _STEUERBETRAG.search(text):
            fehlt.append("ausgewiesener Steuerbetrag")
        if eigene_firma and _kern(eigene_firma) not in _kern(text):
            fehlt.append(f"Name des Leistungsempfängers ({eigene_firma})")
    if reverse_charge and not _REVERSE.search(text):
        fehlt.append("Hinweis „Steuerschuldnerschaft des Leistungsempfängers“")
    if ig_lieferung and not re.search(r"innergemeinschaftliche lieferung|intra-community|§\s?4\s?nr\.?\s?1\s?b", text, re.I):
        fehlt.append("Hinweis „steuerfreie innergemeinschaftliche Lieferung“")
    if not fehlt:
        return []
    art = "Kleinbetragsrechnung bis 250 € (§ 33 UStDV)" if klein else "Rechnung (§ 14 Abs. 4 UStG)"
    return [f"Pflichtangaben {art}: nicht gefunden wurde " + ", ".join(fehlt) + ". Bitte auf dem Beleg "
            "prüfen. Fehlt die Angabe wirklich, ist der Vorsteuerabzug gefährdet: berichtigte Rechnung anfordern."]


def _kern(s: str) -> str:
    s = re.sub(r"\b(gmbh|ag|kg|ug|haftungsbeschränkt|mbh|co)\b", " ", s.lower())
    return " ".join(re.sub(r"[^a-z0-9äöüß]+", " ", s).split())
