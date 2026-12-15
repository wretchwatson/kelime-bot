import asyncio
import json
import os
import random
import re
import time
from data.turkish_words import TURKISH_WORDS

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data")
SCORES_FILE = os.path.join(DATA_DIR, "scores.json")

# Skorlar, her sunucuda botun oluşturduğu "kelime-bot-veri" kanalındaki
# mesajlarda saklanır. Böylece bot yeniden başlasa / Render uyusa bile
# skorlar kaybolmaz. Kanal bulunamazsa veya botun yetkisi yoksa eski
# davranışa (yerel scores.json) otomatik düşülür.
DATA_CHANNEL_NAME = "kelime-bot-veri"
_DATA_RE = re.compile(r"\[KB-DATA (\d+) (\d+)/(\d+)\]\n(.*)", re.S)
_CHUNK_SIZE = 1800


class GameManager:
    def __init__(self):
        self.word_set = set(w.lower() for w in TURKISH_WORDS if len(w) >= 3)
        self.games = {}
        self.scores = self._load_scores()
        self._bot = None
        self._channels = {}
        self._save_ids = {}
        self._discord_load_done = False
        self._dirty_guilds = set()
        self._flush_task = None

    def _load_scores(self):
        if os.path.exists(SCORES_FILE):
            try:
                with open(SCORES_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                return data if isinstance(data, dict) else {}
            except Exception as e:
                print(f"Skor dosyasi okunamadi, sifirdan baslaniyor: {e}", flush=True)
                try:
                    os.replace(SCORES_FILE, SCORES_FILE + ".bozuk")
                except OSError:
                    pass
        return {}

    def _save_scores(self):
        # Atomic yazma: dosya yarida kesilirse json bozulmasin
        try:
            tmp = SCORES_FILE + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.scores, f, ensure_ascii=False, indent=2)
            os.replace(tmp, SCORES_FILE)
        except OSError as e:
            print(f"Skor dosyasi yazilamadi: {e}", flush=True)

    # ---- Discord kalici saklama -------------------------------------------

    async def _find_data_channel(self, guild):
        cached = self._channels.get(str(guild.id))
        if cached is not None:
            return cached
        for channel in getattr(guild, "text_channels", []) or []:
            if channel.name == DATA_CHANNEL_NAME:
                self._channels[str(guild.id)] = channel
                return channel
        return None

    async def _ensure_data_channel(self, guild):
        channel = await self._find_data_channel(guild)
        if channel is not None:
            return channel
        overwrites = None
        try:
            import discord

            overwrites = {}
            default_role = getattr(guild, "default_role", None)
            if default_role is not None:
                overwrites[default_role] = discord.PermissionOverwrite(view_channel=False)
            me = getattr(guild, "me", None)
            if me is not None:
                overwrites[me] = discord.PermissionOverwrite(view_channel=True, send_messages=True)
        except Exception:
            overwrites = None
        kwargs = {
            "name": DATA_CHANNEL_NAME,
            "topic": "Kelime botu skor verisi. Lutfen bu kanali ve mesajlari silme/duzenleme.",
        }
        if overwrites:
            kwargs["overwrites"] = overwrites
        channel = await guild.create_text_channel(**kwargs)
        self._channels[str(guild.id)] = channel
        print(f"Skor veri kanali olusturuldu: #{DATA_CHANNEL_NAME} (sunucu {guild.id})", flush=True)
        return channel

    async def _fetch_data_groups(self, channel):
        """Mesajlari [KB-DATA save_id parca/toplam] basligina gore grupla."""
        groups = {}
        try:
            async for message in channel.history(limit=200):
                match = _DATA_RE.match(message.content or "")
                if not match:
                    continue
                save_id = int(match.group(1))
                index = int(match.group(2))
                total = int(match.group(3))
                group = groups.setdefault(save_id, {"total": total, "parts": {}})
                group["parts"][index] = (match.group(4), message)
        except Exception as e:
            print(f"Skor verisi mesajlari okunamadi: {e}", flush=True)
        return groups

    @staticmethod
    def _latest_complete_payload(groups):
        best = None
        for save_id, group in groups.items():
            parts = group["parts"]
            if len(parts) == group["total"] and set(parts) == set(range(1, group["total"] + 1)):
                if best is None or save_id > best[0]:
                    payload = "".join(parts[i][0] for i in range(1, group["total"] + 1))
                    best = (save_id, payload)
        return best

    @staticmethod
    def _latest_group_messages(groups):
        if not groups:
            return {}
        save_id = max(groups)
        return {idx: msg for idx, (_text, msg) in groups[save_id]["parts"].items()}

    async def load_from_discord(self, bot):
        """Acilista skorlari Discord veri kanalindan yukle (bir kez)."""
        if self._discord_load_done:
            return
        self._discord_load_done = True
        self._bot = bot
        loaded = False
        for guild in list(getattr(bot, "guilds", []) or []):
            try:
                channel = await self._ensure_data_channel(guild)
                if channel is None:
                    continue
                groups = await self._fetch_data_groups(channel)
                latest = self._latest_complete_payload(groups)
                if latest:
                    save_id, payload = latest
                    data = json.loads(payload)
                    if isinstance(data, dict):
                        self.scores[str(guild.id)] = data
                        self._save_ids[str(guild.id)] = save_id
                        loaded = True
                        print(f"Skor verisi Discord'dan yuklendi (sunucu {guild.id})", flush=True)
            except Exception as e:
                print(f"Skor verisi yuklenemedi (sunucu {guild.id}): {e}", flush=True)
        if loaded:
            self._save_scores()

    def bind_bot(self, bot):
        self._bot = bot

    async def save_async(self, guild_id):
        """Skoru yerel dosyaya hemen, Discord'a debounce ile kaydet."""
        self._save_scores()
        self._dirty_guilds.add(str(guild_id))
        if self._flush_task is None or self._flush_task.done():
            self._flush_task = asyncio.create_task(self._flush_debounced())

    async def _flush_debounced(self):
        try:
            await asyncio.sleep(2)
            await self._flush_dirty()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            print(f"Skor kaydedilemedi: {e}", flush=True)
        finally:
            self._flush_task = None
            if self._dirty_guilds:
                self._flush_task = asyncio.create_task(self._flush_debounced())

    async def _flush_dirty(self):
        while self._dirty_guilds:
            pending = set(self._dirty_guilds)
            self._dirty_guilds.clear()
            for guild_id in pending:
                try:
                    await self._flush_guild(guild_id)
                except Exception as e:
                    print(f"Skor kaydedilemedi (sunucu {guild_id}): {e}", flush=True)

    def _get_guild(self, guild_id):
        if self._bot is None:
            return None
        guild = None
        get_guild = getattr(self._bot, "get_guild", None)
        if callable(get_guild):
            guild = get_guild(int(guild_id))
        if guild is None:
            for candidate in getattr(self._bot, "guilds", []) or []:
                if str(candidate.id) == str(guild_id):
                    guild = candidate
                    break
        return guild

    async def _flush_guild(self, guild_id):
        guild = self._get_guild(guild_id)
        if guild is None:
            return
        channel = await self._ensure_data_channel(guild)
        if channel is None:
            return
        payload = json.dumps(self.scores.get(str(guild_id), {}), ensure_ascii=False)
        chunks = [payload[i:i + _CHUNK_SIZE] for i in range(0, len(payload), _CHUNK_SIZE)] or ["{}"]
        save_id = int(time.time() * 1000)
        previous = self._save_ids.get(str(guild_id), 0)
        if save_id <= previous:
            save_id = previous + 1
        groups = await self._fetch_data_groups(channel)
        reuse = self._latest_group_messages(groups)
        for index, chunk in enumerate(chunks, start=1):
            content = f"[KB-DATA {save_id} {index}/{len(chunks)}]\n{chunk}"
            message = reuse.get(index)
            try:
                if message is not None:
                    if message.content != content:
                        await message.edit(content=content)
                else:
                    await channel.send(content)
            except Exception as e:
                print(f"Skor mesaji guncellenemedi: {e}", flush=True)
        for index, message in reuse.items():
            if index > len(chunks):
                try:
                    await message.delete()
                except Exception:
                    pass
        self._save_ids[str(guild_id)] = save_id
        print(f"Skor verisi kaydedildi (sunucu {guild_id}, {len(chunks)} parca)", flush=True)

    # ---- Oyun mantigi ------------------------------------------------------

    def turkish_lower(self, text):
        text = text.replace("İ", "i").replace("I", "ı")
        text = text.replace("Ü", "ü").replace("Ö", "ö").replace("Ç", "ç")
        text = text.replace("Ş", "ş").replace("Ğ", "ğ")
        return text.lower()

    def turkish_upper(self, text):
        text = text.replace("i", "İ").replace("ı", "I")
        text = text.replace("ü", "Ü").replace("ö", "Ö").replace("ç", "Ç")
        text = text.replace("ş", "Ş").replace("ğ", "Ğ")
        return text.upper()

    def get_last_letter(self, word):
        word = self.turkish_lower(word)
        return word[-1] if word else ""

    def is_valid_word(self, word):
        word_lower = self.turkish_lower(word.strip())
        return word_lower in self.word_set

    def start_game(self, guild_id, channel_id):
        word = random.choice(TURKISH_WORDS)
        word_lower = self.turkish_lower(word)
        self.games[guild_id] = {
            "channel_id": channel_id,
            "active": True,
            "current_letter": word_lower[-1],
            "used_words": [word_lower],
        }
        return word

    def end_game(self, guild_id):
        game = self.games.pop(guild_id, None)
        return game is not None

    def get_game(self, guild_id):
        return self.games.get(guild_id)

    def submit_word(self, guild_id, user_id, word):
        game = self.games.get(guild_id)
        if not game or not game["active"]:
            return None, "Oyun aktif değil. `/basla` ile başlat."

        word_lower = self.turkish_lower(word.strip())

        if len(word_lower) < 3:
            return None, "Kelime en az 3 harfli olmalı."

        if word_lower in game["used_words"]:
            return None, "Bu kelime zaten kullanıldı."

        expected = game["current_letter"]

        if expected == "ğ":
            if word_lower[0] not in ("g", "k"):
                return None, f"Son harf **ğ** olduğu için kelime **g** veya **k** ile başlamalı."
        elif word_lower[0] != expected:
            return None, f"Kelime **{self.turkish_upper(expected)}** harfi ile başlamalı."

        if not self.is_valid_word(word):
            return None, "Bu geçerli bir Türkçe kelime değil."

        game["used_words"].append(word_lower)
        last_letter = word_lower[-1]
        game["current_letter"] = last_letter

        guild_str = str(guild_id)
        user_id_str = str(user_id)
        if guild_str not in self.scores:
            self.scores[guild_str] = {}
        self.scores[guild_str][user_id_str] = self.scores[guild_str].get(user_id_str, 0) + len(word_lower)
        self._save_scores()

        return last_letter, None

    def get_score(self, guild_id, user_id):
        return self.scores.get(str(guild_id), {}).get(str(user_id), 0)

    def get_leaderboard(self, guild_id):
        scores = self.scores.get(str(guild_id), {})
        user_scores = {k: v for k, v in scores.items() if k.isdigit()}
        sorted_scores = sorted(user_scores.items(), key=lambda x: x[1], reverse=True)
        return [(int(uid), score) for uid, score in sorted_scores[:10]]
