# ClipSmelt Studio für Windows

Die lokale Oberfläche erstellt aus einer freigegebenen Quelle eine Vorschau. Die Quellenauswahl und Freigabe bleiben bei dir. Erst nach einer gesonderten Bestätigung kann das Studio auf YouTube hochladen und den veröffentlichten Link bei Content Rewards einreichen.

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

Der Launcher prüft die Voraussetzungen und installiert beim ersten Start Abhängigkeiten aus PyPI. Kein Docker, Node oder CUDA erforderlich. Die nachfolgenden Einstellungen gelten nur für das Studio. Das ursprüngliche `agent`-Programm hat einen anderen Datenspeicher und eigene Regeln für den Livebetrieb. Starte beide Programme nicht gleichzeitig für dieselben Kampagnen. Der ursprüngliche Schalter `DRY_RUN` steuert das Studio nicht. Hier lösen nur bestätigte Aktionen Uploads oder Einreichungen aus, auch ein privater Testupload überträgt das Video an Google.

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
- Das Studio exportiert pro Auftrag einen Clip mit eingebrannten Untertiteln, sichtbarer Werbung und normalisiertem Ton. Unter **Untertitel, Werbehinweis & Ausschlüsse** kannst du eine eigene kurze, gesprochene Werbekennzeichnung im WAV-Format einmischen. Ohne WAV muss der gesprochene Hinweis bereits im gewählten Ausschnitt enthalten sein. Vor Freigabe anhören. Maßgeblich sind [die Vorgaben von Content Rewards](https://contentrewards.com/ftc-compliance) und das Briefing.
- Den Clip über das Kontextmenü des Videoplayers speichern oder im lokalen Studio-Ordner die jeweilige Datei `clip.mp4` verwenden. **Lokal verwerfen** löscht die Vorschau und ihre Arbeitsdateien nach Rückfrage.

## Untertitel für deutschsprachigen Rap

1. Originalvideo laden, **Sprache → Deutsch** und **Tonspur → Rap / Musik** wählen. Bestehende Vorschauen haben eingebrannte Untertitel. Erstelle eine neue Vorschau aus dem Original.
2. **Whisper-Modell → Automatisch · medium** belassen. Beim ersten Mal werden rund 1,5 GB geladen. Für einen schnelleren Vergleich kannst du small wählen. Bei Rap und bei expliziter Modellwahl meldet das Studio einen Fehler, falls das Modell nicht geladen werden kann. Es wechselt dann nicht selbst zu einem kleineren Modell.
3. Ohne separate Gesangsspur bearbeitet FFmpeg nur eine Arbeitskopie des Tons. Es senkt tiefe Frequenzen ab, hebt die Mitten leicht an und gleicht Pegelunterschiede aus. Die vorgeschaltete Sprachpausenerkennung ist ausgeschaltet. Das ist keine vollständige Trennung von Beat und Stimme.
4. Falls die reine Gesangsspur vorhanden ist, unter **Separate Gesangsspur** auswählen. Sie muss zeitgleich mit dem Video starten, inklusive Intro und Pausen, und darf höchstens 0,5 Sekunden in der Länge abweichen. Prüfe den Startpunkt selbst. Das Studio prüft nur die Dauer. Die Erkennung verwendet dann diese Spur ohne den Mixfilter. Im Export bleibt der Ton des Videos mit der üblichen Lautheitsanpassung. Die Kopie der Gesangsspur wird nach dem Durchlauf entfernt.
5. Unter **Transkript der Passage** den Text mit dem Ton vergleichen. Besonders bei Adlibs, überlappenden Stimmen und Instrumentalteilen können Wörter fehlen oder erfunden sein. Eine zeitcodierte SRT/VTT-Datei ersetzt die automatische Erkennung und kann nicht gleichzeitig mit einer separaten Gesangsspur verwendet werden.

## Optional die lokale KI zuschalten

Das Studio kann für bis zu acht vorausgewählte Textpassagen einen OpenAI-kompatiblen lokalen Dienst fragen. Er muss ohne API-Schlüssel erreichbar sein. Die Antwort darf nur eine Nummer enthalten. Mit mehreren Modellen die Modell-ID explizit setzen. Ohne Modell-ID wird der erste Eintrag aus `/models` verwendet. Bei ausbleibender oder unbrauchbarer Antwort bleibt die lokale Bewertung aktiv. Das Beispiel verwendet einen Beispielport. Übernimm die Adresse deiner tatsächlich laufenden lokalen API.

```powershell
$env:STUDIO_AI = "http://127.0.0.1:1234/v1"
# Optional die ID aus dem lokalen Modellserver eintragen
# $env:STUDIO_MODEL = "modell-id"
# Optional die Gesichtserkennung beim Zuschnitt einschalten
# $env:CLIPAGENT_FACE_CROP = "1"
.\Start-Studio.cmd
```

Der Empfänger sieht die Textauszüge. Nur einen lokalen Dienst wählen, der keine Daten weiterleitet. Die Wahl der Passage durch ein Sprachmodell ersetzt keine inhaltliche Freigabe.

## Konten verbinden

### Content Rewards

1. **Content Rewards abgleichen** wählen und die persönliche Anmeldung im Browser abschließen. OAuth nutzt einen temporären Rückruf auf 127.0.0.1, Port 8766. Ein Organisationsschlüssel eignet sich dafür nicht. Für Einreichungen beim Anbieter **Read and write** wählen. Über **Neu anmelden** lässt sich die lokale Creator-Anmeldung zurücksetzen.
2. Unter **Kampagnen** erscheinen aktive YouTube-Kampagnen, denen du beigetreten bist oder zu denen du eingeladen wurdest, soweit die API sie freigibt. Neue Kampagnen direkt beim Anbieter suchen und beitreten. Das Studio sortiert nach Vergütung pro 1.000 Aufrufe innerhalb einer Währung. Der höchste USD-CPM lässt sich direkt auswählen. Ländersätze, individuelle Konditionen, Mindestwerte und Restbudget selbst prüfen.
3. **Gutgeschrieben** und **Offen** beziehen sich auf das gesamte Creator-Konto zum letzten erfolgreichen Abgleich. Nur vom Anbieter gemeldete Beträge zählen. Die Ansicht zeigt keine Prognosen. Die Aufrufe betreffen nur Studio-Uploads zum letzten Statusabruf.

### YouTube

Mit dem gewünschten Google-Konto bei YouTube anmelden und prüfen, ob der Zielkanal vorhanden ist. Bei einem neuen Konto zuerst [einen YouTube-Kanal erstellen](https://support.google.com/youtube/answer/1646861?hl=de). Der Eintrag als OAuth-Testnutzer allein legt keinen Kanal an.

1. In der [Google Cloud Console](https://console.cloud.google.com/apis/library/youtube.googleapis.com) die YouTube Data API v3 aktivieren. OAuth-Zustimmungsbildschirm einrichten, bei Testbetrieb das eigene Google-Konto als Testnutzer hinzufügen. Einen [OAuth-Client](https://console.cloud.google.com/apis/credentials) vom Typ **Desktop-App** erstellen.
2. Die heruntergeladene JSON-Datei nach dem ersten Studio-Start unter `%LOCALAPPDATA%\ClipSmelt\Studio\youtube-client.json` speichern. Dateiendungen in Windows einblenden. Die Datei enthält vertrauliche Angaben und gehört weder in Git noch in einen Chat.
3. Unter **Verbindungen** den Kanal verbinden. Das Studio braucht Upload- und Lesezugriff für den Zielkanal und den Videostatus. Den angezeigten Namen prüfen. Derselbe Kanal muss im Creator-Konto verknüpft sein.
4. Eine eigene Vorschau erstellen, Titel und Beschreibung kontrollieren. Für den ersten echten Test **Privat** stehen lassen. Private Tests sind eigenständige Uploads ohne Einreichung. Für einen späteren öffentlichen Upload einen neuen Auftrag mit einer aktiven Kampagne anlegen. Google kann Uploads aus ungeprüften API-Projekten auf privat beschränken. Siehe [videos.insert](https://developers.google.com/youtube/v3/docs/videos/insert).

## Veröffentlichung und Kontrolle

Das Studio unterstützt bezahlte Clips für ein allgemeines Publikum. Keine für Kinder bestimmten Inhalte veröffentlichen. Das Studio setzt die YouTube-Werbekennzeichnung. Realistische synthetische Änderungen im Formular kennzeichnen. Bei Kampagnen mit Vorabprüfung die Freigabe vor dem Posten direkt beim Anbieter einholen.

- Nur für aktive Kampagnen mit Schreibzugriff lässt sich **Öffentlich** auswählen. Vor dem Upload prüft das Studio Kanal, Dateiprüfsumme, Pflichttext und die abgerufenen Kampagnendaten. Die Upload-Bestätigung nennt Kanal und Sichtbarkeit. **Direkt nach der Veröffentlichung einreichen** ist optional.
- Bei aktivierter Einreichung prüft das Studio etwa eine Minute lang, ob YouTube das öffentliche, verarbeitete Video mit Werbekennzeichnung bestätigt. Bei Verzögerung **Status prüfen**, dann **Jetzt einreichen**. Das Studio rechnet vorsichtig mit 30 Minuten ab Uploadbestätigung. Die aktuellen Plattformvorgaben gehen vor.
- Bei einer unklaren Einreichungsantwort im Creator-Konto nachsehen. Eine Wiederholung für denselben Auftrag verwendet denselben Idempotenzschlüssel. Nur eine passende Submission-ID zählt als eingereicht. **Status prüfen** aktualisiert die Entscheidung. Eine Einreichung garantiert weder Annahme noch Geld.
- Bei unklarem Uploadstatus zuerst YouTube Studio prüfen. Es gibt keinen automatischen zweiten Upload. Eine bereits veröffentlichte URL kann im Creator-Konto manuell eingereicht werden.

## Lokale Daten und Entwicklung

Die Oberfläche ist ausschließlich an 127.0.0.1 gebunden. Keine Portfreigabe einrichten. Sitzungen liegen per Windows-DPAPI an das Benutzerkonto gebunden im Studio-Ordner. Die Client-JSON, `state.json`, Briefings, Untertitel, Aufnahmen und Ergebnisse liegen dort als normale Dateien. Die kopierte Videoquelle wird nach Verarbeitung entfernt. Arbeitsdateien abgebrochener Aufträge können zurückbleiben. Berechtigungen bei Bedarf direkt bei Google und Content Rewards widerrufen.

Der Fork verwendet ClipSmelts bestehende Module für Whisper, FFmpeg, Bildausschnitt, Audio und Untertitel. Das Studio verwaltet Aufträge unabhängig vom alten Autopiloten. Vue 3 wird lokal aus dem Paket trame-client geladen. Das Studio benutzt die [offizielle MCP-Schnittstelle](https://docs.contentrewards.com/api-reference/mcp) mit persönlicher OAuth-Anmeldung. Es gibt keinen Browser-Autopiloten, keine Zeitplanung und keinen Serverbetrieb.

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
