<p align="center"><img src="docs/images/banner.png" alt="AMPI – AI Multi-Printer Interface" width="100%"></p>

# AMPI – AI Multi-Printer Interface

**Eine lokale Leitwarte für deine 3D-Drucker.** AMPI überwacht Klipper-/Moonraker-Drucker (z. B. Snapmaker U1),
Bambu-Lab-, FlashForge-Creator-5- und RepRapFirmware-Drucker (Duet) im Heimnetz, sagt an, was passiert, beantwortet Fragen über eine **lokale oder Cloud-KI**, prüft
G-Code vor dem Druck und lässt sich per Sprache steuern. Aktionen, die die KI vorschlägt, laufen erst nach deiner
Bestätigung; nur das Licht schaltet sie sofort.

Läuft unter Windows, macOS, Linux und in Docker (z. B. auf einer Synology-NAS). Die Weboberfläche funktioniert am
PC, auf dem Tablet und auf dem Handy und lässt sich auf iPhone, iPad und Android als App installieren. Deutsch und Englisch, neun Designs.

**Website:** [apohl23-oss.github.io/ampi](https://apohl23-oss.github.io/ampi/?lang=de) · *English: [README.md](README.md)*

<p align="center">
  <a href="https://youtu.be/AeyfjxqMCLA"><img src="docs/images/video-014-de.jpg" alt="Was ist neu in AMPI 0.14 und wie richtest du es ein – Video auf YouTube ansehen" width="720"></a><br>
  <sub><b><a href="https://youtu.be/AeyfjxqMCLA">▶ AMPI 0.14: Was ist neu &amp; Einrichtung – Marlin über USB, OctoPrint, PrusaLink, Kameras, Touch-Kiosk (7 Min.)</a></b> · <a href="https://youtu.be/oLNlVH4oe10">englische Fassung</a></sub><br>
  <sub><b><a href="https://youtu.be/il0qHSPaf4o">▶ Bestellung per Mail → 31 Minuten später gedruckt: n8n und AMPI an vier Druckern (1½ Min.)</a></b> · <a href="https://youtu.be/VFsuDoOS_LI">englische Fassung</a></sub><br>
  <sub><b><a href="https://youtu.be/EmdoMfAEJuw">▶ AMPI 0.7.3 installieren &amp; einrichten (10 Min.)</a></b> · <a href="https://youtu.be/KBVh2iVfN08">englische Fassung</a></sub><br>
  <sub><b><a href="https://youtu.be/MsozBH2BYew">▶ Filament-Bibliothek: Spulen anlegen, Rest wiegen, Druckkosten kennen (3 Min.)</a></b> · <a href="https://youtu.be/UW2Cul22lc8">englische Fassung</a></sub><br>
  <sub><b><a href="https://youtu.be/yNwjJXP6W90">▶ AMPI wacht über deine Drucker: Kamera, Spulen, Spaghetti-Alarm (1 Min.)</a></b> · <a href="https://youtu.be/X2BAPu5THcc">englische Fassung</a></sub><br>
  <sub><b><a href="https://youtu.be/Vnq9tIv56ho">▶ Neu in 0.6: Senden &amp; Drucken, Warteschlange, Bausteine (4 Min.)</a></b> · <a href="https://youtu.be/qtNMDzXlkog">englische Fassung</a></sub><br>
  <sub><b><a href="https://youtu.be/Yuraj-hM5Hw">▶ 90-Sekunden-Tour auf YouTube ansehen</a></b> · <a href="https://youtu.be/RVM1ihFxMTY">englische Fassung</a></sub><br>
  <sub><b><a href="https://youtu.be/IWhwrrILRDo">▶ Neu in 0.3: Auto-Update, Filament-KI &amp; Objekte überspringen (3 Min.)</a></b> · <a href="https://youtu.be/lJMP6BFibm4">englische Fassung</a></sub>
</p>

![AMPI in Aktion: Übersicht, Designs, Geräteansicht und G-Code-Prüfung (Demo-Modus)](docs/images/ampi-demo.gif)

**Ohne Drucker ausprobieren:** `ampi serve --demo --open` startet AMPI mit fünf simulierten Druckern (druckt,
pausiert mit Meldung, bereit) und Beispieldateien für die G-Code-Prüfung. Die simulierten Bambu-Lab-Drucker nehmen auch
gesendete Dateien, Warteschlangen und das Filament eines AMS-Fachs an.

## Funktionen

- **Einrichtungs-Assistent** – beim ersten Start führt dich Ampi, ein kleiner Helfer, durch die Einrichtung: ein
  kurzer Systemcheck, der Fehlendes (etwa `ffmpeg`) unter Windows und macOS selbst installiert und unter Linux den
  Befehl zeigt, die Suche nach deinen Druckern im Heimnetz (Bambu Lab, Klipper/Moonraker, FlashForge, Duet, OctoPrint,
  PrusaLink oder über die Adresse, dazu Marlin-Boards am USB-Anschluss) und die Wahl der KI: auf diesem Rechner (Ollama, LM Studio oder llama.cpp; Ollama samt passendem Modell
  auf Wunsch installiert) oder dein ChatGPT-Abo. *Einstellungen → Einrichtung* öffnet ihn jederzeit wieder, und Ampi
  bleibt dir als Gesicht des Chats erhalten.
- **Übersicht** – Status, Fortschritt, Restzeit, Schicht, Temperaturen (mehrere Köpfe und Kammer), Filament mit Farbe,
  AMS-Plätze, Kamerabild – die eigene Kamera des Druckers, eine USB-Webcam oder ein Raspberry-Pi-Kameramodul am
  Rechner, auf dem AMPI läuft, oder eine Netzwerkkamera über RTSP/RTSPS, gefunden mit ONVIF (siehe
  [Drucker](#drucker) und die [Einrichtungsanleitung](docs/einrichtung.md#eine-usb-kamera-am-computer-auf-dem-ampi-läuft)).
  Jede Druckerkarte trägt eine Statuslampe: grün druckt, bernstein pausiert, rot Fehler. Ein
  Tipp auf die Karte öffnet den Drucker in der Steuerung, ein Tipp auf das Kamerabild zeigt es groß und live: als
  flüssiger Stream (5 Bilder pro Sekunde, bis 15 unter *Einstellungen → Live-Kamera*) über eine einzige
  Kameraverbindung pro Drucker, egal wie viele Geräte zuschauen.
- **Kamera-Berater** – ein Drucker ohne Kamera zeigt, wo eine Kamera hingehört (Position und Winkel, Licht, Schärfe,
  Auflösung, Kabelweg), und Links, die auf Printables, MakerWorld und Thingiverse nach einer Halterung suchen. Mit
  Kamera lässt *Kamerabild prüfen* dein Bildmodell ein Standbild beurteilen – Bett und Düse sichtbar, Schärfe,
  Licht, Hintergrund – und behält ein bestandenes Bild als Referenzbild des Druckers
  ([Einrichtungsanleitung](docs/einrichtung.md#die-kamera-gut-platzieren)). Neu in 0.14.
- **Not-Aus** – ein roter Knopf auf jeder Seite stoppt alle Drucker auf einmal: jeder Druck abgebrochen, jede Heizung
  aus, Vorheizen beendet, Warteschlangen angehalten. Klipper- und RepRapFirmware-Drucker lassen sich auch hart
  stoppen (M112).
- **Sicherheitsregeln und Druckersperre** – ein Regelwerk für jeden Knopf, die KI, MCP-Clients und die Warteschlange:
  kein Heizen, Bewegen oder Starten bei einem nicht erreichbaren Drucker oder ohne frische Daten, und ein Drucker
  lässt sich sperren, solange du daran arbeitest. Pause, Abbrechen, Heizungen aus und der Not-Aus gehen immer durch.
- **Ansagen** – Druckstart, -ende, Pause, Abbruch, Fehler, Meilensteine, Temperaturprobleme, Wartung, Drucker nicht
  erreichbar. Ruhezeit mit Ausnahme für kritische Meldungen. Gesprochen vom Browser, einem OpenAI-kompatiblen
  TTS-Server, ElevenLabs oder einem beliebigen Befehl per SSH.
- **Fehlererkennung** – Meldungen der eingebauten Erkennung der Drucker (Snapmaker U1: Spaghetti, Fremdkörper auf
  dem Bett, Reste, verheddertes Filament; Bambu: HMS-Meldungen und Kamera-KI) werden angesagt und mit Kamerabild
  gespeichert.
- **Unabhängige Bilderkennung und KI-Wächter** – prüft auf Wunsch während des Drucks das Kamerabild jedes Druckers,
  mit einem KI-Modell mit Bildeingabe oder einer selbst betriebenen Obico-ML-API, und zeigt die letzte Prüfung auf der
  Karte. Der Wächter verfolgt außerdem den Verlauf jedes Drucks (Stillstand, Spule geht aus) und schreibt am Ende
  einen Bericht mit Vorschlägen für den nächsten Druck.
- **G-Code-Prüfung** – vor dem Druck liest AMPI `.gcode` und geslicte `.3mf` und meldet falsches Druckerprofil, Druck
  außerhalb des Bauraums, Temperaturen außerhalb des Materialbereichs oder des Bereichs, den die geladene Spule nennt
  (Bambu-Lab-AMS-Fächer, Snapmaker-RFID-Etiketten), kalte Extrusion, zu hohen Volumenstrom,
  fehlendes Filament, fehlende Deck-/Bodenschichten, abgeschnittene Dateien und mehr. Auf Wunsch mit KI-Gutachten.
- **Druckkosten** – dieselbe Prüfung rechnet aus, was ein Druck kostet: Filament je Material, Strom, Maschine,
  Verschleißteile, KI-Überwachung, Fehldruck-Zuschlag, Arbeit, Verpackung und Versand, Aufschlag, Netto- und
  Bruttopreis, in 13 Währungen. Mit eigenen Preisen; recherchierte Demo-Preise zum Start sind dabei.
- **KI-Chat und Sprachsteuerung** – jeder OpenAI-kompatible Server (llama.cpp, Ollama, LM Studio, OpenAI, Gemini …)
  oder Claude. Mehrere Anbieter bilden eine Rückfallkette. Die KI kennt den Live-Zustand aller Drucker, schaut sich
  auf die Frage, wie ein Druck aussieht, das Kamerabild an und ist auf jeder Seite einen Tipp entfernt. Sie schaltet
  das Licht eines Druckers oder aller Drucker sofort und schlägt eine Referenzfahrt zur Bestätigung vor (MCP-Clients
  schlagen beides vor). Braucht sie eine Entscheidung, fragt sie mit Antwortknöpfen – 🟢 empfohlen, 🟡 prüfen,
  🔴 ablehnen – oder du schreibst eine eigene Antwort; 💡-Vorschläge passend zu deinen Druckern starten ein Gespräch
  mit einem Tipp. Der Assistent kann auch im Heimnetz nach Druckern suchen (und zeigt dabei auch solche, die AMPI noch
  nicht steuern kann), eine Einrichtungskarte für einen unterstützten Drucker zeigen, den du dann selbst verbindest – du
  gibst den Zugangscode ein, die KI sieht ihn nie –, den Kompatibilitätsbericht eines Druckers erklären, eine Korrektur
  an einer von AMPIs eigenen Druckereinstellungen vorschlagen (vorher eine Sicherung, zehn Minuten lang rückgängig zu
  machen) und einen GitHub-Issue-Entwurf zum Abschicken schreiben, wenn AMPI selbst etwas fehlt. Neu, noch unbestätigt
  (siehe [Kompatibilität](docs/compatibility.md#finding-printers-cameras-of-your-own-and-the-assistant-helps)).
- **Steuerung** – Pause, Fortsetzen, Abbrechen, Heizungen aus, Dateien starten (Klipper, FlashForge, RepRapFirmware);
  geprüfte Dateien senden und drucken (Klipper, RepRapFirmware), mit gewählten Köpfen bzw. AMS-Plätzen
  (Snapmaker U1, Bambu Lab; FlashForge vorerst abgeschaltet, siehe unten). OctoPrint und PrusaLink: Pause,
  Fortsetzen, Abbrechen, Hochladen und Starten (PrusaLink nur, wo die Firmware das Hochladen anbietet);
  Marlin-Boards über USB: Pause, Fortsetzen, Abbrechen und eine Datei von der SD-Karte starten (Stufe 1). Alle drei
  neu, noch unbestätigt.
- **Warteschlange** – je Drucker eine Warteschlange für Serien desselben Teils oder Aufträge aus einem Webshop: nach
  jedem Druck bestätigst du, dass die Platte frei ist, dann startet der nächste; Webhooks melden jeden Druck mit seiner
  Bestellreferenz.
- **Speicher auf dem Drucker** – sehen, was die Karte eines Bambu-Lab-Druckers füllt, Dateien herunterladen und
  löschen und eine Datei von der Karte mit den gewählten AMS-Plätzen erneut drucken; AMPI löscht seine
  eigenen Uploads nach ihrem Druck und auf Wunsch alte Dateien im Cache.
- **Vorheizen mit Materialprofilen** – eine Bestätigung heizt Kopf und Bett für das geladene Filament, bei ABS und
  ähnlichen Materialien auf geschlossenen Druckern mit Aufheizphase des Betts. Profile mit Temperaturbereichen sind
  änderbar, eigene Materialien lassen sich anlegen.
- **Geräteansicht** – wie das Display des Druckers: Temperaturen per Ziffernblock, Lüfter, Geschwindigkeitsmodi
  (Leise, Standard, Sport, Verrückt), Licht, Fahrring für X/Y, Z-Schritte, Referenzfahrt, Extrudieren/Zurückziehen
  und das geladene Filament. Während eines Drucks ist Verfahren gesperrt; die KI kann die Ansicht nicht bedienen.
  Klipper-Drucker zeigen dazu die Ebenheit des geladenen Bettnetzes, den Volumenstrom live in mm³/s, den
  Druckerrechner (CPU-Temperatur, freier Speicher) und die Hotend-Lüfter mit Drehzahl; Bambu-Lab-Drucker die
  Luftfeuchte je AMS.
- **Kalibrierungen, Fragen und Makros** – die Abläufe, die ein Drucker selbst ausführt, nach einer Bestätigung aus der
  Geräteansicht gestartet: Flussdynamik je Kopf beim Snapmaker U1 und je AMS-Platz (oder für die externe Spule allein)
  bei der Bambu-Lab-X1-Serie und dem A1 mini, Heizungsabstimmung, Bettvermessung und Bettausrichtung bei
  RepRapFirmware. AMPI merkt sich jedes Ergebnis mit Datum, eine Flusskalibrierung auch mit dem Filament. Fragt ein
  RepRapFirmware-Makro nach („Ist die Platte frei?“), antwortest du in AMPI, und die Makros des Druckers startest du
  dort auch
  ([Kompatibilität](docs/compatibility.md#calibrations-printer-questions-and-macros)).
- **Manuelles G-Code-Terminal** (eine Erweiterung, aus, bis du sie einschaltest) – G-Code direkt an einen
  Marlin-Drucker über USB oder einen Klipper-Drucker schicken, mit Schnellknöpfen, Verlauf und den Antworten je Befehl
  gebündelt. AMPI prüft jede Zeile vorher gegen den Zustand des Druckers: Während er druckt, gehen nur Abfragen und
  Live-Anpassungen durch, dauerhaft gespeicherte Einstellungen fragen erst nach, und Shell- und WLAN-Passwort-Befehle
  gehen nie durch ([mehr](#manuelles-g-code-terminal)).
- **Regeln mit automatischer Reaktion** – Temperaturgrenzen (Standard: pausieren und Heizungen aus), Abweichung vom
  Sollwert, Heizung ohne Druck, ein Hotend-Lüfter, der sich nicht mehr dreht (Klipper-Drucker mit Drehzahlmesser wie
  der Snapmaker U1), und zu hohe Luftfeuchte im AMS.
- **Wartung und Statistik** – Wartungsplan nach Druckstunden und/oder Tagen, Druckhistorie (SQLite), Erfolgsquote,
  die gesamten Druckstunden des Druckers (Auftragsverlauf von Moonraker, Zähler von FlashForge und neuerer
  Bambu-Firmware oder bei älterer Bambu-Firmware und Duet die eingetragenen Stunden plus die von AMPI erfassten).
- **Auf dem Handy** – das Handy per QR-Code koppeln, den AMPI anzeigt, AMPI wie eine App auf den Home-Bildschirm
  legen und dort Benachrichtigungen bekommen, auch wenn die App geschlossen ist (Web Push, iPhone/iPad ab iOS 16.4,
  Android, Desktop-Browser) – ohne Konto, ohne App-Store, ohne Vermittlungsdienst.
- **Touch-Kiosk** – AMPI im Vollbild auf einem kleinen Touchscreen neben dem Drucker, etwa dem verbreiteten
  5-Zoll-Display mit 800×480 an einem Raspberry Pi: mit eigener Bildschirmtastatur, und angemeldet wird mit einem
  kurzen Code, den du auf einem angemeldeten Handy bestätigst – das Zugangstoken tippst du am Kiosk nie ein
  ([Anleitung für den Raspberry Pi](docs/raspberry-pi.de.md#kiosk-ohne-desktop)). Neu in 0.14.
- **Anbindungen** – Webhooks (JSON, ntfy, Discord, Slack), ein MCP-Server für KI-Clients wie Claude Code und
  Prometheus-Metriken für Grafana.

![Geräteansicht eines Snapmaker U1 im Design Touchscreen Limette](docs/images/device-panel.jpg)

## Kompatibilität

Am echten Gerät getestet: **Snapmaker U1, Bambu Lab X1C mit AMS und zwei A1 mini**. Andere Klipper-Drucker mit
Moonraker und weitere Bambu-Lab-Modelle nutzen dieselben Schnittstellen und sollten funktionieren – die
[Kompatibilitätsliste](docs/compatibility.md) zeigt, was bestätigt ist. Der FlashForge Creator 5 / 5 Pro ist nach
der Community-Dokumentation seiner LAN-Schnittstelle umgesetzt; ein Creator 5 Pro (Firmware 2.0.0 und 2.0.2)
bestätigt die Statusanzeige und die Dateiliste; mit Firmware 2.0.2 nahm er eine aus AMPI gesendete Datei an und
druckte sie mit den gewählten Köpfen, das Senden bleibt vorerst ein begleiteter Test. RepRapFirmware (Duet) ist
nach deren Dokumentation und dem Quellcode von Duet Web Control umgesetzt und noch nicht an einem echten Drucker
getestet.

**Dein Drucker fehlt?** Lade einen anonymisierten Bericht herunter (Steuerung → *Kompatibilitätsbericht* oder
`ampi diagnose`) und eröffne eine [Druckermeldung](https://github.com/apohl23-oss/ampi/issues/new?template=printer-report.yml). Jeder Bericht wird ein automatischer Test – ein Drucker,
der einmal funktioniert, bleibt funktionsfähig.
Fragen, Ideen oder deine Einrichtung zeigen? Dafür gibt es die [Discussions](https://github.com/apohl23-oss/ampi/discussions).

## Installation

| System | Download | Hinweis |
|---|---|---|
| Windows 10/11 | `AMPI-Setup-<version>.exe` | Installation pro Benutzer ohne Adminrechte. Option „Mit Windows starten“. |
| macOS 13+ (Apple Silicon) | `AMPI-<version>-macos-arm64.dmg` | AMPI in „Programme“ ziehen. Die App ist nicht notarisiert, deshalb blockiert macOS den ersten Start: Ab macOS 15 (Sequoia) AMPI einmal öffnen, die Warnung mit **Fertig** schließen, dann unter **Systemeinstellungen → Datenschutz & Sicherheit** auf **Dennoch öffnen** klicken und bestätigen. Unter macOS 13 und 14 genügt Rechtsklick → **Öffnen**. |
| Linux x86_64 | `AMPI-<version>-linux-x86_64.tar.gz` | `tar xzf AMPI-*.tar.gz && ./AMPI/install.sh` – ohne Root. |
| Raspberry Pi 3B oder neuer | `pipx` oder Docker | Schritt für Schritt: [Raspberry-Pi-Anleitung](docs/raspberry-pi.de.md). |
| Docker / Synology | `ghcr.io/apohl23-oss/ampi` | Siehe [Docker](#docker-und-synology). |
| Python 3.11+ | `pipx install git+https://github.com/apohl23-oss/ampi` | Danach `ampi install` für Autostart und Startsymbole. |

### Mit einem KI-Assistenten einrichten

Lässt du lieber einen Programmieragenten die Einrichtung übernehmen, der dich bei jeder Entscheidung fragt? Dann
gib deinem KI-Programmieragenten (Claude Code, Codex, Gemini CLI und ähnlichen) auf dem Rechner, auf dem AMPI
laufen soll, diesen einen Befehl:

```
Read https://raw.githubusercontent.com/apohl23-oss/ampi/main/docs/ai-setup.md and set up AMPI on this machine. Follow it step by step and ask me at every decision.
```

Der Agent richtet AMPI dann Schritt für Schritt ein – du entscheidest, wo es läuft, welche Drucker und welchen
KI-Anbieter du nutzt, und du tippst jedes Token und jeden Schlüssel selbst in die Weboberfläche; der Agent fragt
niemals im Chat danach. Details: [AMPI mit einem KI-Programmieragenten einrichten](docs/ki-einrichtung.md).

**Warnungen unter Windows.** AMPI ist noch nicht code-signiert. Warnt SmartScreen, klicke auf **Weitere Informationen
→ Trotzdem ausführen**. Manche Virenscanner (zum Beispiel Avira) stufen das Setup oder `ampi.exe` als verdächtig ein,
der Windows Defender nicht. Das ist ein Fehlalarm, den unsignierte, mit PyInstaller gepackte Python-Programme häufig
bekommen: Vergleiche die Datei mit den `SHA256SUMS` des Releases (`Get-FileHash AMPI-Setup-<version>.exe` in
PowerShell), erlaube sie dann im Virenscanner und melde sie dem Hersteller als Fehlalarm. Jede Release-Datei und das
Docker-Image tragen außerdem einen signierten Herkunftsnachweis: `gh attestation verify AMPI-Setup-<version>.exe -R
apohl23-oss/ampi` belegt, dass die Datei vom Release-Workflow dieses Repositorys gebaut wurde
([SECURITY.md](SECURITY.md#verifying-a-download)). Beim ersten Start fragt die Windows-Firewall, ob AMPI das Netzwerk
nutzen darf: Die Druckersuche funktioniert so oder so; für den Zugriff vom Handy wähle **Zulassen** für private
Netzwerke ([Einrichtungsanleitung](docs/einrichtung.md), Schritt 3).

Die Downloads liegen auf der **Releases**-Seite dieses Repositorys. Schritt für Schritt von der Installation bis zum
Zugriff vom Handy: **[Einrichtungsanleitung](docs/einrichtung.md)**.

Nach der Installation AMPI über das Startmenü, das Desktop-Symbol oder `ampi open` öffnen. AMPI startet automatisch
mit dem System und lauscht nur auf diesem Rechner (`http://127.0.0.1:8770`). Beim ersten Start hilft dir
Ampi, der Einrichtungs-Assistent, deine Drucker hinzuzufügen und eine KI zu wählen; Drucker lassen sich auch unter
**Einstellungen → Drucker** eintragen.

### Systemvoraussetzungen

| | Nötig |
|---|---|
| Rechner | alles, was läuft, während du druckst: PC, Mac, Heimserver, NAS oder ein [Raspberry Pi 3B oder neuer](docs/raspberry-pi.de.md) |
| Python | 3.11 oder neuer – nur für `pipx`; die Installer und das Docker-Image bringen ihr eigenes mit |
| Arbeitsspeicher | etwa 50 MB mit vier Druckern; eine G-Code-Prüfung braucht kurz etwa die doppelte Dateigröße zusätzlich |
| Kamera der Bambu X1/H2/P2/H3C/P3C, eine USB-Webcam oder eine Netzwerkkamera (RTSP/RTSPS) | `ffmpeg` (im Docker-Image enthalten; Windows: `winget install Gyan.FFmpeg`, macOS: `brew install ffmpeg`, Linux: das Paket `ffmpeg`), danach AMPI neu starten. Unter Windows und macOS installiert ihn der Einrichtungs-Assistent für dich. |
| Kameramodul eines Raspberry Pi | `rpicam-apps` auf dem Pi (AMPI nimmt damit über `rpicam-vid` auf); siehe die [Einrichtungsanleitung](docs/einrichtung.md#eine-usb-kamera-am-computer-auf-dem-ampi-läuft) |
| USB-Seriell-Anschlüsse (Drucker-Boards) auflisten und prüfen | `pyserial` – es ist eine Abhängigkeit des Python-Pakets, der Installer und des Docker-Images, also meist nichts extra zu installieren. Das Auflisten öffnet keinen Anschluss; erst *Prüfen* fragt das Board nach seiner Firmware (M115) |
| Anzeige | ein aktueller Browser – Handy, Tablet oder PC |

Sprache und KI laufen nicht in AMPI selbst, sondern im Browser, auf deinem eigenen Server oder beim KI- oder
Sprachanbieter deiner Wahl. Ein lokales KI-Modell braucht eine Grafikkarte oder einen eigenen KI-Server.

### Befehlszeile

```
ampi open        Oberfläche öffnen; startet AMPI vorher, falls es nicht läuft
ampi install     Autostart und Startsymbole einrichten (--no-autostart, --no-shortcuts, --port)
ampi uninstall   Autostart und Startsymbole entfernen (deine Daten bleiben)
ampi diagnose    anonymisierte Druckerberichte schreiben (--printer, --host, --replay)
ampi serve       Server im Vordergrund starten (--host, --port, --data, --open, --log-file, --demo)
ampi token       Zugangstoken anzeigen (AMPI legt eines an, sobald es im Netz lauscht)
ampi mcp         MCP über stdio für KI-Clients; verbindet sich mit dem laufenden AMPI
ampi backup      Einstellungen, Filamentbibliothek, Verlauf und Warteschlange in eine Datei sichern (--out, --without-secrets)
ampi restore     Daten durch eine Sicherung ersetzen (vorher AMPI beenden; --yes fragt nicht nach)
```

| System | Autostart | Datenordner |
|---|---|---|
| Linux | systemd-Benutzerdienst `ampi.service` (beim Booten mit `sudo loginctl enable-linger $USER`) | `~/.local/share/ampi` |
| macOS | LaunchAgent `io.github.ampi` | `~/Library/Application Support/AMPI` |
| Windows | Verknüpfung im Autostart-Ordner | `%APPDATA%\AMPI` |

`AMPI_DATA` oder `--data` wählen einen anderen Datenordner. Ein vorhandener Datenordner von „Druckwart“ (früherer
Name) wird beim ersten Start übernommen.

### Docker und Synology

```
docker compose up -d        # baut das Image aus diesem Ordner, Daten in ./data
```

Synology: Ordner auf die NAS kopieren und im **Container Manager** ein Projekt mit `docker-compose.yml` anlegen.
Kamerabilder der Bambu X1/H2/P2 brauchen `ffmpeg`, das im Image enthalten ist. Im Container lauscht AMPI im Netz und
legt deshalb beim ersten Start ein Zugangstoken an: `docker exec ampi ampi token` zeigt es.

### Updates

AMPI fragt alle 6 Stunden bei GitHub, ob es etwas Neueres gibt (Einstellungen → Updates), und zeigt es oben in einer
Leiste mit den Änderungen an. Wie es sich aktualisieren kann, hängt von der Installationsart ab, die AMPI selbst
erkennt:

| Installiert als | Verglichen mit | „Jetzt aktualisieren“ |
|---|---|---|
| Git-Checkout | jedem neuen Commit auf `main` | `git pull --ff-only` – nur bei sauberem Checkout auf `main` |
| Quellordner (z. B. aus einem GitHub-Archiv entpackt) | jedem neuen Commit auf `main` | entpackt den neuen Stand über den Ordner und entfernt die Dateien, die es darin nicht mehr gibt; `data` bleibt |
| Python-Paket (pip) | jedem neuen Commit auf `main` | `pip install` des neuen Stands |
| Windows-Installer | Releases | lädt das Setup, prüft es gegen die `SHA256SUMS` des Releases, installiert still und ersetzt dabei die alten Programmdateien |
| Linux-Archiv, macOS-App | Releases | Link zum Release |
| Docker | Releases | zeigt `docker compose pull && docker compose up -d` |

Ein Update wird nie installiert, während ein Drucker druckt oder vorheizt, nur mit dem vollen Zugangstoken und nur
aus dem Repository dieses Projekts. AMPI legt vorher eine Sicherung seiner Daten an (siehe unten), startet danach
von selbst neu (die Drucker merken nichts davon), und die Seite lädt sich neu.

### Sicherung und Wiederherstellung

Eine Sicherung ist eine ZIP-Datei: die Einstellungen, die Filamentbibliothek, der Druckverlauf, die Warteschlange
samt Druckdateien, die Wartungseinträge, dein Farbkatalog, deine eigenen Bausteine, die Kamerabilder zu Ereignissen
und die Lichtshow-Musik. Was AMPI selbst wieder herunterlädt (SpoolmanDB, HMS-Texte) und seine Protokolle bleiben
draußen. Die Datenbank wird in einem stimmigen Stand kopiert, während AMPI weiterläuft.

- **Einstellungen → Sicherung → Sicherung herunterladen** liefert eine Sicherung *ohne* Zugangscodes,
  API-Schlüssel und Token: Die Weboberfläche gibt sie nie heraus. Beim Wiederherstellen bleiben die dann
  eingetragenen erhalten, du sperrst dich also nie aus.
- **`ampi backup`** auf dem Rechner, auf dem AMPI läuft, schreibt eine *vollständige* Sicherung mit allen
  Geheimnissen und der ChatGPT-Anmeldung. Nur ihr Besitzer darf die Datei lesen; bewahre sie so vertraulich auf wie
  den Datenordner. `--without-secrets` schreibt eine zum Weitergeben, `--out` wählt Datei oder Ordner.
- **Wiederherstellen** in der Weboberfläche mit *Aus Datei wiederherstellen …*: AMPI prüft die Datei zuerst und zeigt,
  was sie enthält, startet dann neu und stellt sie wieder her, bevor es irgendetwas anderes öffnet. Nicht, während
  ein Drucker druckt oder vorheizt. Auf der Befehlszeile: AMPI beenden, dann `ampi restore DATEI`.
- **Automatische Sicherungen:** Vor jedem Update und jeder Wiederherstellung legt AMPI eine vollständige Sicherung
  in `backups/` im Datenordner an und behält die letzten 5. Einstellungen → Sicherung listet sie, jede mit
  einem Knopf *Wiederherstellen* – der Weg zurück, wenn ein Update oder eine Wiederherstellung schiefging.
- Eine Datei, die nicht von AMPI stammt, eine beschädigte oder eine von einem neueren AMPI wird abgelehnt, bevor sich
  etwas ändert. Eine Wiederherstellung geschieht ganz oder gar nicht; was sie ersetzt hat, steckt in der automatischen
  Sicherung direkt davor.

Docker: `docker exec ampi ampi backup --out /data/backups/` schreibt eine vollständige Sicherung in das Datenvolume.
Zum Wiederherstellen auf der Befehlszeile den Container stoppen und
`docker compose run --rm ampi ampi restore /data/backups/DATEI` ausführen, oder die Weboberfläche nutzen.

**Umzug auf einen anderen Rechner** – etwa vom Windows-PC auf einen Raspberry Pi, der viel weniger Strom braucht und
für AMPI reicht, oder zurück: auf dem alten Rechner `ampi backup` ausführen, AMPI auf dem neuen installieren, dort
beenden und `ampi restore DATEI` ausführen oder die Datei in der Weboberfläche wiederherstellen. Spulen,
Einstellungen, Verlauf und Warteschlange ziehen mit um; eine Datei in der Warteschlange behält ihren Namen, auch wo
Windows ihn nicht erlauben würde. Eine in der Weboberfläche heruntergeladene Sicherung geht auch, enthält aber keine
Zugangscodes: Die trägst du auf dem neuen Rechner neu ein. Danach prüfen, was zum alten Rechner selbst gehört: die
Schlüsseldatei der Sprachausgabe über SSH (AMPI nennt sie, wenn sie fehlt), eine USB-Kamera und den seriellen
Anschluss einer Marlin-Platine.

## Zugriff vom Handy

AMPI ist eine Web-App. Am einfachsten und sicher erreichst du sie von überall mit [Tailscale](https://tailscale.com):

1. AMPI auf einem Rechner betreiben, der immer läuft (Lauschen auf `127.0.0.1` genügt).
2. `sudo tailscale serve --bg --https=443 http://127.0.0.1:8770` (MagicDNS und HTTPS-Zertifikate müssen im Tailnet
   aktiv sein). Danach ist AMPI unter `https://<rechner>.<tailnet>.ts.net/` erreichbar, nur im Tailnet.
3. Unter **Einstellungen → Server** ein Zugangstoken setzen – `tailscale serve` leitet an `127.0.0.1` weiter, hier
   legt AMPI also keines von selbst an.
4. Handy verbinden: **Einstellungen → Benachrichtigungen & System → Handy verbinden …** zeigt einen QR-Code mit
   AMPIs Adresse (aus `tailscale serve`) und einem Code, der 10 Minuten gilt – nie dem Token. Scannen, und das Handy
   ist angemeldet. Danach *Teilen → Zum Home-Bildschirm* (iPhone, iPad) oder *App installieren* (Android); fragt die
   App vom Home-Bildschirm nach einer Anmeldung (iOS trennt deren Speicher von Safari), den Code eintippen, der neben
   dem QR-Code steht.
5. Benachrichtigungen: in der App **Ereignisse → Benachrichtigungen auf diesem Gerät → Einschalten**. AMPI schickt sie
   selbst, Ende-zu-Ende-verschlüsselt, über den Push-Dienst des Handys (Web Push; Details in
   [ADR 0006](docs/adr/0006-web-push.md)). Sie brauchen HTTPS, genau wie das Mikrofon und der Service Worker, mit dem
   die App auch ohne Verbindung startet.
6. Nach dem Öffnen einmal „Ansagen an“ antippen – iOS gibt Ton erst nach einer Berührung frei.

### Zugangstoken

- **Im Netz nie ohne Token.** Sobald AMPI im Netz lauscht (`--host 0.0.0.0`, Docker), legt es beim ersten Start ein
  Zugangstoken an und speichert es in `config.json`; `ampi token` zeigt es. Solange AMPI im Netz erreichbar ist,
  lässt sich das Token nicht entfernen. Ohne Token – nur auf `127.0.0.1` möglich – kann jeder, der AMPI erreicht,
  deine Drucker steuern.
- **Nur für dich lesbar.** `config.json` enthält die Tokens, die Zugangscodes der Drucker und API-Schlüssel. Unter
  Linux und macOS hält AMPI sie deshalb nur für ihren Besitzer lesbar (600), auch nach jedem Speichern; eine von einer
  älteren Version offener gelassene Datei wird beim nächsten Start eingeschränkt.
- **Überwachungstoken (optional).** Unter **Einstellungen → Server** öffnet ein zweites Token Status, Kamera, Verlauf
  und Statistik, aber kein Steuern, keinen Assistenten und keine Einstellungen – für ein Dashboard oder Home
  Assistant, auch als `Authorization: Bearer <token>`.
- **Raten dauert.** Nach fünf verschiedenen falschen Tokens lässt AMPI diesen Absender vor jedem weiteren Versuch
  warten (1 s, dann jeweils doppelt so lange, höchstens eine Minute). Ein Browser bleibt 30 Tage nach dem letzten
  Besuch angemeldet; der Knopf **Abmelden** oben (Tür-Symbol) beendet das auf diesem Gerät. Ein anderer Reverse-Proxy
  als `tailscale serve` sollte `X-Forwarded-For` setzen, damit AMPI seine Nutzer getrennt zählt.
- **Keine fremden Webseiten.** Die Live-Verbindung (WebSocket), `/mcp` und jede Anfrage, die etwas ändert, nehmen
  nur die Seite von AMPI selbst an, auch ohne Token: Eine andere Webseite im selben Browser kann weder mitlesen noch
  einen Drucker heizen oder Spulen ändern. Programme, die keine Webseitenadresse mitschicken (Home Assistant,
  Skripte, MCP-Clients), betrifft das nicht. Hinter einem Reverse-Proxy, der die Adresse ändert, trägst du die Adresse, unter der du AMPI öffnest, in `config.json` ein:
  `"server": {"allowed_origins": ["https://ampi.example.org"]}`; `tailscale serve` braucht das nicht.
- **Nicht ins Internet.** Den Port von AMPI nicht im Router freigeben; dafür gibt es Tailscale oder ein VPN.
- **Sicherheitslücke gefunden?** Bitte privat melden, nicht als Issue: siehe [SECURITY.md](SECURITY.md).

## Drucker

**Drucker finden:** Die Druckersuche fragt jetzt auch per mDNS und mit den Discovery-Anfragen von FlashForge, Elegoo
(SDCP) und Snapmaker 2.0/J1/Artisan, neben Bambu Labs Ankündigung, einem Scan des eigenen /24-Netzes nach Moonraker und
mDNS-Diensttypen (OctoPrint, PrusaLink, Crealitys eigener Typ, `_http._tcp` für ein Duet). Drucker ohne Treiber in AMPI
(Creality außerhalb von Klipper/Moonraker, Elegoo, Snapmaker 2 und FlashForge-Modelle, die sein
Treiber nicht kennt) werden als *noch nicht unterstützt* aufgelistet, damit du siehst, dass sie gefunden wurden.
OctoPrint-Drucker haben einen Treiber (Kopplung über Application Keys in der Einrichtungs-Karte oder ein
Schlüssel in den Einstellungen) und PrusaLink-Drucker haben einen Treiber (moderne v1-API mit Digest-Anmeldung, Benutzername und dem auf dem Drucker angezeigten Passwort) – neu, noch unbestätigt (siehe Kompatibilitätsliste). Auch Marlin-Drucker über USB haben einen Treiber (Stufe 1: nur per „Verbinden“, SD-Dateiliste und Start/Anhalten/Fortsetzen/Abbrechen, ungeprüfte Starts) – neu, noch unbestätigt;
gespeichert wird nichts, bis du einen Drucker hinzufügst. Dieselbe Suche kann der Assistent im Chat ausführen (siehe
*KI-Chat* oben). Neu, noch unbestätigt – Berichte willkommen
([Kompatibilität](docs/compatibility.md#finding-printers-cameras-of-your-own-and-the-assistant-helps)).

**USB-Geräte am Rechner, auf dem AMPI läuft:** Der Druckerschritt des Einrichtungs-Assistenten (*Einstellungen →
Einrichtungs-Assistent*) listet unter den im Heimnetz gefundenen Druckern die USB-Seriell-Anschlüsse (Drucker-Boards und
Adapter mit einem Hinweis aus dem Chip) und die Kameras an diesem Rechner. Das Auflisten öffnet keinen Seriell-Anschluss
– das würde viele Boards neu starten –, und *Prüfen* neben einem Anschluss fragt das Board dahinter, nur wenn du es
drückst, nach seiner Firmware (M115) und zeigt die Antwort. Eine USB-Kamera für einen Drucker wählst du unter
*Einstellungen → Drucker → USB-Kamera verwenden*. Neu, noch unbestätigt.

**Eine eigene Kamera für jeden Druckertyp:** eine USB-Webcam oder ein Raspberry-Pi-Kameramodul am Rechner, auf dem AMPI
läuft, oder eine Netzwerkkamera über RTSP/RTSPS im Heimnetz, deren Videoströme AMPI über ONVIF ausliest (*Netzwerkkamera
suchen*). Livebild, KI-Wächter und Ereignisbilder nutzen sie wie eine eigene Druckerkamera; aus einer Netzwerkkamera
liest AMPI nur und ändert nie ihre Einstellungen, und ihre Anmeldung bleibt wie jeder Zugangscode verdeckt. Schritt für
Schritt – unter anderem zu `ffmpeg`, `rpicam-apps` und der Gruppe `video` unter Linux – in der
[Einrichtungsanleitung](docs/einrichtung.md#eine-usb-kamera-am-computer-auf-dem-ampi-läuft) und zur
[Netzwerkkamera](docs/einrichtung.md#eine-netzwerkkamera-rtsp--onvif). Neu, noch unbestätigt.

**Verbindung testen** unter jedem Drucker in den Einstellungen probiert die eingetragenen Werte schon vor dem Speichern
aus und sagt in Worten, was nicht stimmt: keine Antwort, Verbindung verweigert, Anmeldung abgelehnt, ein Feld fehlt.
Antwortet unter der Adresse eine andere Druckerart (z. B. ein FlashForge, der als Klipper eingetragen ist), nennt der
Test den passenden Typ.

### Klipper / Moonraker (z. B. Snapmaker U1)

Adresse eintragen (Port 80 über die Weboberfläche oder 7125 direkt zu Moonraker). AMPI erkennt Köpfe, Bett, Kammer,
Lüfter, Filamentsensoren, die Kamera und beim Snapmaker U1 das eingelegte Filament je Kopf, den Bauraum und die
eingebaute Fehlererkennung. Eine Multi-Material-Einheit (Happy Hare v4, AFC mit BoxTurtle, NightOwl, HTLF …) erscheint
mit jedem Gate bzw. jeder Lane als Filamentfach, dem die Filament-Bibliothek Spulen zuweisen kann. Ein Tipp auf ein
Gate oder eine Lane in der Geräteansicht trägt Material und Farbe an der Einheit ein (`MMU_GATE_MAP` bei Happy Hare,
das die Gate-Temperatur behält; `SET_MATERIAL` und `SET_COLOR` bei AFC) – Materialien aus AMPIs Liste, jede Farbe,
von der Einheit zurückgelesen; nicht, solange Happy Hare abgeschaltet ist oder im Spoolman-Modus `pull` läuft.

Temperatursensoren ohne Heizung (auf einem Toolboard, im Elektronikgehäuse, der des Hosts) erscheinen in der
Geräteansicht, und ihr eingeklapptes Feld *MCUs* nennt jeden Mikrocontroller mit Firmware-Version, Wachzeit, erneut
gesendeten und ungültigen Bytes. Ein Drucker mit `kinematics: none`, etwa ein Prüfstand ohne Motoren, bietet keine
Bewegungsknöpfe an.

Die Kamera des U1 macht erst neue Bilder, wenn sie geweckt wurde (`camera.start_monitor`, siehe
`Snapmaker/u1-moonraker`, `components/repeater.py`). AMPI weckt sie, solange jemand das Bild ansieht, und legt sie nach
fünf Minuten ohne Zuschauer wieder schlafen – aber nur, wenn AMPI sie geweckt hat, damit eine offene Snapmaker-App ihr
Bild behält. Wacht die Kamera nicht auf, steht am Bild „Nicht live“ mit der Uhrzeit der Aufnahme.

Die Fehlererkennung des U1 (quelloffen: `Snapmaker/u1-klipper`, `klippy/extras/defect_detection.py`) lässt sich am
Touchscreen oder per G-Code einschalten:

```
DEFECT_DETECTION_CONFIG MAIN_ENABLE=1 CLEAN_BED_ENABLE=1 NOODLE_ENABLE=1 RESIDUE_ENABLE=1
SET_PRINT_PREFERENCES FILAMENT_ENTANGLE_DETECT=1
```

`NOODLE_SENSITIVITY=low|high` (high meldet schon bei 2 von 10 Bildern, low bei 5 von 10). Die Düsenprüfung lässt sich
über keine Schnittstelle einschalten.

**Einen Druck an einen beliebigen Klipper-Drucker senden:** Eine geprüfte `.gcode`-Datei geht per Moonraker-Upload auf
den Drucker und startet mit dem Druckstart von Moonraker – egal, auf welchem Board der Drucker läuft. Die Werkzeuge
drucken so, wie es die Datei sagt (T0, T1 …), und die Bettvermessung gehört zum Start-G-Code des Slicers. Nur der
Snapmaker U1 nimmt zusätzlich einen Kopf je Filament an, siehe unten.

**Einen Druck an den U1 senden:** eine `.gcode`-Datei (der U1 druckt G-Code, kein 3MF) unter **G-Code prüfen** für den
U1 prüfen und *Senden und drucken* drücken. AMPI schlägt für jedes Filament einen Kopf vor – den Kopf aus dem Slicer,
wenn er dieses Material in passender Farbe hält, sonst den Kopf mit diesem Material und der nächsten Farbe –, den du
ändern kannst. Die Datei geht per Moonraker auf den Drucker und startet so wie in Snapmakers eigener App:
`server.files.start_local_print` (WebSocket) mit der Zuordnungstabelle (`MAP_TABLE`, Filament → Kopf, aus
`Snapmaker/u1-klipper`, `klippy/extras/print_task_config.py`), der Bettvermessung (`BED_LEVEL`) und, wenn du
*Flussdynamik vor dem Druck kalibrieren* ankreuzt, der Flusskalibrierung (`FLOW_CALIBRATE`: Der U1 kalibriert dann
jeden Kopf, sobald er zum ersten Mal druckt). So druckt der U1
auch eine für andere Köpfe geslicte Datei mit den gewählten Köpfen, und die G-Code-Prüfung prüft genau diese Köpfe.
Eine Datei, die schon auf dem U1 liegt, startet genauso: *Drucken …* in der Dateiliste des Druckers unter Steuerung
öffnet die G-Code-Prüfung mit derselben Kopfwahl. Bittest du den Assistenten, eine Datei zu drucken, schlägt AMPI die
Köpfe ebenso vor oder nimmt den Kopf, den du nennst, und zeigt sie in der Rückfrage. Am echten U1 bestätigt
(Firmware 2.0.0.205, 14.12.2026): ein Vierfarbdruck mit PLA und PETG kam mit jedem Teil in der richtigen Farbe und im
richtigen Material heraus, und AMPI zeigte bei jedem Wechsel den aktiven Kopf an.

### Bambu Lab

Benötigt IP-Adresse, Seriennummer, Modellreihe und den LAN-Zugangscode (steht am Drucker in den Netzwerk- bzw.
„Nur LAN“-Einstellungen). Laut Bambu-Lab-Dokumentation „Third-party Integration“ bleiben Statusmeldungen per MQTT
für Drittsoftware verfügbar; Steuerbefehle brauchen Bambu Studio/Bambu Connect oder den **Entwicklermodus**.

- **Cloud-Modus (Standard):** AMPI überwacht nur – Status, Temperaturen, AMS, HMS-Meldungen, Kamera. Bambu Handy und
  Bambu Studio funktionieren weiter. Steuertasten und KI-Aktionen sind für diesen Drucker gesperrt.
- **Entwicklermodus:** am Drucker einschalten und in AMPI „Steuern erlauben“ anhaken.
- **HMS-Meldungen und Druckfehler** zeigen den Text von Bambu Lab: Meldet ein Drucker eine, lädt AMPI einmal die
  Texte für sein Modell in AMPIs Sprache und behält sie in `data/hms` (gesendet werden nur die Sprache und das
  Modellkürzel – die ersten drei Zeichen der Seriennummer). *Einstellungen → Drucker → HMS-Texte von Bambu Lab
  laden* schaltet das ab; AMPI zeigt dann den Code und bei einem AMS den Platz.
- **Während eines Drucks** zeigt die Karte, was der Drucker gerade tut – Bett vermessen, aufheizen, Filament
  wechseln – und warum er pausiert (Filament aufgebraucht, vom Nutzer pausiert, Düse verstopft …).

| Reihe | Am Druckerbildschirm |
|---|---|
| X1, H2, P2S | Einstellungen → „LAN Only“ → LAN-Only-Modus einschalten (LAN-Liveview nach Bedarf) → „Developer Mode“ einschalten, Hinweis bestätigen |
| A1, A1 mini | Einstellungen → „LAN Only Mode“ → einschalten → „Developer Mode“ → Hinweis bestätigen → „Enable“ |
| P1 | Einstellungen → WLAN → „Lan Only mode“ → Yes → nach unten → „Developer Mode“ → Hinweis lesen → Enable |

Im Nur-LAN-Modus ist der Drucker nicht mit der Bambu-Cloud verbunden; andere Programme (Home Assistant, Bambu Studio)
müssen ihn dann im LAN mit Zugangscode ansprechen. Kamera: P1/A1/A1 mini direkt (Port 6000), X1/H2/H3C/P2/P3C über
RTSPS (Port 322, „LAN-Liveview“ muss an sein, braucht `ffmpeg`). AMPI findet `ffmpeg` auch neben `ampi.exe` und in
den üblichen Installationsordnern (winget, Chocolatey, Scoop, Homebrew), wenn ein Autostart mit kürzerem PATH läuft.
Bleibt das Bild aus, sagen Druckerkarte und Steuerung, warum: `ffmpeg` fehlt oder LAN-Liveview ist aus; der
Druckerbericht nennt den letzten Fehler von ffmpeg (ohne Adresse und Zugangscode).

**Druck senden (Entwicklermodus):** Eine geslicte 3MF (`.gcode.3mf`, in Bambu Studio oder OrcaSlicer „Geslicte
Druckplatte exportieren“) unter **G-Code prüfen** für den Drucker prüfen und *Senden und drucken* drücken. AMPI schlägt
für jedes Filament einen AMS-Platz vor – gleiches Material, nächste Farbe –, den du ändern kannst, kopiert die Datei auf
den Drucker und startet sie mit dieser Druckplatte und diesen Plätzen, so wie Bambu Studio im LAN-Modus. Vorerst für
Drucker mit einer Düse (nicht H2D/H2C und die Werkzeugwechsler), die externe Spule nur bei Drucken mit einem Filament.
Bestätigt an einem A1 mini (Firmware 01.09.00.00): Die Datei war in 1,4 s auf dem Drucker, er hat den Start angenommen
und aus dem gewählten AMS-Platz gedruckt; ein Zweifarbdruck aus zwei AMS-Plätzen kam in den richtigen Farben heraus.
AMPI vermisst das Bett vor jedem Druck, außer du nimmst den Haken heraus. *Flussdynamik vor dem Druck kalibrieren*
(X1-Serie und A1 mini, nicht mit 0,2-mm-Düse) lässt den Drucker beim Start seine Flussdynamik-Kalibrierung fahren, wie
die gleichnamige Option in Bambu Studio.

**Filament eines AMS-Platzes (Entwicklermodus):** Unter *Steuerung → Gerät → Filament* einen Platz oder die externe
Spule antippen, um Material und Farbe am Drucker einzutragen, etwa für eine Spule ohne RFID-Chip. AMPI schlägt die
Spule vor, die du dem Platz in der Filament-Bibliothek zugewiesen hast, trägt das Material mit Bambus generischem
Profil ein (etwa „Generic PETG HF“) und wählt dessen Flusswert, so wie Bambu Studio; der Drucker bestätigt die
Änderung. Jede Farbe ist möglich. Für Drucker mit einer Düse; an einem A1 mini mit AMS lite bestätigt.

Das kann der Assistent auf Zuruf genauso („an AMS 1 Platz 2 ist jetzt rotes PETG“, „steck Spule Rainbow in Gate 2“),
immer erst nach deiner Bestätigung in AMPI. Auch eine Spule aus der Filament-Bibliothek lässt sich in einen Platz
legen: AMPI trägt Material und Farbe der Spule ein und weist die Spule dort zu, sodass jeder Druck auf sie gebucht
wird – bei Druckern, die das Filament eines Platzes nicht speichern können, etwa dem Snapmaker U1, nur in der
Bibliothek.

Modellreihen in AMPI: P1, A1, A1 mini, X1, P2S, P3C, H2D (auch H2D Pro), H2S, H2C und H3C. Die Reihe bestimmt den
Bauraum für die G-Code-Prüfung und die Temperaturgrenzen beim Vorheizen. Die H2-Generation und die Werkzeugwechsler
H3C und P3C melden Temperaturen in einem neueren Format, das AMPI ausliest; bei H2D und H2C erscheinen beide Düsen
einzeln (rechts und links), jede mit ihrer eigenen externen Spule, bei H3C und P3C der eingesetzte Kopf, die eigene
externe Spule jedes Kopfs und die Feuchte jeder Trocknungszone des eingebauten AMS. Ein Drucker mit zwei Kameras
(H3C) bekommt in der großen Kameraansicht einen Umschalter zwischen Hauptkamera und Vogelperspektive wie in Bambu
Studio; er funktioniert auch bei ausgeschalteter Steuerung. Diese neueren Modelle sind nach Bambu Studio und
ha-bambulab umgesetzt, ohne eigenes Gerät, und an Testerberichten eines P3C, eines H3C und eines H2C geprüft – weitere
Berichte sind willkommen.

### FlashForge Creator 5 / 5 Pro

Die Originalfirmware nutzt intern Klipper, hält Moonraker aber abgeschaltet. AMPI nutzt stattdessen die eigene
LAN-Schnittstelle des Druckers (Port 8898, Kamera auf Port 8080), eine Firmware-Mod ist also nicht nötig:

1. Am Drucker: Einstellungen → Netzwerk → **Nur LAN** → Nur-LAN-Modus einschalten. Die Seite zeigt den **Prüfcode**.
2. In AMPI: *FlashForge-Drucker hinzufügen*, dann IP-Adresse, Seriennummer (Druckereinstellungen unter „Über“ oder
   „Netzwerk“), Prüfcode und Modell eintragen.

AMPI zeigt Status, die vier Köpfe, Bett, Kammer (Pro), das Filament der Materialstation, Lüfter, die Tür (Pro), die
Gesamtzähler des Druckers für Filament und Druckzeit, Vorschaubilder seiner Dateien und des laufenden Drucks sowie die
Kamera. Es kann pausieren, fortsetzen, abbrechen, Temperaturen, Geschwindigkeit und Z-Offset setzen (in kleinen
Schritten, auch während die erste Schicht druckt), das Licht schalten, den Drucker nach dem Druck ausschalten
und Dateien starten, die auf dem Drucker liegen – der Drucker nennt über das Netz nur seine zuletzt verwendeten Dateien
(10 beim Creator 5 Pro), ältere startest du am Drucker selbst.

> **Das Senden von Dateien ist standardmäßig abgeschaltet.** Nachdem AMPI eine Datei gesendet hatte, bot ein
> Creator 5 Pro mit Firmware 2.0.0 sie auf seinem Display als Firmware-Update an – installiere ein solches „Update“
> nicht, falls dein Drucker eines anbietet. Mit Firmware 2.0.2 nahm ein Creator 5 Pro wieder Dateien aus OrcaSlicer an,
> und AMPI sendet sie jetzt auf dieselbe Weise; der Creator 5 Pro eines Testers nahm eine Datei aus AMPI an und
> druckte sie mit den gewählten Köpfen (26.12.2026). Bis weitere Drucke bestätigt sind, ist das noch ein Test: Ab
> Firmware 2.0.2 in den Druckereinstellungen
> **Senden von Dateien testen** einschalten, beim Senden das Display beobachten und bitte erzählen, was passiert ist.
> Während des Tests sendest nur du, über die Sendekarte – die Warteschlange, die KI und MCP-Programme nicht. Wie
> OrcaSlicer kann die Sendekarte beim Start auch die Flusskalibrierung des Druckers anfordern (*Flussdynamik vor dem
> Druck kalibrieren*). Ohne den
> Schalter Dateien mit Flash Studio, OrcaSlicer oder per USB-Stick übertragen; Dateien auf dem Drucker lassen sich
> weiter aus AMPI starten. Die G-Code-Prüfung prüft Dateien für diese Drucker weiterhin.

**Filament eines Kopfs:** Unter *Steuerung → Gerät → Filament* einen Kopf antippen, um Material und Farbe am Drucker
einzutragen. Der Drucker speichert nur seine eigenen 21 Materialien und 24 Farben; AMPI schlägt deshalb die nächsten
zur Spule vor, die du in der Filament-Bibliothek zugewiesen hast, und liest danach zurück, ob der Drucker sie übernommen
hat.

Der Drucker bestätigt jeden Befehl, auch einen, den er nicht ausführt – AMPI liest deshalb jede Änderung zurück und
sagt dir, wenn der Drucker sie nicht übernommen hat. Über diese Schnittstelle lässt sich der Drucker nicht verfahren,
nicht referenzieren und nicht extrudieren, die Köpfe wechseln nur über die Druckdatei (T0–T3), die Lüfter regeln der
Drucker und die Druckdatei (ein Creator 5 Pro hat einen Befehl für den Bauteillüfter bestätigt und den Lüfter aus
gelassen, AMPI zeigt sie deshalb nur an), und Dateien auf dem Drucker lassen sich für die G-Code-Prüfung nicht
herunterladen – prüfe sie unter **G-Code prüfen**. Im Nur-LAN-Modus ist der Drucker
nicht mit der FlashForge-Cloud verbunden. Mit einer Firmware-Mod, die Moonraker einschaltet (z. B. Z-Mod), den Drucker
stattdessen als Klipper/Moonraker eintragen.

Die Schnittstelle ist nach der Community-Dokumentation der Firmware 1.9.2–1.9.8 umgesetzt
([Parallel-7/flashforge-api-docs](https://gitlab.com/parallel-7/flashforge-api-docs)). Ein Creator 5 Pro mit
Firmware 2.0.0 bestätigt Status, Temperaturen, Dateiliste und die Geschwindigkeitsstufen, mit Firmware 2.0.2 auch
den Status beim Aufheizen eines Drucks; Senden und Drucken aus AMPI, Z-Offset, Ausschalten, das Filament eines Kopfs
und die Vorschaubilder sind an einem echten Drucker noch nicht bestätigt. Wenn du einen hast, schick bitte eine [Druckermeldung](docs/compatibility.md#report-your-printer).

### RepRapFirmware (Duet)

Für Duet-2- und Duet-3-Boards und andere Boards mit RepRapFirmware 3.x (z. B. E3D ToolChanger, Railcore, Jubilee).
AMPI verbindet sich wie Duet Web Control: direkt mit dem Board (Standalone) oder, bei einem Duet 3 mit Raspberry Pi
(SBC-Modus), mit dem Duet Software Framework. Welcher Fall vorliegt, erkennt AMPI selbst.

1. **Einstellungen → Drucker → RepRapFirmware-Drucker hinzufügen:** die Adresse, unter der du Duet Web Control
   öffnest, den Port (80, falls nicht geändert) und das Maschinenpasswort, falls eines mit `M551` gesetzt ist.
2. Die Kamera gehört nicht zur Firmware: Gibt es eine, die Kamera-URL aus den Einstellungen von Duet Web Control
   eintragen, zum Beispiel `http://192.168.1.50:8081/0/stream`.

AMPI zeigt Status, Werkzeuge, Bett, Kammer, Lüfter, das geladene Filament und die Filamentsensoren. Es steuert den
Drucker mit den G-Codes, die auch Duet Web Control sendet: Pause (`M25`), Fortsetzen (`M24`), Abbrechen (`M0`, nach
dem Pausieren), Temperaturen (`M568`, `M140`, `M141`), Lüfter (`M106`), Geschwindigkeit (`M220`), Verfahren,
Referenzfahrt, Extrudieren und Dateien aus `0:/gcodes` samt Unterordnern (`M32`). Extrudiert wird nur mit dem
aktiven Werkzeug, und AMPI wechselt nie selbst das Werkzeug, weil ein Werkzeugwechsel die Makros des Druckers
ausführt. Dateien auf dem Drucker lassen sich vor dem Druck prüfen. RepRapFirmware 3.7 liefert HTTP nur, wenn
`config.g` es einschaltet (`M586 P0 S1`); öffnet sich Duet Web Control, ist es an.

**Einen Druck senden:** Eine geprüfte `.gcode`-Datei kommt so nach `0:/gcodes`, wie Duet Web Control sie hochlädt
(`rr_upload` mit CRC32-Prüfsumme am Standalone-Board, `PUT /machine/file/…` im SBC-Modus), und startet mit `M32`. Die
Werkzeuge drucken so, wie es die Datei sagt – die Werkzeuge von RepRapFirmware stehen fest in `config.g` –, und die
Bettkompensation gehört zum Start-G-Code des Slicers. Das gilt auch für Boards anderer Hersteller mit RepRapFirmware.

Umgesetzt nach der RepRapFirmware-Dokumentation und dem Quellcode von Duet Web Control (RRF 3.5 bis 3.7), noch nicht
an einem echten Drucker getestet. Wenn du einen hast, schick bitte eine
[Druckermeldung](docs/compatibility.md#report-your-printer).

## Bausteine

AMPI lässt sich in Teilen erweitern. Ein **Baustein** bringt einen Druckertyp, einen KI-Anbieter, ein Format für
Webhook-Benachrichtigungen, eine Sprachausgabe, eine Spracherkennung, eine Bildprüfung oder – als **Erweiterung** –
einen ganzen Reiter mit, ohne neue AMPI-Version. Was AMPI selbst mitbringt, steht ebenfalls als Baustein in der Liste. Bausteine kommen aus dem
Ordner `plugins` in deinem Datenordner oder aus einem Python-Paket, das einen Entry-Point in der Gruppe
`ampi.plugins` angibt. Den Pfad des Plugin-Ordners zeigt **Einstellungen → Bausteine**. Kopiere einen
Plugin-Ordner dorthin, drücke **Erneut suchen** und schalte den Baustein ein. Danach wählst du ihn dort aus, wo
seine Art eingerichtet wird, etwa als Typ eines Druckers oder als Format eines Webhooks, und seine Felder stehen
im Formular.

Bausteine von außen sind zunächst ausgeschaltet. Eingeschaltet läuft ein Baustein in einem eigenen Prozess, wenn
er das erlaubt: Ein Absturz, ein Hänger oder Speicherhunger trifft dann nur seinen Prozess, und unter Linux mit
Landlock kann er AMPIs Datenordner mit deinen Zugangscodes nicht lesen. Sonst – und unter Windows und macOS, wo
AMPI ihn nicht eingrenzen kann – kann er sie weiterhin lesen; schalte deshalb nur Bausteine ein, denen du
vertraust. Fehlt ein Baustein oder ist er ausgeschaltet, bleibt die
Einstellung stehen: Ein Drucker sagt, warum er nicht verfügbar ist, statt zu verschwinden, und die anderen Arten
sagen es dort, wo du hinschaust.

Auch Erweiterungen sind zunächst ausgeschaltet, AMPIs eigene eingeschlossen und auch nach einem Update; bisher bringt
AMPI eine mit, das [manuelle G-Code-Terminal](#manuelles-g-code-terminal). Ein- und Ausschalten wirkt sofort, ohne
Neustart. Erweiterungen laufen in AMPIs Prozess und erscheinen nur auf Seiten mit vollem Zugriff
([ADR 0011](docs/adr/0011-extensions.md)).

`contrib/plugins/example-printer` ist ein kommentierter Beispieltreiber zum Kopieren; wie `example-notify` (ein
Benachrichtigungsformat), `example-chime` (eine Sprachausgabe), `example-question` (eine Bildprüfung) und
`example-offline` (ein KI-Anbieter) daneben läuft er im eigenen Prozess. Für Plugin-Autoren stehen
die Manifest-Felder, die API-Version und der Vertrag jeder Art in [docs/plugins.md](docs/plugins.md); eine kurze
Anleitung für Nutzer gibt es in [docs/bausteine.md](docs/bausteine.md).

## G-Code prüfen

Unter **G-Code prüfen** eine `.gcode` oder geslicte `.3mf` wählen (geprüft wird die erste Platte) und den
Zieldrucker angeben, oder bei einer Datei auf einem Klipper- oder RepRapFirmware-Drucker „Prüfen“ drücken. *KI-Gutachten anfordern* schickt die Auswertung (ohne Vorschaubild) an die
KI-Anbieter. Die Geometrie (Überhänge, Teilform) sieht die Prüfung nicht.

**Vor jedem Druckstart prüft AMPI die Datei selbst** – egal, ob du „Drucken“ drückst oder der Assistent startet.
Findet die Prüfung Fehler, startet der Druck nicht. Nur du kannst dann in der Steuerung *Trotzdem drucken* wählen,
und die Ereignisliste hält das fest; der Assistent kann es nie. Bei Druckern, deren Dateien AMPI nicht herunterladen
kann (FlashForge), ist diese Entscheidung für Dateien nötig, die schon auf dem Drucker liegen – neue Dateien schickst du
besser aus **G-Code prüfen**, wo die Prüfung gleich mit erledigt ist. Dieselbe
Datei für denselben Druckerzustand wird nur einmal ausgewertet, auch eine große.

**Mehrfarbig:** Die Gramm des Slicers enthalten, was bei jedem Filamentwechsel gespült und auf den Reinigungsturm
gedruckt wird. Die Prüfung zeigt diesen Anteil je Filament und insgesamt (Spülblöcke von Bambu Studio, der
Reinigungsturm der Orca-Familie und von PrusaSlicer) und gibt einen Hinweis, wenn er die Teile übersteigt – mehrere
Kopien auf einer Platte teilen sich dieselben Wechsel.

**Druckkosten:** Unter den Befunden zeigt die Prüfung, was der Druck kostet, Posten für Posten: Filament (nach
Material oder nach dem Preis der Spule, von der gedruckt wird), Strom, Abschreibung der Maschine, Verschleißteile,
KI-Überwachung, Fehldruck-Zuschlag, Arbeit, Verpackung und Versand, dann Selbstkosten, Aufschlag, Netto, MwSt. und
Brutto. Stückzahl, Aufschlag und Währung lassen sich direkt dort ändern; die Preise stehen unter **Einstellungen →
Druckkosten**. Eine Datei, die schon auf dem Drucker liegt, lässt sich mit „Prüfen“ jederzeit neu berechnen. AMPI
bringt Demo-Preise (recherchiert im Dezember 2026) und die Wechselkurse der Europäischen Zentralbank mit; neue Kurse
holt es nur auf Knopfdruck. Was jeder Posten zählt und woher die Demo-Preise stammen: [docs/costs.md](docs/costs.md)
(englisch). Ausprobieren ohne Installation: Die [Projektseite](https://apohl23-oss.github.io/ampi/#price) hat
denselben Rechner mit den Demo-Preisen.

![G-Code-Prüfung mit zwei Warnungen](docs/images/gcode-check.jpg)

## Objekte überspringen

Hat sich ein Teil einer Platte gelöst, während die anderen gut drucken? Während eines Drucks zeigt die **Steuerung**
die Objekte der Datei in einer Draufsicht auf das Druckbett (vorne unten) und als Liste. Tippe die Objekte an, die
wegfallen sollen, und drücke *Ausgewählte überspringen*: Sie werden für den Rest dieses Drucks nicht mehr gedruckt,
die anderen laufen weiter. Übersprungene Objekte sind schraffiert, das gerade gedruckte ist hervorgehoben.

- **Klipper:** braucht `[exclude_object]` in der `printer.cfg` und eine Datei mit beschrifteten Objekten (*Objekte
  beschriften* in PrusaSlicer, OrcaSlicer und SuperSlicer, oder Moonrakers `enable_object_processing: True` unter
  `[file_manager]`). AMPI ändert nichts an der Konfiguration des Druckers.
- **Snapmaker U1: gesperrt.** Nach dem Überspringen kann seine Firmware den Kopf bei der nächsten Pause oder dem
  nächsten Werkzeugwechsel an eine falsche Stelle fahren und den Druck ruinieren
  ([u1-klipper #22](https://github.com/Snapmaker/u1-klipper/issues/22), Firmware 1.6.0 bis 2.1.0). AMPI zeigt die
  Objekte, gibt das Überspringen aber erst frei, wenn eine Firmware mit dem Fix erscheint – ein AMPI-Update bringt
  das dann mit.
- **Bambu Lab** (an einem A1 mini und einem X1C bestätigt): braucht den Nur-LAN-Modus mit Entwicklermodus (wie jeder Steuerbefehl) und
  eine Datei, die mit Objektbeschriftung geslict wurde. AMPI liest die Objekte aus der Druckdatei auf dem Drucker (FTPS, nur lesend);
  Drucke, die über die Cloud oder Bambu Handy gestartet wurden, sind dort oft nicht erreichbar – das sagt AMPI dann.
- RepRapFirmware und FlashForge folgen später.

Jedes Überspringen wird gegen den gerade laufenden Druck geprüft (Auftrag und Datei), überspringt nie die letzten
verbliebenen Objekte (dann lieber abbrechen) und braucht eine Bestätigung. Der Assistent und MCP-Clients können
Objekte auflisten und das Überspringen vorschlagen; du bestätigst es in AMPI wie jede andere Aktion.

## Sicherheitsregeln und Druckersperre

Jeder Befehl läuft durch dieselben Regeln, egal woher er kommt – ein Knopf, der Assistent, ein MCP-Client, ein
bestätigter Vorschlag oder die Warteschlange:

- **Heizen, Bewegen und Starten** (eine Temperatur über 0, Vorheizen, Verfahren, Referenzfahrt, Extrudieren, der
  Z-Versatz, einen Druck starten oder fortsetzen, „Platte frei“) brauchen einen erreichbaren Drucker, der in den
  letzten fünf Minuten Daten geschickt hat. Solange ein Druck läuft, startet kein anderer, und fortsetzen lässt sich
  nur ein pausierter Druck.
- **Pause, Abbrechen, Heizungen aus** (und eine Heizung auf 0) und der **Not-Aus** werden nie zurückgehalten – nicht
  von einer Sperre, nicht von alten Daten, nicht bei einem Drucker, der nicht erreichbar scheint. AMPIs automatische
  Reaktionen (Pause und Heizungen aus bei einem Spaghetti-Alarm) nutzen nur diese.
- **Sperre** (*Steuerung → Sperre*): Während du eine Düse wechselst oder einen Stau löst, sperrst du den Drucker, auf
  Wunsch mit Grund. AMPI heizt, bewegt und startet ihn dann nicht – kein Knopf, keine KI, kein MCP-Client und keine
  Warteschlange. Licht, Lüfter, Geschwindigkeit und die Filamentplätze bleiben frei. Das Sperren nimmt eine bestätigte
  freie Platte zurück, damit das Entsperren nie von selbst den nächsten Druck der Warteschlange startet. Die Sperre
  übersteht einen Neustart; die Übersichtskarte und der Assistent zeigen sie an. Per REST-API:
  `POST /api/printers/<id>/lock` mit `{"locked": true, "reason": "…"}` oder `{"locked": false}` (nicht mit dem
  Beobachtungs-Token).
- **Bestätigungen gehören zu ihrem Druck:** Ein Vorschlag der KI oder eines MCP-Clients („Druck abbrechen“, „auf
  220 °C heizen“) wird nur ausgeführt, solange der Druck, für den er gemacht wurde, noch der aktuelle ist. Ist er
  inzwischen zu Ende oder läuft ein anderer, passiert nichts, und AMPI bittet, noch einmal zu fragen. Heizungen aus ist
  die Ausnahme: Das ist immer richtig, egal was läuft.

## Not-Aus

Der rote Knopf **Not-Aus** in der Kopfzeile ist auf jeder Seite da. Er öffnet eine Bestätigung, die für jeden Drucker
zeigt, was passiert, und dann:

- **Alle stoppen** bricht jeden laufenden oder pausierten Druck ab und schaltet jede Heizung aller Drucker aus. Jedes
  Vorheizen endet, die Warteschlangen warten, bis jemand die Platte als frei bestätigt, von der KI vorgeschlagene
  Aktionen verfallen, und eine Datei, die gerade noch an einen Drucker geht, wird nicht gestartet. Das wirkt bei
  Bambu Lab, Klipper, RepRapFirmware und FlashForge gleich; die Drucker sind danach sofort wieder bereit.
- **Sofort hart stoppen (M112)** – erscheint, wenn ein Klipper- oder RepRapFirmware-Drucker eingerichtet ist – stoppt
  diese Drucker mit M112: Motoren und Heizungen sofort aus, ohne Parkfahrt. Danach die Firmware neu starten
  (*Firmware neu starten* in der Steuerung; RepRapFirmware: M999). Bambu Lab und FlashForge haben keinen solchen
  Befehl über das Netzwerk und werden stattdessen abgebrochen.

Alle Drucker werden gleichzeitig gestoppt; die Antwort zeigt nach höchstens 20 Sekunden das Ergebnis je Drucker, und
ein Drucker, der länger braucht (RepRapFirmware pausiert vor dem Abbruch), macht weiter. Mit dem Beobachtungs-Token
lässt er sich nicht auslösen. Der Knopf wirkt über das Netzwerk und ersetzt keinen Not-Aus-Schalter am Drucker.

## Manuelles G-Code-Terminal

Ältere Drucker haben oft Einstellungen, an die man nur über eine Konsole kommt. Das Terminal ist AMPIs erste
Erweiterung: Es ist zunächst ausgeschaltet, auch nach einem Update. Einschalten unter **Einstellungen → Bausteine →
Manuelles G-Code-Terminal**; der Reiter **Terminal** erscheint sofort, ohne Neustart, und nur auf Seiten mit vollem
Zugriff. Wieder ausgeschaltet, sind Reiter, Schnittstellen und KI-Werkzeug weg.

Es arbeitet mit Marlin-Druckern über USB und mit Klipper-Druckern über Moonraker, der Snapmaker U1 eingeschlossen.
RepRapFirmware, Bambu Lab, FlashForge, OctoPrint und PrusaLink haben in dieser Version kein Terminal; die
Druckerauswahl sagt, warum.

- **Jede Zeile wird vorher geprüft**, egal woher sie kommt. AMPI ordnet sie einer Klasse zu (Abfrage,
  Live-Anpassung, Heizen, Bewegung, Einstellung im RAM, dauerhaft gespeicherte Einstellung, Messen und Ausrichten,
  Karte und Dateien, Firmware-Neustart, Not-Aus oder unbekannt) und prüft sie gegen den Zustand des Druckers. Eine
  Markierung zeigt das Urteil schon beim Tippen.
  - *Leerlauf:* Abfragen, Bewegung und Live-Anpassungen gehen raus. Heizen, Messen und RAM-Einstellungen gehen mit
    einem Hinweis raus. Gespeicherte Einstellungen (bei Marlin `M500`, bei Klipper `SAVE_CONFIG`), ein Firmware-Neustart und
    Befehle, die AMPI nicht kennt, fragen erst nach; bei Klipper sagt die Frage, dass `SAVE_CONFIG` und ein Neustart
    Klipper neu starten.
  - *Druck läuft oder pausiert:* Nur Abfragen, Live-Anpassungen (Lüfter, Vorschub, Fluss, Displaytext,
    Z-Babysteps bis 1 mm), `M108`/`M876` für einen Druck, der auf dich wartet, und `M112` gehen durch. Mehrere Zeilen
    auf einmal werden abgelehnt.
  - *Immer abgelehnt:* `RUN_SHELL_COMMAND`, bei RepRapFirmware `M587` (WLAN-Passwörter) und `M28` (eine Datei über die
    Konsole auf die Karte schreiben). Eine abgelehnte Zeile wird nie im Wortlaut gespeichert.
  - Darüber gilt das Regelwerk aller anderen Knöpfe: Ein gesperrter Drucker oder veraltete Daten halten Heizen und
    Bewegung zurück ([Sicherheitsregeln und Druckersperre](#sicherheitsregeln-und-druckersperre)).
- **Unmittelbar bevor der Drucker eine Zeile bekommt,** prüft AMPI sie noch einmal mit dem Zustand dieses Augenblicks.
  Ein Wettlauf bleibt, und die Seite sagt das: ein Druck, der genau in diesem Augenblick von außen startet.
- **Ein Befehl nach dem anderen** je Drucker und höchstens 10 Sendungen pro Minute je Client; ein genaues `M112` überspringt
  diese Warteschlange und diese Grenze. Der Not-Aus-Knopf des Reiters stoppt nur den gewählten Drucker und sagt, was `M112` auf seiner
  Firmware bewirkt (Marlin 1.0 etwa antwortet `ok` und hält nicht an).
- **Schnellknöpfe** in vier Gruppen (Status, Einstellungen, Ausrichten und Sonde, Lüfter/Vorschub/Fluss), ein
  **Verlauf** mit ↑/↓ und ein Kästchen, das AMPIs eigene Abfragen ausblendet. Enter sendet, Umschalt+Enter fügt eine
  Zeile hinzu.
- **Marlin:** *Einstellungen als Text speichern* führt `M503` aus und legt die Antwort als Textdatei mit Druckername
  und Uhrzeit ab; sie wandert mit AMPIs Sicherungen. Zurückspielen gehört nicht zu dieser Version. Marlin 1.x liest
  jedes große `N` als Zeilennummer, auch im Text von `M117`: AMPI lehnt eine solche Zeile ab und bietet eine
  berichtigte zum Prüfen und Senden an.
- **Der Assistent** darf einen Befehl vorschlagen, als Karte mit *Ins Terminal einfügen* und *Kopieren*. Er sendet ihn
  nie: Du prüfst ihn und drückst auf Senden, und für ihn gelten dieselben Regeln wie für getippten Text.
- **Demo:** `ampi serve --demo` zeigt das Terminal bei den Klipper-Demodruckern und beim Marlin-Demodrucker, mit
  denselben Regeln und simulierten Antworten. Die Klipper-Demos drucken und zeigen die Ablehnungen; die Marlin-Demo
  steht nach *Verbinden* im Leerlauf und zeigt Bewegung, gespeicherte Einstellungen und deren Rückfrage.

Entwurf, vollständige Tabelle der Klassen und Zustände und die Prüfstandsergebnisse:
[ADR 0010](docs/adr/0010-manual-gcode-terminal.md). Welche Drucker bestätigt sind:
[Kompatibilität](docs/compatibility.md#manual-g-code-terminal).

## Vorheizen und Materialien

**Steuerung → Vorheizen** heizt einen Drucker für ein Filament auf. Ohne Auswahl nimmt AMPI das Filament des aktiven
Kopfs (Snapmaker U1), die AMS-Spule, die gerade in der Düse steckt (Bambu), oder das einzige geladene Material;
sonst fragt es nach. Die Karte zeigt den Plan, bevor etwas heizt, z. B. „U1: Kopf 1 auf 220 °C und Bett auf 65 °C
vorheizen (PLA Matte, Profil PLA)“. Der Assistent macht dasselbe bei „Heiz den U1 für das geladene Filament vor“ –
wie immer erst nach einer Bestätigung. MCP-Clients bekommen das Werkzeug `preheat`.

Die Temperaturen stehen unter **Einstellungen → Materialien**: je Material ein Vorheizwert und der empfohlene
Bereich für Düse und Bett, eine Aufheizphase in Minuten und ob ein Gehäuse empfohlen ist. Die Standardwerte sind
allgemeine Werte aus Herstellerdatenblättern; ändere sie nach Belieben und lege eigene Materialien an (z. B. TPU
Silk). Ein Filamentname findet sein Profil über den Anfang: „PLA Matte“ und „PLA+“ nehmen PLA, „PETG HF“ nimmt PETG,
außer du legst ein Profil PETG HF an.

- **Aufheizphase (ABS, ASA …).** Auf Druckern mit Bauraum heizt während der Aufheizphase nur das Bett, damit der
  Bauraum warm wird und sich weniger verzieht; die Düse heizt der Druckstart. Tür und Deckel schließen. AMPI meldet,
  wenn der Bauraum bereit ist, mit seiner Temperatur. Offene Drucker überspringen die Aufheizphase.
- **Grenzen.** Ziele über dem Maximum des Druckers senkt AMPI darauf ab und sagt es im Plan (U1 Bett 100 °C, X1C Bett
  110 °C, A1 mini Bett 80 °C). Während eines Drucks lehnt AMPI das Vorheizen ab.
- **Abschalten.** Nach „bereit“ hält AMPI die Heizungen so lange an, wie unter *Nach dem Vorheizen warm halten*
  eingestellt (Standard 15 Minuten), und schaltet sie dann aus, wenn kein Druck gestartet wurde. Klipper-Drucker
  schalten untätige Heizungen selbst ab (`idle_timeout`, beim U1 5 Minuten); für ein Vorheizen verlängert AMPI das
  mit `SET_IDLE_TIMEOUT` und stellt es danach zurück. Während eines Vorheizens schweigt die Regel *Heizung ohne Druck*.
  Scheitert das Abschalten, meldet AMPI das und versucht es weiter; ein Verbindungsabbruch beendet das Vorheizen
  nicht, AMPI schaltet ab, sobald der Drucker wieder erreichbar ist. Scheitert beim Start ein Heizbefehl, setzt AMPI
  die schon eingeschalteten Heizungen wieder auf 0.

## Filament-Bibliothek

Der Reiter **Filament** listet deine Spulen: Hersteller, Material, Farbe, Durchmesser, Dichte, Spulengröße (250 g bis
10 kg oder ein beliebiger Wert), das Gewicht der leeren Spule und den Rest. Ordne eine Spule einem Platz im Drucker zu
(U1-Kopf, AMS-Schacht, externe Spule), dann zeigt die Übersicht unter diesem Filament den Rest in Gramm und als Balken.

- **Mehrere Farben.** Eine Spule hat eine Farbe, einen **Verlauf**, der entlang des Filaments wechselt (Regenbogen),
  oder **mehrere Farben nebeneinander** (Dual- oder Tri-Color-Silk), mit bis zu acht Farben; *Regenbogen* trägt sechs
  ein. Katalog und Etikett-Foto bringen sie mit. Drucker kennen meist nur eine Farbe je Platz – eine Regenbogen-Spule
  stand am A1 mini als Braun da –, deshalb zeigt AMPI dort die Farben der zugeordneten Spule, und G-Code-Prüfung und
  Belegungsvorschlag berücksichtigen jede ihrer Farben. Bambu-Plätze mit einem mehrfarbigen Filament melden ihre
  Farben selbst (`cols`, `ctype`), ebenso Dateien aus Bambu Studio (`filament_multi_colour`).
- **Katalog.** *Katalog laden oder aktualisieren* holt [SpoolmanDB](https://github.com/Donkie/SpoolmanDB) (MIT, rund
  10.000 Filamente von rund 90 Herstellern) in den Datenordner. Die Suche nach z. B. „polymaker petg blue“ und ein
  Klick auf einen Treffer füllen das Formular, meist samt Leergewicht der Spule. Eigene Spulen brauchen keinen
  Katalogeintrag.
- **Etikett-Foto.** *Foto vom Etikett* (am Handy direkt aus der Kamera) schickt ein Foto des Spulenetiketts an das
  erste KI-Modell mit Bildeingabe aus deinen KI-Anbietern. Es liest Hersteller, Produktlinie, Material, Farbe,
  Durchmesser, Nettogewicht und die aufgedruckten Temperaturen; AMPI füllt das Formular, notiert die Temperaturen und
  sucht die Spule im Katalog. Ein eindeutiger Treffer wird samt Leergewicht übernommen, sonst stehen die Kandidaten
  mit ihrem Spulentyp zur Wahl, denn dasselbe Filament gibt es oft auf Papp- und auf Kunststoffspule. Der Browser
  verkleinert das Foto auf 1600 px. AMPI speichert es nicht, es geht aber an den KI-Anbieter – bei einem Cloud-Modell
  also in die Cloud.
- **Farbe messen.** *Farbe messen* (auch beim Bearbeiten einer Spule) öffnet die Handykamera: das Filament neben einer
  18-%-Graukarte fotografieren, die Graukarte und dann das Filament antippen. AMPI
  nimmt die mittlere Farbe beider Stellen, korrigiert Licht und Belichtung mit der Karte und trägt die Farbe ein – und
  nennt, wenn du einen eigenen Farbkatalog geladen hast, die nächstgelegenen Namen. Einen solchen Katalog lädst du
  selbst (CSV `name,hex` oder `name,L,a,b`, oder JSON); AMPI bringt keine Farbdaten mit, du darfst aber natürlich einen
  gekauften verwenden. Das Ergebnis ist immer ungefähr – Licht, Kamera und Glanz verändern es –, deshalb zeigt AMPI
  auch den Farbabstand ΔE00 (unter 2 kaum zu sehen, über 5 deutlich).
- **RFID-Spulen und Spulenwechsel (Bambu-AMS).** Eine Bambu-Spule mit RFID-Etikett kommt von selbst in die
  Bibliothek, sobald das AMS sie liest: Name, Material, Farbe, Gewicht und Durchmesser stammen vom Etikett, der Rest
  vom AMS, wo es ihn misst (das AMS lite meldet für jede Spule 100 % – also nur ein Startwert). Später erkennt AMPI die
  Spule an ihrem Etikett wieder, in jedem Schacht jedes Druckers, und behält den selbst gezählten Rest; eine vorher von
  Hand eingetragene Spule bekommt das Etikett statt eines zweiten Eintrags. Kommt eine Spule ohne Etikett in einen
  Platz, der mindestens 15 Sekunden leer war, fragt AMPI, welche Spule aus der Bibliothek es ist: zuerst die, die gerade
  herauskam, dann die mit gleichem Material und gleicher Farbe – oder *Neue Spule anlegen* mit vorausgefülltem
  Material, Farbe und Platz. *Später* lässt die Frage an der Druckerkarte stehen. Die Kennung des Etiketts speichert
  AMPI nur als Hash.
- **Bestandsaufnahme.** *Speichern und nächste Spule* öffnet sofort das nächste leere Formular, so lässt sich ein
  Regal Spule für Spule erfassen. Über der Liste fasst AMPI Spulen und Restmenge zusammen, je Material und insgesamt,
  und zählt die fast leeren Spulen (unter 15 %); ein Tipp auf einen Chip filtert die Liste. Suche, Filter (Material,
  Drucker oder Lager) und Sortierung (nach Drucker, Rest, Name, Material) helfen bei großem Bestand. Am Handy öffnet
  sich das Spulenformular als Vollbild mit den Knöpfen immer unten.
- **Angebrochene Spulen.** Eine Schätzung eintragen oder *Rest wiegen*: die Spule allein auf eine Küchenwaage legen
  (1-g-Schritte reichen, Trockenmittel und Verpackung entfernt) und das Gesamtgewicht eingeben – AMPI zieht die leere
  Spule ab. Deren Gewicht kommt vom Hersteller, aus dem Katalog oder von einer leeren Spule derselben Art; der Editor
  zeigt typische Werte als Hinweis (z. B. 1 kg: Pappe ≈ 155 g, Kunststoff ≈ 190 g). Pappspulen können feucht ein paar
  Gramm mehr wiegen.
- **Nach einem Druck** zieht AMPI ab, was der Druck laut G-Code-Analyse verbraucht hat (ein abgebrochener Druck so
  viel, wie die Schichten der Datei bis zur letzten gedruckten samt Startsequenz brauchen – der Fortschritt des
  Druckers zählt die Zeit der Startsequenz mit und eilt anfangs weit voraus), und vermerkt das in den Ereignissen. Das
  geht, wo AMPI die Datei herunterladen kann (Klipper, RepRapFirmware); bei mehreren Köpfen druckt Werkzeug *n* mit
  Kopf *n*, außer AMPI hat den Druck mit anderen Köpfen gestartet (Snapmaker U1). Bei Bambu-Lab-Druckern im
  LAN-Modus nimmt AMPI je Filament die Gramm aus der Druckdatei von der Spule im zugehörigen AMS-Fach (auch bei
  mehreren Filamenten und bei der externen Spule); beim FlashForge den Rest von Hand wiegen oder korrigieren. Jeder
  Druck wird ab seinem Start mit den dann eingelegten Spulen festgehalten: Eine während des Drucks getauschte Spule
  bekommt seinen Verbrauch nicht, und kein Druck wird doppelt abgebucht.
  Ein Druck, der läuft, während AMPI neu startet, behält seinen Eintrag; einer, der endete, während AMPI aus war,
  wird beim nächsten Start nachgetragen (ohne Ansage). Zeigt der Drucker nicht mehr, wie er endete (z. B. nach einem
  Neustart), steht im Verlauf „unbekannt“ und es wird nichts abgezogen.
- **G-Code-Prüfung.** Hat eine zugeordnete Spule weniger übrig, als der Druck braucht, warnt die Prüfung; sonst sagt
  sie, wie viel danach übrig bleibt.
- **OpenSpool-NFC-Tags.** Chrome unter Android kann den Tag einer [OpenSpool](https://github.com/spuder/OpenSpool)-Spule
  mit dem NFC des Handys lesen und füllt das Spulenformular aus (*NFC-Tag lesen* im Spulendialog); passt der Tag zu
  einer Spule der Bibliothek – gleiches Material, ähnliche Farbe und gleicher Hersteller –, bietet AMPI an, sie zu
  öffnen. Beim Bearbeiten einer gespeicherten Spule schreibt *NFC-Tag beschreiben* sie in das OpenSpool-Format auf
  einen leeren NTAG215- oder NTAG216-Tag (Material, Farbe, Hersteller und die Düsentemperaturen des Materialprofils).
  Das braucht AMPI über HTTPS (oder localhost); iPhones können es nicht, weil Safari kein Web NFC hat. Die Drucker
  selbst lesen diese Tags nicht.
- **Export und Import.** *Exportieren …* speichert die Bibliothek als Datei: JSON zum erneuten Importieren (als
  Sicherung, auf einem anderen Rechner oder für jemand anderen), wahlweise mit archivierten Spulen und deinen
  Materialprofilen, oder CSV für eine Tabellenkalkulation (nur Spulen; mit `;` und Dezimalkomma, wenn AMPI Deutsch
  spricht). Druckerplätze und RFID-Tags kommen nur mit, wenn du sie anhakst – für einen Umzug mit denselben Druckern;
  ein anderes AMPI würde die Spulen sonst in seine eigenen Plätze legen. *Importieren …* liest eine solche JSON-Datei
  und zeigt zuerst, was es tun würde: *Als neue Spulen hinzufügen*, *Passende Spulen aktualisieren, den Rest
  hinzufügen* (eine Spule passt, wenn Name, Hersteller, Material und Farbe übereinstimmen; unter gleichen Spulen
  entscheidet das RFID-Tag oder der Platz aus der Datei) oder *Ganze Bibliothek ersetzen* (AMPI sichert die bisherige
  Bibliothek vorher unter `backups/` in seinem Datenordner). Ein Import wird ganz oder gar nicht geschrieben. Ein
  Preis ohne Währung bekommt die Währung der Druckkosten; Plätze eines Druckers, den es hier nicht gibt, und
  RFID-Tags, die schon eine andere Spule hat, bleiben mit einem Hinweis weg. Der Export enthält Preise und Notizen
  und braucht deshalb vollen Zugang; mit dem Überwachungstoken lässt er sich nicht laden.

## KI

Unter **Einstellungen → KI** beliebig viele Anbieter anlegen; ihre Reihenfolge ist die Rückfallkette.

| Art | Beispiele | Abrechnung |
|---|---|---|
| OpenAI-kompatibel | llama.cpp/Router, Ollama (`http://rechner:11434/v1`), LM Studio, OpenAI, Gemini (`https://generativelanguage.googleapis.com/v1beta/openai`) | lokal kostenlos, sonst API-Schlüssel |
| Claude | Anthropic Messages API über das offizielle SDK, Standardmodell `claude-opus-5-5` | API-Schlüssel aus der Claude Console |
| ChatGPT-Abo | OpenAIs Responses API mit deinem ChatGPT-Konto (Mit ChatGPT anmelden) | kein API-Schlüssel; zählt auf dein ChatGPT-Abo |

Bleibt das Modellfeld bei einem OpenAI-kompatiblen Anbieter leer, nutzt AMPI das gerade geladene Modell (kein
Modellwechsel). Ein Claude-Pro/Max-Abo darf nicht über fremde Apps genutzt werden – dafür gibt es den API-Schlüssel.
*Modelle laden* zeigt neben dem Feld *Modell* eine Liste dessen, was ein Anbieter anbietet.

**Anbieter für Bilder**: Die Kamera-Prüfungen des KI-Wächters, der Blick des Assistenten in eine Kamera,
Etikett-Fotos vom Smartphone und das Bild im Bericht nach einem Druck gehen an den hier gewählten Anbieter, z. B. das
ChatGPT-Abo für die Bilder und Claude für den Chat. Antwortet er nicht (Nutzungslimit, Modell ohne Bildeingabe) oder
ist er ausgeschaltet, folgen die anderen aktiven Anbieter in ihrer Reihenfolge. Bleibt *Wie die Reihenfolge der
Liste* eingestellt, folgen Bilder wie der Chat der Rückfallkette.

### ChatGPT-Abo statt API-Schlüssel

AMPI kann dein ChatGPT-Konto statt eines API-Schlüssels nutzen: **Mit ChatGPT anmelden** ist OpenAIs offizielle
Anmeldung für Open-Source-Apps, die auf deinem eigenen Computer laufen (noch eine Vorschau von OpenAI). Nach der
Anmeldung zeigt die Liste *Modell* alle Modelle, die das Abo anbietet; mit *Erstes Modell des Abos* nimmt AMPI das
erste.

- **Wer sie nutzen kann**: ChatGPT-Konten mit Go, Plus, Pro oder Business. Ob ein Abo in anderen Apps genutzt werden
  darf, entscheidet das Abo – AMPI zeigt „Angemeldet, aber die Nutzung des Abos wurde nicht erlaubt“, wenn nicht.
- **Grenzen**: Anfragen zählen auf das Nutzungslimit deines ChatGPT-Abos, wie in der ChatGPT-App. Bei Plus teilen
  sich alle Apps das 5-Stunden-Fenster. Wie viel AMPI nutzen darf, stellst du unter ChatGPT → Einstellungen →
  Nutzung ein (*Nutzung verwalten* neben dem Anbieter).
- **Auf diesem Computer**: Einstellungen → KI → *ChatGPT-Abo hinzufügen* → *Mit ChatGPT anmelden* (der Browser
  öffnet sich; die Antwort kommt auf diesem Computer an `127.0.0.1` zurück) → Modell in der Liste wählen → *Test*.
- **Auf einem Server** (ohne Browser auf dem Server): auf deinem eigenen Computer
  `ampi auth chatgpt login --export chatgpt.json` ausführen, die Datei mit `scp chatgpt.json <user>@<host>:/tmp/`
  kopieren, auf dem Server `ampi auth chatgpt import /tmp/chatgpt.json --data <Datenordner>` ausführen und dann das
  Konto in den Einstellungen wählen. `ampi auth chatgpt status` listet die Konten, `ampi auth chatgpt logout <Profil>`
  meldet ab. Nach dem Export darf dieser Computer das Konto nicht mehr nutzen.
- **Dein Passwort**: AMPI sieht dein ChatGPT-Passwort nie; die Anmeldung findet im Browser bei OpenAI statt.
- **Abmelden**: *Abmelden* neben dem Anbieter beendet die Anmeldung bei OpenAI und löscht die gespeicherten Token
  aus AMPI.
- **Keine Zusatzkosten**: setze ein lokales Modell als Rückfall hinter das ChatGPT-Abo statt einer bezahlten API, dann
  kostet ein erreichtes Limit oder ein nicht verfügbares Abo nichts extra.

**Ein Modell für Bilder.** Der Blick in die Kamera, die Bildprüfung und der Bericht des KI-Wächters und das
Etikett-Foto brauchen ein Modell mit Bildeingabe. Kleine reichen (Namen wie in Ollama). Gemessen mit AMPIs eigenen
Prüfungen an 20 Kamera- und Fehlerfotos (7 Fehldrucke, 8 normale Bilder) und drei Chatfragen:

| Modell | Empfohlene Hardware | Fehler erkannt · Fehlalarme | Hinweise |
|---|---|---|---|
| `qwen3-vl:4b-instruct` (3,3 GB) | Mini-PC oder Notebook mit 8 GB RAM, auch ohne Grafikkarte | 6 von 7 · keiner | das schnellste der drei; nutzte die Werkzeuge zuverlässig |
| `qwen3.5:4b` | wie `qwen3-vl:4b` | 7 von 7 · einer (Spülreste) | Begründungen immer in deiner Sprache; denkt standardmäßig nach (siehe unten) |
| `qwen3-vl:8b-instruct` (6,1 GB) | Grafikkarte mit 8 GB oder Mac mit Apple-Chip und 16 GB | 7 von 7 · einer | ohne Grafikkarte deutlich langsamer als die 4b-Modelle |

`gemma4` prüft Bilder gut, nutzte im Chat aber die Werkzeuge unzuverlässig; `bonsai-2:4b` ist auf einer Grafikkarte
mit 4 GB schnell, begründet aber auf Englisch.

**Nachdenken.** Modelle wie qwen3.5 oder gemma4 denken vor jeder Antwort nach. AMPI schaltet das für Bildprüfungen
ab (`reasoning_effort: none`, bei Servern, die das ablehnen, weggelassen); sonst verbraucht das Nachdenken eine kurze
Antwort ganz, und sie kommt leer zurück. Für den Chat antwortet *Nachdenken → aus* beim Anbieter schneller.

**Bildgröße.** Kamerabilder gehen mit höchstens 1024 Pixeln an der längeren Seite an die KI; das gespeicherte Bild
behält seine Größe. Verglichen mit dem vollen Bild an 20 Kamerabildern: dieselben Fehler oder mehr erkannt, keine
neuen Fehlalarme, 12–40 % weniger Bild-Token – die ein Cloud-Modell berechnet.

**Ollama: Kontextlänge.** Mit fünf Druckern schickt der Chat etwa 4.500 Token. Ollama nimmt auf Rechnern mit weniger
als 24 GB Grafikspeicher 4.096 als Vorgabe und kürzt längere Anfragen ohne Hinweis: Der Antwort fehlen dann die
Druckerdaten, und sie kommt oft auf Englisch. Auf 16384 stellen – in der Ollama-App unter *Einstellungen → Context
length*, beim Server mit `OLLAMA_CONTEXT_LENGTH=16384`.

Ein Raspberry Pi ist für Bildmodelle zu langsam: das Modell auf einem anderen Rechner im Netz betreiben oder ein
Cloud-Modell nutzen. Der Chatknopf auf jeder Seite, die Bildprüfung per KI und der KI-Wächter erscheinen und laufen
nur, wenn der Assistent eingeschaltet ist (*KI an* und mindestens ein aktiver Anbieter) – ohne KI arbeitet AMPI wie
bisher.

**Bestätigungen.** Aktionen, die die KI vorschlägt (Pause, Temperaturen, Druckstart …), laufen erst nach deiner
Bestätigung, per Knopf oder mit einem „Ja“. Ein „Ja“ bestätigt nur, was die letzte Antwort vorgeschlagen hat, und nur
innerhalb von 90 Sekunden. Hat diese Antwort mehrere Aktionen vorgeschlagen, darunter einen Druckstart oder ein
Abbrechen, bestätigst du jede einzeln über ihren Knopf.

## Sprache

| Anbieter | Sprachausgabe | Spracherkennung |
|---|---|---|
| Browser | Stimme des Geräts, ohne Einrichtung | Chrome/Edge/Safari (Audio geht an den Browser-Hersteller) |
| OpenAI-kompatibel | `POST …/audio/speech` | `POST …/audio/transcriptions` |
| SSH-Befehl | JSON mit Feld `input` per stdin, Audio (WAV/MP3) auf stdout | WAV (16 kHz, mono) per stdin, Text auf stdout |
| ElevenLabs | eine Stimme deines Kontos (*Stimmen laden*), Modell und MP3-Qualität | Scribe |

Die SSH-Variante lässt die Sprache auf einem anderen Rechner laufen, z. B. Qwen3-TTS/ASR auf einem Mac mini. Dafür
einen eigenen Schlüssel nehmen, der auf dem Ziel per `restrict,command="…"` auf die TTS/STT-Befehle beschränkt ist.

ElevenLabs läuft in der Cloud: Ansagen und Antworten gehen als Text an ElevenLabs, Sprachbefehle als Aufnahme,
und beides verbraucht Credits deines Tarifs. Den API-Schlüssel bei Sprachausgabe und Spracherkennung eintragen
(ein Schlüssel mit Zugriff auf beides genügt). *eleven_multilingual_v2* klingt am besten, *eleven_flash_v2_5*
antwortet am schnellsten und kostet weniger Credits.

**Browser-Stimme pro Gerät.** Jedes Gerät behält seine eigene Stimme unter *Einstellungen → Sprachausgabe → Stimme
auf diesem Gerät* (mit *Anhören*-Knopf). Sie spricht, wenn der Browser spricht – als Hauptstimme oder wenn der
Sprachserver nicht erreichbar ist. *Automatisch* bevorzugt natürliche Stimmen (z. B. die „Natural“-Stimmen in Edge),
dann Stimmen, die auf dem Gerät laufen, und Netzwerkstimmen zuletzt. Ansagen werden satzweise gesprochen, damit lange
Texte nicht mehr stocken.

## Bilderkennung

Unter **Einstellungen → Bilderkennung** prüft AMPI während des Drucks das Kamerabild jedes Druckers mit Kamera –
unabhängig von der Erkennung des Druckers, also auch bei Duet, FlashForge und den meisten Klipper-Druckern. Das
KI-Verfahren läuft nur bei eingeschaltetem Assistenten; ein Modell für kleine Hardware steht unter [KI](#ki).

| Verfahren | Wie es arbeitet | Hinweise |
|---|---|---|
| KI-Modell | das Bild geht an das erste KI-Modell mit Bildeingabe aus deinen KI-Anbietern, das in JSON antwortet | jede Prüfung ist eine Anfrage (ein lokales Modell wie ein Qwen-VL in llama.cpp kostet nichts); alle 60 s oder seltener |
| Obico-ML-API | ein selbst betriebener Erkennungsdienst von [Obico](https://github.com/TheSpaghettiDetective/obico-server) bewertet das Bild, AMPI glättet die Werte | `docker run -d -p 3333:3333 ghcr.io/thespaghettidetective/obico-ml-api-cpu:release`; alle 10 bis 20 s |

Der Obico-Dienst holt jedes Bild selbst bei AMPI ab, unter einer zufälligen Adresse, die nur für eine Prüfung gilt –
trage die Adresse ein, unter der er AMPI erreicht (z. B. `http://192.168.1.50:8770`). Er ist ein eigenes Programm
unter der AGPL; AMPI spricht mit ihm nur über HTTP.

Die ersten fünf Minuten eines Drucks werden ignoriert, das KI-Verfahren braucht zwei Treffer in Folge, und jeder
Druck löst höchstens einen Alarm aus. Ein Alarm wird angesagt, mit dem Bild gespeichert, an Webhooks geschickt und –
wenn du es so einstellst – pausiert den Druck. *Jetzt prüfen* testet die Einrichtung mit dem aktuellen Bild. Die
Karte eines druckenden Druckers zeigt die letzte Prüfung („KI-Wächter: sieht gut aus · vor 2 min“).

### KI-Wächter

Über die Bilder hinaus verfolgt AMPI den Verlauf jedes Drucks (**Einstellungen → Bilderkennung → KI-Wächter**), solange
der Assistent eingeschaltet ist (siehe [KI](#ki)):

- **Stillstand:** ein Druck, dessen Fortschritt und Schicht 30 Minuten lang stehen (und mindestens das Dreifache
  seiner bisher längsten Schicht), wird einmal gemeldet. Eine Pause zählt nicht.
- **Spule geht aus:** ein Platz, der mit weniger als 25 g auf seiner zugeordneten Spule aus der Filamentbibliothek
  druckt (beim Bambu-AMS: 3 % oder weniger), wird je Druck einmal gemeldet.
- Temperaturen, die ihr Soll verlassen, meldet die Regel *Temperaturabweichung* (Einstellungen → Überwachung).
- **Bericht nach dem Druck:** endet ein Druck von 10 Minuten oder mehr, fasst AMPI seinen Verlauf zusammen – Dauer
  gegen die Schätzung, Schichtzeiten, Temperaturen gegen ihr Soll, die Filamente, die Ereignisse und Bildprüfungen
  während des Drucks – und bittet deine KI um eine Einschätzung mit höchstens fünf konkreten Vorschlägen für den
  nächsten Druck, zusammen mit dem Kamerabild vom Druckende, wenn das Modell Bilder annimmt. Der Bericht ist in den
  Ereignissen und unter **Wartung & Statistik → Letzte Drucke** verlinkt.

Auch der Assistent kann hinsehen: Frag „Wie sieht der Druck auf dem U1 aus?“, dann holt er das aktuelle Kamerabild,
schaut es mit einem Modell mit Bildeingabe an und zeigt das Bild mit seiner Antwort.

## Anbindung an andere Programme

### Warteschlange

Jeder Drucker, an den AMPI Dateien schicken kann (Bambu-Lab-Drucker mit einer Düse; der FlashForge Creator 5,
sobald das Senden an ihn kein Test mehr ist), hat seine
eigene Warteschlange – für eine Serie desselben Teils oder für Aufträge, die von außen kommen.

- **Einreihen:** unter **G-Code prüfen** den Drucker wählen, dann *In Warteschlange* mit Anzahl und optionaler
  Referenz, etwa einer Bestellnummer. Die Datei wird sofort geprüft; eine mit Fehlern wird abgelehnt, denn wenn sie an
  der Reihe ist, steht niemand daneben, um „trotzdem drucken“ zu entscheiden. Vor jedem Druck prüft AMPI sie erneut
  gegen das dann eingelegte Filament.
- **Platte frei:** Nach jedem Druck gilt der Drucker als belegt, bis jemand **Platte frei** drückt (Druckerkarte,
  Steuerung oder API) – AMPI nimmt nie von selbst an, dass die Platte frei ist. Diese Bestätigung startet den nächsten
  Druck. Ein FlashForge Creator 5 fragt nach einem Druck zusätzlich an seinem Display; derselbe Knopf beantwortet das
  auch dort.
- **Anhalten:** Startet ein Druck nicht oder wird nicht fertig (abgebrochen, Fehler, kein Druck angelaufen), hält die
  Warteschlange dieses Druckers mit Grund an, bis du den Auftrag erneut versuchst oder entfernst.
- **Assistent und MCP:** Der KI-Assistent und MCP-Clients können die Warteschlange lesen, eine Datei vom Drucker zum
  Einreihen vorschlagen und „Platte frei“ melden, wenn du es sagst – das wirkt jeweils erst, wenn du es in AMPI
  bestätigst, und ein gesprochenes „Ja“ bestätigt es nie zusammen mit anderen Aktionen. Die Plätze, die AMPI
  vorschlägt, stehen in der Bestätigung und gelten für jeden Druck.

Ein Webshop, n8n oder ein Skript reiht Aufträge über die REST-API mit dem vollen Zugangstoken ein:

```bash
curl -X POST -H "Authorization: Bearer <volles Zugangstoken>" --data-binary @clip.gcode.3mf \
  "http://192.168.1.50:8770/api/printers/<Drucker-ID>/queue?name=clip.gcode.3mf&copies=5&reference=Bestellung%2017"
```

Vor jedem Druck wird das Bett vermessen, außer mit `leveling=0`; `flow_cali=1` kalibriert zusätzlich die Flussdynamik auf
Druckern, die das anbieten (Snapmaker U1, Bambu X1 und A1 mini, FlashForge Creator 5); `mapping` (JSON, Filament → Kopf bzw. AMS-Platz wie bei
*Senden und drucken*) ist optional – ohne nimmt AMPI seinen Vorschlag. `GET /api/queue` listet die Aufträge und welche Platten frei sind; `POST /api/printers/<id>/plate-clear`
bestätigt eine Platte; `DELETE /api/queue/<Auftrag>`, `POST /api/queue/<Auftrag>/move?step=-1` (oder `1`) und
`POST /api/queue/<Auftrag>/retry` verwalten Aufträge. Die Webhooks (Auswahl *Druckaufträge*) melden `queue_added`,
`queue_started`, `queue_next` (Platte abräumen), `queue_done` und `queue_failed`; diese und der vom Drucker gemeldete
Start und das Ende eines eingereihten Drucks tragen ein `queue`-Objekt (Auftrag, Datei, Referenz, Druck, Anzahl,
Status) – genug, damit ein Shop-System das Versandetikett druckt, wenn seine Bestellung fertig ist.

### Speicher auf dem Drucker

Eine volle Karte kann einen Druck abbrechen lassen. Bambu Studio lässt jeden gesendeten Druck im Ordner `cache` des
Druckers liegen, und von AMPI gesendete Dateien würden sich genauso sammeln. Für Bambu-Lab-Drucker im LAN-Modus listet
**Geräteansicht → Speicher** den Hauptordner, den Cache und die Zeitraffer-Videos mit Größe und Datum, lädt eine Datei
mit **⤓** herunter und löscht, was du ankreuzt (nach einer Bestätigung). Die eigenen Ordner des Druckers (Protokolle,
Kamera, Modelle) fasst AMPI nie an, und nie eine Datei, die der laufende Druck brauchen könnte.

**Steuerung → Druckdateien → Laden** listet die geslicten 3MF-Dateien aus Hauptordner und Cache, die neuesten zuerst,
mit *Prüfen*, *Herunterladen* und *Drucken …*. Ein Bambu-Druck braucht die AMS-Plätze, deshalb öffnet *Drucken …* die
G-Code-Prüfung der Datei; unter dem Bericht wählst du für jedes Filament einen Platz (oder die externe Spule) und
startest den Druck dort, wo die Datei liegt – nichts wird erneut gesendet. Geprüft wird vor jedem Start, wie bei einer
gesendeten Datei.

Selbst aufräumen, je Drucker:

- **Von AMPI gesendete Dateien** werden gelöscht, sobald ihr Druck fertig ist (Standard: an). Nach einem abgebrochenen
  Druck bleibt die Datei, damit er am Drucker erneut startbar ist; die Warteschlange hat für den nächsten Druck ihre
  eigene Kopie.
- **Dateien im Cache**, die älter als eine gewählte Anzahl Tage sind (Standard: aus). AMPI schaut alle 6 Stunden nach,
  nie während eines Drucks, und behält Dateien ohne Datum (Uhr des Druckers nicht gestellt).

Den freien Platz meldet der Drucker über die LAN-Verbindung nicht, deshalb zeigt AMPI, was in den Ordnern liegt. Der
FlashForge Creator 5 meldet seinen freien Platz, die Geräteansicht zeigt ihn; löschen lässt sich über seine
LAN-Schnittstelle nichts. Per REST-API: `GET /api/printers/<id>/storage`,
`GET /api/printers/<id>/storage/download?path=…` (ein Pfad wie in der Liste; das Überwachungs-Token darf die Liste
sehen, aber nichts herunterladen), `POST /api/printers/<id>/storage/delete` mit `{"paths": [...]}` und
`PUT /api/printers/<id>/storage/settings` mit `{"own_uploads": true, "cache_days": 30}`.

### Webhooks

Unter **Einstellungen → Webhooks** schickt AMPI Ereignisse an andere Dienste: wichtige Ereignisse, nur Druckaufträge
oder alle.

| Format | Für |
|---|---|
| JSON | Home Assistant (Webhook-Auslöser), Node-RED, eigene Skripte. Mit einem Geheimnis signiert AMPI den Inhalt: `X-AMPI-Signature: sha256=<HMAC-SHA256 des Inhalts>` |
| ntfy | Push-Nachrichten aufs Handy, z. B. `https://ntfy.sh/dein-thema`; die Priorität folgt der Dringlichkeit |
| Discord, Slack | der eingehende Webhook eines Kanals |

```json
{"source": "ampi", "event": "print_finished", "severity": "info", "printer_id": "u1", "printer": "U1",
 "text": "U1: Druck fertig – Box.", "time": "2026-12-12T18:30:00+00:00", "state": {"status": "complete", "progress": 1.0}}
```

Ereignisse eines Drucks tragen zusätzlich seine `job`-ID, die eines eingereihten Drucks ein `queue`-Objekt (siehe
*Warteschlange*).

[`contrib/n8n`](contrib/n8n/README.de.md) zeigt ein vollständiges Beispiel: einen n8n-Workflow, der Bestell-Mails
mit einem lokalen Modell liest, das Teil slicen lässt, es in AMPIs Warteschlange stellt und der Kundin schreibt,
wenn der Webhook Start und Ende meldet. [Video eines echten Laufs](https://youtu.be/il0qHSPaf4o): eine Mail mit fünf
Positionen, vier Drucker, 31 Minuten später gedruckt.

### MCP-Server für KI-Clients

AMPI bietet seine Drucker KI-Clients wie Claude Code oder Claude Desktop als MCP-Server unter `/mcp` an. Sie können
Status, Dateien, Kamerabilder, Ereignisse, die Objekte eines laufenden Drucks, die Warteschlange und die Spulen der
Filament-Bibliothek lesen, Dateien prüfen und Aktionen vorschlagen (auch das Eintragen des Filaments eines Platzes
oder das Einlegen einer Bibliotheks-Spule dort, das Überspringen von Objekten, das Einreihen einer Datei und „Platte
frei“). Eine vorgeschlagene Aktion wartet in AMPI, bis du sie dort bestätigst (innerhalb von 90 Sekunden), und vor
jedem Druckstart läuft die G-Code-Prüfung. Ein Überwachungstoken sieht und nutzt nur die lesenden Werkzeuge.

```
claude mcp add --transport http ampi http://127.0.0.1:8770/mcp --header "Authorization: Bearer <token>"
```

Für Clients, die ein lokales Programm starten, verbindet sich `ampi mcp` mit dem laufenden AMPI und nimmt das Token
aus der lokalen Konfiguration, z. B. in Claude Desktop: `{"mcpServers": {"ampi": {"command": "ampi", "args": ["mcp"]}}}`.

#### Aus der Claude-App (Web, Desktop, Handy)

Claudes eigene Konnektoren verbinden sich aus Anthropics Cloud, AMPI muss also aus dem Internet auf Port 443
erreichbar sein. Mit dem Konnektor sprichst du in der Claude-App im Web, auf dem Desktop und auf dem Handy mit deinen
Druckern; das zählt auf deinen Claude-Tarif und braucht keinen API-Schlüssel.

1. **MCP-Token setzen** – **Einstellungen → Server → Token für KI-Clients (nur MCP)** (oder `ampi token --mcp`). Es
   gilt nur unter `/mcp`, nie für die Seite.
2. **AMPI mit Tailscale Funnel auf 443 veröffentlichen**: `tailscale funnel --bg 8770` (der Server lauscht auf
   `127.0.0.1:8770`; HTTPS-Zertifikate müssen im Tailnet aktiviert sein). Anfragen aus dem Internet erreichen dann nur
   `/mcp` – Seite, API und Kamera bleiben in deinem Tailnet. `tailscale funnel status` zeigt die öffentliche Adresse.
3. **In Claude**: Einstellungen → Konnektoren → Eigenen Konnektor hinzufügen, URL `https://<host>.<tailnet>.ts.net/mcp`,
   Anmeldemethode „API-Schlüssel“, das MCP-Token einfügen und „Senden als: Authorization: Bearer“ wählen.
4. **Im Chat**: „+“ → Konnektoren → AMPI einschalten. Danach erscheint es auch in der Handy-App.

Sicherheit: Funnel macht `/mcp` öffentlich, und das Token ist das einzige Schloss – nimm ein langes Zufallstoken
(der Knopf „Neues Token“ erzeugt eines) und nie das Zugangstoken der Seite. Von Claude vorgeschlagene Aktionen warten
weiterhin auf deine Bestätigung in AMPI. Abschalten mit `tailscale funnel --https=443 off`. Hast du die Seite vorher
über `tailscale serve` erreicht, prüfe danach `tailscale serve status` und richte die Tailnet-Adresse bei Bedarf mit
`tailscale serve --bg 8770` neu ein.

Anthropic erlaubt Drittanbieter-Apps keine Anmeldung mit einem Claude-Abo, ein Claude-Anbieter in AMPI braucht
deshalb weiterhin einen API-Schlüssel aus der Claude Console; dieser Konnektor ist der Weg für einen Claude-Pro-/
Max-Tarif.

### Prometheus und Grafana

`/metrics` liefert Druckerstatus, Fortschritt, Temperaturen, Lüfter, Meldungen und Druckauftrags-Summen im
Prometheus-Format; das Überwachungstoken genügt.

```yaml
scrape_configs:
  - job_name: ampi
    metrics_path: /metrics
    authorization: {credentials: "<Überwachungstoken>"}
    static_configs: [{targets: ["192.168.1.50:8770"]}]
```

In Grafana Prometheus als Datenquelle anlegen und zum Beispiel `ampi_heater_temperature_celsius` oder
`ampi_print_progress_ratio` darstellen.

## Sprachen und Designs

Die Sprachumschaltung (DE/EN im Kopf) gilt für ganz AMPI: Oberfläche, Ansagen, KI-Antworten und Spracherkennung. Das
Farbschema wählt jedes Gerät selbst: **Industrie** (Standard), Dunkel klassisch, Hell, Terminal, Neon, Futuristische KI
und drei Designs nach dem Vorbild der Drucker: **Touchscreen Limette** (Grafit-Kacheln mit Symbolleiste),
**Touchscreen Kobalt** (graue Kacheln auf Schwarz, blaue Auswahl) und **Slicer hell** (wie der Geräte-Tab eines Slicers).

Steht die Sprache auf automatisch, folgt AMPI der Umgebungsvariablen `AMPI_LANG`, dann der Sprache, in der das
Windows-Setup lief, und sonst der Systemsprache.

![Die Designs](docs/images/designs.jpg)

- **Sprache hinzufügen:** `ampi/web/i18n/de.json` (Oberfläche) und `ampi/locales/de.json` (Server-Texte) als
  `<code>.json` kopieren, die Werte übersetzen und den Code in `SUPPORTED` in `ampi/i18n.py` eintragen. Quelltexte
  sind Englisch.
- **Design hinzufügen:** in `ampi/web/themes.css` einen Block kopieren, neues `[data-theme="…"]` vergeben und in
  `THEMES` in `ampi/web/core-helpers.js` eintragen.

## Entwicklung

```
python -m venv .venv && .venv/bin/pip install -e ".[test]"     # Windows: .venv\Scripts\pip
python -m pytest
python -m ampi serve --open
```

Aufbau und Release-Ablauf: siehe [README.md](README.md#development). Logo und Banner sind in VectorCraft gezeichnet
(`design/ampi-signet.vectorcraft`, `design/ampi-banner.vectorcraft`): eine Signalsäule, deren Fuß eine Messingdüse ist,
die eine leuchtende Druckbahn legt.

**Bevor du etwas veröffentlichst**, `python contrib/check_private.py` ausführen. Es schlägt an bei API-Schlüsseln,
privaten Netzwerkadressen, Tailscale-Rechnernamen, Werten aus deiner eigenen AMPI-Konfiguration und den Begriffen in
`.private-words` (siehe [Deine Daten privat halten](docs/einrichtung.md#8-deine-daten-privat-halten)). Die Tests führen
es ebenfalls aus.

## Unterstützen

AMPI ist und bleibt kostenlos. Wer möchte, kann mit einem Kaffee helfen, die anfallenden Kosten zu tragen – ganz
freiwillig.

<a href="https://buymeacoffee.com/andreas.pohl"><img src="docs/images/bmc-button.png" alt="Buy me a coffee" width="170" height="50"></a>

## Lizenz und Marken

MIT – siehe [LICENSE](LICENSE). AMPI ist ein unabhängiges Projekt und nicht mit Bambu Lab, Snapmaker, FlashForge, Duet3D, Klipper,
Moonraker, Anthropic, OpenAI oder Tailscale verbunden. Deren Namen dienen nur zur Beschreibung der Kompatibilität.

Der Filamentkatalog wird auf Anfrage von [SpoolmanDB](https://github.com/Donkie/SpoolmanDB) geladen (MIT, © Donkie)
und ist nicht Teil dieses Repositorys.
Die Texte der Bambu-Lab-HMS-Meldungen werden von Bambu Lab geladen, wenn ein Drucker eine meldet, und sind ebenfalls
nicht Teil dieses Repositorys.
