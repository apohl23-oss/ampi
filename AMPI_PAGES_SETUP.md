# AMPI – GitHub Pages einrichten

Dieses Paket überträgt den bestehenden AMPI-Webseitenentwurf als statische,
zweisprachige Website in das Repository `apohl23-oss/ampi`.
AMPI-Anwendungscode, CI und Release-Builds bleiben unangetastet.

## Inhalt

- `website/`: HTML, CSS, JavaScript und Projektgrafiken/Screenshots.
- `.github/workflows/ampi-pages.yml`: separater Build- und Deployment-Workflow.
- `.github/scripts/ampi_pages_release.py`: erzeugt beim Build eine öffentliche
  JSON-Datei mit der neuesten stabilen Release-Version und den passenden
  Installer-Links. GitHub-Token werden nicht veröffentlicht.
- `website/release.json`: neutraler Fallback für die lokale Vorschau.

## 1. In einem separaten Branch integrieren

Voraussetzung: Schreibberechtigung am eigenen Repository und eine aktuelle,
saubere Arbeitskopie. Das Archiv zunächst prüfen. Falls einer der Pfade bereits
existiert, die Dateien manuell abgleichen und nicht blind überschreiben.

```bash
git clone https://github.com/apohl23-oss/ampi.git
cd ampi
git switch main
git pull --ff-only
git switch -c docs/ampi-website
unzip -l /pfad/AMPI_GitHub_Pages_Paket.zip
unzip -n /pfad/AMPI_GitHub_Pages_Paket.zip -d .
git status --short
```

Wird eine bestehende Arbeitskopie benutzt, die ersten beiden Befehle weglassen.
Dateien und Änderungen vor dem Commit kontrollieren.

## 2. Lokal ansehen

```bash
python3 -m http.server 8080 --bind 127.0.0.1 --directory website
```

Im Browser http://127.0.0.1:8080 öffnen. Die neutralen Release-Links führen
auch ohne generierte Metadaten zur Release-Übersicht. Diese Vorschau startet
keine AMPI-Anwendung und verbindet sich nicht mit echten Druckern.

Vor der öffentlichen Freigabe Screenshots, Kompatibilitätsangaben,
Downloadtexte, Links sowie Datenschutz- und Anbieterinformationen prüfen.
Die unterstützten Druckermodelle und deren Teststatus werden als redaktionelle
Inhalte gepflegt; sie werden nicht automatisch aus Releases abgeleitet.

## 3. Pull Request erstellen

```bash
git add website .github/workflows/ampi-pages.yml .github/scripts/ampi_pages_release.py AMPI_PAGES_SETUP.md
git commit -m "docs: add AMPI project site and GitHub Pages workflow"
git push -u origin docs/ampi-website
```

Auf GitHub einen Pull Request nach `main` öffnen. Erst nach Freigabe des
Designs und der Inhalte mergen.

## 4. GitHub Pages einmalig aktivieren

1. Im GitHub-Repository **Settings → Pages** öffnen.
2. Unter **Build and deployment → Source** die Option **GitHub Actions** wählen.
3. Unter **Actions → AMPI Website → Run workflow** den Branch `main` auswählen
   und den ersten Lauf starten (nach Merge des Pull Requests).
4. Build- und Deployment-Protokoll sowie die vom Deployment angezeigte URL
   prüfen. Im Environment `github-pages` nach Möglichkeit nur den Branch
   `main` zur Veröffentlichung zulassen.

Voraussichtliche Standardadresse nach erfolgreichem Deployment:
https://apohl23-oss.github.io/ampi/

GitHub-Dokumentation:
https://docs.github.com/pages/getting-started-with-github-pages/configuring-a-publishing-source-for-your-github-pages-site
https://docs.github.com/pages/getting-started-with-github-pages/using-custom-workflows-with-github-pages

## Automatische Aktualisierung

Der Workflow reagiert auf Änderungen an der Website in `main`, einen
manuellen Start, veröffentlichte Releases, den Abschluss des vorhandenen
Workflows `Release` sowie eine tägliche Ausführung als Rückfall.
Die Website wird stets aus `main` gebaut. Nur der Inhalt aus `website/`
wird veröffentlicht; weder Repository-Quellcode noch Tokens gelangen in das
Pages-Artefakt. Ist das aktuelle stabile Release nicht abrufbar oder fehlt
eine passende Installer-Datei, bleibt ein GitHub-Releases-Link nutzbar.

Die tägliche Ausführung ist in UTC definiert und kein garantiert exakter
Ausführungszeitpunkt. Erfolgreiche GitHub-Actions-Läufe und aktiviertes Pages
sind Voraussetzungen für die Veröffentlichung. Bei Änderungen der Namen der
Release-Dateien die Erkennung im Python-Script anpassen.

## Optionale Alternative/Erweiterung

Der gleiche statische Ordner kann alternativ auf einem Webserver auf dem
1blu-Proxmox-Host bereitgestellt werden. Eine öffentliche interaktive
AMPI-Demo mit Backend ist **nicht** Teil dieses Pakets. Sie kann später in
einer separaten, eigens abgesicherten Demo-Umgebung mit simulierten Geräten
betrieben werden, ohne Zugriff auf produktive Drucker oder den Proxmox-Host.
Eine eigene Domain ist nicht vorkonfiguriert.

## Status dieses Pakets

Der Workflow und die Release-Verarbeitung wurden lokal überprüft. Eine
tatsächliche Ausführung der GitHub-Actions-Deployment-Schritte und das
Aktivieren von Pages müssen im Repository erfolgen.
