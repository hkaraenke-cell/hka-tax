# HKA Tax

Einfache Buchhaltung für eine GmbH (Kontenrahmen **SKR04**), einfach und übersichtlich.

**Stand: erste Version.** Belege erfassen → Programm schlägt Buchungssatz vor → du prüfst und gibst frei → Buchung steht im Journal.

## Starten

Voraussetzung: Python 3.11 oder neuer.

```bash
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python -m hka_tax
```

Der Browser öffnet sich auf http://127.0.0.1:8000. Auf der Übersicht gibt es „Beispielbelege laden“ zum Ausprobieren.
Die Daten liegen in `daten/hka_tax.db` (eine SQLite-Datei), hochgeladene Belege in `daten/belege/`.
Für eine leere Testdatenbank: `HKA_TAX_DB=daten/test.db python -m hka_tax`.

## Was die Version kann

- **Belege hochladen** (Startseite „Belege hochladen“): Rechnungen in die Upload-Fläche ziehen, auch mehrere auf einmal. Das Programm liest Datum, Rechnungsnummer, Lieferant, Brutto/Netto, USt-Satz, USt-IdNr. und Bezahlstatus aus und legt die Vorschläge direkt unter „Prüfen & freigeben“ ab.
  - Fehlt etwas (z. B. bei Scans), fragt das Programm nur die fehlenden Angaben nach, mit dem Beleg daneben.
  - Unter „Prüfen & freigeben“ lassen sich die Belegdaten vor der Freigabe korrigieren („Belegdaten korrigieren“).
  - Bekannte Lieferanten aus früheren Belegen werden bevorzugt wiedererkannt.
  - Prüfhinweise: Netto + Steuer ≠ Brutto, mehrere Steuersätze, Reverse-Charge, ausländische USt-IdNr., möglicher Doppelbeleg.
  - Der USt-Satz vom Beleg korrigiert den Steuerschlüssel im Vorschlag (z. B. Hotel mit 19 % statt 7 %).
  - Ohne KI läuft alles lokal, keine Daten verlassen den Rechner. Mit KI siehe unten.
- **Beleg von Hand erfassen** (für Belege ohne Datei): Eingangs- oder Ausgangsrechnung, Bruttobetrag, Bezahlung (offen, Bank, Kasse), optional PDF/Foto.
- **Buchungsvorschlag**: Soll, Haben, Steuerschlüssel und Buchungstext, mit Begründung und Sicherheit.
  - Stichwort-Regeln (Telekom → 6805 Telefon, Aral → 6530 Kfz, Hotel → 6650 mit 7 % …)
  - **Lernt aus Freigaben**: Was du für einen Lieferanten freigibst, wird beim nächsten Beleg vorgeschlagen.
  - Hinweise bei Sonderfällen (Reverse-Charge bei ausländischen Anbietern, Bewirtung 70 %, Miete ohne USt).
- **Prüfen & freigeben**: Konten/Steuer direkt ändern, Vorschau der Buchungszeilen (Netto, Vorsteuer/USt, Brutto), einzeln oder gesammelt freigeben, ablehnen.
- **Bank**: Kontoauszug als CSV (gängige deutsche Banken) oder CAMT.053/XML einlesen, standardmäßig nur der Vormonat.
  - **Ausziffern**: Zahlungen werden offenen Rechnungen zugeordnet (Betrag, Rechnungsnummer im Verwendungszweck, Name) und als Ausgleich vorgeschlagen, z. B. 3300 an 1800.
  - Schon als „per Bank bezahlt“ erfasste Belege werden erkannt und nicht doppelt gebucht.
  - Alle übrigen Umsätze werden als normale Buchung vorgeschlagen (z. B. Kontoführung → 6855).
  - Doppelter Import derselben Datei wird erkannt. Ein Beispiel-Kontoauszug liegt auf der Bank-Seite.
- **Journal**: festgeschriebene Buchungen, CSV-Export.
- **Übersicht**: offene Vorschläge, gebuchte Vor- und Umsatzsteuer, vorläufige Zahllast.

## Schnittstelle für spätere Anbindungen (z. B. Langdock)

Unter **Allgemein › Schnittstelle**. Standardmäßig **aus**: Dann gibt das Programm über diesen Weg nichts heraus.
Eingeschaltet ist sie nur auf diesem Rechner erreichbar (`http://127.0.0.1:8000/api/v1`). Für Langdock in der Cloud braucht es später zusätzlich einen gesicherten Tunnel oder Server; das ist bewusst noch nicht eingebaut.

- Anmeldung mit Zugangsschlüssel (`Authorization: Bearer hka_…`), gespeichert in `daten/schnittstelle.json`.
- Rechte einzeln schaltbar: Belege einreichen, Daten lesen, Vorschläge bearbeiten/ablehnen, Vorschläge freigeben (standardmäßig aus).
- Jede Anfrage steht im Protokoll auf der Seite.
- Beschreibung im OpenAPI-Format: `/api/v1/openapi.json` (zum Einrichten einer Integration).

