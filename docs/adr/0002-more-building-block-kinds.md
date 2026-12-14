# ADR 0002: More building block kinds – AI, notifications, voice, image checks

- Status: accepted (implemented in stage 1b)
- Date: 2026-12-14
- Builds on: [ADR 0001](0001-building-blocks.md) (the registry, manifests, sources, switching on)

## Context

ADR 0001 made printer drivers building blocks. Four more parts of AMPI choose an implementation by a config value and
know their implementations in several places: AI providers (`ai.providers[].kind`: `openai`, `anthropic`), webhook
formats (`webhooks[].format`: `json`, `ntfy`, `discord`, `slack`), voice (`tts.provider` and `stt.provider`:
`browser`, `openai`, `ssh`) and image checks (`vision.backend`: `ai`, `obico`). Each was analysed (where the value is
read, every list of implementations, the exact interface, the runtime when an implementation is missing); this ADR
turns those analyses into one contract.

## Decision

1. Five new kinds: `ai`, `notify`, `tts`, `stt`, `vision`. TTS and STT are separate kinds: they have separate config
   sections, separate settings and different interfaces, and a key may exist in both (`openai`).
2. The rules of ADR 0001 hold for every kind unchanged: the key is today's config value, built-ins register at import
   time without importing their module, nothing of a building block runs before the user switches it on, an unusable
   building block stays listed with its reason.
3. A setting that names a missing or switched-off building block is never rewritten or dropped. The part of AMPI that
   needs it says why it cannot work, in the place where the user looks: the provider's error in the AI fallback chain,
   the webhook's status, the voice error, the image check's card.
4. Manifest `fields` are allowed for every kind. Where the values live depends on the kind (see "Settings of a
   building block").
5. The built-in forms of the settings page stay hand-made; only building blocks from outside use the generic form
   built from their fields.

## Contract (stage 1b)

### Shared groundwork (done first, before the kinds)

`ampi/plugins.py`:

- `KINDS = ("printer", "ai", "notify", "tts", "stt", "vision")`.
- `RESERVED_FIELD_KEYS: dict[str, tuple[str, ...]]` – keys a field of that kind may not use, because AMPI manages
  them: `printer` = `GENERIC_PRINTER_KEYS`; `ai` = `("id", "name", "kind", "enabled")`; `notify` =
  `("id", "name", "url", "enabled", "format", "events", "secret")` (`secret` is the signature secret of every
  webhook); `tts`, `stt`, `vision` = `()`. Replaces the printer-only check; the rule "fields only for kind `printer`"
  is removed.
- `RESERVED_KEYS: dict[str, tuple[str, ...]]` – keys a building block of that kind may not take, because its settings
  live under its key in a section that has settings of its own: `tts` = `("provider", "spell_numbers",
  "browser_voice")`, `stt` = `("provider", "language")`, `vision` = every flat key of the `vision` section. A
  manifest with such a key is refused like any other invalid manifest.
- `SECRET_FIELD_KEYS = ("access_code", "api_key", "password", "secret")` – all four are in `config.SECRET_KEYS`.
- `Registry.resolve(kind: str, key: str, missing: str) -> object`: the loaded entry object of the owner of
  `(kind, key)`; raises `PluginError(missing)` when there is no owner, and the `PluginError` of `Plugin.load()` (switched
  off, cannot be used, could not be loaded – the texts of ADR 0001) otherwise. Callers pass `missing` translated.
- `Plugin.load()` remembers a failed import and raises its error again without running the module, until the next
  search makes new `Plugin` objects: parts of AMPI ask often (the printer card for its image check), and a broken
  module's top-level code must not run on every question.

`ampi/config.py`:

- `plugin_key(value, built_ins: tuple[str, ...], fallback: str, reserved: tuple[str, ...] = ()) -> str` – generalises
  `printer_type`: a built-in value stays, another value matching `KEY_PATTERN` and not in `reserved` stays, everything
  else becomes `fallback`. `printer_type` uses it; tts, stt and vision pass their `RESERVED_KEYS`.
- `keep_plugin_fields(raw: dict, out: dict, reserved: tuple[str, ...] = ()) -> dict` – the loop of
  `normalize_printer` for plugin types, shared: copies every key of `raw` that is not in `out` or `reserved`, matches
  `FIELD_KEY_PATTERN` and holds a str (at most 500 characters), int, float or bool; at most 30 keys; returns `out`.

`ampi/hub.py`:

- `async _plugins_changed()` – called by `set_plugin_enabled` and `rescan_plugins` after the registry was configured:
  reloads the printers (as now), resets the assistant's provider cache (`assistant.reset()`) and broadcasts a fresh
  `client` message (`client_config()`), so browsers stop using a voice provider that was just switched off.

`ampi/web/app.js`:

- `pluginsOf(kind)` – the entries of `S.plugins.plugins` of that kind.
- `kindOptions(kind, builtIns, current)` – select options: the built-ins as given (`[[value, label], …]`), then every
  usable non-built-in plugin of the kind (`[key, name]`), then the current value as `"<value> (not available)"` when
  nothing offers it.
- `pluginFieldsFor(kind, key, pathPrefix)` – the `field()` inputs of a non-built-in plugin's manifest fields under
  `pathPrefix` (e.g. `printers.3`, `ai.providers.0`, `tts.mytts`), or `[]`. The printer form uses these helpers too.

### Settings of a building block

| Kind | Config value that names it | Where its field values live | Built-in keys |
|---|---|---|---|
| `printer` | `printers[].type` | extra keys of the printer entry | `moonraker`, `bambu`, `flashforge`, `reprap`, `demo` |
| `ai` | `ai.providers[].kind` | extra keys of the provider entry | `openai`, `anthropic` |
| `notify` | `webhooks[].format` | extra keys of the webhook entry | `json`, `ntfy`, `discord`, `slack` |
| `tts` | `tts.provider` | `tts.<key>` (a dict) | `browser`, `openai`, `ssh` |
| `stt` | `stt.provider` | `stt.<key>` (a dict) | `browser`, `openai`, `ssh` |
| `vision` | `vision.backend` | `vision.<key>` (a dict) | `ai`, `obico` |

Built-ins keep their settings where they are today (for example `vision.obico_url` stays flat). Normalisation keeps a
non-built-in key's values with `keep_plugin_fields` (for a dict under `tts.<key>`, `stt.<key>`, `vision.<key>`: the
dict itself, filtered the same way); built-in values are normalised exactly as today. Built-in ids:
`ai.openai`, `ai.anthropic`; `notify.json`, `notify.ntfy`, `notify.discord`, `notify.slack`; `tts.browser`,
`tts.openai`, `tts.ssh`, `stt.browser`, `stt.openai`, `stt.ssh`; `vision.ai`, `vision.obico`. Version
`ampi.__version__`, api `">=1.0,<2"`, names marked with `N_`.

