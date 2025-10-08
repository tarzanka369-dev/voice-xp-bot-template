# VoiceXP Bot

Ez egy Discord bot, amely XP-t ad a felhasználóknak a voice csatornán töltött idő alapján, napi szorzóval és rangrendszerrel.  
MongoDB Atlas-t használ adatrögzítésre.

## Telepítés lépései

1. Klónozd a repót vagy használd sablonként GitHub-on (Import → Template).  
2. Hozd létre a `DISCORD_TOKEN` és `MONGO_URI` környezeti változókat GitHub Actions / Railway / Render környezetben.  
3. Deploy Railway / Render szolgáltatásban.  
4. A bot elindul, és parancsok elérhetők a szerveren.

## Parancsok

- `/xp` — mutatja a saját XP-det, rangodat, napi percet, stb.  
- `/leaderboard` — top 10 felhasználó XP alapján  
- `/ranks` — listázza a rangokat és XP-küszöböket  

---

## 📦 Fájlok:

### `requirements.txt`
