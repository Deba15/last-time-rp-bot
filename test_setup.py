# -*- coding: utf-8 -*-
import asyncio
from database.engine import init_db, get_session
from data.hoi4_importer import HOI4Importer
from database.models import GameState

async def test():
    await init_db()
    async with get_session() as session:
        state = GameState(current_round=1, start_year=1936, round_duration_days=7.0, game_years_per_round=1.0)
        session.add(state)
        await session.commit()
    
    importer = HOI4Importer('kész.csv')
    async with get_session() as session:
        res = await importer.import_all(session)
        print("Import successful:", res)

asyncio.run(test())
