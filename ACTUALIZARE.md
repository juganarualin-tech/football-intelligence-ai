# Actualizare 5.1.0 / model selectiv 4.4.0

## Înainte de deploy: protejează istoricul

Arhiva GitHub nu include baza de date a site-ului live. Actualizarea nu șterge și nu rescrie rândurile existente din `predictions`, `prediction_revisions` sau `refresh_log`. Predicțiile publicate anterior, inclusiv cele în așteptare, sunt păstrate și evaluate la fel ca înainte. Acest lucru presupune că aplicația continuă să utilizeze aceeași bază de date.

1. Verifică `https://pronosticuri-alin.onrender.com/api/health`, câmpul `db`.
2. Dacă este `postgresql`, fă o copie de siguranță a bazei înainte de deploy (de exemplu `pg_dump` folosind URL-ul extern al bazei, în mediul tău local). Nu publica URL-ul sau parola. Păstrează exact aceeași variabilă `DATABASE_URL` pe Render și verifică dacă baza nu expiră.
3. Dacă este `sqlite`, NU face deploy până nu ai o copie a bazei live și un plan de migrare. Render Free nu păstrează fișierele locale la restart sau deploy. Nu seta un `DATABASE_URL` nou, gol, presupunând că istoricul se va copia automat. Accesul shell poate lipsi pe planul Free. Dacă nu poți accesa fișierul, exportă întâi istoricul disponibil și verifică posibilitățile de recuperare. Un export al API-ului de istoric nu echivalează cu o copie completă a bazei.
4. Notează numerele de pronosticuri evaluate, câștigate, pierdute și în așteptare din `/api/stats`, pentru verificare după deploy.

## Instalare

În repository-ul GitHub existent înlocuiește `app.py` și `static/index.html`. Poți adăuga și `ACTUALIZARE.md` și `tests/test_selective.py`. Nu modifica variabilele de mediu, numele serviciului, comanda de start sau conexiunea la baza de date. Nu încărca fișiere `.env` sau copii ale bazei în repository-ul public.

Pe Render urmărește deploy-ul (sau Manual Deploy > Deploy latest commit dacă auto-deploy este dezactivat). Verifică `/api/health`: `version` trebuie să fie `5.1.0`, `model_version` trebuie să fie `4.4.0`. Compară statisticile și istoricul înainte/după. Pot exista noi evaluări legitime între verificări. Actualizarea automată rulează pentru versiunea nouă; butonul Actualizează permite o reîmprospătare manuală.

## Reguli noi

- Minimum 85% estimare nominală și minimum 80% în fereastra recentă și toate cele 9 scenarii de variație a ratelor de goluri (±15%). Acestea sunt praguri euristice, nu o calibrare statistică sau o garanție.
- Minimum 100 rezultate ale competiției, 14 per echipă, 6 pe terenul relevant, 8 per echipă în fereastra recentă. Ultimul meci din istoricul disponibil trebuie să fie cu 2–30 zile înaintea startului.
- Numai ligi cu istoric din aceeași competiție; cupele, naționalele și istoricul mixt nu produc selecții noi. Cel mult o selecție nouă per meci. Pot fi zile fără pronosticuri.
- Selecțiile deja publicate rămân nemodificate, inclusiv cele cu versiuni vechi. Statistici per versiune și totale. Vechile selecții din aceeași zi rămân vizibile cu versiunea originală.
- Interfața elimină afișajul comparativ 6.0 care nu avea endpointuri implementate în arhiva primită. Restul secțiunilor funcționale sunt păstrate.

## Verificare și limitări

`python -m unittest discover -s tests -v` după instalarea `requirements.txt`. Testele folosesc o bază SQLite temporară și date sintetice; verifică selectivitatea, păstrarea unei predicții 4.3.0 la actualizare, evaluarea unică și statisticile pe versiuni. Nu demonstrează o rată reală de reușită. Nu s-au rulat apeluri live la furnizorii de fotbal sau teste PostgreSQL în mediul de lucru. Probabilitățile trebuie validate prospectiv, iar rata de reușită nu este echivalentă cu profitabilitatea.
