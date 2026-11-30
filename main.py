import logging
import os

import discord
from discord.ext import commands

from database import CounterDatabase
from people_counter import PeopleCounter

logging.basicConfig(level=logging.INFO)
log = logging.getLogger(__name__)


class CounterBot(commands.Bot):
    def __init__(self, database: CounterDatabase) -> None:
        intents = discord.Intents.none()
        intents.guilds = True
        intents.members = True
        super().__init__(
            command_prefix=(),
            help_command=None,
            intents=intents,
            max_ratelimit_timeout=30.0,
        )
        # member_cache_flags=discord.MemberCacheFlags.from_intents(intents),
        # runs automatically.
        self.database = database

    async def setup_hook(self) -> None:
        await self.database.initialize()
        await self.add_cog(PeopleCounter(self, self.database))
        synced = await self.tree.sync()
        log.info("Synced %s slash command group(s).", len(synced))


def main() -> None:
    token = os.environ.get("DISCORD_TOKEN_PEOPLECOUNTER", "").strip()
    if not token:
        token = os.environ.get("DISCORD_TOKEN", "").strip()
    if not token:
        raise SystemExit("Set DISCORD_TOKEN_PEOPLECOUNTER to the standalone bot's Discord token.")
    database = CounterDatabase(os.environ.get("PEOPLE_COUNTER_DB_PATH") or "people_counter.sqlite3")
    CounterBot(database).run(token)


if __name__ == "__main__":
    main()
