"""``ampi config get/set`` (phase 9 part E) and the kiosk section of the Pi guide (part G).

The CLI talks to a running AMPI when one answers and falls back to the config file when none does;
secrets are masked unless explicitly asked for, and a masked secret saved back through the server
comes through ``restore_secrets`` unchanged.
"""

import asyncio
import copy
import json
import urllib.error
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ampi import config_cli
from ampi.__main__ import build_parser
from ampi.config import MASK, Config
from ampi.hub import Hub
from ampi.web import create_app

REPO = Path(__file__).resolve().parent.parent


def down_opener(req, timeout=2):
    raise urllib.error.URLError("no server")


def args_for(tmp_path, command, key, value=None, show_secrets=False, url="http://127.0.0.1:9"):
    ns = SimpleNamespace(config_command=command, key=key, data=str(tmp_path), url=url,
                         show_secrets=show_secrets)
    if value is not None:
        ns.value = value
    return ns


def make_config(tmp_path, **server):
    cfg = Config(tmp_path / "config.json")
    if server:
        cfg.update({"server": {**cfg.data["server"], **server}})
    return cfg


# --- pure helpers ---------------------------------------------------------------

def test_parse_value_json_first_then_string():
    assert config_cli.parse_value("true") is True
    assert config_cli.parse_value("false") is False
    assert config_cli.parse_value("3") == 3
    assert config_cli.parse_value("1.5") == 1.5
    assert config_cli.parse_value("null") is None
    assert config_cli.parse_value('"x"') == "x"
    assert config_cli.parse_value("lime") == "lime"
    assert config_cli.parse_value("") == ""
    assert config_cli.parse_value('["a"]') == ["a"]
    assert config_cli.parse_value('{"a": 1}') == {"a": 1}


def test_dotted_get_and_set_including_list_index():
    data = {"printers": [{"name": "Voron", "host": "192.0.2.10"}], "general": {"language": "en"}}
    assert config_cli.get_value(data, config_cli.split_key("printers.0.name")) == "Voron"
    config_cli.set_value(data, config_cli.split_key("printers.0.name"), "Trident")
    assert data["printers"][0]["name"] == "Trident"
    with pytest.raises(KeyError):
        config_cli.get_value(data, ["printers", "1", "name"])
    with pytest.raises(KeyError):
        config_cli.get_value(data, ["general", "nope"])


def test_set_creates_intermediate_dicts_and_refuses_scalar_replacement():
    data = {"general": {"language": "en"}}
    config_cli.set_value(data, ["general", "announce", "enabled"], True)
    assert data["general"]["announce"] == {"enabled": True}
    data2 = {"setup": {}}
    config_cli.set_value(data2, ["setup", "window", "open"], True)
    assert data2 == {"setup": {"window": {"open": True}}}
    with pytest.raises(ValueError):
        config_cli.set_value(data, ["general", "language", "x"], "de")      # scalar -> section
    with pytest.raises(ValueError):
        config_cli.set_value({"setup": {"done": True}}, ["setup"], "x")    # section -> scalar
    with pytest.raises(ValueError):
        config_cli.set_value({"printers": []}, ["printers", "0"], {})   # no such list entry


@pytest.mark.parametrize("key", ["", ".setup", "setup.", "setup..done", "setup.done!", "bogus.x"])
def test_invalid_keys_are_rejected(key):
    with pytest.raises(ValueError):
        config_cli.split_key(key)


def test_invalid_key_exits_2_without_traceback(tmp_path, capsys):
    make_config(tmp_path)
    assert config_cli.main(args_for(tmp_path, "get", "bogus.x"), opener=down_opener) == 2
    out = capsys.readouterr()
    assert "bogus" in out.err and "Traceback" not in out.out + out.err


def test_parser_namespace():
    args = build_parser().parse_args(["config", "set", "setup.done", "true"])
    assert args.command == "config" and args.config_command == "set"
    assert args.key == "setup.done" and args.value == "true"
    assert args.show_secrets is False and args.url.startswith("http://127.0.0.1:")
    args = build_parser().parse_args(["config", "get", "general.language", "--show-secrets"])
    assert args.config_command == "get" and args.show_secrets is True


# --- file mode --------------------------------------------------------------------

def test_set_setup_done_true_in_file_mode(tmp_path, capsys):
    make_config(tmp_path)
    assert config_cli.main(args_for(tmp_path, "set", "setup.done", "true"), opener=down_opener) == 0
    out = capsys.readouterr()
    assert "setup.done = true" in out.out
    assert "No AMPI at" in out.err and "changing" in out.err
    reloaded = Config(tmp_path / "config.json")
    assert reloaded.data["setup"]["done"] is True
    json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))   # still valid JSON
    assert config_cli.main(args_for(tmp_path, "set", "general.language", "de"), opener=down_opener) == 0
    capsys.readouterr()
    reloaded = Config(tmp_path / "config.json")
    assert reloaded.data["setup"]["done"] is True and reloaded.data["general"]["language"] == "de"


