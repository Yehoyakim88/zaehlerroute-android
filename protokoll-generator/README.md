# Zählerjagd Protokollgenerator

Ein schlankes Programm für den Mac (läuft auch unter Windows und Linux). Es ist ein Ableger der Zählerjagd-App und kann nur drei Dinge:

1. **Ein Ableseprotokoll (PDF) einlesen.** Der Inhalt landet in einem Textfeld, in dem du ihn ergänzen und korrigieren kannst, vor allem die Tabelle „Häuser im Einzelnen“.
2. **Daraus wieder ein PDF-Protokoll erzeugen.** Dateiname und Speicherort legst du beim Export selbst fest.
3. **Anmerkungen zu einzelnen Häusern.** Im PDF bekommen diese Häuser in der Tabelle die Markierung `*1)`, `*2)` … Die Texte stehen im Abschnitt **„Anmerkungen“** ganz am Schluss.

## Installation (einmalig)
1. Python 3.10 oder neuer von https://www.python.org/downloads/macos/ installieren. Tkinter ist dabei schon enthalten.
2. Im Finder unter `Programme → Python 3.x` doppelt auf **„Install Certificates.command“** klicken. Das ist nur nötig, wenn du fremde PDFs mit Claude auslesen willst.
3. ZIP entpacken, zum Beispiel nach „Dokumente“.

## Starten
- Doppelklick auf **`Starten.command`**. Beim ersten Mal installiert es das Paket `reportlab` für die PDF-Erzeugung.
- Erscheint eine Sicherheitswarnung: Rechtsklick auf die Datei → „Öffnen“.
- Oder im Terminal: `python3 protokollgenerator.py`

## Bedienung
**📂 PDF einlesen …** (⌘O)
- PDFs, die der Protokollgenerator selbst erzeugt hat, werden **ohne Internet und verlustfrei** gelesen, denn der Originaltext steckt im PDF.
- Andere Protokolle, zum Beispiel aus der Android- oder iPad-App, liest **Claude** aus. Dafür brauchst du unter ⚙ Einstellungen einen Claude-API-Schlüssel; das kostet je PDF wenige Cent. Prüfe die Werte danach kurz.
- **Beweisfotos** aus einem Original-PDF werden nicht übernommen.

**Text bearbeiten**
Je Haus gibt es eine Zeile:
```
  Nr | Straße und Hausnummer | Status | Uhrzeit | Anmerkung
  4 | Reiherstraße 7, 50668 Köln | Nicht abgelesen – Zähler ausgebaut | 09:41 | Hausmeister bestätigt Ausbau
```
- Erlaubte Status: `Erledigt`, `SAK hinterlegt`, `Terminkarte hinterlegt`, `Nicht abgelesen – Grund`, `Offen`.
- Zeilen kannst du ändern, löschen oder neu hinzufügen.
- Diese Teile berechnet das PDF aus der Tabelle neu: die Zahlen im „Ergebnis“, die „Übersicht je Straße“, „Nicht abgelesen – Gründe“ und die Kachel „Bearbeitet“. Alle anderen Abschnitte (Arbeitszeit, Wegstrecken, Kosten, Bemerkungen …) kommen so ins PDF, wie sie im Text stehen.
- Überschriften in GROSSBUCHSTABEN beginnen einen neuen Abschnitt. Zeilen im Format `Bezeichnung: Wert` werden zur Tabelle.
- Der Text wird automatisch gespeichert und ist beim nächsten Start wieder da. Rückgängig geht mit ⌘Z.

**✎ Anmerkung …** (⌘K)
- Haus auswählen, Text eingeben, „Speichern“. Steht der Cursor auf einer Hauszeile, ist dieses Haus schon ausgewählt.
- Du kannst den Text auch direkt in die letzte Spalte der Zeile schreiben.
- Zeilen mit Anmerkung sind im Textfeld orange hinterlegt.
- Die Nummern `*1)`, `*2)` … vergibt das Programm automatisch, von oben nach unten.
- Allgemeine Anmerkungen ohne Bezug zu einem Haus schreibst du in einen eigenen Abschnitt `ANMERKUNGEN`. Sie erscheinen im PDF unter den nummerierten Anmerkungen.

**✓ Prüfen** sucht unbekannte Status, „Nicht abgelesen“ ohne Grund, seltsame Uhrzeiten und doppelte Nummern.

**📄 PDF exportieren …** (⌘E)
- Prüft den Text und fragt dann nach **Speicherort und Dateiname**.
- Vorschlag für den Namen: `Ableseprotokoll_JJJJ-MM-TT.pdf`, mit dem Datum aus dem Protokoll.
- Das Programm merkt sich den zuletzt gewählten Ordner.
- Mit „PDF nach dem Export öffnen“ öffnet sich das PDF direkt in Vorschau.

**Vorlage** fügt ein Beispielprotokoll ein, wenn du ohne PDF anfangen willst.

## Dateien
- `protokollgenerator.py`: Oberfläche
- `pg_core.py`: Einlesen, Text auswerten, PDF erzeugen
- Einstellungen und automatisch gespeicherter Text liegen in `~/.zaehlerjagd-protokollgenerator/`
