# 6.11.20: bilete 14/15/17.12 restaurate evaluate din backup, seed permanent.
import pathlib
s=pathlib.Path(__file__).parent.parent.joinpath('app.py').read_text()
assert 'APP_VERSION = "6.11.20"' in s
for x in ('2026-12-15','2026-12-17','Monaco','Lincoln Red Imps FC','Fleetwood Town','"6-0"','"0-4"','Manchester City','Bradford City','"5-0"'):
    assert x in s, x
print('restore61120 ok')
