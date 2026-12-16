# Example building block: an image check with your own question

An image check for AMPI that asks AMPI's AI your own question about the camera image of a running print, for
example "Is the first layer still sticking to the bed?". It shows what an image check in a process of its own looks
like and is meant to be copied as the starting point for your own.

## Install it

1. Copy this whole folder (`example-question`) into AMPI's plugin folder. That folder is `<data folder>/plugins`;
   the path is shown in **Settings → Building blocks**. If `plugins` does not exist yet, create it.
2. In AMPI, open **Settings → Building blocks** and press **Search again**. "Example: your own question" appears,
   switched off, with the permission `ai`.
3. Switch it on.
4. Under **Settings → Image recognition** choose **Example: your own question** as the engine, enter your question
   and save. It needs an AI provider with image input, like the built-in AI check.

## What to look at

- `plugin.json` – the manifest: kind `vision`, the permission `ai` (without it AMPI refuses `ask_image`),
  `"runtime": ["process", "inprocess"]` and `"api": ">=1.1,<2"`.
- `ampi_example_question/check.py` – the class: AMPI creates it with a narrow context for every check. `ctx.cfg`
  holds the general image check settings and this block's own section, `ctx.language` AMPI's language, and
  `ctx.ask_image(prompt, data, mime)` asks AMPI's AI. The answer is turned into the shape of the AI check: visible,
  failure, confidence and reason.

The block never sees AMPI's settings, the Obico token or the AI providers' keys: it asks AMPI, and AMPI asks the AI.

## More

`docs/plugins.md` in the AMPI repository describes the image check contract and what a block in its own process
may do; `contrib/plugins/example-notify` explains how to change, switch off and remove a building block.
