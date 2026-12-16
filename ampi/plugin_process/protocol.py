"""The wire format between AMPI and a building block in its own process (docs/adr/0003, decision 4).

JSON-RPC 2.0, one JSON object per line, on the host's stdin and stdout. Bytes travel as {"$b64": "<base64>"}; a
message is at most MAX_MESSAGE bytes, so files move in CHUNK pieces. Both sides send requests: AMPI's ids are
integers, the block's are strings starting with "b", so a reply can never be taken for the other side's.
"""

from __future__ import annotations

import base64
import json
from typing import Any

MAX_MESSAGE = 8 * 1024 * 1024           # one line, newline included
CHUNK = 1024 * 1024                     # upload/download move files in pieces of this size
LINE_LIMIT = MAX_MESSAGE + 1            # what a reader accepts before it gives up on a line

# JSON-RPC 2.0 errors, and AMPI's own from -32000 down
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603
BLOCK_ERROR = -32000        # the building block raised; data.type names the exception class
LOAD_ERROR = -32001         # init: the building block could not be imported
WRONG_KIND = -32002         # init: the entry does not provide what its kind needs
DENIED = -32003             # the block asked for something it may not have

BYTES_KEY = "$b64"


class ProtocolError(Exception):
    """A message that breaks the wire format: not JSON, too large, or not JSON-RPC."""


class RpcError(Exception):
    """An error answer with its JSON-RPC code, raised on the host's side and sent as it is."""

    def __init__(self, code: int, message: str, data: Any = None):
        super().__init__(message)
        self.code, self.message, self.data = code, message, data


def encode(value: Any) -> Any:
    """Plain JSON for the wire: bytes become {"$b64": …}, tuples become lists. Anything JSON cannot hold raises
    TypeError, so a building block that answers with an object fails loudly instead of being half sent."""
    if isinstance(value, (bytes, bytearray, memoryview)):
        return {BYTES_KEY: base64.b64encode(bytes(value)).decode("ascii")}
    if isinstance(value, dict):
        encoded = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise TypeError(f"dictionary keys must be strings, not {type(key).__name__}")
            encoded[key] = encode(item)
        return encoded
    if isinstance(value, (list, tuple)):
        return [encode(item) for item in value]
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    raise TypeError(f"{type(value).__name__} cannot be sent to or from a building block")


def decode(value: Any) -> Any:
    """The reverse of encode: {"$b64": …} (and nothing else in that object) becomes bytes again."""
    if isinstance(value, dict):
        if len(value) == 1 and isinstance(value.get(BYTES_KEY), str):
            try:
                return base64.b64decode(value[BYTES_KEY], validate=True)
            except ValueError as exc:
                raise ProtocolError(f"invalid base64: {exc}") from exc
        return {key: decode(item) for key, item in value.items()}
    if isinstance(value, list):
        return [decode(item) for item in value]
    return value


def dumps(message: dict) -> bytes:
    """One line of the wire format. ProtocolError when the message is larger than MAX_MESSAGE."""
    data = json.dumps(message, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8") + b"\n"
    if len(data) > MAX_MESSAGE:
        raise ProtocolError(f"message of {len(data)} bytes is larger than {MAX_MESSAGE}")
    return data


def loads(line: bytes) -> dict:
    """A message from one line. ProtocolError when it is not a JSON-RPC 2.0 object."""
    try:
        message = json.loads(line)
    except (ValueError, UnicodeDecodeError) as exc:
        raise ProtocolError(f"not JSON: {exc}") from exc
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        raise ProtocolError("not a JSON-RPC 2.0 object")
    return message


def request(message_id: int | str, method: str, params: Any = None) -> dict:
    message = {"jsonrpc": "2.0", "id": message_id, "method": method}
    if params is not None:
        message["params"] = params
    return message


def notification(method: str, params: Any = None) -> dict:
    message: dict = {"jsonrpc": "2.0", "method": method}
    if params is not None:
        message["params"] = params
    return message


def result(message_id: int | str | None, value: Any) -> dict:
    return {"jsonrpc": "2.0", "id": message_id, "result": value}


def error(message_id: int | str | None, code: int, text: str, data: Any = None) -> dict:
    body: dict = {"code": code, "message": text}
    if data is not None:
        body["data"] = data
    return {"jsonrpc": "2.0", "id": message_id, "error": body}


def is_response(message: dict) -> bool:
    return "method" not in message and "id" in message and ("result" in message or "error" in message)
