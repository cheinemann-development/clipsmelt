# ClipSmelt Studio für Windows

Die lokale Oberfläche erstellt aus einer freigegebenen Quelle eine Vorschau. Die Quellenauswahl und Freigabe bleiben bei dir. Erst nach deiner Freigabe kann das Studio auf YouTube hochladen und den veröffentlichten Link bei Content Rewards einreichen.

## Die Ansichten

| Ansicht | Wofür |
|---|---|
| **Übersicht** | Offene Aufgaben nach Dringlichkeit, Auftragsliste, nächste Termine |
| **Kampagnen** | Eignung für den eigenen Kanal mit Begründung, geschätzter Ertrag, Betriebsart |
| **Schnittplatz** | Briefing, Schnittliste, Quelle. Rechts steht der Suchbericht: was geprüft, bewertet, abgelehnt und gewählt wurde und warum |
| **Prüfbereich** | Befunde mit Zeitmarke, Untertitel, Schnitt, Bildausschnitt, Text und Freigabe |
| **Veröffentlichungen** | Termine, Status, Einreichung, Nachweise, Entscheidung, Vergütung und Verlauf |
| **Auswertung** | Handarbeit je Clip, Annahmequote, Beträge und Titelvergleich |
| **Verbindungen** | Konten, Videoordner, Modelle, Cache |

**Update von einer früheren Version:** Studio beenden, neu starten und die Installation der Texterkennung abwarten. Profile, Clips und Verlauf bleiben erhalten. Ältere Clips lassen sich ansehen und speichern. Die neuen Korrekturen brauchen einen neuen Schnitt, weil ihnen die Szenenkopie fehlt.

## Prüfen und korrigieren

- **Befunde.** Rot markierte Punkte sperren den Upload, bis sie korrigiert sind. Gelbe Punkte hakst du nach einer Sichtprüfung ab. Die Zeitmarke springt zur Stelle im Video.
- **Untertitel.** Wörter ändern, ergänzen oder löschen und **Untertitel rendern** wählen. **↔** öffnet Beginn und Ende eines Worts als Zeit im fertigen Clip, etwa für einen kurzen Zwischenruf. Dafür braucht es weder Whisper noch die Originaldatei. Jeder Clip behält eine kurze Szenenkopie im Clipordner.
- **Wörterbuch.** Marken, Personen und Produkte im Kampagnenprofil eintragen. Eindeutige Abweichungen korrigiert das Studio vor dem Export. Spätere Abweichungen sperren den Upload und lassen sich im ganzen Stapel übernehmen.
- **Schnitt.** Eindeutige Fehlstarts sind bereits entfernt, ebenso ein Wortrest vor dem ersten Satz, wenn die lokale Spracherkennung in der Aufnahme davor das Wort findet, das vor dem Clip begann. Ohne Sprachmodell oder ohne diesen Beleg bleibt der Anfang ein Vorschlag, auch wenn dazu kein Untertitel gehört. Wiederholte Beträge, Wiederholungen über einen Sprecherwechsel, Pausen und unsichere Stellen erscheinen als Vorschlag mit Vergleichsfassung. Selbstkorrekturen, Rückfragen und bewusste Wiederholungen bleiben erhalten. Bild, Ton, Untertitel, Bildausschnitt und Ansage folgen derselben Schnittliste in ganzen Einzelbildern.
- **Zweite Erkennung.** Hörbare Stellen ohne Untertitel und Wörter, die über eine Stille gedehnt sind, erkennt das Studio einzeln noch einmal. So tauchen ein doppelter Anlauf oder ein kurzes „Wow!“ auf, die ein Durchlauf über den ganzen Clip verschluckt. Ergänzte Wörter stehen als Hinweis in der Liste. Ist nichts zu hören oder erkennt das Modell nichts, wird kein Wort erfunden. Die Stelle bleibt zum Anhören offen.
- **Ton gegen Untertitel.** Nach jedem Rendern erkennt das Studio den fertigen Ton abschnittsweise und vergleicht ihn mit den Untertiteln im Bild. Ein zweimal hörbarer Anlauf, Gesprochenes ohne Untertitel und ein Betrag, der vor dem Ton im Bild steht, erscheinen mit Zeitmarke. Ohne lokales Sprachmodell bleibt der Punkt offen und der Regelbetrieb hält an. Das gilt auch für selbst gelieferte Untertitel aus SRT oder VTT. Songs im Profil Rap sind ausgenommen.
- **Bildausschnitt.** Für jede Szene Totale oder Nahaufnahme festlegen. Die Vorgabe hat Vorrang vor dem Sprecherzoom.
- **Texterkennung.** Das Studio liest jeden eingebrannten Untertitel und den Einstieg aus der fertigen MP4 zurück. Schlecht lesbare Stellen werden gemeldet. Die Erkennung läuft lokal.
- **Werbehinweis.** Eine Pause zählt nur, wenn sie im geschnittenen Ton zu hören ist. Eine Lücke im Transkript reicht nicht. Wurde in der Szene keine Stimme erkannt, entscheidet der gemessene Pegel. Ohne Pause hält das Studio das erste Bild kurz an, damit das Gespräch erst nach der Ansage beginnt. Reicht die erlaubte Länge auch dafür nicht, zeigt der Prüfbereich die Überlagerung mit genauer Zeit und der Regelbetrieb gibt den Clip nicht frei. Die Lage der Ansage wird im fertigen Ton nachgemessen.
- **Einstieg.** Nennt ein vorgeschlagener Einstieg einen Betrag ohne die gesprochene Einschränkung, mit gegenteiliger Einschränkung, mit falschem Zeitraum oder mit falschem oder fehlendem Bezug, bleibt der belegte lokale Einstieg. Einschränkung, Zeitraum und Bezug müssen zur selben Nennung des Betrags gehören. Der verworfene Vorschlag steht als Hinweis in der Liste. Ein von Hand gesetzter Einstieg bleibt immer stehen, ein Widerspruch zum Ton wird angezeigt.

## Automatische Suche über die ganze Aufnahme

Ohne markierte Zeitbereiche sucht das Studio die stärkste belegbare Geschichte selbst. Eine leere und eine abgeschaltete Schnittliste führen auf denselben Weg.

1. **Transkript lesen.** Die Aufnahme wird einmal erkannt oder kommt aus SRT, VTT oder Cache. Lange Gespräche teilt das Studio an Pausen und neuen Fragen in Abschnitte von 3 bis 5 Minuten mit 30 Sekunden Anschluss auf beiden Seiten.
2. **Themen suchen.** Das Modell der Aufgabe **Themen in der Aufnahme suchen** nennt je Abschnitt abgeschlossene Aussagen, immer über vorhandene Sätze. Zeiten berechnet das Studio aus den erkannten Wörtern. Erfundene oder vertauschte Sätze werden mit Grund verworfen. Die lokale Vorauswahl bleibt und wird ergänzt.
3. **Bewerten.** Je nach gewünschter Zahl werden deutlich mehr Stellen verglichen: 10 für einen Clip, 15 für drei, 25 für fünf, 50 für zehn. Zuerst zählen feste Regeln wie Freigabe, Länge einschließlich Werbeansage und Sperrbegriffe. Danach die Zulassung: verständlich, vollständig, ohne verlorene Einschränkung. Erst dann folgt die Rangfolge.
4. **Weitersuchen.** Reicht die erste Runde nicht, ergänzt das Studio gezielt eine fehlende Frage oder Antwort und prüft danach andere Themen. Nach drei Runden oder der doppelten Zahl an Stellen ist Schluss. Dieselbe Stelle wird nie zweimal gesendet.

| Teilwert | Punkte | Woher |
|---|---:|---|
| Verständlich ohne Vorwissen | 25 | Modell, 1 bis 5 |
| Auflösung und Schluss | 20 | Modell, 1 bis 5 |
| Einstieg | 15 | Modell, 1 bis 5 |
| Konkrete oder emotionale Aussage | 15 | Modell, 1 bis 5 |
| Bezug zur Kampagne | 15 | Modell, 1 bis 5. Entfällt bei eigenen Videos, die übrigen Werte füllen dann 100 |
| Technisch sauber schneidbar | 10 | Lokal gemessen: Pausen an beiden Rändern, unsichere Wörter |

Aus 1 werden null Punkte, aus 5 der volle Wert. Jeder Teilwert nennt einen Satz als Beleg. Die Punkte beschreiben die redaktionelle Qualität, keine erwartete Reichweite. Bei Gleichstand gewinnt die frühere Stelle.

**Weniger Clips als gewünscht.** Gibt es von zehn gewünschten nur drei gute Stellen, entstehen drei Vorschauen. Nichts wird mit ähnlichen Varianten aufgefüllt.

