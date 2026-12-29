"""Sign-in with ChatGPT methods of the hub -- mixin only, no behaviour here. Logs through ampi.hub (see .common)."""

from __future__ import annotations

import asyncio

from .. import openai_oauth
from ..i18n import tr

from .common import log


class _ChatGPTMixin:
    # --- ChatGPT sign-in (openai_oauth.py) ----------------------------------
    async def start_chatgpt_login(self, profile_id: str | None = None) -> str:
        """Starts a sign-in on this host's loopback address (the settings page opens the returned address) and
        waits for the callback in the background. A second call cancels the attempt that is still running.
        Returns the address for the browser only: it carries the state and PKCE challenge, so it is never logged."""
        from .. import openai_oauth

        lock = self.__dict__.setdefault("_chatgpt_start_lock", asyncio.Lock())
        async with lock:        # two quick clicks: the second waits, then cancels the first instead of "port in use"
            self.cancel_chatgpt_login()
            auth = openai_oauth.manager()
            attempt = await auth.start_login(profile_id, port=openai_oauth.DEFAULT_PORT)
            task = asyncio.create_task(self._finish_chatgpt_login(attempt), name="ampi-chatgpt-login")
            self.chatgpt_login = {"attempt": attempt, "task": task, "done": False, "profile": profile_id,
                                  "result": None, "error": None}
        log.info("ChatGPT sign-in started (%s)", "new account" if profile_id is None else profile_id)
        return attempt.url

    async def _finish_chatgpt_login(self, attempt) -> None:
        """Waits for the callback and records the outcome in the hub: the new profile id, or an error text."""
        error: str | None = None
        result: str | None = None
        try:
            result = await attempt.wait()
        except asyncio.CancelledError:
            # the sign-in was cancelled from the settings page (or AMPI stops): the attempt is over; record it
            attempt.cancel()
            if attempt.done:
                error = tr("ChatGPT sign-in was cancelled.")
            raise
        except openai_oauth.AuthError as exc:
            error = exc.message
        except Exception:           # noqa: BLE001 - a broken callback ends the attempt, it must not stay "running"
            error = tr("ChatGPT sign-in failed.")
            log.debug("ChatGPT sign-in failed", exc_info=True)
        finally:
            current = self.chatgpt_login
            # a cancelled old attempt must not overwrite the outcome of the attempt that replaced it
            if current is not None and current.get("attempt") is attempt:
                current.update(done=True, result=result, error=error)
                if result is not None:
                    log.info("ChatGPT sign-in finished: profile %s", result)
                elif error:
                    log.info("ChatGPT sign-in did not finish: %s", error)

    def cancel_chatgpt_login(self) -> bool:
        """Ends the running sign-in attempt (its listener closes at once); True when there was one."""
        current = self.chatgpt_login
        if current is None or current.get("done"):
            return False
        attempt = current["attempt"]
        # the attempt closes its loopback listener at once, and whoever waits on it gets "cancelled"
        attempt.cancel()
        task = current.get("task")
        if task is not None and not task.done() and task is not asyncio.current_task():
            # a task already waiting ends at once and records the outcome; one that was still starting its wait
            # runs on into the cancelled attempt and catches the cancellation there
            asyncio.get_running_loop().call_soon(task.cancel)
        return True

    def chatgpt_login_status(self) -> dict:
        """The part of the sign-in the settings page polls: running, and how the last attempt ended."""
        current = self.chatgpt_login
        if current is None:
            return {"active": False, "profile": None, "result": None, "error": None}
        active = not current["done"] and not current["attempt"].done
        # once the attempt is over the waiting task records result or error on its next step
        return {"active": active, "profile": current["profile"] if active else None,
                "result": current["result"], "error": current["error"]}

    async def chatgpt_logout(self, profile_id: str) -> dict:
        """Signs the account out: revokes the refresh token at the issuer and clears the saved tokens."""
        from .. import openai_oauth

        if not isinstance(profile_id, str) or not profile_id.strip():
            raise openai_oauth.AuthError(tr("Unknown ChatGPT profile."), "unknown_profile")
        revoked = await openai_oauth.manager().logout(profile_id.strip())
        return {"revoked": bool(revoked)}
