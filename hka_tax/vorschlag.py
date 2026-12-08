"""Vorschlagslogik: aus einem Beleg einen Buchungssatz (SKR04) ableiten.

Reihenfolge:
1. Gelernte Regel: Für diesen Geschäftspartner wurde schon einmal freigegeben.
2. Stichwort-Regeln auf Partner und Beschreibung.
3. Fallback mit niedriger Sicherheit.
"""

import re
from dataclasses import dataclass, field

# Ausländische Anbieter, bei denen meist Reverse-Charge (§ 13b UStG) greift.
REVERSE_CHARGE_HINWEIS = re.compile(
    r"\b(adobe|google|microsoft|slack|zoom|github|aws|amazon web services|meta|facebook|linkedin|openai|notion|figma|atlassian)\b",
    re.I,
)


@dataclass(frozen=True)
class Regel:
    muster: str
    konto: str
    bu: str
    label: str
    hinweis: str = ""


# Eingangsrechnungen (Kosten). Erste passende Regel gewinnt.
REGELN_EINGANG: list[Regel] = [
    Regel(r"sondervorauszahlung|1/11", "3830", "", "Umsatzsteuer-Sondervorauszahlung"),
    Regel(r"umsatzsteuer-?voranmeldung|ust-?va|umsatzsteuer \d{2}/\d{4}|finanzamt.*umsatzsteuer", "3820", "",
          "Umsatzsteuer-Vorauszahlung"),
    Regel(r"tankstelle|aral|shell|esso|total ?energies|tanken|kraftstoff|benzin|diesel", "6530", "9", "Kfz-Kosten"),
    Regel(r"telekom|vodafone|o2|telefónica|telefonica|mobilfunk|telefon", "6805", "9", "Telefon"),
    Regel(r"internet|hosting|domain|strato|ionos|hetzner|all-inkl", "6810", "9", "Internet/Hosting"),
    Regel(r"miete|vermiet", "6310", "", "Miete",
          "Miete ist meist umsatzsteuerfrei. Steht auf der Rechnung USt, Steuerschlüssel 9 setzen."),
    Regel(r"restaurant|bewirtung|gaststätte|café|cafe|essen", "6640", "9", "Bewirtung",
          "Bewirtung: nur 70 % sind abziehbar, Bewirtungsbeleg mit Anlass und Teilnehmern nötig."),
    Regel(r"stadtwerke|strom|gas|wasser|e\.on|eon|vattenfall|enbw", "6325", "9", "Energie"),
    Regel(r"versicherung|allianz|hdi|axa|ergo|huk", "6400", "", "Versicherung",
          "Versicherungen enthalten keine Vorsteuer."),
    Regel(r"ihk|kammer|beitrag|verband", "6420", "", "Beiträge"),
    Regel(r"lohnbuchhaltung|finanzbuchhaltung|buchhaltung|buchführung|lexware|datev|sevdesk", "6830", "9", "Buchführung"),
    Regel(r"steuerberat|rechtsanw|anwalt|kanzlei|notar|beratung", "6825", "9", "Beratung"),
    Regel(r"hotel|übernachtung|pension", "6650", "8", "Übernachtung",
          "Übernachtung 7 %; Frühstück auf der Rechnung ggf. mit 19 % getrennt buchen."),
    Regel(r"deutsche bahn|\bdb\b|bahn|taxi", "6650", "8", "Reise (Bahn/Taxi)"),
    Regel(r"lufthansa|eurowings|flug", "6650", "9", "Reise (Flug)",
          "Auslandsflüge sind steuerfrei, dann Steuerschlüssel leer lassen."),
    Regel(r"google ads|facebook ads|meta ads|werbung|marketing|anzeige|flyer|druckerei", "6600", "9", "Werbung"),
    Regel(r"software|lizenz|abo|subscription|saas|cloud|microsoft|adobe|github|slack|zoom|notion|figma|openai", "6837", "9", "Software/Lizenzen"),
    Regel(r"zeitung|zeitschrift|fachbuch|buch|thalia|hugendubel", "6820", "8", "Literatur"),
    Regel(r"bürobedarf|büromaterial|papier|kopierpapier|druckerpapier|toner|ordner|staples|viking|schreibwaren", "6815", "9", "Bürobedarf"),
    Regel(r"kontoführung|bankgebühr|gebühr|entgelt", "6855", "", "Bankgebühren"),
    Regel(r"wareneinkauf|großhandel|ware|material", "5400", "9", "Wareneingang"),
    Regel(r"amazon", "6815", "9", "Bürobedarf (Amazon)",
          "Amazon-Bestellung: Inhalt prüfen, eventuell anderes Kostenkonto."),
]

