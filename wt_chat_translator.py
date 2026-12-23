"""War Thunder chat translator - mini always-on-top window.

Reads the game's chat from http://127.0.0.1:8111/gamechat and shows each message
with a translation in a small window that stays on top of the game.

Run:   pythonw wt_chat_translator.py            (no console window)
       python  wt_chat_translator.py id         (translate into another language code)
       python  wt_chat_translator.py --install  (start hidden with Windows; the window
                                                 appears when War Thunder runs)
       python  wt_chat_translator.py --uninstall

While you play it only shows the last few messages: no buttons, clicks go through to the
game, and it disappears when the chat goes quiet. It's never drawn over other apps.

Ctrl+Shift+R opens the full window: the whole chat, the reply box and the settings (the
"⋯" button). Type your message and press Enter: it's translated and copied, and you're back
in the game to paste it (Enter, Ctrl+V, Enter). Esc or a click on the game closes it too.
Ctrl+Shift+T hides the chat, or brings back the last messages. Both keys only work while
you're in the game; change them in the settings.

In the open window: click a message to reply in its language (the flag next to the reply box
shows which language you'll reply in). Drag the chat to move it, drag the corner to resize
it, Ctrl+mouse wheel changes the text size, and Up/Down in the reply box brings back earlier
replies. Right-click a message to copy it, mute the player, or "Mark as radio" to teach it a
radio phrase it missed (saved in radio_phrases.txt next to this script).

The icon next to the clock (maybe under the ^ arrow) has the settings, updates and Quit, also
while the game is closed.
"""
import base64
import csv
import ctypes
import hashlib
import io
import json
import os
import queue
import re
import shutil
import struct
import subprocess
import sys
import threading
import time
import tkinter as tk
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from ctypes import wintypes
from tkinter import font as tkfont

VERSION = "1.2.0"
REPO = "ladishash/wt-chat-translator"  # where updates come from

# 127.0.0.1, not "localhost": Windows tries localhost over IPv6 first, the game only
# listens on IPv4, and that made every check take 2 seconds.
GAME_URL = "http://127.0.0.1:8111/gamechat?lastId={}"
FLAGS = {a for a in sys.argv[1:] if a.startswith("--")}
ARGS = [a for a in sys.argv[1:] if not a.startswith("--")]
TARGET = ARGS[0] if ARGS else "en"
WAIT_FOR_GAME = "--wait" in FLAGS  # hide the window while War Thunder isn't running
HERE = os.path.dirname(os.path.abspath(__file__))
PHRASES_FILE = os.path.join(HERE, "radio_phrases.txt")
# The languages you can reply in.
REPLY_LANGS = {
    "en": "English",
    "ru": "Russian",
    "uk": "Ukrainian",
    "pl": "Polish",
    "de": "German",
    "fr": "French",
    "es": "Spanish",
    "it": "Italian",
    "pt": "Portuguese",
    "tr": "Turkish",
    "zh": "Chinese",
    "ja": "Japanese",
    "ko": "Korean",
    "id": "Indonesian",
    "ms": "Malay",
    "th": "Thai",
    "vi": "Vietnamese",
    "cs": "Czech",
    "hu": "Hungarian",
    "sv": "Swedish",
    "ar": "Arabic",
}

# Other codes the translators sometimes use for the same language.
LANG_ALIASES = {"nb": "no", "nn": "no", "iw": "he", "in": "id", "ua": "uk", "cn": "zh",
                "jp": "ja", "kr": "ko", "cz": "cs"}


def base_lang(code):
    """'zh-CN' -> 'zh', 'nb' -> 'no'."""
    code = code.lower().split("-")[0]
    return LANG_ALIASES.get(code, code)


def lang_name(code):
    return REPLY_LANGS.get(code, code)


muted = set()  # names of players whose chat is hidden
cache = {}
incoming = queue.Queue()
commands = queue.Queue()  # hotkey presses, handled by the window
game_up = threading.Event()
hotkeys_on = threading.Event()  # set while the hotkeys should work
fallback_note = None  # set when the AI model failed and Google Translate was used


def log(*a):
    if sys.stdout:  # pythonw has no console
        try:
            print(*a, flush=True)
        except Exception:
            pass


# ---------------------------------------------------------------- radio detection

def clean(text):
    return re.sub(r"<[^>]+>", "", text).strip()


GRID = r"\s*\[[a-z]{1,2}\d{1,2}(?:,[^\]]*)?\]"  # [d7], or from aircraft: [a21, alt. 100 m]

# Built-in radio (quick chat) phrases. The game already shows these in your
# language, so they're labeled RADIO and not translated.
FEW_WORDS = r"(?: [^\s!]+){0,3}!"  # longer ones are typed by players: "Spotted 3 tanks behind you!"
RADIO_PATTERNS = [
    r"Attention to the map!", r"Attention to the designated grid (square|zone)!", r"Attention!",
    r"Thank you very much!", r"(Somebody |Someone )?cover me!", r"(Somebody |Someone )?help( me)?!",
    r"Well played!", r"Nice shot!", r"Great shot!", r"Excellent!", r"Roger( that)?!",
    r"(Attack|Defend|Capture|Capturing|Cover|Hold|Retreat to|Go to|Move to) the \w+ point!",
    r"(The )?enemy is capturing the \w+ point!", r"We are losing the \w+ point!",
    r"Air Alert!.*", r"Enemy spotted" + FEW_WORDS,
    r"Enemy (aircraft|tanks?|ships?|bombers?|fighters?|helicopters?)( (spotted|detected|approaching|incoming))?!",
    r"Bombers? spotted" + FEW_WORDS, r"Spotted" + FEW_WORDS,
    r"I agree!", r"I refuse!", r"Yes!", r"No!", r"Negative!", r"Affirmative!",
    r"Thank you!", r"Thanks!", r"Sorry!", r"Well done!", r"Good job!", r"Good luck!",
    r"Follow me!", r"Cover me!", r"Need backup!", r"Need help!", r"Help me!", r"Help!",
    r"Attack!", r"Retreat!", r"Hold (the )?position!", r"Wait!", r"Stop!", r"Go!", r"Charge!",
    r"Requesting (support|backup|air support|artillery support|repairs?|air reconnaissance|reconnaissance|a scout|scouting)!?",
    r"Reloading!", r"Repairing!", r"I'?m reloading!", r"I'?m repairing!",
    r"(I'?m )?(attacking|defending|capturing|following|covering)" + FEW_WORDS,
    r"Artillery strike!?", r"Requesting artillery( (support|strike|fire))?!?",
]
RADIO_RE = re.compile(r"^(?:" + "|".join(RADIO_PATTERNS) + r")$", re.IGNORECASE)

# The rest of the game's own radio list ("voice_message_..." in lang.vromfs.bin, checked 2026-12-23),
# for when it can't be read from the game itself (see GameList).
# Matched with the game's exact capitals, so "behind you!" typed by a player stays chat.
TARGET_NAME = r"(?: [^\s!]+){1,6}!"  # vehicle names run up to 5 words
OFFICIAL_RE = re.compile(r"^(?:" + "|".join([
    r"(Attack|Destroy) (enemy|hostile) (base|troops)!", r"Defend!", r"Need cover!", r"Somebody, cover me!",
    r"(Cover|Defend) the base!", r"Defend our base!", r"Provide air cover for our base!",
    r"Guide on me!", r"Move after me!", r"On me!", r"Never!",
    r"I'm sorry!", r"Excuse me!", r"I beg your pardon!", r"Gramercy!", r"Awesome!", r"Bravo!",
    r"Leading for landing!", r"Getting down!", r"Check your six!", r"Behind you!", r"Look back!",
    r"Returning to the (base|airfield)\.", r"Heading to the base\.",
    r"UAV operator transmits target coordinates", r"Sending coordinates from a drone",
    r"UAV operator noticed activity in the designated grid square",
    r"Requesting a target for an air attack", r"Requesting aviation support",
    r"Sorry for teamkill!", r"I accept apology for teamkill from .+",
    r"(I'm attacking|Assaulting|Starting combat with|Engaging with|Eliminate|Someone, attack)" + TARGET_NAME,
    r"(Attack|Destroy) my target!",
]) + r")$")


def tidy(text):
    """The phrase itself: without [grid] tags and trailing timers, and with normal spaces."""
    t = re.sub(r"\s+", " ", re.sub(r"\[[^\]]*\]", " ", text)).strip()
    return re.sub(r"\s*\(?\d+:\d+\)?$", "", t)


def norm(text):
    # Radio phrases carry changing bits (grid, altitude, timers, counts). Drop the [..] tags and
    # trailing timers, turn every number into #, so "repairing! 00:22" and "repairing! 01:05"
    # are the same phrase.
    t = re.sub(r"\[[^\]]*\]", " ", text)
    t = re.sub(r"\s*\(?\d+:\d+\)?\s*$", "", t)
    t = re.sub(r"\d+(?:[.,]\d+)?", "#", t)
    return re.sub(r"\s+", " ", t).strip().lower()


def load_phrases():
    try:
        with open(PHRASES_FILE, encoding="utf-8") as f:
            return {norm(line) for line in f if line.strip()}
    except OSError:
        return set()


def save_phrases():
    with open(PHRASES_FILE, "w", encoding="utf-8") as f:
        f.write("\n".join(sorted(user_phrases)) + "\n")


user_phrases = load_phrases()


class GameList:
    """What the game's radio can say, and every vehicle name, in the language the game is set to."""

    def __init__(self, language, ui, units):
        ui, units = ([row for row in csv.reader(io.StringIO(f.decode("utf-8-sig")), delimiter=";") if row]
                     for f in (ui, units))
        self.language = language if f"<{language}>" in ui[0] else "English"
        SKIP = ("voice_message_altitude", "voice_message_target_placeholder")  # only parts of a phrase
        self.phrases, self.targets, suffix = set(), set(), ""
        for name, text in self.column(ui):
            if name == "voice_message_air_suffix":
                suffix = tidy(text)
            elif not name.startswith("voice_message_") or "/" in name or name in SKIP:
                continue
            elif "%s" in text:  # "Attack %s!", or a player's name when a teamkill is forgiven
                before, after = tidy(text).split("%s", 1)
                self.targets.add((before, after, "teamkill" in name))
            else:
                self.phrases.add(tidy(text))
        self.vehicles = {self.bare(text) for _, text in self.column(units)}
        self.vehicles |= {self.bare(text) for name, text in self.column(ui) if name == "voice_message_target_placeholder"}
        self.vehicles.discard("")
        self.air = re.compile(r"\s*" + re.escape(suffix).replace("%d", r"\d+") + "$")  # "Air Alert! Azimuth 160, ..."

    def column(self, rows):
        at = rows[0].index(f"<{self.language}>")
        return [(row[0], row[at]) for row in rows[1:] if len(row) > at and row[at].strip()]

    @staticmethod
    def bare(name):
        return re.sub(r"^\W+", "", tidy(name))  # captured vehicles have a symbol in front

    def has(self, text):
        t = self.air.sub("", tidy(text))
        if t in self.phrases:
            return True
        for before, after, player in self.targets:
            if t.startswith(before) and t.endswith(after):
                name = t[len(before):len(t) - len(after)].strip()
                if name and (player or self.bare(name) in self.vehicles):
                    return True
        return False


game_list = None  # a GameList, once the game has been seen
game_list_key = None
game_list_lock = threading.Lock()


def unzstd(data, size):
    try:
        from compression import zstd  # Python 3.14 and newer
        return zstd.decompress(data)
    except ImportError:
        pass
    # Older Python: the library behind Windows 11's own tar can do it too.
    lib = ctypes.CDLL(os.path.join(os.environ["SystemRoot"], "System32", "archiveint.dll"))
    lib.archive_read_new.restype = ctypes.c_void_p
    lib.archive_read_data.restype = ctypes.c_ssize_t
    a, entry, out = ctypes.c_void_p(lib.archive_read_new()), ctypes.c_void_p(), ctypes.create_string_buffer(size)
    try:
        if (lib.archive_read_support_filter_zstd(a) or lib.archive_read_support_format_raw(a)
                or lib.archive_read_open_memory(a, data, ctypes.c_size_t(len(data)))
                or lib.archive_read_next_header(a, ctypes.byref(entry))):
            raise OSError("Windows can't unpack this file")
        if lib.archive_read_data(a, out, ctypes.c_size_t(size)) != size:
            raise OSError("the file is incomplete")
        return out.raw
    finally:
        lib.archive_read_free(a)


def read_vromfs(path, wanted):
    """Files from one of the game's .vromfs.bin archives, as a list in the order asked for."""
    with open(path, "rb") as f:
        d = f.read()
    size, packed = struct.unpack("<II", d[8:16])
    start = 16 + (struct.unpack("<H", d[16:18])[0] if d[:4] == b"VRFx" else 0)
    if packed >> 26:  # compressed, with the first and last 16 bytes scrambled
        packed &= 0x3FFFFFF
        data = bytearray(d[start:start + packed])
        key = struct.pack("<4I", 0xAA55AA55, 0xF00FF00F, 0xAA55AA55, 0x12481248)
        end = (packed & 0x3FFFFFC) - 16
        for at, k in ((0, key), (end, b"".join(key[i:i + 4] for i in (12, 8, 4, 0)))):
            data[at:at + 16] = bytes(x ^ y for x, y in zip(data[at:at + 16], k))
        d = unzstd(bytes(data), size)
    else:
        d = d[start:start + size]
    names_at, count = struct.unpack("<II", d[:8])
    data_at = struct.unpack("<I", d[16:20])[0]
    found = {}
    for i in range(count):
        at = struct.unpack("<Q", d[names_at + 8 * i:names_at + 8 * i + 8])[0]
        name = d[at:d.index(b"\0", at)].decode("utf-8", "replace").replace("\\", "/")
        if name in wanted:
            at, length = struct.unpack("<II", d[data_at + 16 * i:data_at + 16 * i + 8])
            found[name] = d[at:at + length]
    return [found[name] for name in wanted]


def load_game_list(folder):
    """Reads the list from the game's folder, unless this version and language was read before."""
    global game_list, game_list_key
    if not folder or not game_list_lock.acquire(blocking=False):
        return
    try:
        path = os.path.join(folder, "lang.vromfs.bin")
        with open(os.path.join(folder, "config.blk"), encoding="utf-8", errors="replace") as f:
            m = re.search(r'^\s*language:t="(\w+)"', f.read(), re.MULTILINE)
        language = m.group(1) if m else "English"
        key = (path, os.path.getmtime(path), language)
        if key == game_list_key:
            return
        game_list_key = key
        game_list = GameList(language, *read_vromfs(path, ("lang/ui.csv", "lang/units.csv")))
        log(f"Radio list from the game: {game_list.language}, {len(game_list.phrases)} phrases, "
            f"{len(game_list.vehicles)} vehicle names")
        commands.put(("recheck", None))
    except Exception as e:
        log(f"  (couldn't read the game's radio list, using the built-in English one: {e})")
    finally:
        game_list_lock.release()


def is_radio(raw, text):
    # A colored [grid] tag like "<color=...> [d7]</color>" is only added by the game (pings, radio).
    if re.search(r"<color=[^>]*>" + GRID, raw, re.IGNORECASE):
        return True
    n = norm(text)
    if n in user_phrases:
        return True
    if game_list and game_list.has(text):
        return True
    if game_list and game_list.language != "English":
        return False  # the radio is in the game's language, so English here was typed by a player
    return bool(RADIO_RE.match(n) or OFFICIAL_RE.match(tidy(text)))


# ---------------------------------------------------------------- translation

def get_key(name):
    key = os.environ.get(name, "").strip()
    if not key and sys.platform == "win32":
        # A key saved with setx only reaches terminals opened afterwards; read it directly.
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
                key = str(winreg.QueryValueEx(k, name)[0]).strip()
        except OSError:
            pass
    if key.lower() in ("your-key-here", "your_key_here"):
        log(f"{name} is still the placeholder 'your-key-here'; set your real key.")
        return ""
    return key


