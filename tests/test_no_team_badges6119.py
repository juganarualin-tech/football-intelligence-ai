"""6.11.9: fără sigle/buline/inițiale înaintea echipelor, doar nume."""
import pathlib, re
root = pathlib.Path(__file__).resolve().parent.parent
html = (root / "static/index.html").read_text()
assert "function badgeSpan(name){return ''}" in html
for bad in ("badge-initials", "team-badge", "badge-slot", "team-colour",
            "data-badge-team", "teamInitials", "●", "★", "☆"):
    assert bad not in html, bad
assert 'APP_VERSION = "6.11.9"' in (root / "app.py").read_text()
assert "football-offline-v6119" in (root / "static/sw.js").read_text()
print("ok no team badges 6.11.9")