REGELN_AUSGANG: list[Regel] = [
    Regel(r"7 ?%|ermäßigt|buch|lebensmittel", "4300", "2", "Erlöse 7 %"),
]

GEGENKONTO = {
    "eingang": {"offen": "3300", "bank": "1800", "kasse": "1600"},
    "ausgang": {"offen": "1200", "bank": "1800", "kasse": "1600"},
}


@dataclass
class Vorschlag:
    soll: str
    haben: str
    bu: str
    buchungstext: str
    begruendung: str
    sicherheit: int  # 0..100
    hinweise: list[str] = field(default_factory=list)


def partner_schluessel(partner: str) -> str:
    """Normalisierter Schlüssel, um Geschäftspartner wiederzuerkennen."""
    s = partner.lower()
    s = re.sub(r"\b(gmbh|ag|kg|ug|se|e\.k\.|ohg|co\.?|& co|mbh|inc|ltd)\b", " ", s)
    s = re.sub(r"[^a-z0-9äöüß]+", " ", s)
    return " ".join(s.split())


def _suche(regeln: list[Regel], text: str) -> Regel | None:
    for r in regeln:
        if re.search(rf"\b(?:{r.muster})", text, re.I):
            return r
    return None


def schlage_vor(
    art: str,
    partner: str,
    beschreibung: str,
    zahlungsart: str,
    gelernt: dict | None = None,
) -> Vorschlag:
    """Erzeugt einen Buchungsvorschlag.

    gelernt: optional {"konto": str, "bu": str, "anzahl": int} aus früheren Freigaben.
    """
    gegen = GEGENKONTO[art][zahlungsart]
    text = f"{partner} {beschreibung}".strip()
    buchungstext = text[:60]
    hinweise: list[str] = []

    if gelernt:
        konto, bu = gelernt["konto"], gelernt["bu"]
        sicherheit = min(97, 75 + 5 * gelernt["anzahl"])
        begr = f"Gelernt: {gelernt['anzahl']}× für „{partner}“ so freigegeben."
    else:
        regeln = REGELN_EINGANG if art == "eingang" else REGELN_AUSGANG
        r = _suche(regeln, text)
        if r:
            konto, bu = r.konto, r.bu
            sicherheit = 70
            begr = f"Stichwort erkannt: {r.label}."
            if r.hinweis:
                hinweise.append(r.hinweis)
        elif art == "eingang":
            konto, bu, sicherheit = "6300", "9", 30
            begr = "Kein Muster erkannt. Bitte Kostenkonto prüfen."
        else:
            konto, bu, sicherheit = "4400", "3", 60
            begr = "Standard für Ausgangsrechnungen: Erlöse 19 %."

    if art == "eingang" and REVERSE_CHARGE_HINWEIS.search(text):
        hinweise.append(
            "Möglicher ausländischer Anbieter: prüfen, ob Reverse-Charge (§ 13b UStG) gilt. "
            "Steht auf der Rechnung keine deutsche Umsatzsteuer, Steuerschlüssel 94 wählen."
        )
        sicherheit = min(sicherheit, 50)

    if art == "eingang":
        soll, haben = konto, gegen
    else:
        soll, haben = gegen, konto

    return Vorschlag(soll, haben, bu, buchungstext, begr, sicherheit, hinweise)
