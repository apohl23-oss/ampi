# n8n-Beispiel: Bestellungen per Mail drucken

*English: [README.md](README.md)*

▶ **[Video: dieses Beispiel in einem echten Lauf](https://youtu.be/il0qHSPaf4o)** – eine Bestell-Mail mit fünf
Positionen, vier Drucker, 31 Minuten später gedruckt (1½ Min.) · [englische Fassung](https://youtu.be/VFsuDoOS_LI)

Ein [n8n](https://n8n.io)-Workflow, der aus einer Bestell-Mail einen Druck macht, durchgehend und ohne Cloud:

1. Eine Bestell-Mail kommt herein, mit einer Position oder mehreren („3 Namensschilder AMPI in Lila, 2 ANNA in Rot,
   1 LEA in Gold aus TPU“).
2. Ein **lokales Modell** (Ollama) liest daraus jede Position (Artikel, Text, Farbe, Material, Anzahl) und die
   Bestellnummer.
3. n8n fragt **AMPI** nach den Druckern und ihrer Warteschlange und gibt jeder Position einen freien Drucker, der ihr
   Material in ihrer Farbe geladen hat (dieselbe Farbe dem Namen nach). Die Positionen einer Bestellung verteilen sich
   auf mehrere Drucker.
4. Eine kleine **Brücke** auf dem AMPI-Rechner baut das Namensschild (STL) mit allen Stück einer Position auf einer
   Platte, so viele dort Platz haben, und **slict** es für diesen Drucker.
5. n8n stellt jede Datei mit Bestellnummer, Fach bzw. Kopf, Bettvermessung und Flusskalibrierung in **AMPIs
   Druckwarteschlange**. AMPI startet sie, sobald die Platte als frei bestätigt ist.
6. n8n schickt die Bestätigung: Den Dank schreibt das lokale Modell, die Liste der Positionen (Spule, Farbcode,
   Drucker, Druckzeit, ob eine Position auf ihren Drucker wartet) kommt aus den Daten. AMPIs **Webhook** meldet jeden
   Start und jedes Ende, n8n schreibt der Kundin jeweils wieder („Druck gestartet“, „Position 2 von 4 fertig“,
   „komplett fertig“).

Workflow, Prompts, Mails und Knotennamen sind deutsch (eine kleine deutsche Druckerei), der Code in diesem Ordner ist
englisch.

## Was in diesem Ordner liegt

| Datei | Aufgabe |
|---|---|
| `order-by-mail.json` | Der n8n-Workflow (in n8n importieren). Zugänge stehen nur mit ihrem Namen darin |
| `bridge.py` | HTTP-Brücke zwischen dem n8n-Container und dem AMPI-Rechner: lokales Modell, Slicen, geslicte Dateien, die Aufträge für die Statusmails, Durchreichen an AMPI |
| `slicer.py` | Slict ein STL je Drucker: Bambu-Studio-Befehlszeile für Bambu-Drucker, OrcaSlicer mit den U1-Profilen von Snapmaker Orca für den Snapmaker U1 |
| `metadata.py` | Ergänzt, was die Bambu-Studio-Befehlszeile im 3MF weglässt (Modellkennung, Zeit der ersten Schicht, Plattenbilder), damit Display und Startprüfung des Druckers es annehmen |
| `nametag.py` | Baut das Namensschild: abgerundete Platte mit Schlüsselring-Loch, Text erhaben obendrauf |
| `mailinbox.py` | Ein kleines lokales Postfach für die Demo: nimmt Mails ohne Konto an, speichert sie als `.eml` und gibt Bestell-Mails an n8n weiter |
| `send_order.py` | Schickt eine Testbestellung an dieses Postfach |
| `bridge.example.json`, `mail.example.json` | Einstellungen für Brücke und Postfach |
| `systemd/` | Benutzerdienste für Brücke und Postfach |

## Was du brauchst

- **AMPI** ab 0.15.3 mit seinem Zugangstoken (`data/zugangstoken.txt`) und mindestens einem Drucker mit geladenem
  Filament.
- **n8n 2.x**, hier in einem Container (Docker oder Podman) auf dem AMPI-Rechner.
- **Ollama** mit einem kleinen Modell, das JSON liefern kann, getestet mit `qwen3.5:4b`.
- **Linux mit Flatpak** für die Slicer: Bambu Studio (`com.bambulab.BambuStudio`) für Bambu-Drucker; OrcaSlicer
  (`com.orcaslicer.OrcaSlicer`) und Snapmaker Orca (`io.github.Snapmaker.Snapmaker_Orca`, davon nur die Profile) für den
  Snapmaker U1. Andere Drucker brauchen einen Eintrag in `slicer.py`.
- **Python ab 3.11 mit Pillow** für die Brücke (AMPIs eigene Umgebung hat es) und eine fette serifenlose Schrift
  (DejaVu, Noto oder Liberation).

## Einrichten

1. **Dateien.** Diesen Ordner auf dem AMPI-Rechner nach `~/ampi-n8n/` kopieren.
2. **Brücke einstellen.** `bridge.example.json` nach `~/.config/ampi-n8n/config.json` kopieren (oder die Datei in
   `AMPI_N8N_CONFIG` angeben). Ein langes Zufalls-`token` setzen. `bind_host` ist die Adresse, unter der der
   n8n-Container den Rechner erreicht, `allowed_client_network` das Container-Netz: bei Dockers Standardnetz
   `docker network inspect bridge -f '{{(index .IPAM.Config 0).Gateway}} {{(index .IPAM.Config 0).Subnet}}'`, bei
   Podman `podman network inspect <netz>`. Die Brücke lauscht dann nur dort und antwortet nur diesem Netz.
   Die Datei mit `chmod 600` schützen.
3. **Drucker.** `PRINTERS` und `FILAMENTS` in `slicer.py` anpassen: Schlüssel sind AMPIs Drucker-IDs, Werte die Namen
   der Systemprofile des Slicers für Maschine, Prozess und Filament.
4. **Postfach.** `mail.example.json` nach `~/.config/ampi-n8n/mail.json` kopieren. Die Container-Adresse unter `hosts`
   ergänzen, damit n8n seine Antworten dorthin schicken kann. `webhook` ist die Produktiv-Webhook-Adresse des
   Workflows, vom Rechner aus gesehen.
5. **Beide starten.** Die zwei Dateien aus `systemd/` nach `~/.config/systemd/user/` kopieren, die Python-Pfade
   anpassen, dann `systemctl --user daemon-reload && systemctl --user enable --now ampi-n8n-bridge ampi-n8n-mail`.
   Prüfen: `curl -H "Authorization: Bearer <Brücken-Token>" http://<bind_host>:18870/health`.
6. **Zugänge in n8n.** Drei Zugänge mit genau diesen Namen anlegen, dann findet der Workflow sie beim Import:

   | Name | Art | Wert |
   |---|---|---|
   | `AMPI-Brücke (Modell, Slicer)` | Header Auth | Name `Authorization`, Wert `Bearer <Brücken-Token>` |
   | `AMPI Vollzugriff` | Header Auth | Name `Authorization`, Wert `Bearer <AMPI-Zugangstoken>` |
   | `Demo-Postfach (lokal)` | SMTP | Host: die Container-Adresse des Rechners (oder `host.docker.internal`), Port 2525, ohne SSL, ohne Benutzer |

7. **Workflow.** In n8n: *Workflows → Import from File* → `order-by-mail.json`. Im Knoten **Einstellungen** setzen:
   `bruecke` (die Brücke, vom Container aus gesehen: `http://host.docker.internal:18870` bei Docker – n8n dann mit
   `--add-host=host.docker.internal:host-gateway` starten – oder `http://host.containers.internal:18870` bei Podman),
   `drucker_erlaubt` (AMPI-Drucker-IDs, die der Workflow nutzen darf, durch Komma getrennt), `modell` und `absender`.
   Dann veröffentlichen.
8. **Webhook in AMPI.** In AMPI: *Einstellungen → Webhooks* → neuer Webhook, Format JSON, Auswahl *Druckaufträge*,
   Adresse die Produktiv-Adresse des n8n-Pfads `ampi-ereignis` (zum Beispiel
   `http://127.0.0.1:5678/webhook/ampi-ereignis`).

## Ausprobieren

```sh
python3 ~/ampi-n8n/send_order.py 2026-0001 "AMPI" Lila
```

Nach etwa einer Minute steht der Eintrag „Bestellung 2026-0001“ in AMPIs Warteschlange, und die Bestätigungsmail liegt
in `~/ampi-n8n/mail/`. In AMPI bestätigen, dass die Platte frei ist: Der Druck startet, die Mails „Druck gestartet“ und
„Druck fertig“ folgen. Unter *Executions* zeigt n8n jeden Schritt.

## Sicherheit

- Die Brücke lauscht nur an der Adresse des Container-Netzes, antwortet nur Clients aus `allowed_client_network` und
  verlangt ihr Token für Modell, Slicer und Dateien. `/ampi/…` reicht sie unverändert durch: Das Zugangstoken aus dem
  n8n-Zugang prüft AMPI selbst.
- Die Brücke startet nur Modelle, die unter `models` stehen.
- Das Demo-Postfach nimmt Mails von jedem an, der es erreicht, ohne Anmeldung. Nur an lokale und Container-Adressen
  binden, nie an eine öffentliche.
- AMPIs Zugangstoken kann die Drucker steuern. Es gehört in den n8n-Zugang, nicht in den Workflow.

## Grenzen

- Nur Namensschilder: bis zu 8 Positionen je Mail, je Position bis zu 14 Zeichen und 6 Stück. Die Stück einer
  Position teilen sich eine Platte, solange sie Platz haben; der Rest kommt auf weitere Platten, nacheinander gedruckt.
- Die Slicer-Profile liegen an Linux-Flatpak-Pfaden. Den Snapmaker U1 slict OrcaSlicer mit den flach aufgelösten
  U1-Profilen von Snapmaker Orca, weil dessen eigene Befehlszeile (2.4.0) beim Laden eines Prozessprofils abstürzte.
  Die eine Einstellung, die OrcaSlicer nicht kennt, `chamber_cooling_mode` (der Luftreiniger des U1), ist auf starke
  Kühlung festgelegt.
- Die Farbe wird über ihren Namen verglichen: Eine Spule, deren Name ein Farbwort enthält („Feuerrot“ endet auf
  „rot“, „Matte Red“), hat diese Farbe; jede andere Spule und jedes Fach bekommt die Farbe der Tabelle im Workflow,
  die ihrem RGB-Wert am nächsten liegt. Angenommen wird nur derselbe Name, eine rote Spule druckt also nie eine
  pinke Bestellung, wie nah die RGB-Werte auch liegen. Ist die Farbe nicht geladen, sagt die Bestätigung das ab;
  weitere Farben gehören in die Tabelle im Knoten *Positionen zuordnen*.
- Bambu-Drucker werden für den Plattentyp `BED_TYPE` in `slicer.py` geslict oder für den, den ein Drucker in
  `PRINTERS` nennt (`"bed_type": "High Temp Plate"` für eine glatte PEI-Platte), mit der Betttemperatur, die eine
  Platte je Material braucht (`"bed_temps": {"PLA": 65}`). Trag die Platte ein, die wirklich im Drucker liegt: Der
  X1 Carbon liest sie über einen kleinen QR-Code und hält beim Start an („erkannte Druckplatte stimmt nicht mit der
  Gcode-Datei überein“), wenn die Datei eine andere nennt. Die Werte in `slicer.py` sind die des Prüfstands: glatte
  PEI-Platten mit PLA bei 65 °C und PETG bei 75 °C, dazu eine TPU-Spule für 205–230 °C. Bambus Startcode spült am
  oberen Ende des Spulenbereichs; eine Spule, die tiefer liegt als das Profil, nennt ihren Bereich in `nozzle_ranges`.
- Das lokale Modell schreibt nur den Dank in der Bestätigung. Alles mit Zahlen (Positionen, Druckzeiten, welche
  Position wartet) setzt der Knoten *Mail zusammensetzen* zusammen: Ein 4B-Modell, das den Stand des Drucks schildern
  sollte, gab seine Anweisungen an die Kundin weiter. Eine Antwort mit eigener Anrede oder mit Aussagen zum Druck
  ersetzt ein fester Satz.
- Eine Position wartet in AMPIs Warteschlange, solange ihr Drucker belegt oder seine Platte nicht als frei bestätigt
  ist; die Bestätigung sagt das, und die Startmail folgt, wenn sie startet.
- Die Brücke legt jeden Auftrag für die Statusmails als Datei unter `orders_dir` ab: n8ns statische Daten sind eine
  Momentaufnahme je Ausführung, und zwei gleichzeitig eingehende Bestellungen überschrieben sich gegenseitig. Die Brücke
  slict einen Auftrag nach dem anderen, und der Workflow gibt AMPIs Warteschlangen-Aufruf bis zu 15 Minuten, weil AMPI
  womöglich erst nach seiner gesprochenen Ansage antwortet.
- Für den echten Einsatz Webhook-Auslöser und Demo-Postfach durch n8ns IMAP-Auslöser und den SMTP-Server der Druckerei
  ersetzen.

Getestet am 30.12.2026 mit AMPI 0.15.3, n8n 2.x in Podman und Ollama `qwen3.5:4b`, mit einer Bestellung über fünf
Positionen, gedruckt auf vier Druckern gleichzeitig: einem Bambu Lab X1 Carbon und zwei A1 mini (Bambu Studio 2.9.2)
sowie einem Snapmaker U1 (OrcaSlicer 2.5.5 mit den Profilen von Snapmaker Orca 2.4.0).
