# Example building block: chime instead of a voice

A speech output for AMPI that answers every announcement with a two-tone chime. It shows what a speech output
looks like – bytes out, in a process of its own – and is meant to be copied as the starting point for your own,
for example one that calls a text-to-speech service.

## Install it

1. Copy this whole folder (`example-chime`) into AMPI's plugin folder. That folder is `<data folder>/plugins`;
   the path is shown in **Settings → Building blocks**. If `plugins` does not exist yet, create it.
2. In AMPI, open **Settings → Building blocks** and press **Search again**. "Example: chime" appears, switched off.
3. Switch it on.
4. Under **Settings → Speech output** choose **Example: chime**, set the pitch you like and save. AMPI's next
   announcement is a chime.

## What to look at

- `plugin.json` – the manifest: kind `tts`, `"runtime": ["process", "inprocess"]` and `"api": ">=1.1,<2"` (an
  AMPI older than 1.1 would ignore `runtime`).
- `ampi_example_chime/voice.py` – the class: AMPI creates it without arguments for every announcement and awaits
  `synthesize(cfg, text)`, which returns the WAV file and `"audio/wav"`. `cfg` holds only this block's settings.

A speech recognition (kind `stt`) looks the same with `hear(cfg, wav, language)`, which gets a WAV recording and
returns the text.

## More

`docs/plugins.md` in the AMPI repository describes the speech output contract and what a block in its own process
may do; `contrib/plugins/example-notify` explains how to change, switch off and remove a building block.
