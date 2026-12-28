# AMPI auf einem Raspberry Pi

*English: [raspberry-pi.md](raspberry-pi.md)*

Ein Raspberry Pi 3B oder neuer reicht, um AMPI rund um die Uhr zu betreiben. Der Pi sammelt nur die Druckerdaten und
liefert die Weboberfläche aus; geöffnet wird AMPI am Handy, Tablet oder PC. Sprache und KI laufen nicht auf dem Pi,
sondern im Browser oder auf dem Server bzw. KI-Anbieter, den du einstellst.

> AMPI 0.3.0 läuft bei einem Tester auf einem Raspberry Pi 3B (Raspberry Pi OS Lite 64-Bit, installiert wie unten mit
> pipx, ohne Docker). Die Werte unten stammen aber noch aus Messungen auf einem PC und einem Linux-Server. Wenn du
> AMPI auf einem Pi betreibst, erzähl gern in den
> [Discussions](https://github.com/apohl23-oss/ampi/discussions), wie es läuft.

## Was du brauchst

| Was | Hinweis |
|---|---|
| Raspberry Pi 3B, 3B+, 4 oder 5 | mit passendem Netzteil |
| microSD-Karte ab 16 GB | oder eine USB-SSD |
| Raspberry Pi OS Lite **64-Bit** (Bookworm oder neuer) | Bookworm bringt Python 3.11 mit, das AMPI braucht. 32-Bit geht mit der Python-Installation unten, aber nicht mit Docker. |
| Netzwerk | Der Pi muss deine Drucker erreichen. Ein Kabel ist zuverlässiger als WLAN (der Pi 3B kann nur 2,4-GHz-WLAN). |

## Was du auf einem Pi 3B erwarten kannst

| Aufgabe | Auf einem Pi 3B |
|---|---|
| Überwachung, Ansagen, Verlauf | kein Problem: AMPI braucht mit vier Druckern etwa 50 MB Arbeitsspeicher |
| G-Code-Prüfung | langsamer als am PC: Eine 50-MB-Datei dauert auf einem aktuellen Laptop etwa 5 s, auf einem Pi 3B bis zu einer Minute. Während der Prüfung braucht AMPI kurz etwa die doppelte Dateigröße zusätzlich an Speicher. |
| Kamera von Klipper-Druckern, Bambu A1 und P1 | kein Problem: Diese Drucker liefern fertige JPEG-Bilder |
| Kamera von Bambu X1, H2 und P2 | geht, kostet aber Rechenzeit: Solange die Übersicht offen ist, startet AMPI alle 5 Sekunden pro Drucker `ffmpeg`, um ein Bild aus dem Videostrom zu dekodieren. Bei mehreren solchen Druckern oder mehreren offenen Browsern ist ein Pi 4 oder 5 die bessere Wahl. |

## 1. Den Pi vorbereiten

1. Mit dem [Raspberry Pi Imager](https://www.raspberrypi.com/software/) **Raspberry Pi OS Lite (64-bit)** auf die
   Karte schreiben. In den Einstellungen des Imagers einen Hostnamen (z. B. `raspberrypi`), Benutzername und
   Passwort, bei Bedarf dein WLAN festlegen und **SSH aktivieren**.
2. Den Pi starten und dich vom PC aus anmelden:

   ```
   ssh <benutzer>@raspberrypi.local
   ```

3. Das System aktualisieren:

   ```
   sudo apt update && sudo apt full-upgrade -y
   ```

Tipp: Gib dem Pi im Router eine feste Adresse (DHCP-Reservierung), dann findest du AMPI immer unter derselben Adresse.

## 2. AMPI installieren

```
sudo apt install -y pipx git ffmpeg
pipx ensurepath
```

Ab- (`exit`) und wieder anmelden, damit die Shell die Programme von `pipx` findet. Dann:

```
pipx install git+https://github.com/apohl23-oss/ampi
ampi --version
```

Auf einem Pi 3B dauert die Installation einige Minuten. `ffmpeg` brauchst du nur für die Kamera der Bambu-Drucker
X1, H2 und P2.

## 3. AMPI automatisch starten

```
ampi install --host 0.0.0.0 --no-shortcuts
sudo loginctl enable-linger $USER
```

- `--host 0.0.0.0` macht AMPI für die anderen Geräte in deinem Netz erreichbar.
- `--no-shortcuts` lässt die Menü- und Desktop-Einträge weg, die ein Pi ohne Desktop nicht braucht.
- `enable-linger` startet AMPI beim Hochfahren, ohne dass sich jemand anmeldet.

Prüfen, ob es läuft: `systemctl --user status ampi` sollte `active (running)` zeigen.

## 4. AMPI öffnen und anmelden

1. Am PC oder Handy `http://raspberrypi.local:8770` öffnen – oder die IP-Adresse des Pi, z. B.
   `http://192.168.1.50:8770` (`hostname -I` auf dem Pi zeigt sie).
2. AMPI lauscht im Netz und hat deshalb beim ersten Start ein Zugangstoken angelegt. Auf dem Pi mit `ampi token`
   anzeigen und damit anmelden. Unter **Einstellungen → Server** lässt es sich ändern.
3. Deine Drucker eintragen, wie in der [Einrichtungsanleitung](einrichtung.md#3-drucker-hinzufügen) beschrieben.

Um AMPI unterwegs vom Handy zu erreichen, Tailscale auf dem Pi einrichten, wie in der
[Einrichtungsanleitung](einrichtung.md#6-vom-handy-aus-mit-tailscale) beschrieben. AMPI muss dann nur noch auf dem Pi
selbst lauschen: `ampi install --host 127.0.0.1 --no-shortcuts`.

## 5. Aktualisieren

AMPI fragt mehrmals täglich bei GitHub nach neuen Ständen und zeigt sie oben in einer Leiste. Mit **Jetzt
aktualisieren** installiert es den neuen Stand selbst in seine pipx-Umgebung und startet neu; auf einem Pi 3B dauert
das einige Minuten. Während eines Drucks oder Vorheizens wird nie aktualisiert.

Von Hand, oder einmalig bei einer Version ohne Update-Leiste:

```
pipx reinstall ampi
systemctl --user restart ampi
```

Den Datenordner `~/.local/share/ampi` fasst ein Update nie an, und vor jedem Update legt AMPI eine Sicherung in
dessen Unterordner `backups/` an. Eine Sicherung zum Mitnehmen schreibt `ampi backup --out ~/`; zurück geht es mit
`ampi restore DATEI` (vorher `systemctl --user stop ampi`) oder in der Weboberfläche unter Einstellungen →
Sicherung.

## Kiosk ohne Desktop

Für einen kleinen Touchscreen fest neben dem Drucker – den üblichen 5 Zoll mit 800x480 – kann AMPI als
Kiosk laufen: cage (ein minimaler Wayland-Compositor) zeigt Chromium im Vollbild, ohne Desktop und
ohne X-Server. AMPIs eigene Bildschirmtastatur (Einstellungen -> Aussehen oder `?kiosk=1` unten)
ersetzt jede fremde Tastatur-Erweiterung.

seatd ist nötig: mit logind allein wird die Kiosk-Sitzung nie aktiv, und cage gibt nach 10 Sekunden
auf. Installieren und aktivieren:

```
sudo apt install cage seatd chromium
sudo systemctl enable --now seatd
```

Starte cage aus deiner eigenen Sitzung oder deinem Autostart, wie es dir lieber ist (seatds Gruppe
`seat` und die Pi-OS-Variante entscheiden den Rest, deshalb steht hier keine fertige
Service-Datei – eine falsche ist schlechter als keine). Die Chromium-Zeile, mit AMPIs Adresse als
Beispiel:

```
cage -- chromium --kiosk --ozone-platform=wayland --touch-events=enabled \
  --autoplay-policy=no-user-gesture-required --disable-features=Translate,TranslateUi \
  --lang=de-DE http://192.168.1.50:8770/?kiosk=1
```

Passe `--lang` an die Sprache der AMPI-Oberfläche an. Wer AMPI mit `?kiosk=1` öffnet, schaltet AMPIs
Bildschirmtastatur für diesen Browser ein; `?kiosk=0` (oder Einstellungen -> Aussehen) schaltet sie
wieder aus. Cage kennt kein wlr-layer-shell, deshalb laufen dort klassische Wayland-Tastaturen wie
wvkbd nicht – AMPIs Tastatur ist der Weg.

Anmelden ohne Tastatur: Auf dem Anmeldebildschirm „Von einem anderen Gerät anmelden“ wählen und den
kurzen Code dann auf einem angemeldeten Handy oder einem Gerät mit vollem Zugriff freigeben (siehe
[ADR 0008](adr/0008-signing-in-a-screen.md)). Tippe das Zugangstoken niemals auf dem Kiosk ein.

SD-Karten fallen aus, meist ohne Vorwarnung. Halte eine Sicherung *außerhalb* der Karte – `ampi backup`
als Zeitschaltuhr, zum Beispiel einmal täglich per crontab (wähle ein Ziel, das nicht auf derselben
Karte liegt, sonst ist die Sicherung wertlos):

```
0 3 * * * /home/pi/.local/bin/ampi backup --out /mnt/backup-laufwerk/ampi
```

Oder nimm von Anfang an eine SSD statt der Karte.

## Alternative: Docker

Nur auf einem **64-Bit**-System – das Image gibt es für `amd64` und `arm64`. Docker braucht selbst zusätzlichen
Speicher; auf einem Pi 3B ist die Python-Installation oben deshalb die sparsamere Wahl. Docker wie für
[Debian](https://docs.docker.com/engine/install/debian/) beschrieben installieren, dann:

```
docker run -d --name ampi --restart unless-stopped -p 8770:8770 \
  -e TZ=Europe/Berlin -v ~/ampi-data:/data ghcr.io/apohl23-oss/ampi:latest
```

Das Image enthält `ffmpeg`. Im Container lauscht AMPI im Netz und legt deshalb beim ersten Start ein Zugangstoken
an: `docker exec ampi ampi token` zeigt es.
Aktualisieren mit `docker pull ghcr.io/apohl23-oss/ampi:latest`, danach den Container entfernen und mit demselben
Befehl neu starten; deine Daten bleiben in `~/ampi-data`.

## Wenn etwas nicht klappt

| Problem | Lösung |
|---|---|
| Zugangstoken vergessen | `ampi token` auf dem Pi (Docker: `docker exec ampi ampi token`). |
| `ampi: command not found` | `pipx ensurepath` ausführen, dann ab- und wieder anmelden. |
| Andere Geräte erreichen AMPI nicht | Mit `--host 0.0.0.0` installieren (Schritt 3). `ss -ltn \| grep 8770` muss `0.0.0.0:8770` zeigen. |
| Kein Kamerabild vom X1, H2 oder P2 | `ffmpeg` installieren, dann `systemctl --user restart ampi`. Am Drucker muss „LAN-Liveview“ an sein. |
| AMPI startet nach einem Neustart nicht | `sudo loginctl enable-linger $USER` (Schritt 3). |
| Alles andere | Ins Protokoll schauen: `journalctl --user -u ampi -e` oder `~/.local/share/ampi/ampi.log`. |
