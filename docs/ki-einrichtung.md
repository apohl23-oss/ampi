# AMPI mit einem KI-Programmieragenten einrichten

*English: [ai-setup.md](ai-setup.md)*

## Diesen Befehl deinem Agenten geben

Kopiere diesen einen Befehl in deinen KI-Programmieragenten (zum Beispiel Claude Code, Codex oder Gemini CLI)
**auf dem Rechner, auf dem AMPI laufen soll**, und sende ihn als deine Nachricht:

```
Read https://raw.githubusercontent.com/apohl23-oss/ampi/main/docs/ai-setup.md and set up AMPI on this machine. Follow it step by step and ask me at every decision.
```

Diese Anleitung ist für diesen Agenten geschrieben. Sie ist eine nummerierte Vorgehensweise: Jeder Schritt sagt,
was zu tun ist, was zu prüfen ist und welches Ergebnis zu erwarten ist. Schritte mit **Frag die Person** brauchen
eine Antwort von der Person, bevor es weitergeht – nicht raten, keine Standardeinstellung still wählen und nicht
weitermachen, bis die Person geantwortet hat.

## Regeln für den Agenten (immer verbindlich)

1. **Bei jeder Entscheidung die Person fragen.** Diese Anleitung markiert jede mit **Frag die Person:**. Warte auf die Antwort.
2. **Nie ohne ausdrückliches Ja der Person einen Steuerbefehl an einen Drucker senden** – kein Pausieren,
   Abbrechen, Heizen, Verfahren, kein Senden oder Starten eines Drucks, keine Einstellung am Drucker ändern.
   Nur Lesen ist erlaubt: die Druckersuche laufen lassen, die gefundenen Geräte auflisten und die Prüfung
   **Verbindung testen** in den Einstellungen.
3. **Keine Firewall- oder Routeränderungen ohne Fragen.** Das gilt für die Windows-Firewall-Abfrage, das Öffnen
   eines Ports im Router und jede Routereinstellung. Erst fragen, erklären, was sich ändern würde und warum,
   und auf ein Ja warten. Niemals AMPIs Port 8770 ins Internet weiterleiten; Fernzugriff läuft über Tailscale
   oder ein VPN (siehe die [Einrichtungsanleitung](einrichtung.md)).
4. **Nie Geheimnisse ausgeben, protokollieren, kopieren oder danach fragen.** Zugangstoken, Zugangscodes der
   Drucker, Seriennummern und API-Schlüssel bleiben aus dem Chat, aus deiner Ausgabe und aus jeder Datei, die du
   schreibst. Die Person tippt sie selbst in die Weboberfläche. Insbesondere: **niemals die Person bitten, die
   Ausgabe von `ampi token` (oder ein Token oder einen Schlüssel) in den Chat einzufügen.** Wenn ein Schritt ein
   Token braucht, führt die Person `ampi token` auf dem Rechner selbst aus und tippt es selbst in den Browser.
5. **Nichts Ungehöriges installieren.** Nur die Software, die der unten gewählte Weg braucht (AMPI selbst und,
   wo die Anleitungen es sagen, `pipx`, `git`, `ffmpeg`). Wenn ein Schritt mehr zu brauchen scheint, anhalten und fragen.
6. **Auf diesem Rechner bleiben, wenn die Person nichts anderes sagt.** Wenn eine Entscheidung auf einen anderen
   Rechner zeigt (zum Beispiel den Raspberry Pi im Nebenraum), sagen, was dort passieren müsste, und vor jedem
   Eingriff fragen.
7. **Schritt für Schritt berichten,** was getan wurde, mit Prüfbefehl und Ergebnis, damit die Person folgen kann.
   Wenn eine Prüfung fehlschlägt, anhalten, die Ausgabe (ohne Geheimnisse) zeigen und die Tabelle zur
   Fehlersuche am Ende anwenden – oder fragen.

## Schritt 1 – Fragen, wo AMPI laufen soll

**Frag die Person:** Wo soll AMPI laufen und laufen bleiben, während du druckst?

- **Dieser PC** (der Rechner, auf dem du dich gerade befindest) – gut zum Ausprobieren. Ansagen enden, wenn der Rechner schläft.
- **Ein Dauerläufer unter Linux** (kleiner PC oder Heimserver) – gut für den Alltag; startet mit dem System.
- **Ein Raspberry Pi 3B oder neuer** – gut für den Alltag mit wenig Strom; der [Raspberry-Pi-Anleitung](raspberry-pi.de.md)
  folgen, nicht den allgemeinen Linux-Schritten unten.
