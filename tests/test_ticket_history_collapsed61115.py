# 6.11.15: istoricul biletelor este restrâns implicit și se deschide doar la apăsare.
import pathlib
root=pathlib.Path(__file__).parent.parent
html=(root/'static/index.html').read_text()
app=(root/'app.py').read_text()
assert 'APP_VERSION = "6.11.15"' in app
assert '<details id="ticketHistoryDetails"><summary>Istoric bilete · câștigate / pierdute</summary>' in html
assert '<details open><summary>Istoric bilete' not in html
print('ticket_history_collapsed61115 ok')
