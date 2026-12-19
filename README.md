# GradMate Studio

Makes daily and weekly posts and short videos for gradmate.ai on this machine, shows them in Discord for approval, and publishes them to your social accounts.

```
schedule / Discord chat ─> topic + facts ─> local models ─> draft in a Discord thread
                                                              │ Approve ─> next slot / pick time / now / choose accounts ─> Postiz ─> social accounts
                                                              │ Change  ─> words / picture / topic / format / your note ─> new version
                                                              └ Skip
```

Built on [ComfyUI](https://github.com/comfyanonymous/ComfyUI) for pictures and video and [Postiz](https://github.com/gitroomhq/postiz-app) for publishing.

## Models (all local)

| Job | Model |
|---|---|
| Text, chat, fact checks | Qwen3 30B (Ollama) |
| Pictures | Z-Image-Turbo (ComfyUI) |
| Video | Wan 2.2 14B image-to-video, 4 steps (ComfyUI) |
| Voice-over | Kokoro |
| Captions for uploaded clips | Whisper small.en |

The code refuses any model address that is not on this machine. ComfyUI starts with its paid API nodes disabled. The network is used only for public facts (gradmate.ai, official immigration feeds, web search), Discord and Postiz.

## Finish the setup

`.venv/bin/python -m gradmate_bot doctor` shows what is still missing.

1. **Discord bot.** At https://discord.com/developers/applications create an app. Under Bot, turn on *Message Content Intent* and copy the token. Under OAuth2, invite it with scopes `bot` and `applications.commands` and these permissions: View Channels, Send Messages, Create Public Threads, Send Messages in Threads, Attach Files, Embed Links, Read Message History, Add Reactions, Manage Messages (to pin).
2. **.env.** Set `DISCORD_TOKEN`, `DISCORD_CHANNEL_ID` and `DISCORD_APPROVERS` (user or role IDs). With no approvers set, only people with *Manage Server* can use the studio.
3. **Publishing.** Install Docker, then run `deploy/postiz.sh https://social.your-domain.com`. Register in Postiz, add each network's app keys, connect the accounts, and put the API key in `.env`.
   Instagram, Threads and TikTok download media by URL, so Postiz needs a public https address. Meta, TikTok and YouTube also review new apps before they allow public posts; until then TikTok and YouTube posts may stay private.
4. **Run it.** `deploy/install_service.sh` runs the bot in the background and after reboots.

5. **Automatic updates.** `deploy/install_auto_update.sh` checks GitHub every minute and installs new commits from `main`. The tests run first, it waits for drafts and posts in progress, and it returns to the previous version if the bot does not come back. Results appear in the studio channel. Anyone who can push to `main` can run code on this machine, so limit who has write access. Edit `config.yaml` through git too: uncommitted edits here pause updates. Logs: `journalctl --user -u gradmate-update`.

New machine: `scripts/setup.sh`.

## Using it

- `/studio` opens the panel: create, review, calendar, clips, settings.
- Type in the channel: "make a vocabulary video for laconic", "find an assistantship on the web". Inside a draft's thread, say what to change.
- Drop a video to turn it into a captioned, branded post. Every Thursday the bot asks for clips.
- Every draft's files are attached in its thread for download. If a video is over Discord's limit you get a smaller copy; the full one is in `data/media/<id>/`.
- Chat never publishes. Only the buttons do, and only for approvers.
- **Autopilot** (Settings) lets chosen kinds post without approval. It starts off, and is never available for immigration, mentors, ready-made ads or uploaded clips.

## Post types

| Kind | Where the facts come from |
|---|---|
| Assistantship, roundup, closing soon | gradmate.ai listings; every other day, web search |
| Vocabulary, quiz | Word list and WordNet |
| Mentor spotlight | Public mentor directory |
| Immigration update | US Federal Register, IRCC (Canada), UKVI |
| Application tip | GradMate blog |
| Ready-made ad | Finished ads in `data/ads/` (with an optional `.srt` beside each), published unchanged |
| Relatable, your own idea, your clip | Original scenes, or what you provide |

Names, links and deadlines are copied from the source by code. Model-written claims must have their numbers in the source, and assistantship highlights need a word-for-word quote. A second model pass checks the rest. These checks catch most mistakes, not all, so read a draft before approving it.

## Change things

- Times, kinds, slots, voice: `config.yaml`, then `systemctl --user restart gradmate-studio`
- Ads and footage from `VideoEditor.zip`: `.venv/bin/python scripts/import_library.py`
- Words: `assets/words.txt`. Background music: put licensed files in `assets/music/`
- Card design: `gradmate_bot/cards.py`. Prompts: `gradmate_bot/content.py`
- One post without Discord: `.venv/bin/python -m gradmate_bot make vocabulary --choice laconic`
- Tests: `.venv/bin/python -m pytest`

## If publishing goes wrong

Each account is tracked separately. "Try failed accounts again" only resends where the network clearly refused. An account marked ❓ gave no clear answer and may already show the post, so it is never resent; check it by hand.
