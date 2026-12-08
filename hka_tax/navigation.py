"""Seitenleiste (Hauptmenü) und gemeinsamer Zeitraum für alle Seiten.

Das Menü steht hier zentral und ist nach dem Ablauf im Monat gegliedert.
Ein Eintrag erscheint nur, wenn es die Seite im Programm wirklich gibt (Route vorhanden).
So können künftige Funktionen schon eingetragen sein; sie tauchen auf, sobald sie eingebaut sind,
und leere Gruppen bleiben unsichtbar.

Neue Seite: Eintrag (Schlüssel, URL, Name) in die passende Gruppe schreiben. Der Schlüssel ist
derselbe Wert, den die Route als ``aktiv`` an die Vorlage gibt.
"""

import re
import sqlite3
from dataclasses import dataclass, field
from datetime import date

START = ("uebersicht", "/", "Übersicht")

# (Gruppe, standardmäßig aufgeklappt, Einträge)
GRUPPEN: list[tuple[str, bool, list[tuple[str, str, str]]]] = [
    ("Laufende Buchhaltung", True, [
        ("beleg", "/belege/neu", "Belege hochladen"),
        ("pruefen", "/pruefen", "Prüfen & freigeben"),
        ("bank", "/bank", "Bank & Ausziffern"),
        ("opos", "/opos", "Offene Posten"),
        ("journal", "/journal", "Journal"),
    ]),
    ("Monatsabschluss", True, [
        ("ustva", "/ustva", "Umsatzsteuervoranmeldung"),
        ("zm", "/zm", "Zusammenfassende Meldung"),
        ("festschreibung", "/festschreibung", "Festschreibung"),
    ]),
    ("Lohn", True, [
        ("lohn", "/lohn", "Lohnabrechnung"),
        ("mitarbeiter", "/lohn/mitarbeiter", "Mitarbeiter"),
        ("lohnabgaben", "/lohn/abgaben", "Lohnsteuer & SV"),
    ]),
    ("Jahresabschluss", False, [
        ("bilanz", "/jahresabschluss/bilanz", "Bilanz"),
        ("guv", "/jahresabschluss/guv", "Gewinn- und Verlustrechnung"),
    ]),
    ("Steuerrecht", False, [
        ("steuer_journal", "/steuerrecht", "Steuer-Journal & Überleitung"),
        ("steuer_erfassen", "/steuerrecht/erfassen", "Steuerbuchung erfassen"),
        ("steuer_chat", "/steuerrecht/chat", "Steuer-Chat"),
    ]),
]

# Selten gebraucht: unten in der Seitenleiste, ohne Überschrift.
UNTEN: list[tuple[str, str, str]] = [
    ("konten", "/konten", "Konten"),
    ("einstellungen", "/einstellungen", "Einstellungen"),
    ("schnittstelle", "/schnittstelle", "Schnittstelle"),
]

MONATE = ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August",
          "September", "Oktober", "November", "Dezember"]

COOKIE = "hka_zeitraum"


@dataclass
class Menue:
    gruppen: list[tuple[str, bool, list[tuple[str, str, str]]]] = field(default_factory=list)
    unten: list[tuple[str, str, str]] = field(default_factory=list)

    def finde(self, aktiv: str) -> tuple[str, str] | None:
        """(Gruppe, Seitenname) zum aktiven Schlüssel, für die Anzeige „Wo bin ich?“."""
        if aktiv == START[0]:
            return ("", START[2])
        for gruppe, _, eintraege in self.gruppen:
            for key, _, name in eintraege:
                if key == aktiv:
                    return (gruppe, name)
        for key, _, name in self.unten:
            if key == aktiv:
                return ("", name)
        return None


def menue_bauen(vorhandene_pfade: set[str]) -> Menue:
    """Nur Einträge, deren Seite es gibt; leere Gruppen fallen weg."""
    m = Menue()
    for gruppe, offen, eintraege in GRUPPEN:
        da = [e for e in eintraege if e[1] in vorhandene_pfade]
        if da:
            m.gruppen.append((gruppe, offen, da))
    m.unten = [e for e in UNTEN if e[1] in vorhandene_pfade]
    return m


# ---------- Zeitraum ----------

def gueltig(monat: str | None) -> bool:
    return bool(monat) and re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", monat) is not None


def vormonat(heute: date | None = None) -> str:
    heute = heute or date.today()
    return f"{heute.year - 1}-12" if heute.month == 1 else f"{heute.year}-{heute.month - 1:02d}"


def standard_monat(con: sqlite3.Connection, heute: date | None = None) -> str:
    """Ohne Auswahl: der Vormonat, denn der wird im Monatsablauf gerade abgeschlossen.

    Gibt es im Vormonat noch gar keine Belege, aber im laufenden Monat, dann der laufende Monat.
    """
    heute = heute or date.today()
    vm, akt = vormonat(heute), f"{heute:%Y-%m}"
    anzahl = dict(con.execute(
        "SELECT substr(datum, 1, 7), COUNT(*) FROM belege WHERE substr(datum, 1, 7) IN (?, ?) GROUP BY 1",
        (vm, akt)).fetchall())
    if not anzahl.get(vm) and anzahl.get(akt):
        return akt
    return vm


def monat_name(ym: str) -> str:
    return f"{MONATE[int(ym[5:7]) - 1]} {ym[:4]}"


def monat_auswahl(con: sqlite3.Connection, gewaehlt: str, heute: date | None = None) -> list[str]:
    """Monate für die Auswahl oben: die letzten 24 Monate plus alle Monate mit Belegen, neueste zuerst."""
    heute = heute or date.today()
    monate = set()
    j, m = heute.year, heute.month
    for _ in range(24):
        monate.add(f"{j}-{m:02d}")
        j, m = (j - 1, 12) if m == 1 else (j, m - 1)
    monate.update(r[0] for r in con.execute("SELECT DISTINCT substr(datum, 1, 7) FROM belege"))
    monate.add(gewaehlt)
    return sorted((x for x in monate if gueltig(x)), reverse=True)


def naechster_monat(ym: str) -> str:
    j, m = int(ym[:4]), int(ym[5:7])
    return f"{j + 1}-01" if m == 12 else f"{j}-{m + 1:02d}"
