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
        Konto("1401", "Abziehbare Vorsteuer 7 %", "steuer"),
        Konto("1406", "Abziehbare Vorsteuer 19 %", "steuer"),
        Konto("1600", "Kasse", "aktiv"),
        Konto("1800", "Bank", "aktiv"),
        # Eigenkapital, Rückstellungen
        Konto("2900", "Gezeichnetes Kapital", "passiv"),
        Konto("2970", "Gewinnvortrag vor Verwendung", "passiv"),
        Konto("2978", "Verlustvortrag vor Verwendung", "passiv"),
        Konto("3095", "Rückstellungen für Abschluss- und Prüfungskosten", "passiv"),
        # Verbindlichkeiten
        Konto("3300", "Verbindlichkeiten aus Lieferungen und Leistungen", "passiv"),
        Konto("3500", "Sonstige Verbindlichkeiten", "passiv"),
        Konto("3720", "Verbindlichkeiten aus Lohn und Gehalt", "passiv"),
        Konto("3730", "Verbindlichkeiten aus Lohn- und Kirchensteuer", "passiv"),
        Konto("3740", "Verbindlichkeiten im Rahmen der sozialen Sicherheit", "passiv"),
        Konto("3801", "Umsatzsteuer 7 %", "steuer"),
        Konto("3806", "Umsatzsteuer 19 %", "steuer"),
        # Erlöse
        Konto("4300", "Erlöse 7 % USt", "ertrag"),
        Konto("4400", "Erlöse 19 % USt", "ertrag"),
        Konto("4730", "Gewährte Skonti", "ertrag"),
        Konto("4731", "Gewährte Skonti 7 % USt", "ertrag"),
        Konto("4736", "Gewährte Skonti 19 % USt", "ertrag"),
        # Material/Waren
        Konto("5300", "Wareneingang 7 % Vorsteuer", "aufwand"),
        Konto("5400", "Wareneingang 19 % Vorsteuer", "aufwand"),
        Konto("5730", "Erhaltene Skonti", "aufwand"),
        Konto("5731", "Erhaltene Skonti 7 % Vorsteuer", "aufwand"),
        Konto("5736", "Erhaltene Skonti 19 % Vorsteuer", "aufwand"),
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
    ]
}


@dataclass(frozen=True)
class Steuerschluessel:
    code: str
    name: str
    satz: int  # Prozent
    steuerkonto: str
    seite: str  # "soll" = Vorsteuer (auf dem Soll-Konto), "haben" = Umsatzsteuer (auf dem Haben-Konto)


# Übliche Buchungsschlüssel (BU-Schlüssel) der Finanzbuchhaltung.
STEUERSCHLUESSEL: dict[str, Steuerschluessel] = {
    "": Steuerschluessel("", "ohne Steuer", 0, "", ""),
    "9": Steuerschluessel("9", "19 % Vorsteuer", 19, "1406", "soll"),
    "8": Steuerschluessel("8", "7 % Vorsteuer", 7, "1401", "soll"),
    "3": Steuerschluessel("3", "19 % Umsatzsteuer", 19, "3806", "haben"),
    "2": Steuerschluessel("2", "7 % Umsatzsteuer", 7, "3801", "haben"),
}


def konto_name(nr: str) -> str:
    k = KONTEN.get(nr)
    return k.name if k else "unbekanntes Konto"
