# Actualizare la 6.0.2 (model 4.4.0 păstrat)

## Corecție 6.0.2
- Modelul 4.4.0 și pragurile rămân neschimbate; se afișează motivele respingerii și un buton pentru revenirea la toate estimările.
- La deschiderea unui meci, statisticile vechi incomplete sunt refăcute din rezultatele accesibile prin furnizor, înainte de start; se păstrează separat în `match_analysis_extra`. Se afișează numărul de rezultate reale pentru ferestrele 5/10/20 și lipsa datelor, fără valori inventate.
- Pentru istoricul football-data.org există o încercare alternativă dacă solicitarea cu date explicite este respinsă; rezultatele sunt filtrate local și păstrate în cache.
- Nu modifica `DATABASE_URL`; exportă istoricul înainte de deploy. Înlocuiește `app.py` și `static/index.html`. Tabelul suplimentar se creează automat.
- Teste locale SQLite cu furnizori simulați: 13; feedparser a fost substituit în procesul de test deoarece nu este instalat în mediul local. Dependența reală rămâne în requirements.txt. PostgreSQL live și furnizorii reali nu au fost testați.


## 1. OBLIGATORIU: protejează istoricul înainte de deploy

Arhiva nu conține baza live. Nu schimbă tabela predictions; adaugă doar tabela public_refresh_limit și nu șterge datele existente. Păstrarea datelor depinde de folosirea aceleiași baze persistente.

1. Deschide https://pronosticuri-alin.onrender.com/api/health și verifică `db`. Notează valorile din `/api/stats`.
2. PostgreSQL: verifică data expirării bazei și fă un backup complet, cu `pg_dump --format=custom --file=football.backup` folosind conexiunea externă a bazei configurată prin variabilele PostgreSQL (`PGHOST`, `PGPORT`, `PGUSER`, `PGDATABASE`, `PGPASSWORD`). Verifică `pg_restore --list football.backup` și, ideal, restaurează într-o bază de test. Păstrează DATABASE_URL existent. Nu publica backupul sau parolele.
3. SQLite: NU face deploy până nu ai o copie a fișierului bazei live sau o migrare verificată. Render Free nu persistă fișierele locale. Exporturile API din versiunea veche pot fi parțiale; nu sunt echivalente cu un backup. Nu crea o bază nouă goală presupunând că istoricul se va copia.
4. Render Free Postgres expiră după 30 zile; verifică planul real și condițiile. Vezi https://render.com/docs/free. Nu presupune că orice bază PostgreSQL este permanentă. O bază externă gratuită poate avea limite proprii și trebuie migrată explicit.

## 2. Instalare pe GitHub / Render

- Înlocuiește app.py și întreg conținutul static/ cu fișierele noi, inclusiv manifest.json, sw.js, offline.html și cele două pictograme PNG. Adaugă README.md, ACTUALIZARE.md și .gitignore. tests/ este opțional pentru funcționarea site-ului.
- Nu schimba requirements.txt, comanda de start sau conexiunea la baza de date. Nu încărca fișiere .env sau backupuri.
- Render > Environment: păstrează tokenurile existente. Opțional, pentru administrarea prin API, adaugă ADMIN_TOKEN dacă nu există, cu o valoare lungă aleatorie (de exemplu `python -c "import secrets; print(secrets.token_urlsafe(32))"`). Salvează numai în Render. Modificările Environment pot declanșa deploy, deci fă backup înainte!
- După commit urmărește Deploys; dacă auto-deploy nu pornește, Manual Deploy > Deploy latest commit. Verifică `/api/health`: `version` = 6.0.2, `model_version` = 4.4.0. Compară statistica și istoricul; pot exista noi evaluări legitime între verificări.
- Butonul Actualizează nu mai solicită token. Recalcularea publică este limitată global la o dată pe oră, persistent în baza de date; între timp se reîncarcă datele salvate. Refresh-ul și evaluarea automată continuă când serviciul rulează; Render Free poate dormi și nu garantează funcționare 24/7.

## 3. După actualizare

Arhivă completă > Descarcă istoricul JSON include toate pronosticurile salvate, inclusiv pierderile și selecțiile în așteptare. Endpointul protejat GET /api/admin/backup (antet X-Admin-Token, nu mai apare în interfața publică) include tabelele predictions, prediction_revisions, refresh_log, match_analysis, api_usage, nu cache-ul furnizorului. Este un export logic, nu un pg_dump și nu include o funcție de restaurare automată. Salvează-l periodic local; păstrează și backupul complet al bazei.

În Istoric și Rezultate găsești rapoartele noi. În Testare model selectează campionatul și sezonul. ELO și modelul 4.4.0 sunt evaluate separat. Testarea este cronologică, la nivel de zi, pe un singur sezon, cu perioada de încălzire inclusă în acoperire; rezultatul nu poate garanta performanța viitoare. Nu se modifică baza istorică. Cache-ul economisește cereri.

## 4. Limite și ce rămâne de făcut

Nu am schimbat formula modelului 4.4.0 pentru a evita ajustarea nevalidată și confundarea versiunilor. Nu s-au testat rezultate reale în mediul local. Analiza loturilor, xG/xGA și accidentările există doar unde sursele oferă informații. API-Football Free are cotă limitată și acoperire variabilă; nu sunt necesare abonamente noi pentru cod. Nu sunt incluse conturi sincronizate, push, backup automat extern, domeniu propriu, traducere integrală, simulare profit, recalibrare automată sau garantarea funcționării permanente. Domeniul actual rămâne același.

## 5. Validare locală

8 teste unitare pe SQLite/date sintetice, inclusiv păstrarea istoricului, export, autorizare și excluderea datelor din aceeași zi în backtest. Verificare sintaxă Python, JavaScript și service worker. În mediul de test, feedparser nu era instalat (a fost substituit numai în procesul de test, nu în proiect); PostgreSQL, datele reale și browserul nu au fost verificate. requirements.txt este nemodificat.
