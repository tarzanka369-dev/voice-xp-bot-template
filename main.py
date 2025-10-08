# main.py
import os
import asyncio
import math
from datetime import datetime, timezone, date, timedelta

import pymongo
from pymongo import MongoClient

import discord
from discord.ext import commands, tasks
from discord import app_commands

# -------------------------
# Konfiguráció (env változókat vár)
# -------------------------
DISCORD_TOKEN = os.environ.get("DISCORD_TOKEN")
MONGO_URI = os.environ.get("MONGO_URI")

if not DISCORD_TOKEN or not MONGO_URI:
    raise RuntimeError("Hiányzó DISCORD_TOKEN vagy MONGO_URI környezeti változó!")

# XP szabályok
MINUTES_PER_XP = 10           # 10 perc = 1 XP
DAILY_MINUTE_LIMIT = 12 * 60  # napi 12 óra = 720 perc
DAILY_BASE_MULTIPLIER = 0.10  # első napi bónusz: +10%
DAILY_STREAK_STEP = 0.05      # minden további nap +5%
MAX_MULTIPLIER = 0.50         # maximum +50% (biztonsági korlát)

# Rangok (kreatív magyar nevek). A bot létrehozza őket, ha hiányoznak.
RANKS = [
    (0, "Csendes Kezdő"),
    (10, "Első Szavak Mestere"),
    (50, "Bátor Beszélgető"),
    (150, "Hangos Társaságkedvelő"),
    (300, "Aktív Hangadó"),
    (600, "Csevegő Guru"),
    (1000, "Hanghullám Lovag"),
    (1500, "Szóáradat Mester"),
    (2200, "Hanghordozó Vándor"),
    (3000, "Közösség Hangja"),
    (4000, "Szónok Hőse"),
    (5500, "A Bölcs Hallgató"),
    (7500, "A Nyugalom Hangja"),
    (10000, "Beszédkirály"),
    (15000, "Hangok Ura"),
]

# -------------------------
# MongoDB kapcsolat
# -------------------------
client = MongoClient(MONGO_URI)
db = client.get_database("voicexp_db")  # ha nem létezik, létrejön
users_col = db.get_collection("users")

# Dokument séma (például):
# {
#   "_id": ObjectId(...),
#   "user_id": 123456789012345678,
#   "xp": 0,
#   "total_minutes": 0,
#   "minutes_today": 0,
#   "last_join": isoformat string or None,
#   "last_active_day": "YYYY-MM-DD" or None,
#   "streak": 0
# }

# -------------------------
# Bot init
# -------------------------
intents = discord.Intents.default()
intents.members = True
intents.guilds = True
intents.voice_states = True
intents.message_content = False

bot = commands.Bot(command_prefix="!", intents=intents)

# -------------------------
# Segédfüggvények: DB CRUD
# -------------------------
def get_user(user_id: int):
    doc = users_col.find_one({"user_id": user_id})
    if doc:
        return doc
    # létrehoz defaultot
    new = {
        "user_id": user_id,
        "xp": 0,
        "total_minutes": 0,
        "minutes_today": 0,
        "last_join": None,
        "last_active_day": None,
        "streak": 0
    }
    users_col.insert_one(new)
    return new

def update_user(user_id: int, fields: dict):
    users_col.update_one({"user_id": user_id}, {"$set": fields})

def inc_user_fields(user_id: int, incs: dict):
    users_col.update_one({"user_id": user_id}, {"$inc": incs})

# -------------------------
# Rang kezelése (guild szinten)
# -------------------------
async def ensure_roles_exist(guild: discord.Guild):
    existing = {r.name: r for r in guild.roles}
    created = []
    for xp_threshold, rank_name in RANKS:
        if rank_name not in existing:
            try:
                role = await guild.create_role(name=rank_name, reason="VoiceXP rang létrehozás")
                created.append(rank_name)
            except Exception as e:
                print(f"Nem sikerült létrehozni a szerepet {rank_name}: {e}")
    return created

def get_rank_for_xp(xp: int):
    # visszaadja a legmagasabb rang nevet, amit az XP megenged
    current = RANKS[0][1]
    for threshold, name in RANKS:
        if xp >= threshold:
            current = name
        else:
            break
    return current

