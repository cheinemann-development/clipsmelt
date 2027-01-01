# ClipSmelt Studio · Umsetzung P0 bis P7

Stand 01.01.2027 · Ausgangspunkt `bb0b72e` · Ausgangsmessung 123 Tests bestanden, keine vorbestehenden Fehler

Der Ausgangsstand war weiter als der Referenzcommit `4c045cd` des Auftrags. Befundliste, Szenenkopie, Korrektur ohne Whisper, Terminplanung, Nachweise und Kampagnenvergleich gab es bereits. Diese Umsetzung baut darauf auf.

## Stand je Paket

| Paket | Umgesetzt | Module | Tests |
|---|---|---|---|
| P0 Grundlage | SQLite als einzige führende Speicherung, versioniertes Schema, einmalige Übernahme von `state.json` mit Sicherung, Quellen mit Prüfsumme, befristete Projektkopie oder erneute Auswahl, Schritte mit Dauer und Fehlerklasse, Pause und Abbruch, nur eine Instanz | `store`, `sources`, `work`, `history` | `test_store`, `test_journey` |
| P1 KI und Kosten | OpenAI über die Responses API, Einzelbilder, zweite Tonerkennung, Auswahl je Aufgabe, getrennte Freigaben, Schlüssel im geschützten Speicher, Reservierung und Verrechnung in Mikro-USD, Wiederverwendung | `providers`, `ai`, `costs` | `test_cloud` |
| P2 Briefings | Beide Fundstellen bei Widersprüchen, Herkunft je Regel, Sperrbegriffe, Personen, Aliasse, Quell- und Referenzlink, Profilrevisionen mit Wirkung, Kampagnen von Hand | `briefing`, `evidence`, `fit` | `test_plan`, `test_briefing` |
| P3 Redaktion | Stabile Wort- und Segment-IDs, Bewertung mit Umfeld, serverseitig geprüfte Schnittvorschläge, Schnittliste je Fassung, neuer Anfang und Ende ohne Whisper, Belegprüfung für Zahlen und Einschränkungen | `cutlist`, `claims` | `test_plan`, `test_journey` |
| P4 Bild, Ton, Text | Getrennte Markennamen, Aliasse, Rücknahme einzeln und gesammelt, gelieferte Untertitel unverändert, unterschiedliche Schwellen für Zoombeginn und -ende, Überdeckung von Elementen, Hilfslinien, Pegel der Ansage | `polish`, `rework`, `speaker`, `layout`, `quality` | `test_plan`, `test_finish`, `test_vision` |
| P5 Prüfung | Vollständige Dekodierung, gleichzeitiger Beginn von Bild und Ton, Nahaufnahmen mit 5 Bildern je Sekunde, falsche Marke im Bild, strukturierte Befunde, Abdeckung, höchstens zwei Korrekturrunden, Fassungen mit Rückkehr | `quality`, `seen`, `ocr`, `findings`, `repair` | `test_plan`, `test_journey` |
| P6 Veröffentlichung | Dauerhafte Absicht vor jedem Upload, eindeutiger Schlüssel gegen Doppelungen, Freigabe an Datei, Texte, Pflichtangaben, Profil, Kanal, Zeit und Weg gebunden, Stopp je Kampagne, Probelauf | `store`, `app`, `flow` | `test_store`, `test_vision` |
| P7 Oberfläche | KI & Kosten, Budget, Kosten je Schritt und Stapel, Fassungen, Vergleich nach Einstieg, Dauer, Thema und Schnitt mit Stichprobengröße | `static`, `insight`, `ledger` | Browserprüfung unten |

## Entscheidungen

- **Eine Datenbank statt zweier Wahrheiten.** Aufträge, Einstellungen und Profile liegen als Dokumente in `studio.sqlite3`. Absichten, Freigaben, Kosten und Fassungen haben eigene Tabellen mit eindeutigen Schlüsseln.
- **Zeiten kommen immer von Whisper.** `gpt-transcribe` liefert keine Wortzeiten. Das einzige Modell damit, `whisper-1`, endet laut Dokumentation am 26.02.2027.
- **Kampagnen von Hand.** Die Schnittstelle von Content Rewards listet beigetretene und eingeladene Kampagnen gemeinsam. Suche und Beitritt bietet sie nicht an.
- **Regelbetrieb nur als Probelauf.** Die Sperre ist `Flow.unattended` im Code. Es gibt bewusst keinen Schalter in der Oberfläche.
- **Offline-Lesung von „keine KI-Dienste"** schaltet die Cloud für das Profil vorsichtshalber ab.

## Geprüft

- Durchlauf ohne Netzwerk: Jeder Verbindungsaufbau lässt den Test scheitern, auch im Demo-Modus
- Simulierter Cloud-Durchlauf mit Bewertung, Texten, Bildern, Kosten und Wiederverwendung
- Echte FFmpeg-Exporte mit Bild, Ton und eingebrannten Untertiteln, beschädigte und abgeschnittene Dateien werden erkannt
- Referenzfall 20VC mit nachgestelltem Transkript, Testbild und Testton
- Kosten- und Lasttest: 1,3704 und 3,3888 USD je Stapel, 56,112 und 116,664 USD im Monat
- Oberfläche in Chromium bei 1280 und 390 Pixeln: alle Ansichten, Limit, Schlüssel, Cloud-Freigabe, Kampagne von Hand, Anhalten, Einzelbild, Rücknahme einer Korrektur, Navigation per Tastatur. Keine Konsolenfehler, kein seitlicher Überlauf

## Offen

- Kein Aufruf gegen OpenAI, YouTube oder Content Rewards mit echten Konten
- Launcher, DPAPI, Windows-Stimme, Dateidialoge und Laufwerkswechsel, siehe „Abnahme unter Windows" in `WINDOWS.md`
- Die offiziellen OpenAI-Seiten waren aus der Session nicht erreichbar. Format, Preise und Bildtokens stammen aus dem Abzug dieser Seiten in Context7. Die Fehlercodes vor dem ersten bezahlten Test abgleichen
- Sprecherzoom, Nahaufnahmeprüfung und Pegel sind nicht an echten Gesprächen abgestimmt
- Die Textbreite der Untertitel wird beim Setzen geschätzt. Ob sie lesbar ist, prüft erst die Texterkennung am fertigen Bild
- Die fertige Tonspur wird technisch geprüft und inhaltlich mit dem ursprünglichen Transkript verglichen. Eine zweite Erkennung gibt es nur für gemeldete Stellen
- Der Anthropic-Anschluss ist vorbereitet, aber laut Auftrag nicht produktiv

## Nächster Schritt

Unter Windows starten und die Tabelle „Abnahme unter Windows" abarbeiten. Danach ein Test mit eigenem Schlüssel und einem Limit von 1 USD.