**Leeres Ergebnis.** Der Bericht wird vor dem Abbruch gespeichert, Aufnahme und Transkript bleiben einen Tag erhalten. Im Schnittplatz steht jede Stelle mit Grund. Ein Klick auf die Zeit spielt sie ab. **Trotzdem als Entwurf übernehmen** schneidet sie mit sichtbarem Einwand, **Erneut suchen** verwendet andere Längen. Bezahlte Antworten werden dabei wiederverwendet.

| Grund im Bericht | Was hilft |
|---|---|
| benötigt Kontext | Höchstlänge erhöhen oder die Stelle mit **Anfang und Ende** erweitern |
| verletzt die Längenvorgabe | Grenzen ändern. Die Länge zählt samt Werbeansage |
| ohne Freigabe nicht bewertet | Unter **KI & Kosten** Text freigeben, Schlüssel und Modell prüfen |
| wegen des Ausgabenlimits nicht bewertet | Limit oder Höchstbetrag des Auftrags erhöhen |
| wegen Zeitüberschreitung nicht bewertet | Später erneut suchen. Der Betrag bleibt bis zur Klärung reserviert |
| ohne auswertbare Antwort | Anderes Modell wählen. Nichts davon wurde übernommen |

Ohne Bewertung ausgewählte Clips tragen den offenen Punkt **Ohne KI-Bewertung ausgewählt**. Eine ausdrücklich abgelehnte Stelle kommt auf diesem Weg nicht zurück.

**Mit markierten Zeitbereichen** bleiben Reihenfolge, Versatz und Grenzen, wie du sie gewählt hast. Der Rest der Aufnahme wird weder erkannt noch durchsucht. Zweifelt die KI, steht das als offener Punkt am Clip. Einen besseren Anfang oder ein besseres Ende zeigt sie nur als Vorschlag.

**Nur freigegebene Passagen.** Erlaubt ein Briefing ausdrücklich nur die genannten Zeitbereiche, setzt das Profil **Nur die Zeitbereiche aus dem Briefing sind freigegeben**. Dann sucht auch die Automatik nur dort. Bitte nach jedem Import prüfen.

## Feinschnitt

Im Schnittplatz und für jeden fertigen Clip unter **Schnitt** gibt es drei Einstellungen.

| Einstellung | Wirkung |
|---|---|
| **Aus** | Keine KI. Im Schnittplatz wird nichts gekürzt, lokale Funde bleiben Vorschläge |
| **Vorschläge prüfen** | Das Modell schlägt Kürzungen vor, angewandt wird nichts |
| **Sichere Kürzungen automatisch** | Nur belegbar überflüssige Stellen werden gekürzt, alles andere bleibt Vorschlag |

Das Modell nennt nur Wort-Nummern, nie Zeiten oder neue Wörter. Ob gekürzt wird, entscheidet das Studio lokal:

- **Automatisch möglich** sind Füllwörter wie „uh“, abgebrochene Wörter mit akustischem Beleg, stille Pausen ohne Reaktion und ein Anlauf, der unmittelbar danach in denselben Worten oder mit berichtigter Endung neu beginnt und weitergeht. Ein wiederholter Betrag nur dann, wenn Einschränkung, Zeitraum und Bezug in der zweiten Fassung erhalten sind.
- **Immer geschützt** sind Zwischenrufe wie „Wow!“, Verneinungen, Einschränkungen wie „over“ oder „close to“, echte Korrekturen wie „ten, sorry, twelve“, Betonungen und gleiche Zahlen in zwei eigenen Aussagen.
- **Nur Vorschlag** bleibt ein Neubeginn in anderen Worten, etwa „Seit ich denken kann, seit ich neun war“. Er sieht für das Studio genauso aus wie zwei eigene Aussagen. Dasselbe gilt bei möglichem Sprecherwechsel, geschätzten Wortzeiten, hörbaren Stellen ohne Untertitel oder einem Anschluss mitten in der Sprache. Von zwei gleichen Anläufen lässt sich immer nur einer entfernen. Stammt ein Anlauf aus der zweiten Erkennung, hört das lokale Whisper beide Stellen einzeln nach. Ohne Bestätigung bleibt die Stelle zum Anhören offen.
- **Mindestlänge.** Eine Kürzung, die den Clip zu kurz macht, wird zurückgenommen. Aufgefüllt wird nie.

Jede Stelle zeigt Grund, Status und Dauer davor und danach. **Original anhören** und **Gekürzt anhören** spielen sie mit kurzem Vor- und Nachlauf ohne neues Rendern. **Übernehmen**, **Ablehnen** und **Rückgängig** gelten einzeln. Abgelehntes bleibt abgelehnt, auch nach einer neuen Prüfung. Ändern sich Untertitel, verfallen offene Vorschläge zu diesen Wörtern. Jede Fassung speichert Modell, Schema und Vorgabe.

Musik und Rap werden nie gekürzt. Aufträge aus früheren Versionen behalten ihre Einstellung.

## Freigeben, planen und pausieren

- Eine Freigabe gilt für genau diese Datei, diesen Text, dieses Profil, diesen Kanal und diese Sichtbarkeit. Jede Änderung hebt sie auf.
- **Termin** im Prüfbereich eintragen oder unter **Veröffentlichungen** mehrere Clips gemeinsam freigeben. Kampagnenclips brauchen für die gemeinsame Freigabe den **Stapelbetrieb**. Das Studio muss zum Termin laufen. Ab einer Stunde Verspätung hält es den Clip an.
- **Alle Veröffentlichungen pausieren** stoppt neue Uploads und Einreichungen sofort. Ein bereits laufender Upload wird zu Ende geführt.
- **Unklarer Upload.** Das Studio sucht zuerst im verbundenen Kanal nach dem Video. Nur ein eindeutiger Treffer wird übernommen. Sonst bleibt der Clip gesperrt, bis du in YouTube Studio nachgesehen hast. Die übrigen Clips laufen weiter.
- **Nach einem Neustart** setzt das Studio unterbrochene Stapel fort. Fertige Clips werden nicht erneut gerendert.

## Regelbetrieb

**Unbeaufsichtigte Veröffentlichungen sind in dieser Version nicht freigeschaltet.** Der Regelbetrieb nimmt neue Dateien aus einem freigegebenen Ordner, schneidet sie lokal, prüft sie und rechnet einen Termin innerhalb deiner Grenzen aus. Danach wartet der Clip auf deine Freigabe. **Probelauf starten** unter Kampagnen zeigt für alle fertigen Clips, welcher Termin möglich wäre oder was noch fehlt. Dabei wird nichts gesendet, und automatische Aufträge nutzen keine Cloud-KI.

Einschalten lässt er sich erst, wenn ein Clip dieser Kampagne auf diesem Kanal angenommen wurde und im Profil keine Pflichtregeln offen sind.

## KI, Kosten und Datenfreigabe

Nach Installation und Update ist die Cloud aus. Alle Schritte funktionieren lokal weiter, mit Magnitude oder ganz ohne KI.

**Einrichten unter Verbindungen → KI & Kosten**

1. Ausgabenlimit mit Währung und Zeitraum bestätigen. Für EUR braucht das Studio Kurs, Quelle und Datum. Ohne bestätigtes Limit gibt es keine kostenpflichtige Anfrage.
2. OpenAI-Schlüssel speichern und testen. Der Test liest nur den Modelleintrag und sendet keine Inhalte. Der Schlüssel liegt verschlüsselt in `openai.dpapi` und wird nie wieder angezeigt.
3. Text, Einzelbilder und Ton getrennt erlauben.
4. Je Aufgabe den Anbieter wählen und die Cloud einschalten.

| Aufgabe | Was gesendet wird |
|---|---|
| Briefing auslesen | Text des Briefings |
| Themen in der Aufnahme suchen | **Transkript der ganzen Aufnahme** in Abschnitten und die Inhaltsregeln. Nur ohne markierte Zeitbereiche |
| Passagen bewerten | Transkript von 10 bis 100 möglichen Ausschnitten mit Umfeld |
| Feinschnitt prüfen | Wörter des Ausschnitts mit Nummer und Zeit, Pausen, unsichere Stellen, mögliche Sprecherwechsel, Text davor und danach |
| Schreibweisen prüfen | Wörter des Ausschnitts und Briefing |
| Titel, Beschreibung, Einstieg | Transkript, Regeln und Briefing |
| Text und Zusammenhang prüfen | Transkript, Umfeld, Titel, Beschreibung, Briefing |
| Text im fertigen Bild lesen | Bis zu 40 Einzelbilder des Clips mit 540 × 960 Pixeln |
| Zweite Erkennung des Tons | Ton der markierten Bereiche. Ohne Markierung nur die fertig ausgewählten Passagen |