async def sync_user_roles(member: discord.Member, new_xp: int):
    guild = member.guild
    target_role_name = get_rank_for_xp(new_xp)
    # szerepek létrehozása, ha hiányoznak
    await ensure_roles_exist(guild)
    # megadni az új rangot, és eltávolítani a régieket a listából
    role_objs = {r.name: r for r in guild.roles}
    target_role = role_objs.get(target_role_name)
    if not target_role:
        return
    # eltávolítjuk a VoiceXP által kezelt rangokat, majd hozzáadjuk a megfelelőt
    to_remove = [role_objs[name] for _, name in RANKS if name in role_objs and name in [r.name for r in member.roles]]
    try:
        for r in to_remove:
            if r != target_role:
                await member.remove_roles(r, reason="VoiceXP rang frissítés")
        if target_role not in member.roles:
            await member.add_roles(target_role, reason="VoiceXP rang elérése")
    except Exception as e:
        print(f"Roles update error for {member}: {e}")

# -------------------------
# Szorzó számítás
# -------------------------
def multiplier_from_streak(streak: int) -> float:
    if streak <= 0:
        return 0.0
    value = DAILY_BASE_MULTIPLIER + (streak - 1) * DAILY_STREAK_STEP
    if value > MAX_MULTIPLIER:
        value = MAX_MULTIPLIER
    return value

# -------------------------
# Voice join / leave logika
# -------------------------
def iso_now():
    return datetime.now(timezone.utc).isoformat()

@bot.event
async def on_ready():
    # Sync parancsok
    try:
        await bot.tree.sync()
    except Exception as e:
        print("tree.sync hiba:", e)
    print(f"✅ Bejelentkezve mint {bot.user} (id: {bot.user.id})")

    # Biztonsági: minden guildon győződjünk meg a rangokról (async, de ne blokkoljuk)
    for guild in bot.guilds:
        await ensure_roles_exist(guild)