def test_get_in_file_mode_prints_json(tmp_path, capsys):
    make_config(tmp_path)
    assert config_cli.main(args_for(tmp_path, "get", "general.language"), opener=down_opener) == 0
    assert capsys.readouterr().out.strip() == json.dumps(Config(tmp_path / "config.json").data["general"]["language"])


def test_get_secret_masked_unless_flag(tmp_path, capsys):
    make_config(tmp_path, access_token="full-token-123")
    assert config_cli.main(args_for(tmp_path, "get", "server.access_token"), opener=down_opener) == 0
    out = capsys.readouterr().out
    assert MASK in out and "full-token-123" not in out
    assert config_cli.main(args_for(tmp_path, "get", "server.access_token", show_secrets=True),
                           opener=down_opener) == 0
    assert "full-token-123" in capsys.readouterr().out


def test_get_missing_key_exits_1_without_traceback(tmp_path, capsys):
    make_config(tmp_path)
    assert config_cli.main(args_for(tmp_path, "get", "setup.nope"), opener=down_opener) == 1
    out = capsys.readouterr()
    assert "no such key" in out.err and "Traceback" not in out.out + out.err


def test_missing_config_file_exits_1(tmp_path, capsys):
    assert config_cli.main(args_for(tmp_path, "get", "general.language"), opener=down_opener) == 1
    out = capsys.readouterr()
    assert "No AMPI configuration in" in out.err and "Use --data" in out.err
    assert "Traceback" not in out.out + out.err


# --- through the running server ---------------------------------------------------

def _live(tmp_path, scenario):
    make_config(tmp_path, access_token="full-token", read_token="read-token")
    async def main():
        hub = Hub(tmp_path)
        try:
            async with TestClient(TestServer(create_app(hub))) as client:
                url = f"http://{client.server.host}:{client.server.port}"
                return await scenario(hub, client, url)
        finally:
            await hub.stop()
    return asyncio.run(main())


async def _cli(tmp_path, command, key, value=None, show_secrets=False, url="http://127.0.0.1:9"):
    # the CLI does blocking HTTP; the test server needs the event loop, so run it in a thread
    return await asyncio.to_thread(config_cli.main, args_for(tmp_path, command, key, value, show_secrets, url))


def test_set_via_server_preserves_masked_secrets(tmp_path, capsys):
    async def scenario(hub, client, url):
        assert await _cli(tmp_path, "set", "general.language", "en", url=url) == 0
        out = capsys.readouterr()
        assert "general.language = \"en\"" in out.out and "full-token" not in out.out
        assert hub.config.get("general", "language") == "en"
        assert hub.config.data["server"]["access_token"] == "full-token"   # not clobbered by the mask
        assert hub.config.data["server"]["read_token"] == "read-token"
        assert await _cli(tmp_path, "get", "general.language", url=url) == 0
        assert json.loads(capsys.readouterr().out) == "en"
        # --show-secrets against the server reads the local file, never unmasks over the wire
        assert await _cli(tmp_path, "get", "server.access_token", show_secrets=True, url=url) == 0
        assert "full-token" in capsys.readouterr().out
        assert await _cli(tmp_path, "get", "server.access_token", url=url) == 0
        out = capsys.readouterr().out
        assert MASK in out and "full-token" not in out
    _live(tmp_path, scenario)


def test_set_own_route_section_via_cli_header(tmp_path, capsys):
    async def scenario(hub, client, url):
        assert hub.config.get("setup", "done") is False
        assert await _cli(tmp_path, "set", "setup.done", "true", url=url) == 0
        capsys.readouterr()
        assert hub.config.get("setup", "done") is True
        # the browser protection stays: a headerless PUT still cannot change setup
        doc = await (await client.get("/api/config", headers={"Authorization": "Bearer full-token"})).json()
        doc["setup"]["done"] = False
        resp = await client.put("/api/config", json=doc, headers={"Authorization": "Bearer full-token"})
        assert resp.status == 200
        assert hub.config.get("setup", "done") is True
    _live(tmp_path, scenario)


def test_foreign_server_token_refusal_exits_1(tmp_path, capsys):
    async def scenario(hub, client, url):
        other = tmp_path / "other"
        other.mkdir()
        make_config(other, access_token="some-other-token")
        assert await _cli(other, "get", "general.language", url=url) == 1
        out = capsys.readouterr()
        assert "does not accept the token" in out.err and "Traceback" not in out.out + out.err
    _live(tmp_path, scenario)


