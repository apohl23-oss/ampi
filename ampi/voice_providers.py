"""The speech output and recognition providers that come with AMPI.

They are registered as built-in building blocks by ampi/voice.py, which never imports this module: the classes
here are loaded only when a provider is first used. Building blocks from outside use the same interfaces.
"""

from __future__ import annotations

import json

import aiohttp

from .i18n import tr
from .voice import VoiceError, _auth, _base, audio_type, run_ssh


class BrowserTTS:
    """The browser speaks itself: no audio from the server."""

    async def synthesize(self, cfg: dict, text: str) -> tuple[bytes, str] | None:
        return None


class OpenAITTS:
    """An OpenAI-compatible /v1/audio/speech endpoint."""

    async def synthesize(self, cfg: dict, text: str) -> tuple[bytes, str] | None:
        payload = {"model": cfg.get("model") or "tts-1", "input": text, "voice": cfg.get("voice") or "alloy",
                   "response_format": cfg.get("format") or "mp3", **(cfg.get("extra") or {})}
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=180)) as session:
            async with session.post(_base(cfg) + "/audio/speech", json=payload, headers=_auth(cfg)) as resp:
                body = await resp.read()
                if resp.status >= 400:
                    raise VoiceError(tr("TTS server returned {status}: {detail}", status=resp.status,
                                        detail=body[:300].decode("utf-8", "replace")))
        return body, audio_type(body)


class SshTTS:
    """A text-to-speech command on a remote machine, fed through ssh."""

    async def synthesize(self, cfg: dict, text: str) -> tuple[bytes, str] | None:
        if cfg.get("stdin") == "text":
            data = text.encode("utf-8")
        else:
            data = json.dumps({**(cfg.get("payload") or {}), "input": text}, ensure_ascii=False).encode("utf-8")
        audio = await run_ssh(cfg, cfg.get("remote_command") or "tts", data, float(cfg.get("timeout_s") or 180))
        if len(audio) < 100:
            raise VoiceError(tr("The TTS command returned no audio."))
        return audio, audio_type(audio)


class BrowserSTT:
    """Speech recognition runs in the browser; a server-side call is a user error."""

    async def hear(self, cfg: dict, wav: bytes, language: str) -> str:
        raise VoiceError(tr("Speech recognition runs in the browser."))


class OpenAISTT:
    """An OpenAI-compatible /v1/audio/transcriptions endpoint."""

    async def hear(self, cfg: dict, wav: bytes, language: str) -> str:
        form = aiohttp.FormData()
        form.add_field("file", wav, filename="recording.wav", content_type="audio/wav")
        form.add_field("model", cfg.get("model") or "whisper-1")
        form.add_field("language", language)
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=180)) as session:
            async with session.post(_base(cfg) + "/audio/transcriptions", data=form, headers=_auth(cfg)) as resp:
                text = await resp.text()
                if resp.status >= 400:
                    raise VoiceError(tr("STT server returned {status}: {detail}", status=resp.status,
                                        detail=text[:300]))
        try:
            return str(json.loads(text).get("text", "")).strip()
        except ValueError:
            return text.strip()


class SshSTT:
    """A speech recognition command on a remote machine, receiving the WAV through ssh."""

    async def hear(self, cfg: dict, wav: bytes, language: str) -> str:
        command = (cfg.get("remote_command") or "stt {lang}").replace("{lang}", language).strip()
        out = await run_ssh(cfg, command, wav, float(cfg.get("timeout_s") or 120))
        return out.decode("utf-8", "replace").strip()