ENVIRONMENT = "Environment"  # where Windows keeps the settings made with setx


def save_key(name, key):
    """Saves a key for this Windows account, like setx does. An empty one is removed."""
    import winreg
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, ENVIRONMENT) as k:
        if key:
            winreg.SetValueEx(k, name, 0, winreg.REG_SZ, key)
        else:
            try:
                winreg.DeleteValue(k, name)
            except FileNotFoundError:
                pass
    os.environ[name] = key  # for this program, also after it restarts itself
    # Tell Windows, so programs started from now on get it too.
    ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x1A, None, "Environment", 2, 1000, None)


def check_key(name, key):
    """Asks the service if it accepts this key, without translating anything."""
    url, header = {"GROQ_API_KEY": ("https://api.groq.com/openai/v1/models", {"Authorization": f"Bearer {key}"}),
                   "GEMINI_API_KEY": ("https://generativelanguage.googleapis.com/v1beta/models",
                                      {"x-goog-api-key": key})}[name]
    headers = {"User-Agent": "wt-chat-translator", **header}
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=10) as answer:
        answer.read(1)


GEMINI_KEY = get_key("GEMINI_API_KEY")
GROQ_KEY = get_key("GROQ_API_KEY")
# Shown in the dropdown as "groq/<model>" when GROQ_API_KEY is set.
# Tested 2026-12-10: both ~0.3-0.7s a message (hydrogen: 4-10s). Llama models were gone from Groq.
GROQ_MODELS = ["openai/gpt-oss-120b", "qwen/qwen3.8-27b"]
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-flash-lite-latest")
# Picker in the top bar: fastest first, smartest last.
# (gemini-pro-latest returned 429 on this free key; flash-latest takes ~14s a message.)
GEMINI_MODELS = ["gemini-flash-lite-latest", "gemini-4-hydrogen", "gemini-flash-latest"]


def usable_model(name):
    """The model to use: this one, or one you have a key for."""
    has_key = GROQ_KEY if name.startswith("groq/") else GEMINI_KEY
    if has_key or not (GROQ_KEY or GEMINI_KEY):  # without any key it's Google Translate anyway
        return name
    return "groq/" + GROQ_MODELS[0] if GROQ_KEY else GEMINI_MODELS[0]


GEMINI_PROMPT = (
    "You translate in-game chat from the online war game War Thunder. "
    "Translate the message into the language with code '{target}'. Players use slang, "
    "abbreviations, insults, typos and transliteration (e.g. Russian in Latin letters); "
    "translate the meaning naturally and briefly, the way a gamer would say it. "
    "If a gaming term needs it, add a very short note in parentheses. "
    "Return JSON: lang = ISO 639-1 code of the original message's language, "
    "translation = the translated text only."
)


REPLY_PROMPT = (
    "Translate this War Thunder in-game chat message into the language with code '{target}'. "
    "Always make the translated text casual, informal language in the target language: "
    "write it the way a native gamer would type it in chat, with everyday slang and "
    "contractions, short, never formal or textbook-style. Keep the original meaning and tone. "
    "No notes or explanations. "
    "Return JSON: lang = ISO 639-1 code of the original message's language, "
    "translation = the translated text only."
)


FIX_PROMPT = (
    "The user typed a message to send in War Thunder in-game chat in English. "
    "If it is already English, ONLY fix grammar, spelling and punctuation. Do not change the "
    "capitalization, wording, slang, tone or meaning; keep it as casual as the user wrote it. "
    "If it is not English, translate it into casual English the way a native gamer would type it. "
    "No notes or explanations. "
    "Return JSON: lang = ISO 639-1 code of the original message's language, "
    "translation = the resulting text only."
)


def read_answer(content):
    """The model's JSON answer as (translation, language). No usable translation is an error,
    so the free translator steps in."""
    out = json.loads(content)
    text = out["translation"]
    if not isinstance(text, str) or not text.strip():
        raise ValueError("empty answer")
    return text.strip(), str(out.get("lang") or "?").strip().lower()


def translate_gemini(text, target, prompt, model):
    body = {
        "system_instruction": {"parts": [{"text": prompt.format(target=target)}]},
        "contents": [{"parts": [{"text": text}]}],
        "generationConfig": {
            "temperature": 0.2,
            "responseMimeType": "application/json",
            "responseSchema": {
                "type": "OBJECT",
                "properties": {"lang": {"type": "STRING"}, "translation": {"type": "STRING"}},
                "required": ["lang", "translation"],
            },
        },
    }
    req = urllib.request.Request(
        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "x-goog-api-key": GEMINI_KEY},
    )
    with urllib.request.urlopen(req, timeout=15) as r:
        data = json.loads(r.read().decode("utf-8"))
    return read_answer(data["candidates"][0]["content"]["parts"][0]["text"])


def translate_groq(text, target, prompt, model):
    body = {
        "model": model,
        "messages": [{"role": "system", "content": prompt.format(target=target)},
                     {"role": "user", "content": text}],
        "temperature": 0.2,
        "response_format": {"type": "json_object"},
    }
    if "gpt-oss" in model:
        body["reasoning_effort"] = "low"
    req = urllib.request.Request(
        "https://api.groq.com/openai/v1/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {GROQ_KEY}",
                 "User-Agent": "wt-chat-translator"},
    )
    with urllib.request.urlopen(req, timeout=15) as r:
        data = json.loads(r.read().decode("utf-8"))
    return read_answer(data["choices"][0]["message"]["content"])


def short_error(e):
    code = getattr(e, "code", None)
    if code == 429:
        return "rate limited"
    return f"error {code}" if code else type(e).__name__


def translate(text, target=None, reply=False):
    global fallback_note
    target = target or TARGET
    model = GEMINI_MODEL
    key = (text, target, reply, model)
    if key in cache:
        return cache[key]
    prompt = (FIX_PROMPT if target == "en" else REPLY_PROMPT) if reply else GEMINI_PROMPT
    if model.startswith("groq/") and GROQ_KEY:
        try:
            cache[key] = translate_groq(text, target, prompt, model[5:])
            return cache[key]
        except Exception as e:
            log(f"  (Groq failed, using free translator: {e})")
            fallback_note = f"{model} {short_error(e)}, used Google Translate"
    elif GEMINI_KEY and not model.startswith("groq/"):
        try:
            cache[key] = translate_gemini(text, target, prompt, model)
            return cache[key]
        except Exception as e:
            log(f"  (Gemini failed, using free translator: {e})")
            fallback_note = f"{model} {short_error(e)}, used Google Translate"
    # Google results get their own cache key, so the AI model is tried again next time.
    key = (text, target, reply, "google")
    if key in cache:
        return cache[key]
    url =("https://translate.googleapis.com/translate_a/single?client=gtx&dt=t"
           f"&sl=auto&tl={target}&q=" + urllib.parse.quote(text))
    try:
        with urllib.request.urlopen(url, timeout=8) as r:
            data = json.loads(r.read().decode("utf-8"))
        result = ("".join(part[0] for part in data[0] if part[0]), data[2] or "?")
    except Exception as e:
        return (f"[translation failed: {e}]", "?")  # not cached, so it retries next time
    cache[key] = result
    return result


def fill_translation(entry):
    translated, lang = translate(entry["msg"])
    if lang != TARGET:
        lang = base_lang(lang)  # "en-US" is English too
    same = lang == TARGET or translated.strip().lower() == entry["msg"].lower()
    entry["translated"] = "" if same else translated
    entry["lang"] = base_lang(lang)
    if lang == "en" and (GEMINI_KEY or GROQ_KEY) and not re.search(r"[^\x00-\x7f]", entry["msg"]):
        learn_english(entry["msg"])


def poll():
    # The game only returns messages with id > lastId, and ids restart in a new match.
    # So each poll asks from one id *before* the last one we saw: a normal reply is just that
    # last message again (plus anything new). If it's missing or different, the chat was
    # reset (new match), and we reload the whole chat once.
    last_id = 0
    seen = {}    # id -> (time, sender, msg) of the messages already shown
    old = set()  # the same for the chat before the last reset
    last_ok = 0.0
    shown = False      # any chat since the last "new match" line (or since start)
    new_match = False  # that line is due, before the next message

    def sig(m):
        return (m.get("time") or 0, str(m.get("sender") or ""), str(m.get("msg") or ""))

    def fetch(since):
        with urllib.request.urlopen(GAME_URL.format(since), timeout=5) as r:
            return [m for m in json.loads(r.read().decode("utf-8")) if m.get("id") is not None]

    while True:
        try:
            allmsgs = fetch(max(last_id - 1, 0))
            by_id = {m["id"]: m for m in allmsgs}
            reset = False
            if last_id > 0:
                if last_id not in by_id:
                    # Same ids still present = game just trimmed/changed the list, not a new match.
                    reset = not any(i > last_id for i in by_id) or max(by_id, default=0) < last_id
                else:
                    # Only the match clock going backwards counts. Text/other fields can change
                    # between polls (filtering, edits) and must not look like a new match.
                    reset = sig(by_id[last_id])[0] < seen[last_id][0]
                if reset:
                    log(f"  (chat reset: last_id={last_id}, ids now={sorted(by_id)[:5]})")
            if reset:
                allmsgs = fetch(0)
            last_ok = time.time()
            game_up.set()
        except Exception:
            if time.time() - last_ok > 15:  # game closed
                game_up.clear()
            time.sleep(2)
            continue

        if reset:
            old, last_id, seen = set(seen.values()), 0, {}
            new_match = shown
        for m in [m for m in allmsgs if m["id"] > last_id]:
            last_id = max(last_id, m["id"])
            seen[m["id"]] = when, sender, raw = sig(m)
            if seen[m["id"]] in old:  # same chat as before: the game only dropped it for a moment
                new_match = False
                continue
            text = clean(raw)
            if not text:
                continue
            if new_match:
                new_match = shown = False
                incoming.put({"marker": True, "time": 0, "sender": "", "mode": "", "enemy": False,
                              "raw": "", "msg": "", "translated": "", "lang": "", "radio": False})
            entry = {
                "time": when, "sender": sender, "mode": str(m.get("mode") or ""),
                "enemy": bool(m.get("enemy")), "raw": raw, "msg": text,
                "translated": "", "lang": "", "radio": is_radio(raw, text),
            }
            # Show the message right away; the translation fills in when it arrives.
            if not entry["radio"]:  # hidden radio lines must not count as "something shown"
                shown = True
            incoming.put(entry)
            if entry["radio"]:
                log(f"[RADIO] {entry['sender']}: {text}")
            elif TARGET == "en" and looks_english(text):
                entry["lang"] = "en"
                log(f"{entry['sender']}: {text}")  # already English: no translation needed
            elif entry["sender"] not in muted:
                entry["pending"] = True
                translators.submit(translate_later, entry)
        time.sleep(0.3)


translators = ThreadPoolExecutor(max_workers=4)

# Common English + gamer words. A message made mostly of these is treated as
# English and never sent to Gemini. Add words here if English chat gets translated.
ENGLISH_WORDS = set("""
a about above after again against all almost alone along already also always am an and
another any anyone anything are around as at away back bad be because been before behind
being below best better between big both but by can cant can't come could did didnt didn't
do does doesnt doesn't doing done dont don't down each else enemy enough even ever every
everyone everything far few find first for from front get gets getting give go goes going
gone good got great had has have having he her here him his how i if im i'm in into is
isnt isn't it its it's just keep kill killed know last left less let lets let's like little
long look lost lot lots made make many map may me more most move much must my near need
never new next no nobody none not nothing now of off oh ok okay on once one only or other
our out over own people place play played player players please point points push put
quick quickly really right same say see she should side since so some someone something
spot spotted stay still stop such sure take team than thank thanks that thats that's the
their them then there they thing think this those though through time to too top try turn
two under up us use very wait want was way we well went were what when where which while
who why will win with without wont won't would yeah yes yet you your you're youre
gg wp gl hf glhf lol lmao rofl wtf omg bruh bro ty thx np pls plz plsss idk imo btw afk brb
noob noobs nub n00b ez rip pog nice cap capping capped flank flanking camp camper camping
spawn spawned spawncamp spawncamping tank tanks plane planes heli helis air cas spaa aa
bomb bombs bomber bombers nuke fighter fighters arty artillery reload reloading repair
repairing shoot shot shots hit hits pen penned ammo aim rush rushing defend attack cover
help retreat losing lose winning won dead die died kills sniper snipers bot bots hacker
cheater cheating lag laggy russian bias op nerf gaijin sl rp br uptier downtier squad
squadron mate mates guys guy dude man boys ally allies teammate teammates hes he's she's
theyre they're were we're weve we've ive i've ill i'll id i'd youll you'll go! fr bs
""".split())


# Gamer talk that reads the same in every language: nothing to translate, but it doesn't
# show that the rest of the message is English either ("gg a todos").
NEUTRAL_WORDS = set("""
gg wp gl hf glhf lol lmao rofl wtf omg bruh bro ty thx np pls plz plsss idk imo btw afk brb
noob noobs nub n00b ez rip pog nice no oh ok okay stop top team cap camp camper spawn tank
tanks heli helis cas spaa aa bomb bombs bomber nuke fighter arty pen rush sniper bot bots
hacker cheater lag nerf gaijin sl rp br squad fr bs
""".split())

# Words in ENGLISH_WORDS that are also everyday words in other languages (Spanish "me",
# French "on", Polish "to", German "die"...). They don't show that a message is English.
SHARED_WORDS = set("""
air also am an as at be bad but by come do die for had has have he her id in is last long man
mate me more most my of on once one op or over place point points put same see so some still
to use war was we will
""".split())


def looks_english(text):
    if re.search(r"[^\x00-\x7f]", text):  # accents, Cyrillic, Chinese, Korean...
        return False
    words = re.findall(r"[a-z']+", text.lower())
    if all(is_neutral(w) for w in words):
        return True  # numbers, "?", "o7", "gg wp", "hahaha"...
    known = sum(1 for w in words if is_english_word(w))
    # Mostly known words isn't enough: "no me jodas" and "on y va" pass that too. At least
    # one word has to be clearly English. When unsure, the translator decides.
    return known / len(words) >= 0.6 and any(is_clearly_english(w) for w in words)


def is_neutral(w):
    return len(w) == 1 or w in NEUTRAL_WORDS or bool(LAUGH_RE.match(w))


def is_clearly_english(w):
    base = base_word(w)
    if base is None or is_neutral(w) or base in NEUTRAL_WORDS or base in SHARED_WORDS:
        return False
    return base not in learned_words or len(base) > 3  # short learned words can be foreign ("alt")


LEARNED_FILE = os.path.join(HERE, "english_learned.txt")
learned_words = set()  # the words from that file, plus the ones learned since the start
LAUGH_RE = re.compile(r"^([mbw]?[aeiou]?(h[aeiou]){2,}h?|(ha|he|hi|ho|ja|je|xa|ah|eh){2,}h?|l+o+l+|lmf?a+o+|x+d+|rofl)$")


def is_english_word(w):
    return len(w) == 1 or bool(LAUGH_RE.match(w)) or base_word(w) is not None


def base_word(w):
    """The word in ENGLISH_WORDS that w is a form of, or None.
    requesting -> request, attacked -> attack, tanks -> tank, flies -> fly"""
    if w in ENGLISH_WORDS:
        return w
    for suf, rep in (("ing", ""), ("ing", "e"), ("ed", ""), ("ed", "e"), ("es", ""), ("ies", "y"), ("s", ""), ("ly", "")):
        if w.endswith(suf) and len(w) > len(suf) + 2 and w[:-len(suf)] + rep in ENGLISH_WORDS:
            return w[:-len(suf)] + rep
    return None


