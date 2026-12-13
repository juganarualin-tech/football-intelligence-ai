# Actualizare 6.11.11 — Totul în română pe ecran + biletul de azi păstrat la redeploy

Verificare live 13.12.2026: rămăseseră etichete tehnice în istoricul biletului (AWAY_TEAM_TOTAL: OVER_0.5 etc.), stări brute TIMED/SCHEDULED în nota de actualizare, țări în engleză (Netherlands/Italy) în program și versiunea din antet 6.11.9 față de 6.11.10 în health. Acum: traducere completă pe server (_market_ro + market_ro pe fiecare selecție de bilet, inclusiv istoric/arhivă/calibrare) și în interfață (marketLabel/roText/statusRo/countryLabel cu hartă de țări), fără fallback brut de stare, versiune 6.11.11 sincronizată în antet, pastilă, APP_VERSION și service worker (football-offline-v61111). Biletul 13.12.2026 (PSV–Telstar, Inter–Torino, Groningen–Feyenoord, Ajax–Cambuur, Real Madrid–Osasuna; publicat 07:57 UTC, estimativ fără cotă reală) e seed insert-only: revine dacă baza se golește la redeploy, dar nu suprascrie niciodată o evaluare existentă. Ieri rămâne 4 corecte / 1 greșit. Backup live salvat înainte de publicare în ~/workspace/football-backups/. Gratuit, fără plată, fără Telegram.

- **Teste**: `tests/test_romanian61111.py` (versiune sincronizată, traduceri server+client, fără fallback brut, seed insert-only) + simulare seed pe DB goală (ieri 4/1, azi 5 selecții, re-seed după evaluare nu resetează), `py_compile`, verificare JS cu node. Testele vechi cu versiune fixată (6.11.5/6.11.8/6.11.9) eșuează așteptat la bump.

# Actualizare 6.11.5 — Biletul/pronosticurile se încarcă instant din date salvate

Live 6.11.4: health ok, istoric păstrat (39/36/1), dar biletul și pronosticurile nu se încărcau în verificare (502/timeout, payload-uri în rebuild). Cauze găsite în cod: (1) cheia cache-ului de tab conținea versiunea aplicației, deci fiecare deploy pornea cu cache-miss și producător greu pe calea citirii; (2) biletul/pronosticurile nu erau payload-uri precalculate ca celelalte taburi — producătorul și fallback-ul (ambele grele, cu factori) rulau la cerere; (3) muncă sincronă DB (corpul biletului, snapshot-uri analiză, latest_refresh) rula pe bucla de evenimente și bloca toate taburile; (4) la pornire concurau precalcularea (inclusiv analiză pentru 80 de meciuri), refresh-ul automat și decontarea, plus construcții paralele de payload; (5) health parsa toate payload-urile mari pentru diagnostic; (6) resursele factorilor deschideau multe conexiuni DB la fiecare atașare. Reparații: cheie cache fără versiune (validarea de formă păzește datele vechi); bilet + pronosticuri = payload precalculat servit instant chiar vechi, cu reconstrucție în fundal și cădere pe datele salvate dacă producătorul cade; corpul sincron în thread; precalculare întâi bilet/pronosticuri/program, analiză doar pentru meciurile cu pronosticuri (max 10), o construcție grea odată (esențialele în paralel limitat), refresh/decontare întârziate la pornire; health ușor prin coloane payload_version/payload_rebuild (migrare nedistructivă); resurse factori cache 2 minute; ClubElo găsit și după miezul nopții local. Gratuit, fără ștergere date/chei/plată. Fără push din această etapă; părintele publică. La push trebuie inclus `factors.py` și testul nou.

- **Teste**: `tests/test_perf6115.py` (bilet vechi servit instant cu producător căzut, bilet/pronosticuri din date salvate când producătorul cade, factori atașați, health + istoric, status Actualizează instant) plus regresia completă, `py_compile` și verificare JS. Service worker `football-offline-v6115`, insignă AI 6.11.5.

# Actualizare 6.11.4 — Factorii nu mai apar „fără date” când datele există

Din poza utilizatorului: în Detalii toți factorii scriau „fără date (neutru)”, total 0.0 pp, deși formă/H2H/statistici/ClubElo se vedeau în alte taburi. Cauza: pronosticurile salvate erau decorate fără contextul factorilor, atașarea semnalelor se făcea doar pentru meciurile neîncepute, contextul gol vechi nu se recalcula, clasamentul era căutat doar în cache-ul tabului cu cheia versiunii curente (după deploy nu se mai găsea), iar ClubElo doar în cache proaspăt de maximum 3 zile. Acum contextul factorilor se calculează din datele salvate/istoric pentru toate selecțiile afișate (pronosticuri, bilet, variante europene, istoric, arhivă), inclusiv meciurile începute, strict cu rezultate dinainte de start (fără scurgere de rezultate ulterioare); contextul gol se recalculează; oboseala se derivează din rezultate salvate când analiza lipsește; clasamentul se citește și din memorie/cache brut; ClubElo din cache de până la 8 zile; programul viitor include și meciurile salvate de azi. Unde chiar lipsesc date, factorul rămâne neutru marcat „fără date” — nimic inventat. Fără push din această etapă, fără chei, fără ștergerea datelor/istoricului. La push trebuie inclus `factors.py` și orice modul nou.

- **Teste**: `tests/test_factors_saved6114.py` (mock cu rezultate salvate/clasament/ClubElo/program la meci început cu context gol, fără scurgere după start, fără date reale = neutru marcat, căi de afișare atașate) plus regresia completă, `py_compile` și verificare JS. Service worker `football-offline-v6114`, insignă AI 6.11.4.

# Actualizare 6.11.3 — Text încadrat pe mobil + formă pe ultimele 5 meciuri

Din poza utilizatorului (Analiză avansată pe mobil): textul era tăiat la dreapta — titlul meciului cu sigle, tabelul „Probabilități salvate la publicare”, rândul cu surse — iar forma afișa 10 insigne V/E/Î cu sinteză pe 10 meciuri. Cauza tăierii: containerele grid (`main`/`.stack`) aveau copii cu `min-width:auto`, deci tabelele `nowrap` și rândurile lungi lărgeau cardul peste ecran, iar `overflow-x:hidden` tăia textul. Acum gridul e `minmax(0,1fr)`, copiii au `min-width:0`, textul se rupe pe rânduri (`overflow-wrap:anywhere`), tabelele de analiză/statistici au layout fix cu celule care se rup, iar tabelele largi (clasament) se derulează intern fără a depăși ecranul. Forma afișată e pe **ultimele 5 meciuri** peste tot unde e vorba de formă: insignele V/E/Î, sinteza, Acasă/Deplasare și mediile din „Formă și medii · ultimele 5 meciuri” (Analiză avansată), tabul Formă echipe și forma de rezervă din H2H (întâlnirile directe afișate tot maximum 5, ca în textul tabului); payload-urile vechi cu 10 sunt tăiate la 5 și în frontend, cu sinteza recalculată. Statisticile comparative rămân pe maximum 10 meciuri (nu e afișare de formă), iar modelul intern de predicție folosește în continuare istoricul complet — nu s-a schimbat calculul. Fără push din această etapă, fără chei, fără ștergerea datelor/istoricului. La push trebuie inclus `factors.py` și orice modul nou.

- **Teste**: `tests/test_mobile_form6113.py` (CSS anti-tăiere, bloc formă backend pe 5, fallback analiză pe fereastra de 5, limite formă/H2H 5 vs statistici 10, randare node a unui payload vechi de 10 afișat pe 5) plus regresia completă, `py_compile` și verificare JS. Service worker `football-offline-v6113`, insignă AI 6.11.3.

# Actualizare 6.11.2 — Marcaje mari ✓ verde / ✕ roșu la selecții

La cererea utilizatorului (poză cu X roșu mare pe selecția greșită și ✓ verde mare pe cea corectă), rezultatul fiecărei selecții se vede acum dintr-o privire: **✓ verde mare** pentru Corect și **✕ roșu mare** pentru Greșit, lângă statut și scor, în Biletul zilei (inclusiv biletul din Istoric și detaliile selecției), în Pronosticuri (selecții selective și variante europene) și în Istoric și Rezultate (lângă eticheta CORECT/GREȘIT), plus Arhivă pentru consistență. Selecțiile în așteptare rămân fără marcaj, doar cu statutul „În așteptare”. Marcajul e un cerc de 36px (34px pe mobil) în fluxul textului, deci nu acoperă procentul mare sau dunga verde și nu depășește ecranul pe mobil/desktop. Fără push din această etapă, fără chei, fără ștergerea datelor/istoricului. La push trebuie inclus `factors.py` și orice modul nou.

- **Teste**: `tests/test_result_marks6112.py` (randare reală prin node a biletului și variantelor: marcaj verde/roșu mare, scor păstrat, fără marcaj în așteptare, procent + dungă verde intacte, CSS mobil) plus regresia completă, `py_compile` și verificare JS. Service worker `football-offline-v6112`, insignă AI 6.11.2.

# Actualizare 6.11.1 — Istoricul arată doar de ieri încoace

La cererea utilizatorului, tabul Istoric și Rezultate afișează doar ziua de ieri și azi (apoi zilele următoare pe măsură ce trec): selectorul de dată are limita inferioară ieri, iar API-ul istoricului limitează orice zi mai veche cerută la ziua de ieri. Datele mai vechi nu se șterg din baza de date; doar afișarea e limitată. Statisticile de performanță rămân neschimbate.

- **Teste**: `tests/test_history_from_yesterday6111.py` (zi veche limitată la ieri în API, ieri/azi accesibile, datele vechi păstrate în DB, statistici neschimbate, selector frontend limitat) plus regresia completă, `py_compile` și verificare JS. Service worker `football-offline-v6111`, insignă AI 6.11.1. Fără push din această etapă, fără chei, fără ștergerea datelor/istoricului.

# Actualizare 6.11.0 — Factori de context în pronosticuri + detalii pliabile

La cererea utilizatorului, pronosticurile țin cont real de: forma echipelor acasă și din deplasare, motivația din clasament (luptă titlu/Europa/retrogradare), statistici ofensive/defensive, programul echipelor (meci următor apropiat), istoricul întâlnirilor directe, jucători absenți/accidentați, formații probabile/publicate, arbitru, condiții meteo, oboseală/repaus, ClubElo și alte riscuri (eșantion mic). Fiecare factor intră în probabilitatea calibrată și în scorul de selecție al biletului numai din date gratuite reale (rezultate salvate + istoric football-data.co.uk, clasament football-data.org, program salvat, Highlightly, Open-Meteo, ClubElo); fără date, factorul e neutru (0 pp) și marcat „fără date”, niciodată inventat. Ajustările sunt mărginite per factor (0,4–1,2 pp) și total plafonat la ±3 pp, ca modelul de bază să rămână dominant. Arbitrul: nume real când sursa îl dă, tendințe doar cu date reale, altfel neutru. Formații: publicate din Highlightly (cu formație + titulari), probabile doar dacă sursa le dă. Selecțiile deja publicate azi nu se rescriu după start; factorii se aplică pronosticurilor noi și revizuirii biletului înainte de start, conform regulii existente.

Textele de sub dunga verde (echipe de start, oboseală, vreme, factori cu efect în pp și sursă, motive, cotă) se afișează doar la apăsarea săgeții „Detalii” de sub fiecare selecție din Pronosticuri și Bilet; implicit se văd doar piața, statutul, procentul mare și dunga verde. La reapăsare detaliile se strâng. Mobil întâi, accesibil (element nativ details/summary, țintă tactilă 44px, focus vizibil). Site-ul e optimizat vizual pentru mobil și desktop: încadrare completă în ecran fără depășire orizontală sau text tăiat, taburi cu derulare orizontală elegantă pe mobil, carduri/tabele adaptate (tabelele largi se derulează în interiorul lor).

