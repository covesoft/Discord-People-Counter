from dataclasses import dataclass
from pathlib import Path

import aiosqlite

COUNTER_COLUMNS = (
    "guild_id, channel_id, enabled, last_update_text, last_updated_at, next_check_at"
)


@dataclass(frozen=True)
class CounterSettings:
    guild_id: int
    channel_id: int
    enabled: int
    last_update_text: str
    last_updated_at: float
    next_check_at: float


class CounterDatabase:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def connect(self) -> aiosqlite.Connection:
        # Each write is a single atomic statement. Connections are scoped to
        # their operation so a failed write cannot affect another guild.
        return aiosqlite.connect(self.path, isolation_level=None)

    async def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        async with self.connect() as db:
            await db.execute("PRAGMA journal_mode = WAL")
            await db.execute("""
                CREATE TABLE IF NOT EXISTS people_counters (
                    guild_id INTEGER PRIMARY KEY,
                    channel_id INTEGER NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    last_update_text TEXT NOT NULL,
                    last_updated_at REAL NOT NULL,
                    next_check_at REAL NOT NULL DEFAULT 0
                )
            """)

    async def get(self, guild_id: int) -> CounterSettings | None:
        async with self.connect() as db:
            async with db.execute(
                f"SELECT {COUNTER_COLUMNS} FROM people_counters WHERE guild_id = ?",
                (guild_id,),
            ) as cursor:
                row = await cursor.fetchone()
        return CounterSettings(*row) if row is not None else None

    async def due(self, now: float, last_update_cutoff: float) -> list[CounterSettings]:
        async with self.connect() as db:
            rows = await db.execute_fetchall(
                f"""
                SELECT {COUNTER_COLUMNS} FROM people_counters
                WHERE enabled = 1 AND next_check_at <= ? AND last_updated_at <= ?
                """,
                (now, last_update_cutoff),
            )
        return [CounterSettings(*row) for row in rows]

    async def activate(self, guild_id: int, channel_id: int, name: str, now: float) -> None:
        async with self.connect() as db:
            await db.execute(
                """
                INSERT INTO people_counters
                    (guild_id, channel_id, last_update_text, last_updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(guild_id) DO UPDATE SET
                    channel_id = excluded.channel_id,
                    enabled = 1,
                    last_update_text = excluded.last_update_text,
                    last_updated_at = excluded.last_updated_at,
                    next_check_at = 0
                """,
                (guild_id, channel_id, name, now),
            )

    async def schedule(self, settings: CounterSettings, next_check: float) -> None:
        async with self.connect() as db:
            await db.execute(
                """
                UPDATE people_counters SET next_check_at = ?
                WHERE guild_id = ? AND channel_id = ? AND enabled = 1
                """,
                (next_check, settings.guild_id, settings.channel_id),
            )

    async def record_update(self, settings: CounterSettings, name: str, now: float) -> None:
        async with self.connect() as db:
            await db.execute(
                """
                UPDATE people_counters SET last_update_text = ?, last_updated_at = ?
                WHERE guild_id = ? AND channel_id = ? AND enabled = 1
                """,
                (name, now, settings.guild_id, settings.channel_id),
            )

    async def disable(self, guild_id: int, channel_id: int) -> None:
        async with self.connect() as db:
            await db.execute(
                """
                UPDATE people_counters SET enabled = 0
                WHERE guild_id = ? AND channel_id = ? AND enabled = 1
                """,
                (guild_id, channel_id),
            )
