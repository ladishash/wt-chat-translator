# WT Chat Translator

A small overlay for Windows that translates the **War Thunder** chat while you play, and translates your replies back. It's one Python file with nothing extra to install.

> Not affiliated with or endorsed by Gaijin Entertainment. The overlay reads the chat from the local web page the game itself runs on your PC (`127.0.0.1:8111`), and the radio phrases from the game's language file. It never changes the game's files, doesn't touch its memory, and never sends key presses to the game.

![While you play: the last few messages, each with a flag, the player's name and the translation](docs/playing.png)

![The open panel: the whole chat with the original texts, and a box to type a reply](docs/panel.png)

The screenshots show sample chat over a drawn background.

## Install

You need Windows 10 or 11 and [Python](https://www.python.org/downloads/) 3.9 or newer.

1. Download `wt-chat-translator-<version>.zip` from the [latest release](https://github.com/ladishash/wt-chat-translator/releases/latest) and unzip it to a folder you'll keep.
2. Open a terminal in that folder and run:

   ```
   python wt_chat_translator.py --install
   ```

The translator now starts hidden with Windows and shows up when you're in War Thunder. For the settings, click its icon next to the clock (it may be under the **^** arrow). Set the game to borderless or windowed mode, because overlays can't be drawn over exclusive fullscreen.

To try it without installing, run `python wt_chat_translator.py`.

Chat is translated into English unless you pick another language under "Translate into" in the icon's menu.

To uninstall, run `python wt_chat_translator.py --uninstall`, choose "Quit translator" in the icon's menu, then delete the folder.

### Better translations (optional)

Without a key it uses Google Translate. An AI model understands slang, typos and Russian typed in Latin letters much better. Get a key from [Groq](https://console.groq.com/keys) (fastest, highly recommend this over Gemini) or [Google Gemini](https://aistudio.google.com/apikey), then click the icon next to the clock, choose "AI key..." and paste it there. It works right away.

One of the two is enough. Pick the model in the menu under "Translator". The key is saved in your Windows account's environment variables (`GROQ_API_KEY` or `GEMINI_API_KEY`), the same place `setx` uses.

## Use

While you play you only see the last few messages. Clicks go through to the game, and the chat disappears when it goes quiet.

| Key | What it does |
|---|---|
| Ctrl+Shift+R | Opens the full panel with the reply box |
| Ctrl+Shift+T | Hides the chat, or brings back the last messages |
| Enter | Translates your reply, copies it and returns you to the game |
| Esc | Closes the panel |

To send the reply, paste it into the game chat: Enter, Ctrl+V, Enter.

In the panel:

- To reply in someone's language, click their message. The flag next to the reply box shows the language your reply will be in.
- Right-click a message to copy it, mute the player or mark it as a radio message.
- The "⋯" button opens the settings: translator, language, opacity, text size, when to hide, AI key and hotkeys.
- Drag the chat to move it, or drag its bottom-right corner to resize it. Ctrl+mouse wheel changes the text size.

Once installed, the two hotkeys only work while you're in the game, so your browser keeps them the rest of the time. To change them, choose "Hotkeys..." in the settings and press the keys you want.

### The icon next to the clock

Click it to change any setting, even while the game is closed. You can also open the chat from there, choose whether the translator starts with Windows, or quit it.

The translator looks for a new version once a day. If there is one, you get a notification (never while the game is running). Click it, or choose "Update to ..." in the menu, and the translator updates and restarts itself. Your settings are kept, and the old script stays next to the new one as `wt_chat_translator.py.old`. Nothing is installed until you click. To turn the daily check off, untick "Check for updates every day".

## Privacy

Chat messages that need translating, and the replies you type, are sent to the translator you use: Groq, Google Gemini or Google Translate. Radio messages, muted players and (when you translate into English) messages that are clearly English stay on your PC. The daily update check asks GitHub for the latest version, without sending anything about you or your chat. The only other connection is to the game on your own PC.

The app saves its files next to the script: `settings.json`, `radio_phrases.txt` (radio messages you marked), `english_learned.txt` (words it learned are English, so they aren't sent again) and `crash.log`.

## Known limits

- Radio messages are recognized in every language of the game. This needs an up-to-date Windows 11, or Python 3.14 or newer. Otherwise the app only knows the English ones, and you can right-click a radio message and choose "Mark as radio".
- If a player types exactly what the radio says, like "Follow me!", it counts as radio.
- It can't paste into the game for you, because sending key presses to the game could be mistaken for cheating.

## License

[MIT](LICENSE)
