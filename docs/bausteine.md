# Bausteine

Bausteine erweitern AMPI, ohne dass du eine neue AMPI-Version installierst. Ein Baustein bringt eines dieser Teile
mit: einen Druckertyp, einen KI-Anbieter, ein Format für Benachrichtigungen (Webhooks), eine Sprachausgabe, eine
Spracherkennung oder eine Bildprüfung. Was AMPI selbst mitbringt, steht ebenfalls als Baustein in der Liste.

## Wo die Bausteine liegen

AMPI sucht sie im Ordner `plugins` in deinem Datenordner:

```
<Datenordner>/plugins/<Name des Bausteins>/plugin.json
```

Wo dein Datenordner liegt, hängt von der Installation ab. Den genauen Pfad zeigt die Einstellungsseite unter
**Einstellungen → Bausteine** an. Gibt es den Ordner `plugins` noch nicht, leg ihn einfach an.

## Einen Baustein installieren

1. Kopiere den Ordner des Bausteins – den Ordner mit der Datei `plugin.json` darin – in den Ordner `plugins`.
2. Öffne in AMPI **Einstellungen → Bausteine** und drücke **Erneut suchen**. Der Baustein erscheint in der Liste,
   zunächst ausgeschaltet.
3. Schalte den Baustein ein.
4. Wähle den Baustein dort aus, wo seine Art eingerichtet wird: als Typ eines Druckers, als Art eines KI-Anbieters,
   als Format eines Webhooks, als Sprachausgabe oder Spracherkennung oder als Verfahren der Bildprüfung. Die Felder,
   die der Baustein mitbringt, stehen dann im Formular.

## Was Einschalten bedeutet

Ein eingeschalteter Baustein läuft entweder **in AMPI** oder **in einem eigenen Prozess**. Unter
**Einstellungen → Bausteine** steht unter jedem Baustein, wo er läuft.

- **In AMPI** läuft ein Baustein mit denselben Rechten wie AMPI selbst: Er kann deine Einstellungen und
  Zugangscodes lesen, Verbindungen ins Netz öffnen und Dateien schreiben. Die eingebauten Bausteine laufen immer
  so, ebenso Bausteine von außen, die keinen eigenen Prozess erlauben.
- **Im eigenen Prozess** läuft ein Baustein von außen, wenn er das erlaubt. Stürzt er ab, hängt er oder braucht er
  zu viel Speicher, trifft das nur seinen Prozess: AMPI läuft weiter und startet ihn nach einer Pause neu. Er
  bekommt nur seine eigenen Einstellungen – bei einem Webhook zum Beispiel nie dessen Adresse, bei einem Drucker
  nur dessen eigene Einträge.

Wie weit AMPI einen Baustein im eigenen Prozess eingrenzen kann, hängt vom System ab:

- **Linux mit Landlock** (Kernel 5.13 oder neuer, bei aktuellen Distributionen üblich): Der Baustein kann AMPIs
  Datenordner mit Einstellungen, Zugangscodes und Tokens nicht lesen und nirgends schreiben; ab Kernel 6.7 öffnet
  er ohne die Berechtigung `network` auch keine Verbindungen. Die Seite zeigt „eingegrenzt (Landlock)“.
- **Windows, macOS und Linux ohne Landlock:** AMPI schützt sich vor Abstürzen, Hängern und Speicherhunger, aber
  nicht deine Daten – ohne Landlock kann ein Baustein deine Einstellungen und Zugangscodes weiterhin lesen. Die
  Seite zeigt „nicht eingegrenzt“.

Schalte deshalb nur Bausteine ein, denen du vertraust – am besten solche, die du selbst geschrieben hast oder deren
Quelle du kennst. Bausteine von außen sind aus genau diesem Grund zunächst ausgeschaltet.

Erlaubt ein Baustein beides, wählst du unter **Läuft**, ob er im eigenen Prozess oder in AMPI läuft.

## Wenn ein Baustein im eigenen Prozess stehen bleibt

Unter seinem Namen steht dann, warum, und wann AMPI ihn neu startet. Ist es ein Druckertreiber, zeigt die
Druckerkarte so lange „nicht erreichbar“ mit demselben Grund; läuft der Baustein wieder, verbindet sich der Drucker
von selbst neu. Nach einem Absturz wartet AMPI zuerst eine
Sekunde und verdoppelt die Pause bei jedem weiteren Absturz bis auf eine Minute. Lässt sich ein Baustein gar nicht
laden, bleibt er angehalten, bis du ihn aus- und wieder einschaltest oder **Erneut suchen** drückst – etwa nachdem
du eine neue Fassung in den Ordner kopiert hast.

## Wenn die Suche einen Treiber vor Ort findet

Ein Drucker-Baustein kann in seinem Manifest unter `devices` die Familien nennen, die er steuern kann. Erlaubt
sind genau die neun Familiennamen der Druckersuche: `moonraker`, `bambu`, `flashforge`, `reprap`, `prusalink`,
`octoprint`, `creality`, `elegoo` und `snapmaker2` – jede höchstens einmal; ohne Angabe ist die Liste leer.
`devices` gilt nur für Drucker-Bausteine; bei anderen Arten wird ein nicht leeres Feld abgelehnt.

Findet die Druckersuche ein solches Gerät, für das AMPI noch keinen Treiber hat, und ein installierter, aber
ausgeschalteter Baustein nennt diese Familie, zeigt die Suche den Baustein an und du kannst ihn dort einschalten.
Dazu wird nur das Manifest gelesen: Bevor du den Baustein einschaltest, läuft keinerlei Code von ihm. Den Drucker
trägst du danach unter **Einstellungen › Drucker** mit diesem Baustein ein.

## Wenn ein Drucker nicht verfügbar ist

Fehlt der Baustein zu einem Drucker, ist er ausgeschaltet, passt seine API-Version nicht zu diesem AMPI oder ist
sein Manifest fehlerhaft, verschwindet der Drucker nicht aus den Einstellungen. Er bleibt als **nicht verfügbar**
in der Liste und sagt, warum: etwa dass der Baustein ausgeschaltet ist oder dass es für diesen Typ keinen Baustein
gibt. Schalte den Baustein ein oder installiere ihn; danach verbindet sich der Drucker wieder. Die Einstellungen
des Druckers bleiben dabei erhalten.

## Wenn ein anderer Baustein fehlt

Auch bei den anderen Arten bleibt deine Einstellung stehen, wenn ihr Baustein fehlt oder ausgeschaltet ist. In der
Auswahl steht er dann als **nicht verfügbar**, und AMPI sagt dort, wo du hinschaust, warum es nicht geht:

- **KI-Anbieter:** in der Fehlermeldung der KI; AMPI versucht dann den nächsten Anbieter.
- **Webhook:** im Status des Webhooks und beim Test; die Nachricht wird nicht gesendet.
- **Sprachausgabe und Spracherkennung:** in der Fehlermeldung; Ansagen spricht dann der Browser.
- **Bildprüfung:** auf der Karte des Druckers.

Mehr für Plugin-Autoren steht in [docs/plugins.md](plugins.md) (englisch).
