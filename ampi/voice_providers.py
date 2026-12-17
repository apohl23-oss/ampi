"""The speech output and recognition providers that come with AMPI.

They are registered as built-in building blocks by ampi/voice.py, which never imports this module: the classes
here are loaded only when a provider is first used. Building blocks from outside use the same interfaces.
"""

from __future__ import annotations

import json
from urllib.parse import quote

import aiohttp

from .i18n import tr
from .voice import VoiceError, _auth, _base, audio_type, run_ssh

ELEVENLABS = "https://api.elevenlabs.io/v1"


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


def _eleven_key(cfg: dict) -> dict:
    key = (cfg.get("api_key") or "").strip()
    if not key:
        raise VoiceError(tr("API key is missing."))
    return {"xi-api-key": key}


def _eleven_error(status: int, body: bytes) -> VoiceError:
    """ElevenLabs answers an error with {"detail": {"status", "message"}} (or a plain detail): the message is what a
    user can act on, e.g. a used-up quota or a voice the plan does not include."""
    text = body.decode("utf-8", "replace")
    try:
        detail = json.loads(text).get("detail")
        if isinstance(detail, dict):
            text = str(detail.get("message") or detail.get("status") or text)
        elif isinstance(detail, str):
            text = detail
    except (ValueError, AttributeError):
        pass
    return VoiceError(tr("ElevenLabs returned {status}: {detail}", status=status, detail=text[:300]))


class ElevenLabsTTS:
    """ElevenLabs text to speech: POST /v1/text-to-speech/{voice_id}, MP3 back."""

    async def synthesize(self, cfg: dict, text: str) -> tuple[bytes, str] | None:
        headers = _eleven_key(cfg)
        voice = (cfg.get("voice_id") or "").strip()
        if not voice:
            raise VoiceError(tr("No voice is chosen yet: “Load voices” lists the voices of your account."))
        fmt = cfg.get("format") or "mp3_44100_128"
        payload = {**(cfg.get("extra") or {}), "text": text, "model_id": cfg.get("model") or "eleven_multilingual_v2"}
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=120)) as session:
            async with session.post(f"{ELEVENLABS}/text-to-speech/{quote(voice, safe='')}", json=payload,
                                    params={"output_format": fmt}, headers=headers) as resp:
                body = await resp.read()
                if resp.status >= 400:
                    raise _eleven_error(resp.status, body)
        kind = audio_type(body)
        if kind == "application/octet-stream" and fmt.startswith("mp3"):
            kind = "audio/mpeg"          # an MP3 without ID3 tag whose first frame the sniffer does not know
        return body, kind

    async def voices(self, cfg: dict) -> list[dict]:
        headers = _eleven_key(cfg)
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as session:
            async with session.get(f"{ELEVENLABS}/voices", headers=headers) as resp:
                body = await resp.read()
                if resp.status >= 400:
                    raise _eleven_error(resp.status, body)
        out = []
        for voice in json.loads(body).get("voices") or []:
            labels = voice.get("labels") or {}
            extra = ", ".join(str(v) for v in (labels.get("gender"), labels.get("accent"), voice.get("category")) if v)
            out.append({"id": str(voice.get("voice_id") or ""),
                        "name": f"{voice.get('name') or '?'} ({extra})" if extra else str(voice.get("name") or "?")})
        return sorted((v for v in out if v["id"]), key=lambda v: v["name"].lower())


class ElevenLabsSTT:
    """ElevenLabs speech to text (Scribe): POST /v1/speech-to-text with the WAV as a form field."""

    async def hear(self, cfg: dict, wav: bytes, language: str) -> str:
        headers = _eleven_key(cfg)
        form = aiohttp.FormData()
        form.add_field("file", wav, filename="recording.wav", content_type="audio/wav")
        form.add_field("model_id", cfg.get("model") or "scribe_v2")
        if language:
            form.add_field("language_code", language)
        form.add_field("tag_audio_events", "false")       # no "(laughter)" in a spoken command
        form.add_field("timestamps_granularity", "none")
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=120)) as session:
            async with session.post(f"{ELEVENLABS}/speech-to-text", data=form, headers=headers) as resp:
                body = await resp.read()
                if resp.status >= 400:
                    raise _eleven_error(resp.status, body)
        try:
            return str(json.loads(body).get("text", "")).strip()
        except (ValueError, AttributeError):
            return body.decode("utf-8", "replace").strip()