**Neue Aufgaben nach dem Update.** Themensuche und Feinschnitt stehen auf **Lokal**, auch wenn andere Aufgaben bereits die Cloud nutzen. Für die Themensuche mit GPT-5.4-mini unter **KI & Kosten** den Anbieter wählen und speichern. Vor dem Einschalten nennt das Studio den erweiterten Textumfang.

**Ton der ganzen Aufnahme** ist eine eigene Freigabe und nach dem Update aus. Ohne sie verlässt bei einer automatischen Suche nur der Ton der bereits ausgewählten Passagen den Rechner, und auch das nur mit der Tonfreigabe. Eine Textfreigabe sendet nie Ton oder Bild.

Ein Kampagnenprofil kann die Cloud mit **Nur auf diesem Rechner verarbeiten** untersagen. Das Studio wechselt nie selbstständig den Anbieter.

**So rechnet das Studio.** Vor jeder Anfrage reserviert es eine Obergrenze und ersetzt sie danach durch die gemeldete Nutzung. Die Themensuche lässt dabei so viel übrig, wie die erste Bewertungsrunde braucht. Deckt das Limit nicht alle Abschnitte, liest sie gleichmäßig verteilte und zeigt die tatsächliche Abdeckung. Reicht das Limit nicht, pausiert nur die Cloud-Aufgabe. Nach einem Verbindungsabbruch bleibt der Betrag als ungeklärt gesperrt, bis du ihn in der Abrechnung des Anbieters nachgesehen hast. Das Limit gilt nur für Anfragen des Studios. Zeiträume enden nach UTC.

**Was eine Suche kostet.** Der Suchbericht zeigt erwartete Kosten, Obergrenze mit allen Folgerunden, gebuchte Kosten, Anfragen und wiederverwendete Antworten. Für eine Stunde Gespräch mit rund 9.000 Wörtern erwartet das Studio mit GPT-5.4-mini etwa 0,16 USD für Suche und Bewertung bei einem bis drei Clips und 0,25 USD bei zehn. Die Obergrenze einschließlich Folgerunden liegt bei 0,54 und 1,08 USD. Je Clip kommt für den Feinschnitt weniger als 0,01 USD hinzu. Die Werte sind aus Textmenge und Preisliste berechnet, nicht an einem echten Konto gemessen. Eine andere Zahl gewünschter Clips verwendet Transkript und Themenfunde erneut. Andere Längen, Regeln oder Modelle entwerten nur die betroffenen Antworten.

**Modelle und Preise.** Der Preisstand ist der 01.01.2027 mit `gpt-5.4-mini` und `gpt-transcribe`. Für andere Preise oder Modelle eine Datei `ki-modelle.json` in den Studio-Ordner legen. Preise stehen in Millionstel USD je Million Tokens oder je Minute:

```json
{
  "version": "2027-02-01",
  "source": "https://developers.openai.com/api/docs/pricing",
  "models": {
    "gpt-5.4-mini": {"provider": "openai", "abilities": ["text", "image"], "input": 750000, "cached": 75000, "output": 4500000, "effort": "low"},
    "gpt-transcribe": {"provider": "openai", "abilities": ["audio"], "minute": 4500}
  }
}
```

`gpt-transcribe` liefert keine Wortzeiten. Whisper bleibt deshalb für alle Zeitmarken zuständig. Weicht die Zahl der Wörter ab, markiert das Studio die Zeit als geschätzt und verlangt eine Prüfung.

**Zurück zum lokalen Betrieb.** Den Haken bei der Cloud-Verarbeitung entfernen und speichern. Der Schlüssel lässt sich getrennt löschen. YouTube und Content Rewards bleiben verbunden.

## Fassungen, Unterbrechung und Original

- **Fassungen.** Jede Änderung am Video erzeugt eine neue Fassung. Die Dateien der letzten drei bleiben zum Vergleichen und Wiederherstellen erhalten. Eine frühere Freigabe gilt danach nicht mehr.
- **Automatische Korrektur.** Eindeutige Schreibfehler bestätigter Namen behebt das Studio in höchstens zwei Runden. Jede Änderung steht als Hinweis mit **Zurücknehmen** in der Liste. Selbst gelieferte Untertitel bleiben unverändert.
- **Pausieren und abbrechen.** **Produktion pausieren** wirkt nach dem laufenden Schritt, auch auf Cloud-Anfragen. Fertige Clips bleiben, der Rest wird fortgesetzt.
- **Original.** Standardmäßig löscht das Studio seine Kopie nach dem Schnitt. Auf Wunsch bleibt sie 1, 7 oder 30 Tage. Für **Anfang und Ende** oder einen unterbrochenen Stapel fragt es sonst nach genau derselben Datei und vergleicht die Prüfsumme.

## Nachweise und Auswertung

- Likes, Laufzeit und Engagement misst das Studio über YouTube. Fehlende Werte bleiben offen und zählen nicht als null. Manuelle Einreichung, parallele Veröffentlichung, Ticket und Länderanteil belegst du mit Link, Notiz oder Messwert.
- **Länderanteile** kommen auf Wunsch aus YouTube Analytics. Dafür in der Google Cloud Console zusätzlich die **YouTube Analytics API** aktivieren und **Mit Zielgruppendaten verbinden** wählen.
- **Handarbeit** misst das Studio im Prüfbereich, solange das Fenster sichtbar ist und in der letzten Minute benutzt wurde.
- Der Wert je Arbeitsstunde erscheint erst, wenn mindestens ein Betrag einem Clip zugeordnet ist. Währungen bleiben getrennt.

## Was noch nicht abgenommen ist