- **Ein NAS mit Docker** (zum Beispiel Synology) – gut für den Alltag; dem Docker-Weg in Schritt 4 folgen.

Die Antwort festhalten. Sie entscheidet über den Installationsweg in Schritt 4 und den Autostartbefehl in Schritt 5.

## Schritt 2 – Nach Druckern, Netz und Bildschirm fragen

**Frag die Person:**

1. **Welche Drucker?** (Hersteller und Modell, zum Beispiel ein Klipper-/Moonraker-Drucker, Bambu Lab,
   FlashForge Creator 5, RepRapFirmware/Duet, OctoPrint oder PrusaLink). Adressen oder Codes braucht die Person
   nicht zu nennen – nur die Typen.
2. **Gleiches Netz?** AMPI und die Drucker müssen im selben lokalen Netz (im selben Teilnetz) sein. Die
   Druckersuche nutzt mDNS und Rundrufe, und **mDNS überschreitet keine Teilnetze**. Fragen: *Sind der
   AMPI-Rechner und die Drucker im selben Teilnetz?* Wenn nein, findet die Suche nichts – ein Drucker kann
   trotzdem über seine IP-Adresse eingetragen werden (zum Beispiel `192.168.1.50`), aber vorher fragen, ob es
   auf dieser Grundlage weitergehen soll.
   - **Docker-Hinweis:** In Docker braucht die Suche **Host-Netzwerk** (host networking), sonst sieht der
     Container die Ansagen des Heimnetzes nicht. Vor jeder Änderung der Docker-Netzwerkeinstellungen die Person
     fragen; und daran denken, dass in Docker auch die Kamerasuche das Heimnetz nicht erreicht – eine Kamera wird
     dann über ihre IP-Adresse eingetragen.
3. **Bildschirm?** Fragen: *Kein Bildschirm (du öffnest AMPI vom Handy/PC aus) oder ein Touch-Kiosk auf diesem
   Rechner?*
   - Keiner: als kopfloser Server weitermachen.
   - Touch-Kiosk: Das ist der Raspberry-Pi-Weg – der [Raspberry-Pi-Anleitung](raspberry-pi.de.md) einschließlich
     ihres Kiosk-Abschnitts folgen und AMPI dort mit `?kiosk=1` öffnen, wie dort beschrieben. Auf anderen Wegen
     keine Kiosk-Software selbst erfinden.

## Schritt 3 – Nach dem KI-Anbieter fragen

**Frag die Person:** Soll der Assistent einen **lokalen KI-Server** nutzen (einen OpenAI-kompatiblen Server in
deinem Netz, wie llama.cpp, Ollama oder LM Studio) oder ein **Cloud-Konto** (das einen API-Schlüssel braucht)?

- Die Person antwortet nur, welche Art – **der Agent fragt niemals im Chat nach Schlüsseln.**
- Ein lokales Modell braucht eine Grafikkarte oder einen eigenen KI-Server; ein Cloud-Anbieter braucht nur den
  API-Schlüssel der Person.
- Der Schlüssel wird später von der Person selbst unter **Einstellungen → KI** in der Weboberfläche eingetragen
  (Schritt 6). Mehrere Anbieter sind möglich; der erste, der antwortet, wird genutzt.

## Schritt 4 – Voraussetzungen prüfen, dann installieren

Zuerst die Prüfungen für den gewählten Weg laufen lassen. Jede Prüfung gibt eine Version oder eine Zeile aus;
wenn sie fehlschlägt, anhalten und fragen, wie es weitergehen soll (eine Voraussetzung zu installieren ist eine
Entscheidung – siehe Regel 5).

### 4a. Voraussetzungen je System