def load_learned():
    try:
        with open(LEARNED_FILE, encoding="utf-8") as f:
            learned_words.update(line.strip() for line in f if line.strip())
    except OSError:
        pass
    ENGLISH_WORDS.update(learned_words)


def learn_english(text):
    # Gemini said this ASCII message was English: remember its words so next time it's skipped for free.
    new = {w for w in re.findall(r"[a-z']+", text.lower()) if len(w) > 1 and not is_english_word(w)}
    if not new:
        return
    learned_words.update(new)
    ENGLISH_WORDS.update(new)
    try:
        with open(LEARNED_FILE, "a", encoding="utf-8") as f:
            f.write("".join(w + "\n" for w in sorted(new)))
    except OSError:
        pass


load_learned()


def translate_later(entry):
    try:
        fill_translation(entry)
    finally:
        entry["pending"] = False
        incoming.put(None)  # tells the window that a translation is ready
    log(f"{entry['sender']}: {entry['msg']}"
        + (f"  ->  {entry['translated']}" if entry["translated"] else ""))


# ---------------------------------------------------------------- global hotkeys

MODS = {"alt": 1, "ctrl": 2, "control": 2, "shift": 4, "win": 8}
NAMED_KEYS = {"space": 0x20, "tab": 0x09, "home": 0x24, "end": 0x23, "insert": 0x2D,
              "delete": 0x2E, "pageup": 0x21, "pagedown": 0x22, "`": 0xC0}


def parse_hotkey(text):
    """'ctrl+shift+t' -> (modifiers, virtual key code), or None if it can't be read."""
    mods, vk = 0x4000, None  # 0x4000 = MOD_NOREPEAT: holding the keys fires once
    for part in text.lower().replace(" ", "").split("+"):
        if part in MODS:
            mods |= MODS[part]
        elif len(part) == 1 and part.isalnum():
            vk = ord(part.upper())
        elif re.fullmatch(r"f([1-9]|1[0-9]|2[0-4])", part):
            vk = 0x6F + int(part[1:])
        elif part in NAMED_KEYS:
            vk = NAMED_KEYS[part]
        else:
            return None
    return (mods, vk) if vk else None


def hotkey_text(vk):
    """The keys held down right now plus this one, as 'ctrl+shift+t'. None if it can't be a hotkey."""
    keys = {code: name for name, code in NAMED_KEYS.items()}
    keys.update({0x6F + n: f"f{n}" for n in range(1, 25)})
    key = keys.get(vk) or (chr(vk).lower() if chr(vk).isalnum() and vk < 0x5B else None)
    held = [name for name, code in (("ctrl", 0x11), ("alt", 0x12), ("shift", 0x10))
            if ctypes.windll.user32.GetKeyState(code) & 0x8000]
    if not key or not (held or 0x70 <= vk <= 0x87):  # a letter alone would stop working everywhere
        return None
    return "+".join(held + [key])


def hotkey_free(text):
    user32 = ctypes.windll.user32
    if not user32.RegisterHotKey(None, 99, *parse_hotkey(text)):
        return False
    user32.UnregisterHotKey(None, 99)
    return True


def hotkey_thread(combos):
    """Listens for system-wide hotkeys, even while the game has focus.
    combos: {name: "ctrl+shift+t"}. Each press puts its name in the commands queue.

    Windows gives a claimed hotkey to this app only, so Ctrl+Shift+T would stop reopening
    tabs in the browser. So the keys are claimed only while hotkeys_on is set."""
    user32 = ctypes.windll.user32
    names = {}  # id -> name, for the hotkeys claimed right now
    reported = set()  # taken hotkeys are reported once, not on every return to the game

    def claim():
        failed = []
        for i, (name, text) in enumerate(combos.items(), start=1):
            parsed = parse_hotkey(text or "")
            if parsed and user32.RegisterHotKey(None, i, *parsed):
                names[i] = name
            elif text and text not in reported:
                reported.add(text)
                failed.append(text)
        if failed:
            commands.put(("hotkey_failed", ", ".join(failed)))

    def release():
        for i in names:
            user32.UnregisterHotKey(None, i)
        names.clear()

    user32.SetTimer(None, 0, 200, None)  # wakes the loop below to check hotkeys_on
    claimed = False
    msg = wintypes.MSG()
    while True:
        wanted = hotkeys_on.is_set()
        if wanted != claimed:
            claim() if wanted else release()
            claimed = wanted
        if user32.GetMessageW(ctypes.byref(msg), None, 0, 0) <= 0:
            break
        if msg.message == 0x0312 and msg.wParam in names:  # WM_HOTKEY
            commands.put((names[msg.wParam], None))


def force_foreground(root):
    """Pull the overlay in front of the game and give it the keyboard."""
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.GetParent(root.winfo_id()) or root.winfo_id()
        if user32.SetForegroundWindow(hwnd):
            return
        # Refused: borrow the game's input queue for a moment so Windows allows it.
        fg_thread = user32.GetWindowThreadProcessId(user32.GetForegroundWindow(), None)
        me = ctypes.windll.kernel32.GetCurrentThreadId()
        user32.AttachThreadInput(me, fg_thread, True)
        user32.SetForegroundWindow(hwnd)
        user32.AttachThreadInput(me, fg_thread, False)
    except Exception:
        pass


# ---------------------------------------------------------------- updates

def version_numbers(version):
    return tuple(int(n) for n in re.findall(r"\d+", version))


def github(url, timeout):
    return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "wt-chat-translator"}),
                                  timeout=timeout)


def find_update():
    """(version, address, SHA-256) of the latest release, or None if this is the latest."""
    with github(f"https://api.github.com/repos/{REPO}/releases/latest", 15) as r:
        release = json.loads(r.read().decode("utf-8"))
    version = release["tag_name"].lstrip("v")
    if version_numbers(version) <= version_numbers(VERSION):
        return None
    for file in release["assets"]:
        digest = file.get("digest") or ""
        if file["name"] == f"wt-chat-translator-{version}.zip" and digest.startswith("sha256:"):
            return version, file["browser_download_url"], digest[7:]
    raise ValueError("the new release has no download yet")


def install_update(version, url, sha256):
    """Swaps in the new script. The old one stays next to it, as wt_chat_translator.py.old."""
    if not url.startswith(f"https://github.com/{REPO}/releases/download/"):
        raise ValueError("unexpected download address")
    with github(url, 60) as r:
        data = r.read()
    if hashlib.sha256(data).hexdigest() != sha256:
        raise ValueError("the download is damaged")
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        code = z.read(f"wt-chat-translator-{version}/wt_chat_translator.py")
    compile(code, "wt_chat_translator.py", "exec")  # never swap in a script this Python can't run
    me = os.path.abspath(__file__)
    shutil.copyfile(me, me + ".old")
    with open(me + ".new", "wb") as f:
        f.write(code)
    os.replace(me + ".new", me)


# ---------------------------------------------------------------- window
#
# The window has two looks:
#   compact - while you play: just the last few messages. No buttons, clicks go through to
#             the game, and it disappears when the chat goes quiet.
#   open    - after the reply hotkey: the whole chat, the reply box and the settings menu.
#             It goes back to compact when you return to the game.
# It's only drawn over the game, never over other apps.

BG, FIELD, FG, DIM = "#12161b", "#1f262e", "#f0f2f4", "#8a95a1"
ALLY, ENEMY, ALLCHAT, SQUAD = "#8bbcff", "#ff8a8a", "#ffb85c", "#bda4ff"
GOOD, WARN = "#9fe39f", "#ffb36b"
OPEN_ALPHA = 0.97
COMPACT_LINES = 5     # most messages shown while you play
COMPACT_SECONDS = 60  # messages older than this are only in the open panel
GAME_CLASS = "DagorWClass"  # what War Thunder calls its window
CLICK_THROUGH = 0x20 | 0x08000000  # WS_EX_TRANSPARENT | WS_EX_NOACTIVATE

win = ctypes.WinDLL("user32")  # own copy, so these types don't affect other callers
win.GetForegroundWindow.restype = wintypes.HWND
win.SetForegroundWindow.argtypes = [wintypes.HWND]
win.IsWindow.argtypes = [wintypes.HWND]
win.MonitorFromPoint.argtypes, win.MonitorFromPoint.restype = [wintypes.POINT, wintypes.DWORD], wintypes.HANDLE
win.GetAncestor.argtypes, win.GetAncestor.restype = [wintypes.HWND, wintypes.UINT], wintypes.HWND
win.WindowFromPoint.argtypes, win.WindowFromPoint.restype = [wintypes.POINT], wintypes.HWND
win.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
win.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
win.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
win.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.LONG]


def owner(hwnd):
    """Whose window this is: 'game', 'us' or 'other' (None if there's no window)."""
    if not hwnd:
        return None
    pid = wintypes.DWORD()
    win.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if pid.value == os.getpid():
        return "us"
    name = ctypes.create_unicode_buffer(64)
    win.GetClassNameW(hwnd, name, 64)
    return "game" if name.value == GAME_CLASS else "other"


def game_folder(hwnd):
    """Where the game is installed: the folder above its program that has the language file."""
    pid, size = wintypes.DWORD(), wintypes.DWORD(1024)
    win.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                    ctypes.POINTER(wintypes.DWORD)]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    process = kernel32.OpenProcess(0x1000, False, pid.value)  # only allows asking for its name and path
    if not process:
        return None
    path = ctypes.create_unicode_buffer(size.value)
    ok = kernel32.QueryFullProcessImageNameW(process, 0, path, ctypes.byref(size))
    kernel32.CloseHandle(process)
    folder = os.path.dirname(path.value) if ok else ""
    for folder in (folder, os.path.dirname(folder)):
        if folder and os.path.exists(os.path.join(folder, "lang.vromfs.bin")):
            return folder
    return None


# ---- the icon next to the clock

TRAY_PNG = "iVBORw0KGgoAAAANSUhEUgAAACAAAAAgCAYAAABzenr0AAAES0lEQVR42rWXX2hbVRzHv79zzr25abs0mboxBWGCLyrqUJxvbVGxa9UXSZ+EIcjwQZxD6YMvd3mcDnGIexGcID6sfRKZLfZhBhmIoO5B6zacjIm6P9oluWmae8895+dDkjZt2rRJ0x/cEHJyzvf353Pu+R3CGvN9Ft8CovzPj4Qe2sC+J3gYsLkc2Y3+Q9ksS+yw+T4LgJeDq39hAogBYPzD4oNgd5hZ38vG1MfFNiQtSEoWwrlpWee/Ppb6rVmTACYwMHQcsj8VnBRCvS4TycRORG/CSmzZnlksDryZzyEEA+T7LHI58KH3i2e9wcFsWCoywGZH8s+QiVSaqkFhthKkXxwGLAHA2HsLryQGM59Xg0JEgAMQUaM43L0e1T9W1mBmZu0NZtxqqfjGzDvpj0WtGuKI0daCIRviUVx7aBvi2gChBmgFOQIJGYexBfBaNjsladT/NyUG1CWh3H02DpkEkY6B+zICR59PItMvGlO3nul6xMGSxUdzVfxx28BVjd+ZSSiyxhRsGD2kluC6/TAKqM0SBFQixrOPuHjsfrXNoguMP+7ixLkKPIdgeFWKpGTlKpVYXWXLQNIl5C9FeHK/QrqPlmvZaQbKVcbcLxGSTm3dFvccsFpvsquAa7ctjn1Rbkpdm3rXQSMiEAHWMlY4YiQc2nANtcF2AagGUSe7ILYMY1cEBaGt+LoOEAENCN/aIoRcz1yoGZ/kq/j5mobnECxvHkCLA80QPtoFhBNPufj+d42kiwbXnTnQFYQMWACRBr78KYIrt166jiFcCxw3DcYGWNIMz6V1qe8phGuBaziXdLYu3hWEGwHHXBuzHZ4dKg6JEk53EDYDZ7s4tKwGKScZayYy7SBctQ23Adyaw8oq12gCQGMn71xQ3q6DuhowgSRR7RRzJNCcnVUMNIDb5EXTihdb5fYjjhbnK8HFA6Je0k+lIwUYBnWwE04t6qpe/zFcA67j6Jlj5TkCLD7L50Zi8n0W8w+DFq8XvkrsSh+qBgVLtSwDIEXrR8EAOu6amEFeKi3DoPSddVLPHVyAJnCtQ336gz+9uyhzmoQ8LN0kgQFdLbUUmNkyCUlOMtUFdCGsic8aWT0ye/TuEpippSsePVU+oCCescY8AGNehRAe2DbErXQ8YXUUgvgMmEKAASLerC+QUt2wNjp/7u30D/XFCETclGEm3wctXxwIGDtx5z9Szm42mhlspeNJgMpxFL48O5n+ptt7Qe44uOF0S4mzUyxv/QpK7g4yFNnLQqoMmyiWbp9i5gUTlV6amdx7Ieuze2uZla3Znvlpnp6eMC2N65oiE4h4/HQhYxdxlQQNSscTbO3fYVQan5vce3HIZ5XPUdyLTl2073RYO8mUYGOumkow0mvxtg4YHRsA9xi9dDkqL4zMvLvnypB/vqfiG5+GANh4/YCeCxZuHs7n9t/ITrGcnuiteFt7wf+rb/TUlcTKjXZn7H9rpGV5eUlUUwAAAABJRU5ErkJggg=="
WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
win.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
win.DefWindowProcW.restype = ctypes.c_ssize_t
win.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD] + [
    ctypes.c_int] * 4 + [wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
win.CreateWindowExW.restype = wintypes.HWND
win.CreateIconFromResourceEx.argtypes = [ctypes.c_char_p, wintypes.DWORD, wintypes.BOOL, wintypes.DWORD,
                                         ctypes.c_int, ctypes.c_int, wintypes.UINT]
win.CreateIconFromResourceEx.restype = wintypes.HICON


class WNDCLASS(ctypes.Structure):
    _fields_ = [("style", wintypes.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HICON),
                ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR)]


class NOTIFYICONDATA(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND), ("uID", wintypes.UINT),
                ("uFlags", wintypes.UINT), ("uCallbackMessage", wintypes.UINT), ("hIcon", wintypes.HICON),
                ("szTip", wintypes.WCHAR * 128), ("dwState", wintypes.DWORD), ("dwStateMask", wintypes.DWORD),
                ("szInfo", wintypes.WCHAR * 256), ("uVersion", wintypes.UINT),
                ("szInfoTitle", wintypes.WCHAR * 64), ("dwInfoFlags", wintypes.DWORD),
                ("guidItem", ctypes.c_byte * 16), ("hBalloonIcon", wintypes.HICON)]


class Tray:
    """The icon. A click puts "tray" in the commands queue, a click on a notification "notification"."""
    CLICKED = 0x8001

    def __init__(self):
        self.data = None
        self.ready = threading.Event()
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        self.restarted = win.RegisterWindowMessageW("TaskbarCreated")  # Explorer restarted: add the icon again
        self.proc = WNDPROC(self.on_message)
        cls = WNDCLASS(lpfnWndProc=self.proc, lpszClassName="WTChatTranslatorTray")
        win.RegisterClassW(ctypes.byref(cls))
        hwnd = win.CreateWindowExW(0, cls.lpszClassName, "WT Chat Translator", 0, 0, 0, 0, 0, None, None, None, None)
        png = base64.b64decode(TRAY_PNG)
        self.data = NOTIFYICONDATA(
            cbSize=ctypes.sizeof(NOTIFYICONDATA), hWnd=hwnd, uID=1, uFlags=7, uCallbackMessage=self.CLICKED,
            hIcon=win.CreateIconFromResourceEx(png, len(png), True, 0x30000, 32, 32, 0),
            szTip="WT Chat Translator")
        for _ in range(30):  # right after signing in, the taskbar may not be there yet
            if self.send(0):
                break
            time.sleep(2)
        self.ready.set()
        msg = wintypes.MSG()
        while win.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            win.DispatchMessageW(ctypes.byref(msg))

    def on_message(self, hwnd, msg, wparam, lparam):
        if msg == self.CLICKED:
            if lparam in (0x0202, 0x0205):  # left or right button up
                commands.put(("tray", None))
            elif lparam == 0x0405:
                commands.put(("notification", None))
        elif msg == self.restarted and self.data:
            self.send(0)
        return win.DefWindowProcW(hwnd, msg, wparam, lparam)

    def send(self, action):  # 0 = add, 1 = change, 2 = remove
        return ctypes.windll.shell32.Shell_NotifyIconW(action, ctypes.byref(self.data))

    def tell(self, text):
        """A Windows notification."""
        if self.ready.is_set():
            self.data.uFlags, self.data.dwInfoFlags = 7 | 0x10, 0x84  # with our icon, and not in quiet hours
            self.data.szInfoTitle, self.data.szInfo = "WT Chat Translator", text[:255]
            self.send(1)
            self.data.uFlags = 7

    def remove(self):
        if self.data:
            self.send(2)


