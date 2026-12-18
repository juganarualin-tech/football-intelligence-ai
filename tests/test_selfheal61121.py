# 6.11.23: auto-vindecare — biletul zilei se regenerează singur după
# restart/redeploy (DB SQLite temporar pierdut), fără intervenție manuală.
s=open('app.py').read()
assert 'APP_VERSION = "6.11.23"' in s
assert 'def today_ticket_missing(today):' in s
assert 'if today_ticket_missing(today):' in s
assert 'wait=300' in s
assert 'await asyncio.sleep(5)' in s
assert '"today_ticket": not today_ticket_missing' in s
print('selfheal 6.11.23 ok')
