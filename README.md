# ClipSmelt Studio für Windows

**[Windows-Anleitung](WINDOWS.md)** · [ZIP herunterladen](https://github.com/cheinemann-development/clipsmelt/archive/refs/heads/main.zip)

Python 3.12 und FFmpeg installieren, den Ordner entpacken und **Start-Studio.cmd** öffnen.
Unter **Schnittplatz → Testclip erzeugen** lässt sich die lokale Verarbeitung ohne Konten prüfen.
Das Studio enthält ein deutsches Vue-Dashboard, CPU-Whisper, optionale lokale KI, YouTube und Content Rewards über MCP.
Ohne Zeitmarken durchsucht es die ganze Aufnahme, vergleicht viele Stellen und begründet jede Auswahl. Siehe [Automatische Suche](WINDOWS.md#automatische-suche-über-die-ganze-aufnahme).
Clips lassen sich prüfen, ohne neuen Whisper-Lauf korrigieren, terminieren und bis zur Gutschrift verfolgen.
Cloud-KI ist nach der Installation aus. Sie braucht ein bestätigtes Ausgabenlimit und getrennte Freigaben für Text, Bilder und Ton. Siehe [KI, Kosten und Datenfreigabe](WINDOWS.md#ki-kosten-und-datenfreigabe).
Uploads und Einreichungen brauchen eine Freigabe. Unbeaufsichtigte Veröffentlichungen sind nicht freigeschaltet. Ein vollständiger Lauf mit angenommener Einreichung steht noch aus.

Die folgende Originaldokumentation beschreibt das separate Upstream-Programm. Für das Windows-Studio gilt die [Anleitung dieses Forks](WINDOWS.md).

---

<div align="center">

# 🔥 ClipSmelt

**The clipping machine for paid clipping campaigns.**

Brands on [Content Rewards](https://contentrewards.com) and Whop pay clippers for every 1,000 views.
ClipSmelt melts a campaign's raw footage down to its best moments, edits them,
posts them and submits them for payout. You approve the clips. It does the rest.

![Built for clipping](https://img.shields.io/badge/built_for-clipping_campaigns-FF6A00)
![Content Rewards](https://img.shields.io/badge/submits_to-Content_Rewards-7C5CFF)
![Platforms](https://img.shields.io/badge/posts_to-YouTube_%C2%B7_Instagram-FF0033)
![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)
[![MIT license](https://img.shields.io/badge/license-MIT-2EA043)](LICENSE)

<img src="docs/images/dashboard.png" alt="The ClipSmelt dashboard: scheduled clips in a row, each under its posting time" width="860">

</div>

## What is clipping?

A brand, streamer or app puts up a budget and a folder of footage. Clippers cut it into Shorts and Reels, post them on
their own accounts, and get paid per 1,000 views. Platforms such as **Content Rewards** run these campaigns: each has its
own pay rate, required tags, clip lengths and deadlines, and a clip that misses one rule can earn nothing.

That's a lot of work per clip. ClipSmelt handles it:

| Clipping by hand | With ClipSmelt |
|---|---|
| Read every brief and compare what campaigns pay | Ranks campaigns by pay rate, budget left and fit with your accounts |
| Scrub through hours of footage | Finds the strongest moments for you |
| Cut, caption and resize every clip | Edits them to 9:16 with a hook and word-by-word captions |
| Remember each campaign's tags, mentions and banned topics | Checks every clip against the campaign's rules |
| Post one by one at the right hours | Posts from a queue, within safe daily limits |
| Submit the link before the window closes | Submits to Content Rewards right after posting |
| Track views and payouts in a spreadsheet | Shows posts, reviews and earnings on one dashboard |

It isn't affiliated with Content Rewards or Whop.

## How it works

```mermaid
flowchart LR
    A[Campaign] --> B[Find moments] --> C[Edit and check] --> D{You approve} --> E[Post] --> F[Submit]
```

## What it does

| | |
|---|---|
| 🔎 **Finds the moments** | Transcribes with Whisper, then scores windows by what is said and how loud it gets |
| ✂️ **Edits for the feed** | Best 1.5 seconds first, a short title with the stakes, 9:16 framing and levelled sound |
| 🤫 **Cuts the silences** | Only the parts where somebody talks or reacts stay in, with captions kept in time |
| 🔨 **Shows the bidding** | For live card auctions: reads the bid and countdown off the stream and shows them big, under titles that build suspense. Add `"card_auctions": true` to the campaign's rules (Windows) |
| 🔇 **Respects sound rules** | Some briefs allow only the footage's own sound. Add `"original_audio": true` to the campaign's rules and no effects are added |
| 💬 **Captions every word** | One word at a time, always in the same spot in the lower middle |
| ✅ **Checks the rules** | Length, required tags, banned topics, repeats and loudness, before anything can go out |
| 📅 **Posts at peak hours** | Only in the hours each platform is expected to get the most views, with daily limits and gaps between posts |
| 🤖 **Autopilot** | Optional, chosen per campaign: approved clips are edited, posted and submitted with no more clicks |
| ⏸ **Pauses instantly** | One button stops everything, or just one account |

## Quick start

You need **Python 3.11+** and **[FFmpeg](https://ffmpeg.org/download.html)** on your PATH. The commands are for Windows PowerShell.

```powershell
git clone https://github.com/Fretzzz/clipsmelt.git
cd clipsmelt
python -m venv .venv
.\.venv\Scripts\python -m pip install -e ".[whisper,llm,dev]"
copy .env.example .env
.\.venv\Scripts\agent secrets new-kek
```

Paste the key from the last command into `CLIPAGENT_KEK` in `.env`. It encrypts your account tokens.

**Try it on demo footage.** Nothing is posted: test mode is on by default.

```powershell
.\.venv\Scripts\python scripts\make_fixture.py examples\fixture\source.mp4
.\.venv\Scripts\agent account add youtube yourhandle --niche productivity --history
.\.venv\Scripts\agent account tasks <account-id>
.\.venv\Scripts\agent account done <task-id> <task-id> <task-id> <task-id> <task-id>
.\.venv\Scripts\agent account verify-cr <account-id>
.\.venv\Scripts\agent campaign add examples\campaign.example.json
.\.venv\Scripts\agent campaign accept <campaign-id>
.\.venv\Scripts\agent tick
.\.venv\Scripts\agent serve
```

Then open <http://127.0.0.1:8000>.

Clips are only made for accounts that are set up, so the account steps come first. For the demo a made-up handle is
fine; with a real account, do each task before you tick it off.

> The final edit also needs [Node.js 22](https://nodejs.org) and the
> [video-edit skill](https://github.com/tenfoldmarc/video-edit-skill) in `~/.claude/skills/video-edit`.
> Finding moments, previews and review work without them.

## Everyday use

| Command | What it does |
|---|---|
| `agent serve` | Opens the dashboard |
| `agent run` | Keeps finding, editing and checking clips |
| `agent cr-notice` | Shows a campaign's new rules notice and lets you agree to it. Until you do, that campaign's clips wait in the queue |
| `agent poster` | Posts the queue and keeps logins fresh. With `--power-off` it turns a Windows PC off after the night's last post, and only between 11 PM and 7 AM. With `DELETE_POSTED_CLIPS=true` it deletes a clip's video files once every post is up and submitted. It also checks YouTube views every hour, and tells you once when a campaign that wants an analytics recording (`"analytics_recording": true` in its rules) can have one |
| `agent status` | Shows what's waiting, posted and earning |
| `agent halt` / `agent resume` | Stops everything / starts again |

**Add a clipping campaign:** copy [`campaigns/TEMPLATE.json`](campaigns/TEMPLATE.json), fill it in from the brief and run
`agent campaign add`. It holds the pay rate, budget, clip lengths, required tags and banned topics. Every field is explained in [`campaigns/README.md`](campaigns/README.md).

**Connect an account:** open **Accounts** in the dashboard. You sign in on Google's or Meta's own page; this tool
never sees your password.

<details>
<summary><b>Autopilot in detail</b></summary>

Off until you switch it on, for the campaigns you tick. It then:

1. checks each preview with Claude against the brief, writes the title, and approves or rejects it;
2. makes the final edit and checks the finished video again;
3. queues it on every connected account the campaign accepts, within the daily limits;
4. submits the post in Content Rewards, if you ticked that.

Without an Anthropic API key the checks by Claude are off: you approve the clips and the rest still runs.
Step 4 needs `pip install playwright` and one sign-in with `agent cr-login`. If a sign-in page or a human check
appears, it stops and tells you.

</details>

<details>
<summary><b>Run it on a server</b></summary>

An x86-64 server with Ubuntu 24.04, about 4 CPUs and 8 GB of memory, with your SSH key on it:

```powershell
.\.venv\Scripts\python deploy\move.py check root@SERVER
.\.venv\Scripts\python deploy\move.py prepare root@SERVER
.\.venv\Scripts\python deploy\move.py switch root@SERVER
```

`switch` stops the copy on your PC, so two copies never post the same clip.

</details>

## What it won't do

- Create, buy or rotate accounts
- Automate likes, follows, comments or views
- Download from YouTube, TikTok, Instagram, Twitch or X: only footage you have permission to use
- Ask for passwords, or get around CAPTCHAs and two-step checks
- Move money or touch payouts

You're responsible for following each campaign's rules and each platform's terms.

## Status

| Part | State |
|---|---|
| Finding, editing, checking and reviewing clips | Working |
| Instagram posting | Working, used for real posts |
| YouTube posting | Built and connected, first real upload still to come |
| TikTok | Uploads drafts; not tried with a real account yet |
| Server version | Built, not tried on a real server yet |

## Project layout

```
clipagent/
  media/         transcription, moment finding, editing, captions, quality checks
  publishers/    YouTube, Instagram and TikTok, official APIs only
  api/           the dashboard
  policy.py      the checks in front of every action
  autopilot.py   hands-off mode
campaigns/       campaign files (yours stay on your PC)
deploy/          server setup
tests/           run with: python -m pytest -q
```

**Contributing?** Turn on the guard that blocks keys and private files from being committed:

```powershell
git config core.hooksPath .githooks
```

## License

[MIT](LICENSE). The dashboard's font, Nunito, has its own licence: the [SIL Open Font License](clipagent/api/static/nunito-license.txt)