# Small flag pictures (21x14 PNG) for the chat and the language menu. Windows has no flag
# emojis: it shows the two letters instead.
FLAG_PNG = {
    "en": "iVBORw0KGgoAAAANSUhEUgAAABUAAAAOCAMAAAD32Kf8AAAAkFBMVEX////27/Hv4efh4enr2eDK1OHzxcvWxMn1sbnXur/FxdGlvdbupK7nnqrxmqTpkp7nh5Tleoe/naqDnbrGdYRxjLJac6DUTF7XOlHRMkrQKUHQJT/LITvJFjHIESzHDivGBybFAyPDAiLFASHEACDCACC7QVQ+U4MnQHfABSSfJEAhNGsUNHYTKmoPGl8ABFTK6D4FAAAA30lEQVR42lWQ246EIBBEWwV1RAXCgNdhxRnReOP//25hHjbZh0pXn1TSqQbbYHkcx1bY3Wabdwo/d8iaMcWbu5J2HuLTnSTtmwesuHzxSN6e9vGlIq5rrOB2KmvHnIQs8sEuk+4GKRWBkkfQmRGAV0CUlFDleelVVcM00mBKL9iXZTafjzE/Wptg5mXZA1388v7St6dLoLSuKaMVZeP04szPAEAISQAx9L0WsRSIFAIupzCfWJF0ZoiLWjeJchesBPUtEqFbj04Zh6orFExTvP413nCpeQbWPsS/74jM2l/mQRqaDRZsBgAAAABJRU5ErkJggg==",
    "ru": "iVBORw0KGgoAAAANSUhEUgAAABUAAAAOCAMAAAD32Kf8AAAAQlBMVEX////7/P7f39/c3d6ZsNuSpMQjTZ0gS6GPQ1UiSpu/QDa9QDggQJjJPzAEPKfiKhbVKx7SKyCUL0cAOq0DOaQAK6AdCUVjAAAAQElEQVR42nXKyQGAIBAEwXaRawFv80/VAAbrXdgMhjLCosLPjauK9Fd10qYS9VGVfKtMuVRh7GrQTtXwQzk+8wF1rgxwI532xQAAAABJRU5ErkJggg==",
    "uk": "iVBORw0KGgoAAAANSUhEUgAAABUAAAAOBAMAAAAyKEr9AAAAMFBMVEX/2QD/1wD+1gHuzgzfwiDfwSDewCDSuiksaKAgYqggYakgX6sRYKsBWLYAV7cAVbrTDyI+AAAARUlEQVR42mNcxQAD31hYHGDsTUwMCIDMZnn/Hsb8wKKkBGMrsJzlhbEvsDxPh7FtWc6ehbF5WZQeIdQjmYPTLhYXGPM3AFUZEAcbBi0UAAAAAElFTkSuQmCC",
    "pl": "iVBORw0KGgoAAAANSUhEUgAAABUAAAAOBAMAAAAyKEr9AAAAJ1BMVEX//////v797/Lf39/f3t7d09XGO1beJEnFL03ELErcFT3cFDzbEDngsR5kAAAARElEQVR42mM0ZoCBvwwGcLYBEwMCILNZBAVhTAGW9+9h7A8sSp9gbAUW0VAY+yWLKdzQIyzv7iHUMwpiNR/Frr9n4WwABuENAq8e1LoAAAAASUVORK5CYII=",
    "de": "iVBORw0KGgoAAAANSUhEUgAAABUAAAAOCAMAAAD32Kf8AAAAQlBMVEX/2gD/zgD/ywDfwyDfuiDfuCD1jwDXiyDFISDRICDEICDDICBiICAiICAgICDdAgDsAADbAADaAABYAAADAAAAAAC2b+WWAAAAP0lEQVR42nXKxwGAMAwEwQXLOIvcf6sUcGbeg8/gr3LGo8bP7bfqlEMV2qUaeVeZeqpK2lQioAJxVRFblGEzH9M2Dev3/4vaAAAAAElFTkSuQmCC",
    "fr": "iVBORw0KGgoAAAANSUhEUgAAABUAAAAOCAMAAAD32Kf8AAAATlBMVEX//////v7+/v/+8vHu8/nf39/f3t7e3t/e1dTS1tosaJ8RYaogYJsgX5vUWlIgXZkBVqTwTkPTUUjTUEfTTkTvQjbvQTXvPjEAVaQAUqI5U3oVAAAANUlEQVR42mPgBQIefi5OVnZWNlYOPhEhYSBg4JWQkBCQ5GZhYGJgZGAWFBcVExMbkaLYQgcAe3EPyQLiKAgAAAAASUVORK5CYII=",
    "es": "iVBORw0KGgoAAAANSUhEUgAAABUAAAAOCAMAAAD32Kf8AAAAilBMVEX40AD3zQD3zAD2zAD2ywD1yQD0xwDzxQDzxADywwDywgDxvwDwvQDwvADvuwDvugDYuCDUryDUrSDkoAXjnQbimgbhmgbflAfdkAfbiwjaigjOaw26byrOag7Oag3Nag7NaQ63NBagMjS2MBafLzSyJxiwIhmbJjWrGBunDhymCxylCR2lCB2kBh08eVXAAAAAgElEQVR42m2QyRKCMBBEG01cgECIu2QIAorr//+eUx5Sscg7zFT1Ybp7MMRAd5/SYXxPGWHJkWtbHuSx0GIuZkDCy6NhVJFuLv1hVSiPQZXli/3zc5Z55ql+6u7xOv2rRpXr7fV2XJbhBS3YR8rQjN0skWvqugmCcbJ4i3jj6He+PSoeSFxiHOwAAAAASUVORK5CYII=",
    "it": "iVBORw0KGgoAAAANSUhEUgAAABUAAAAOCAMAAAD32Kf8AAAATlBMVEX////+//7//v7u+PL88fHf39/e397f3t7S2tXd1NQskl4RmVMBkkcAkkbROUXOLDjOKzfNJzS8SlO6QUq6QEm5PUcgjVUgjVQgjFIAkEOsTzXAAAAANUlEQVR42mMQBwIxCS4OVjZWdlZOIVFhESBgEOfl5eWR5GZmYGRgYmDhE+QXEBAYkaLYQgcAKC4NjwjlKMMAAAAASUVORK5CYII=",
    "pt": "iVBORw0KGgoAAAANSUhEUgAAABUAAAAOCAMAAAD32Kf8AAAAkFBMVEXx7lf//gD/9gDr1FH/3gD6xQL2sAT4pwHxkQaVuRiKihztewcjb0oedEQEdDofbkMPbjYJazcGazgFazgEajgAaz/jSl/hRgzpRwrgOijnNgzDISqaNjNxOSIJaDdlKSYFZzgBaDkAZzoBYjvVFRvbBg7WBQ/qAwvaAw7ZAw/qAgvaAg7ZAg7kAAzZAA7XAA+doHW+AAAAiElEQVR42m2QUQ+CIBRGgUkpWSMxcTQNc9hVnP7/f9dstC7N83gevt1zSR5o7giSlxvtpZkG/yVY1d4e0wCxVZ09C7N6wFZZmTFGUweAbNFn3GiTnFb3s6qT7FiRivM5bMTWI7stJFrXLMULZWElp5Qe3AjRZc+rEPW4wF+F3an4FL+i4r3vvAEcMCAW4tPvtwAAAABJRU5ErkJggg==",
    "tr": "iVBORw0KGgoAAAANSUhEUgAAABUAAAAOCAMAAAD32Kf8AAAAkFBMVEX/////+/v97O36ztH4wcTzmp/ykpfxhIvvcHjrS1PpQkzpP0nnLjnKKTLKKDLKJzHmIi3mICvlHCfkGCPlFiPkFCHkERzkDhvjDhrjDRrjDRnjDBnjDBjjCxjjCxfjChfjChbjCRfjCRbjCBXiCBXjBxPiBhDiBRLiBBLiBBHiBBDiAg/iAA3hAAjhAAbhAAKdEI8IAAAAoUlEQVR42lWQ2RKCMBAEg5xqBATkcFkjiTFyKP//d8YCrKQf+2FmZ0myEMeJAUmYBhvx4sA2FgvyXaXV1FkWVOHv3GDfshb/FkXpkqgsaSFULzZbf0ISzh2X8/FwvojVwug5dGjwlvtO8IQtYXQJ7a94z0z7S4jmBh9WAspctw0qLbjRpoNTz9GX1QzQXNFPGc1GjtY2BqAmaS1ev3My3/MFl7YbpcPEG9MAAAAASUVORK5CYII=",
    "zh": "iVBORw0KGgoAAAANSUhEUgAAABUAAAAOCAMAAAD32Kf8AAAAkFBMVEX/6wD/4wD+2wD80QH5wQP2swT1pwX0oAXvhAjteAnqaAvnWgzmVgzmVQzkSw3jQg7iQA7iPw7HQSzGQCzGPyziPg7GPizhPA7hOA/hNw/GPSzFPCzgNQ/gMg/gMQ/fLhDfLBDeKxDeKhDeKRDeKBDeJxDdJhDdJRDdJBDdIxHdIxDdIhHcIRHcHxHbGxHbGBKY5GIAAAAAm0lEQVR42m3O6Q6CMBBG0bIFBCqoWBDZOlMKVZb3fztJ1NpE7s+TyZchbKtkWXlmRoQBx4pj7QUT4CdGsmGRfreIIOrxp/drHFohTdfUjZ7w1bLyLdvyK1kcEqU1eyiHOGrkDS2EXrhM1KNePM2JHc5c38q8XdtcxMdT3esFBoNohWrcYDF+YAiAgDy9CTD13SgR/xVgT8023esFIiQg+jkd3LMAAAAASUVORK5CYII=",
    "ja": "iVBORw0KGgoAAAANSUhEUgAAABUAAAAOCAMAAAD32Kf8AAAAkFBMVEX//////v7//f7+/f3+/P3++/z9+fr89Pb78PP55+z45On34+ff39/r3uHf3d7e3d3e3N301Nvxy9Ltvcbkl6negpjYa4TRU2/RUG/OSGTMPV/KPFnLOVzILFDAFDq8CC++BzO+BjO9AzC9Ay+9AjC8AS68AS28AC24AiG5ASS6ACi6ACa4ACC2ABu2ABq1ABlhadCzAAAAlElEQVR42l2Q4Q6CMAyEW0QFIU5AM0URQbCITN//7Vw2yxbvx3r9kt66QcraCjF7SMEIQ30s0DZMdZvkiamOIkSyHmsZQ+AoBqvyQz2pKkKc6RL2qunpcXsftGcaghxaIro/SxPB9PijF/hL0LRRfgLiulJd203X2LtNh21O4/Q6Z/5mZvusyMFCcC9GO8OUJXbud75YFwxPCx4ClgAAAABJRU5ErkJggg==",
    "ko": "iVBORw0KGgoAAAANSUhEUgAAABUAAAAOCAMAAAD32Kf8AAAAkFBMVEX////+/////v7+/v7+/f39/v/9/f79/f38/f7+/Pz8+/z7/P339vb08vLy6Oje5ezV4/Lf39/429ze3t7d3d3a2trR1Ni/w8jJpqmgoKCMl6ifjI2CgoJpfJlqamrURU+5MkXSJS7IHStjY2NiYmJeXl5zTFVSUlJPT09OTk47WH0FTKU5QYYURpsARKEAOppv8DMTAAAA10lEQVR42mXQwW6DMBAE0CFLcAk4wRi7OFAwEMtBJuL//64m7aFS57ZP2pVmIYT4FH9zTGign6YknPI8P4FK89TRGu4W3+OCIxf0fnG8gVSD84oS3rYtBynvBiUhwTsDVo/zPI/1Gabj0QTFzfQ8znaappHSOJGAABFDFc1um62REuGtrEC1WbuFsNXI2VuPCxl77SGE/ZVnPxckmDFIdNj3PegExrBo8tq7VROq+9e9AunV9VeJplwefqDfFjT4x1LGblBrdyNkxUeRgW7dqqIJ+e87UnwD5moUCAc7o6QAAAAASUVORK5CYII=",
    "id": "iVBORw0KGgoAAAANSUhEUgAAABUAAAAOBAMAAAAyKEr9AAAAKlBMVEX//////v787/Df39/f3t7d09S8OEe6LT26LDzRITW5KTnOEifOESbNDSK4qu5lAAAARklEQVR42mPsYICBHywsDjD2FiYGBEBms7x/D2N+YDFSgrENWPa8gbGPMwZdgLH1WO7dg7H5WAQFYWwBZHNw2cVoDGf+BQBVLQ+rrLTGugAAAABJRU5ErkJggg==",
    "ms": "iVBORw0KGgoAAAANSUhEUgAAABUAAAAOCAMAAAD32Kf8AAAAkFBMVEX+19T919T61dP509P209P20tL40dH20dHy0NL3033bzM36zQLfv4HyxAXJrImHbjFxXE6tRlJkUnS/QULGMjK8MjJ/N0DeLi7VLi/VLS7VLC3ULS7TLS7SLTC7Gya1FyW0FiZLHVIoH1ghIm0gIHIgIG4iIGogIGwgGFsWEWACAmkAAGwAAGoAAGgGAF4AAF8GnrHGAAAAlElEQVR42m3N2w6DIBBF0aE3DcZgtKbYG8UCSgX9/78rSLQkdj2e7MxAp6SQnVJK8HO9AGV6QvRgzVTu00OAQeqcaM2L1vDLowkqEEVmhzbPyFie0iTAIEhmjV8/rqVBBbJ3g78wxe17aOdv1sStGic7zuK2Zoy9mPekzdpihACQt0uSta3uixulv/a45drrlmv/+QI1bBgmvEqwswAAAABJRU5ErkJggg==",
    "th": "iVBORw0KGgoAAAANSUhEUgAAABUAAAAOCAMAAAD32Kf8AAAARVBMVEX////f39++u8Xhtr7IqK6urLOqp7TYoavCmKCfnadEQVlDQVk5NlCcNUegDSafCSOYKTyXJjo3NE4wLU0vLUwiHkAfGz6RN9XBAAAAQklEQVR42nXQiRGAIADEwKCgfMqj0H+pFnC4FWTCtUK9VcXuymJQhnCoQJ+qEx8VSa9K5KEyblPup8yfytOKaizvfH36DJZkcA2fAAAAAElFTkSuQmCC",
    "vi": "iVBORw0KGgoAAAANSUhEUgAAABUAAAAOCAMAAAD32Kf8AAAAkFBMVEX//wD//gD+/AD++QH+9wH41Qb30Qb3zwf3zwb2zQfxrwvumQ7tlA7riBDqhRDqghDmahTiVBfhTRjgRxnfRBnePRrDOzXdNRvdNBvcMxvcMhvbKx3bKhzbKRzaJx3aJh3aJR3aJB3aIx3ZIh3ZIR7ZIR3ZHx7ZHh7YHB7YGx7YGh/YGh7YFx/XFR/XFB/XEx/pBmswAAAAhElEQVR42m2PSRaCMBBES1QQHEAkOKDdIUwKKve/ndklEWrR/d7fVH3kc0Eup7GpmlAmlvu71Nei3HZvsTp9upYN5Uqk1x22t1RUbGid+cAC8LPaUElPirylF+lvtxVjAiAZC2cD9cH6GG4GcjY0lwN9VXxu2LHgQT3KF/+7aQEm4zaXH9zUH0lvcrWhAAAAAElFTkSuQmCC",
    "cs": "iVBORw0KGgoAAAANSUhEUgAAABUAAAAOCAMAAAD32Kf8AAAAkFBMVEX//////v79/v78/P33+fv87+/67u/e5Ozf39/Z3N/Mz9aAnblCa5kqV4QuU30sU34tTHkWSYAGSYUCSYYTR38SRn4TRX0RRX4LRoHcIyjaJCrZJCrXFRvYFBnXFBrlERTeExfDOz/BLzTBLzPNIibUFRzWFBrWEBa8KjKeKTtXMVgfQncTRH0KQXwGPHgAN3XQ1lslAAAAj0lEQVR42l3K2RaCIBRA0ZuWoeJAmtcmVIxKQ/3/v6vMRcF+POsADYhPbJBGAYADBgLxMIZrcK2a5PlEfXAcsyKyEUMAd6XNFXOc6NZ+EfdsZKHnbRb+t6Iqh/5wOi6auRZFlj6qu9Z+qip3Pa/lWROQFCp7dtVF8p8W4jLrZSVv3KjRe6z/x7mm3VWI1vICBSAWDjL6umMAAAAASUVORK5CYII=",
    "hu": "iVBORw0KGgoAAAANSUhEUgAAABUAAAAOCAMAAAD32Kf8AAAAQlBMVEX////9/f3+/Pzf39/e3d3d3d1/m4Xif4jJf4Z/lINWdV1VdFy7QU26PkpJclJNbVRHcFA8Z0bPLDzOKTm4M0DLGivcl/f3AAAAQUlEQVR42nXMiQGAIAwEwVVAgRDxwf5btYDDKWDwGfxRTrtVY7xqkHeVCahAXFUkLSr9DGVThX6pTj1UxU5l2MwHkToL1nuA9qcAAAAASUVORK5CYII=",
    "sv": "iVBORw0KGgoAAAANSUhEUgAAABUAAAAOCAMAAAD32Kf8AAAAkFBMVEX/0gD/0QD/0AD/zgD/zQH/zAH+zAL8ywT5ygX2yQjsxQ7rxQ/hvh3fuiDMsyubpkOYpUSYpEaPnlCAnFR/m1V/l1szd5EmeI8jcZsid5EhcJwgb50gb5wgbqAgaqYUcpoRcZwGbaMEbKQEaqcCa6YBa6cBaqYAaqcEaakAaKoAZ6wAZLIAY7MAY7IAY7EAYbdZDzxyAAAAjUlEQVR42pXQTROCIBAG4CXLrGYTSc0iUbGiEuL//7u2GfSUh57LzryH/QIp5aUu94hlfZYjkMbcn+02Sk6vqwnm0krrrm8oPT46HVSgrHXe7KKk9YMNFBR5fsjFZrkWVIMCEAhbxTGDCQKyL0oXbIIgOOdZSh3SjI8EKOfe/kbTGj+4QM1s9s9tP7/zAS0PHJTVo+5jAAAAAElFTkSuQmCC",
    "ar": "iVBORw0KGgoAAAANSUhEUgAAABUAAAAOCAMAAAD32Kf8AAAAkFBMVEW31sav0b+u0b+t0L+pzbuhybWMvKSFuZ99tJh8tJh8tJd6spVzrpBuq4xtq4xtq4tkpoRSm3Y3jGAyiVwxiFwif1ARdkMRdkIgcUcQdUIGbzoFbzkEbjgDbjcCbTcCbTYBbTYBbDYBbDUAbDYAbDUAazQAazMAajIAaTIAZy4AZi0AZSwAZSsAZCsAZCoAYid2/9OeAAAAj0lEQVR42m3O2xKCIBCAYcJyCCLGQ2gHEW0pw9L3f7sGRerC7/Kfnd1F5RpUAkCjG0+DM9X7M+jMUtvHWRaymMiL8bUak8ORC86FECz91HOt32nMKCWEkj0R422uyiZo623YUPlroK5BFX4AsMOiD1V3MY6wE+GdMq2fNacsz5w8y5vfhle/sH97dR34uuYLEw0f8R11EssAAAAASUVORK5CYII=",
    "nl": "iVBORw0KGgoAAAANSUhEUgAAABUAAAAOCAMAAAD32Kf8AAAAQlBMVEX////8/f7++/zf39/d3d7e3N1rfqJkfq7Od366eX47Vok4VIijOECiNT6vICuuHCioDBmeKTIvTIMkSI0hRosUO4TGJSvHAAAAQUlEQVR42nXMiwFAMBAFwSUfksshQf+tKuDFFDD4DH4qpx2q0S/VKbsqBFQgrSoRFxV/hrypzHjVoN6qYo8ybOYD5n8L+GypNV4AAAAASUVORK5CYII=",
    "ro": "iVBORw0KGgoAAAANSUhEUgAAABUAAAAOCAMAAAD32Kf8AAAAV1BMVEX/1BT91Bb80Rb80Bb70Bb5xBfrxh3fvy/dvzDdvDDcvDDQtDXaszEsSHogQX8gQH+8NjsgPoARNni6LTy6LDwBLH/RHiXOEibOESbNDia5KjwAK38AKIGcdQczAAAANUlEQVR42mPgBwI+QV5udi5OTg4eASlhESBg4JeWlhaVEWJjYGFiZmQVkxSXkJAYkaLYQgcAOC8Sp8pFGPMAAAAASUVORK5CYII=",
    "bg": "iVBORw0KGgoAAAANSUhEUgAAABUAAAAOCAMAAAD32Kf8AAAAQlBMVEX////7/f3f39/c3d2Z1cWSv7MglXYEmHAAnHMDlW3APC3KNynTKBPWJhLjHw0jknSPVkKVSC6+Pi4ij3Egi2sAj2QvEPmFAAAAQElEQVR42nXKUQJAIBBF0WtSmFAq+9+qBbyc74PNYCgjLCr83LiqyHjVoGyq0A/VSbtK1EdV8q0y7VQNv5TjMx9JDgnZx6y37wAAAABJRU5ErkJggg==",
    "sr": "iVBORw0KGgoAAAANSUhEUgAAABUAAAAOCAMAAAD32Kf8AAAAkFBMVEX////+/v7+/Pz8/P3o6u/f39/Q1du2xdW1xdXgqq+xwtSjr77LoaqUormCnLjagYXVbXLeXF3YUVO0SE2YSlYrUXkgTHfYRUfHOD7GNz3DNz7TNjnGNjzDNj2eQlB8OlPTNTjTMjXDMTjBKjC4HCV0LUgTRHgPQngPQHUDQHgDOHEDNW4AQXoAN3UANm8ALWrJeEW9AAAAkUlEQVR42nXN2w6DIBBF0RFDvFuLgXojoigapfj/f1fSoC+163FncgbKO1B2Vl1VVd1dbOWcN6OUcmz4yVYh2oEURUGGVjgl9NacRo8onfsLMK21ycn0yt76xICuq9rzpyTZrlaHAl0WVze1OBSYMdvxXTg24zBIwjCIsf2G4yB0EsDwCwP2LQ8h5PkX/O/2zgeDIxdusHheoQAAAABJRU5ErkJggg==",
    "hr": "iVBORw0KGgoAAAANSUhEUgAAABUAAAAOCAMAAAD32Kf8AAAAkFBMVEX//////fn8/P7/+/v8+/3/+vr+9fb96en/4+T/3t3f39/d3d7f3Nz/wcG8r9PioK/vf3//aGj/ZmZmZqhgYLdeXrb/QkL/ODjFQ2M9Ra8zM5ExMZD/Kyr/JyffIyPfICD/GBj/BAT/AwP/AgL/AAAkJZQbG5gaGpcZGZcYGJYXF5YTEpQQDI8KCpAJCZAGBo5ztFhrAAAAlElEQVR42m3M6w6CMAwF4Arq5D5BRgYKOGQCgrz/27luC4kJ359z2jSFZg80L6MTQnS2N1A/DT3aXm+3LStYu93SFF3TiBIaqUQUfLAe3p3Y6kPoopN7Ljx2UYlCCBx0dPRWJQq2D4e/D1mObnmckCRWiTLov2hZJee8Xxc99VC+NTnN8/yRZiihmoxxGIbR9gqqPT8zLRuelkR8UwAAAABJRU5ErkJggg==",
    "sk": "iVBORw0KGgoAAAANSUhEUgAAABUAAAAOCAMAAAD32Kf8AAAAkFBMVEX////+/f37/P77/P3/+/vf39/X3OSfudqduNqatdijp8KUsdXuho2GqtSGpM9vjcAxY6QeXaMfVp4gUZUPUaMCVKoAUan8SEv4PkLSNTv5KzDdMjbuHifuHSbrHSf7Gh78GR7uHCXsGSLyFR3gEiHnAAW9MkWpK0umHT9wQGsRUKIOTaECR6EBRJwAQpwBOZeJgqPMAAAAkklEQVR42nXKyQ6DIBgE4N+tKiLBFVcqXYJBkfd/u3KhHmq/OUwyGYiuQAS/7Or7gReGoRf4X/++KInTG8b4lsaJg6A6tCHde0BGH04FtFaasFeHdlU7FMpNHYQammm1OSUUbbPn1BT53rROAVLKFSckQ6s8wbjcl4ExNth2Rug554+nDT/10Ash5mmaZnGy65UPH8EXh3i1j3cAAAAASUVORK5CYII=",
    "fi": "iVBORw0KGgoAAAANSUhEUgAAABUAAAAOCAMAAAD32Kf8AAAAkFBMVEX////+/v78/f78/P37/P37+/z5+/3f39/e3t7d3d7d3d3Q2+jI1OTH0+S7yt22xtqxwti2v8uwwdivwNekscJadZ1OcqdNcqZNcaZJaJQ9ZZ43YJs2YJspVZQjSoEgRH0gQn0gQHsgP3oEOIIBNoEANoAANYAANH8AM38AMn4AMH0ALnwALXsAK3oAKnkAKXl4luk2AAAAjUlEQVR42pXQ2Q6CMBAF0Nu6DHXfqGJBQLBiK/j/f2dJavVBHzwvN5lMMguISNA6P513NKEXEMAxM1W3wgDer6rgfMznrrp16Ym+F5ia6rEA3r2xlHt5bOpbKg/Si1G2zl3ri22DEoV1jNba2KBAolSqsmvdZC69JEzrlp/TIsaGrN9sw0bMi/667et3nlF7ErhC0xtKAAAAAElFTkSuQmCC",
    "da": "iVBORw0KGgoAAAANSUhEUgAAABUAAAAOCAMAAAD32Kf8AAAAkFBMVEX//////v7++/zf39/m3N710tjzzNPzzNLzydDyxs3Wub3vt8Dutr/ts7zSqK/ZW3DZWW7CYnLYVWq/UmTVSGDUQ1vTPFW2LkS2LUS2LEO2LEK1Jz6zIzuzIjq7HTfKFTLJEzHJEzDJEjDIES/IEC7IDSvHCijGCCfGBibGBSXFBSTFAyPFAiLDAB7DABrCABaEuXG9AAAAh0lEQVR42pXQzRaCIBCG4a84oina3ykS46CBpFF5/3eXeaZVuehZvgtmBiilTuc9Y2yrpfqAcu5yO2CJzb12ZK7KpjHXd133piESOoR+OI51N3SBaBRCZPkKC/A8E6QAwzc2U9M45kk0vhAlPCYpKu/bxzTt2XpSobS27qbNgrGk/Ou2n7/zAoRcGB69W0z/AAAAAElFTkSuQmCC",
    "no": "iVBORw0KGgoAAAANSUhEUgAAABUAAAAOCAMAAAD32Kf8AAAAkFBMVEX62Nzwy9LvytLzvsbzvcXkvMO6xta3xdWvvtC6sLygtcqftcqskKHhZ3vhZXrRXHBFX4IyVYPYT2fYTWXXRl+sK0WsK0SrKUSrKUMuS3gZPHEZPHAVNGq8ETO7DzK7DzG6DTC6DC+6Ci25Byq0AiSyASG1ACOzACOyACCyAB6pIz2vABemIDkgIFIAEE8AAUO+bsCrAAAAlklEQVR42pXQzQ6CMBAE4BGpGIggilAsUH4qClT6/m9nMUu86MHvsJvMaXbBOU915D+DSF/4Crxp5P3sGT98VA35laZSlupk04MqJUmh+15NiWeCcFI90WCuu3WxMz7sJgzHeCFmEX8ckQshrqKYCztXOZjjbBzsTQC7CcPYde2QLM2GtiMjsrqu1LvvraxJ9tdtX7/zAh2uHHdluxx+AAAAAElFTkSuQmCC",
    "lt": "iVBORw0KGgoAAAANSUhEUgAAABUAAAAOCAMAAAD32Kf8AAAASFBMVEX/vhD9uRP5uBTfrizdqi7aqi+YmSeSkj0jcFIhblMgclMga1UEa0MAbkWwPUG5OkG+KC3NIyzBJy2uPkGGOzSETEcCaUQAZUeMZtNKAAAAQUlEQVR42m3BCwJAIBRFwUMv/Sgk9r9TC7jNYDPYogy/Ko9DOcKmAuVThbirSHpVIh8qMx41aJdq9FN16q0qdeYHDtYNmX/zV30AAAAASUVORK5CYII=",
    "lv": "iVBORw0KGgoAAAANSUhEUgAAABUAAAAOBAMAAAAyKEr9AAAAHlBMVEX////f39/Fg4izgoaYRk2WREqgMzyROUCeMDmXIisv0VIUAAAASklEQVR42mMMZYCB3yzMBjD2CSYGBGB5dw/G/MBirABjczEafYCx+RgE4MoFUPQqIdSwuMP1Xmc5+xbGvsUipARjv0LR+/csnA0ArlQOt4/kOhUAAAAASUVORK5CYII=",
    "et": "iVBORw0KGgoAAAANSUhEUgAAABUAAAAOCAMAAAD32Kf8AAAAPFBMVEX////8/Pzf39/d3d2xsbGkpKQge8UgdboAetwgdLgAcs4AcMsgU30ARHwiIiIgISIgICADAwMAAgMAAACnPjXwAAAAP0lEQVR42nXM0RGAIBDFwHgIB4qA0n+vFvBgvzPBV/BLOeVWhZRVoj6qMqYa9E912qva5hBPFTGUEQ4VNq2t/I+uCnzJG9MGAAAAAElFTkSuQmCC",
    "be": "iVBORw0KGgoAAAANSUhEUgAAABUAAAAOBAMAAAAyKEr9AAAAKlBMVEUggUQgfUQifEQDezAAgjEAfDC6MTi5MjhPZUA/XSvCLTfMGCDZEh/OFyCOhkTXAAAAQUlEQVR42mNMY4CBXyzsBTB2MxMDApDKZuG7B2MKsBgKwtgGLHffwtjPGVkcYOw9jMoCMPZblk9GMPZdRrhWhv8A6YgLzTILs5AAAAAASUVORK5CYII=",
    "el": "iVBORw0KGgoAAAANSUhEUgAAABUAAAAOCAMAAAD32Kf8AAAAkFBMVEX8/f73+vz0+Pz0+Pv09/vz9/vy9/rt9Pnq8fjp8fjo8PfU4/HT4vHT4vDS4fDR4PDX2tzR1tu+ydQ1eLwnb7c1bqcya6Yha7UcaLQrZ6QqZ6MqZqMpZaMmZKIjYqEaZ7MaZrQYZbMWZLIVZLITYrEQYLAPYK8PX68NXq8MXK8JW64JW60IWq0HWa0GWawCVatXUNVCAAAAkUlEQVR42m3OzRKCIBSG4VNEgYahZRH+YioMFd7/3WULJxh7FmfxLd45UMg6S2VZVD6Qo2NkNLoRPznUbkqom54M7dGCQ8ZOG2DJ8YB33poSCkBJdO5btbiC1HNXG90p5a2lcTExdoiD7n14J9Fg+nCt7Ot2sdaGhVyI7jH/2AYrxxht8Xw8HDha49/CSg7VPx+JUBd/5oTJSwAAAABJRU5ErkJggg==",
    "he": "iVBORw0KGgoAAAANSUhEUgAAABUAAAAOCAMAAAD32Kf8AAAAh1BMVEX////8/f78/P77/P76+/76+/3f39/d3d7c3d6+zO23x+umuealueaes+SWreKPqOCWpsuGoN2CmduAl9qEmMV/l9p1k9lqi9ZoidVviMBnidVcgNJcertSeM9ReM9Pdc5Odc4GPbogNaIDOLgANrcgNKEAJLEAI7EAHa4AG64AG60AGq0AGa1JLNZLAAAAhUlEQVR42m3Q6Q6CMBAE4NGFgoKAggcVLKDUA9//+ZReIYHvT2c2m2xSsCXIdnMZupf1dqlDdVNq0VyFqHWpwGBtXGIIViOi6HDPIyLVArO7RvpsZfp/9a6dJrKViZuGNPL8OH8cY99TLZxc206ulWeN89OFm1yi/xjDd7CxR7GfK7D4Oz8tkhEQGtv+jAAAAABJRU5ErkJggg==",
}