### `ai`

- `ampi/llm/__init__.py` registers the built-ins (`ampi.llm.openai_compat:OpenAICompatProvider`,
  `ampi.llm.anthropic_api:AnthropicProvider`). `llm.KINDS` goes.
- Entry object: a class, instantiated as `cls(cfg, settings)` (`cfg` the provider entry, `settings` the whole `ai`
  section), with `async chat(system, history, user_text, tools, run_tool, images=None) -> str`,
  `async list_models() -> list[dict]` (`{"id", "name"}`, optional `"running"`) and `async resolve_model() -> str`;
  errors as `ProviderError`. A loaded object that is no class with those three methods is unusable:
  `"The building block “{name}” does not provide an AI provider."`
- `create_provider(cfg, settings)` uses `REGISTRY.resolve("ai", kind, missing=tr("No building block for the AI kind
  “{kind}”."))`; a `PluginError` becomes `ProviderError(str(exc))`, so the fallback chain moves on and the final error
  names every provider with its reason. A missing kind still means `openai`.
- `config.normalize_provider`: `kind` through `plugin_key(…, ("openai", "anthropic"), "openai")`. A non-built-in kind
  gets `id`, `name`, `kind` and `enabled` from AMPI and keeps every other value with `keep_plugin_fields`: its
  `model`, `base_url` or `effort` are its own fields, of its own type. The rules for those keys (text, the effort
  list) stay keyed to the built-in names.
- A building block that raises something other than `ProviderError` from `chat` ends the fallback chain for that
  question (the chat answers with the error); raising `ProviderError` lets the next provider try.
- Settings page: the kind select from `kindOptions("ai", …)`, a non-built-in kind shows its fields, one "Add <name>"
  button per usable `ai` plugin.

### `notify`

- New `ampi/notify_formats.py` holds the four bodies as functions `build_json`, `build_ntfy`, `build_discord`,
  `build_slack` (unchanged output; `build_json` keeps the `X-AMPI-Signature` HMAC). `ampi/webhooks.py` registers them.