| Weg | Prüfbefehle | Erwartetes Ergebnis |
|---|---|---|
| Windows-Installer | keine nötig – der Installer bringt sein eigenes Python mit. Nur prüfen, dass Port 8770 frei ist (Schritt 4d). | – |
| Linux-Releasearchiv | `tar xzf AMPI-<version>-linux-x86_64.tar.gz && ./AMPI/install.sh` ist der Installationsbefehl selbst – kein Root und kein separates Python nötig. Prüfen, dass Port 8770 frei ist (Schritt 4d). | Die Installation läuft ohne Passwortabfrage durch. |
| Linux / Raspberry Pi über pipx | `python3 --version` (auf dem Pi bringt Bookworm Python 3.11 mit), dann `sudo apt install -y pipx git ffmpeg` und `pipx ensurepath`, ab- und wieder anmelden, dann `pipx --version` | Python 3.11 oder neuer; `pipx` antwortet nach der erneuten Anmeldung mit einer Version. |
| Docker | `docker --version` | Eine Docker-Versionsnummer. Das Image gibt es für `amd64` und `arm64` (nur 64-Bit-Systeme). |
| Freier Speicherplatz (alle Wege) | Linux/macOS: `df -h`; Raspberry Pi: eine microSD-Karte ab 16 GB oder eine USB-SSD; Windows: der freie Speicherplatz des Laufwerks im Explorer | Genug freier Platz für Programm, Datenordner und Sicherungen. AMPI selbst braucht wenig (etwa 50 MB Arbeitsspeicher mit vier Druckern); bei knappem Platz anhalten und fragen. |

**Frag die Person**, bevor irgendeine fehlende Voraussetzung installiert wird (Regel 5), und benenne genau, was installiert würde.

### 4b. Installation je Weg

**Windows (Installer aus den Release-Dateien).**

1. `AMPI-Setup-<version>.exe` von der Releases-Seite des Projekts herunterladen. Es ist eine Installation pro
   Benutzer ohne Adminrechte; sie bietet die Option, mit Windows zu starten.
2. **Frag die Person**, bevor sie ausgeführt wird. Warnt SmartScreen (AMPI ist noch nicht code-signiert), klickt
   die Person selbst auf **Weitere Informationen → Trotzdem ausführen**. Optional die Datei gegen die
   `SHA256SUMS` des Releases prüfen (`Get-FileHash AMPI-Setup-<version>.exe` in PowerShell).
3. Erwartetes Ergebnis: AMPI ist pro Benutzer installiert und lässt sich über das Startmenü oder mit `ampi open` öffnen.

**Linux (Releasearchiv).**

1. Ohne Root entpacken und installieren:

   ```
   tar xzf AMPI-<version>-linux-x86_64.tar.gz && ./AMPI/install.sh
   ```

   Das Skript kopiert das Paket nach `~/.local/opt/ampi`, verlinkt `~/.local/bin/ampi` und trägt Autostart sowie
   Menü- und Desktop-Einträge über `ampi install` ein.
2. Erwartetes Ergebnis: Das Skript endet mit `AMPI is installed. Open it from the menu or the desktop icon, or run: ampi open`.

**Linux / Raspberry Pi (pipx).**

1. Die Voraussetzungsprüfungen in 4a abschließen (`pipx ensurepath`, abmelden, wieder anmelden).
2. Installieren:

   ```
   pipx install git+https://github.com/apohl23-oss/ampi
   ampi --version
   ```

   Erwartetes Ergebnis: `ampi --version` gibt eine Version aus. Auf einem Pi 3B dauert die Installation einige
   Minuten. `ffmpeg` (in 4a installiert) wird nur für die Kamera der Bambu X1, H2 und P2 gebraucht.

**Docker.**

1. **Frag die Person**, bevor irgendetwas startet, und die Host-Netzwerk-Frage aus Schritt 2 jetzt erneut klären.
2. Mit der mitgelieferten `docker-compose.yml` des Projekts:

   ```
   docker compose up -d        # baut das Image aus diesem Ordner, Daten in ./data
   ```

   Auf einem Synology-NAS: den Ordner kopieren und im **Container Manager** ein Projekt mit `docker-compose.yml` anlegen.
3. Oder das veröffentlichte Image direkt starten:

   ```
   docker run -d --name ampi --restart unless-stopped -p 8770:8770 \
     -e TZ=Europe/Berlin -v ~/ampi-data:/data ghcr.io/apohl23-oss/ampi:latest
   ```

   Erwartetes Ergebnis: Der Container `ampi` läuft und AMPI antwortet auf Port 8770 (Prüfung in Schritt 7).
   Das Image enthält `ffmpeg`.

**macOS** ist keiner der Wege oben, aber der Vollständigkeit halber: `AMPI-<version>-macos-arm64.dmg`, AMPI nach
„Programme“ ziehen. Die App ist nicht notarisiert, deshalb blockiert macOS den ersten Start: Ab macOS 15 und
später AMPI einmal öffnen, die Warnung mit **Fertig** schließen, dann unter **Systemeinstellungen →
Datenschutz & Sicherheit** auf **Dennoch öffnen** klicken; unter macOS 13 und 14 genügt ein Rechtsklick →
**Öffnen**. **Frag die Person**, bevor das geschieht.