| Anfrage | Zweck |
|---|---|
| `GET /status` | Verbindung prüfen |
| `POST /belege/datei` | Beleg (PDF/Foto) einreichen, wird wie beim Upload ausgelesen |
| `POST /belege` | Beleg aus Daten anlegen (JSON), optional mit hochgeladener Datei |
| `GET /vorschlaege` | offene Buchungsvorschläge |
| `PATCH /vorschlaege/{id}` | Konten, Steuerschlüssel, Text ändern |
| `POST /vorschlaege/{id}/ablehnen` · `/freigeben` | ablehnen bzw. ins Journal schreiben |
| `GET /buchungen` | Journal (Filter konto, von, bis) |
| `GET /ustva` · `/bwa` · `/offene-posten` · `/konten` | Auswertungen |

## KI-Auslesen mit Claude (optional)

Unter **Allgemein › Einstellungen** einen API-Schlüssel von Anthropic eintragen. Dann:

- Belege (PDF und Fotos, auch Scans) werden von Claude gelesen: Lieferant, Datum, Rechnungsnr., Netto/Steuer je Steuersatz, USt-IdNr., Reverse-Charge, Eingangs- oder Ausgangsrechnung, bezahlt oder offen.
- Claude schlägt das **SKR04-Konto mit Begründung** vor. Was du für einen Lieferanten schon einmal freigegeben hast, hat Vorrang; weicht die KI davon ab, steht das als Hinweis dabei.
- Beim Bankimport ordnet Claude Umsätze ohne Treffer zu: Hinweis bei Skonto/Teilzahlung zu einer offenen Rechnung, sonst ein Kontovorschlag (z. B. Bankgebühren).
- Jeder Beleg geht nur einmal an die KI, das Ergebnis liegt neben der Datei (`daten/belege/<datei>.ki.json`).
- Fällt die KI aus (kein Internet, kein Guthaben, falscher Schlüssel), liest das Programm wie bisher regelbasiert.
- Gebucht wird weiterhin erst nach deiner Freigabe.

Schlüssel anlegen: auf console.anthropic.com ein Konto anlegen, unter *Billing* Guthaben aufladen, unter *API Keys* einen Schlüssel erzeugen und in die Einstellungsseite kopieren. Er wird nur lokal in `daten/ki.json` gespeichert (der Ordner `daten/` ist von Git ausgenommen).

Kosten: grob 3–6 Cent je Beleg mit Claude Opus 5.5 (Standard), etwa die Hälfte mit Sonnet 5.5, unter 1 Cent mit Haiku 5.5. Die Einstellungsseite zeigt eine Schätzung des bisherigen Verbrauchs.
Datenschutz: Die Belegdatei bzw. die Bankumsätze werden dafür an Anthropic übertragen.

## Lohn (erste Version, bitte von einem Lohnprofi prüfen lassen)

Menü-Gruppe **Lohn**:

- **Mitarbeiter**: Stammdaten (Steuerklasse, Kinderfreibeträge, Kirchensteuer, Krankenkasse und Zusatzbeitrag, Bruttogehalt). Arten: sozialversicherungspflichtig, Minijob (bis 603 €), Gesellschafter-Geschäftsführer (SV-frei, private oder freiwillige KV mit steuerfreiem Zuschuss).
- **Lohnabrechnung**: Monat wählen, Vorschau prüfen, abrechnen. Je Mitarbeiter entsteht eine Lohnabrechnung als PDF (hängt als Beleg an der Buchung) und eine Lohnbuchung nach SKR04 unter „Prüfen & freigeben“ (6020/6024/6035 an 3720/3730/3740, Arbeitgeberanteile 6110).
- **Lohnsteuer & SV-Beiträge**: Werte der Lohnsteuer-Anmeldung zum Abtippen in ELSTER (Kz 86, 42, 49, 61, 62, 83) und Beiträge je Krankenkasse bzw. Minijob-Zentrale mit Fälligkeiten.

Rechenwerte 2026: Lohnsteuer nach dem amtlichen Programmablaufplan 2026 (`hka_tax/lohnsteuer.py`), Beitragsbemessungsgrenzen KV/PV 5.812,50 € und RV/ALV 8.450 € im Monat, Insolvenzgeldumlage 0,15 %, Minijob-Grenze 603 €, Übergangsbereich bis 2.000 €.
Annahmen und Grenzen stehen oben in `hka_tax/lohn.py` (u. a. keine Einmalzahlungen, Sachbezüge, Teilmonate). Elektronische Meldungen (DEÜV, Beitragsnachweise, Lohnsteuer-Anmeldung über ELSTER) gibt es noch nicht.
## Steuerrecht (Menü-Gruppe „Steuerrecht“)

Eigenes kleines Journal für alles, was steuerlich von der Buchhaltung abweicht. Die Buchhaltung selbst bleibt unverändert.

