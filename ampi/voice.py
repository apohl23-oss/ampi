"""Speech output (TTS) and speech recognition (STT) through exchangeable providers."""

from __future__ import annotations

import asyncio
import logging
import os

from . import __version__, plugins
from .i18n import N_, get_language, tr, tr_marked
from .proc import no_window, reap
from .speech import sprechtext

log = logging.getLogger(__name__)

# The speech providers that come with AMPI: plugin id, kind, key (the provider in the settings), name and class in
# ampi/voice_providers.py. The class stays a name here, so registering imports no provider: that happens on first use.
BUILT_IN = (
    ("tts.browser", "tts", "browser", N_("Browser (device voice)"), "BrowserTTS"),
    ("tts.openai", "tts", "openai", N_("OpenAI-compatible server"), "OpenAITTS"),
    ("tts.ssh", "tts", "ssh", N_("SSH command (e.g. Mac mini)"), "SshTTS"),
    ("tts.elevenlabs", "tts", "elevenlabs", N_("ElevenLabs (cloud)"), "ElevenLabsTTS"),
    ("stt.browser", "stt", "browser", N_("Browser (Chrome/Edge/Safari)"), "BrowserSTT"),
    ("stt.openai", "stt", "openai", N_("OpenAI-compatible server"), "OpenAISTT"),
    ("stt.ssh", "stt", "ssh", N_("SSH command (e.g. Mac mini)"), "SshSTT"),
    ("stt.elevenlabs", "stt", "elevenlabs", N_("ElevenLabs (cloud)"), "ElevenLabsSTT"),
)
BUILT_IN_API = ">=1.0,<2"


def register_builtins() -> None:
    """Registers the AMPI speech providers as building blocks, without importing a provider module."""
    for plugin_id, kind, key, name, class_name in BUILT_IN:
        plugins.REGISTRY.register_builtin(plugins.Manifest(
            id=plugin_id, kind=kind, key=key, name=name, version=__version__, api=BUILT_IN_API,
            entry=f"ampi.voice_providers:{class_name}", builtin=True))


register_builtins()


class VoiceError(Exception):
    pass