- **Teste**: `tests/test_factors6110.py` (fiecare factor, plafoane, fără date = neutru marcat, total ±3 pp, detalii pliabile în frontend) plus regresia completă, `py_compile` și verificare JS. Service worker `football-offline-v6110`, insignă AI 6.11.0. Fără push din această etapă, fără chei, fără ștergerea datelor/istoricului.

# Actualizare 6.10.9 — Echipe de start: fără „Risc ridicat” fals

Utilizatorul a raportat că la Málaga–Barcelona echipele de start erau deja afișate, dar site-ul scria „Echipele de start nu sunt încă publicate / Risc ridicat” cu circa 41 de minute înainte de start. Cauza concretă din cod, confirmată și din documentația Highlightly: endpoint-ul `/lineups/{matchId}` e disponibil doar de la 40 de minute înainte de start (refresh la 15 minute), deci o verificare la T-41 primea răspuns gol; golul era cache-uit 10 minute, iar orice eșec de verificare (sursă picată, meci neasociat, buget epuizat, format necitit) era tratat ca „nepublicate” cu risc ridicat la ≤45 de minute. În plus, parsarea accepta doar `{homeTeam/awayTeam: {name, initialLineup}}`. Fără push din această etapă, fără chei, fără ștergerea datelor/istoricului.

- **Distincție explicită**: contextul Highlightly are `status` = `published` / `unpublished` (sursa a răspuns gol) / `unverified` (nu am putut verifica). „Neverificat” dă **Risc necunoscut**, niciodată risc ridicat fals; înainte de T-40 golul e **Verificare în așteptare**; risc mediu doar la ≤40 de minute cu răspuns gol confirmat, ridicat la ≤25.
- **Reîncercare frecventă**: răspunsul gol se cache-uiește 3 minute în ultimele 60 de minute (5 minute în fereastra de 90), eroarea de rețea 2 minute fără a fi „nepublicate”; lista meciurilor zilei se reîmprospătează o dată dacă asocierea eșuează în fereastră. Cheie cache nouă `highlightly-lineups-v2`, deci golurile vechi nu mai blochează.
- **Parsare robustă**: învelișuri `data/response/lineups`, chei `home/away`, câmpuri `initialLineup/startingXI/startXI/lineup/players`, jucători ca șiruri sau `player.name/shortName`, nume-echipă URL de logo înlocuit cu echipa de pe partea respectivă, potrivire întâi pe parte (home/away), apoi pe nume; echipele se citesc și din detaliul meciului dacă `/lineups` e gol.
- **Afișare**: la echipe publicate, motivul arată formațiile și numărul de titulari (ex. „Barcelona: 4-3-3 (11 titulari)”), risc scăzut când nu sunt accidentări relevante.
- **Teste**: `tests/test_lineups6109.py` (5 formate plauzibile de răspuns, cazul T-41 Málaga–Barcelona, distincția nepublicate/neverificat, cache gol 3 minute, recuperare după apariția echipelor, echipe din detaliu) plus regresia completă (15 fișiere), `py_compile` și verificare JS. Service worker `football-offline-v6109`, insignă AI 6.10.9.

# Actualizare 6.10.8 — Rubrica „Variante de bilet” eliminată din interfață

La cererea utilizatorului, secțiunea „Variante de bilet din selecțiile existente” (Sigur/Echilibrat/Cotă mare) nu se mai afișează nicăieri în frontend: funcția de randare și apelul ei au fost scoase din `static/index.html`. Backend-ul păstrează datele `variants`/`variants_note` în răspunsul API pentru compatibilitate, dar interfața nu le arată. Biletul zilei rămâne cu procent mare + dungă verde per selecție, cotă, operator și semnale. Fără push din această etapă, fără chei, fără ștergerea datelor/istoricului.

- **Teste**: `tests/test_ticket_prob6106.py` actualizat (verifică absența rubricii/funcției din frontend și randarea biletului prin node) plus regresia completă, `py_compile` și verificare JS. Service worker `football-offline-v6108`, insignă AI 6.10.8.

# Actualizare 6.10.7 — Payload-uri vechi invalidate, istoric cu reîncercare, diagnostic

Repară ce a rămas live după 6.10.6: biletul avea procent + dungă verde și actualizarea/istoricul mergeau, dar siglele reale erau 0 imagini, H2H gol, forma detaliată inconsistentă, procentele „—”, Analiza avansată timeout fără ClubElo, procentul biletului din Istoric tăiat pe mobil și Arhiva cu intrări fără etichetă/piețe în engleză. Cauza confirmată în cod: payload-urile construite de versiuni anterioare erau „proaspete” (<TTL) și nu se reconstruiau la upgrade, deci îmbunătățirile nu ajungeau în datele servite; descărcarea istoricului football-data.co.uk putea eșua silențios. Fără push din această etapă, fără chei, fără ștergerea datelor/istoricului.

- **Invalidare la versiune**: fiecare payload precalculat e ștampilat cu `_payload_version`; la citire și la precalculare, payload-ul fără versiunea curentă sau fără câmpurile noi (crest, h2h, procente, detalii formă, ClubElo, inițiale) forțează reconstrucția în fundal, indiferent de TTL. Cache-ul de tab e versionat pe versiunea aplicației, deci răspunsurile vechi (ex. Arhiva fără etichete) nu se mai servesc după upgrade.
- **Istoric football-data.co.uk cu reîncercare + diagnostic**: descărcarea folosește User-Agent de browser și validare CSV; la eșec reîncearcă secvențial (paralelism 1, timeout 20s), păstrează rezultatele parțiale, iar după sosirea istoricului contextul Formă/H2H/Statistici se reconstruiește. `/api/health` arată `diagnostics`: starea istoricului fdco (meciuri încărcate, ultima eroare/încercare/succes), numărul de crest-uri disponibile și versiunea fiecărui payload — fără secrete.
- **H2H/Formă/Statistici consistente**: din istoricul încărcat + rezultate salvate; sinteza, lista detaliată, Acasă/Deplasare și procentele (Peste 1,5/2,5, BTTS, clean sheet) vin din aceleași meciuri, calculate mereu când eșantionul există.
- **Analiză avansată instant**: payload precalculat per meci de azi, cu ClubElo adus în cache înainte de construcție; payload-ul vechi/incomplet se reconstruiește din date salvate la apăsare, fără timeout. Rezultatele istorice deduplicate + indexul pe echipe sunt cache-uite în memorie (înainte se rescana ~9.000 de meciuri la fiecare analiză).
- **Sigle**: crest football-data.org în toate payload-urile (program, clasamente, context, analiză, bilet prin profilele zilei); fără cercuri goale (punctul de culoare separat a fost scos), inițiale curate peste tot, restaurate dacă imaginea nu se încarcă.
- **Mobil + Arhivă**: overflow-ul orizontal al biletului din Istoric reparat (`min-width:0`, procent `flex:none`, rând fără wrap pe linia de probabilitate); Arhiva are etichetă pe toate intrările, piețe traduse în română (`market_ro`, inclusiv în Istoric și Analiză) și ambele echipe în rândul principal chiar pentru payload-uri vechi.
- **Teste**: `tests/test_regressions6107.py` (payload vechi invalidat, fdco eșec + reîncercare secvențială, crest servit, H2H real, procente, analiză instantă cu ClubElo, diagnostic health, arhivă, overflow CSS) plus regresia completă, `py_compile` și verificare JS. Service worker `football-offline-v6107`, insignă AI 6.10.7.

# Actualizare 6.10.6 — Selecțiile biletului ca pronosticurile: procent mare + dungă verde

Cererea utilizatorului din captură: selecțiile din Biletul zilei arată acum ca pronosticurile — fiecare selecție cu procentul mare vizibil și dunga/bară verde de progres sub ea (ex. „Oaspeții marchează · În așteptare / 98.6% / bară verde”), mobil întâi. Fără push din această etapă, fără chei, fără ștergerea datelor/istoricului.

- **Biletul zilei + Istoric**: aceeași funcție `ticketCard` randează biletul de azi, istoricul biletelor și biletul din tabul Istoric; fiecare selecție folosește noul `ticketProbLine` (procent calibrat mare `.prob`, bară verde `.track` cu lățimea probabilității, statut Corect/Greșit/În așteptare + scor), identic vizual cu liniile din Pronosticuri. Restul cardului rămâne: nominal, minim advers calibrat, motive, cotă teoretică/reală, operator, mișcare cotă, CLV, echipe de start, vreme, oboseală.
- **Variante de bilet** (Sigur/Echilibrat/Cotă mare): fiecare selecție are același procent mare + dungă verde, cu cota reală + operator sau cota teoretică sub ea.
- **Teste**: `tests/test_ticket_prob6106.py` (randare reală prin node a `ticketCard`/`ticketVariantsHtml`: procent + bară per selecție, lățimi corecte, cotă/operator/semnale păstrate) plus regresia completă, `py_compile` și verificare JS. Service worker `football-offline-v6106`, insignă AI 6.10.6.

# Actualizare 6.10.5 — Completitudinea datelor: sigle reale, H2H/formă/statistici din istoric

Repară ce a rămas live după 6.10.4: taburile se deschideau cu date salvate, dar siglele erau doar inițiale, H2H era gol, forma detaliată lipsea, procentele din Statistici & Live erau „—”, ClubElo nu apărea în analiză și prima apăsare Analizează dădea timeout. Fără push din această etapă, fără chei noi, fără ștergerea datelor/istoricului.

