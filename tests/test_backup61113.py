import pathlib
app=pathlib.Path("app.py").read_text()
assert 'APP_VERSION = "6.11.13"' in app
assert "payload_afisat" in app and "predictions:%:TODAY" in app
print("ok")
