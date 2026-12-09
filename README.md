# Actualizare 5.1.0 — model selectiv 4.4.0

**Înainte de deploy, consultă [ACTUALIZARE.md](ACTUALIZARE.md) pentru protejarea istoricului, regulile noi și testare.** Documentația MVP de mai jos descrie versiunea inițială și nu reflectă toate funcțiile actuale.

# FOOTBALL INTELLIGENCE AI 3.0 — MVP

Aplicație web instalabilă (PWA) cu backend FastAPI, interfață mobilă și istoric SQLite.

## Ce funcționează în acest MVP

- Programul meciurilor pentru următoarele 7 zile via football-data.org v4.
- Predicții experimentale 1X2, double chance, total goluri și BTTS, bazate pe un model Poisson simplificat din clasamentul competiției.
- Flux de știri RSS Google News pentru căutarea numelui unei echipe.
- Endpoint meteo Open-Meteo pentru coordonate de stadion furnizate de client.
- Salvarea pronosticurilor în SQLite și decontarea lor după scorul final.
- Statistici istorice câștig/pierdere.
- Refresh zilnic prin GitHub Actions (după configurarea secretelor).

## Limitări care nu trebuie ascunse

- football-data.org are acoperire diferită pe competiții și planuri; tokenul gratuit nu înseamnă toate ligile lumii.
- Formațiile, accidentările și suspendările nu sunt garantate în planul gratuit și nu sunt fabricate de aplicație. În MVP, acestea nu intră în model.
- Cornerele nu sunt estimate: nu există încă o sursă gratuită fiabilă conectată pentru această piață.
- Open-Meteo oferă prognoză după coordonate, dar MVP-ul nu are încă o bază completă de coordonate pentru toate stadioanele.
- Modelul de probabilitate este un baseline demonstrativ, nu un model validat. Nu folosi procentele ca recomandare de pariere.
- SQLite este potrivit pentru testare. Pentru găzduire persistentă, configurează un volum persistent sau migrează la PostgreSQL.

## Rulare locală

Necesită Python 3.10+.

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Setează variabilele din `.env` în mediul shell (sau folosește python-dotenv dacă îl adaugi) și pornește:

```bash
export FOOTBALL_DATA_TOKEN="tokenul_tău"
export ADMIN_TOKEN="un-secret-lung"
uvicorn app:app --reload
```

Deschide http://127.0.0.1:8000

## API endpoints

- `GET /api/health`
- `GET /api/matches?date_from=YYYY-MM-DD&date_to=YYYY-MM-DD`
- `GET /api/news?team=Arsenal`
- `GET /api/weather?latitude=51.5&longitude=-0.12`
- `POST /api/refresh` — header `x-admin-token`
- `GET /api/predictions`
- `POST /api/settle` — header `x-admin-token`
- `GET /api/stats`

## Actualizare automată zilnică

1. Publică aplicația pe un hosting care rulează ASGI (Render, Railway sau VPS).
2. Configurează `FOOTBALL_DATA_TOKEN`, `ADMIN_TOKEN` și `DB_PATH`.
3. În GitHub, adaugă repository secrets `APP_URL` (ex. `https://domeniul-tau`) și `ADMIN_TOKEN`.
4. Activează GitHub Actions. Workflow-ul rulează zilnic la 05:15 UTC și poate fi pornit manual.
5. Pentru istoricul persistent, configurează un disk persistent la hosting sau folosește PostgreSQL.

## Surse și licențe

- football-data.org: https://www.football-data.org/ și https://www.football-data.org/documentation/api
- Open-Meteo: https://open-meteo.com/ — respectă cerințele de atribuire și condițiile de utilizare; endpointul gratuit este destinat utilizării non-comerciale.
- Google News RSS: https://news.google.com/ — feed de descoperire a știrilor; verifică articolul original și drepturile de utilizare înainte de redistribuire.

## Înainte de producție

Adaugă: coordonate și ID-uri pentru stadioane, sursă licențiată de accidentări/formații, date de cornere, backtesting pe sezoane, calibrare probabilități, rate limiting, autentificare, monitorizare și migrare PostgreSQL.