def audio_type(data: bytes) -> str:
    if data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        return "audio/wav"
    if data[:4] == b"OggS":
        return "audio/ogg"
    if data[:4] == b"fLaC":
        return "audio/flac"
    if data[:3] == b"ID3" or data[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"):
        return "audio/mpeg"
    return "application/octet-stream"


def ssh_argv(cfg: dict) -> list[str]:
    host = (cfg.get("host") or "").strip()
    if not host or host.startswith("-") or any(c.isspace() for c in host):
        raise VoiceError(tr("SSH target is missing or invalid (format: user@host)."))
    argv = ["ssh", "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes", "-o", "StrictHostKeyChecking=accept-new",
            "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=30"]
    key = (cfg.get("key_file") or "").strip()
    if key:
        path = os.path.expanduser(key)
        if not os.path.isfile(path):     # e.g. a setting a backup brought along from another computer
            raise VoiceError(tr("The SSH key file {path} is not on this computer. Copy the key here, or choose "
                                "another one in the voice settings.", path=key))
        argv += ["-i", path]
    return argv + [host]


async def run_ssh(cfg: dict, remote_command: str, data: bytes, timeout: float) -> bytes:
    argv = ssh_argv(cfg) + [remote_command]
    try:
        proc = await asyncio.create_subprocess_exec(*argv, stdin=asyncio.subprocess.PIPE,
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                                                    **no_window())
    except FileNotFoundError as exc:
        raise VoiceError(tr("The ssh program was not found.")) from exc
    try:
        out, err = await asyncio.wait_for(proc.communicate(data), timeout=timeout)
    except asyncio.TimeoutError as exc:
        raise VoiceError(tr("Timed out after {seconds:.0f} s", seconds=timeout)) from exc
    finally:
        await reap(proc)        # ended already, or killed after a timeout or when the caller gave up
    if proc.returncode != 0:
        detail = err.decode("utf-8", "replace").strip()[-300:]
        raise VoiceError(tr("SSH command failed ({code}): {detail}", code=proc.returncode, detail=detail))
    return out


def _auth(cfg: dict) -> dict:
    key = cfg.get("api_key")
    return {"Authorization": f"Bearer {key}"} if key else {}


def _base(cfg: dict) -> str:
    base = (cfg.get("base_url") or "").strip().rstrip("/")
    if not base:
        raise VoiceError(tr("Base URL is missing."))
    return base


def _display_name(plugin: plugins.Plugin) -> str:
    """The name a person reads. A name from a built-in is a marked source string, so it is translated here."""
    return tr_marked(plugin.manifest.name) if plugin.source == "builtin" else plugin.manifest.name


def _provider(kind: str, key: str, missing: str) -> tuple[plugins.Plugin, object]:
    """The owner of a speech provider key and its loaded entry object. A missing or unusable building block
    raises VoiceError with the reason the ADR asks for."""
    plugin = plugins.REGISTRY.find(kind, key)
    if plugin is None:
        raise VoiceError(missing)
    try:
        return plugin, plugins.REGISTRY.resolve(kind, key, missing)
    except plugins.PluginError as exc:
        raise VoiceError(str(exc)) from exc


async def synthesize(tts: dict, text: str) -> tuple[bytes, str] | None:
    """Creates audio for the text. None = the browser speaks itself."""
    provider = tts.get("provider", "browser")
    plugin, entry = _provider("tts", provider, tr("No building block for the speech output “{provider}”.",
                                                  provider=provider))
    if not (isinstance(entry, type) and callable(getattr(entry, "synthesize", None))):
        raise VoiceError(tr("The building block “{name}” does not provide speech output.",
                            name=_display_name(plugin)))
    spoken = sprechtext(text, spell_numbers=bool(tts.get("spell_numbers")))
    if not spoken:
        return None
    try:
        return await entry().synthesize(tts.get(provider) or {}, spoken)
    except VoiceError:
        raise
    except Exception as exc:        # a building block that chokes may not stop AMPI; the user reads why
        raise VoiceError(str(exc) or type(exc).__name__) from exc


async def list_voices(tts: dict) -> list[dict]:
    """The voices the configured speech output offers, as [{"id", "name"}]: for providers whose voices have ids
    nobody can guess (ElevenLabs). A provider without a list raises VoiceError."""
    provider = tts.get("provider", "browser")
    plugin, entry = _provider("tts", provider, tr("No building block for the speech output “{provider}”.",
                                                  provider=provider))
    if not (isinstance(entry, type) and callable(getattr(entry, "voices", None))):
        raise VoiceError(tr("The speech output “{name}” offers no list of voices.", name=_display_name(plugin)))
    try:
        return await entry().voices(tts.get(provider) or {})
    except VoiceError:
        raise
    except Exception as exc:        # same as synthesize: the user reads why
        raise VoiceError(str(exc) or type(exc).__name__) from exc


async def transcribe(stt: dict, wav: bytes) -> str:
    """Recognizes speech in a WAV file (16 kHz, mono, 16 bit from the browser)."""
    provider = stt.get("provider", "browser")
    language = (stt.get("language") or get_language()).strip()   # empty = follow the AMPI language
    if not (wav[:4] == b"RIFF" and wav[8:12] == b"WAVE"):
        raise VoiceError(tr("A WAV recording is expected."))
    plugin, entry = _provider("stt", provider, tr("No building block for the speech recognition “{provider}”.",
                                                  provider=provider))
    if not (isinstance(entry, type) and callable(getattr(entry, "hear", None))):
        raise VoiceError(tr("The building block “{name}” does not provide speech recognition.",
                            name=_display_name(plugin)))
    try:
        return await entry().hear(stt.get(provider) or {}, wav, language)
    except VoiceError:
        raise
    except Exception as exc:        # a building block that chokes may not stop AMPI; the user reads why
        raise VoiceError(str(exc) or type(exc).__name__) from exc
