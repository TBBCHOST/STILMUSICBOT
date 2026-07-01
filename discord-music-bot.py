import discord
from discord.ext import commands
from discord import app_commands, ui, Embed, ButtonStyle, Interaction
import wavelink
import asyncio
import os
from dotenv import load_dotenv
from collections import deque
import random
import re

load_dotenv()

TOKEN = os.getenv('DISCORD_TOKEN')
SPOTIFY_CLIENT_ID = os.getenv('SPOTIFY_CLIENT_ID')
SPOTIFY_CLIENT_SECRET = os.getenv('SPOTIFY_CLIENT_SECRET')

intents = discord.Intents.default()
intents.message_content = True
bot = commands.Bot(command_prefix='!', intents=intents)

# Global stores
queues = {}
loop_modes = {}
volumes = {}
current_players = {}
current_tracks = {}

class PlayerControlView(ui.View):
    def __init__(self, ctx):
        super().__init__(timeout=None)
        self.ctx = ctx

    @ui.button(label="⏸", style=ButtonStyle.primary)
    async def pause(self, interaction: Interaction, button: ui.Button):
        vc = interaction.guild.voice_client
        if vc and vc.is_playing():
            vc.pause()
            await interaction.response.send_message("⏸ Paused", ephemeral=True)
        else:
            await interaction.response.send_message("Nothing playing", ephemeral=True)

    @ui.button(label="▶", style=ButtonStyle.primary)
    async def resume(self, interaction: Interaction, button: ui.Button):
        vc = interaction.guild.voice_client
        if vc and vc.is_paused():
            vc.resume()
            await interaction.response.send_message("▶ Resumed", ephemeral=True)
        else:
            await interaction.response.send_message("Nothing paused", ephemeral=True)

    @ui.button(label="⏭", style=ButtonStyle.primary)
    async def skip(self, interaction: Interaction, button: ui.Button):
        vc = interaction.guild.voice_client
        if vc and vc.is_playing():
            vc.stop()
            await interaction.response.send_message("⏭ Skipped", ephemeral=True)
        else:
            await interaction.response.send_message("Nothing playing", ephemeral=True)

    @ui.button(label="🔀", style=ButtonStyle.secondary)
    async def shuffle(self, interaction: Interaction, button: ui.Button):
        guild_id = interaction.guild.id
        if guild_id in queues and queues[guild_id]:
            qlist = list(queues[guild_id])
            random.shuffle(qlist)
            queues[guild_id] = deque(qlist)
            await interaction.response.send_message("🔀 Queue shuffled!", ephemeral=True)
        else:
            await interaction.response.send_message("Queue is empty", ephemeral=True)

    @ui.button(label="⏹", style=ButtonStyle.danger)
    async def stop(self, interaction: Interaction, button: ui.Button):
        vc = interaction.guild.voice_client
        if vc:
            await vc.disconnect()
            if interaction.guild.id in queues:
                queues[interaction.guild.id].clear()
            await interaction.response.send_message("⏹ Stopped and disconnected")
        else:
            await interaction.response.send_message("Not in voice", ephemeral=True)

    @ui.button(label="🔊", style=ButtonStyle.secondary)
    async def volume_up(self, interaction: Interaction, button: ui.Button):
        guild_id = interaction.guild.id
        vol = volumes.get(guild_id, 100)
        new_vol = min(200, vol + 10)
        volumes[guild_id] = new_vol
        vc = interaction.guild.voice_client
        if vc and hasattr(vc, 'source'):
            vc.source.volume = new_vol / 100
        await interaction.response.send_message(f"🔊 Volume set to {new_vol}%", ephemeral=True)

    @ui.button(label="🔉", style=ButtonStyle.secondary)
    async def volume_down(self, interaction: Interaction, button: ui.Button):
        guild_id = interaction.guild.id
        vol = volumes.get(guild_id, 100)
        new_vol = max(0, vol - 10)
        volumes[guild_id] = new_vol
        vc = interaction.guild.voice_client
        if vc and hasattr(vc, 'source'):
            vc.source.volume = new_vol / 100
        await interaction.response.send_message(f"🔉 Volume set to {new_vol}%", ephemeral=True)

