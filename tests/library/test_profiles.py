import json
from importlib.resources import files

import pytest

from browser_to_mcp import listing_reads
from browser_to_mcp.cli import run
from browser_to_mcp.knowledge import cli, registry
from browser_to_mcp.knowledge.profiles import decode

BUILTIN = files("browser_to_mcp.knowledge").joinpath("micro1.json").read_bytes()
OLD_KEY = "micro1-expert-roles-v1@ef46eec505bf6c8c9c5304cecbeb489cb49152bee7be52b419be860b7c611185"


@pytest.mark.parametrize("pages", [1, 2])
def test_review_is_offline_and_rollback_restores_legacy_pin(tmp_path, monkeypatch, capsys, pages):
    monkeypatch.setenv("BROWSER_TO_MCP_HOME", str(tmp_path / "runtime"))
    builtin = decode(BUILTIN)
    page = builtin.page
    assert listing_reads.matches(OLD_KEY, page)
    raw = json.loads(BUILTIN)
    raw["requests"][0]["pages"] = pages
    data = json.dumps(raw).encode()
    rule = decode(data)
    assert rule.requests == builtin.requests[:pages]
    file = tmp_path / "rules.json"
    file.write_bytes(data)
    assert run(["profiles", "review", str(file)]) == 0
    diff = capsys.readouterr().out
    assert rule.key in diff and f"page={pages + 1}&" in diff
    assert listing_reads.matches(OLD_KEY, page)
    args = ["profiles", "approve", str(file), "--key"]
    monkeypatch.setattr(cli, "_confirm", lambda: False)
    assert run([*args, rule.key]) == 2
    monkeypatch.setattr(cli, "_confirm", lambda: True)
    assert run([*args, OLD_KEY]) == 2
    assert run([*args, rule.key]) == 0
    file.write_bytes(BUILTIN)
    assert listing_reads.matches(rule.key, page)
    assert not listing_reads.matches(OLD_KEY, page)
    assert not listing_reads.matches(rule.key, page + "?extra=1")
    assert run(["profiles", "remove", str(file), "--key", rule.key]) == 2
    file.write_bytes(data)
    assert run(["profiles", "remove", str(file), "--key", rule.key]) == 0
    assert listing_reads.matches(OLD_KEY, page)


def test_default_page_matches_fixed_first_page():
    raw = json.loads(BUILTIN)
    request = raw["requests"][0]
    del request["pages"]
    profile = decode(json.dumps(raw).encode())
    request["url"] = request["url"].replace("{page}", "1")
    assert profile.key == decode(json.dumps(raw).encode()).key


@pytest.mark.parametrize("bad", ["content", "mode", "symlink"])
def test_untrusted_override_cannot_fall_back(tmp_path, monkeypatch, bad):
    monkeypatch.setenv("BROWSER_TO_MCP_HOME", str(tmp_path / "runtime"))
    page = decode(BUILTIN).page
    registry.approve(BUILTIN, OLD_KEY)
    path = registry._path(page)
    if bad == "content":
        path.write_bytes(path.read_bytes().replace(b'"pages": 28', b'"pages": 1'))
    elif bad == "mode":
        path.chmod(0o644)
    else:
        path.rename(tmp_path / "other")
        path.symlink_to(tmp_path / "other")
    assert not listing_reads.matches(OLD_KEY, page)
    with pytest.raises(ValueError):
        listing_reads.start_session(OLD_KEY, page, None, 1)


@pytest.mark.parametrize(
    "change",
    [
        {"kind": "public_get"},
        {"kind": "mutation"},
        {"headers": {"Cookie": "PRIVATE"}},
        {"url": "https://127.0.0.1/?page={page}"},
        {"pages": 51},
        {"pages": True},
        {"url": "https://host.example/{page}"},
        {"pages": 1, "url": "https://host.example/{page}"},
        {"pages": 1, "url": "https://host.example/?page=1{page}"},
        {"pages": 1, "url": "https://host.example/?page={page}&other={page}"},
        {"pages": 2, "url": "https://host.example/?page=1"},
        {"method": "DELETE"},
        {"url": "https://host.example/?page={page}&token=PRIVATE"},
        {"body": {"action": "purchase"}},
        {"body": {"action": "list", "filters": {"password": "x"}}},
        {
            "kind": "graphql_query",
            "body": {"operationName": "X", "query": "mutation X { buy }", "variables": {}},
        },
    ],
)
def test_invalid_authority(change):
    raw = json.loads(BUILTIN)
    raw["requests"][0].update(change)
    with pytest.raises(ValueError):
        decode(json.dumps(raw).encode())
