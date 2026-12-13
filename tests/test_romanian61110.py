s=open('static/index.html').read()
assert 'Gazdele marchează' in s and 'Oaspeții marchează' in s and 'Peste 1,5 goluri' in s
assert '>H2H<' not in s and 'Statistici &amp; Live' not in s
assert '${esc(x.market)}: ${esc(x.selection)}' not in s
assert 'roText(x.market)' in s
print('ok')
