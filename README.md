# WT Chat Translator

This overlay translates the **War Thunder** chat while you play, and it translates your replies back too. It runs on Windows and it's just one Python file, so there's nothing extra to install.

> Not affiliated with or endorsed by Gaijin Entertainment. The overlay reads the chat from a local web page that the game itself runs on your PC (`127.0.0.1:8111`), and it gets the radio phrases from the game's language file. It never changes the game's files, touches its memory or sends key presses to the game.

![While you play: the last few messages, each with a flag, the player's name and the translation](docs/playing.png)

![The open panel: the whole chat with the original texts, and a box to type a reply](docs/panel.png)

The chat in these screenshots is made up, and the background is drawn.

## Install

You need Windows 10 or 11 and [Python](https://www.python.org/downloads/) 3.9 or newer.

1. Get `wt-chat-translator-<version>.zip` from the [latest release](https://github.com/ladishash/wt-chat-translator/releases/latest) and unzip it to a folder you'll keep.
2. Open a terminal in that folder and run:

   ```
   python wt_chat_translator.py --install
   ```

From now on it starts hidden with Windows and shows up once you're in War Thunder. Set the game to borderless or windowed mode, because no overlay can be drawn over exclusive fullscreen. For the settings, click the icon next to the clock. If you don't see it, look under the **^** arrow.

Just want to try it first? Run `python wt_chat_translator.py` and skip the install.

It translates to English by default. You can pick another language in the icon's menu under "Translate into".

If you want to remove it, run `python wt_chat_translator.py --uninstall`, choose "Quit translator" in the icon's menu and delete the folder.

### Better translations (optional)

Without a key, it uses Google Translate. An AI model is much better at slang, typos and Russian typed in Latin letters. To use one, get a key from [Groq](https://console.groq.com/keys) (fastest, highly recommend this over Gemini) or [Google Gemini](https://aistudio.google.com/apikey). You only need one of them. Then click the icon next to the clock, choose "AI key..." and paste it in. It works right away.

You can pick the model in the menu under "Translator". Your key is saved in your Windows account's environment variables (`GROQ_API_KEY` or `GEMINI_API_KEY`), which is the same place `setx` puts them.

## Use

During a match you only see the last few messages. You can click right through them, and they disappear when the chat goes quiet.

| Key | What it does |
|---|---|
| Ctrl+Shift+R | Opens the full panel with the reply box |
| Ctrl+Shift+T | Hides the chat, or brings the last messages back |
| Enter | Translates your reply, copies it and takes you back to the game |
| Esc | Closes the panel |

Your reply is copied, so you still have to paste it into the game chat: Enter, Ctrl+V, Enter.

In the panel:

- Click a message to reply in that player's language. The flag next to the reply box shows which language that is.
- Right-click a message to copy it, mute the player or mark it as a radio message.
- Click "⋯" to change the translator, language, opacity, text size, when to hide, AI key and hotkeys.
- Drag the chat to move it, or drag the bottom-right corner to resize it. Ctrl+mouse wheel makes the text bigger or smaller.

Once it's installed, the two hotkeys only work while you're in the game, so they won't get in the way in your browser. If you want different ones, choose "Hotkeys..." in the settings and press the keys you'd like.

### The icon next to the clock

All the settings are in here, and you can change them while the game is closed too. You can also open the chat, choose whether the translator starts with Windows, or quit it.

Once a day it checks if there's a new version. If there is, you get a notification, but never while the game is running. Click it, or choose "Update to ..." in the menu, and the translator updates and restarts itself. You keep your settings, and the old script stays next to the new one as `wt_chat_translator.py.old`. It won't install anything until you click. If you don't want the daily check, untick "Check for updates every day".

## Privacy

Chat messages that need translating and the replies you type go to the translator you use, which is Groq, Google Gemini or Google Translate. Radio messages and muted players stay on your PC. So do messages that are clearly English, if you translate into English.

The daily update check only asks GitHub for the latest version and sends nothing about you or your chat. Apart from that, the app only connects to the game on your own PC.

It saves a few files next to the script:

- `settings.json`
- `radio_phrases.txt`: radio messages you marked
- `english_learned.txt`: words it learned are English, so it doesn't send them again
- `crash.log`

## Known limits

- It knows the radio messages in every language of the game, but only if you have an up-to-date Windows 11, or Python 3.14 or newer. Without that it only knows the English ones. You can still right-click a radio message and choose "Mark as radio".
- If a player types exactly what the radio says, like "Follow me!", it counts as radio.
- You have to paste your reply yourself. If the app sent key presses to the game, that could be mistaken for cheating.

## License

[MIT](LICENSE)