- **Sigle reale din football-data.org**: cauza era că TheSportsDB nu livrează sigle în practică, iar crest-urile football-data.org din program/clasamente erau aruncate la normalizare. Acum crest-ul (validat HTTPS, gazde football-data.org / media.api-sports.io) se păstrează în meciurile programului, clasamente și analiză, se salvează în payload-uri și se servește odată cu datele fiecărui tab; TheSportsDB rămâne rezervă. Inițialele de rezervă sunt curate: maximum 2 litere, fără cifre/sufixe (Málaga CF → MA, FC Barcelona → BA, Real Betis Balompié → RB), identic în backend și frontend.
- **H2H + formă + Statistici & Live din istoric**: cauza era că se foloseau doar rezultatele salvate local (puține), deși football-data.co.uk era descărcat pentru calibrare fără a păstra rezultatele. Acum rezultatele compacte (dată, echipe, scor, competiție) din ultimele 3 sezoane ale ligilor majore se păstrează în cache 7 zile (`fdco-results-v1`, parsare CSV în thread) și se unesc cu rezultatele salvate (deduplicate). H2H arată întâlnirile reale cu date/scoruri și bilanț (până la 10); dacă chiar nu există, mesaj clar plus forma ambelor echipe. Lista detaliată de formă, sinteza și Acasă/Deplasare vin din aceleași meciuri, consistent; Peste 1,5/2,5, BTTS și clean sheet se calculează din meciurile fiecărei echipe, cu eșantionul afișat. Aliasuri noi de nume pentru sursele istorice (Ath Madrid, Vallecano, M'gladbach etc.), îmbogățirea externă nu mai înlocuiește un context salvat mai complet, iar contextul se reconstruiește când istoricul sosește.
- **Analiză avansată instant + ClubElo**: cauza timeout-ului (~51s) era bucla de reîncercare pe `refreshing` din frontend, care arunca payload-ul salvat; acum analiza salvată se randează imediat la prima apăsare și se reîncarcă o dată în fundal. Dacă payload-ul lipsește, se construiește sincron din date salvate (inclusiv ClubElo din cache) și îmbogățirea rulează în fundal. ClubElo + istoricul se încălzesc în fundal după pornire, întârziat ca să nu concureze cu primele citiri; clientul HTTP al surselor gratuite e partajat (crearea contextului SSL per cerere bloca bucla câteva secunde).
- **Arhivă + performanță pe perioade**: fiecare intrare are etichetă de statut (Corect/Greșit/În așteptare, inclusiv variantele europene; statut lipsă = În așteptare). Statisticile pe perioade se precalculează în payload; dacă lipsește, se calculează imediat din datele salvate, fără mesaj de timeout când datele sunt afișate (frontend-ul nu mai reîncearcă pe payload ne-gol).
- **Teste**: `tests/test_completeness6105.py` (crest-uri reale servite, inițiale curate, H2H real cu bilanț, formă detaliată consistentă, procente cu eșantion, analiză instant cu ClubElo, etichete arhivă, statistici pe perioade din payload) plus regresia completă (13 fișiere), `py_compile` și verificare JS. Service worker `football-offline-v6105`, insignă AI 6.10.5.

# Actualizare 6.10.4 — Payload-uri precalculate, citiri instant, sigle cu datele

Repară ce a rămas live după 6.10.3 pe serverul gratuit Render (PostgreSQL). Fără push din această etapă, fără chei noi, fără ștergerea datelor/istoricului.

- **Arhitectură citiri**: payload-urile taburilor (Formă/H2H/Statistici & Live, Istoric ieri+azi, Analiză per meci de azi, Program, Estimări europene, Sigle echipe azi) se precalculează în fundal — la pornire, după „Actualizează”, periodic și la lipsă — și se salvează în tabela nouă `tab_payloads`. Endpoint-urile de citire servesc payload-ul salvat instant, fără interogări grele, fără validări care reconstruiesc datele și fără apeluri externe la cerere. Construcția pune întâi payload-ul din date salvate, apoi îmbogățirea externă opțională, în același job de fundal deduplicat.
- **Cauze concrete reparate**: validarea contextului reconstruia tot contextul salvat la fiecare citire (scanare rezultate 220 zile + normalizare nume per meci); rezultatele salvate se rescana/re-parsau la fiecare context/analiză (acum cache în memorie + index pe echipă construit o dată); siglele se rezolvau la cerere cu până la ~6 căutări secvențiale per echipă.
- **Data veche nu mai blochează**: frontend-ul nu mai aruncă „Data serverului nu corespunde zilei curente”; datele salvate din altă zi se randează cu notă clară și se reîmprospătează în fundal (bilet, pronosticuri, program, euro, știri, clasament, context). Estimările europene/programul păstrează datele afișate și reîncearcă automat, fără mesaj de timeout ca stare finală.
- **Sigle**: profilele echipelor de azi vin odată cu datele taburilor (`profiles`/`badges` în payload, ingerate central în frontend), fără cereri separate care timeoutează. Căutare cu numele canonic întâi (Barcelona, Racing Santander), maximum 3 variante + o reîncercare la eroare de rețea, potrivire strictă pe numele complet (Barcelona SC nu se mai potrivește cu FC Barcelona), URL-uri badge `http` de pe gazde thesportsdb.com ridicate la `https`, cheie de cache nouă (`thesportsdb-profile-v4`). Când sigla chiar lipsește, se afișează inițiale colorate curate, niciodată spațiu gol.
- **Teste**: `tests/test_precompute6104.py` (precalculare cu surse căzute, payload-uri în DB, citiri instant context/analiză/istoric/euro/program/sigle, istoric ieri/azi, inițiale, sigle Barcelona/Racing din răspunsuri plauzibile, frontend fără blocare pe dată) plus regresia completă, `py_compile` și verificare JS. Service worker `football-offline-v6104`, insignă AI 6.10.4.

# Actualizare 6.10.3 — Prima actualizare reușește, taburi cu date salvate, sigle complete

Repară ce a rămas live după 6.10.2 pe serverul gratuit Render. Fără push din această etapă, fără chei noi, fără ștergerea datelor/istoricului.

- **Prima apăsare „Actualizează”**: când pronosticurile și biletul zilei există deja, etapa estimărilor suplimentare este opțională și strict bugetată (max. 4 competiții / 12 meciuri / ~50 secunde, timeout-uri de 4 secunde pe istoric). Restul se amână cu mesaj clar, iar actualizarea se încheie „gata cu amânări”, nu eșec. Chiar dacă deadline-ul total e depășit, cu datele esențiale publicate rezultatul este succes parțial, nu eroare. Polling-ul frontend rămâne tolerant la întreruperi de conexiune.
- **Formă echipe / H2H / Statistici & Live**: datele se construiesc imediat din rezultate finale salvate (`saved_matches`) și din analiza salvată la publicare (formă, medii, bilanț), cu sursa marcată. Sursa externă lentă/căzută nu mai lasă doar titluri + „Serverul nu a răspuns la timp”; răspunsurile doar-cu-titluri sunt respinse la validare când există date salvate.
- **Analiză avansată**: pentru orice meci din program arată probabilitățile salvate, analiza salvată (ELO local, formă, medii), forma din rezultate salvate, ClubElo din cache și siglele din cache, cu surse marcate. „Indisponibil” rămâne doar pe câmpul lipsă (stadion/arbitru/formații), nu analiză goală; textul „Furnizor neconfigurat” a fost înlocuit cu explicația datelor salvate + surse gratuite.
- **Sigle**: căutare explicită Barcelona/Barca și Racing Santander/Real Racing Club, cheie de cache nouă (`thesportsdb-profile-v3`) care ocolește negativele vechi, negativ scurt (6 ore) doar când sursa răspunde cu echipe reale, răspunsul gol nu mai otrăvește sigla. Sigle adăugate în Clasament (rânduri), Program (acasă), H2H/Formă (meciuri și antete comparative), Analiză avansată (titlu), pe lângă Pronosticuri/Bilet/Istoric/Arhivă/Știri. Hidratarea reîncearcă mărginit când sigla lipsește, fără blocarea paginii.
- **Prima încărcare după reîncărcare**: sănătate/bilet/pronosticuri cu reîncercări mai puternice și reîncercare automată după 6 secunde, cu mesaj „se încarcă; se reîncearcă automat”, niciodată „Server indisponibil” ca stare finală. Insigna UI arată AI 6.10.3, consistent cu antetul. Eticheta „În așteptare” apare pe toate selecțiile pending, inclusiv variantele europene din Arhivă.
- **Teste**: `tests/test_regressions6103.py` (context salvat formă/H2H/statistici, analiză salvată, prima apăsare cu estimări lente = gata cu amânări, deadline cu esențial existent = succes parțial, sigle Racing + negativul gol nu otrăvește) plus regresia completă, `py_compile` și verificare JS. Service worker `football-offline-v6103`.

# Actualizare 6.10.2 — Actualizează rapid la repetare, taburi neblocate în timpul lui

Repară ce a rămas după 6.10.1 pe serverul gratuit: apăsarea „Actualizează” depășea 6 minute, iar în timpul ei taburile Știri/Clasament/Formă/H2H/Statistici & Live/Analiză avansată dădeau timeout și siglele lipseau în majoritatea taburilor. Nu se șterge nimic, fără chei sau setări noi.

- **Cauza principală**: fiecare apăsare reanaliza toate meciurile nepublicate (istoric competiție + fit de model + istoric echipe + vreme, secvențial per competiție/meci), deși pronosticurile, biletul și estimările europene ale zilei erau deja publicate; la final cotele și biletul se colectau încă o dată. În paralel, validările de cache și interogările sincrone ale producătorilor rulau pe bucla de evenimente și blocau citirile, iar producătorii de tab așteptau în coadă unul după altul (un singur job greu) și în spatele refresh-ului.
- **Repetarea sare munca deja făcută**: meciurile deja publicate azi și cele deja analizate azi (marcaj persistent 2 ore; erorile de furnizor nu se marchează, se reîncearcă) nu se recalculează; generarea europeană se sare dacă estimările europene și biletul zilei există deja; cotele+biletul nu se mai colectează duplicat după un refresh reușit. O apăsare repetată în aceeași zi rămâne verificare ușoară: program, decontare, cote, bilet.
- **Deadline total 150 de secunde** (de la 6 minute), cu buget intern: pașii opționali (european, istoric echipe, vreme — cache-uită per stadion) sunt abandonați la timp, competițiile se procesează în ordinea startului cel mai apropiat, cu plafon de 16 competiții / 60 de meciuri per actualizare; restul se amână cu mesaj clar, starea finală rămâne garantată.
- **Taburile răspund în timpul refresh-ului**: în timpul actualizării, răspunsul vine imediat din cache/date salvate (fără așteptarea producătorului), validările cu interogări DB rulează în thread, producătorii de tab rulează 3 în paralel, iar siglele sunt „light” și nu așteaptă nici refresh-ul, nici coada grea. Clasamentul are acum fallback din meciurile salvate (nu placeholder gol), iar lista de meciuri din Analiză avansată vine din programul salvat fără să aștepte cota API.
- **Sigle peste tot**: hidratare adăugată în Știri, Clasament, Formă/H2H/Statistici & Live (titluri și echipe) și Arhivă completă; căutarea TheSportsDB încearcă și numele canonic indexat de furnizor (Barcelona, Real Betis, Racing Santander pentru denumirile legale complete din program), cu aliasuri noi; profilul expirat din cache se servește în continuare la buget epuizat.
- Service worker nou: `football-offline-v6102`.

# Actualizare 6.10.1 — placeholder-urile goale nu mai acoperă datele salvate

- Biletul zilei: fallback-ul citește biletul salvat din baza de date în forma completă (inclusiv `summary` WON/LOST/PENDING); frontend-ul e defensiv (valori implicite 0) și păstrează biletul afișat la reîmprospătare. Starea revizuirii e mereu explicită: revizuit cu motiv sau nerevizuit cu motiv.
- Calibrarea istorică football-data.co.uk: un calcul eșuat/gol nu se mai cache-uiește ca rezultat 0; placeholder-ul arată „se calculează” cu reîncercare automată, iar ultimul rezultat bun rămâne afișat.
- Istoric, statistici, pronosticuri azi, arhivă, știri și Statistici & Live: cache-ul incomplet/gol este respins când baza de date are date salvate, iar fallback-ul servește datele salvate corect, niciodată zero-uri la eroare.
- Sigle TheSportsDB: eroarea de rețea nu se mai cache-uiește negativ, se încearcă variantele fără sufix FC/CF/SC, iar frontend-ul reîncearcă hidratarea în loc să marcheze definitiv echipele fără siglă.

# Actualizare 6.10.0 — performanță: fiecare tab răspunde rapid din date salvate

Repară timeout-urile și erorile 502 raportate live în aproape toate taburile (Program, Istoric, Știri, Clasament, Formă, H2H, Statistici & Live, Analiză avansată, Arhivă) pe serverul gratuit. Nu se șterge nimic, nu sunt necesare chei sau setări noi.

- **Cauzele găsite, pe taburi**: Programul aștepta secvențial football-data + API-Football + PitchAPI (timeout-uri de 25s/25s/12s) și rate-limiter-ele dormeau până la 61s ținând lock-uri globale; Știrile/Clasamentul/Contextul/Arhiva aveau lock-uri serializatoare (un tab lent bloca pe ceilalți) și apeluri secvențiale per competiție/meci; PitchAPI serializa toate cererile sub un singur lock; Istoricul/statisticile/calibrarea calculau sincron pe bucla de evenimente sau în threadpool fără cache; Analiza avansată înlănțuia multe apeluri externe; biletul/pronosticurile așteptau adnotările 10s+10s; health interoga baza de date la fiecare apel; refresh-ul nu avea deadline total, deci starea „în curs” putea rămâne mult timp.
- **Stale-while-revalidate pentru fiecare tab**: răspunsul vine imediat din cache (memorie + baza de date, deci supraviețuiește repornirii Render), iar reîmprospătarea rulează în fundal, deduplicată, **un singur job greu odată**; la prima deschidere fără cache se așteaptă maximum 3 secunde, apoi se afișează datele salvate cu mesaj clar și pagina reîncarcă automat o dată. O sursă lentă sau căzută nu mai produce timeout de pagină sau 502 — degradează cu mesaj și date salvate.
- **Timeout-uri externe scurte**: 6 secunde pentru sursele HTTP (football-data, API-Football, PitchAPI, știri, vreme, surse gratuite), 8 secunde pentru cote; sursele programului se cheamă în paralel cu deadline de 9 secunde; clasamentele, contextul per meci (maxim 4 odată), istoricele echipelor și contextul gratuit (ClubElo/Highlightly/sigle) rulează în paralel; rate-limiter-ele nu mai dorm ținând lock-ul.
- **Refresh cu deadline total de 6 minute** și pași cu timeout-uri proprii: starea finală este garantată (`done` sau `error` cu motiv), lock-ul se eliberează întotdeauna, iar după refresh taburile servesc instant datele salvate și se reîmprospătează în fundal.
- **Arhiva** rămâne paginată (maximum 100 pe pagină în interfață); exporturile și copia de siguranță rulează în thread cu deadline și eroare clară la depășire, fără trunchierea datelor. Health răspunde din cache de 10 secunde.
- Frontend: timeout-uri mai scurte (15s/12s), reîncercare automată o dată când serverul anunță `refreshing`, mesaj vizibil când se afișează date salvate. Service worker nou: `football-offline-v6100`.

# Actualizare 6.9.0 — buton „Actualizează” fiabil și istoric rapid, fără timeout

Repară problemele raportate live: apăsarea „Actualizează” depășea timpul de răspuns, serverul devenea temporar indisponibil, iar istoricul de azi afișa „Rezultate indisponibile / Serverul nu a răspuns la timp”. Nu se șterge nimic din istoric și nu sunt necesare setări sau chei noi.

- **Cauzele găsite**: (1) munca grea sincronă din actualizare (fit de model, salvare analize/pronosticuri, publicare bilet, cache-uri DB) rula pe bucla de evenimente și bloca health/istoric/bilet; (2) istoricul aștepta sursele externe și evaluarea (până la ~25s+) înainte să răspundă; (3) starea actualizării nu era explicită, iar polling-ul frontend renunța după 3 erori de conexiune.
- **Butonul Actualizează funcționează de fiecare dată**: pornirea răspunde imediat cu stare explicită (`running` / `done` / `error` cu motiv / `cached` cu timpul de așteptare al protecției API), apăsările repetate întorc aceeași stare și același job (fără dublă pornire), frontend-ul urmărește starea prin polling tolerant la întreruperi temporare și **recuperează automat starea după reîncărcarea paginii** dacă actualizarea încă rulează. La eroare se afișează motivul și datele salvate rămân vizibile; reîncercarea este sigură.
- **Serverul rămâne responsive în timpul actualizării**: calculele grele și scrierile DB din refresh rulează în thread-uri separate, cu cedarea buclei între competiții; health, istoricul și biletul răspund în paralel. Colectarea cotelor și evaluarea au timeout-uri proprii, ca actualizarea să se încheie mereu cu un rezultat sau o eroare clară.
- **Istoricul se încarcă rapid și sigur**: `/api/history/results` răspunde imediat din datele salvate (citire DB în thread), iar sursele externe + evaluarea rezultatelor rulează în fundal, deduplicate; pagina reîncarcă datele salvate de câteva ori ca să prindă evaluarea. Dacă o sursă externă pică sau e lentă, istoricul salvat tot se afișează, cu avertisment — niciodată pagină goală. Același principiu la bilet/pronosticuri: evaluarea și adnotările (echipe de start, vreme) nu mai blochează răspunsul.
- **Statisticile** își păstrează datele afișate la o eroare temporară de rețea, în loc să fie înlocuite cu un mesaj de eroare.
- Service worker nou: `football-offline-v690`.

# Actualizare 6.8.0 — vreme, oboseală, arbitru, viteză, sigle/culori, copie de siguranță

Totul gratuit, fără chei noi. Semnalele se aplică și meciurilor de astăzi: pentru selecțiile de azi neîncepute din bilet și pronosticuri, riscul se calculează la deschidere/actualizare, fără rescrierea selecțiilor după start și fără ștergerea istoricului. Revizuirea biletului rămâne regula din 6.6.0 (o singură dată, înainte de primul start, doar dacă e clar mai bun).

- **Vremea la stadion (Open-Meteo, gratuit, fără cheie)**: precipitații, probabilitate de precipitații, vânt, rafale și temperatură la ora meciului, afișate lângă selecțiile de azi cu nivel de risc pentru piețele de goluri (Over/BTTS/marchează) și ajustare mică documentată în scorul de selecție (ploaie/vânt puternic: −1,2 pp; moderat: −0,6 pp; Under pe vreme grea: +0,4 pp). Locația vine doar din surse sigure: coordonate verificate ale stadionului, coordonate ale meciului sau localitatea stadionului echipei gazdă (TheSportsDB) geocodată prin Open-Meteo cu potrivire exactă de nume. Fără locație sigură nu se afișează vreme — nu ghicim orașul. Cache: prognoză 1 oră, geocodare/profil 30 de zile, meciuri distincte verificate în paralel.
- **Oboseala echipelor**: zile de odihnă de la ultimul meci și meciuri în ultimele 7 zile (plus 14 zile, existent), din analiza salvată, afișate lângă selecțiile de azi și ca semnal de prudență în scorul de selecție (repaus sub 3 zile sau 3+ meciuri în 7 zile: penalizare plafonată la 1 pp, doar pe echipa relevantă). Fără date = fără penalizare, nu se inventează.
- **Arbitrul**: numele se afișează când o sursă îl dă (PitchAPI/API-Football/Highlightly). **Statisticile arbitrului (cartonașe/penalty-uri) nu sunt disponibile în sursele gratuite conectate**; afișarea este defensivă — tendința apare doar dacă un payload conține cifre cu eșantion, altfel scrie clar că lipsesc. Nu se inventează tendințe.
- **Viteză**: calibrarea istorică football-data.co.uk descarcă CSV-urile în paralel și folosește stale-while-revalidate (răspuns imediat din cache expirat + reîmprospătare în fundal, fără timeout la prima deschidere după expirare); statisticile pe perioade au cache de 5 minute invalidat automat la schimbarea numărului de pronosticuri/bilete; siglele/profilele se cer în paralel cu cache lung și antet HTTP de cache; vremea și echipele de start se verifică pe meciuri distincte, cu dedupe și cache.
- **Sigle și culori de echipă**: profil TheSportsDB (siglă + culorile echipei ca punct bicolor validat hex) lângă bilet, variante, pronosticuri, program, Europa, istoric și ClubElo, unde există date. **Mod întunecat mai bun pe mobil**: contrast mai bun, navigare glisantă orizontal, ținte tactile de minimum 44px, font 16px în câmpuri (fără zoom automat), culoarea barei de stare urmează tema. Tema existentă și comutatorul rămân.
- **Copie de siguranță a istoricului**: `GET /api/history/backup.json` — export complet descărcabil (pronosticuri, estimări europene, bilete cu selecții și revizuiri), cu numărători, checksum SHA-256 și instrucțiuni de restaurare în fișier; link în secțiunea Istoric, lângă CSV. Fără parole, chei API sau cache. Programarea săptămânală a copiei se face separat.
- Service worker nou: `football-offline-v680`. Nu necesită setări noi.

# Actualizare 6.7.0 — verificare echipe de start înainte de meci + cotă de închidere și CLV

- **Risc din echipele de start (Highlightly, gratuit)**: pentru selecțiile biletului zilei și pronosticurile zilei, în ultimele **90 de minute** înainte de start, aplicația verifică echipele de start publicate și accidentările raportate de Highlightly și marchează fiecare selecție cu nivel de risc (**scăzut / mediu / ridicat / necunoscut / verificare în așteptare**) plus motiv în română, afișat lângă selecție și lângă pronostic. Accidentările contează doar pentru echipa relevantă selecției (ex. la „gazdele marchează” contează absențele gazdelor). **Selecțiile nu se schimbă după publicare** și nu se inventează absențe: fără date despre lotul obișnuit nu afirmăm cine lipsește din primul 11, semnalul este echipe publicate/nepublicate + accidentări raportate explicit. Apelurile rămân în bugetul local existent de **60 cereri/zi** (plan gratuit 100/zi), cu cache: meciuri distincte o singură dată, echipe publicate cache lung, echipe nepublicate re-verificate peste 10 minute. În afara ferestrei de 90 de minute și fără cheie nu se face niciun apel; degradare grațioasă.
- **Cotă de închidere + CLV**: cota reală de la publicare (`first_odds`) se compară cu ultima cotă reală observată înainte de start, înghețată ca **cotă de închidere** la începerea meciului (per selecție: meciurile neîncepute continuă să primească cote reale chiar dacă altele din bilet au început). **CLV = cota de la publicare / cota de închidere − 1**; pozitiv înseamnă că am prins o cotă mai bună decât cea de la start (am bătut piața). Înainte de start CLV-ul este marcat **provizoriu**. În Istoric, secțiunea de performanță arată agregatul pe 90 de zile: câte selecții au bătut cota de închidere, rata, CLV mediu și median. **Selecțiile estimative, fără cotă reală, sunt excluse** — nu se inventează CLV din cota teoretică. Exportul CSV include coloanele `closing_odds`, `clv_percent`, `beat_closing`.
- Istoricul și selecțiile publicate nu se rescriu; se adaugă doar marcaje de risc și, după start, cota de închidere înghețată. Service worker nou: `football-offline-v670`. Nu necesită setări noi (folosește cheia Highlightly existentă).

# Actualizare 6.6.0 — pronosticuri mai exacte: calibrare prudentă, bilet mai strict, revizuire unică înainte de start

- **Calibrare măsurată, nu ghicită**: istoricul publicat arată optimism sub 85% (sub 80%: reușită 69,1% față de probabilitate medie 73,0%, n=152; 80–85%: 78,9% față de 82,5%, n=38). Probabilitatea afișată și folosită la selecție este acum calibrată prin shrinkage spre reușita observată (pondere n/(n+60)), asimetric: nu depășește niciodată nominalul și are plafon 98,5%. Exemple: 73% → 70,2%, 82,5% → 81,1%, 98,7% → 97,6%. Probabilitatea brută salvată nu se rescrie; istoricul rămâne intact.
- **Bilet zilnic mai strict**: praguri pe probabilitate calibrată ≥82% și stress calibrat ≥76% (înainte 80%/74% pe nominal), cu podea dură chiar dacă mediul are valorile vechi. Rang după scor compozit: 65% calibrat + 35% stress calibrat + siguranță piață (Over 1.5 / marchează preferate la egalitate) + ajustare mică ClubElo din cache (±0,8 pp) + valoare față de cota reală (±1 pp) − prudență Highlightly la accidentări/echipe de start lipsă. Meciuri distincte obligatoriu, penalizări ușoare pentru aceeași competiție/piață.
- **Revizuire transparentă a biletului de azi**: o singură dată, doar înainte de primul start și doar dacă noul set are probabilitate combinată calibrată cu cel puțin 1,5 pp mai mare. Selecțiile originale rămân în `revision.original_selections` cu `revised_at` și motiv (audit); după start sau după revizuire nu se mai schimbă nimic. Dacă selecțiile actuale rămân cele mai bune, biletul nu se atinge.
- **Afișare**: probabilitate calibrată + nominal, minim advers calibrat, motive scurte per selecție („De ce: …”), probabilitate combinată calibrată a biletului/variantelor și avertisment clar că pierderile nu pot fi eliminate. Cota teoretică și valoarea se calculează din probabilitatea calibrată.
- **Backtest praguri**: `/api/history/backtest` include acum `threshold_backtest` pe football-data.co.uk (selecții istorice după probabilitatea implicită din cotele de închidere, praguri 70/75/80/82/85%), separat de istoricul real.
- Fără promisiuni: chiar și 5 selecții de 90% dau ~59% combinat. Scopul e mai puține pierderi prin selecție mai strictă și probabilități oneste, nu zero pierderi. Service worker nou: `football-offline-v660`. Nu necesită setări noi.

# Actualizare 6.5.0 — patru surse gratuite noi: Highlightly, ClubElo, football-data.co.uk, TheSportsDB

Totul rămâne gratuit, fără card. Istoricul, biletul zilei cu 5 selecții, cotele The Odds API și statisticile/calibrarea/CSV existente nu se schimbă; sursele noi adaugă doar context și o evaluare de rezervă.

- **Highlightly** (plan gratuit: 100 cereri/zi, fără card): echipe de start și accidentări în analiza meciului (marcate cu sursa, când furnizorul le publică — echipele de start apar de regulă cu ~40 de minute înainte de start) și rezultate/scoruri ca **sursă de rezervă** pentru evaluarea pronosticurilor/biletului rămas în așteptare, când PitchAPI/football-data/API-Football nu dau scorul. Potrivire strictă (echipe + ora de start ±2h, fără asocieri ambigue); se evaluează doar meciuri încheiate în timpul regulamentar, publicate înainte de start. Buget local: maximum **60 cereri/zi**, cache 15 minute pentru meciuri/echipe, doar pentru meciurile de azi/bilet. Fără cheie, totul funcționează ca înainte.
- **ClubElo** (gratuit, fără cheie, CSV `api.clubelo.com`): rating Elo per echipă, afișat în analiza meciului (gazde/oaspeți + diferență), cache zilnic. Este doar semnal de context documentat: **nu schimbă pragurile modelului și nu rescrie pronosticuri salvate**. Dacă sursa pică, se folosește ultimul snapshot disponibil (până la 7 zile) sau se ascunde blocul.
- **football-data.co.uk** (CSV gratuite rezultate + cote istorice): secțiune nouă în Istoric, „Calibrare istorică”, cu frecvența istorică a piețelor modelului (Over 1.5/2.5, Under 2.5/3.5, BTTS, gazdele/oaspeții marchează, 1/X/2) pe ultimele 3 sezoane din 11 ligi europene mari, rata de câștig a favoritului cotelor de închidere și scor Brier față de cotele medii de închidere unde coloanele există. Endpoint: `GET /api/history/backtest`, cache săptămânal. Este **clar separat de istoricul real** al pronosticurilor și nu se amestecă cu statisticile live.
- **TheSportsDB** (gratuit): sigle de echipă lângă meciuri, pronosticuri și bilet, cu cache de 30 de zile și fallback elegant fără siglă. Endpoint: `GET /api/badges?teams=...`. Se folosește cheia publică gratuită sau `THESPORTSDB_API_KEY` din mediu, dacă există; buget local maximum 300 cereri/zi (mult sub limita de ~30/minut, datorită cache-ului).
- `/api/health` arată sursele configurate (`highlightly_configured`, `clubelo_configured`, `football_data_co_uk_configured`, `thesportsdb_configured`) și consumul zilnic Highlightly/TheSportsDB. Service worker nou: `football-offline-v650`.

## Setări gratuite 6.5.0 (o singură dată)

1. **Highlightly**: creează cont gratuit pe highlightly.net (fără card), copiază cheia API și adaug-o în Render → serviciul `pronosticuri-alin` → Environment ca `HIGHLIGHTLY_API_KEY`. Nu pune cheia în GitHub și nu o trimite în chat.
2. **ClubElo** și **football-data.co.uk**: nicio setare, nu cer cheie.
3. **TheSportsDB**: nicio setare obligatorie (cheie publică gratuită). Opțional, cont gratuit pe thesportsdb.com și variabila `THESPORTSDB_API_KEY` în Render pentru limite mai mari.
4. Save → redeploy. Verifică `/api/health`: versiunea `6.5.0` și sursele configurate.

# Actualizare 6.4.2 — piețe suplimentare The Odds API din regiunea UK

- Piețele „marchează” (team totals) se cer acum de la operatorii UK, în ambele variante (alternate_team_totals + team_totals), cu buget maxim 14 credite/zi din planul gratuit de 500/lună. Nota de cote arată câte selecții ale biletului au cotă reală.

# Actualizare 6.4.1 — cote reale și de la operatori diferiți

- Dacă niciun operator nu acoperă toate selecțiile biletului, se atașează cea mai bună cotă reală per selecție, cu operatorul afișat la fiecare selecție; produsul cotelor reale se afișează marcat „operatori diferiți”. Cotele reale parțiale se atașează unde există. Istoricul și selecțiile nu se schimbă.

# Actualizare 6.4.0 — cote reale gratuite prin The Odds API

- **Sursă alternativă de cote reale**: dacă API-Football nu dă cote (ex. cont suspendat din cauza IP-ului partajat de pe Render), aplicația colectează cote reale de la **The Odds API** (plan gratuit: 500 credite/lună, fără card), pentru selecțiile biletului zilei, de la același operator pentru tot biletul. API-Football rămâne sursa primară când funcționează; The Odds API completează. În interfață se vede sursa cotei lângă operator, iar `/api/health` arată `odds_api_configured`.
- **Economie de credite**: costul furnizorului este piețe × regiuni per apel. Aplicația folosește regiunea `eu`, bulk per ligă (`h2h`/`totals`) doar pentru ligile selecțiilor, piețe suplimentare (`btts`, `alternate_team_totals` pentru „gazdele/oaspeții marchează”) doar per meci de pe biletul salvat, maximum 5 meciuri, o colectare la cel mult 3 ore și un **buget local de maximum 10 credite/zi**. Tipic: bilet cu 5 selecții „marchează” în 3 ligi = 3 credite bulk + 5 evenimente = **8 credite în primul ciclu**, apoi doar restul bugetului zilnic; aproximativ 240–300 credite/lună, sub planul gratuit.
- **Piețe acoperite**: 1/X/2, Peste/Sub 1.5/2.5/3.5 (liniile din model), Ambele marchează Da/Nu, Gazdele/Oaspeții marchează (peste 0.5). Șansa dublă (1X/X2/12) nu are piață echivalentă sigură la acest furnizor și rămâne fără cotă de aici. Ligi mapate: Premier League, Championship, cupele Angliei, La Liga, Segunda, Serie A/B, Bundesliga 1/2, Ligue 1/2, Eredivisie, Primeira Liga, Süper Lig, Belgia, Scoția, Austria, Elveția, Grecia, Danemarca, Norvegia, Suedia, Polonia, România Liga 1, Champions/Europa/Conference League, MLS, Liga MX, Argentina, Libertadores, Cupa Mondială. Potrivirea meciurilor este strictă (echipe + ora de start, fără asocieri ambigue); dacă numele echipelor diferă mult între surse, cota nu se atașează — nu se inventează cote.
- **Bilet deja publicat**: cota reală se atașează chiar dacă e sub pragul de publicare de 1,40 (de exemplu „marchează” ~1,10), ca să vezi prețul real și valoarea estimată. Pragul rămâne la alegerea inițială a unui bilet cu cote reale.

## Setare gratuită The Odds API (o singură dată)
1. Creează cont gratuit pe the-odds-api.com (planul gratuit nu cere card) și copiază cheia API primită.
2. În Render → serviciul `pronosticuri-alin` → Environment adaugă variabila `ODDS_API_KEY` cu cheia copiată. Nu pune cheia în GitHub și nu o trimite în chat.
3. Save → redeploy. Verifică `/api/health`: versiunea `6.4.0` și `odds_api_configured: true`.
4. Apasă Actualizează înainte de startul meciurilor; la Biletul zilei apare nota cu sursa cotelor și creditele folosite.

# Actualizare 6.3.1 — biletul zilei cu 5 selecții

- Biletul zilei are maximum **5 selecții** (înainte 4), cu aceleași praguri de eligibilitate. Dacă biletul de azi a fost publicat cu mai puține selecții și niciun meci nu a început, se completează automat cu următoarea selecție eligibilă, fără a schimba selecțiile existente. Varianta „Cotă mare” are 5 selecții.

# Actualizare 6.3.0 — îmbunătățiri gratuite: statistici, valoare, variante, export, PWA, automatizare

Totul este gratuit, fără planuri plătite și fără migrări distructive. Istoricul, pronosticurile și biletele existente rămân neschimbate; se adaugă doar o tabelă mică `notification_log` pentru alertele Telegram opționale.

## Ce este nou
- **Performanță pe perioade** în Istoric și Rezultate: ultimele 7 / 30 / 90 de zile, pronosticuri câștigate / pierdute / în așteptare și rată de reușită, pe tip de pronostic și pe competiție, plus bilete câștigate / pierdute / în așteptare. Endpoint nou: `GET /api/history/stats`.
- **Calibrare descriptivă**: intervale de probabilitate (<80%, 80–85%, 85–90%, 90–95%, 95%+) cu număr de pronosticuri evaluate, probabilitate medie, reușită reală și diferența. Nu se ajustează automat pragurile modelului.
- **Valoare față de cota reală**: când există cotă reală de la operator, fiecare selecție arată cota teoretică (1/probabilitate) și valoarea estimată `probabilitate × cotă − 1`, în procente. Fără cotă reală, biletul rămâne marcat estimativ; cota teoretică nu este o ofertă a unui operator și valoarea estimată nu garantează profit.
- **Mișcarea cotelor**: se păstrează prima cotă reală observată și ultima cotă înainte de start (`first_odds` / `last_odds` în datele biletului); interfața arată mișcarea, de exemplu 1,55 → 1,48. Selecțiile biletului publicat nu se schimbă.
- **Variante de bilet**: Sigur (2 selecții), Echilibrat (3) și Cotă mare (4), derivate transparent din selecțiile existente, ordonate după probabilitate, cu probabilitate totală estimată și cotă totală reală sau teoretică. Nu sunt bilete publicate separat și nu există bilet sigur.
- **Export CSV**: buton în Istoric și Rezultate sau direct `GET /api/history/export.csv` — pronosticuri și selecțiile biletelor, fără secrete. Util ca copie de siguranță gratuită.
- **Telefon / PWA**: manifest `manifest.webmanifest`, buton „Instalează aplicația” când browserul îl oferă, căutare după echipă și filtru de competiție în Program (pronosticurile aveau deja căutare + filtru), temă întunecat/luminos salvată local.
- **Context PitchAPI**: la estimările europene se afișează ratele de goluri estimate de model și eșantionul istoric per echipă, din datele deja salvate, fără apeluri suplimentare.
- **Automatizare gratuită GitHub Actions**: `.github/workflows/wake-refresh.yml` trezește serviciul și pornește actualizarea dimineața (~07:30/08:30 ora României) și seara (~20:30/21:30), ca biletul să se publice și rezultatele să se închidă chiar dacă nu deschizi site-ul. `POST /api/refresh/start` este public în cod, cu limită de o pornire la 5 minute, deci nu trebuie niciun secret. Opțional, secretul GitHub `REFRESH_TOKEN` egal cu `ADMIN_TOKEN` din Render pornește actualizarea ca administrator.
- **Alerte Telegram opționale, dezactivate implicit**: dacă setezi în Render `TELEGRAM_BOT_TOKEN` și `TELEGRAM_CHAT_ID`, primești un mesaj la publicarea biletului zilei și unul la închiderea lui (câștigat/pierdut), o singură dată per eveniment. Fără aceste variabile nu se trimite nimic.

## Instalare
1. Exportă istoricul existent (CSV din Istoric sau JSON din Arhivă completă) înainte de deploy. Păstrează serviciul Render `pronosticuri-alin`, `DATABASE_URL` PostgreSQL și cheile API existente. Nu șterge tabele.
2. Înlocuiește în GitHub fișierele schimbate, păstrând căile: `app.py`, `ticket_odds.py`, `static/index.html`, `static/sw.js`, `static/manifest.json`, `static/manifest.webmanifest` (fișier nou), `.github/workflows/wake-refresh.yml` (fișier nou), `README.md`, `ACTUALIZARE.md`.
3. Commit changes → în Render: Manual Deploy → Deploy latest commit (sau așteaptă auto-deploy-ul).
4. După deploy, deschide `/api/health`: versiunea trebuie să fie `6.3.0` și `db` trebuie să rămână `postgresql`.
5. În aplicație apasă Ctrl+F5, apoi Actualizează **înainte de startul meciurilor**. Verifică Istoric și Rezultate → Performanță pe perioade și descarcă o dată exportul CSV, ca test de backup.

## Setare opțională Telegram (gratuit)
1. În Telegram, vorbește cu `@BotFather`, creează un bot cu `/newbot` și copiază tokenul primit. Nu-l pune în GitHub și nu-l trimite în chat.
2. Trimite un mesaj botului tău, apoi află `chat_id`-ul (de exemplu prin `https://api.telegram.org/bot<TOKEN>/getUpdates` în browserul tău).
3. În Render → serviciul `pronosticuri-alin` → Environment adaugă `TELEGRAM_BOT_TOKEN` și `TELEGRAM_CHAT_ID`, apoi Save / redeploy.
4. La următorul bilet publicat primești mesajul de publicare; la închidere primești rezultatul. Biletele vechi nu se anunță retroactiv.

## Setare opțională GitHub Actions
Workflow-ul pornește singur după ce fișierul ajunge pe branch-ul principal, dacă Actions este activat în repository. Pentru pornire ca administrator: GitHub → Settings → Secrets and variables → Actions → New repository secret, nume `REFRESH_TOKEN`, valoare egală cu `ADMIN_TOKEN` din Render. Fără acest secret, actualizarea pornește public, cu limita de 5 minute din cod.

---

# Actualizare 6.2.3 — istoricul biletelor și pronosticurilor se salvează

## Ce s-a reparat
- Biletul zilei se salvează în istoric chiar și fără cote reale de la un operator. Este marcat clar **BILET ESTIMATIV SALVAT ÎN ISTORIC (fără cotă reală confirmată)**; cota teoretică 1/probabilitate nu este o ofertă a unui operator. Înainte, biletul estimativ era doar afișat și dispărea a doua zi.
- Dacă apar cote reale înainte de startul meciurilor, ele se adaugă aceluiași bilet salvat, fără schimbarea selecțiilor.
- În secțiunea **Istoric și Rezultate**, pentru ziua aleasă (de exemplu Ieri) se afișează acum și biletul acelei zile, cu starea CÂȘTIGAT / PIERDUT / ÎN AȘTEPTARE, plus numărul de pronosticuri corecte, greșite și neevaluate, inclusiv variantele europene.
- La deschiderea istoricului sau a biletului se reîncearcă evaluarea rezultatelor rămase în așteptare (cel mult o dată la 5 minute), ca istoricul de ieri să nu rămână neevaluat dacă serviciul a dormit.
- Istoricul biletelor din pagina Pronosticuri este deschis implicit.

## Instalare
1. Exportă arhiva existentă din fila Arhivă completă înainte de deploy. Păstrează serviciul Render existent, `DATABASE_URL` și cheile API. Nu șterge tabele.
2. Înlocuiește în GitHub fișierele `app.py`, `ticket_odds.py`, `static/index.html`, `static/sw.js`, `README.md` și `ACTUALIZARE.md` cu cele din această arhivă, păstrând căile. Celelalte fișiere rămân neschimbate.
3. Commit changes → în Render: Manual Deploy → Deploy latest commit.
4. După deploy, deschide `/api/health`: versiunea trebuie să fie `6.2.3`. **Foarte important:** dacă `db` este `sqlite`, istoricul se poate pierde la repornirea Render Free; configurează `DATABASE_URL` PostgreSQL persistent și păstrează aceeași bază. Dacă `db` este `postgresql`, istoricul se păstrează de pe o zi pe alta.
5. În aplicație apasă Ctrl+F5, apoi Actualizează **înainte de startul meciurilor**. Biletul de azi se salvează atunci; mâine îl vezi în Istoric, la Ieri, cu rezultatul câștigat/pierdut.
6. Biletul estimativ de ieri, care nu a fost salvat de versiunea veche, nu poate fi recreat retroactiv după meciuri; repararea se aplică de la primul bilet publicat după deploy. Pronosticurile deja salvate în baza de date rămân în istoric și sunt evaluate în continuare.

---

# Actualizare 6.2.2 — praguri actualizate și maximum patru meciuri

- Biletul zilei: `TICKET_MIN_PROBABILITY=0.80`, `TICKET_MIN_STRESS=0.74`, `TICKET_MIN_ODDS=1.40` implicit. Setările deja existente în Render prevalează. Modelul principal și pronosticurile salvate nu se rescriu. Maximum patru meciuri, același operator pentru biletul publicat; eșantionul minim rămâne obligatoriu.
- Dacă nu există cote reale, biletul estimativ apare separat, fără publicare sau istoric de bilete. Cota teoretică 1/p nu este o cotă de piață și nu dovedește profitabilitate.
- Cotele API-Football se verifică etapizat, cu pauză de minimum cinci minute între verificări, până la opt meciuri per rundă; mesajul indică meciurile asociate, piețele cu cote și erorile. Verifică `ENABLE_API_FOOTBALL=1` și `API_FOOTBALL_KEY`. Disponibilitatea depinde de plan, sezon, piață și limită. Nu se inventează cote.
- Păstrează `DATABASE_URL` și exportă istoricul înainte de deploy. Nu trebuie să ștergi tabele sau să modifici cheile existente.

- Dacă ai setat anterior pragurile în Render, actualizează-le explicit la 0.80 / 0.74 / 1.40. Biletele deja publicate rămân neschimbate. Patru este o limită, nu o obligație; combinarea selecțiilor mărește riscul de pierdere. Pragul de 74% este o regulă experimentală de sensibilitate, nu o rată de succes validată.

## Note despre versiuni anterioare (istorice)

# Actualizare 6.2.0 — meniuri, context european și cote reale

## Instalare
1. Exportă arhiva existentă din fila Arhivă completă înainte de deploy. Păstrează serviciul Render existent, `DATABASE_URL` și cheile API.
2. Înlocuiește fișierele din GitHub cu cele din arhivă, inclusiv fișierele noi `euro_context.py` și `ticket_odds.py`, nu doar `app.py` și HTML. Nu încărca baze de date locale.
3. Pentru clasamentele oficiale europene și cotele reale, verifică în Render → Environment `API_FOOTBALL_KEY` și setează `ENABLE_API_FOOTBALL=1`. Accesul efectiv depinde de planul și sezonul disponibil prin API-Football. PitchAPI nu oferă cote.
4. Opțional: `TICKET_MIN_ODDS=1.30` (implicit 1,30; separatorul zecimal este punct). Nu este o garanție de profit. Pragurile modelului rămân 85% nominal și 80% în scenariile testate, fără ajustări artificiale.
5. Commit changes → Manual Deploy → Deploy latest commit. În aplicație Ctrl+F5 → Actualizează.

## Meniu și date
- Sunt eliminate exact cele două butoane de navigare Centru PitchAPI și Testare model. Endpointurile anterioare rămân disponibile pentru compatibilitate. Butoanele de analiză de lângă meciuri deschid direct fila Analiză avansată. Sunt acceptate ID-urile PitchAPI `m_...`.
- Forma echipelor, H2H, Statistici & Live și Știri includ acum și pronosticurile europene deja publicate, fără a le recalcula sau rescrie. Forma/H2H/statisticile comparative folosesc rezultatele disponibile ale cupelor europene din sezonul curent și precedent, anterior startului; nu pretind acoperire integrală a ligilor interne. Știrile rămân filtrate pentru surse românești; dacă o cerere este lentă, se returnează și rezultatele parțiale. Scorurile live pot întârzia.
- Clasamentul european este preluat din API-Football când este disponibil; în lipsa lui se afișează bilanțul real al rezultatelor PitchAPI din sezon (inclusiv calificări), fără poziție/puncte oficiale inventate. Clasamentele și statisticile pentru alte surse sunt păstrate.
- Statisticile istorice totale includ selecțiile 1X2 originale europene, nu toate variantele derivate retrospectiv. Arhiva și istoricul existent sunt păstrate. Maximum 5 variante pe meci, ordonate descrescător; modelul matematic nu este schimbat.

## Biletul zilei și cotele
- Doar cote zecimale reale de la API-Football; asociere strictă a meciului, pieței și operatorului. Se verifică maximum 8 meciuri prioritare la o colectare, cu limite de paginare, cache până la 3 ore și respingerea cotelor mai vechi de 6 ore. Acoperirea poate fi parțială și este indicată. Nu se transformă probabilitățile în cote de bookmaker fictive.
- Pentru biletele noi, minimum 1,30 pe selecție, configurabil; minimum 85% nominal și 80% în scenariile testate, criteriile de istoric rămân. Maximum două meciuri distincte, același operator, afișarea cotei individuale, operatorului, timestampului și produsului cotelor la publicare. Produsul nu confirmă disponibilitatea pariului combinat și nici profitabilitatea. Dacă lipsesc cotele reale sau selecțiile eligibile, nu se publică un bilet forțat. Alternativele sunt afișate separat. Biletele deja publicate nu sunt rescrise.
- Pentru biletele europene noi asociate prin API-Football, evaluarea pieței folosește scorul la 90 de minute din API-Football; rămân în așteptare dacă scorul nu poate fi confirmat. Migrarea creează o tabelă suplimentară de scoruri verificate, fără ștergeri. Estimările europene originale rămân evaluate după scorul furnizat de PitchAPI; acesta poate include prelungiri. Cotele mai mari nu fac o selecție mai sigură, iar probabilitățile nu sunt calibrate prospectiv pentru profit.

## Testare
23 teste Python (SQLite, răspunsuri simulate) și test Chromium al celor 10 file rămase, actualizării, navigării directe la analiza europeană, cotei și istoricului, plus verificare sintactică JavaScript. Nu s-au verificat API-urile live, abonamentul, PostgreSQL live sau randamentul real. Documentație: https://pitchapi.dev/docs și https://www.api-football.com/documentation-v3.

---

# Actualizare 6.1.9 — clasament unic, până la 5 variante și biletul zilei

## Instalare
Înlocuiește toate fișierele din repository-ul folosit de serviciul Render `pronosticuri-alin` (în special `app.py`, `euro_model.py`, `static/index.html`, `static/sw.js`). Înainte de deploy, descarcă exportul arhivei `/api/archive/export`. Nu schimba `DATABASE_URL`, cheile API sau serviciul Render. Commit changes → Manual Deploy → Deploy latest commit → Ctrl+F5 → Actualizează înainte de start. Nu există migrări distructive sau date de test în arhivă.

## Afișare
- Un singur clasament al meciurilor, după probabilitatea celei mai bine cotate variante, în ordine descrescătoare. În interiorul fiecărui meci: maximum cinci variante, tot descrescător; distribuția 1X2 pe trei coloane este context, nu trei selecții suplimentare. Bare de probabilitate, scor modal, dimensiunea eșantionului, versiunea și scorul final. Filtrele de campionat, model, căutare și favorite funcționează și pentru Europa. Statistici PitchAPI rămâne disponibil.
- EURO-1.2 adaugă șanse duble, peste 1,5 / 2,5, sub 2,5 / 3,5, BTTS da/nu și echipa marchează (acasă/deplasare), în funcție de probabilități. Prag de afișare 55% nominal; se păstrează o variantă per familie/direcție și maximum cinci, fără a umple artificial lista. Modelul selectiv 4.4.0 păstrează pragul de 85% nominal și 80% în scenariile testate, cu maximum cinci variante noi per meci, nu o obligație de a genera cinci. Parametrii modelului 4.4.0 rămân aceiași, dar politica de publicare are mai multe piețe; statisticile agregate includ selecții corelate din același meci.
- Probabilitățile sunt calculate din distribuția Poisson regularizată + Dixon–Coles. EURO-1.2 păstrează estimarea nominală, adaugă scenarii adverse cu ratele golurilor ±15%, precum și o fereastră recentă de 180 zile (timp de înjumătățire 45 zile, minimum 4 rezultate recente per echipă) când datele permit. Minimul scenariilor nu este interval de încredere și nu demonstrează calibrare. Nicio promisiune de acuratețe sau câștig. Loturi/accidentări și cote nu sunt integrate ca predictori validați.
- Estimările vechi nu sunt rescrise. Variantele istorice derivă din probabilitățile salvate, iar piețele marginale (sub 3,5 și echipă marchează) din ratele de goluri salvate, invariante la corecția Dixon–Coles; verificarea scenariilor vechi folosește și rho între -0,1 și +0,1. Aceste variante sunt detalii derivate, nu publicații retroactive distincte. Noile variante se salvează în payload înainte de start. În arhivă, evaluarea fiecărei variante se face după scorul final PitchAPI; în statistica primară rămâne selecția 1X2 originală. Nicio ștergere sau dublare de pronosticuri.

## Biletul zilei
- Include cel mult două meciuri distincte, din ambele modele. Doar meciuri viitoare, minimum 85% nominal și 80% în scenariile testate. Pentru Europa: minimum 100 rezultate în model și 8 per echipă, fără eșantion redus/referință neutră; pentru EURO-1.2 este obligatorie verificarea pe fereastra recentă. Pentru EURO-1.1 se poate verifica sensibilitatea ratelor originale, fără recalcularea pe date viitoare.
- Clasare după minimul scenariilor și apoi după probabilitate; la afișare, probabilitate descrescătoare. Biletul publicat rămâne neschimbat, chiar dacă ulterior apar meciuri noi. Dacă nu există selecții eligibile, se afișează separat maximum două alternative europene, fără a le prezenta ca bilet publicat. Nu se calculează o probabilitate comună garantată. PitchAPI folosește scorul final furnizat, care poate include prelungiri, spre deosebire de evaluarea la 90 minute a modelului selectiv.
- Evaluarea biletului folosește piața exactă aleasă (de exemplu sub 3,5 goluri), nu statusul selecției 1X2. Biletele vechi rămân neschimbate și se evaluează conform regulilor originale. Aceeași bază PostgreSQL păstrează istoricul.

## Verificări
19 teste Python (SQLite, date simulate), verificare JavaScript și test Chromium cu API simulat, inclusiv 36 estimări, maximum 5 variante, clasament, afișarea biletului, statut pe piață, protecția istoricului, redeschiderea DB și afișarea pe ecran mobil. Nu s-au verificat API-urile live, PostgreSQL live sau acuratețea statistică pe rezultate reale viitoare.

---

# Actualizare 6.1.8 — afișare pronosticuri europene și arhivă comună

Înlocuiește fișierele din repository-ul existent cu cele din arhivă (inclusiv `app.py`, `euro_model.py`, `static/index.html`, `static/sw.js`). Păstrează `DATABASE_URL`, `PITCHAPI_KEY` și celelalte variabile Render. Exportă istoricul înainte de deploy. Render → Manual Deploy → Deploy latest commit. După instalare, Ctrl+F5 și Actualizează înainte de start.

- Calculele europene se execută înaintea analizelor modelului selectiv. Interfața afișează estimările europene înaintea secțiunii 4.4.0, sub fiecare meci PitchAPI și pe parcursul actualizării. Afișează numărul estimărilor europene separat în starea conexiunii.
- EURO-1.1 folosește un model Poisson regularizat cu Dixon–Coles, bazat pe minimum 25 rezultate europene reale anterioare calculului. Cu sub 4 rezultate la una dintre echipe, estimarea este etichetată cu încredere redusă. Dacă o echipă nu are niciun rezultat, forța ei este neutră (referință statistică; nu informație specifică acelei echipe). Se afișează eșantionul pe echipe. Nu sunt estimări calibrate și nu există garanții. Când nu există 25 de rezultate valide, identificatori valizi sau meciul a început, nu se publică un pronostic inventat sau retroactiv. Motivele sunt afișate când sunt disponibile. Se încearcă sezonul implicit dacă istoricul explicit nu întoarce datele competiției.
- Estimările vechi EURO-1.0 rămân intacte, fără recalculare sau duplicate. Arhiva completă include ambele familii de modele, cu căutare, filtrare și paginare. Istoricul pe zile păstrează și pronosticurile europene dacă lipsește snapshot-ul meciului. Biletul zilei și statisticile modelului selectiv 4.4.0 rămân separate, cu criteriile existente. Nicio ștergere de date.
- Testare: 15 teste Python (SQLite, surse simulate), verificare sintactică JavaScript și test Chromium. Un test simulează 36 de meciuri cu date parțiale, verifică 36 estimări salvate și lipsa duplicatelor. Nu este o confirmare a celor 36 de meciuri reale: cheile, răspunsurile PitchAPI live și PostgreSQL live nu sunt disponibile pentru test. PostgreSQL este necesar pentru persistență pe Render Free; păstrează aceeași conexiune.

Diagnostic: `/api/euro/predictions` returnează estimările, `running` și `diagnostics` (motive, număr rezultate istorice și eventuale probleme surse). `/api/health` indică `saved_euro_predictions`. Datele API nu sunt chei secrete. Nu publica parolele sau tokenurile.

---

# Actualizare 6.1.7 — pronosticuri pentru cupele europene

Instalează toate fișierele din această versiune, inclusiv noul `euro_model.py`, în repository-ul existent. Păstrează `PITCHAPI_KEY` și `DATABASE_URL` din Render. Înainte de deploy, descarcă exportul istoricului dacă există date. Render → Manual Deploy → Deploy latest commit. După instalare, reîncarcă pagina (Ctrl+F5), apoi apasă Actualizează înaintea începerii meciurilor.

## EURO-1.0

Secțiune nouă pe pagina Pronosticuri, plus estimarea pe cardul meciului PitchAPI. Folosește rezultatele cupelor UEFA Champions League, Europa League și Conference League, sezonul curent și precedent, din endpointul PitchAPI `/leagues/{id}/matches`. Utilizează ID-uri furnizor, deduplicare și numai rezultate finalizate anterioare calculului. Model Poisson regularizat cu ajustare Dixon–Coles, minimum 4 rezultate per echipă și minimum 25 rezultate în total. Estimările 1X2, goluri și ambele marchează sunt experimentale, fără calibrare validată; scorul modal nu este o certitudine. Nu se aplică filtrul de 85%, nu se introduc în biletul selectiv și nu se schimbă modelul 4.4.0. Echipele fără istoric suficient nu primesc estimări inventate. Estimările sunt imutabile după publicare și nu sunt create după start.

Istoricul se salvează în tabela separată `euro_predictions` (migrare aditivă, fără ștergerea istoricului vechi). Istoric și Rezultate afișează selecțiile europene și evaluarea 1X2 după scorul final PitchAPI, care poate include prelungiri; nu se compară cu pronosticurile la 90 de minute ale modelului selectiv. Exportul JSON și backup-ul includ noile estimări. Arhiva și statisticile modelului selectiv rămân separate. PostgreSQL este necesar pentru persistență pe Render Free; nu schimba conexiunea existentă.

Documentație furnizor: https://pitchapi.dev/docs/leagues și https://pitchapi.dev/docs/schedule . Planul gratuit acoperă sezonul curent și cel anterior conform documentației consultate. Teste locale: 13 teste Python, verificare sintactică JavaScript și test Chromium cu API simulat. Nu sunt confirmate datele live sau numărul estimărilor pentru cele 36 de meciuri de pe serverul utilizatorului.

---

# Actualizare 6.1.6 — program UEFA

1. Salvează istoricul existent (export/backup), nu modifica `DATABASE_URL` și nu șterge baza. SQLite pe Render Free este efemeră.
2. Obține o cheie gratuită de pe https://pitchapi.dev/ . În Render → serviciul existent → Environment adaugă `PITCHAPI_KEY` cu valoarea cheii tale. Nu publica cheia în GitHub. Păstrează `FOOTBALL_DATA_TOKEN` existent.
3. Înlocuiește fișierele proiectului cu cele din ZIP, fă commit și în Render alege Manual Deploy → Deploy latest commit. Verifică `/api/health`: `version` = `6.1.6`, `pitchapi_configured` = `true`.
4. Reîncarcă pagina (Ctrl+F5), apasă Actualizează și consultă „Meciurile zilei, inclusiv fără pronostic”. În „Istoric și Rezultate” selectează ziua dorită. Scorurile se salvează când sursa le furnizează. Verifică avertismentele despre acoperire și cheie.
5. Meciurile PitchAPI se salvează în `saved_pitch_matches` și sunt incluse în backupul logic. Modelul existent exclude cupele; această versiune nu promite pronosticuri pentru ele. Pentru competițiile acoperite de sursa principală, păstrăm prioritatea acesteia la nivel de competiție, evitând dublurile. Datele PitchAPI sunt pentru program și context, nu pentru integrare de pariuri.

Testat local: 11 teste SQLite, JavaScript și Chromium cu răspunsuri simulate. Nu a fost posibilă verificarea contului Render, a cheii PitchAPI sau a bazei live.

---

# Actualizare 6.1.5 — afișare după Actualizează și păstrarea istoricului

1. Înainte de deploy, deschide `/api/health` pe serviciul Render existent și notează `db`, `saved_predictions`, `saved_tickets`. Descarcă `/api/archive/export` și verifică exportul. Pentru PostgreSQL fă și backup complet al bazei existente. Nu publica backupul sau cheile pe GitHub.
2. Dacă `db` este `postgresql`, păstrează exact aceeași `DATABASE_URL`. Dacă este `sqlite` pe Render Free, oprește-te înainte de deploy: exportul JSON nu este o restaurare automată. Migrează baza/istoricul într-o stocare persistentă și verifică numărul de înregistrări înainte de a redeploya. ZIP-ul nu conține baza live și nu poate recupera datele deja pierdute. Pe un disc persistent, setează `DB_PATH` la fișierul existent de pe disc.
3. Dezarhivează proiectul și înlocuiește în repository-ul existent `app.py`, `static/index.html`, `static/sw.js`, `README.md`, `ACTUALIZARE.md`; directorul `tests/` este opțional. Păstrează celelalte setări și chei API. Nu încărca fișierul ZIP ca înlocuitor al codului sursă.
4. Fă commit în GitHub. În Render alege Manual Deploy → Deploy latest commit. După ce serviciul este Live, verifică `/api/health`: versiunea trebuie să fie `6.1.5`; numărul pronosticurilor și biletelor existente nu trebuie să scadă. Tabelul `saved_matches` se creează automat; tabelele existente nu sunt șterse.
5. Reîncarcă pagina cu Ctrl+F5, apasă Actualizează și verifică Pronosticuri, Istoric și Rezultate (Astăzi/Ieri/data aleasă) și Arhivă completă. Dacă modelul nu găsește selecții eligibile, consultă Program meciuri. Nu s-au modificat pragurile modelului sau protecția API de 5 minute. Nu sunt create pronosticuri fictive.
6. Pentru diagnostic, consultă `/api/refresh/status`, `/api/health` și Render Logs. Backupul administrativ `/api/admin/backup` include acum și tabelul `saved_matches` (necesită tokenul administratorului).

Teste locale efectuate: `python -m unittest discover -s tests -v` (7 teste), verificare sintactică Python și JavaScript, `python tests/browser_smoke.py` (Chromium, date simulate; necesită Playwright și Chromium). Nu am avut acces la serverul Render, la cheile reale sau la PostgreSQL live. Nu este necesară o schimbare a modelului sau o bază nouă dacă baza persistentă existentă funcționează.

---

# Actualizare 6.1.4 — butonul Actualizează

1. Salvează arhiva de la https://pronosticuri-alin.onrender.com/api/archive/export înainte de deploy. Nu modifica `DATABASE_URL`, cheile API sau serviciul Render.
2. În GitHub, înlocuiește `app.py`, `static/index.html`, `static/sw.js`. Opțional, înlocuiește și README.md, ACTUALIZARE.md și testele. Fă commit.
3. În Render, lasă Auto-Deploy Off și alege Manual Deploy → Deploy latest commit. Verifică `version: 6.1.4` și numărul pronosticurilor la https://pronosticuri-alin.onrender.com/api/health. Reîncarcă pagina cu Ctrl+F5.
4. Apasă Actualizează. Limita publică este de 5 minute, nu o oră. Dacă ai deja `ADMIN_TOKEN` configurat, poți folosi Recalculare administrator. Nu publica tokenul în GitHub sau în capturi.
5. Dacă numărul de meciuri rămâne zero, verifică https://pronosticuri-alin.onrender.com/api/matches și https://pronosticuri-alin.onrender.com/api/refresh/status. Câmpurile `source_counts`, `schedule_total`, `schedule_statuses`, `fixtures` și `competition_errors` indică ce a returnat furnizorul și ce a fost analizabil. PitchAPI nu generează automat pronosticuri în acest model. API-Football este dezactivat implicit; nu-l activa dacă abonamentul/cheia nu sunt funcționale.

Testare locală: 21 teste Python și test de interfață Chromium, cu SQLite temporar și furnizori simulați. Serverul Render, cheile reale și PostgreSQL live nu au putut fi verificate. Modelul și datele istorice nu sunt modificate. Niciun pronostic nu este creat fără date eligibile.

---

# Actualizare 6.1.3 — Pronosticuri, biletul zilei și istoric

## 1. Salvează istoricul ÎNAINTE de deploy

- Accesează serviciul existent: `https://football-intelligence-ai-nd8m.onrender.com/api/health`. Notează tipul `db` și versiunea. Descarcă exportul public de la `https://football-intelligence-ai-nd8m.onrender.com/api/archive/export`. Verifică dacă JSON-ul conține istoricul așteptat (`predictions` și, dacă există, `daily_tickets`). Păstrează-l local, nu pe GitHub.
- Dacă `db` este `postgresql`, fă și backup al bazei PostgreSQL existente, de exemplu folosind `pg_dump` dintr-un mediu autorizat. Nu modifica `DATABASE_URL`, nu crea o altă bază și nu șterge datele. Dacă folosești `ADMIN_TOKEN`, backupul logic suplimentar este `/api/admin/backup` cu header-ul `X-Admin-Token`; nu publica sau trimite tokenul.
- Dacă `db` este `sqlite`, **nu face redeploy înainte de exportul verificat și migrarea istoricului către stocare persistentă**. Render Free poate pierde baza SQLite la repornire, deploy sau repaus. Exportul JSON nu este o restaurare automată. Arhiva proiectului nu conține baza live. Dacă datele au dispărut deja, este necesar un backup anterior.

## 2. Încarcă fișierele în repository-ul existent

Din arhiva 6.1.3 dezarhivată, înlocuiește doar următoarele fișiere, păstrând căile:

- `app.py`
- `static/index.html`
- `static/sw.js`
- `README.md` și `ACTUALIZARE.md` (documentație)
- `tests/` (opțional, pentru reproducerea testelor)

Nu este necesar să înlocuiești `pitch.py` sau `requirements.txt` din versiunea 6.1.2. Sunt incluse în arhiva completă pentru comoditate. Nu încărca fișierul ZIP în repository în locul fișierelor sursă. Nu încărca fișierele `.env`, baze de date sau copii de siguranță. Păstrează variabilele de mediu existente și configurația comenzii de pornire (de exemplu `uvicorn app:app --host 0.0.0.0 --port $PORT`).

## 3. Deploy și verificare

- GitHub: commit în `main`. Render: serviciul existent `pronosticuri fotbal` > Manual Deploy > Deploy latest commit. În captura inițială Auto-Deploy era dezactivat după rollback; commit-ul singur nu actualizează serviciul. Poți păstra Auto-Deploy dezactivat și face deploy manual. Nu schimba serviciul sau baza de date.
- Când noul deploy este Live, deschide `https://football-intelligence-ai-nd8m.onrender.com/api/health`: `version` trebuie să fie `6.1.3`, `db` trebuie să fie cel așteptat, `saved_predictions` și `saved_tickets` să corespundă istoricului (pot crește). `football_data_configured` trebuie să fie `true` dacă utilizezi football-data.org; prezența cheii nu dovedește accesul efectiv.
- Reîncarcă pagina cu Ctrl+F5. Apasă Actualizează. Verifică pronosticurile, biletul, Arhivă completă și Istoric și Rezultate. Pagina arată motivele lipsei selecțiilor și starea ultimei actualizări. Dacă nu există eligibile înainte de start, nu se publică un bilet; nu se inventează date.
- Dacă rămâne o eroare, consultă Render > Logs și `/api/refresh/status`. Nu șterge istoricul pentru a remedia o eroare. Nu efectua rollback repetat dacă nu ai verificat stocarea persistentă.

## 4. Ce a fost verificat

16 teste automatizate cu SQLite temporar, fără date/chei live; test Chromium cu răspunsuri reale ale API-ului local injectate în pagină, inclusiv eroare HTTP simulată; verificări sintactice Python și JavaScript. Nu s-au observat erori JS în fluxurile testate. Teste: `python -m unittest discover -s tests -v`. Opțional, `python tests/browser_smoke.py` cu Playwright și Chromium instalate. Nu s-a testat PostgreSQL live, accesul real la furnizori, instalarea PWA sau serviciul Render. Render Free nu rulează actualizări cât timp este adormit; acestea se reiau la pornire. Nu există garanția unei selecții sau a unui bilet zilnic.

---

# Actualizare 6.1.1 — Asociere PitchAPI Free

1. Înainte de deploy: exportă istoricul public din Arhivă completă și fă backup real PostgreSQL. Păstrează DATABASE_URL și FOOTBALL_DATA_TOKEN neschimbate.
2. Obține o cheie Free de pe https://pitchapi.dev/free-football-api. În Render > Environment adaugă PITCHAPI_KEY (valoarea secretă). Nu publica cheia în repository.
3. Încarcă app.py, pitch.py și static/index.html în aceleași directoare. requirements.txt neschimbat. Nu șterge restul proiectului.
4. Commit și deploy, apoi Ctrl+F5. Verifică /api/health (pitchapi_configured indică doar prezența cheii). Deschide Centru PitchAPI, Meciuri după dată sau Competiții, apoi un meci și o secțiune de date.
5. API-Football este dezactivat implicit, chiar dacă cheia veche există. ENABLE_API_FOOTBALL=1 îl reactivează doar după rezolvarea suspendării; nu este necesar pentru PitchAPI.

## Actualizare de la 6.1.0
Înlocuiește app.py, pitch.py și static/index.html. Nu este necesară nicio nouă cheie sau schimbare a DATABASE_URL. Tabelul pitch_team_links se creează automat.

## Limitări
- Centrul nou permite explorarea separată a competițiilor și a secțiunilor documentate de date. Afișează câmpurile furnizorului într-un arbore extensibil, nu grafice dedicate pentru fiecare indicator. Live se actualizează manual. Nu există flux SSE, webhooks, exporturi bulk sau acces MCP plătit.
- Cache persistent în baza existentă; maxim local 3000 cereri/zi, 45/minut per proces; snapshot cache 30 secunde. Furnizorul poate impune alte limite. Nu sunt necesare abonamente noi.
- În analiza existentă, asocierea verifică ambele echipe, aliasurile explicite, competiția și ora UTC. Toleranță de 15 minute fără competiție confirmată, maximum 120 minute cu competiție confirmată. Se verifică și ziua UTC adiacentă când intervalul traversează miezul nopții. Catalogul furnizează țara competiției dacă lipsește. Corespondențele de echipe identificate unic, prin numele ambelor echipe și competiție confirmată, la maximum 15 minute diferență, sunt memorate într-un tabel separat. Nu se asociază meciuri ambigue. Mediile pe ultimele 5 meciuri se calculează numai din rezultate încheiate înainte de start, din sezonul curent al aceleiași competiții, cu numărul de observații disponibil. Datele nepublicate rămân indisponibile.
- Modelul 4.4.0, identificatorii și tabelele istorice rămân neschimbate. PitchAPI nu alimentează încă generarea sau evaluarea automată a pronosticurilor. Pronosticurile vechi provenite exclusiv din API-Football pot rămâne în așteptare dacă sursa rămâne suspendată. Nu se inventează rezultate și nu se schimbă ID-urile istorice.
- Accidentările și suspendările viitoare nu sunt garantate; datele avansate depind de acoperirea reală. Nu confunda o formație estimată cu una confirmată.
- Verificări locale: Python și JavaScript, teste SQLite cu date simulate. Cheia reală PitchAPI și PostgreSQL live nu sunt disponibile pentru test. Modulul feedparser lipsește din mediul de test și este substituit numai în testare; requirements.txt îl păstrează pentru deploy.

Documentație: https://pitchapi.dev/docs ; https://pitchapi.dev/openapi.json ; https://pitchapi.dev/terms ; https://pitchapi.dev/free-football-api

## 6.1.2 — Biletul zilei și afișare automată

Înlocuiește `app.py` și `static/index.html`. Păstrează `pitch.py` din 6.1.1 și aceeași `DATABASE_URL`; fă backup înainte de deploy. Migrarea creează doar tabelul nou `daily_tickets`, fără să șteargă sau rescrie pronosticuri. 

- Filtrul Automat afișează modelul 4.4.0 dacă există selecții, altfel estimările anterioare etichetate cu versiunea originală. Filtrul Toate estimările rămâne disponibil. Meciurile evaluate astăzi rămân vizibile.
- Biletul zilei: până la două selecții distincte din modelul 4.4.0, în ordinea probabilității nominale, dintre pronosticurile publicate înainte de start, cu prag de 85% și încredere HIGH. Nu se folosește un model vechi ca rezervă. Biletul se fixează la prima publicare eligibilă, fără modificare ulterioară sau creare retroactivă. Dacă nu există selecții eligibile, nu se publică bilet. Probabilitățile sunt necalibrate și nu sunt garanții; combinarea selecțiilor crește riscul.
- Rezultatul biletului urmează evaluarea existentă la 90 de minute: toate corecte = câștigat, cel puțin una greșită = pierdut, altfel în așteptare. Rezultatele indisponibile sau meciurile amânate rămân neevaluate până când sursa permite evaluarea; nu se simulează regulile unei case de pariuri.
- Istoricul biletelor începe la activarea funcției. Exportul public JSON și backupul administrativ includ biletele. Nicio cerere suplimentară la furnizorii de date nu este necesară pentru această funcție.
- Teste locale SQLite cu date sintetice; PostgreSQL și API-urile live nu sunt verificate.
