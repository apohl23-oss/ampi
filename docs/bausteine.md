# Bausteine

Bausteine erweitern AMPI, ohne dass du eine neue AMPI-Version installierst. Im Moment sind das Druckertreiber:
Ein Baustein bringt einen Druckertyp mit, den AMPI von sich aus nicht kennt. Später kommen weitere Arten dazu.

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
4. Lege unter **Einstellungen → Drucker** einen Drucker dieses Typs an. Die Felder, die der Baustein mitbringt,
   stehen im Formular.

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

Mehr für Plugin-Autoren steht in [docs/plugins.md](plugins.md) (englisch).
