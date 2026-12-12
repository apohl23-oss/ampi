"""Speech output (TTS) and speech recognition (STT) through exchangeable providers."""

from __future__ import annotations

import asyncio
import json
import logging
import os

import aiohttp

from .i18n import get_language, tr
from .speech import sprechtext

log = logging.getLogger(__name__)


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
        argv += ["-i", os.path.expanduser(key)]
    return argv + [host]


async def run_ssh(cfg: dict, remote_command: str, data: bytes, timeout: float) -> bytes:
    argv = ssh_argv(cfg) + [remote_command]
    try:
        proc = await asyncio.create_subprocess_exec(*argv, stdin=asyncio.subprocess.PIPE,
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    except FileNotFoundError as exc:
        raise VoiceError(tr("The ssh program was not found.")) from exc
    try:
        out, err = await asyncio.wait_for(proc.communicate(data), timeout=timeout)
    except asyncio.TimeoutError as exc:
        proc.kill()
        raise VoiceError(tr("Timed out after {seconds:.0f} s", seconds=timeout)) from exc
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


async def synthesize(tts: dict, text: str) -> tuple[bytes, str] | None:
    """Creates audio for the text. None = the browser speaks itself."""
    provider = tts.get("provider", "browser")
    if provider == "browser":
        return None
    spoken = sprechtext(text, spell_numbers=bool(tts.get("spell_numbers")))
    if not spoken:
        return None
    if provider == "openai":
        cfg = tts.get("openai") or {}
        payload = {"model": cfg.get("model") or "tts-1", "input": spoken, "voice": cfg.get("voice") or "alloy",
                   "response_format": cfg.get("format") or "mp3", **(cfg.get("extra") or {})}
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=180)) as session:
            async with session.post(_base(cfg) + "/audio/speech", json=payload, headers=_auth(cfg)) as resp:
                body = await resp.read()
                if resp.status >= 400:
                    raise VoiceError(tr("TTS server returned {status}: {detail}", status=resp.status,
                                        detail=body[:300].decode("utf-8", "replace")))
        return body, audio_type(body)
    if provider == "ssh":
        cfg = tts.get("ssh") or {}
        if cfg.get("stdin") == "text":
            data = spoken.encode("utf-8")
        else:
            data = json.dumps({**(cfg.get("payload") or {}), "input": spoken}, ensure_ascii=False).encode("utf-8")
        audio = await run_ssh(cfg, cfg.get("remote_command") or "tts", data, float(cfg.get("timeout_s") or 180))
        if len(audio) < 100:
            raise VoiceError(tr("The TTS command returned no audio."))
        return audio, audio_type(audio)
    raise VoiceError(tr("Unknown TTS provider: {provider}", provider=provider))


async def transcribe(stt: dict, wav: bytes) -> str:
    """Recognizes speech in a WAV file (16 kHz, mono, 16 bit from the browser)."""
    provider = stt.get("provider", "browser")
    language = (stt.get("language") or get_language()).strip()   # empty = follow the AMPI language
    if not (wav[:4] == b"RIFF" and wav[8:12] == b"WAVE"):
        raise VoiceError(tr("A WAV recording is expected."))
    if provider == "openai":
        cfg = stt.get("openai") or {}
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
    if provider == "ssh":
        cfg = stt.get("ssh") or {}
        command = (cfg.get("remote_command") or "stt {lang}").replace("{lang}", language).strip()
        out = await run_ssh(cfg, command, wav, float(cfg.get("timeout_s") or 120))
        return out.decode("utf-8", "replace").strip()
    raise VoiceError(tr("Speech recognition runs in the browser."))