# --- probe states, minimal PUT, corrupt file (fix round) ---------------------------


class _FakeResp:
    def __init__(self, body):
        self._body = body if isinstance(body, bytes) else json.dumps(body).encode()

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _http_error(code, body=b'{"error": "boom"}'):
    return urllib.error.HTTPError("http://x", code, "error", hdrs=None, fp=BytesIO(body))


class FakeServer:
    """A scriptable ``/api/auth`` + ``/api/config`` stand-in recording every request."""
    def __init__(self, data=None):
        self.data = copy.deepcopy(data) if data is not None else {
            "general": {"language": "auto"}, "setup": {"done": False, "skipped": False},
            "server": {"access_token": "********"}, "_revision": "r1", "_revision_full": "f1"}
        self.requests = []          # (method, url, headers, body bytes or None)
        self.auth = {"version": "test", "required": True}
        self.auth_error = None      # exception to raise for /api/auth
        self.config_status = 200
        self.put_error = None       # exception to raise for PUT
        self.put_hook = None        # called with this server just before a PUT is applied

    def opener(self, req, timeout=2):
        url, method = req.full_url, req.get_method()
        body = req.data
        self.requests.append((method, url, dict(req.headers), body))
        if url.endswith("/api/auth"):
            if self.auth_error is not None:
                raise self.auth_error
            return _FakeResp(self.auth)
        if method == "PUT":
            if self.put_error is not None:
                raise self.put_error
            if self.put_hook is not None:
                self.put_hook(self)
            doc = json.loads(body.decode())
            for section, value in doc.items():
                if section.startswith("_"):
                    continue
                self.data[section] = value
            if isinstance(self.data.get("setup"), dict):    # setup keeps only done/skipped, like Config
                self.data["setup"] = {k: self.data["setup"].get(k, False) for k in ("done", "skipped")}
            return _FakeResp(self.data)
        if self.config_status != 200:
            raise _http_error(self.config_status)
        return _FakeResp(self.data)

    def put_docs(self):
        return [json.loads(body.decode()) for method, _u, _h, body in self.requests if method == "PUT"]


def test_get_config_500_is_an_error_not_file_mode(tmp_path, capsys):
    make_config(tmp_path, access_token="full-token")
    before = (tmp_path / "config.json").read_bytes()
    server = FakeServer()
    server.config_status = 500
    assert config_cli.main(args_for(tmp_path, "get", "general.language", url="http://fake"),
                           opener=server.opener) == 1
    out = capsys.readouterr()
    assert "answered but returned an error" in out.err and "Traceback" not in out.err
    assert (tmp_path / "config.json").read_bytes() == before
    assert config_cli.main(args_for(tmp_path, "set", "general.language", "de", url="http://fake"),
                           opener=server.opener) == 1
    out = capsys.readouterr()
    assert "not saved" in out.err and "changing" not in out.err and "No AMPI at http://fake; changing" not in out.err
    assert (tmp_path / "config.json").read_bytes() == before     # never the file underneath a running AMPI


def test_put_failure_after_successful_probe_is_not_saved_not_file_mode(tmp_path, capsys):
    make_config(tmp_path, access_token="full-token")
    before = (tmp_path / "config.json").read_bytes()
    for failure in (_http_error(500), urllib.error.URLError("timed out")):
        server = FakeServer()
        server.put_error = failure
        assert config_cli.main(args_for(tmp_path, "set", "general.language", "de", url="http://fake"),
                               opener=server.opener) == 1
        out = capsys.readouterr()
        assert "not saved" in out.err and out.out == ""
        assert server.data["general"]["language"] == "auto"
        assert (tmp_path / "config.json").read_bytes() == before


def test_set_sends_only_the_requested_section_setup_change_survives(tmp_path, capsys):
    make_config(tmp_path, access_token="full-token")
    server = FakeServer()

    def concurrent_setup(srv):        # setup.done flips between the CLI's GET and its PUT
        srv.data["setup"]["done"] = True
    server.put_hook = concurrent_setup
    assert config_cli.main(args_for(tmp_path, "set", "general.language", "de", url="http://fake"),
                           opener=server.opener) == 0
    capsys.readouterr()
    docs = server.put_docs()
    assert len(docs) == 1 and set(docs[0]) == {"general", "_revision"}   # no stale setup/plugins/locks/storage
    assert server.data["general"]["language"] == "de"
    assert server.data["setup"]["done"] is True