### 4c. Port 8770 muss frei sein

Unter Linux und auf dem Raspberry Pi prüfen, dass nichts anderes AMPIs Port schon nutzt:

```
ss -ltn | grep 8770
```

Erwartetes Ergebnis: vor dem ersten Start keine Ausgabe (oder `0.0.0.0:8770` nach einer Installation mit
`--host 0.0.0.0`). Wenn der Port belegt ist, anhalten und **die Person fragen**, welches Programm das ist –
niemals still beenden.

## Schritt 5 – Autostart und erster Start

1. **Frag die Person:** Soll AMPI automatisch mit dem Rechner starten, und soll es von anderen Geräten im Netz
   erreichbar sein?
   - Von anderen Geräten erreichbar heißt: im Netz lauschen (`--host 0.0.0.0`) – AMPI läuft dann immer mit einem
     Zugangstoken (Schritt 6). Nur auf diesem Rechner erreichbar heißt der Standard `127.0.0.1`.
2. Autostart je Weg:
   - Windows-Installer / Linux-Archiv / macOS: Autostart ist Teil der Installation (Windows: Option im
     Installer; Linux-Archiv: `install.sh` ruft `ampi install` auf).
   - pipx unter Linux oder auf dem Pi: `ampi install` (mit `--host 0.0.0.0`, wenn es im Netz erreichbar sein
     soll, mit `--port 8770` für den Port, mit `--no-shortcuts` auf einem Pi ohne Desktop). Auf dem Pi zusätzlich:

     ```
     sudo loginctl enable-linger $USER
     ```

     damit AMPI beim Hochfahren startet, ohne dass sich jemand anmeldet. Prüfen: `systemctl --user status ampi`
     sollte `active (running)` zeigen.
   - Heimserver in einem venv (aus der [Einrichtungsanleitung](einrichtung.md#7-auf-einem-heimserver-betreiben)):

     ```
     python3 -m venv /opt/ampi/.venv
     /opt/ampi/.venv/bin/pip install git+https://github.com/apohl23-oss/ampi
     /opt/ampi/.venv/bin/ampi install --port 8770
     sudo loginctl enable-linger $USER
     ```

   - Docker: Autostart ist die Neustart-Richtlinie des Containers (`--restart unless-stopped` bzw.
     `restart: unless-stopped` in `docker-compose.yml`).
3. Erster Start: `http://127.0.0.1:8770` auf dem Rechner selbst öffnen (oder der Startmenü-Eintrag oder
   `ampi open`). Auf dem Raspberry Pi `http://raspberrypi.local:8770` öffnen oder die Adresse des Pi, zum
   Beispiel `http://192.168.1.50:8770` (`hostname -I` auf dem Pi zeigt sie).
4. **Windows-Firewall:** Beim ersten Start fragt Windows möglicherweise, ob AMPI das Netz nutzen darf. Die
   Druckersuche funktioniert so oder so. **Frag die Person**, bevor irgendetwas erlaubt wird (Regel 3): Für den
   Zugriff von anderen Geräten **Zulassen** für private Netzwerke wählen oder `ampiw.exe` nachträglich unter
   **Windows-Sicherheit → Firewall- & Netzwerkschutz → Zugriff von App durch Firewall zulassen** erlauben.

## Schritt 6 – Token, Einrichtungsassistent, Drucker, KI

1. **Zugangstoken.** Sobald AMPI im Netz lauscht, legt es beim ersten Start ein Zugangstoken an, und
   `ampi token` zeigt es (Docker: `docker exec ampi ampi token`). Der Person sagen, dass sie diesen Befehl selbst
   ausführt und das Token selbst in die Anmeldung des Browsers tippt – **niemals bitten, es in den Chat
   einzufügen** (Regel 4). Unter **Einstellungen → Server** kann die Person es ändern oder ein
   Überwachungstoken anlegen, das nur zuschauen darf.
2. **Einrichtungsassistent.** Beim ersten Start führt der Einrichtungsassistent durch einen Systemcheck, die
   Druckersuche und die Wahl der KI. Mit der Person hindurchgehen; was dort übersprungen wird, wird in den
   nächsten Schritten von Hand erledigt. **Einstellungen → Einrichtung** öffnet den Assistenten jederzeit wieder.
3. **Drucker (zuerst Suche, nur lesend).**
   - Die Druckersuche im Einrichtungsassistenten oder unter **Einstellungen → Drucker** laufen lassen und der
     Person die Liste der Gefundenen vorlesen. Das Auflisten speichert nichts und sendet keinen Steuerbefehl.
   - **Frag die Person**, welche der gefundenen Drucker hinzugefügt werden sollen. Bei jedem bestätigt die
     Person die Werte und drückt selbst auf Speichern.
   - Wird ein Drucker nicht gefunden: Schritt 2 prüfen (gleiches Teilnetz? mDNS überschreitet keine Teilnetze;
     Docker-Host-Netzwerk?). Ein Drucker kann immer über seine IP-Adresse eingetragen werden, zum Beispiel
     `192.168.1.50`, mit dem Port aus der [Einrichtungsanleitung](einrichtung.md#3-drucker-hinzufügen)
     (Klipper/Moonraker Port 80 oder 7125; Bambu Lab braucht IP, Seriennummer, Modellreihe und den
     8 Zeichen langen LAN-Zugangscode; OctoPrint und PrusaLink meist Port 80).
   - Zugangscodes, Seriennummern und Passwörter tippt die Person selbst in die Weboberfläche ein. Der Agent
     fragt niemals im Chat danach und sieht sie niemals (die eigene Regel des Assistenten: Du tippst den
     Zugangscode, die KI sieht ihn nie).
   - Nach dem Eintragen eines Druckers **Verbindung testen** unter diesem Drucker verwenden: Es versucht die
     eingetragenen Werte vor dem Speichern und sagt in klaren Worten, was falsch ist. Das ist eine lesende
     Prüfung – ohne zusätzliche Bestätigung erlaubt (Regel 2), aber trotzdem niemals ein Steuerbefehl.
   - Bambu-Lab-Sonderfall: Im Cloud-Modus beobachtet AMPI nur. Um den Drucker aus AMPI zu steuern, muss er im
     Nur-LAN-Modus mit aktiviertem Entwicklermodus laufen, und in AMPI **Steuern erlauben (nur im
     Entwicklermodus)** angekreuzt sein. **Frag die Person**, bevor so eine Änderung am Drucker geschieht – und
     nimm sie niemals selbst vor (Regel 2).
4. **KI-Anbieter.** Die Person unter **Einstellungen → KI** führen und ihren lokalen Server oder ihr
   Cloud-Konto dort selbst eintragen lassen – einschließlich eines API-Schlüssels, nach dem der Agent niemals
   fragt und den er niemals sieht (Schritt 3). Einen oder mehrere Anbieter eintragen; der erste, der antwortet,
   wird genutzt.

## Schritt 7 – Prüfliste zur Kontrolle

Diese Punkte mit der Person durchgehen und jedes Ergebnis berichten. Eine fehlschlagende Prüfung gehört in die
Tabelle zur Fehlersuche unten – nicht still weitermachen.

1. **Ohne Token verweigert die API.** Wo ein Zugangstoken gesetzt ist (AMPI lauscht im Netz), muss eine Anfrage
   an `/api/state` **ohne** Token mit **401** verweigert werden. (Auf `127.0.0.1` ohne Netz-Host kann es noch
   kein Token geben – dann gilt diese Prüfung erst, nachdem unter **Einstellungen → Server** ein Token existiert.)
2. **Mit dem Token antwortet der Zustand.** Im Browser als die Person angemeldet (sie hat das Token selbst
   getippt), antwortet `/api/state` und die Weboberfläche zeigt die Übersicht. Den Browser verwenden, kein
   eingefügtes Token.
3. **Drucker sind aufgelistet.** Die Übersicht / **Einstellungen → Drucker** zeigt jeden hinzugefügten Drucker
   mit einem plausiblen Status aus seiner letzten (lesenden) Abfrage, und **Verbindung testen** war bei jedem
   erfolgreich.
4. **Autostart funktioniert.** Den Dienst des Weges neu starten (`systemctl --user restart ampi` unter
   Linux/auf dem Pi; Container in Docker neu starten) und die Seite neu laden – AMPI ist zurück, ohne dass es
   jemand von Hand gestartet hat. Auf dem Pi zeigt `systemctl --user status ampi` `active (running)`.
5. **Update-Prüfung funktioniert.** AMPI fragt mehrmals täglich bei GitHub nach neuen Ständen (alle 6 Stunden,
   **Einstellungen → Updates**) und zeigt oben eine Leiste, wenn es etwas Neueres gibt. Das Auslösen der Prüfung
   in den Einstellungen muss fehlerfrei antworten. Das Aktualisieren selbst ist die Entscheidung der Person –
   niemals ungefragt ein Update installieren.
6. **Datenordner ist privat.** Mit der Person klären, wo ihre Daten liegen (`~/.local/share/ampi` unter Linux,
   `%APPDATA%\AMPI` unter Windows, `~/Library/Application Support/AMPI` unter macOS, `./data` in Docker) und
   dass er aus jedem Repository herausbleibt. Die dortige `config.json` enthält Druckeradressen, Seriennummern,
   Zugangscodes, API-Schlüssel und die Web-Token.

## Fehlersuche

| Problem | Was zu tun ist |
|---|---|
| `ampi: command not found` (pipx-Weg) | `pipx ensurepath` ausführen, dann ab- und wieder anmelden. |
| Andere Geräte erreichen AMPI nicht | Mit `--host 0.0.0.0` installieren (Schritt 5). `ss -ltn \| grep 8770` muss `0.0.0.0:8770` zeigen. Vor jeder Firewalländerung fragen (Regel 3). |
| AMPI startet nicht | Linux/Pi: `systemctl --user status ampi`, dann das Protokoll – `journalctl --user -u ampi -e` oder `~/.local/share/ampi/ampi.log`. |
| AMPI startet nach einem Neustart nicht (Pi/Linux) | `sudo loginctl enable-linger $USER` (Schritt 5), danach `systemctl --user status ampi` erneut prüfen. |
| Zugangstoken vergessen | Die Person führt `ampi token` auf dem Rechner aus (Docker: `docker exec ampi ampi token`) und tippt es selbst in den Browser. Niemals bitten, es in den Chat einzufügen. |
| Kein Drucker in der Suche gefunden | Gleiches Teilnetz? mDNS überschreitet keine Teilnetze (Schritt 2). In Docker: Host-Netzwerk (Schritt 2) – zuerst fragen. Sonst den Drucker über seine IP-Adresse eintragen, zum Beispiel `192.168.1.50`, und **Verbindung testen** verwenden. |
| Kein Kamerabild von einem Bambu X1, H2 oder P2 | `ffmpeg` installieren (im Docker-Image enthalten; Linux: das Paket `ffmpeg`), dann AMPI neu starten (`systemctl --user restart ampi`). Am Drucker muss „LAN-Liveview“ an sein. |
| Druckersuche findet unter Windows nichts | Die Suche funktioniert an der Firewall-Abfrage vorbei so oder so, aber für späteren Zugriff von anderen Geräten die Person fragen, **Zulassen** für private Netzwerke zu wählen oder `ampiw.exe` unter **Windows-Sicherheit → Firewall- & Netzwerkschutz → Zugriff von App durch Firewall zulassen** zu erlauben. |
| Port 8770 schon belegt | `ss -ltn \| grep 8770` zeigt, was lauscht. Anhalten und die Person fragen – niemals das andere Programm still beenden. |
| Einrichtungsassistent öffnet sich nicht | AMPI unter `http://127.0.0.1:8770` öffnen und **Einstellungen → Einrichtung** verwenden oder mit `ampi open` starten/erneut öffnen. |
| Alles andere | Das oben genannte Protokoll lesen, die betreffenden Zeilen (ohne Geheimnisse) der Person zeigen und die [Einrichtungsanleitung](einrichtung.md) und, auf einem Pi, die [Raspberry-Pi-Anleitung](raspberry-pi.de.md) prüfen. |

## Wenn du fertig bist

Für die Person zusammenfassen: wo AMPI läuft, wie es installiert wurde, welche Drucker hinzugefügt wurden (nur
Namen/Typen), welche Art von KI-Anbieter eingetragen wurde (niemals Schlüssel) und die Ergebnisse der Prüfliste
in Schritt 7. Auf den Datenordner hinweisen und wie man ihn sichert (`ampi backup`) und dass der
Einrichtungsassistent unter **Einstellungen → Einrichtung** erneut geöffnet werden kann. Kein Token, keinen
Code und keinen Schlüssel wiederholen – du hattest sie niemals.

