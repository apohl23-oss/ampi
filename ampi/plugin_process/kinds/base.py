"""What every kind's host side shares: the block's entry object and the handles of the objects made from it."""

from __future__ import annotations

from typing import Any

from ...plugins import settle
from .. import protocol as p

__all__ = ["Adapter", "settle"]


class Adapter:
    """The host side of one kind. check() raises when the entry is not what the kind needs (WRONG_KIND); create,
    call and close answer AMPI's requests of that name. A kind that keeps objects (two printers of one type) keeps
    them as handles, numbered from 1."""

    def __init__(self, host, entry: Any, params: dict):
        self.host = host
        self.entry = entry
        self.params = params
        self.handles: dict[int, Any] = {}
        self._next = 0
        self.check()

    def check(self) -> None:
        """Raise an exception with a short reason when the entry is not what this kind needs."""

    def add_handle(self, obj: Any) -> int:
        self._next += 1
        self.handles[self._next] = obj
        return self._next

    def handle(self, params: dict) -> Any:
        handle = params.get("handle")
        if not isinstance(handle, int) or handle not in self.handles:
            raise p.RpcError(p.INVALID_PARAMS, f"unknown handle {handle!r}")
        return self.handles[handle]

    async def create(self, params: dict) -> Any:
        raise p.RpcError(p.METHOD_NOT_FOUND, "this kind makes no objects")

    async def call(self, params: dict) -> Any:
        raise p.RpcError(p.METHOD_NOT_FOUND, "this kind takes no calls")

    async def close(self, params: dict) -> Any:
        obj = self.handle(params)
        self.handles.pop(params["handle"], None)
        closer = getattr(obj, "close", None)
        if callable(closer):
            await settle(closer())
        return {}

    async def close_all(self) -> None:
        for handle in list(self.handles):
            try:
                await self.close({"handle": handle})
            except Exception:
                pass
