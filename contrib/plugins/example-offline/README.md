# Example building block: offline status

An AI provider for AMPI that needs no language model. Ask "How is the U1 doing?" and it answers with the status of
the printer the question names – status, file and progress – found through AMPI's own tools. Put it last in the
list of AI providers: when every model is unreachable, AMPI still answers status questions. It shows what an AI
provider in a process of its own looks like and is meant to be copied as the starting point for your own, for
example one for a model service AMPI does not know.

## Install it

1. Copy this whole folder (`example-offline`) into AMPI's plugin folder. That folder is `<data folder>/plugins`;
   the path is shown in **Settings → Building blocks**. If `plugins` does not exist yet, create it.
2. In AMPI, open **Settings → Building blocks** and press **Search again**. "Example: offline status" appears,
   switched off, with the permission `tools`.
3. Switch it on.
4. Under **Settings → AI** press **Add Example: offline status**, save, and move it to the end of the list.

## What to look at

- `plugin.json` – the manifest: kind `ai`, the permission `tools` (without it the provider gets no tools and AMPI
  refuses `run_tool`), `"runtime": ["process", "inprocess"]` and `"api": ">=1.1,<2"`.
- `ampi_example_offline/provider.py` – the class: AMPI creates it as `OfflineStatus(cfg, settings)` and awaits
  `chat(system, history, user_text, tools, run_tool, images)`, `list_models()` and `resolve_model()`.
  `await run_tool(name, args)` runs one of AMPI's tools and returns a dict; `"error"` marks a failed call.

AMPI's tools act only through AMPI: a tool that would change something, such as pausing a print, only prepares the
action, and the user confirms it on the page. In its own process the block never sees the other providers' keys.

## More

`docs/plugins.md` in the AMPI repository describes the AI provider contract and what a block in its own process
may do; `contrib/plugins/example-notify` explains how to change, switch off and remove a building block.
