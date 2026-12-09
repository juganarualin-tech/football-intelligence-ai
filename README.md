# Football Intelligence AI 6.0.2

## Corecție 6.0.2
- Modelul 4.4.0 și pragurile rămân neschimbate; se afișează motivele respingerii și un buton pentru revenirea la toate estimările.
- La deschiderea unui meci, statisticile vechi incomplete sunt refăcute din rezultatele accesibile prin furnizor, înainte de start; se păstrează separat în `match_analysis_extra`. Se afișează numărul de rezultate reale pentru ferestrele 5/10/20 și lipsa datelor, fără valori inventate.
- Pentru istoricul football-data.org există o încercare alternativă dacă solicitarea cu date explicite este respinsă; rezultatele sunt filtrate local și păstrate în cache.
- Nu modifica `DATABASE_URL`; exportă istoricul înainte de deploy. Înlocuiește `app.py` și `static/index.html`. Tabelul suplimentar se creează automat.
- Teste locale SQLite cu furnizori simulați: 13; feedparser a fost substituit în procesul de test deoarece nu este instalat în mediul local. Dependența reală rămâne în requirements.txt. PostgreSQL live și furnizorii reali nu au fost testați.


Aplicație FastAPI pentru analiza fotbalului, rezultate și istoric transparent. Interfață în română, responsive, instalabilă PWA. Modelul de probabilitate rămâne 4.4.0: Poisson regularizat + Dixon–Coles, două ferestre și test de sensibilitate. Nu există o rată de reușită garantată.

## Instalare și actualizare

Citește mai întâi [ACTUALIZARE.md](ACTUALIZARE.md). **Nu schimba baza de date și nu face deploy înaintea unei copii de siguranță verificate.**

Rulare locală: Python 3.10+, `pip install -r requirements.txt`, apoi `uvicorn app:app --host 0.0.0.0 --port 8000`. Configurează variabilele de mediu din shell sau Render, nu în repository.

- `FOOTBALL_DATA_TOKEN`: token football-data.org.
- `API_FOOTBALL_KEY`: token API-Football, opțional; acoperirea și cota depind de abonament.
- `DATABASE_URL`: conexiunea PostgreSQL existentă. Dacă lipsește, SQLite local (`DB_PATH`).
- `ADMIN_TOKEN`: parolă aleatorie lungă, opțională pentru vizitatori, necesară doar pentru endpointurile administrative protejate. Actualizarea din site este publică, cu o recalculare la cel mult o oră pentru toți vizitatorii; între timp se reîncarcă datele salvate.
- `VENUE_COORDS_JSON`: coordonate verificate, opționale.

## Funcții

- Pronosticuri selective, cu maximum o selecție nouă per meci, fără rescrierea celor publicate.
- Program, știri RSS, clasamente, formă, H2H, context ELO, xG/xGA, loturi și accidentări când sursele le furnizează. Datele lipsă rămân indisponibile.
- Arhivă integrală paginată cu căutare, export JSON, backup administrativ logic.
- Rapoarte 7/30/90/365 zile, pe tip, campionat, model și probabilitate; evoluție lunară și scor Brier.
- Test retrospectiv cronologic ELO și model 4.4.0 pe arhiva CSV Football-Data.co.uk, fără date din aceeași zi sau din viitor. Respectă drepturile de utilizare ale furnizorului înainte de publicare/comercializare.
- Temă luminoasă/întunecată, favorite locale, filtre, PWA cu pagină offline (nu se afișează rezultate vechi offline).

## Teste

`python -m unittest discover -s tests -v`. Testele folosesc o bază SQLite temporară și date sintetice; nu accesează baza live. PostgreSQL, RSS live, furnizorii și instalarea PWA trebuie verificate în mediul de găzduire.

## Limite

Calibrarea este descriptivă; nu se ajustează probabilitățile automat. xG, loturile și accidentările rămân context până la validare istorică. Nu există cote la momentul publicării, deci nu se estimează profitul. Nu sunt implementate conturi, notificări push, traducere engleză integrală sau backup automat extern. Render Free poate intra în repaus și stocarea locală este efemeră. Nu publica secretele, baza de date sau backupul administrativ pe GitHub.

## 6.1.0 — Centru PitchAPI
Configurați `PITCHAPI_KEY` în Environment. Vezi ACTUALIZARE.md pentru instalare și limitări. Acces numai la rute de citire; nu se activează funcții plătite. API-Football este dezactivat implicit. Modelul de pronosticuri continuă să folosească sursele existente; datele PitchAPI sunt context separat.

## 6.1.1 — Asociere între furnizori
Aliasuri explicite (inclusiv PSV Eindhoven și Atlético Madrid), verificarea competiției și țării prin catalog, ore UTC și ziua adiacentă, diagnostic explicit și corespondențe persistente ale echipelor. Toleranță extinsă numai cu competiție confirmată. Fără schimbări ale modelului sau istoricului.

### Versiunea 6.1.2

Filtru Automat pentru pronosticuri și bilet zilnic experimental cu maximum două selecții eligibile din modelul 4.4.0; publicare înainte de start, fără rescrieri și fără bilete retroactive. Istoricul biletelor și rezultatele sunt separate de pronosticurile originale și incluse în export. În zilele fără selecții eligibile nu se publică bilet. Estimările nominale nu garantează rezultate. Vezi ACTUALIZARE.md.
