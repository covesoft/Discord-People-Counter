# People Counter Cog
# This cog creates a voice channel that shows how many people are in the server.
# The channel is updated every 15 seconds, and the name is cached for 10 minutes to avoid rate limits.

import asyncio
import logging
import sqlite3
import time
from collections import defaultdict

import discord
from discord import app_commands
from discord.ext import commands, tasks

from database import CounterDatabase, CounterSettings

RENAME_INTERVAL = 10 * 60  # 10 minutes
log = logging.getLogger(__name__)

TEXT_SUCCESS_COUNTER = "Done! The People Counter is active:"

async def counter_name(guild: discord.Guild) -> str:
    # The Gateway cache tracks joins and leaves. Fetch the roster if the cache
    # is incomplete so the counter includes offline members.
    if guild.chunked:
        count = sum(not member.bot for member in guild.members)
    else:
        count = 0
        async for member in guild.fetch_members(limit=None):
            count += not member.bot
    return "1 person here" if count == 1 else f"{count:,} people here"


class CounterConfirmation(discord.ui.View):
    def __init__(
        self, cog: "PeopleCounter", manager_id: int, previous_channel_id: int | None
    ) -> None:
        super().__init__(timeout=120)
        self.cog = cog
        self.manager_id = manager_id
        self.previous_channel_id = previous_channel_id
        self.answered = False

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.manager_id and interaction.permissions.manage_guild:
            return True
        await interaction.response.send_message(
            "Only the manager who ran this command can approve it.", ephemeral=True
        )
        return False

    @discord.ui.button(label="Confirm", style=discord.ButtonStyle.primary)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if self.answered:
            await interaction.response.defer()
            return
        self.answered = True
        await interaction.response.defer()
        self.stop()
        result = await self.cog.configure_counter(interaction.guild, self.previous_channel_id)
        await interaction.edit_original_response(content=result, view=None)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if self.answered:
            await interaction.response.defer()
            return
        self.answered = True
        self.stop()
        await interaction.response.edit_message(content="No problem, I'll be here if you need me.", view=None)


