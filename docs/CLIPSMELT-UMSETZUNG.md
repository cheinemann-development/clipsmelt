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

# Nachtrag 02.01.2027 · Automatische Suche, Feinschnitt, Abnahme

Ausgangspunkt `ec9253b` · Ausgangsmessung 290 Studio-Tests und 207 Projekttests bestanden, keine vorbestehenden Fehler

## Ursache des Abbruchs

Bei einem gewünschten Clip gab `media.prepare` nur den lokal Erstplatzierten zurück. Den breiteren Vorrat gab es nur bei Stapeln. Die Cloud bewertete deshalb genau eine Stelle. Ein einziges Nein bei `use`, `standalone` oder `faithful` beendete den Lauf mit „Das Material enthält laut Bewertung keine eigenständige Aussage“. Bei 20 Bewertungen je Antwort hätte außerdem das Ausgabelimit von 5.000 Token nicht gereicht. Die tatsächliche Begründung des historischen Laufs liegt nicht vor.

| Nachgestellter Fall | Vorher bewertet | Nachher bewertet |
|---|---|---|
| Erster unverständlich, zweiter gut, dritter hervorragend | 1 Stelle, Abbruch | 4 Stellen, der dritte gewinnt |
| Erste Runde vollständig abgelehnt, gute Stelle am Ende | 1 Stelle, Abbruch | 15 Stellen in zwei Runden, die gute gewinnt |

## Aufbau

| Modul | Aufgabe |
|---|---|
| `search` | Abschnitte, Abdeckung, Prüfung der Themenfunde, Zusammenführen, feste Regeln, Gründe. Ohne Modell und Dateien testbar |
| `selection` | Anfragen, Pakete, Runden, Budget, Bericht, Nachsuche, Übernahme von Hand |
| `cutlist` | Schema, Zulassung vor Rangfolge, Punkteraster, stabile Wahl |
| `refine` | Versioniertes Schema für Kürzungen, lokale Prüfung jeder Operation, eine Schnittliste, Entscheidungen von Hand |
| `hearing` | Stimmvergleich, Brüche in gedehnten Wörtern, harter Einsatz nach Stille, Einsatz eines Worts |
| `claims` | Zeitbezug, gezähltes Wort, Person und Ursache in Hook und Titel |
| `acceptance` | Sieben neue generische Kriterien, Farbmessung der Hervorhebung, Paketlauf |

## Entscheidungen

- **Keine neue Tabelle.** Der Suchbericht liegt als `search.json` im Auftragsordner, die Zusammenfassung am Auftrag. So bleibt der Rückweg zur vorherigen Version ohne Umbau der Datenbank möglich.
- **Neue Aufgaben starten lokal.** Eine bestehende Cloud-Freigabe für die Bewertung gilt nicht für das ganze Transkript.
- **Die technische Schneidbarkeit misst das Studio.** Ein Textmodell kann Pausen nicht hören.
- **Gewählte Zeitbereiche ändert niemand still.** Früher konnte ein Modellvorschlag Anfang und Ende innerhalb des Fensters verschieben. Jetzt ist das nur noch ein Hinweis.
- **Ein Neubeginn in anderen Worten wird nie allein gekürzt.** „Wir verkauften das Haus, wir verkauften das Auto“ hat dieselbe Form wie ein Versprecher. Lokal lässt sich das nicht unterscheiden, und dem Modell allein vertraut das Studio nicht.
- **Zu kurze Vorschläge werden abgelehnt.** Vorher wurden sie mit dem folgenden Ton auf die Mindestlänge gedehnt.

## Offen

- Kein Lauf gegen ein echtes Sprachmodell und kein Neuschnitt aus dem Original. Die Auswahlqualität ist damit nicht belegt
- Der Stimmvergleich ist an 95 Paaren aus zwei Aufnahmen mit zwei Männerstimmen abgestimmt. Er kann eine Kürzung nur verhindern, nie erlauben
- Sprecherwechsel kommen aus Bildwechseln und einem Stimmvergleich, nicht aus einer Sprechertrennung. Im Zweifel bleibt es beim Vorschlag
- Windows-Punkte stehen in `WINDOWS.md` unter „Abnahme unter Windows“
