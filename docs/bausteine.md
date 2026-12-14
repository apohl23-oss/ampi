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

Ein eingeschalteter Baustein läuft mit denselben Rechten wie AMPI selbst: Er kann deine Einstellungen und Tokens
lesen, Verbindungen ins Netz öffnen und Dateien schreiben. Es gibt keine Sandbox. Schalte deshalb nur Bausteine
ein, denen du vertraust – am besten solche, die du selbst geschrieben hast oder deren Quelle du kennst. Bausteine
von außen sind aus genau diesem Grund zunächst ausgeschaltet.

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