- Ein vollständiger Lauf mit echter Kampagne, angenommener Einreichung und Gutschrift
- Die OpenAI-Anbindung mit einem echten Schlüssel. Getestet sind Anfragen, Kosten und Fehlerfälle gegen einen nachgestellten Anbieter
- Neue Exporte aus dem Originalvideo für beide Kataloge. An den zwei alten, fehlerhaften Exporten findet der Abnahmelauf alle neun angemerkten Fehler (siehe **Abnahme am fertigen Export**).
- Suche, Bewertung und Feinschnitt mit einem echten Modell. Getestet sind Ablauf, Grenzen, Kosten und Fehlerfälle gegen einen nachgestellten Anbieter. Wie gut GPT-5.4-mini eine Geschichte erkennt, zeigt erst ein eigener Lauf Die automatischen Tests weisen Schnitt, Ton und Untertitel an erzeugten Testmedien nach. Der neue Export braucht das Original von 33:23 bis 34:01, das lokale Sprachmodell und die abschließende Hör- und Sichtprüfung
- Die Anbindung an Content Rewards richtet sich nach der veröffentlichten [API-Dokumentation](https://docs.contentrewards.com/api-reference/mcp) und wurde mit nachgestellten Antworten getestet, nicht mit einem echten Konto. Restbudget und Enddatum übermittelt der Anbieter nicht. Das Studio zeigt sie als unbekannt, eine Frist lässt sich im Profil eintragen
- Der Betrieb auf einem Server. Rechenzeit und Speicherbedarf je Clip stehen dafür unter **Auswertung**

Neue Kampagnen und Beitritte laufen weiterhin über die Website von Content Rewards. Instagram und andere Plattformen bedient das Studio nicht.

## Erster Start

1. [ZIP der Windows-Version](https://github.com/cheinemann-development/clipsmelt/archive/refs/heads/main.zip) herunterladen und vollständig entpacken, etwa nach `D:\dev\clipsmelt`. Alternativ das Repository klonen.
2. Python 3.12 x64 und FFmpeg mit ffprobe, libass und x264 bereitstellen. Falls sie fehlen, die folgenden Befehle in PowerShell ausführen und anschließend das Terminal neu öffnen.
3. **Start-Studio.cmd** doppelklicken. Der erste Start richtet eine eigene Python-Umgebung ein und lädt die Pakete. Das Fenster offenlassen. Bei einem blockierten Browserstart [das Studio öffnen](http://127.0.0.1:8765).
4. **Testclip erzeugen** anklicken. Nach einigen Sekunden sollte eine sechs Sekunden lange Hochformatvorschau mit Testbild, Ton und deutschen Untertiteln erscheinen. Das funktioniert ohne Konten und ohne Whisper-Download. Der Testclip ist für Uploads gesperrt.
5. Mit **Strg+C** im Terminal beenden. Vorher laufende Aufgaben abschließen. Beim nächsten Start genügen die Schritte ab dem Doppelklick.

```powershell
winget install --id Python.Python.3.12 -e
winget install --id Gyan.FFmpeg -e
```

Der Launcher prüft die Voraussetzungen und installiert beim ersten Start Abhängigkeiten aus PyPI. Kein Docker, Node oder CUDA erforderlich. Die nachfolgenden Einstellungen gelten nur für das Studio. Das ursprüngliche `agent`-Programm hat einen anderen Datenspeicher und eigene Regeln für den Livebetrieb. Starte beide Programme nicht gleichzeitig für dieselben Kampagnen. Der ursprüngliche Schalter `DRY_RUN` steuert das Studio nicht. Hier lösen nur freigegebene Aktionen Uploads oder Einreichungen aus, auch ein privater Testupload überträgt das Video an Google.

## Falls Python 3.12 bei der Einrichtung abstürzt

Bei einem Abbruch von ensurepip mit Status 3221225477 kannst du auf eine bereits vorhandene 64-Bit-Installation von Python 3.13 ausweichen. Führe im Projektordner folgenden Befehl aus.

~~~powershell
.\Start-Studio.cmd 3.13
~~~

Dieser Start verwendet eine separate Umgebung in `.venv-studio-313`. Die vorhandene `.venv-studio` bleibt erhalten. Der Starter verwendet bevorzugt `uv.exe` aus dem Suchpfad. Andernfalls verwendet er pip von Python 3.13 mit der neuen Umgebung als Ziel. Falls auch dort pip fehlt, versucht er ensurepip innerhalb der neuen Umgebung.

Nach erfolgreicher Einrichtung verwendet auch der Doppelklick die 3.13-Umgebung. Mit `.\Start-Studio.cmd 3.12` lässt sich wieder der bisherige Standardweg aufrufen. Beide Varianten verwenden dieselben lokalen Studio-Daten.

## Eigene Aufnahme ausprobieren

- Unter **Schnittplatz** die lokale Auswahl stehen lassen, Video mit Ton wählen und die zulässige Cliplänge einstellen. Die Quelle muss mindestens der Mindestlänge entsprechen. Grenze pro lokaler Datei 4 GiB und vier Stunden. Bei YouTube-Quellen nur freigegebene Downloads mit der elfstelligen Video-ID anstoßen. Falls der Abruf mit yt-dlp scheitert, die vom Urheber bereitgestellte Originaldatei wählen.
- Für Deutsch und Englisch die Sprache auswählen. Ein SRT oder VTT mit Zeitmarken im Format `HH:MM:SS.mmm` ersetzt die Spracherkennung. Im Profil **Gespräch** verwendet die automatische Auswahl normalerweise small. Bei Problemen probiert sie base und tiny und meldet das Ersatzmodell in der Vorschau. Die Verarbeitung läuft auf der CPU mit INT8.
- Die Auswahl bewertet Sprechdichte, Satzgrenzen, Fragen und Lautstärke. Die Liste der ausgeschlossenen Begriffe ist ein einfacher Textfilter. Inhalt, Rechte und die vollständigen Kampagnenregeln manuell prüfen. Kampagnenvorgaben wie Länge, Tags und Sperrbegriffe aus dem aktuellen Briefing eintragen.
- **Lokaler Schnitt** ist für eigene Aufnahmen ohne bezahlte Produktplatzierung gedacht. Das Studio brennt Untertitel ein, normalisiert den Ton und setzt weder eine Werbeeinblendung noch eine automatische Werbezeile. Die YouTube-Angabe für bezahlte Produktplatzierung ist aus. Alte lokale Vorschauen mit eingebrannter Werbung bitte aus der Quelle neu schneiden. Bestehende Uploads bleiben unverändert.
- Für **Kampagnen** bleiben der Hinweis im Bild, der Pflichttext am Anfang der Beschreibung und die Werbekennzeichnung beim Upload aktiv. Unter **Untertitel & Ausschlüsse · Werbehinweis** lässt sich eine kurze WAV-Datei mit dem gesprochenen Hinweis einmischen. Die eigene WAV hat Vorrang vor der Windows-Stimme. Nur bei abgeschalteter Sprachausgabe ohne WAV muss der Hinweis schon im Originalton enthalten sein. Jeden Clip vor Freigabe anhören. Maßgeblich sind [die Vorgaben von Content Rewards](https://contentrewards.com/ftc-compliance) und das Briefing.

## Automatische Bearbeitung und MP4-Prüfung

Nach dem Update das laufende Studio beenden und mit demselben Startbefehl wie zuvor neu öffnen. Der Launcher prüft die geänderten Abhängigkeiten. Die Gesichtserkennung nutzt die mit OpenCV 4 ausgelieferten Modelle. Ältere Kampagnenvorschauen mit Briefing lassen sich noch lokal ansehen und speichern. Für den geprüften Upload bitte neu aus der Originaldatei schneiden. Das Studio kann passende Whisper-Transkripte aus dem Cache verwenden.

- **Untertitel** bleiben bei Geldbeträgen, Prozentangaben, Mengen und erkannten Namen zusammen. Lange Zeilen werden verkleinert. Die lokale KI darf ähnliche Schreibweisen einzelner Whisper-Wörter anhand von Briefing, Regeln und Zeitmarke korrigieren. Zahlen mit Ziffern sind für die KI gesperrt. Übernommene Änderungen stehen unter **KI-Korrekturen**. Bei einem Fehler bleiben die lokal gruppierten Wörter erhalten. Eine SRT oder VTT überspringt die KI-Korrektur. Das Originaltranskript im Cache bleibt unverändert.
- **Sprecherzoom bei Querformat** untersucht vier Bilder pro Sekunde und wertet Positionen von Gesichtern und bei mehreren Personen Bewegungen der Mundregion aus. Ein stabiler Treffer vergrößert den Ausschnitt. Bei Unsicherheit bleibt die Totale. Reaktionen, schnelle Schnitte und seitliche Gesichter können die Auswahl täuschen. Bei Bedarf abwählen und neu schneiden. Rap und Hochformat werden nicht automatisch vergrößert.
- **Einstieg** erscheint in der aktiven Vorschau für die ersten zwei Sekunden. Verlangt das Profil einen Einstieg und fehlt ein KI-Vorschlag, erzeugt das Studio einen lokalen Ersatz. Vor Veröffentlichung auf Kontext und Lesbarkeit prüfen und bei Bedarf bearbeiten. Das gilt auch bei abgeschalteter KI. Die separate Textprüfung für Profilclips bleibt erforderlich.
- **Werbehinweis mit Windows-Stimme** verwendet bei Kampagnen einmal pro Stapel eine installierte SAPI-Stimme. Für Englisch spricht sie „Paid promotion“, für Deutsch oder automatische Sprachwahl „Bezahlte Werbung“. Das Studio misst die Länge der WAV und sucht in den ersten zehn Sekunden des geschnittenen Tons eine hörbare Pause mit Abstand zu jeder Silbe. Fehlt sie, beginnt das Gespräch nach der Ansage auf einem kurzen Standbild, Einstieg und Untertitel verschieben sich mit. Passt das nicht in die erlaubte Länge, bleibt die Überlagerung als Befund mit Zeit stehen. Absenken allein gilt nicht als Lösung. Dann eine kürzere eigene WAV verwenden oder den Schnitt ändern. Bei fehlender Stimme bleibt die Vorschau sichtbar und der Upload gesperrt. Dann eine passende Windows-Stimme installieren oder mit eigener WAV erneut schneiden. Eigene Videos erhalten keine Werbespur.
- **MP4-Prüfung** läuft nach dem Rendern, nach einem geänderten Einstieg und vor dem Upload. Sie prüft Format, Dauer und Tonpegel, vergleicht eine eingemischte WAV mit dem Tonanfang und sucht in Bildstichproben nach den erwarteten Untertiteln, dem Einstieg, der Werbeeinblendung und dem Profil-Logo. Bei Fehlern bleibt der Upload gesperrt. Die Prüfung benötigt die Arbeitsdateien einschließlich captions.ass und gegebenenfalls voice.wav und Profil-Logo. Sie bestätigt weder die Herkunft des Materials noch die inhaltliche Richtigkeit oder Verständlichkeit. Vor Freigabe den kompletten Clip ansehen und anhören.

## Stapel aus einer Aufnahme

1. Im Schnittplatz unter **Clips aus diesem Video** die gewünschte Obergrenze von eins bis zehn auswählen. **Automatisch** plant etwa einen Clip pro voller Minute, mindestens einen und höchstens zehn. Ist die Mindestlänge größer als eine Minute, gilt sie als Abstand für diese Schätzung.
2. **Stapel erstellen** anklicken. Das Studio liest die Untertitel oder transkribiert einmal. Mit KI läuft die **Automatische Suche über die ganze Aufnahme**, ohne KI wählt es lokal eine möglichst große, überschneidungsfreie Gruppe aus. Der Umfang hängt von Sprachanteil, Ausschlüssen, Mindestlänge und Material ab. Für ein kurzes Video können weniger Clips entstehen.
3. Über die nummerierten Schaltflächen wechseln. Jeder Clip erhält eine eigene Vorschau. Die lokale KI arbeitet nacheinander. Vor dem Hochladen jeden Clip einzeln prüfen und bestätigen. Ohne Freigabe veröffentlicht oder reicht das Studio nichts ein.
4. **Schnittplatz zurücksetzen** leert die Eingabefelder und die Auswahl. Ungespeicherte Eingaben im aktuellen Formular gehen verloren. Gespeicherte Clips lassen sich über die Auswahlliste wieder öffnen.

## Whisper, Fortschritt und Transkript-Cache

- **Mit markierten Zeitbereichen** liest FFmpeg nur die gewählten Audiostellen einschließlich des eingestellten Versatzes aus. Whisper verarbeitet jeden Bereich einzeln und verwendet das geladene Modell im selben Stapel weiter. Die Wortzeiten beziehen sich anschließend wieder auf die Originalaufnahme. An Schnittgrenzen können angeschnittene Wörter fehlen. Bei Bedarf die Zeitmarke korrigieren.
- **Ohne Markierung oder bei deaktivierter Schnittliste** analysiert das Studio die ganze Aufnahme einmal. Für die automatische Auswahl braucht es Wörter, Satzgrenzen und Sprachpausen. Dieselben Wörter dienen danach als Untertitel für alle Ausschnitte. Mit einer passenden SRT- oder VTT-Datei entfällt die Spracherkennung.
- **Fortschritt** zeigt bei Whisper die verarbeiteten Audiosekunden und bei einem Stapel anschließend die Zahl der bearbeiteten Clips. Die Restzeit gilt jeweils für die angezeigte Phase. Sie wird aus den gemeldeten Sprachsegmenten bzw. nach dem ersten Clip geschätzt. Beim Laden des Modells oder in langen Pausen kann der Balken stehen bleiben. Die Schätzung kann sich ändern.
- **Transkript-Cache** ist im Schnittplatz voreingestellt. Das Studio speichert erkannte Wörter mit Zeitmarken als lesbare JSON-Dateien im Unterordner `.clipsmelt-transcripts` des gewählten Videoordners. Das Limit beträgt 256 MiB pro Videoordner. Die ältesten Einträge werden bei Bedarf entfernt. Bei sensiblen Inhalten lässt sich der Cache vor dem Start abwählen. Die Texte der einzelnen Vorschauen bleiben wie bisher in den Projektdaten.
- Dieselbe Eingabedatei, dasselbe Modell, dieselbe Sprache und dieselben Toneinstellungen erlauben die Wiederverwendung. Auch ein Volltranskript oder ein längerer gespeicherter Bereich kann einen neuen Ausschnitt abdecken. Bei nur teilweiser Überlappung wird der gewählte Bereich neu erkannt. Bei einer separaten Gesangsspur zählt deren Datei. SRT/VTT und Ergebnisse eines Ersatzmodells werden nicht in den Whisper-Cache geschrieben.
- **Verbindungen → Cache leeren** löscht die gespeicherten Whisper-Transkripte im aktuell gewählten Videoordner nach Bestätigung. Clips, Profile, Quelldateien und andere Videoordner bleiben erhalten. Einzelne Clips zu löschen oder den Schnittplatz zurückzusetzen leert den Cache nicht. Frühere Schnitte aus Versionen ohne Cache müssen beim ersten erneuten Schnitt einmal transkribiert werden.

## Kampagnenbriefing und Schnittliste

1. **Content Rewards abgleichen** und im Schnittplatz die Kampagne auswählen. Unter **Kampagnenprofil → Briefing importieren** das vollständige Briefing als UTF-8-Datei (.md, .markdown oder .txt, maximal 64 KiB) auswählen und **Mit Magnitude auslesen** anklicken. Das Studio sendet den Text an das lokale Modell. Es öffnet keine Links und lädt keine Medien herunter.
2. Unter **Regeln & Wasserzeichen** den Vorschlag mit der aktuellen Kampagne vergleichen. Sprache, Sekunden, Tags, Quelle, Einstieg, Platzierung, Freigabe und Ziele sind bearbeitbar. Bei einem Modellfehler erkennt das Studio weiterhin Zeitbereiche und kennzeichnet die Ersatzwerte. Für ein Wasserzeichen das offizielle, möglichst transparente PNG (8 Bit, bis 8 MiB) auswählen. **Profil prüfen & speichern** sichert Regeln, Schnittliste und normalisiertes Logo lokal pro Kampagne.
3. **Schnittliste verwenden** nutzt die Zeitbereiche direkt aus dem Text. Die Vorauswahl nimmt in Briefing-Reihenfolge bis zu zehn passende Ausschnitte. Sie bewertet Länge und Überschneidungen. Mehrteilige Ideen bleiben getrennt. Zeiten als MM:SS oder H:MM:SS korrigieren. Beginnt das Original z. B. zwei Sekunden später, **Versatz** auf 2 setzen und speichern. Die Einstellung gilt für alle Bereiche. **Schnittliste speichern** merkt sich die Auswahl. Änderungen nur an der Liste lassen vorhandene Vorschauen gültig.
4. Bei vorgeschriebener Originalquelle die freigegebene Datei auswählen, Herkunft und Zeitversatz prüfen und bestätigen. Das Studio kann die Herkunft einer lokal gewählten Datei nicht beweisen. Vor dem Schnitt ggf. den gesprochenen Werbehinweis als WAV hinzufügen. Das Logo wird für die volle Dauer eingebrannt und bleibt bei Änderungen des Einstiegs erhalten.
5. Die **Prüfung vor dem Upload** vergleicht Profilversion, Quellmodus, eingestellte Sprache, Transkript, Dauer, Logo, Einstieg und Pflichttext. Nach Textänderungen **Entwurf prüfen** wählen. Für Profilclips ist eine aktuelle lokale Textprüfung erforderlich. Vor der Übertragung prüft der Server zusätzlich die Dateiprüfsumme, Abmessungen, Audiospur und Dauer der MP4. Ein neues Briefing, geänderte Regeln oder ein neues Logo erfordern einen neuen Schnitt.
6. Jeden Clip ansehen und anhören. Lesbarkeit, Sprache, inhaltlicher Zusammenhang, richtige Namen und Zahlen, hörbare Werbung, Rechte und Vorabfreigaben selbst kontrollieren. Die KI gibt keine Veröffentlichung frei. Länderquoten, Engagement und Online-Dauer lassen sich erst später beurteilen. Bei manueller Einreichung bleibt die direkte Einreichung im Studio gesperrt.

Für **Higgsfield 20VC** die Zeitmarken am freigegebenen Original prüfen. Die YouTube-Fassung dient zur Orientierung. Das Profil verlangt 30–60 Sekunden, Englisch, beide Pflicht-Tags, Einstieg, Originaldatei, Wasserzeichen und manuelle Einreichung. Vor einer Veröffentlichung den Einreichungsweg über Whop und die Anforderungen an Instagram und YouTube beim Veranstalter klären.

### Wenn das lokale Modell beim Briefing lange braucht

Das Kampagnenprofil zeigt den aktuellen Schritt und die verstrichene Zeit. **KI-Auswertung abgeschlossen** bestätigt eine auswertbare Modellantwort. Bei **Einlesen ohne KI-Ergebnis beendet** die Meldung direkt darunter prüfen. Die lokale Modellliste hat 30 Sekunden Lesezeit, das Auslesen der Regeln 600 Sekunden ab der letzten Datenübertragung. Eine Verbindung muss innerhalb von fünf Sekunden zustande kommen. Titel und Textprüfung behalten ihr bisheriges Leselimit von 180 Sekunden.

In Magnitude das gewünschte Chatmodell laden und einen laufenden Auftrag abschließen lassen. Im Studio unter **Verbindungen** das Modell auswählen, um die automatische Modellabfrage zu überspringen. Danach im selben Kampagnenprofil **Erneut mit Magnitude auslesen** wählen. Ein neuer Import ersetzt den offenen Entwurf samt ungespeicherter Änderungen. **Ohne KI einlesen** übernimmt Zeitbereiche und für das bekannte 20VC-Briefing die hinterlegten Regeln. Andere Kampagnen erhalten Standardwerte. In beiden Fällen das Briefing von Hand abgleichen. Die Textprüfung vor dem Upload von Profilclips benötigt weiterhin das lokale Modell.

## Speicherort und Aufräumen

- Unter **Verbindungen → Videoordner** beispielsweise `D:\ClipSmelt` eintragen und **Ordner speichern** wählen. Das Studio prüft Schreibzugriff und legt für neue Clips eigene Unterordner an. Bei fehlendem Laufwerk den Ordner wieder verfügbar machen oder einen anderen wählen. Ein leeres Feld stellt den Standard wieder her. Frühere Clips behalten ihren Pfad. Kontodaten und Auftragsliste bleiben in `%LOCALAPPDATA%\ClipSmelt\Studio`. Browser, Windows und Whisper können weiterhin temporäre Dateien und Modelle auf dem Systemlaufwerk ablegen.
- **Speichern unter …** sichert die aktuelle MP4 inklusive aktivem Einstieg. Browser ohne Dateiauswahldialog verwenden ihren Downloadordner. **Stapel speichern …** erstellt im aktuell eingestellten Videoordner einen neuen Unterordner mit nummerierten Kopien der fertigen Clips. Plane dafür zusätzlichen Speicherplatz ein. Die interne `clip.mp4` ist die Fassung ohne den nachträglich erzeugten Einstieg.
- **Clip lokal löschen** oder **Stapel lokal löschen** entfernt nach Bestätigung die Arbeitsdateien einschließlich der zugehörigen lokalen Vorschauen. Die Originalaufnahme außerhalb des Studios, gesonderte Exporte, YouTube und Content Rewards bleiben erhalten. Frühere Uploads und unklare Uploadversuche bleiben für die Statuskontrolle und den Schutz vor Doppeluploads unter **Veröffentlichungen** und **Auswertung → Lokal entfernte Uploads** nachvollziehbar.
- Wenn die Clipordner bereits im Explorer gelöscht wurden, unter **Prüfbereich → Aufräumen → Fehlende Ordner suchen** die Treffer prüfen und **Fehlende Einträge entfernen** bestätigen. Das Studio prüft die Liste erneut und überspringt Ordner mit nicht erreichbarem übergeordnetem Speicherort. Bei diesem Vorgang werden keine Dateien gelöscht.

## Untertitel für deutschsprachigen Rap

1. Originalvideo laden, **Sprache → Deutsch** und **Tonspur → Rap / Musik** wählen. Bestehende Vorschauen haben eingebrannte Untertitel. Erstelle eine neue Vorschau aus dem Original.
2. **Whisper-Modell → Automatisch · medium** belassen. Beim ersten Mal werden rund 1,5 GB geladen. Für einen schnelleren Vergleich kannst du small wählen. Bei Rap und bei expliziter Modellwahl meldet das Studio einen Fehler, falls das Modell nicht geladen werden kann. Es wechselt dann nicht selbst zu einem kleineren Modell.
3. Ohne separate Gesangsspur bearbeitet FFmpeg nur eine Arbeitskopie des Tons. Es senkt tiefe Frequenzen ab, hebt die Mitten leicht an und gleicht Pegelunterschiede aus. Die vorgeschaltete Sprachpausenerkennung ist ausgeschaltet. Das ist keine vollständige Trennung von Beat und Stimme.
4. Falls die reine Gesangsspur vorhanden ist, unter **Separate Gesangsspur** auswählen. Sie muss zeitgleich mit dem Video starten, inklusive Intro und Pausen, und darf höchstens 0,5 Sekunden in der Länge abweichen. Prüfe den Startpunkt selbst. Das Studio prüft nur die Dauer. Die Erkennung verwendet dann diese Spur ohne den Mixfilter. Im Export bleibt der Ton des Videos mit der üblichen Lautheitsanpassung. Die Kopie der Gesangsspur wird nach dem Durchlauf entfernt.
5. Unter **Transkript der Passage** den Text mit dem Ton vergleichen. Besonders bei Adlibs, überlappenden Stimmen und Instrumentalteilen können Wörter fehlen oder erfunden sein. Eine zeitcodierte SRT/VTT-Datei ersetzt die automatische Erkennung und kann nicht gleichzeitig mit einer separaten Gesangsspur verwendet werden.

## Magnitude auf dem eigenen PC

1. Magnitude Desktop starten und ein lokales Chatmodell bereitstellen. Unter **Verbindungen → Modelle laden** lässt sich eine genaue Modell-ID auswählen. Die automatische Auswahl bevorzugt Glimmer und sonst das erste gefundene Textmodell. Standard ist die [lokale Magnitude-API](https://github.com/magnitudedev/magnitude/blob/main/docs/api/overview.mdx) unter `http://127.0.0.1:10100/inference/v1`. Studio verwendet `/models` und `/chat/completions`. Es benötigt auf demselben PC keinen API-Schlüssel.
2. **Magnitude · Untertitel prüfen und Einstieg erstellen** ist im Schnittplatz voreingestellt. Das Modell sieht Textauszüge, Sprache, Dauer, Pflichtangaben, das verfügbare Briefing und gegebenenfalls aggregierte Titelstatistiken. Es erhält weder die Video- und Audiodateien noch Anmeldedaten. Das Studio akzeptiert ausschließlich lokale HTTP-Adressen, folgt keinen Weiterleitungen und nutzt keinen Cloud-Ersatz. Verwende nur einen Dienst, der selbst lokal arbeitet.
3. Nach dem Schnitt erscheint eine begründete Empfehlung unter fünf Vorschlägen. Anklicken übernimmt einen Titel. Beschreibung und Hashtags können direkt bearbeitet werden. **Neu vorschlagen** ersetzt den Entwurf nach Bestätigung. Bei fehlendem Modell bleibt der Schnitt nutzbar. Über **Vorschläge erstellen** lässt sich die KI später erneut ansprechen.
4. Der Einstieg steht zwei Sekunden im Bild. Text ändern und **Einstieg rendern** wählen oder über **Einblender entfernen → Ohne Einstieg übernehmen** zurückkehren. Jede Änderung baut auf dem ursprünglichen Schnitt auf. Die zusätzliche Videofassung braucht Speicherplatz.
5. Bei Kampagnen nach Änderungen **Entwurf prüfen** wählen. Die KI vergleicht die verfügbaren Texte. Bild, Ton, Originalbriefing, Rechte und Vorabfreigaben selbst kontrollieren. Der Hinweis ersetzt keine Freigabe.

Unter **Auswertung** lassen sich die Aufrufe der öffentlichen Studio-Uploads des verbundenen Kanals aktualisieren. Optional die automatische Abfrage für fällige Messungen bei geöffnetem Studio einschalten. Das Studio speichert pro Clip den ersten verfügbaren öffentlichen Messwert zwischen 24 und 48 Stunden nach Upload. Ohne Abfrage im Zeitfenster entsteht kein Vergleichswert. Extern umbenannte Videos werden bei abweichendem Titel ausgelassen. Eigene Titel werden separat dargestellt. Ab drei Messungen pro vorgeschlagenem Titelstil fließen Anzahl und Median als Orientierung in neue Entwürfe ein. Das ist eine Beobachtung, kein Nachweis für die Wirkung eines Titels.

### Abweichende lokale Konfiguration

Die bisherigen Umgebungsvariablen bleiben optional. `STUDIO_AI` nennt die Adresse des lokalen Modellservers. Die frühere Auswahl einer von acht Passagen entfällt, auch ein einzelner Clip durchläuft jetzt die vollständige Bewertung. Die Modellauswahl im Studio hat für Entwürfe und Prüfungen Vorrang vor `STUDIO_MODEL`. Bei Standardbetrieb mit Magnitude sind keine Variablen nötig.

```powershell
$env:STUDIO_AI = "http://127.0.0.1:10100/inference/v1"
# $env:STUDIO_MODEL = "modell-id"
# $env:CLIPAGENT_FACE_CROP = "1"
.\Start-Studio.cmd
```

## Konten verbinden

### Content Rewards

1. **Content Rewards abgleichen** wählen und die persönliche Anmeldung im Browser abschließen. OAuth nutzt einen temporären Rückruf auf 127.0.0.1, Port 8766. Ein Organisationsschlüssel eignet sich dafür nicht. Für Einreichungen beim Anbieter **Read and write** wählen. Über **Neu anmelden** lässt sich die lokale Creator-Anmeldung zurücksetzen.
2. Unter **Kampagnen** erscheinen aktive YouTube-Kampagnen, denen du beigetreten bist oder zu denen du eingeladen wurdest, soweit die API sie freigibt. Neue Kampagnen direkt beim Anbieter suchen und beitreten. Das Studio sortiert zuerst nach Eignung für den eigenen Kanal und dann nach Vergütung innerhalb einer Währung. Ländersätze, individuelle Konditionen, Mindestwerte und Restbudget selbst prüfen.
3. **Gutgeschrieben** und **Offen** beziehen sich auf das gesamte Creator-Konto zum letzten erfolgreichen Abgleich. Nur vom Anbieter gemeldete Beträge zählen. Die Ansicht zeigt keine Prognosen. Die Aufrufe betreffen nur Studio-Uploads zum letzten Statusabruf.

### YouTube

Mit dem gewünschten Google-Konto bei YouTube anmelden und prüfen, ob der Zielkanal vorhanden ist. Bei einem neuen Konto zuerst [einen YouTube-Kanal erstellen](https://support.google.com/youtube/answer/1646861?hl=de). Der Eintrag als OAuth-Testnutzer allein legt keinen Kanal an.

1. In der [Google Cloud Console](https://console.cloud.google.com/apis/library/youtube.googleapis.com) die YouTube Data API v3 aktivieren. OAuth-Zustimmungsbildschirm einrichten, bei Testbetrieb das eigene Google-Konto als Testnutzer hinzufügen. Einen [OAuth-Client](https://console.cloud.google.com/apis/credentials) vom Typ **Desktop-App** erstellen.
2. Die heruntergeladene JSON-Datei nach dem ersten Studio-Start unter `%LOCALAPPDATA%\ClipSmelt\Studio\youtube-client.json` speichern. Dateiendungen in Windows einblenden. Die Datei enthält vertrauliche Angaben und gehört weder in Git noch in einen Chat.
3. Unter **Verbindungen** den Kanal verbinden. Das Studio braucht Upload- und Lesezugriff für den Zielkanal und den Videostatus. Den angezeigten Namen prüfen. Derselbe Kanal muss im Creator-Konto verknüpft sein.
4. Eine eigene Vorschau erstellen, Titel und Beschreibung kontrollieren. Für den ersten echten Test **Privat** stehen lassen. Private Tests sind eigenständige Uploads ohne Einreichung. Für einen späteren öffentlichen Upload einen neuen Auftrag mit einer aktiven Kampagne anlegen. Google kann Uploads aus ungeprüften API-Projekten auf privat beschränken. Siehe [videos.insert](https://developers.google.com/youtube/v3/docs/videos/insert).

## Veröffentlichung und Kontrolle

Das Studio unterstützt eigene private Testclips sowie Kampagnen für ein allgemeines Publikum. Keine für Kinder bestimmten Inhalte veröffentlichen. Bei Kampagnen setzt das Studio die YouTube-Werbekennzeichnung. Realistische synthetische Änderungen im Formular kennzeichnen. Bei Kampagnen mit Vorabprüfung die Freigabe vor dem Posten direkt beim Anbieter einholen.

- Nur für aktive Kampagnen mit Schreibzugriff lässt sich **Öffentlich** auswählen. Vor dem Upload prüft das Studio Kanal, Dateiprüfsumme, Pflichttext und die abgerufenen Kampagnendaten. Die Upload-Bestätigung nennt Kanal und Sichtbarkeit. **Direkt nach der Veröffentlichung einreichen** ist optional.
- Bei aktivierter Einreichung prüft das Studio etwa eine Minute lang, ob YouTube das öffentliche, verarbeitete Video mit Werbekennzeichnung bestätigt. Bei Verzögerung **Status prüfen**, dann **Jetzt einreichen**. Das Studio rechnet vorsichtig mit 30 Minuten ab Uploadbestätigung. Die aktuellen Plattformvorgaben gehen vor.
- Bei einer unklaren Einreichungsantwort im Creator-Konto nachsehen. Eine Wiederholung für denselben Auftrag verwendet denselben Idempotenzschlüssel. Nur eine passende Submission-ID zählt als eingereicht. **Status prüfen** aktualisiert die Entscheidung. Eine Einreichung garantiert weder Annahme noch Geld.
- Bei unklarem Uploadstatus **Mit YouTube abgleichen** wählen. Es gibt keinen automatischen zweiten Upload. Eine bereits veröffentlichte URL kann im Creator-Konto manuell eingereicht werden.

## Lokale Daten und Entwicklung

Die Oberfläche ist ausschließlich an 127.0.0.1 gebunden. Keine Portfreigabe einrichten. Sitzungen liegen per Windows-DPAPI an das Benutzerkonto gebunden im Studio-Ordner. Aufträge, Profile, Transkripte, Kosten und Belege stehen in `studio.sqlite3`. Die Client-JSON, Untertitel und Ergebnisse liegen daneben als normale Dateien. Die kopierte Videoquelle wird nach Verarbeitung entfernt, sofern du keine Aufbewahrung gewählt hast. Arbeitsdateien abgebrochener Aufträge können zurückbleiben. Berechtigungen bei Bedarf direkt bei Google und Content Rewards widerrufen.

Der Fork verwendet ClipSmelts bestehende Module für Whisper, FFmpeg, Bildausschnitt, Audio und Untertitel. Das Studio verwaltet Aufträge unabhängig vom alten Autopiloten. Vue 3 wird lokal aus dem Paket trame-client geladen. Das Studio benutzt die [offizielle MCP-Schnittstelle](https://docs.contentrewards.com/api-reference/mcp) mit persönlicher OAuth-Anmeldung. Es gibt keinen Browser-Autopiloten und keinen Serverbetrieb.

**Update und Sicherung.** Beim ersten Start übernimmt das Studio eine vorhandene `state.json` einmalig. Das Original liegt danach unverändert im Ordner `sicherungen` und als `state.json.uebernommen` im Studio-Ordner. Für die Rückkehr zu einer älteren Version das Studio beenden und `state.json.uebernommen` wieder in `state.json` umbenennen. Seitdem entstandene Clips und Uploads kennt die alte Version nicht, vor einem Upload deshalb YouTube Studio prüfen.

**Zurück vor die neue Suche.** Die Datenbank hat ihr Format behalten, die vorherige Version öffnet sie ohne Umbau. Vor dem Wechsel unter **KI & Kosten** die Freigabe **Ton der ganzen Aufnahme** ausschalten und speichern, denn die alte Version kennt sie nicht und kann die KI-Einstellungen sonst nicht lesen. Zusätzlich mit `--sichern` eine Sicherung anlegen. Ohne Codewechsel genügt es, Themensuche auf **Ohne KI** und Feinschnitt auf **Aus** zu stellen.

Eine Sicherung anlegen oder einsetzen, während das Studio geschlossen ist:

```powershell
.\.venv-studio\Scripts\python.exe -m studio --sichern
```

```powershell
.\.venv-studio\Scripts\python.exe -m studio --wiederherstellen "$env:LOCALAPPDATA\ClipSmelt\Studio\sicherungen\DATEI.sqlite3"
```

**Löschen.** Ein lokal gelöschter Clip verliert Dateien, Fassungen und Transkript. Kostenbuchungen und Upload-Belege bleiben, damit kein zweiter Upload entsteht. Videos auf YouTube und Einreichungen bleiben unberührt.

Nach dem ersten Start im Repository testen. Die Suite nutzt FFmpeg und simulierte Anbieterantworten. Sie lädt nichts hoch.

```powershell
.\.venv-studio\Scripts\python.exe -m pip install pytest
.\.venv-studio\Scripts\python.exe -m pytest -q studio
```

In der alternativen Umgebung mit uv lauten die Testbefehle wie folgt.

~~~powershell
uv pip install --python .\.venv-studio-313\Scripts\python.exe pytest
.\.venv-studio-313\Scripts\python.exe -m pytest -q studio
~~~

## Abnahme am fertigen Export

Der Abnahmelauf prüft eine fertige MP4 ohne ihr Studio-Projekt gegen einen Abnahmekatalog. Er misst zuerst selbst: Format, Tonpegel, abschnittsweise erkannte Sprache und die aus den Bildern zurückgelesenen Texte. Erst danach vergleicht er mit den Anmerkungen des Katalogs. Alles läuft lokal. Es wird nichts hochgeladen und nichts neu gerendert.

Katalog, Medien und Berichte liegen außerhalb des Repositorys. Der Bericht enthält erkannten Text und wird im Repository abgelehnt. Die maschinenlesbaren Sollzustände stehen in `studio/abnahme/kriterien.json`, ohne Zeiten und ohne Medien.

**Alter Export als Gegenprobe.** Der Lauf muss die bekannten Fehler finden.

```powershell
.\.venv-studio\Scripts\python.exe -m studio.acceptance --reference "D:\Abnahme 20VC\alter Export.mp4" --manifest "D:\Abnahme 20VC\abnahmekatalog.json" --report "D:\Abnahme 20VC\Berichte\baseline.json"
```

```bash
python -m studio.acceptance --reference "$REF" --manifest "$CASES" --report "$OUT/baseline.json"
```

**Neuer Export.** Im Studio die Kampagne wählen, das Original laden, 33:23 bis 34:01 schneiden, die beiden Kürzungen „over ten thousand“ und „it's definitely over“ unter **Schnitt** im Vergleich bestätigen und die MP4 über **Speichern unter …** ablegen. Dann mit dem alten Export vergleichen. Die Stellen des Katalogs werden im neuen Export anhand des Gesprochenen wiedergefunden, nicht anhand der alten Zeiten.

```powershell
.\.venv-studio\Scripts\python.exe -m studio.acceptance --reference "D:\Abnahme 20VC\alter Export.mp4" --candidate "D:\Abnahme 20VC\neuer Export.mp4" --manifest "D:\Abnahme 20VC\abnahmekatalog.json" --logo "D:\Abnahme 20VC\logo.png" --report "D:\Abnahme 20VC\Berichte\vergleich.json"
```

```bash
python -m studio.acceptance --reference "$REF" --candidate "$NEW" --manifest "$CASES" --report "$OUT/vergleich.json"
```

**Beide Medienläufe mit einem Befehl.** Das Begleitpaket außerhalb des Repositorys entpacken. Es enthält `Kataloge` und `Referenzen`. Der Befehl prüft jeden Katalog für sich, nennt je Lauf den Rückgabewert und schreibt `uebersicht.md` mit allen Einträgen. Ein Fehler in einem Lauf stoppt den anderen nicht.

```powershell
.\.venv-studio\Scripts\python.exe -m studio.acceptance --package "D:\Abnahme 20VC\Paket" --reports "D:\Abnahme 20VC\Berichte"
```

Nach dem Neuschnitt die neuen Exporte ergänzen. Der Name vor dem Gleichheitszeichen ist der Katalog ohne Endung.

```powershell
.\.venv-studio\Scripts\python.exe -m studio.acceptance --package "D:\Abnahme 20VC\Paket" --reports "D:\Abnahme 20VC\Berichte" --new "A=D:\Abnahme 20VC\A neu.mp4" --new "B=D:\Abnahme 20VC\B neu.mp4" --logo "D:\Abnahme 20VC\logo.png"
```

- **A** aus dem freigegebenen Original von 33:23 bis 34:01 schneiden, **B** aus der wiedergefundenen Originalpassage. Alte Exporte nie erneut als Quelle verwenden.
- Die freie Suche mit leerer Schnittliste ist ein eigener Test. Wählt sie eine andere Geschichte, zählt das nicht als neuer Vergleich zu B.

**Was neu gemessen wird.** Die Hervorhebung eines Betrags liest der Lauf Bild für Bild aus der Farbe und vergleicht sie mit dem Pegelanstieg des gesprochenen Worts. Bis 0,25 s gilt sie als gleichzeitig, über 0,5 s Vorlauf als Fehler, dazwischen bleibt der Punkt offen. Ein gedehntes Wort mit einer Pause darin wird auf beiden Seiten einzeln erkannt, weil Whisper einen doppelten Anlauf sonst glättet. Nach der Ansage zählt der Einsatz des Gesprächs als eigener Anfang.

Pfade mit Leerzeichen in Anführungszeichen setzen. Das Laufwerk ist beliebig. `--model` wählt Größe oder Ordner des lokalen Whisper-Modells. `--recognizer "PROGRAMM {media} {out} {start} {end}"` nimmt stattdessen ein anderes lokales Erkennungsprogramm, das eine JSON-Datei mit `words` (`w`, `s`, `e`) schreibt. `--logo` vergleicht das Logo im Bild mit der freigegebenen PNG. Die Original-PNG genügt, der Lauf bereitet sie wie das Studio auf. Ohne die Angabe bleibt dessen Herkunft offen.

Jede Zeile des Berichts nennt Prüfung, alte und neue Zeit, Beobachtung, Verfahren, Messwerte, Sollzustand und eines von vier Ergebnissen.

| Ergebnis | Bedeutung |
|---|---|
| bestanden | gemessen und in Ordnung |
| fehlgeschlagen | gemessen und nicht in Ordnung |
| manuell offen | nicht messbar oder nicht eindeutig, ein Mensch hört und sieht nach |
| blockiert | Sprachmodell, Texterkennung oder Datei fehlen. Der Bericht nennt den Befehl für die Wiederholung |

Der Lauf trennt zwei Aussagen. **Prüfergebnis** sagt, ob die Prüfung funktioniert hat, beim alten Export also „Fehler wie erwartet erkannt“. **Urteil zur Datei** sagt, ob die MP4 freigabefähig ist. Beim alten Export lautet es „nicht freigabefähig“.

| Rückgabewert | Bedeutung |
|---|---|
| 0 | Referenz: Fehler wie erwartet erkannt. Neuer Export: alles gemessen und ohne Befund |
| 1 | Neuer Export mit Fehlern. Referenz: Die Prüfung weicht von den Anmerkungen des Katalogs ab oder konnte einen angemerkten Fehler nicht nachweisen |
| 2 | Datei fehlt, falsche Referenz oder blockiert |
| 3 | Neuer Export ohne Fehler, aber mit Punkten für die Hör- und Sichtprüfung |

Ein angeforderter Lauf ohne Referenz endet nie erfolgreich. Die abschließende Hör- und Sichtprüfung ersetzt der Lauf nicht.

**Vorhandene Clips mit Szenenkopie.** Nach dem nächsten Rendern, etwa über **Untertitel rendern**, vergleicht das Studio den fertigen Ton mit den Untertiteln. Meldet es **Anlauf doppelt zu hören**, dort **Stelle erneut erkennen** wählen, die Wörter übernehmen und rendern. Danach steht die Kürzung unter **Schnitt** zum Vergleich. Liegt ein Untertitelwort über der Stelle, vorher mit **↔** dessen Beginn und Ende berichtigen.

**Ältere Projekte ohne Szenenkopie.** Clips aus früheren Versionen haben keine `scene.mp4` im Clipordner. Untertitel und Schnitt lassen sich dort nicht neu rendern. Die Originaldatei in derselben Kampagne erneut laden und den Bereich neu schneiden. Passende Whisper-Transkripte kommen aus dem Cache, die neue Prüfung läuft dabei vollständig. Ohne Original bleibt die Prüfung der vorhandenen MP4 mit dem Abnahmelauf.

## Abnahme unter Windows

Die Entwicklung lief unter Linux. Diese Punkte sind dort nicht prüfbar und stehen unter Windows noch aus.

| Prüfung | Erwartung |
|---|---|
| `Start-Studio.cmd` in neuer und vorhandener Umgebung | Installation läuft durch, Browser öffnet sich. Ein zweiter Start meldet „Das Studio läuft bereits" |
| Update mit vorhandener `state.json` | Alte Clips, Profile und Uploads sind sichtbar, die Sicherung liegt in `sicherungen` |
| Testclip ohne Internet | Vorschau mit Bild, Ton und Untertiteln |
| Werbehinweis mit Windows-Stimme | Deutsch und Englisch hörbar, eigene WAV hat Vorrang. Die Länge der SAPI-Ausgabe wird gemessen, die Ansage liegt in einer hörbaren Pause oder im Vorlauf |
| Zweite Erkennung mit dem installierten Whisper-Modell | Ein doppelter Anlauf und ein kurzer Zwischenruf einer echten Aufnahme erscheinen als Vorschlag oder ergänzter Untertitel. Die Tests stellen die Erkennung unter Linux mit erzeugten Tönen nach |
| Abnahmelauf mit Pfaden mit Leerzeichen auf einem zweiten Laufwerk | Bericht entsteht am angegebenen Ort, der alte Export endet mit „Fehler wie erwartet erkannt“ |
| Neuer 20VC-Export aus dem Original | Vergleichslauf ohne „fehlgeschlagen“, danach vollständig anhören und ansehen |
| Schlüssel speichern, Studio neu starten, löschen | Anzeige „gespeichert", nach dem Löschen fehlt `openai.dpapi`, die Konten bleiben verbunden |
| Speichern unter …, Originaldatei erneut auswählen | Falsche Datei wird abgelehnt, die richtige setzt den Auftrag fort |
| Videoordner auf anderes Laufwerk, Laufwerk trennen | Eigene Meldung für fehlendes Laufwerk, keine Dateien gelöscht |
| Automatische Suche mit echtem Podcast, leerer Schnittliste und einem Clip | Suchbericht mit Abdeckung, geprüften Stellen und Kosten, ein Gewinner mit Begründung. Die Auswahl selbst ansehen |
| Leere Suche, **Erneut suchen** und **Trotzdem als Entwurf übernehmen** | Zeiten spielen die Aufnahme ab, der Entwurf trägt den Einwand als offenen Punkt |
| Feinschnitt: annehmen, ablehnen, rückgängig, erneut prüfen | Ton, Bild und Untertitel folgen, Abgelehntes bleibt abgelehnt |
| Paketlauf mit beiden Katalogen auf einem zweiten Laufwerk | Rückgabewerte A = 0, B = 0, `uebersicht.md` mit 22 Katalogeinträgen |
| Studio während eines Stapels beenden | Nach dem Neustart bleiben fertige Clips, nur der Rest läuft |

Zusätzlich die Suite in der installierten Umgebung ausführen:

```powershell
.\.venv-studio\Scripts\python.exe -m pytest -q studio
```

```powershell
.\.venv-studio-313\Scripts\python.exe -m pytest -q studio
```