- Entry object: a callable `build(hook: dict, record: dict, state: dict | None = None) -> tuple[bytes, dict]` – the
  body as UTF-8 bytes and the headers (with `Content-Type`). Not callable: unusable.
- `webhooks.build` resolves the format with `REGISTRY.resolve("notify", fmt, missing=tr("No building block for the
  notification format “{format}”."))`; an empty format means `json`. A format that cannot be resolved is not sent:
  `send` records the reason in `status` and returns False, and `POST /api/webhooks/{id}/test` answers it. `send`
  catches every exception of a building block (not only network errors) and records it – a dispatch task never dies.
- `config.normalize_webhook`: `format` through `plugin_key(…, built-ins, "json")`; a non-built-in format keeps its fields.
- Settings page: format select from `kindOptions("notify", …)`, fields of a non-built-in format.

### `tts` and `stt`

- New `ampi/voice_providers.py` holds the built-in classes and registers them; `ssh_argv`, `run_ssh`, `audio_type`
  and the HTTP helpers stay importable from `ampi/voice.py` for building blocks to reuse.
- TTS entry object: a class, instantiated without arguments, with
  `async synthesize(self, cfg: dict, text: str) -> tuple[bytes, str] | None` (`cfg` = `tts.<key>`, `text` already
  prepared by `sprechtext`; `None` = the browser speaks). STT: `async hear(self, cfg: dict, wav: bytes, language: str)
  -> str`. Errors as `VoiceError`.
- `voice.synthesize(tts, text)` and `voice.transcribe(stt, wav)` keep their signatures and become dispatchers: number
  spelling and the WAV check stay there; missing →
  `VoiceError(tr("No building block for the speech output “{provider}”."))` /
  `VoiceError(tr("No building block for the speech recognition “{provider}”."))`, otherwise the `PluginError` text as
  `VoiceError`. `hub.say` keeps falling back to the browser.
- `config`: `tts.provider` / `stt.provider` through `plugin_key(…, ("browser", "openai", "ssh"), "browser")`; a
  non-built-in provider keeps `tts.<key>` / `stt.<key>`.
- Settings page: provider selects from `kindOptions`, fields of a non-built-in provider under `tts.<key>` / `stt.<key>`.

### `vision`

- `ampi/vision.py` turns `_ai` and `_obico` into the built-in classes `AiCheck` and `ObicoCheck` and registers them.
- Entry object: a class, instantiated as `cls(vision)` (the `Vision` object: `vision.cfg`, `vision.hub`), with
  `async check(self, data: bytes, mime: str) -> dict` returning one of the two result shapes – AI
  `{"visible": bool, "failure": bool, "confidence": float, "reason": str}` or score `{"score": float, "boxes": int}` –
  and optionally `ready(self) -> bool` (default True; `AiCheck.ready()` is `hub.assistant.ready`). A result in neither
  shape is an error result, not "no failure". `Vision` wraps the call in `asyncio.wait_for(…, CHECK_TIMEOUT_S)`
  (60 s).
- `Vision.check` resolves the backend with `REGISTRY.resolve("vision", backend, missing=tr("No building block for
  the image check “{backend}”."))`; a `PluginError` becomes the usual error result (level "off" on the card) and
  `Vision.active` is False. Because no check starts while `active` is False, `Vision.problem()` gives the reason the
  chosen check cannot run at all, and the card of a printing printer shows it (level "off") until it is fixed; an AI
  check that only waits for the assistant shows no card, as before. Changing the backend resets the per-job
  judgement (`_jobs[pid]`).
- `config.normalize_vision`: `backend` through `plugin_key(…, ("ai", "obico"), "ai")`; a non-built-in backend keeps
  `vision.<key>`.
- Settings page: backend select from `kindOptions("vision", …)`, fields of a non-built-in backend under `vision.<key>`.

## Order of work

1. Shared groundwork (above), with tests; the printer form moves to the shared helpers.
2. The four kinds in parallel (ai, notify, tts+stt, vision), each on its own branch from the groundwork, each with its
   own tests; existing tests stay green unchanged except where a test swaps a private method that becomes a building
   block (there it registers a fake building block instead).
3. Documentation: `docs/plugins.md` gets one section per kind with its entry object, and the example list.

## Consequences

- One place decides which implementations exist for every part that has more than one.
- Building blocks from outside can add AI providers, notification formats, voice providers and image checks without a
  new AMPI release – inside AMPI's process and with its rights, as in ADR 0001.
- The interfaces above become plugin API 1.0 for their kind; changing them follows the versioning rule of ADR 0001.