- **Steuerbuchung erfassen**: entweder als *Hinzurechnung/Kürzung* außerhalb der Bilanz (z. B. Bußgelder, 30 % Bewirtung, Körperschaftsteuer, Investitionsabzugsbetrag) oder als *Buchungssatz Steuerbilanz* (Soll an Haben, z. B. abweichende Abschreibung, steuerlich nicht zulässige Rückstellung).
- **Aus der Buchhaltung übernehmen**: das Programm erkennt Bewirtung (6640: 30 %, 6644), nicht abziehbare Geschenke (6620) und Ertragsteuern (7600–7699) und schlägt die Hinzurechnung vor. Kommen später Buchungen dazu, wird nur die Differenz vorgeschlagen.
- **Entwurf → Buchen**: Entwürfe sind änderbar und löschbar. Gebuchtes wird nicht mehr geändert oder gelöscht, nur storniert (Gegenbuchung).
- **Überleitung**: Ergebnis laut Buchhaltung ± Steuerbilanz-Abweichungen = Steuerbilanzergebnis, + Hinzurechnungen − Kürzungen = vorläufiges zu versteuerndes Einkommen. CSV-Export.
- **Steuer-Chat** (vorerst ausgeschaltet, nur vorbereitet: `CHAT_AKTIV` in `hka_tax/steuerrecht.py`; braucht eingeschaltet zusätzlich den KI-Schlüssel): Problem beschreiben, die KI legt passende Einträge als Entwurf an oder korrigiert bestehende (bei gebuchten: Storno-Entwurf + neuer Entwurf). Gebucht wird erst mit deinem Klick. Übertragen werden die Kontensalden des Jahres und das Steuer-Journal.
- Für den Jahresabschluss (Sicht Steuerbilanz) liefert `steuerrecht.steuerbilanz_abweichungen()` die gebuchten Steuerbilanz-Buchungssätze.

Annahmen: Wirtschaftsjahr = Kalenderjahr; Verlustvortrag, Spendenhöchstbeträge und gewerbesteuerliche Hinzurechnungen rechnet das Programm nicht. Zusatzkonten in `hka_tax/steuerrecht.py` (ZUSATZKONTEN) bitte mit der Steuerberatung abgleichen.

## Fotos und eingescannte PDFs (optional)

Digitale PDF-Rechnungen werden ohne Zusatzinstallation gelesen. Für Fotos und Scans braucht es die Texterkennung Tesseract:

```bash
# macOS:   brew install tesseract tesseract-lang
# Windows: Installer von https://github.com/UB-Mannheim/tesseract/wiki
pip install pytesseract pypdfium2
```

Ohne Tesseract zeigt das Programm den Beleg trotzdem an, die Felder füllst du dann von Hand.

Optional: `HKA_TAX_FIRMA="Deine Firma GmbH"` setzen, damit der eigene Firmenname nie als Lieferant erkannt wird.

Beispielrechnungen zum Ausprobieren: `tests/beispiele/*.pdf`.

## Annahmen (bitte prüfen)

- Kontenrahmen ist ein **Auszug aus SKR04** (`hka_tax/skr04.py`). Nummern mit der Steuerberatung abgleichen.
- Übliche Steuerschlüssel (BU-Schlüssel): 9 = 19 % VSt, 8 = 7 % VSt, 3 = 19 % USt, 2 = 7 % USt.
- Ist-/Soll-Versteuerung, Reverse-Charge (§ 13b), innergemeinschaftliche Lieferungen und Bewirtungs-Aufteilung werden **noch nicht** automatisch gebucht, nur als Hinweis angezeigt.
- Bankdaten kommen vorerst per Datei-Export aus dem Online-Banking; eine direkte Bankschnittstelle (FinTS/PSD2) folgt später.
- Ausziffern nur bei exakt gleichem Betrag. Teilzahlungen und Skonto werden noch nicht automatisch erkannt.
- Freigegebene Buchungen sind unveränderlich; Storno kommt in einer späteren Version.
- Läuft lokal für eine Person, ohne Login.
- Beim Auslesen wird nur **ein** Steuersatz pro Beleg übernommen; Rechnungen mit 7 % und 19 % gemischt bitte von Hand aufteilen.
- Belegart (Eingang/Ausgang) wird nicht erkannt, Standard ist Eingangsrechnung.

## Aufbau

| Datei | Inhalt |
|---|---|
| `hka_tax/skr04.py` | Konten und Steuerschlüssel |
| `hka_tax/vorschlag.py` | Regeln für Buchungsvorschläge |
| `hka_tax/auslesen.py` | Belege auslesen (PDF-Text, optional OCR) |
| `hka_tax/ki.py` | KI-Auslesen und Bank-Zuordnung mit Claude, Einstellungen |
| `hka_tax/buchhaltung.py` | Fachlogik: Belege, Freigabe, Journalzeilen, Kennzahlen |
| `hka_tax/bank.py` | Kontoauszug einlesen (CSV, CAMT.053), offene Posten, Ausziffern |
| `hka_tax/db.py` | SQLite-Schema |
| `hka_tax/app.py` | Weboberfläche (FastAPI + Jinja) |

Tests: `pip install -r requirements-dev.txt && pytest`

## Nächste Schritte

1. UStVA monatlich/quartalsweise mit Kennzahlen (81, 86, 66 …)
2. Storno, Teilzahlungen/Skonto, Kontenpflege in der Oberfläche
3. Später: Bankschnittstelle, ELSTER, Lexware, Jahresabschluss und Bilanz