class PeopleCounter(commands.Cog):
    setup = app_commands.Group(
        name="setup",
        description="Set up server features",
        guild_only=True,
        default_permissions=discord.Permissions(manage_guild=True),
    )

    def __init__(self, bot: commands.Bot, database: CounterDatabase) -> None:
        self.bot = bot
        self.database = database
        self.guild_locks: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)
        self.updates: dict[int, asyncio.Task[None]] = {}
        self.update_slots = asyncio.Semaphore(8)
        self.connected = False

    async def cog_load(self) -> None:
        self.connected = self.bot.is_ready()
        self.update_counters.start()

    async def cog_unload(self) -> None:
        loop_task = self.update_counters.get_task()
        if loop_task is not None:
            self.update_counters.cancel()
            await asyncio.gather(loop_task, return_exceptions=True)
        workers = list(self.updates.values())
        for worker in workers:
            worker.cancel()
        await asyncio.gather(*workers, return_exceptions=True)

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        self.connected = True
        log.info("-" * 20 + " Counting People " + "-" * 20)

    @commands.Cog.listener()
    async def on_disconnect(self) -> None:
        self.connected = False

    @commands.Cog.listener()
    async def on_resumed(self) -> None:
        self.connected = True

    @setup.command(name="counter", description="Create or replace the people counter")
    async def setup_counter(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        if guild is None or not interaction.permissions.manage_guild:
            await interaction.response.send_message(
                "You need Manage Server to set up the counter.", ephemeral=True
            )
            return

        try:
            previous = await self.database.get(guild.id)
        except sqlite3.Error:
            log.exception("Could not read counter settings for server %s.", guild.id)
            await interaction.response.send_message(
                "I couldn't read the counter settings. Try again shortly.", ephemeral=True
            )
            return

        if previous and previous.enabled:
            prompt = (
                "Replace the counter? I’ll create a new voice channel "
                "and delete the old counter channel."
            )
        else:
            prompt = "Ready to create a locked voice channel that shows how many people are in this server?"
        previous_channel_id = previous.channel_id if previous else None
        view = CounterConfirmation(self, interaction.user.id, previous_channel_id)
        await interaction.response.send_message(prompt, view=view, ephemeral=True)

    async def configure_counter(
        self, guild: discord.Guild | None, expected_channel_id: int | None
    ) -> str:
        if guild is None or guild.unavailable:
            return "This server is unavailable. Run `/setup counter` again shortly."

        async with self.guild_locks[guild.id]:
            try:
                previous = await self.database.get(guild.id)
                if (previous.channel_id if previous else None) != expected_channel_id:
                    return "The counter changed while this was open. Run `/setup counter` again."

                me = guild.me
                required = discord.Permissions(
                    view_channel=True, connect=True, manage_channels=True
                )
                if me is None or not me.guild_permissions.is_superset(required):
                    return "I need View Channel, Connect, and Manage Channels on my server role."

                name = await counter_name(guild)
                channel = await guild.create_voice_channel(
                    name,
                    overwrites={
                        guild.default_role: discord.PermissionOverwrite(
                            view_channel=True, connect=False
                        ),
                        me: discord.PermissionOverwrite(
                            view_channel=True, connect=True, manage_channels=True
                        ),
                    },
                    reason="Server manager approved people counter setup",
                )
            except sqlite3.Error:
                log.exception("Could not read counter settings for server %s.", guild.id)
                return "I couldn't read the counter settings. Try again shortly."
            except discord.Forbidden:
                return "Discord denied setup. Check my channel permissions and Server Members Intent."
            except (discord.HTTPException, discord.RateLimited):
                log.warning(
                    "Discord could not create the counter in server %s.", guild.id, exc_info=True
                )
                return "Discord couldn't finish setup. Run `/setup counter` again shortly."

            try:
                await self.database.activate(guild.id, channel.id, name, time.time())
            except sqlite3.Error:
                log.exception("Could not save counter settings for server %s.", guild.id)
                if not await self.delete_counter_channel(channel):
                    return (
                        "I couldn't save the counter. "
                        f"You can delete the unused channel {channel.mention}."
                    )
                return "I couldn't save the counter. Try again shortly."

            if previous and previous.enabled:
                old_channel = guild.get_channel(previous.channel_id)
                if old_channel is None:
                    try:
                        old_channel = await guild.fetch_channel(previous.channel_id)
                    except discord.NotFound:
                        pass
                    except (discord.HTTPException, discord.RateLimited):
                        return (
                            f"{TEXT_SUCCESS_COUNTER} {channel.mention}. "
                            "You can remove the old counter manually."
                        )
                if isinstance(old_channel, discord.VoiceChannel):
                    if not await self.delete_counter_channel(old_channel):
                        return (
                            f"{TEXT_SUCCESS_COUNTER} {channel.mention}. "
                            f"You can remove {old_channel.mention} manually."
                        )
            return f"{TEXT_SUCCESS_COUNTER} {channel.mention}."

    @staticmethod
    async def delete_counter_channel(channel: discord.VoiceChannel) -> bool:
        try:
            await channel.delete(reason="Retire people counter channel")
        except discord.NotFound:
            pass
        except (discord.HTTPException, discord.RateLimited):
            log.warning("Could not retire counter channel %s.", channel.id, exc_info=True)
            return False
        return True

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel: discord.abc.GuildChannel) -> None:
        if isinstance(channel, discord.VoiceChannel):
            try:
                await self.database.disable(channel.guild.id, channel.id)
            except sqlite3.Error:
                log.exception("Could not disable deleted counter channel %s.", channel.id)

    @tasks.loop(seconds=15)
    async def update_counters(self) -> None:
        if not self.connected:
            return
        now = time.time()
        try:
            settings_due = await self.database.due(now, now - RENAME_INTERVAL)
        except sqlite3.Error:
            log.exception("Could not load pending counter updates.")
            return
        for settings in settings_due:
            guild = self.bot.get_guild(settings.guild_id)
            if guild and not guild.unavailable and guild.id not in self.updates:
                self.updates[guild.id] = asyncio.create_task(self.update_guild(settings))

    async def update_guild(self, pending: CounterSettings) -> None:
        guild_id = pending.guild_id
        try:
            async with self.update_slots, self.guild_locks[guild_id]:
                settings = await self.database.get(guild_id)
                guild = self.bot.get_guild(guild_id)
                if settings == pending and self.connected and guild and not guild.unavailable:
                    await self.refresh_counter(guild, pending)
        except Exception:
            log.exception("Counter update failed in server %s.", guild_id)
        finally:
            self.updates.pop(guild_id, None)

    async def refresh_counter(self, guild: discord.Guild, settings: CounterSettings) -> None:
        try:
            channel = guild.get_channel(settings.channel_id)
            if channel is None:
                channel = await guild.fetch_channel(settings.channel_id)
            if not isinstance(channel, discord.VoiceChannel):
                await self.database.disable(guild.id, settings.channel_id)
                return
            if not guild.chunked:
                await self.database.schedule(settings, time.time() + RENAME_INTERVAL)
            name = await counter_name(guild)
            if (
                channel.name == name
                or not self.connected
                or guild.unavailable
                or self.bot.get_guild(guild.id) is not guild
            ):
                return

            # Reserve the cooldown before editing so it survives a restart
            # even if Discord accepts the edit before the result is saved.
            await self.database.schedule(settings, time.time() + RENAME_INTERVAL)
            await channel.edit(name=name, reason="Refresh human membership count")
            await self.database.record_update(settings, name, time.time())

        except discord.RateLimited as exc:
            await self.database.schedule(settings, time.time() + max(RENAME_INTERVAL, exc.retry_after))
            log.info("Counter rate limited in server %s for %.0f seconds.", guild.id, exc.retry_after)
        except discord.NotFound as exc:
            if exc.code == 10003:  # Unknown channel
                await self.database.disable(guild.id, settings.channel_id)
                log.info("Counter channel %s was deleted.", settings.channel_id)
            else:
                await self.database.schedule(settings, time.time() + RENAME_INTERVAL)
                log.warning("Counter lookup failed in server %s. %s", guild.id, exc)
        except discord.HTTPException as exc:
            await self.database.schedule(settings, time.time() + RENAME_INTERVAL)
            log.warning("Discord request failed in server %s. %s", guild.id, exc)
### EOF ###