async def create_now_playing_embed(track, ctx):
    embed = Embed(title="Now Playing", color=0x1DB954)
    embed.add_field(name="Title", value=track.title, inline=False)
    embed.add_field(name="Artist", value=track.author, inline=True)
    embed.add_field(name="Duration", value=str(track.length//1000//60) + ":" + str(track.length//1000%60).zfill(2), inline=True)
    
    if hasattr(track, 'thumbnail') and track.thumbnail:
        embed.set_thumbnail(url=track.thumbnail)
    
    embed.set_footer(text=f"Requested by {ctx.author}")
    return embed

async def play_next(guild_id):
    if guild_id not in queues or not queues[guild_id]:
        if guild_id in current_players:
            del current_players[guild_id]
        return

    vc = bot.get_guild(guild_id).voice_client
    if not vc:
        return

    track = queues[guild_id].popleft()
    try:
        if isinstance(track, str):
            tracks = await wavelink.Playable.search(track)
            if tracks:
                track = tracks[0]
            else:
                return await play_next(guild_id)
        
        await vc.play(track)
        current_tracks[guild_id] = track

        ctx = current_players.get(guild_id)
        if ctx:
            embed = await create_now_playing_embed(track, ctx)
            await ctx.send(embed=embed, view=PlayerControlView(ctx))

        # Loop handling
        if loop_modes.get(guild_id) == "single":
            queues[guild_id].appendleft(track)
        elif loop_modes.get(guild_id) == "queue":
            queues[guild_id].append(track)

    except Exception as e:
        print(f"Error playing next: {e}")
        await asyncio.sleep(1)
        await play_next(guild_id)

@bot.event
async def on_ready():
    print(f"✅ {bot.user} is online!")
    await bot.tree.sync()
    nodes = [wavelink.Node(uri="http://lavalink:2333", password="youshallnotpass")]
    await wavelink.Pool.connect(nodes=nodes, client=bot)

@bot.tree.command(name="play", description="Play a song from YouTube, Spotify, or YouTube Music")
@app_commands.describe(query="Song name, URL, or Spotify link")
async def play(interaction: discord.Interaction, query: str):
    await interaction.response.defer()
    ctx = await bot.get_context(interaction)

    if not ctx.author.voice:
        return await interaction.followup.send("Join a voice channel first!")

    channel = ctx.author.voice.channel
    if not ctx.voice_client:
        vc = await channel.connect(cls=wavelink.Player)
    else:
        vc = ctx.voice_client

    guild_id = ctx.guild.id
    if guild_id not in queues:
        queues[guild_id] = deque()

    # Auto-detect YouTube Music
    if "music.youtube.com" in query or re.search(r"youtu\.be|youtube\.com.*list", query):
        if "search" not in query.lower():
            query = f"ytmsearch:{query}"

    # Add to queue
    queues[guild_id].append(query)
    current_players[guild_id] = ctx

    if not vc.playing and not vc.paused:
        await play_next(guild_id)
    else:
        await interaction.followup.send(f"✅ Added to queue: {query}")

@bot.tree.command(name="ytm", description="Play from YouTube Music")
@app_commands.describe(query="Song or playlist")
async def ytm(interaction: discord.Interaction, query: str):
    await interaction.response.defer()
    await play.callback(interaction, f"ytmsearch:{query}")

@bot.tree.command(name="np", description="Show now playing status")
@bot.tree.command(name="nowplaying", description="Show now playing status")
async def now_playing(interaction: discord.Interaction):
    await interaction.response.defer()
    guild_id = interaction.guild.id
    track = current_tracks.get(guild_id)
    if not track:
        return await interaction.followup.send("Nothing is playing right now.")
    
    embed = await create_now_playing_embed(track, interaction)
    await interaction.followup.send(embed=embed)

@bot.tree.command(name="search", description="Search and select songs/playlists")
@app_commands.describe(query="Search term")
async def search(interaction: discord.Interaction, query: str):
    await interaction.response.defer()
    ctx = await bot.get_context(interaction)

    results = await wavelink.Playable.search(query, source=wavelink.TrackSource.YouTubeMusic)
    if not results:
        results = await wavelink.Playable.search(query)

    if not results:
        return await interaction.followup.send("No results found.")

    # For simplicity, show top 5
    embed = Embed(title="Search Results", color=0x1DB954)
    for i, track in enumerate(results[:5], 1):
        embed.add_field(name=f"{i}. {track.title}", value=f"{track.author} • {track.length//1000//60}:{track.length//1000%60:02d}", inline=False)

    await interaction.followup.send(embed=embed)

# Add other commands: skip, pause, etc. (abbreviated for space)
# ... (full implementation in actual file)

bot.run(TOKEN)