@bot.event
async def on_voice_state_update(member: discord.Member, before: discord.VoiceState, after: discord.VoiceState):
    """
    Figyeli a belépést és kilépést voice csatornákból.
    - Belépés: mentjük a last_join időt, kezeljük a napi streak-et (ha új nap)
    - Kilépés: kiszámoljuk a percet, jóváírjuk a napi limitet figyelembe véve, XP-t adunk 10 percenként
    """
    # join
    if (before.channel is None) and (after.channel is not None):
        # felhasználó belépett voice-ba
        user = get_user(member.id)
        today_str = date.today().isoformat()
        # ha új nap, reset minutes_today és kezeld a streak-et
        last_active = user.get("last_active_day")
        if last_active != today_str:
            # ha tegnap aktív volt -> növeld a streak, különben reset
            if last_active:
                try:
                    last_date = date.fromisoformat(last_active)
                    if last_date + timedelta(days=1) == date.today():
                        new_streak = user.get("streak", 0) + 1
                    else:
                        new_streak = 1
                except Exception:
                    new_streak = 1
            else:
                new_streak = 1
            update_user(member.id, {"minutes_today": 0, "last_active_day": today_str, "streak": new_streak})
        # beállítjuk a last_join
        update_user(member.id, {"last_join": iso_now()})
        return

    # leave (vagy átváltás csatornák között)
    # leave akkor is, ha after.channel is None vagy csatort váltott -> számoljuk a bent töltött időt a before.channelból
    if (before.channel is not None) and (after.channel is None or before.channel.id != (after.channel.id if after.channel else None)):
        user = get_user(member.id)
        last_join_iso = user.get("last_join")
        if not last_join_iso:
            return
        try:
            last_join_dt = datetime.fromisoformat(last_join_iso)
        except Exception:
            last_join_dt = datetime.now(timezone.utc)
        now_dt = datetime.now(timezone.utc)
        session_seconds = (now_dt - last_join_dt).total_seconds()
        session_minutes = max(0, int(session_seconds // 60))  # teljes percek
        if session_minutes == 0:
            # túl rövid session — semmi
            update_user(member.id, {"last_join": None})
            return

        # friss adatok betöltése (újra)
        user = get_user(member.id)
        minutes_today = user.get("minutes_today", 0)
        total_minutes_before = user.get("total_minutes", 0)

        # mennyi percet számolhatunk be még ma?
        remaining_today = max(0, DAILY_MINUTE_LIMIT - minutes_today)
        add_minutes = min(remaining_today, session_minutes)

        # update minutes
        new_minutes_today = minutes_today + add_minutes
        new_total_minutes = total_minutes_before + add_minutes

        # XP számolás: csak az új, teljes 10-perc blokk után jár XP
        xp_before = total_minutes_before // MINUTES_PER_XP
        xp_after = new_total_minutes // MINUTES_PER_XP
        xp_gained_base = xp_after - xp_before

        # szorzó a streak alapján
        streak = user.get("streak", 0)
        mult = multiplier_from_streak(streak)
        xp_gained = math.floor(xp_gained_base * (1.0 + mult))

        # végső update
        update_user(member.id, {
            "minutes_today": new_minutes_today,
            "total_minutes": new_total_minutes,
            "last_join": None
        })

        if xp_gained > 0:
            inc_user_fields(member.id, {"xp": xp_gained})
            # friss XP lekérése
            new_doc = get_user(member.id)
            new_xp = new_doc.get("xp", 0)
            # role kezelése
            try:
                await sync_user_roles(member, new_xp)
            except Exception as e:
                print(f"Role sync error: {e}")
            # értesítés (opcionális): küldünk egy DM-et a usernek (ephemeral mód nincs itt)
            try:
                await member.send(f"✅ Szereztél **{xp_gained} XP** ({xp_gained_base} alap XP + {int(mult*100)}% bónusz). Összesen: {new_xp} XP.")
            except Exception:
                # ha nem lehet DM-elni, akkor nem fontos
                pass

# -------------------------
# Slash parancsok
# -------------------------
@bot.tree.command(name="xp", description="Megmutatja a saját XP-det, streak-et és rangodat")
async def cmd_xp(interaction: discord.Interaction):
    user = get_user(interaction.user.id)
    xp = user.get("xp", 0)
    streak = user.get("streak", 0)
    mult = multiplier_from_streak(streak)
    minutes_today = user.get("minutes_today", 0)
    rank = get_rank_for_xp(xp)
    embed = discord.Embed(title=f"{interaction.user.display_name} — Voice XP", color=discord.Color.blurple())
    embed.add_field(name="XP", value=str(xp), inline=True)
    embed.add_field(name="Rang", value=rank, inline=True)
    embed.add_field(name="Napi perc (ma)", value=f"{minutes_today} / {DAILY_MINUTE_LIMIT}", inline=False)
    embed.add_field(name="Streak", value=str(streak), inline=True)
    embed.add_field(name="Napi bónusz", value=f"{int(mult*100)}%", inline=True)
    await interaction.response.send_message(embed=embed, ephemeral=True)

@bot.tree.command(name="leaderboard", description="Top 10 felhasználó XP szerint")
async def cmd_leaderboard(interaction: discord.Interaction):
    top = list(users_col.find({}).sort("xp", -1).limit(10))
    if not top:
        await interaction.response.send_message("Még nincs adat.", ephemeral=True)
        return
    lines = []
    for i, u in enumerate(top, start=1):
        uid = u.get("user_id")
        xp = u.get("xp", 0)
        member = interaction.guild.get_member(uid) if interaction.guild else None
        name = member.display_name if member else f"<@{uid}>"
        lines.append(f"**{i}.** {name} — {xp} XP")
    await interaction.response.send_message("\n".join(lines))

@bot.tree.command(name="ranks", description="Megmutatja a rangokat és XP küszöböket")
async def cmd_ranks(interaction: discord.Interaction):
    lines = [f"{xp} XP — **{name}**" for xp, name in RANKS]
    await interaction.response.send_message("**Rangok:**\n" + "\n".join(lines), ephemeral=True)

# -------------------------
# Hibakezelés, cleanup
# -------------------------
@bot.event
async def on_command_error(ctx, error):
    print("Command error:", error)

# -------------------------
# Futtatás
# -------------------------
if __name__ == "__main__":
    bot.run(DISCORD_TOKEN)
