import pathlib
app=pathlib.Path("app.py").read_text(); html=pathlib.Path("static/index.html").read_text()
assert 'APP_VERSION = "6.11.12"' in app and "AI 6.11.12" in html
assert "MIN_PROBABILITY = 0.70" in app and "MAX_PICKS = 5" in app
assert "cele mai mari procente" in html
assert "GROUP BY match_id HAVING COUNT(*)>=?" in app  # completare pana la 5
assert "TICKET_MIN_PROBABILITY = max(.82" in app  # bilet strict, neschimbat
print("ok")
