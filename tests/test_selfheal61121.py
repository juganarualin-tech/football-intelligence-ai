# 6.11.21: auto-vindecare — biletul zilei se regenerează singur după
# restart/redeploy (DB SQLite temporar pierdut), fără intervenție manuală.
s=open('app.py').read()
assert 'APP_VERSION = "6.11.21"' in s
assert 'def today_ticket_missing(today):' in s
assert 'if today_ticket_missing(today):' in s
assert 'wait=300 if last' in s and 'else 900' in s
assert 'await asyncio.sleep(5)' in s
assert '"today_ticket": not today_ticket_missing' in s
print('selfheal 6.11.21 ok')