class App:
    def __init__(self, root):
        global GEMINI_MODEL, TARGET
        self.root = root
        self.entries = []
        cfg = self.cfg = load_settings()
        muted.update(cfg.get("muted", []))
        GEMINI_MODEL = usable_model(cfg.get("model", GEMINI_MODEL))
        self.model = tk.StringVar(value=GEMINI_MODEL)
        self.hide_radio = tk.BooleanVar(value=cfg.get("hide_radio", False))
        self.reply_lang = tk.StringVar(value=cfg.get("reply_lang", "auto"))
        self.opacity = tk.IntVar(value=cfg.get("opacity", 88))  # of the compact look
        self.idle_after = tk.IntVar(value=cfg.get("auto_hide_seconds", 15))  # 0 = never hide
        self.font_size = tk.IntVar(value=cfg.get("font_size", 10))
        self.auto_update = tk.BooleanVar(value=cfg.get("check_updates", True))
        self.startup = tk.BooleanVar()
        if (WAIT_FOR_GAME or not ARGS) and cfg.get("translate_to"):  # picked in the menu
            TARGET = str(cfg["translate_to"])
        self.target = tk.StringVar(value=TARGET)
        self.asking = None         # the open settings window, if any
        self.newer = None          # (version, address, SHA-256) of an update
        self.tell_update = False   # there's an update you haven't been told about
        self.updating = self.restart = False
        self.hotkeys = {"toggle": cfg.setdefault("hotkey_toggle", "ctrl+shift+t"),
                        "reply": cfg.setdefault("hotkey_reply", "ctrl+shift+r")}
        # Position and size of the open panel; the compact look is worked out from it.
        geo = safe_geometry(cfg.get("geometry", "420x320+40+40"))
        w, h, x, y = map(int, re.findall(r"-?\d+", geo))
        self.box = [x, y, max(320, w), max(150, h)]
        self.save_job = None

        self.open = False          # open panel or compact?
        self.shown = False         # is it on screen at all?
        self.user_hidden = False   # hidden with the hotkey
        self.had_focus = False     # the open panel has had the keyboard since it opened
        self.peek = False          # hotkey pressed: show the last messages however old they are
        self.lines = 0             # chat messages drawn in the compact look
        self.front = "other"       # whose window has the keyboard: game, us or other
        self.game_hwnd = None
        self.greeted = False
        self.note = None           # (text, color, until): a line from the app itself
        self.warning = None        # (text, time): translator trouble, shown when the panel opens
        self.cur_alpha = 0.0       # what's on screen now (it fades)
        self.last_activity = 0.0
        self.history, self.hist_pos = [], 0
        self.reply_to = None       # the message you clicked: the next reply is in its language
        self.pressed = None
        self.follow = True         # the open panel stays at the newest message (until you scroll up)
        self.job, self.sending = 0, None  # number and text of the reply being translated

        root.title("WT Chat")
        root.configure(bg=BG)
        root.overrideredirect(True)  # no Windows title bar
        root.attributes("-topmost", True)
        root.attributes("-alpha", 0)
        self.icon = tk.PhotoImage(data=TRAY_PNG)
        self.flags = {lang: tk.PhotoImage(data=png) for lang, png in FLAG_PNG.items()}
        self.build_chat()
        self.build_reply_row()
        self.place()
        root.update()  # create the real window (still invisible), then hide it until needed
        self.set_click_through(True)
        try:  # rounded corners on Windows 11
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                wintypes.HWND(self.hwnd()), 33, ctypes.byref(ctypes.c_int(2)), 4)
        except (AttributeError, OSError):
            pass
        root.withdraw()

        threading.Thread(target=hotkey_thread, args=(self.hotkeys,), daemon=True).start()
        self.tray = Tray()
        if "--updated" in FLAGS:
            root.after(3000, lambda: self.tray.tell(f"Updated to version {VERSION}."))
        root.after(20000, self.daily_check)
        if not WAIT_FOR_GAME:
            self.open_panel()
        root.after(300, self.tick)

    # ---- building the window

    def build_chat(self):
        # Shared fonts, so Ctrl+mouse wheel resizes all the chat text at once.
        self.fonts = {name: tkfont.Font(family="Segoe UI", **opt) for name, opt in {
            "base": {}, "bold": {"weight": "bold"}, "small": {}, "radio": {"slant": "italic"}}.items()}
        self.apply_font_size()
        f = self.fonts
        t = self.text = tk.Text(self.root, bg=BG, fg=FG, wrap="word", bd=0, padx=10, pady=6,
                                spacing3=3, font=f["base"], cursor="arrow",
                                highlightthickness=0, width=1, height=1)
        t.pack(fill="both", expand=True)
        t.tag_configure("line", lmargin2=12)  # wrapped text is indented under its message
        t.tag_configure("small", foreground=DIM, font=f["small"])
        t.tag_configure("orig", foreground=DIM, font=f["small"], lmargin1=12, lmargin2=12)
        t.tag_configure("waiting", foreground=DIM)
        t.tag_configure("ally", foreground=ALLY, font=f["bold"])
        t.tag_configure("enemy", foreground=ENEMY, font=f["bold"])
        t.tag_configure("all", foreground=ALLCHAT, font=f["small"])
        t.tag_configure("squad", foreground=SQUAD, font=f["small"])
        t.tag_configure("radio", foreground="#a3966a", font=f["radio"])
        t.tag_configure("match", foreground=DIM, font=f["small"], justify="center")
        # Click a message to reply in its language, drag to move the window, right-click for more.
        for seq, func in (("<ButtonPress-1>", self.drag_start), ("<B1-Motion>", self.drag_move),
                          ("<ButtonRelease-1>", self.click),
                          ("<Double-Button-1>", None), ("<Triple-Button-1>", None),
                          ("<Key>", None), ("<Button-3>", self.menu),
                          ("<Control-MouseWheel>", self.zoom)):
            t.bind(seq, lambda e, func=func: (func and func(e), "break")[1])
        t.bind("<MouseWheel>", lambda e: self.root.after_idle(self.scrolled))
        # Resizing changes the height: keep the newest message in view.
        t.bind("<Configure>", lambda e: t.see("end") if self.follow else None)

    def build_reply_row(self):
        row = self.row = tk.Frame(self.root, bg=BG)
        self.status = tk.Label(self.root, bg=BG, fg=DIM, font=("Segoe UI", 9), anchor="w",
                               justify="left", padx=10, pady=2)

        def button(parent, text, action, **opt):
            b = tk.Label(parent, text=text, bg=parent["bg"], fg=DIM, cursor="hand2", **opt)
            b.bind("<Enter>", lambda e: b.configure(fg=FG))
            b.bind("<Leave>", lambda e: b.configure(fg=DIM))
            b.bind("<Button-1>", action)
            return b

        grip = tk.Label(row, text="◢", bg=BG, fg="#3a444f", font=("Segoe UI", 7),
                        cursor="size_nw_se")
        grip.pack(side="right", anchor="se")
        grip.bind("<ButtonPress-1>", self.resize_start)
        grip.bind("<B1-Motion>", self.resize_move)
        button(row, "⋯", self.settings_menu, font=("Segoe UI", 13), padx=5).pack(side="right")

        field = tk.Frame(row, bg=FIELD)
        field.pack(side="left", fill="x", expand=True, padx=(8, 0), pady=(2, 8))
        self.lang_button = button(field, "", self.lang_menu, font=("Segoe UI", 9), padx=8)
        self.lang_button.pack(side="right")
        self.show_reply_lang()
        typed = tk.StringVar()
        e = self.entry = tk.Entry(field, textvariable=typed, bg=FIELD, fg=FG, bd=0,
                                  insertbackground=FG, font=("Segoe UI", 10), highlightthickness=0)
        e.pack(side="left", fill="x", expand=True, padx=(8, 0), ipady=5)
        hint = tk.Label(e, text="Reply: Enter translates and copies it", bg=FIELD, fg=DIM,
                        font=("Segoe UI", 10), cursor="xterm", padx=0)
        hint.place(x=2, rely=0.5, anchor="w")
        typed.trace_add("write", lambda *a: hint.place_forget() if typed.get()
                        else hint.place(x=2, rely=0.5, anchor="w"))
        # Borderless windows don't always get keyboard focus by themselves.
        for w in (e, hint):
            w.bind("<Button-1>", lambda ev: e.focus_force())
        e.bind("<Return>", self.send_reply)
        e.bind("<Up>", lambda ev: self.browse_history(-1))
        e.bind("<Down>", lambda ev: self.browse_history(1))
        e.bind("<Escape>", self.cancel_reply)
        e.bind("<Control-MouseWheel>", self.zoom)

    def apply_font_size(self):
        s = self.font_size.get()
        for name, size in {"base": s, "bold": s, "small": s - 1, "radio": s}.items():
            self.fonts[name].configure(size=max(6, size))

    # ---- menus

    def new_menu(self, parent=None):
        return tk.Menu(parent or self.root, tearoff=0, bg=FIELD, fg=FG, selectcolor=FG,
                       activebackground="#34506e", activeforeground=FG, disabledforeground=DIM,
                       bd=0, font=("Segoe UI", 9))

    def choices(self, menu, label, var, options, command):
        sub = self.new_menu(menu)
        for value, text in options:
            sub.add_radiobutton(label=text, value=value, variable=var, command=command)
        menu.add_cascade(label=label, menu=sub)

    def settings_menu(self, event):
        m = self.new_menu()
        self.add_settings(m)
        m.add_separator()
        m.add_command(label="Clear chat", command=self.clear_chat)
        m.add_command(label="Quit translator", command=self.close)
        m.tk_popup(event.x_root, event.y_root)

    def tray_menu(self):
        m = self.new_menu()
        if self.newer:
            m.add_command(label=f"Update to {self.newer[0]}", command=self.update_now)
            m.add_separator()
        if self.game_hwnd or game_up.is_set() or not WAIT_FOR_GAME:
            m.add_command(label="Open chat", accelerator=self.hotkeys["reply"].title(), command=self.open_panel)
        else:
            self.add_info(m, "Waiting for War Thunder")
        m.add_separator()
        self.add_settings(m)
        self.startup.set(os.path.exists(SHORTCUT))
        m.add_checkbutton(label="Start with Windows", variable=self.startup, command=self.set_startup)
        m.add_separator()
        m.add_command(label="Check for updates", command=lambda: self.check_updates(asked=True))
        m.add_checkbutton(label="Check for updates every day", variable=self.auto_update,
                          command=self.setting_changed)
        self.add_info(m, f"Version {VERSION}")
        m.add_separator()
        m.add_command(label="Quit translator", command=self.close)
        force_foreground(self.root)  # otherwise a click somewhere else doesn't close the menu
        m.tk_popup(*self.root.winfo_pointerxy())

    def add_info(self, m, text):
        """A line that does nothing. (Windows draws disabled ones blurry on a dark menu.)"""
        m.add_command(label=text, foreground=DIM, activeforeground=DIM, activebackground=FIELD)

    def add_settings(self, m):
        m.add_checkbutton(label="Hide radio messages", variable=self.hide_radio,
                          command=self.setting_changed)
        models = ((GEMINI_MODELS if GEMINI_KEY else [])
                  + (["groq/" + x for x in GROQ_MODELS] if GROQ_KEY else []))
        if models:
            names = list(dict.fromkeys(models + [GEMINI_MODEL]))
            self.choices(m, "Translator", self.model,
                         [(x, x.split("/")[-1] + (" (Groq)" if x.startswith("groq/") else ""))
                          for x in names], self.set_model)
        languages = {self.target.get(): self.target.get(), **REPLY_LANGS}
        self.choices(m, "Translate into", self.target, sorted(languages.items(), key=lambda x: x[1]), self.set_target)
        self.choices(m, "Opacity while playing", self.opacity,
                     [(v, f"{v}%") for v in sorted({40, 55, 70, 85, 100, self.opacity.get()})],
                     self.setting_changed)
        self.choices(m, "Hide when quiet", self.idle_after,
                     [(v, f"after {v} seconds") for v in sorted({8, 15, 30, 60, self.idle_after.get()} - {0})]
                     + [(0, "never")], self.setting_changed)
        self.choices(m, "Text size", self.font_size,
                     [(v, str(v)) for v in sorted({8, 9, 10, 11, 12, 14, 16, self.font_size.get()})],
                     self.setting_changed)
        if muted:
            sub = self.new_menu(m)
            for name in sorted(muted):
                sub.add_command(label=f"Unmute {name}", command=lambda name=name: self.mute(name, False))
            m.add_cascade(label="Muted players", menu=sub)
        m.add_command(label="AI key...", command=self.ask_keys)
        m.add_command(label="Hotkeys...", command=self.ask_hotkeys)

    def lang_menu(self, event):
        m = self.new_menu()
        m.add_radiobutton(label="Auto (same as the last message)", value="auto",
                          variable=self.reply_lang, command=self.setting_changed)
        m.add_separator()
        for lang, name in REPLY_LANGS.items():
            m.add_radiobutton(label=f"  {name}", accelerator=lang, image=self.flags[lang],
                              compound="left", value=lang, variable=self.reply_lang,
                              command=self.setting_changed)
        m.tk_popup(event.x_root, event.y_root)

    def setting_changed(self):
        self.apply_font_size()
        self.show_reply_lang()
        self.render()
        self.save_soon()

    def show_reply_lang(self):
        """The language button: with 'auto' too, the flag is the language the reply will be in."""
        target = self.reply_target()
        auto = self.reply_lang.get() == "auto" and not self.reply_to
        text = f" {'auto' if auto else target} ▾"
        flag = self.flags.get(target, "")
        self.lang_button.configure(text=text if flag else "to" + text, image=flag, compound="left")

    def set_model(self):
        global GEMINI_MODEL
        GEMINI_MODEL = self.model.get()
        log(f"Switched to {GEMINI_MODEL}")
        self.save_soon()

    def set_target(self):
        """New messages are translated into this language from now on."""
        global TARGET
        TARGET = self.cfg["translate_to"] = self.target.get()
        self.save_soon()

    # ---- settings windows

    def ask(self, title, text, rows, save):
        """A small window with a text field for each (label, value, options) in rows. The Save button
        calls save with what's in them: it returns what's wrong, or None if the window can close."""
        if self.asking:
            self.asking.destroy()
        d = self.asking = tk.Toplevel(self.root, bg=BG, padx=16, pady=14)
        d.withdraw()
        d.title(title)
        d.iconphoto(False, self.icon)
        d.resizable(False, False)
        d.attributes("-topmost", True)
        d.bind("<Escape>", lambda e: d.destroy())
        d.bind("<Destroy>", lambda e: self.asked(d) if e.widget is d else None)
        look = {"bg": BG, "fg": FG, "font": ("Segoe UI", 10), "anchor": "w", "justify": "left"}
        tk.Label(d, text=text, wraplength=400, **look).grid(columnspan=2, sticky="w", pady=(0, 10))
        fields = []
        for label, value, options in rows:
            tk.Label(d, text=label, **look).grid(column=0, sticky="w", padx=(0, 12), pady=3)
            e = tk.Entry(d, width=34, bg=FIELD, fg=FG, bd=0, insertbackground=FG, font=("Segoe UI", 10),
                         highlightthickness=1, highlightbackground=FIELD, highlightcolor=ALLY, **options)
            e.insert(0, value)
            e.grid(row=len(fields) + 1, column=1, ipady=4, pady=3)
            fields.append(e)
        wrong = tk.Label(d, wraplength=400, **{**look, "fg": WARN})
        wrong.grid(columnspan=2, sticky="w", pady=(6, 0))

        def done(event=None):
            problem = save(*(e.get().strip() for e in fields))
            wrong.configure(text=problem or "")
            if not problem:
                d.destroy()
        buttons = tk.Frame(d, bg=BG)
        buttons.grid(columnspan=2, sticky="e", pady=(8, 0))
        for label, action, color in (("Cancel", d.destroy, FIELD), ("Save", done, "#34506e")):
            tk.Button(buttons, text=label, command=action, bg=color, fg=FG, activebackground=color, activeforeground=FG,
                      bd=0, padx=16, pady=4, font=("Segoe UI", 10)).pack(side="left", padx=(8, 0))
        d.bind("<Return>", done)
        d.update_idletasks()
        w, h = d.winfo_reqwidth(), d.winfo_reqheight()
        d.geometry(f"+{(d.winfo_screenwidth() - w) // 2}+{(d.winfo_screenheight() - h) // 3}")
        d.deiconify()
        d.update_idletasks()
        force_foreground(d)
        fields[0].focus_force()
        return fields

    def asked(self, window):
        if self.asking is window:
            self.asking = None

    def ask_keys(self):
        hidden = {"show": "\u2022"}
        self.ask("AI key", "An AI model translates slang and typos much better than Google Translate. One key is "
                 "enough, and both sites have a free one:\n\nGroq (fastest): console.groq.com/keys\n"
                 "Gemini: aistudio.google.com/apikey\n\nPaste it here with Ctrl+V. Empty a field to remove the key.",
                 [("Groq", GROQ_KEY, hidden), ("Gemini", GEMINI_KEY, hidden)], self.save_keys)

    def save_keys(self, groq, gemini):
        global GROQ_KEY, GEMINI_KEY, GEMINI_MODEL
        if re.search(r"\s|[^\x21-\x7e]", groq + gemini):
            return "A key has no spaces or special characters. Copy it again."
        if groq.startswith("AIza") or gemini.startswith("gsk_"):
            return "These look swapped: a key that starts with gsk_ is for Groq, and AIza is for Gemini."
        changed = [(name, service, key) for name, service, key, old in (
            ("GROQ_API_KEY", "Groq", groq, GROQ_KEY), ("GEMINI_API_KEY", "Gemini", gemini, GEMINI_KEY)) if key != old]
        GROQ_KEY, GEMINI_KEY = groq, gemini
        GEMINI_MODEL = usable_model(GEMINI_MODEL)
        self.model.set(GEMINI_MODEL)
        self.save_soon()

        def work():
            for name, service, key in changed:
                try:
                    save_key(name, key)
                except OSError as e:
                    self.tray.tell(f"Couldn't save the {service} key: {e}")
                    continue
                try:
                    if key:
                        check_key(name, key)
                    self.tray.tell(f"The {service} key works." if key else f"The {service} key is removed.")
                except urllib.error.HTTPError as e:
                    self.tray.tell(f"{service} doesn't accept this key (error {e.code}). Copy it again.")
                except Exception as e:
                    self.tray.tell(f"The {service} key is saved, but couldn't be checked: {e}")
        threading.Thread(target=work, daemon=True).start()

    def ask_hotkeys(self):
        fields = self.ask("Hotkeys", "Click a field and press the keys you want. They only work while you're in the game.",
                          [("Open the chat", self.hotkeys["reply"], {}), ("Hide or show the chat", self.hotkeys["toggle"], {})],
                          self.save_hotkeys)

        def pressed(event):
            if event.keysym in ("Tab", "Return", "Escape") and not event.state & 4:
                return None  # these work as usual in a window
            keys = hotkey_text(event.keycode)
            if keys:
                event.widget.delete(0, "end")
                event.widget.insert(0, keys)
            return "break"
        for field in fields:
            field.bind("<KeyPress>", pressed)

    def save_hotkeys(self, reply, toggle):
        if reply == toggle:
            return "Pick two different hotkeys."
        for keys in (reply, toggle):
            if not parse_hotkey(keys):
                return "Press the keys for both hotkeys."
            if not hotkey_free(keys):
                return f"{keys.title()} is taken by another app. Pick something else."
        self.hotkeys.update(reply=reply, toggle=toggle)
        self.cfg.update(hotkey_reply=reply, hotkey_toggle=toggle)
        save_settings(self.cfg)  # now, because save_now takes the hotkeys from the file
        return None

    def menu(self, event):
        idx = self.text.index(f"@{event.x},{event.y}")
        tags = [x for x in self.text.tag_names(idx) if re.fullmatch(r"e\d+", x)]
        m = self.new_menu()
        if tags:
            e = self.entries[int(tags[0][1:])]
            if self.can_reply_to(e):
                m.add_command(label=f"Reply in {lang_name(e['lang'])}", command=lambda: self.reply_in(e))
            if e["translated"] and e["lang"] != "?":
                m.add_command(label="Copy translation", command=lambda: self.copy(e["translated"]))
            m.add_command(label="Copy text", command=lambda: self.copy(e["msg"]))
            if not e["radio"]:
                m.add_command(label="Mark as radio", command=lambda: self.mark(e))
            elif norm(e["msg"]) in user_phrases:
                m.add_command(label="Not a radio message", command=lambda: self.unmark(e))
            else:
                m.add_command(label="(built-in radio phrase)", state="disabled")
            m.add_command(label=f"Mute {e['sender']}", command=lambda: self.mute(e["sender"]))
            m.add_separator()
        m.add_command(label="Clear chat", command=self.clear_chat)
        m.tk_popup(event.x_root, event.y_root)

    # ---- moving, sizing, saving

    def drag_start(self, e):
        self.entry.focus_force()
        self.drag_from = (e.x_root - self.box[0], e.y_root - self.box[1])
        self.pressed = (e.x_root, e.y_root)  # until it turns out to be a drag

    def drag_move(self, e):
        if self.pressed:
            if max(abs(e.x_root - self.pressed[0]), abs(e.y_root - self.pressed[1])) < 5:
                return  # a click with a slightly shaky hand
            self.pressed = None
        self.box[:2] = e.x_root - self.drag_from[0], e.y_root - self.drag_from[1]
        self.place()
        self.save_soon()

    def click(self, event):
        if not self.pressed:
            return
        self.pressed = None
        idx = self.text.index(f"@{event.x},{event.y}")
        line = self.text.dlineinfo(idx)
        tags = [x for x in self.text.tag_names(idx) if re.fullmatch(r"e\d+", x)]
        if not tags or not line or event.y > line[1] + line[3]:  # below the last message
            return
        e = self.entries[int(tags[0][1:])]
        if e is self.reply_to:  # clicked again: never mind
            self.reply_to = self.note = None
            self.show_note()
            self.show_reply_lang()
        elif self.can_reply_to(e):
            self.reply_in(e)

    def can_reply_to(self, e):
        return bool(e["translated"]) and e["lang"] not in ("", "?", TARGET)

    def resize_start(self, e):
        self.size_from = (e.x_root - self.box[2], e.y_root - self.box[3])

    def resize_move(self, e):
        self.box[2:] = max(320, e.x_root - self.size_from[0]), max(150, e.y_root - self.size_from[1])
        self.place()
        self.save_soon()

    def place(self):
        x, y, w, h = self.box
        self.status.configure(wraplength=w - 24)
        if self.open:
            if self.note:  # room for the info line, so the chat above it doesn't move
                h += self.status.winfo_reqheight()
        else:
            # Only as tall as its messages. The bottom edge stays where the chat ends in the
            # open panel, so opening it doesn't make the text jump.
            chat = h - self.row.winfo_reqheight()
            pixels = self.text.tk.call(self.text, "count", "-update", "-ypixels", "1.0", "end")
            h = min(chat, int(pixels or 0) + 12)
            y += chat - h
        self.root.geometry(f"{w}x{h}+{x}+{y}")

    def zoom(self, e):
        self.font_size.set(max(7, min(20, self.font_size.get() + (1 if e.delta > 0 else -1))))
        self.setting_changed()
        return "break"

    def save_soon(self):
        # Wait until dragging/resizing stops, then write once.
        if self.save_job:
            self.root.after_cancel(self.save_job)
        self.save_job = self.root.after(500, self.save_now)

    def save_now(self):
        self.save_job = None
        on_disk = load_settings()
        for key in self.hotkeys:  # you may have changed these in the file since the start
            key = "hotkey_" + key
            self.cfg[key] = on_disk.get(key, self.cfg[key])
        x, y, w, h = self.box
        self.cfg.update(geometry=f"{w}x{h}+{x}+{y}", hide_radio=self.hide_radio.get(),
                        opacity=self.opacity.get(), reply_lang=self.reply_lang.get(),
                        model=self.model.get(), font_size=self.font_size.get(),
                        auto_hide_seconds=self.idle_after.get(), muted=sorted(muted),
                        check_updates=self.auto_update.get())
        save_settings(self.cfg)

    def close(self):
        self.save_now()
        self.tray.remove()
        self.root.destroy()

    # ---- starting with Windows, and updates

    def set_startup(self):
        def work():
            try:
                make_shortcut() if on else os.remove(SHORTCUT)
            except Exception as e:
                self.tray.tell(f"Couldn't change that: {e}")
        on = self.startup.get()
        threading.Thread(target=work, daemon=True).start()

    def daily_check(self):
        if self.auto_update.get():
            self.check_updates()
        self.root.after(24 * 3600 * 1000, self.daily_check)

    def check_updates(self, asked=False):
        def work():
            try:
                commands.put(("update_found", (find_update(), asked)))
            except Exception as e:
                log(f"  (couldn't check for updates: {e})")
                if asked:
                    self.tray.tell(f"Couldn't check for updates: {e}")
        threading.Thread(target=work, daemon=True).start()

    def update_found(self, newer, asked):
        news = newer != self.newer
        self.newer = newer
        if asked and not newer:
            self.tray.tell(f"You have the latest version, {VERSION}.")
        elif newer and (asked or news):
            self.tell_update = True

    def update_now(self):
        def work():
            try:
                install_update(*self.newer)
                commands.put(("restart", None))
            except Exception as e:
                self.updating = False
                self.tray.tell(f"The update didn't work, so nothing was changed: {e}")
        if self.newer and not self.updating:
            self.updating = True
            threading.Thread(target=work, daemon=True).start()

    # ---- showing and hiding

    def hwnd(self):
        return win.GetAncestor(self.root.winfo_id(), 2)

    def set_click_through(self, on):
        style = win.GetWindowLongW(self.hwnd(), -20)
        new = style | CLICK_THROUGH if on else style & ~CLICK_THROUGH
        if new != style:
            win.SetWindowLongW(self.hwnd(), -20, new)

    def scrolled(self):
        self.follow = self.text.yview()[1] > 0.9999

    def set_shown(self, on):
        if on == self.shown:
            return
        self.shown = on
        if on:
            self.root.deiconify()
            self.root.attributes("-topmost", True)
        else:
            self.root.withdraw()
            self.peek = False

    def touch(self):
        self.last_activity = time.time()

    def open_panel(self):
        self.user_hidden = False
        if not self.open:
            self.open = self.follow = True
            self.had_focus = False
            self.row.pack(side="bottom", fill="x", before=self.text)
            self.render()
            self.place()
            self.set_click_through(False)
            self.cur_alpha = OPEN_ALPHA
            self.root.attributes("-alpha", OPEN_ALPHA)
            self.set_shown(True)
            if self.warning and time.time() - self.warning[1] < 120:
                self.say(self.warning[0], WARN)
            self.warning = None
            self.show_note()
        self.root.lift()
        force_foreground(self.root)
        self.entry.focus_force()

    def close_panel(self):
        if not self.open:
            return
        self.open = False
        self.note = None
        if not self.entry.get().strip():  # an unsent reply keeps the language you picked for it
            self.reply_to = None
        self.row.pack_forget()
        self.status.pack_forget()
        self.set_click_through(True)
        self.render()
        self.cur_alpha = self.opacity.get() / 100 if self.compact_active() else 0.0
        self.root.attributes("-alpha", self.cur_alpha)
        self.set_shown(self.cur_alpha > 0)

    def back_to_game(self):
        if self.game_hwnd:
            win.SetForegroundWindow(self.game_hwnd)

    def toggle(self):
        if self.shown:
            self.user_hidden = True
            if self.open and self.game_hwnd:
                self.close_panel()
                self.back_to_game()
        else:
            self.user_hidden = False
            self.peek = True
            self.touch()
            self.render()
            if not self.lines and not self.open:
                self.say("No chat yet", seconds=3)

    def run_command(self, name, arg):
        if name == "hotkey_failed":
            self.say(f"{arg} is taken by another app. Pick another one under Hotkeys in the settings.", WARN, 15)
        elif name == "toggle":
            self.toggle()
        elif name == "reply":
            self.open_panel()
        elif name == "recheck":
            self.recheck()
        elif name == "tray":
            self.root.after(1, self.tray_menu)  # not from here: the chat stops while this function waits
        elif name == "notification":
            self.update_now()
        elif name == "update_found":
            self.update_found(*arg)
        elif name == "restart":
            self.restart = True
            self.close()

    def say(self, text, color=DIM, seconds=8):
        """A line from the app itself: above the reply box, or under the messages in compact."""
        self.note = (text, color, time.time() + seconds)
        self.show_note()

    def show_note(self):
        if not self.open:
            self.render()
        elif self.note:
            self.status.configure(text=self.note[0], fg=self.note[1])
            self.place()
            self.status.pack(side="bottom", fill="x", before=self.text)
        else:
            self.status.pack_forget()
            self.place()

    def compact_active(self):
        if self.note:
            return True
        quiet = self.idle_after.get()
        return bool(self.lines) and (not quiet or time.time() - self.last_activity <= quiet)

    def update_visibility(self):
        hwnd = win.GetForegroundWindow()
        before, self.front = self.front, owner(hwnd) or self.front  # no window: Windows is switching, wait
        if self.front == "game" and hwnd:
            if before != "game":  # the game was started, updated or set to another language, maybe
                threading.Thread(target=lambda: load_game_list(game_folder(hwnd)), daemon=True).start()
            self.game_hwnd = hwnd
        elif self.game_hwnd and not win.IsWindow(self.game_hwnd):  # game closed
            self.game_hwnd, self.user_hidden = None, False

        if self.game_hwnd or game_up.is_set():
            if self.open:
                if self.front == "us":
                    self.had_focus = True
                elif self.had_focus:
                    self.close_panel()  # you went back to the game or to another app
            playing = self.front in ("game", "us")
            allowed = playing or self.open or self.game_behind()
        else:
            playing = allowed = not WAIT_FOR_GAME
            if self.open and not allowed:
                self.close_panel()  # the game was closed
        # Hotkeys are only claimed while you play, so the browser keeps Ctrl+Shift+T.
        (hotkeys_on.set if playing and not self.asking else hotkeys_on.clear)()
        if self.front == "game" and not self.greeted and not self.open:
            self.greeted = True
            self.say(f"Chat translator is on. {self.hotkeys['reply'].title()} opens it.")

        if self.user_hidden or not allowed:
            self.cur_alpha = 0.0
        elif self.open:
            self.cur_alpha = OPEN_ALPHA
        else:
            goal = self.opacity.get() / 100 if self.compact_active() else 0.0
            step = 0.25 if goal else 0.08  # quick fade in, slower fade out
            self.cur_alpha += max(-step, min(step, goal - self.cur_alpha))
        if self.cur_alpha > 0.001:
            self.root.attributes("-alpha", self.cur_alpha)
        self.set_shown(self.cur_alpha > 0.001)
        self.set_click_through(not self.open)

    def game_behind(self):
        """Is the game what you see where the chat goes? (It can be, while you use another
        monitor.) Click-through windows, like this one, don't count."""
        x, y, w, h = self.box
        under = win.WindowFromPoint(wintypes.POINT(x + w // 2, y + h // 2))
        return owner(win.GetAncestor(under, 2)) == "game" if under else False

    def tick(self):
        delay = 2000  # after an error: carry on, but don't flood crash.log
        try:
            self.update()
            delay = 100
        finally:
            if not self.restart:
                self.root.after(delay, self.tick)

    def update(self):
        global fallback_note
        while not commands.empty():
            self.run_command(*commands.get())
            if self.restart:
                return
        if self.tell_update and not game_up.is_set():  # not in the middle of a match
            self.tell_update = False
            self.tray.tell(f"Version {self.newer[0]} is out. Click here to update.")
        if fallback_note:
            if self.open and not self.note:
                self.say(fallback_note, WARN)
            else:
                self.warning = (fallback_note, time.time())
            fallback_note = None
        changed = False
        while not incoming.empty():
            item = incoming.get()
            if item is None:  # a translation is ready: leave time to read it, even if it was slow
                self.touch()
            else:
                item["at"] = time.time()
                self.entries.append(item)
                if not (item["radio"] or item.get("marker") or item["sender"] in muted):
                    self.touch()
            changed = True
        del self.entries[:-300]
        if changed:
            self.render()
        if self.note and time.time() > self.note[2]:
            self.note = None
            if self.open or self.compact_active():  # otherwise it fades out as it is
                self.show_note()
        self.update_visibility()

    # ---- drawing the chat

    def render(self):
        t = self.text
        top = t.index("@0,0")  # first visible line
        t.delete("1.0", "end")
        if self.open:
            self.show_reply_lang()
            self.draw_history()
        else:
            recent = self.recent()
            self.lines = len(recent)
            for i, e in recent:
                self.draw_message(i, e)
            if self.note:
                t.tag_configure("note", foreground=self.note[1])
                t.insert("end", self.note[0] + "\n", ("line", "note"))
        if t.compare("end-1c", ">", "1.0"):
            t.delete("end-2c", "end-1c")  # no empty line at the bottom
        if not self.open:
            self.place()
        if self.follow or not self.open:
            t.see("end")
        else:  # you scrolled up to read: stay there
            t.yview(top)

    def recent(self):
        """The messages for the compact look, as (index, entry)."""
        out = []
        quiet = self.idle_after.get()  # 0 = never hide
        oldest = time.time() - max(COMPACT_SECONDS, quiet) if quiet and not self.peek else 0
        for i in range(len(self.entries) - 1, -1, -1):
            e = self.entries[i]
            if e.get("marker"):
                if self.peek:
                    continue
                break  # chat from the previous match is old news
            if self.is_hidden(e):
                continue
            if e["at"] < oldest:
                break
            out.append((i, e))
            if len(out) == COMPACT_LINES:
                break
        return out[::-1]

    def draw_history(self):
        t = self.text
        drawn, new_match = False, False
        for i, e in enumerate(self.entries):
            if e.get("marker"):
                new_match = drawn  # drawn before the next visible message, so never twice
            elif not self.is_hidden(e):
                if new_match:
                    t.insert("end", "new match\n", "match")
                    new_match = False
                self.draw_message(i, e, full=True)
                drawn = True
        if not drawn:
            t.insert("end", "No chat yet. Messages show up here once you're in a match.\n", "waiting")

    def draw_message(self, i, e, full=False):
        """One message: name and translation. The open panel adds the time and the original."""
        def put(text, *tags):
            self.text.insert("end", text, (*tags, "line", f"e{i}"))

        if full:
            mins, secs = divmod(int(e["time"]), 60)
            put(f"{mins}:{secs:02d}  ", "small")
        mode = e["mode"].strip().lower()
        if mode and "team" not in mode:  # team chat is the normal case, so it has no label
            put(mode + "  ", "all" if "all" in mode else "squad")
        put(e["sender"], "enemy" if e["enemy"] else "ally")
        put("  ")
        flag = self.flags.get(e["lang"])
        failed = e["translated"].startswith("[translation failed")
        if e["radio"]:
            put(e["msg"], "radio")
        elif e["translated"] and not failed:
            if flag:  # the language it was written in
                self.text.image_create("end", image=flag, align="center")
                for tag in ("line", f"e{i}"):
                    self.text.tag_add(tag, "end-2c")
                put("  ")
            else:
                put(f"{e['lang']}  ", "small")
            put(e["translated"])
            if full:
                put("\n" + e["msg"], "orig")
        elif e.get("pending"):
            put(e["msg"] + " …", "waiting")
        else:
            put(e["msg"])
            if failed:
                put("  not translated", "small")
        put("\n")

    def is_hidden(self, e):
        return e["radio"] and self.hide_radio.get() or e["sender"] in muted

    def mute(self, name, on=True):
        (muted.add if on else muted.discard)(name)
        self.reply_to = None
        if not on:  # translate what was skipped
            for e in self.entries:
                if e["sender"] == name and not (e["radio"] or e["lang"] or e.get("pending")):
                    e["pending"] = True
                    translators.submit(translate_later, e)
        self.render()
        self.save_soon()
        self.say(f"{name} is muted. Unmute in the ⋯ menu." if on else f"{name} is back.")

    def clear_chat(self):
        self.entries.clear()
        self.render()

    def copy(self, text):
        self.root.clipboard_clear()
        self.root.clipboard_append(text)

    def mark(self, entry):
        user_phrases.add(norm(entry["msg"]))
        save_phrases()
        self.recheck()

    def recheck(self):
        """Labels the radio messages that weren't recognized when they came in."""
        for e in self.entries:
            if not e["radio"] and is_radio(e["raw"], e["msg"]):
                e["radio"], e["translated"], e["lang"] = True, "", ""
        self.render()

    def unmark(self, entry):
        user_phrases.discard(norm(entry["msg"]))
        save_phrases()
        for e in self.entries:
            if e["radio"] and not is_radio(e["raw"], e["msg"]):
                e["radio"] = False
                threading.Thread(target=self.retranslate, args=(e,), daemon=True).start()
        self.render()

    def retranslate(self, e):
        fill_translation(e)
        self.root.after(0, self.render)

    # ---- replying

    def browse_history(self, step):
        if self.history:
            self.hist_pos = max(0, min(len(self.history), self.hist_pos + step))
            self.entry.delete(0, "end")
            if self.hist_pos < len(self.history):
                self.entry.insert(0, self.history[self.hist_pos])
        return "break"

    def cancel_reply(self, e=None):
        self.entry.delete(0, "end")
        self.job += 1  # a translation that's still running is ignored
        self.sending = self.reply_to = self.note = None
        self.show_note()
        self.show_reply_lang()
        if self.game_hwnd:
            self.close_panel()
            self.back_to_game()
        return "break"

    def reply_in(self, entry):
        self.reply_to = entry
        self.say(f"Replying to {entry['sender']} in {lang_name(entry['lang'])}. "
                 "Click the message again to cancel.", ALLY, 600)
        self.show_reply_lang()
        self.entry.focus_force()

    def reply_target(self):
        if self.reply_to:
            return self.reply_to["lang"]
        lang = self.reply_lang.get()
        if lang != "auto":
            return lang
        # Auto: answer in the language of the latest foreign (non-radio) message.
        # If the latest chat was English, reply in English (that just fixes your grammar).
        for e in reversed(self.entries):
            if e["radio"] or e.get("marker") or e["lang"] in ("", "?") or e["sender"] in muted:
                continue
            if e["lang"] == "en":
                return "en"
            if e["translated"] and e["lang"] != TARGET:
                return e["lang"]
        return None

    def send_reply(self, event=None):
        text = self.entry.get().strip()
        if not text or text == self.sending:  # Enter pressed twice
            return
        if not self.history or self.history[-1] != text:
            self.history.append(text)
            del self.history[:-30]
        self.hist_pos = len(self.history)
        target, reply_to = self.reply_target(), self.reply_to
        if not target:
            self.say("No foreign message to answer yet. Pick a language on the right.", WARN)
            return
        self.say(f"Translating to {lang_name(target)}…", seconds=30)

        self.job, self.sending = self.job + 1, text
        job = self.job

        def work():
            out, _ = translate(text, target, reply=True)
            self.root.after(0, lambda: self.reply_done(job, out, target, text, reply_to))
        threading.Thread(target=work, daemon=True).start()

    def reply_done(self, job, out, target, sent, reply_to):
        if job != self.job:  # cancelled, or you sent another one since
            return
        self.sending = None
        if out.startswith("[translation failed"):
            self.say(out, ENEMY, 12)
            return
        self.copy(out)
        if self.reply_to is reply_to:
            self.reply_to = None
            self.show_reply_lang()
        if target != TARGET:
            # Your message comes back through the chat: show what you typed, don't translate it.
            cache[(out, TARGET, False, GEMINI_MODEL)] = (sent, target)
        if self.entry.get().strip() == sent:
            self.entry.delete(0, "end")
            # Straight back to the game, unless you're already typing the next message:
            # those keys would end up in the game.
            if self.open and self.game_hwnd:
                self.close_panel()
                self.back_to_game()
        self.say(f"Copied in {lang_name(target)}, paste it in the game chat: {out}", GOOD, 10)


SHORTCUT = os.path.join(os.environ.get("APPDATA", ""),
                        r"Microsoft\Windows\Start Menu\Programs\Startup\WT Chat Translator.lnk")


SETTINGS_FILE = os.path.join(HERE, "settings.json")


def load_settings():
    try:
        with open(SETTINGS_FILE, encoding="utf-8-sig") as f:  # -sig: some editors add a BOM
            cfg = json.load(f)
        return cfg if isinstance(cfg, dict) else {}
    except (OSError, ValueError):
        return {}


def save_settings(cfg):
    # Write a new file, then swap it in: being closed halfway can't leave a broken one.
    try:
        with open(SETTINGS_FILE + ".new", "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
        os.replace(SETTINGS_FILE + ".new", SETTINGS_FILE)
    except OSError:
        pass


def safe_geometry(geo):
    # If the saved spot is off-screen (e.g. a monitor was unplugged), go back to the corner.
    m = re.fullmatch(r"(\d+)x(\d+)\+(-?\d+)\+(-?\d+)", geo or "")
    if not m:
        return "420x320+40+40"
    w, h, x, y = map(int, m.groups())
    if not win.MonitorFromPoint(wintypes.POINT(x + w // 2, y + 20), 0):
        x, y = 40, 40
    return f"{w}x{h}+{x}+{y}"


CRASH_LOG = os.path.join(HERE, "crash.log")


def install_crash_log():
    """pythonw has no console, so write any crash (or a normal exit) to crash.log."""
    import atexit
    import faulthandler
    import traceback
    from datetime import datetime

    def note(text):
        try:
            with open(CRASH_LOG, "a", encoding="utf-8") as f:
                f.write(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {text}\n")
        except OSError:
            pass

    def hook(kind, exc, tb):
        note(f"{kind}:\n" + "".join(traceback.format_exception(exc.__class__, exc, tb)))

    sys.excepthook = lambda *a: hook("uncaught exception", a[1], a[2])
    threading.excepthook = lambda a: hook(f"thread {a.thread.name if a.thread else '?'} crashed", a.exc_value, a.exc_traceback)
    tk.Tk.report_callback_exception = lambda self, *a: hook("window callback error", a[1], a[2])
    try:  # hard crashes (native code) also leave a trace
        faulthandler.enable(open(CRASH_LOG, "a", encoding="utf-8"))
    except Exception:
        pass
    note("started")
    atexit.register(lambda: note("exited"))


def lock_instance():
    """A Windows-wide lock, so only one translator runs: two would draw over each other and
    fight over the hotkeys. Returns the function that unlocks it, or None if one is running."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    lock = kernel32.CreateMutexW(None, False, "WT Chat Translator")
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        return None
    return lambda: kernel32.CloseHandle(lock)


def make_shortcut():
    """Starts the translator when you sign in to Windows."""
    pythonw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    args = f'"{os.path.abspath(__file__)}" --wait' + (f" {TARGET}" if ARGS else "")
    ps = ("$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:LNK);"
          "$s.TargetPath=$env:PYW;$s.Arguments=$env:ARGS;$s.WorkingDirectory=$env:DIR;$s.Save()")
    env = dict(os.environ, LNK=SHORTCUT, PYW=pythonw, ARGS=args, DIR=HERE)
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], env=env, check=True,
                   creationflags=subprocess.CREATE_NO_WINDOW)


def install():
    make_shortcut()
    if ARGS:  # also when another language was picked in the menu before
        save_settings({**load_settings(), "translate_to": TARGET})
    pythonw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    subprocess.Popen([pythonw, os.path.abspath(__file__), "--wait"] + ARGS,
                     creationflags=subprocess.DETACHED_PROCESS)
    print("Installed. It now starts hidden with Windows and pops up when War Thunder runs.")
    print("It's running in the background now too: look for its icon next to the clock.")
    print(f"Shortcut: {SHORTCUT}")


def uninstall():
    try:
        os.remove(SHORTCUT)
        print("Removed from Windows startup. (To stop the current one: Quit in the menu of its icon next to the clock.)")
    except FileNotFoundError:
        print("It wasn't installed.")


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    if "--install" in FLAGS:
        install()
        sys.exit()
    if "--uninstall" in FLAGS:
        uninstall()
        sys.exit()
    unlock = lock_instance()
    if not unlock:
        if not WAIT_FOR_GAME:
            win.MessageBoxW(None, "It's already running. Its icon is next to the clock, maybe under the ^ arrow.",
                            "WT Chat Translator", 0x40)
        sys.exit()
    install_crash_log()
    log(f"Translating with: {'Gemini (' + GEMINI_MODEL + ')' if GEMINI_KEY else 'free Google Translate'}")
    threading.Thread(target=poll, daemon=True).start()
    root = tk.Tk()
    app = App(root)
    root.mainloop()
    translators.shutdown(wait=False, cancel_futures=True)
    unlock()
    if app.restart:
        subprocess.Popen([sys.executable, os.path.abspath(__file__)] + [a for a in sys.argv[1:] if a != "--updated"]
                         + ["--updated"], creationflags=subprocess.DETACHED_PROCESS)
