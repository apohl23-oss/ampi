"""The kinds of building block that can run in their own process (docs/adr/0003, decision 9).

One module per kind holds both sides: ``make_proxy(plugin)`` for AMPI (an object with the kind's contract that
forwards every call) and ``Adapter`` for the host (how those calls reach the block's entry object), plus
``not_provided(name)``, the text when the entry is not what the kind needs. The imports below are spelled out, so
the frozen builds pick every kind up.
"""

from __future__ import annotations

SUPPORTED = ("notify", "tts", "stt", "vision", "ai", "printer")


def module(kind: str):
    """The module of a kind that can run in its own process. ValueError for one that cannot (yet)."""
    if kind == "notify":
        from . import notify
        return notify
    if kind == "tts":
        from . import tts
        return tts
    if kind == "stt":
        from . import stt
        return stt
    if kind == "vision":
        from . import vision
        return vision
    if kind == "ai":
        from . import ai
        return ai
    if kind == "printer":
        from . import printer
        return printer
    raise ValueError(f"the kind {kind!r} cannot run in its own process")


def adapter_for(kind: str) -> type:
    return module(kind).Adapter
