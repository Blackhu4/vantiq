"""Every admin handler checks the owner; the look settings refuse dangerous links."""
import re
from pathlib import Path

DASH = Path(__file__).resolve().parent.parent / "bot" / "dashboard"


def test_admin_routes_require_owner():
    text = "\n".join(p.read_text("utf-8") for p in DASH.glob("*.py") if p.name != "server_patches.py")
    names = set(re.findall(r'"/api/(?:admin|owner)/[^"]*",\s*self\.(\w+)', text))
    assert names
    for name in names:
        body = re.search(rf"async def {name}\(.*?(?=\n    (?:async )?def |\n    @|\Z)", text, re.S).group(0)
        assert "_require_owner" in body or "_is_owner" in body or "_owner_body" in body, name


def test_link_rule():
    from bot.dashboard.look_api import ADDRESS
    assert ADDRESS.fullmatch("https://example.com/x") and ADDRESS.fullmatch("/faq")
    for bad in ("javascript:alert(1)", "//evil.example", "http://x", '/a"onclick=1'):
        assert not ADDRESS.fullmatch(bad), bad
