"""Kontenstamm (Auszug SKR04) und Steuerschlüssel.

ANNAHME: Dies ist ein bewusst kleiner Auszug der gängigsten SKR04-Konten für eine
GmbH. Kontennummern und Steuerschlüssel bitte einmal mit der Steuerberatung
abgleichen und bei Bedarf hier ergänzen.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Konto:
    nr: str
    name: str
    art: str  # aktiv, passiv, aufwand, ertrag, steuer


KONTEN: dict[str, Konto] = {
    k.nr: k
    for k in [
        # Anlage-/Umlaufvermögen
        Konto("0650", "Büroeinrichtung", "aktiv"),
        Konto("1200", "Forderungen aus Lieferungen und Leistungen", "aktiv"),
        Konto("1180", "Geleistete Anzahlungen auf Vorräte", "aktiv"),
        Konto("1401", "Abziehbare Vorsteuer 7 %", "steuer"),
        Konto("1402", "Abziehbare Vorsteuer aus innergemeinschaftlichem Erwerb", "steuer"),
        Konto("1404", "Abziehbare Vorsteuer aus innergemeinschaftlichem Erwerb 19 %", "steuer"),
        Konto("1406", "Abziehbare Vorsteuer 19 %", "steuer"),
        Konto("1407", "Abziehbare Vorsteuer nach § 13b UStG 19 %", "steuer"),
        Konto("1408", "Abziehbare Vorsteuer nach § 13b UStG", "steuer"),
        Konto("1600", "Kasse", "aktiv"),
        Konto("1800", "Bank", "aktiv"),
        # Eigenkapital, Rückstellungen
        Konto("2900", "Gezeichnetes Kapital", "passiv"),
        Konto("2970", "Gewinnvortrag vor Verwendung", "passiv"),
        Konto("2978", "Verlustvortrag vor Verwendung", "passiv"),
        Konto("3095", "Rückstellungen für Abschluss- und Prüfungskosten", "passiv"),
        # Verbindlichkeiten
        Konto("3250", "Erhaltene Anzahlungen auf Bestellungen", "passiv"),
        Konto("3300", "Verbindlichkeiten aus Lieferungen und Leistungen", "passiv"),
        Konto("3500", "Sonstige Verbindlichkeiten", "passiv"),
        Konto("3720", "Verbindlichkeiten aus Lohn und Gehalt", "passiv"),
        Konto("3730", "Verbindlichkeiten aus Lohn- und Kirchensteuer", "passiv"),
        Konto("3740", "Verbindlichkeiten im Rahmen der sozialen Sicherheit", "passiv"),
        Konto("3801", "Umsatzsteuer 7 %", "steuer"),
        Konto("3802", "Umsatzsteuer aus innergemeinschaftlichem Erwerb", "steuer"),
        Konto("3804", "Umsatzsteuer aus innergemeinschaftlichem Erwerb 19 %", "steuer"),
        Konto("3806", "Umsatzsteuer 19 %", "steuer"),
        Konto("3820", "Umsatzsteuer-Vorauszahlungen", "steuer"),
        Konto("3830", "Umsatzsteuer-Vorauszahlungen 1/11", "steuer"),
        Konto("3835", "Umsatzsteuer nach § 13b UStG", "steuer"),
        Konto("3837", "Umsatzsteuer nach § 13b UStG 19 %", "steuer"),
        # Erlöse
        Konto("4100", "Steuerfreie Umsätze § 4 Nr. 8 ff. UStG", "ertrag"),
        Konto("4120", "Steuerfreie Umsätze § 4 Nr. 1a UStG (Ausfuhr)", "ertrag"),
        Konto("4125", "Steuerfreie innergemeinschaftliche Lieferungen § 4 Nr. 1b UStG", "ertrag"),
        Konto("4300", "Erlöse 7 % USt", "ertrag"),
        Konto("4336", "Erlöse aus im anderen EU-Land steuerpflichtigen sonstigen Leistungen "
                      "(Leistungsempfänger schuldet die USt)", "ertrag"),
        Konto("4338", "Erlöse aus im Drittland steuerbaren Leistungen", "ertrag"),
        Konto("4400", "Erlöse 19 % USt", "ertrag"),
        Konto("4730", "Gewährte Skonti", "ertrag"),
        Konto("4731", "Gewährte Skonti 7 % USt", "ertrag"),
        Konto("4736", "Gewährte Skonti 19 % USt", "ertrag"),
        Konto("4840", "Erträge aus Kursdifferenzen", "ertrag"),
        # Material/Waren
        Konto("5300", "Wareneingang 7 % Vorsteuer", "aufwand"),
        Konto("5400", "Wareneingang 19 % Vorsteuer", "aufwand"),
        Konto("5425", "Innergemeinschaftlicher Erwerb 19 % Vorsteuer und 19 % Umsatzsteuer", "aufwand"),
        Konto("5730", "Erhaltene Skonti", "aufwand"),
        Konto("5731", "Erhaltene Skonti 7 % Vorsteuer", "aufwand"),
        Konto("5736", "Erhaltene Skonti 19 % Vorsteuer", "aufwand"),
        Konto("5920", "Bauleistungen eines im Inland ansässigen Unternehmers (§ 13b UStG)", "aufwand"),
        Konto("5925", "Leistungen eines im Ausland ansässigen Unternehmers 19 % Vorsteuer und 19 % Umsatzsteuer",
              "aufwand"),
        # Personal (Lohnbuchungen)
        Konto("6020", "Gehälter", "aufwand"),
        Konto("6024", "Geschäftsführergehälter der GmbH-Gesellschafter", "aufwand"),
        Konto("6035", "Löhne für Minijobs", "aufwand"),
        Konto("6040", "Pauschale Steuer für Aushilfen", "aufwand"),
        Konto("6110", "Gesetzliche soziale Aufwendungen", "aufwand"),
        Konto("6130", "Freiwillige soziale Aufwendungen, lohnsteuerfrei", "aufwand"),
        # Sonstige betriebliche Aufwendungen
        Konto("6300", "Sonstige betriebliche Aufwendungen", "aufwand"),
        Konto("6310", "Miete (unbewegliche Wirtschaftsgüter)", "aufwand"),
        Konto("6325", "Gas, Strom, Wasser", "aufwand"),
        Konto("6400", "Versicherungen", "aufwand"),
        Konto("6420", "Beiträge", "aufwand"),
        Konto("6530", "Laufende Kfz-Betriebskosten", "aufwand"),
        Konto("6600", "Werbekosten", "aufwand"),
        Konto("6640", "Bewirtungskosten", "aufwand"),
        Konto("6650", "Reisekosten Arbeitnehmer", "aufwand"),
        Konto("6805", "Telefon", "aufwand"),
        Konto("6810", "Telefax und Internetkosten", "aufwand"),
        Konto("6815", "Bürobedarf", "aufwand"),
        Konto("6820", "Zeitschriften, Bücher", "aufwand"),
        Konto("6825", "Rechts- und Beratungskosten", "aufwand"),
        Konto("6830", "Buchführungskosten", "aufwand"),
        Konto("6837", "Aufwendungen für die zeitlich befristete Überlassung von Rechten (Lizenzen)", "aufwand"),
        Konto("6855", "Nebenkosten des Geldverkehrs", "aufwand"),
        Konto("6880", "Aufwendungen aus Kursdifferenzen", "aufwand"),
    ]
}


@dataclass(frozen=True)
class Steuerschluessel:
    code: str
    name: str
    satz: int  # Prozent
    steuerkonto: str
    seite: str  # "soll" = Vorsteuer (auf dem Soll-Konto), "haben" = Umsatzsteuer (auf dem Haben-Konto),
                # "rc" = Reverse-Charge: Rechnung ohne USt, Vorsteuer (steuerkonto) UND Umsatzsteuer (ust_konto)
    ust_konto: str = ""   # nur bei "rc": Konto der selbst geschuldeten Umsatzsteuer
    kz: str = ""          # UStVA-Kennzahl der Bemessungsgrundlage
    kz_vorsteuer: str = ""  # UStVA-Kennzahl der Vorsteuer


# Übliche Buchungsschlüssel (BU-Schlüssel) der Finanzbuchhaltung, Nummern wie in DATEV.
# ANNAHME: Bei § 13b gehört der Nettobetrag in Kz 46 (sonstige Leistung aus einem anderen EU-Land),
# sonst (Drittland, Bauleistungen u. a.) in Kz 84. Das entscheidet buchhaltung.rc_kennzahl().
STEUERSCHLUESSEL: dict[str, Steuerschluessel] = {
    "": Steuerschluessel("", "ohne Steuer", 0, "", ""),
    "9": Steuerschluessel("9", "19 % Vorsteuer", 19, "1406", "soll", kz_vorsteuer="66"),
    "8": Steuerschluessel("8", "7 % Vorsteuer", 7, "1401", "soll", kz_vorsteuer="66"),
    "3": Steuerschluessel("3", "19 % Umsatzsteuer", 19, "3806", "haben", kz="81"),
    "2": Steuerschluessel("2", "7 % Umsatzsteuer", 7, "3801", "haben", kz="86"),
    "94": Steuerschluessel("94", "§ 13b Reverse-Charge 19 % (Vorsteuer und Umsatzsteuer)", 19, "1407", "rc",
                           "3837", kz="46", kz_vorsteuer="67"),
    "91": Steuerschluessel("91", "§ 13b Reverse-Charge 7 % (Vorsteuer und Umsatzsteuer)", 7, "1408", "rc",
                           "3835", kz="46", kz_vorsteuer="67"),
    "19": Steuerschluessel("19", "Innergemeinschaftlicher Erwerb 19 % (Vorsteuer und Umsatzsteuer)", 19, "1404",
                           "rc", "3804", kz="89", kz_vorsteuer="61"),
    "18": Steuerschluessel("18", "Innergemeinschaftlicher Erwerb 7 % (Vorsteuer und Umsatzsteuer)", 7, "1402",
                           "rc", "3802", kz="93", kz_vorsteuer="61"),
}

# Erlöskonten ohne deutsche Umsatzsteuer -> UStVA-Kennzahl (Bemessungsgrundlage).
KZ_FUER_KONTO: dict[str, str] = {
    "4125": "41",   # steuerfreie innergemeinschaftliche Lieferung (auch Zusammenfassende Meldung)
    "4120": "43",   # Ausfuhrlieferung ins Drittland
    "4100": "48",   # steuerfreie Umsätze ohne Vorsteuerabzug (z. B. Vermietung)
    "4336": "21",   # sonstige Leistung an Unternehmer in anderen EU-Ländern (auch Zusammenfassende Meldung)
    "4338": "45",   # übrige nicht steuerbare Umsätze (Drittland)
}

# Konten -> Kennzahl. Gilt nur für Zeilen ohne gespeicherte Kennzahl (vor dieser Version gebucht).
KZ_ALT: dict[str, str] = {"4400": "81", "3806": "81", "4300": "86", "3801": "86", "1406": "66", "1401": "66",
                          "1402": "61", "1404": "61", "1407": "67", "1408": "67", "3835": "46", "3837": "46",
                          "3802": "93", "3804": "89", **KZ_FUER_KONTO}


def konto_name(nr: str) -> str:
    k = KONTEN.get(nr)
    return k.name if k else "unbekanntes Konto"
