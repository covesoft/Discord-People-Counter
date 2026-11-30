# Discord-People-Counter
Count the human members of your discord server, right in the channel list.

A standalone Discord bot that displays the number of human members in a locked voice channel, for example `99 people here`.

## Install

1. Enable **Server Members Intent** on the standalone application's **Bot** page in the Discord Developer Portal.
2. Install the app to each server with the `bot` and `applications.commands` scopes. Grant the bot **View Channel**, **Connect**, and **Manage Channels** on its server role. If the app is already installed, update its role permissions in the server.
3. On a Python 3.10+ host, set `DISCORD_TOKEN_PEOPLECOUNTER` to the standalone bot token.
4. Run `python -m pip install -r requirements.txt`, then `python main.py`. Run one bot process per database. The database defaults to `people_counter.sqlite3` in the working directory. On a host with an ephemeral filesystem, set `PEOPLE_COUNTER_DB_PATH` to a file on a persistent volume.

## Run the counter

- Anyone with **Manage Server** can run `/setup counter`. Confirm to create a voice channel with the current human count. Regular members can see the channel but can't connect.
- Deleting the active channel in Discord turns off counting until the command is run again.
- The bot checks the count every 15 seconds when an update is due. It skips unchanged names and spaces successful updates in each server at least ten minutes apart. The database keeps the channel, last update text and time, and any retry delay across restarts.

## Files

- `database.py` owns the `people_counters` table and its queries.
- `people_counter.py` contains the setup command and counter refresh loop.
- `main.py` configures Discord, opens the database, and registers the cog.
