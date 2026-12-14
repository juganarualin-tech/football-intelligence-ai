# 6.11.14: bilet 13.12 câștigat 5/5 + bilet 14.12 (3) restaurate din copia verificată, fără ștergeri.
import pathlib
s=pathlib.Path(__file__).with_name('..').joinpath('app.py').resolve().read_text() if False else pathlib.Path(__file__).parent.parent.joinpath('app.py').read_text()
assert 'APP_VERSION = "6.11.14"' in s
for x in ('"4-1"','"3-3"','"6-5"','"2-1"','"5-0"','558496','564778','558497','2026-12-14T06:37:16'):
    assert x in s, x
print('restore61114 ok')
