# AMPI einrichten

*English: [setup.md](setup.md)*

Diese Anleitung führt von der frischen Installation bis zu einer fertigen Einrichtung mit Klipper- und
Bambu-Lab-Druckern, Zugriff vom Handy und einer Installation, die deine Zugangsdaten privat hält. Alle Adressen,
Namen und Codes unten sind Beispiele – setze deine eigenen ein.

## 1. Wo AMPI laufen soll

AMPI muss deine Drucker im lokalen Netz erreichen. Wähle einen Rechner, der läuft, während du druckst.

| Wo | Geeignet für | Hinweise |
|---|---|---|
| Dein PC oder Laptop | zum Ausprobieren | Ansagen enden, wenn der Rechner schläft. |
| Ein kleiner Dauerläufer oder Heimserver (Linux) | den Alltag | Startet mit dem System, nichts zu merken. |
| Ein NAS mit Docker (z. B. Synology) | den Alltag | Siehe [Docker](../README.de.md#docker-und-synology). |
| Ein Raspberry Pi 3B oder neuer | den Alltag, sparsam | Siehe [Raspberry Pi](raspberry-pi.de.md). |

AMPI selbst braucht wenig: etwa 50 MB Arbeitsspeicher mit vier Druckern; eine G-Code-Prüfung braucht kurz etwa die
doppelte Dateigröße zusätzlich. Ein lokales KI-Modell braucht eine Grafikkarte oder einen eigenen KI-Server, Cloud-KI
nur einen API-Schlüssel. Alle Voraussetzungen: [Systemvoraussetzungen](../README.de.md#systemvoraussetzungen).

## 2. Installieren und erster Start

1. AMPI wie unter [Installation](../README.de.md#installation) beschrieben installieren. **Auf dem Mac** ist die App
   nicht notarisiert, deshalb blockiert macOS den ersten Start: Ab macOS 15 (Sequoia) AMPI einmal öffnen, die Warnung
   mit **Fertig** schließen, dann unter **Systemeinstellungen → Datenschutz & Sicherheit** auf **Dennoch öffnen**
   klicken und bestätigen. Unter macOS 13 und 14 genügt ein Rechtsklick auf die App → **Öffnen**.
2. Auf demselben Rechner `http://127.0.0.1:8770` öffnen (oder den Startmenü-Eintrag bzw. `ampi open`).
3. **Zugangstoken:** Bis du den Host auf `0.0.0.0` stellst, lauscht AMPI nur auf dem Rechner selbst. Ab dann läuft
   es nie ohne Zugangstoken: Es legt beim ersten Start eines an, `ampi token` zeigt es. Unter **Einstellungen →
   Server** kannst du es ändern oder ein Überwachungstoken anlegen, das nur zuschauen darf.
   **Windows-Firewall:** Beim ersten Start fragt Windows, ob AMPI das Netzwerk nutzen darf (die Druckersuche wartet
   auf Antworten). Die Suche funktioniert so oder so. Willst du AMPI später von anderen Geräten öffnen (Host
   `0.0.0.0`), wähle **Zulassen** für private Netzwerke oder erlaube `ampiw.exe` nachträglich unter
   **Windows-Sicherheit → Firewall- & Netzwerkschutz → Zugriff von App durch Firewall zulassen**.
4. **Einrichtungs-Assistent:** Beim ersten Start öffnet sich Ampi und führt dich durch einen Systemcheck, die
   Druckersuche und die Wahl der KI. Was du dort überspringst, erledigen die Schritte unten von Hand;
   *Einstellungen → Einrichtung* öffnet den Assistenten wieder.

## 3. Drucker hinzufügen

### Klipper / Moonraker (Snapmaker U1, Voron, Creality K1 …)

**Einstellungen → Drucker → Drucker hinzufügen → Klipper/Moonraker.** Adresse des Druckers eintragen (zum Beispiel
`192.168.1.50`) und Port 80, oder 7125 für den direkten Weg zu Moonraker. Köpfe, Bett, Kammer, Lüfter, Licht,
Filamentsensoren und Kamera erkennt AMPI selbst.

Snapmaker U1: die eingebaute Fehlererkennung am Touchscreen einschalten oder senden:

```
DEFECT_DETECTION_CONFIG MAIN_ENABLE=1 CLEAN_BED_ENABLE=1 NOODLE_ENABLE=1 RESIDUE_ENABLE=1
SET_PRINT_PREFERENCES FILAMENT_ENTANGLE_DETECT=1
```

### Bambu Lab (X1, P1, P2, A1, A1 mini, H2)

Vom Drucker brauchst du vier Angaben:

| Was | Wo zu finden |
|---|---|
| IP-Adresse | Druckerdisplay: Netzwerk- bzw. WLAN-Einstellungen; oder die Geräteliste deines Routers |
| Seriennummer | Druckereinstellungen unter den Geräteinformationen, im Geräte-Tab von Bambu Studio oder auf dem Aufkleber |
| Zugangscode | Druckerdisplay: Seite „Nur LAN“ (bzw. Netzwerk) – 8 Zeichen |
| Modellreihe | X1, P1, P2S, P3C, A1, A1 mini, H2D, H2S, H2C oder H3C |

**Cloud- oder LAN-Modus?** Im Cloud-Modus beobachtet AMPI den Drucker nur (Status, Temperaturen, AMS,
HMS-Meldungen, Kamera), Bambu Handy funktioniert weiter. Um ihn aus AMPI zu steuern – Pause, Temperaturen,
Geräteansicht – muss der Drucker im **Nur-LAN-Modus mit Entwicklermodus** laufen:

| Reihe | Am Druckerdisplay |
|---|---|
| X1, H2, P2S | Einstellungen → „Nur LAN“ → Nur-LAN-Modus einschalten → „Entwicklermodus“ einschalten und Hinweis bestätigen |
| A1, A1 mini | Einstellungen → „Nur-LAN-Modus“ → einschalten → „Entwicklermodus“ → Hinweis bestätigen → „Aktivieren“ |
| P1 | Einstellungen → WLAN → „Nur-LAN-Modus“ → Ja → nach unten scrollen → „Entwicklermodus“ → Hinweis lesen → Aktivieren |

Danach in AMPI bei diesem Drucker **Steuern erlauben (nur im Entwicklermodus)** ankreuzen. Im Nur-LAN-Modus ist der Drucker nicht mit der
Bambu-Cloud verbunden: Bambu Studio und Home Assistant müssen sich dann per LAN mit demselben Zugangscode verbinden.

Erneuerst du den Zugangscode am Drucker (Aktualisieren-Symbol daneben), trage den neuen Code in AMPI und in jedem
anderen Programm ein, das mit dem Drucker verbunden ist.

### FlashForge Creator 5 / 5 Pro

1. Am Drucker: Einstellungen → Netzwerk → **Nur LAN** → Nur-LAN-Modus einschalten und den dort angezeigten Prüfcode
   notieren.
2. **Einstellungen → Drucker → FlashForge-Drucker hinzufügen:** IP-Adresse, Seriennummer (Druckereinstellungen unter
   „Über“ oder „Netzwerk“), Prüfcode und Modell.

AMPI nutzt die eigene LAN-Schnittstelle des Druckers, eine Firmware-Mod ist nicht nötig. Es zeigt Status, Köpfe,
Bett, Kammer, Filament und Kamera und kann pausieren, abbrechen, Temperaturen setzen, das Licht schalten und Dateien
auf dem Drucker starten. Die Geräteansicht hat für diesen Drucker keinen Verfahrring und keinen Extruder, weil die
Schnittstelle ihn nicht bewegen kann. Details und Grenzen: [README](../README.de.md#flashforge-creator-5--5-pro).

### RepRapFirmware (Duet)

**Einstellungen → Drucker → RepRapFirmware-Drucker hinzufügen:** die Adresse von Duet Web Control, den Port (80,
falls nicht geändert) und das Maschinenpasswort, falls eines mit `M551` gesetzt ist. Ob der Duet direkt im Netz
hängt oder mit einem Raspberry Pi läuft (SBC-Modus), erkennt AMPI selbst. Für eine Kamera die Kamera-URL aus den
Einstellungen von Duet Web Control eintragen. Details und Grenzen: [README](../README.de.md#reprapfirmware-duet).

### OctoPrint

**Einstellungen → Drucker → OctoPrint-Drucker hinzufügen** oder die OctoPrint-Karte im Einrichtungsassistenten:
die Adresse, den Port (80, falls nicht geändert) und, nur falls die Instanz hinter einem Pfadpräfix steht,
diesen Pfad. AMPI verbindet sich über die Application Keys von OctoPrint: Es fragt eine Kopplungsanfrage an,
die Bestätigung erfolgt in OctoPrint (die Schaltfläche *In OctoPrint bestätigen* öffnet ggf. die Anmeldeseite),
dann geht es hier automatisch weiter. Der erteilte Schlüssel bleibt auf diesem Computer, wird wie jedes
Geheimnis maskiert gespeichert und nie an den Browser zurückgeschickt. Wenn die Kopplung nicht verfügbar ist
oder binnen drei Minuten nicht bestätigt wird, können Sie stattdessen einen eigenen API-Schlüssel einfügen
(in OctoPrint: Einstellungen → API-Schlüssel). Ein reiner STATUS-Schlüssel reicht zum Beobachten; eine
Steueranfrage, die er nicht ausführen darf, wird klar gemeldet. Getestete Linie ist OctoPrint 2.0; 1.x-Formen
werden gelesen, wo sie abweichen (Speicher-Flag), aber nicht versprochen. Heizungen und Lüfter sind nur
lesend; Pausieren, Fortsetzen, Abbrechen, Senden und Starten laufen über die dokumentierte HTTP-API
(2 s Abfrage beim Drucken, sonst 5 s). Neu, vom Projekt noch nicht an einem echten Drucker bestätigt (Fort-
schrittsmaßstab, Kamera-Einstellungen und Upload-Status wurden einmal an einem wegwerfbaren OctoPrint 2.0.3
mit seinem virtuellen Drucker gemessen).

### PrusaLink (Prusa)

**Einstellungen → Drucker → PrusaLink-Drucker hinzufügen** oder die PrusaLink-Karte im Einrichtungsassistenten:
die Adresse, den Port (80, falls nicht geändert), den Benutzernamen (meist `maker`, bei einem PrusaLink auf einem
Raspberry Pi der dort gewählte Name) und das auf dem Drucker angezeigte Passwort. AMPI verbindet sich nur mit der
modernen `/api/v1/*`-API per HTTP Digest: Status, Temperaturen (nur lesend), Fortschritt und Zeiten; Pausieren,
Fortsetzen und Abbrechen per Auftrag; Senden mit dem rohen PUT, den die Firmware meldet
(`capabilities.upload-by-put`), dann Starten. Eine Firmware ohne diese Fähigkeit bekommt keinen Upload. Die
Kamera ist, falls vorhanden, nur als Einzelbild verfügbar (kein Stream in v1). Abfrage alle 2 s beim Drucken,
sonst 5 s; bei Druckern mit mehreren Werkzeugen (XL) wird nur eine Düse gemeldet, weil v1 keine Werte je
Werkzeug hat. Neu, noch nicht bestätigt.

### Marlin über USB

Ein Drucker-Board mit Marlin-Firmware, per USB an dem Computer angeschlossen, auf dem AMPI läuft, findest du
im Einrichtungsassistenten unter **Per USB angeschlossen**: Drücke dort *Prüfen* (das Öffnen des Ports startet
viele Boards neu – prüfe keinen Drucker, der von seiner SD-Karte druckt) und, wenn das Board als Marlin
antwortet, speichert *Als Marlin-Drucker hinzufügen* den seriellen Port und die von der Prüfung gefundene
Baudrate. Unter **Einstellungen → Drucker → Marlin-Drucker hinzufügen** kannst du Port (z. B. `COM3` oder
`/dev/ttyUSB0`) und Baudrate (115200 oder 250000) auch selbst eintragen. AMPI öffnet den Port nur, wenn du
**Verbinden** drückst – nie beim Start, nie durch die KI, die Druckwarteschlange oder einen MCP-Client –, weil
Boards, die beim Öffnen zurückgesetzt werden, einen am Display gestarteten Druck beenden können. **Trennen**
schließt ihn wieder. Stufe 1 (ADR 0007) umfasst Status und Temperaturen, die Dateiliste der SD-Karte, Starten,
Anhalten, Fortsetzen und Abbrechen eines SD-Drucks sowie einen Not-Stopp (M112), der als unbestätigt angezeigt
wird. AMPI kann eine SD-Datei nicht zurücklesen, ein Start ist daher *ungeprüft*: Nach einem eigenen Dialog
darfst du sie trotzdem starten. Meldet die Firmware keinen Schutz vor thermischem Durchgehen, bittet
AMPI dich in der Bestätigung von Start oder Fortsetzen, dieses Risiko anzuerkennen; in den Einstellungen lässt es
sich nicht vorab bestätigen. Dateien senden, Heizen, Bewegen und das Ausschalten der Heizungen gibt es in Stufe 1 nicht.
Getestet an zwei Prüf-Boards ohne Heizungen und Motoren (Marlin 2.1 auf einem STM32-Board, ein altes Marlin 1.x auf einem
8-Bit-Board, Windows); an einem Drucker noch nicht bestätigt.

**Lange Befehle, Anhalten und Abbrechen** (seit 0.15.2): Läuft ein Befehl der SD-Datei lange – Aufheizen mit
`M190`/`M109`, ein langes `G4` –, bleibt der Drucker verbunden, solange das Board Lebenszeichen sendet (`busy:`-Zeilen
oder beim Heizen Temperaturzeilen mit `W:`), bis zu 20 Minuten. Boards mit Marlin 2.x melden Temperaturen und den
SD-Fortschritt nach dem Verbinden von selbst, die Anzeige bleibt also aktuell. Anhalten, Fortsetzen und Abbrechen
warten auf den laufenden Befehl: AMPI sagt, ob der Befehl noch wartet oder gesendet ist, und zeigt das Ergebnis,
sobald der Drucker es bestätigt. Mit dem Notfall-Parser (`EMERGENCY_PARSER`) geht Abbrechen sofort hinaus (`M524`),
Marlin hält aber erst an, wenn der laufende Befehl endet – während eines `G4 S120` bis zu zwei Minuten später. Ein
Druck, der beim Drücken von **Verbinden** schon lief, erscheint als laufender Druck, bei Marlin 2.x mit Dateinamen.
Hält das Board mit einem schweren Fehler an (Heizung wird nicht warm, thermisches Durchgehen, MINTEMP/MAXTEMP), nennt
AMPI den Grund und die Heizung in Klartext und beendet den Druck als Fehler; schalte das Board aus und wieder ein,
bevor du neu verbindest. Fragen, die der Drucker an seinem Display stellt (Host-Prompts), erscheinen als ein Hinweis
mit ihren Knöpfen; AMPI beantwortet sie nie.

**Alte Firmware** (Marlin 1.x auf 8-Bit-Boards) sendet keine `busy:`-Lebenszeichen: Läuft ein Befehl der SD-Datei
länger als 10 Sekunden ohne eines – ein langes `G4` oder Aufheizen bei Firmware, die beim Warten kein `W:` sendet –,
hält AMPI die Stille für eine verlorene Verbindung und zeigt den Drucker offline, während der Druck weiterläuft;
verbinde danach neu. Solche Firmware meldet weder ihre Fähigkeiten noch einen Schutz vor thermischem Durchgehen,
beantwortet `M112` womöglich nur mit `ok` ohne Haltemeldung, sodass AMPI nicht erkennt, ob es angehalten hat (im Notfall den Netzschalter nutzen) und liest ein großes
`N` irgendwo in einer Zeile als Zeilennummer. Aktualisiere sie, wenn du kannst. Am STM32-Prüf-Board hat das Flashen
einer neuen Firmware die gespeicherten Einstellungen gelöscht: Sichere sie vorher (`M503`). Formatieren lässt sich
die SD-Karte über USB nicht – Marlin hat dafür keinen Befehl: Formatiere sie an einem Computer als FAT32.

### Eine USB-Kamera am Computer, auf dem AMPI läuft

Ein Drucker ohne Kamera (oder mit einer schwachen) kann eine Webcam nutzen, die am Computer mit AMPI steckt, oder das
Kameramodul eines Raspberry Pi. **Einstellungen → Drucker → USB-Kamera verwenden** listet sie auf; *Vorschau* zeigt ein
Bild, *Verwenden* trägt die Kamera-Adresse ein (`usb:<Name>`, `rpicam:0`), danach speichern. Livebild,
Fehldruckerkennung und Ereignisbilder nutzen dann diese Kamera. AMPI schaltet sie nur ein, solange ein Bild gebraucht
wird, und gibt sie etwa 30 Sekunden danach wieder frei.

- **ffmpeg** nimmt die Webcams auf (Windows: `winget install Gyan.FFmpeg`, macOS: `brew install ffmpeg`, Linux: das
  Paket `ffmpeg`); das Kameramodul braucht `rpicam-apps`. Die meisten Webcams liefern selbst MJPEG, das AMPI
  unverändert weiterreicht – selbst ein Raspberry Pi merkt davon kaum etwas.
- **Linux:** Das Benutzerkonto, unter dem AMPI läuft, braucht die Gruppe `video` (die Systemprüfung zeigt den Befehl).
  Docker: die Kamera mit `devices:` in `docker-compose.yml` hineinreichen.
- **macOS:** die Kamera für das Programm erlauben, das AMPI ausführt (Systemeinstellungen → Datenschutz & Sicherheit →
  Kamera). macOS gibt Kameras nur dem Benutzer, der am Bildschirm angemeldet ist; ohne Freigabe kommt kein Bild.
- Eine Webcam kann immer nur ein Programm nutzen: einen Videoanruf oder OBS schließen, der sie belegt.

### Eine Netzwerkkamera (RTSP / ONVIF)

Jeder Druckertyp kann eine IP-Kamera im Heimnetz nutzen. **Einstellungen → Drucker → Netzwerkkamera suchen** fragt
das Heimnetz nach ONVIF-Kameras (oder nimmt die IP-Adresse der Kamera, falls sie auf die Suche nicht antwortet).
Vorher Benutzername und Passwort der Kamera unter **Anmeldung für eine Netzwerkkamera** eintragen; *Videoströme zeigen*
liest dann die Videoströme der Kamera aus, *empfohlen* markiert den leichten zweiten Strom, der für die
Fehldruckerkennung reicht und einen Raspberry Pi schont. *Vorschau* zeigt ein Bild, *Verwenden* trägt die
Kamera-Adresse ein (`rtsp://…`), danach speichern. Eine bekannte Kamera-Adresse geht genauso: einfach ins Feld
Kamera-URL eintragen.

- **ffmpeg** nimmt den Videostrom auf (wie bei einer USB-Kamera), zuerst über TCP, damit er durch Firewalls kommt und
  keine Bilder verliert.
- Benutzername und Passwort stehen nicht in der Adresse: AMPI speichert das Passwort verdeckt wie jeden Zugangscode
  und entfernt beides aus jeder Meldung, jeder Logzeile und jedem Bericht. Eine in eine `rtsp://`-Adresse getippte
  Anmeldung verschiebt AMPI beim Speichern in diese Felder. Nur wenn eine Kamera die Anmeldung in ihrer eigenen
  Adresse verlangt (manche günstige Kameras schreiben sie in den Pfad), bleibt sie dort stehen.
- Ein gespeichertes Passwort gehört zu der Kamera-Adresse (IP-Adresse oder Name), mit der es gespeichert wurde: Nach
  einer Änderung der Adresse das Passwort neu eingeben.
- AMPI liest nur von der Kamera und ändert nie ihre Einstellungen. Suche, Videoströme und Vorschau fragen nur Kameras
  im Heimnetz, und AMPI folgt keiner Adresse, mit der die Kamera auf ein anderes Gerät zeigt.
- ffmpeg bekommt beim Start die Adresse samt Anmeldung: Auf einem Rechner mit mehreren Benutzerkonten können die
  anderen Konten sie in der Prozessliste sehen.
- Viele Kameras antworten über ONVIF erst, wenn es auf ihrer eigenen Webseite eingeschaltet ist (oft mit eigenem
  Benutzer). In Docker erreicht die Suche das Heimnetz nicht: dann die IP-Adresse eingeben.

### Die Kamera gut platzieren

Ein Drucker ohne Kamera zeigt eine Karte **Kamera hinzufügen** mit Hinweisen zur Platzierung (Position und
Winkel, Licht, Fokus, Auflösung und Kabelführung) und Links, die auf Printables, MakerWorld und Thingiverse
eine Halterung für diesen Drucker suchen — AMPI selbst kontaktiert diese Seiten nie; nur der Suchbegriff
verlässt dieses Gerät, wenn du klickst. Mit einer Kamera schickt **Kamerabild prüfen** (in der großen
Kameraansicht und unter Steuerung) ein Bild an das von dir eingerichtete Bildmodell und bewertet fünf Punkte:
Bett vollständig sichtbar, Düse sichtbar, Schärfe, Licht und Blendung und Hintergrund. Die Kamera nach den
Hinweisen umstellen und erneut prüfen; wenn alles passt, wird das Bild als Referenzbild des Druckers
aufbewahrt (die vorige Version bleibt als `.previous`-Datei für eine Generation erhalten) und kann aus der
Karte wieder angezeigt werden. Die Prüfung kann auch der Assistent im Chat ausführen.

## 4. Die Geräteansicht

**Steuerung → Gerät** funktioniert wie das Display des Druckers: Eine Temperatur antippen und das Ziel am
Ziffernblock eingeben, Lüfter oder Geschwindigkeitsmodi öffnen (Leise 50 %, Standard 100 %, Sport 124 %,
Verrückt 166 %), das Licht schalten, den Kopf mit dem Ring verfahren (innen kleine, außen große Schritte, das Haus
fährt alle Achsen auf Referenz) und 10 mm extrudieren oder zurückziehen. Zur Sicherheit gilt:

- Verfahren, Referenzfahrt und Extrudieren sind gesperrt, solange der Drucker druckt, pausiert oder beschäftigt ist,
- Extrudieren braucht mindestens 170 °C an der Düse; beim Werkzeugwechsler extrudiert nur der aktive Kopf,
- eine einzelne Bewegung ist höchstens 50 mm lang, die Software-Endschalter des Druckers gelten zusätzlich,
- der KI-Assistent kann keine dieser Funktionen auslösen.

Drei Designs übernehmen den Look der Drucker: **Touchscreen Limette** (Grafit-Kacheln mit Symbolleiste),
**Touchscreen Kobalt** (graue Kacheln auf Schwarz, blaue Auswahl) und **Slicer hell** (wie der Geräte-Tab eines
Slicers).

## 5. KI und Sprache

Unter **Einstellungen → KI** einen oder mehrere Anbieter eintragen; der erste, der antwortet, wird genutzt. Ein
lokaler Server wie llama.cpp, Ollama oder LM Studio hält alles in deinem Netz, Claude, OpenAI oder Gemini brauchen
einen API-Schlüssel. Sprachausgabe und -erkennung stellst du unter **Einstellungen → Sprachausgabe** und **Spracherkennung** ein – Details in der
[README](../README.de.md#sprache).

## 6. Vom Handy aus mit Tailscale

1. [Tailscale](https://tailscale.com) auf dem AMPI-Rechner und dem Handy installieren und mit demselben Konto anmelden.
2. In der Tailscale-Verwaltung MagicDNS und HTTPS-Zertifikate aktivieren.
3. Auf dem AMPI-Rechner: `sudo tailscale serve --bg --https=443 http://127.0.0.1:8770`
4. In AMPI am Rechner: **Einstellungen → Benachrichtigungen & System → Handy verbinden …**. AMPI findet die Adresse,
   die `tailscale serve` ihm gibt, und zeigt einen QR-Code. Mit der Kamera des Handys scannen: Das Handy öffnet AMPI
   und ist angemeldet. Der QR-Code enthält einen Code, der 10 Minuten gilt, nie dein Zugangstoken. AMPI ist nur in
   deinem Tailnet erreichbar.
5. AMPI auf den Home-Bildschirm legen: iPhone und iPad *Teilen → Zum Home-Bildschirm*, Android Browsermenü →
   *App installieren*. Fragt die Home-Bildschirm-App nach einer Anmeldung, den Code eintippen, der neben dem QR-Code
   steht (solange der Dialog offen ist).
6. In der App **Ereignisse → Benachrichtigungen auf diesem Gerät → Einschalten** tippen. AMPIs Meldungen kommen jetzt
   auch bei geschlossener App an (Web Push, ab iOS 16.4; ohne Konto und ohne App-Store). Zur Wahl stehen *wichtige
   Ereignisse*, *nur Druckaufträge* oder *alle Ereignisse*; die Geräte stehen unter Einstellungen → Benachrichtigungen
   & System. Für Ansagen einmal auf „Ansagen an“ tippen.

Benachrichtigungen brauchen AMPI unter einer HTTPS-Adresse; die normale Netzwerkadresse `http://192.168.…` reicht für
alles andere. Hinter einem eigenen Reverse-Proxy mit Zertifikat (z. B. auf einer Synology) klappt es genauso mit
dessen Adresse.

## 7. Auf einem Heimserver betreiben

```
python3 -m venv /opt/ampi/.venv
/opt/ampi/.venv/bin/pip install git+https://github.com/apohl23-oss/ampi
/opt/ampi/.venv/bin/ampi install --port 8770    # systemd-Benutzerdienst + Desktop-Eintrag
sudo loginctl enable-linger $USER               # Start beim Hochfahren, noch vor der Anmeldung
```

Später aktualisieren mit `pip install -U git+https://github.com/apohl23-oss/ampi` (oder die neue Version über die alte kopieren – ohne `.venv` und
den Datenordner) und `systemctl --user restart ampi`. Den Datenordner fasst ein Update nie an.

## 8. Deine Daten privat halten

Alles Persönliche liegt im **Datenordner**, nie im Programm:

| Datei | Inhalt |
|---|---|
| `config.json` | Druckeradressen, Seriennummern, Zugangscodes, API-Schlüssel, SSH-Ziele, die Zugangstoken der Weboberfläche |
| `ampi.db`, `bilder/` | deine Ereignisse, Druckhistorie und Statistik (SQLite) und Kamerabilder |

Der Datenordner ist `~/.local/share/ampi` (Linux), `~/Library/Application Support/AMPI` (macOS),
`%APPDATA%\AMPI` (Windows) oder das, worauf `AMPI_DATA` bzw. `--data` zeigt. Sichere ihn mit `ampi backup` (oder
unter Einstellungen → Sicherung, dann ohne Zugangscodes und Schlüssel) – und halte ihn aus jedem
Repository heraus. Eine Sicherung von `ampi backup` enthält alle Geheimnisse aus `config.json`: Sie gehört genauso
wenig in ein Repository.

Wenn du einen eigenen Fork oder eigene Änderungen teilst:

1. `.private-words.example` nach `.private-words` kopieren und eintragen, was deine Einrichtung erkennbar macht:
   Rechnernamen, dein Tailnet, WLAN-Name, Benutzername. Die Datei steht in `.gitignore`.
2. `python contrib/check_private.py` ausführen (mit `--config /pfad/zum/datenordner/config.json`, falls dein
   Datenordner woanders liegt). Es sucht nach API-Schlüsseln, privaten Schlüsseln, privaten Netzwerkadressen,
   Tailscale-Rechnernamen, jedem Wert aus deiner Konfiguration und jedem Begriff aus `.private-words` – auch in
   Bildern – und nennt nur, *wo* es etwas gefunden hat, nie das Geheimnis selbst. Die Tests und die CI führen
   dieselbe Prüfung aus.
3. Persönliche Notizen wie Befehle mit echten Rechnernamen in Dateien namens `*.local.*` ablegen – sie werden ignoriert.
4. Zugangscodes und Tokens nie in Issues, Screenshots oder Chats einfügen. Ist einer nach außen gelangt, am Drucker
   erneuern und in AMPI und allen anderen Programmen nachtragen.