def test_set_of_own_route_section_sends_only_it_with_full_revision(tmp_path, capsys):
    make_config(tmp_path, access_token="full-token")
    server = FakeServer()
    assert config_cli.main(args_for(tmp_path, "set", "setup.done", "true", url="http://fake"),
                           opener=server.opener) == 0
    capsys.readouterr()
    docs = server.put_docs()
    assert set(docs[0]) == {"setup", "_revision_full"} and docs[0]["setup"]["done"] is True
    assert server.data["general"]["language"] == "auto"


def test_normalized_away_key_is_an_error_in_both_modes(tmp_path, capsys):
    make_config(tmp_path, access_token="full-token")
    assert config_cli.main(args_for(tmp_path, "set", "setup.typo", "true"), opener=down_opener) == 1
    out = capsys.readouterr()
    assert "not present after saving" in out.err and "not saved" in out.err and out.out == ""
    server = FakeServer()
    assert config_cli.main(args_for(tmp_path, "set", "setup.typo", "true", url="http://fake"),
                           opener=server.opener) == 1
    out = capsys.readouterr()
    assert "not present after saving" in out.err and out.out == ""


def test_token_is_never_sent_to_a_non_ampi_answer(tmp_path, capsys):
    make_config(tmp_path, access_token="full-token")
    for auth in ({"required": False}, b"not json"):
        server = FakeServer()
        server.auth = auth
        assert config_cli.main(args_for(tmp_path, "set", "general.language", "de", url="http://fake"),
                               opener=server.opener) == 1
        out = capsys.readouterr()
        assert "not saved" in out.err
        assert [url for _m, url, _h, _b in server.requests] == ["http://fake/api/auth"]   # no /api/config at all
        assert all("full-token" not in str(headers) for _m, _u, headers, _b in server.requests)
    server = FakeServer()             # an HTTP answer is "the server answered", never file mode
    server.auth_error = _http_error(500)
    before = (tmp_path / "config.json").read_bytes()
    assert config_cli.main(args_for(tmp_path, "set", "general.language", "de", url="http://fake"),
                           opener=server.opener) == 1
    assert "not saved" in capsys.readouterr().err
    assert (tmp_path / "config.json").read_bytes() == before


def test_corrupt_config_is_reported_and_left_untouched(tmp_path, capsys):
    make_config(tmp_path, access_token="full-token")
    path = tmp_path / "config.json"
    path.write_bytes(b'{"server": {"access_token": "full-token"')       # truncated
    before_bytes, before_names = path.read_bytes(), sorted(p.name for p in tmp_path.iterdir())
    for command, value in (("get", None), ("set", "true")):
        assert config_cli.main(args_for(tmp_path, command, "server.access_token", value),
                               opener=down_opener) == 1
        out = capsys.readouterr()
        assert "not valid JSON" in out.err and "left unchanged" in out.err and out.out == ""
        assert path.read_bytes() == before_bytes                       # no rename-aside, no defaults written
        assert sorted(p.name for p in tmp_path.iterdir()) == before_names


def test_get_changes_nothing_on_disk(tmp_path, capsys):
    make_config(tmp_path, access_token="full-token")
    path = tmp_path / "config.json"
    before = (path.read_bytes(), path.stat().st_mtime_ns, sorted(p.name for p in tmp_path.iterdir()))
    assert config_cli.main(args_for(tmp_path, "get", "general.language"), opener=down_opener) == 0
    capsys.readouterr()
    assert (path.read_bytes(), path.stat().st_mtime_ns, sorted(p.name for p in tmp_path.iterdir())) == before


# --- the Pi guide (part G) ----------------------------------------------------------

class TestRaspberryPiKioskDocs:
    def test_raspberry_pi_guides_describe_the_kiosk(self):
        en = (REPO / "docs" / "raspberry-pi.md").read_text(encoding="utf-8")
        de = (REPO / "docs" / "raspberry-pi.de.md").read_text(encoding="utf-8")
        for text in (en, de):
            for needle in ("seatd", "cage", "--kiosk", "--ozone-platform=wayland", "--touch-events=enabled",
                           "--autoplay-policy=no-user-gesture-required", "--disable-features=Translate,TranslateUi",
                           "?kiosk=1", "wlr-layer-shell", "ampi backup", "192.168.1.50"):
                assert needle in text, needle
        assert "--lang=en-GB" in en and "--lang=de-DE" in de
        assert "## Kiosk without a desktop" in en
        assert "## Kiosk ohne Desktop" in de

    def test_pi_guides_place_kiosk__after_update_and_before_docker(self):
        en = (REPO / "docs" / "raspberry-pi.md").read_text(encoding="utf-8")
        assert en.index("## 5. Update") < en.index("## Kiosk without a desktop") < en.index("## Alternative: Docker")
        de = (REPO / "docs" / "raspberry-pi.de.md").read_text(encoding="utf-8")
        assert de.index("## Alternative: Docker") > de.index("## Kiosk ohne Desktop")
