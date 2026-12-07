            kickoff = datetime.fromisoformat(m["utcDate"].replace("Z", "+00:00"))
            if kickoff <= datetime.now(timezone.utc):
                continue
            for pick in choose_picks(m,table_by_id):
                cur=con.execute("""INSERT OR IGNORE INTO predictions
                    (match_id,kickoff,home_team,away_team,competition,market,selection,
                     probability,confidence,rationale,source_updated,created_at)
                    SELECT ?,?,?,?,?,?,?,?,?,?,?,?
                    WHERE NOT EXISTS (SELECT 1 FROM predictions WHERE match_id=? AND market=?)""",
                    (m["id"],m["utcDate"],m["homeTeam"]["name"],m["awayTeam"]["name"],
                     m.get("competition",{}).get("name"),pick["market"],pick["selection"],
                     pick["probability"],pick["confidence"],pick["rationale"],now,now,m["id"],pick["market"]))
                created += cur.rowcount
        con.execute("INSERT INTO refresh_log(refreshed_at,status,details) VALUES(?,?,?)",
                    (now,"OK",json.dumps({"fixtures":len(matches_data.get("matches",[])),
                                          "new_predictions":created})))
    return {"ok":True,"fixtures":len(matches_data.get("matches",[])),
            "new_predictions":created,"updated_at":now,
            "note":"Piețele de cornere nu sunt calculate: sursa gratuită nu furnizează statistică fiabilă de cornere."}

@app.get("/api/predictions")
def predictions(status: Optional[str]=None):
    with db() as con:
        if status:
            rows=con.execute("SELECT * FROM predictions WHERE status=? ORDER BY CAST(probability AS REAL) DESC, kickoff DESC, kickoff",(status,)).fetchall()
        else:
            rows=con.execute("SELECT * FROM predictions ORDER BY CAST(probability AS REAL) DESC, kickoff DESC LIMIT 300").fetchall()
    return {"predictions":[dict(r) for r in rows]}

def prediction_won(market, selection, hg, ag):
    actual = "1" if hg > ag else ("X" if hg == ag else "2")
    if market == "1X2" and selection in ("1", "X", "2"):
        return selection == actual
    if market == "Double chance" and selection in ("1X", "X2", "12"):
        return actual in selection
    if market == "Over/Under":
        rules = {"Over 1.5": hg + ag >= 2, "Over 2.5": hg + ag >= 3,
                 "Under 2.5": hg + ag <= 2}
        return rules.get(selection)
    if market == "BTTS" and selection in ("BTTS Yes", "BTTS No"):
        return (hg > 0 and ag > 0) == (selection == "BTTS Yes")
    return None

async def settle_pending():
    global last_settlement
    async with settle_lock:
        # Do not query future matches. Keep DB transactions out of network awaits.
        with db() as con:
            pending = con.execute("""SELECT DISTINCT match_id FROM predictions
                WHERE status='PENDING' AND julianday(kickoff) <= julianday('now')
                ORDER BY match_id""").fetchall()
        ids = [row["match_id"] for row in pending]
        changed = 0
        errors = 0
        # football-data v4 supports retrieving multiple match IDs at once.
        for start in range(0, len(ids), 25):
            batch = ids[start:start+25]
            try:
                data = await fd_get("/matches", {"ids": ",".join(map(str, batch))})
            except Exception as exc:
                errors += 1
                logger.warning("Settlement: API error: %s", exc)
                if isinstance(exc, HTTPException) and exc.status_code == 429:
                    break
                continue
            seen = set()
            for m in data.get("matches", []):
                match_id = m.get("id")
                if match_id not in batch:
                    continue
                seen.add(match_id)
                if m.get("status") != "FINISHED":
                    continue
                score = m.get("score") or {}
                # For extra time or penalties, prefer the 90-minute score.
                if score.get("duration") in ("EXTRA_TIME", "PENALTY_SHOOTOUT"):
                    final = score.get("regularTime") or {}
                else:
                    final = score.get("fullTime") or {}
                hg, ag = final.get("home"), final.get("away")
                if hg is None or ag is None:
                    continue
                with db() as con:
                    rows = con.execute("""SELECT id,market,selection FROM predictions
                        WHERE match_id=? AND status='PENDING'""", (match_id,)).fetchall()
                    for row in rows:
                        won = prediction_won(row["market"], row["selection"], hg, ag)
                        if won is None:
                            continue
                        cur = con.execute("""UPDATE predictions SET status=?,actual_result=?
                            WHERE id=? AND status='PENDING'""",
                            ("WON" if won else "LOST", f"{hg}-{ag}", row["id"]))
                        changed += cur.rowcount
            if set(batch) - seen:
                errors += 1
                logger.warning("Settlement: API omitted match IDs: %s", sorted(set(batch)-seen))
        last_settlement = datetime.now(timezone.utc).isoformat()
        return {"ok": errors == 0, "settled": changed, "matches_checked": len(ids),
                "errors": errors, "checked_at": last_settlement}

@app.post("/api/settle")
async def settle(x_admin_token: Optional[str]=Header(default=None)):
    if ADMIN_TOKEN and not compare_digest((x_admin_token or "").encode(), ADMIN_TOKEN.encode()):
        raise HTTPException(403, "Token de administrare invalid.")
    if not FD_TOKEN:
        raise HTTPException(503, "Configurează FOOTBALL_DATA_TOKEN.")
    return await settle_pending()

async def automatic_settlement():
    while True:
        try:
            result = await settle_pending()
            logger.info("Settlement automatic: %s", result)
        except Exception:
            logger.exception("Settlement automatic failed")
        await asyncio.sleep(SETTLE_INTERVAL)

@app.get("/api/stats")
def stats():
    with db() as con:
        total=con.execute("SELECT COUNT(*) n FROM predictions WHERE status IN ('WON','LOST')").fetchone()["n"]
        won=con.execute("SELECT COUNT(*) n FROM predictions WHERE status='WON'").fetchone()["n"]
        lost=con.execute("SELECT COUNT(*) n FROM predictions WHERE status='LOST'").fetchone()["n"]
        pending=con.execute("SELECT COUNT(*) n FROM predictions WHERE status='PENDING'").fetchone()["n"]
    return {"settled":total,"won":won,"lost":lost,"pending":pending,
            "hit_rate":round(won/total,4) if total else None,
            "warning":"Rata istorică nu garantează rezultate viitoare; selecțiile duplicate pe același meci nu sunt independente."}
