<p align="center">
  <img src="docs/images/ocr-trigger-clicker.png" alt="OCR Trigger Clicker" width="280">
</p>

<h1 align="center">OCR Trigger Clicker</h1>

<p align="center">
  <em>A no-code game automation tool for everyday players — spot on-screen text, build a rule in two clicks; or record once and it auto-converts into a script</em><br>
  Traditional Chinese / English / Japanese UI · Author: Sid
</p>

<p align="center">
  <img src="https://img.shields.io/badge/platform-Windows-lightgrey?style=flat-square" alt="Platform">
  <img src="https://img.shields.io/github/v/release/Sid-1996/ocr-trigger-clicker?style=flat-square&color=blue" alt="Version">
  <img src="https://img.shields.io/github/downloads/Sid-1996/ocr-trigger-clicker/total?style=flat-square&color=238636" alt="Downloads">
  <img src="https://img.shields.io/github/stars/Sid-1996/ocr-trigger-clicker?style=flat-square&color=yellow" alt="Stars">
  <img src="https://img.shields.io/github/license/Sid-1996/ocr-trigger-clicker?style=flat-square" alt="License">
</p>

<p align="center">
  <strong>English</strong> · <a href="./README.md">繁體中文</a>
</p>

---

> 🎯 **First time here? You're here to *use* it, not to read code.**
> Check the [📖 Quick Start Guide](./START.en.md) — from download to running in 3 minutes.

---

## Preview

<p align="center">
  <img src="https://sid-1996.github.io/ocr-trigger-clicker/images/readme-ocr-demo.svg" alt="Animation demo: scanning the game screen, detecting 'Claim Reward', and clicking it automatically, with the execution log updating alongside" width="880"><br>
  <em>How it works (animation): scan → detect text → auto-click — <a href="https://sid-1996.github.io/ocr-trigger-clicker/index.en.html#demo">try the interactive demo on the website and pick your own target</a></em>
</p>

<br>

<p align="center">
  <img src="docs/images/readme-color-mask.gif" alt="Image matching with color range mask animation: ignoring the background color, matching only the foreground color" width="760"><br>
  <em>Image matching + color range mask: ignore the background (or keep only a foreground color) to find buttons</em>
</p>

<br>

<p align="center">
  <img src="docs/images/OCR診斷示範.png" alt="OCR Diagnostic Panel" width="880"><br>
  <em>OCR diagnostic — real-time text recognition; pick a target, one click to create its rule</em>
</p>

<br>

---

## What it does

| | Feature | Description |
|:-:|---------|-------------|
| 🔍 | **Detect text on screen** | Tell it what text to look for and what to do — when found, it acts automatically (OCR is optimized for Traditional Chinese; the English UI auto-switches to a dedicated English model) |
| 🖼️ | **Find buttons with images** | No text? Match by image; **trim templates** or use **color-range masks** to ignore backgrounds |
| 🔗 | **Chain multiple steps** | Detect → click → wait → drag, plus numeric comparison and **number-sum** steps |
| 📂 | **Switch between tasks** | Save each game or workflow as a separate file — one-click switch |
| 📐 | **Resolution-proof (same aspect ratio)** | Coordinates are stored as window ratios — switch between same-aspect-ratio (16:9, e.g. 1080p↔900p) resolutions with no reconfiguring; different aspect ratios need re-framing |
| 👁️ | **Set up rules visually** | OCR diagnostic panel lists every readable text on screen — pick your target and hit "Create as new text rule" to fill in detection conditions automatically |
| 🎮 | **Background mode** | PrintWindow capture + Frida-injected clicks & keys — the window can be covered by other windows (but **not minimized**), zero cursor disturbance, without stealing focus (most Unity games don't support background mode — that's a game-engine limitation, not a tool issue) |
| 🔀 | **Hybrid mode** | For games that only accept foreground input (like most Unity games): detection runs on background captures with zero disturbance, and only when an action is needed does the tool bring the game to the foreground, click, then restore your previous window and mouse position (if the game is already in front, it acts directly). Ideal for low-frequency actions — e.g. the game is auto-battling through the story and you only need to tap "Next" after each stage: set up a rule once, then go do something else |
| ⌨️ | **F8 global hotkey** | Start / stop any time with F8 — no need to switch back to the tool (if paused, F8 resumes) |
| 🎬 | **Record actions** | Press F9 to record, click through the game once as a demo, then convert it into rules automatically — no manual setup (only mouse clicks are recorded; aiming at text or icons gives the best result) |
| 🔄 | **Auto-update** | Checks for new versions on launch, downloads and applies updates automatically with a restart; delta packages only fetch changed files |
| 🌐 | **Multilingual UI** | Traditional Chinese / English / Japanese, switch anytime |

---

## Quick start

<p>
  <kbd>1</kbd> Download <a href="https://github.com/Sid-1996/ocr-trigger-clicker/releases/latest"><code>OCRTriggerClicker-win-Setup.exe</code></a> → install → launch<br><br>
  <kbd>2</kbd> Select your target window → click "Start"
</p>

> 📖 For step-by-step guidance, see the [Quick Start Guide](./START.en.md).

> 💡 Built-in sample tasks: **StarSavior (星之救援者)** daily quests / racing assist → [StarSavior tasks page](./docs/starsavior.html)

---

## Share your tasks

Your saved tasks aren't just for you — share them:

<kbd>1</kbd> Click "Export Task" in the toolbar → save as a JSON file<br><br>
<kbd>2</kbd> Post it in the [Task file sharing category](https://github.com/Sid-1996/ocr-trigger-clicker/discussions/categories/%E4%BB%BB%E5%8B%99%E6%AA%94%E6%A1%88%E5%88%86%E4%BA%AB) with the JSON attached (mention the source resolution)<br><br>
<kbd>3</kbd> Others download it, click "Import Task", and it loads instantly — coordinates auto-adapt between same-aspect-ratio (16:9) resolutions; different aspect ratios need re-framing

> Task JSON is a plain-text file containing only the rules themselves plus task info like the target window title and interaction mode — never secrets like accounts or credentials.

---

## System requirements & installation

- **Windows 10 / 11** (64-bit)
- No Python needed: download Setup.exe, install once (into %LocalAppData%, with desktop & Start-menu shortcuts), and future versions update themselves
- If nothing happens, or background capture comes back as a black screen, try **right-click → Run as Administrator**

---

## Disclaimer

This tool is intended for personal automation of repetitive operations. Before using it, please make sure your usage complies with the **terms of service** of the target game / software and applicable laws. The authors and contributors are not liable for any account risk, loss, or third-party disputes arising from the use of this tool (including background mode / Frida injection). Please carefully consider whether automation is appropriate for your game.

---

## Code Signing Policy

- **How builds get published**: every executable we publish is built by this project's [GitHub Actions build workflow](.github/workflows/build.yml). A finished build must be **approved by a human** before it is published. Signing — if it is ever obtained — only ever applies to files produced by CI.
- **Approval roles**: this is a one-person project — Authors, Reviewers and Approvers are all [Sid-1996](https://github.com/Sid-1996).
- **Privacy**: the app **does not collect and does not transmit any user data** — no telemetry, no accounts, no background reporting. The only outbound connection the app itself makes is the automatic update check (it asks GitHub Releases whether a newer version exists); task JSON files are plain text holding only the rules plus task info such as the target window title and interaction mode, never credentials.
- **Current status**: **the current release is not code-signed**. Our application for the free SignPath Foundation certificate was **rejected on 2026-12-27**; the reason was **not a quality issue** but insufficient public-visibility signal for the project at that time. We welcome reapplying once the project is more established. Until then, downloaded installers stay unsigned and may be flagged and quarantined by some antivirus software (including Windows Defender).

---

<details>
<summary><strong>📖 More info</strong></summary>

- 📖 [Documentation site](https://sid-1996.github.io/ocr-trigger-clicker/index.en.html) — tutorials, examples, FAQ (English site; the Chinese one is at [繁體中文](https://sid-1996.github.io/ocr-trigger-clicker/))
- 📂 [Task file sharing](https://github.com/Sid-1996/ocr-trigger-clicker/discussions/categories/%E4%BB%BB%E5%8B%99%E6%AA%94%E6%A1%88%E5%88%86%E4%BA%AB) — download ready-made scripts
- 💬 [GitHub Discussions](https://github.com/Sid-1996/ocr-trigger-clicker/discussions) — community & ideas
- 🐛 [Issues](https://github.com/Sid-1996/ocr-trigger-clicker/issues) — bug reports & feature requests
- ⭐ [GitHub repo](https://github.com/Sid-1996/ocr-trigger-clicker) — give a star to support development

</details>

<details>
<summary><strong>🛠️ For developers</strong></summary>

- [Technical specs & comparison table](./docs/dev/TECHNICAL.md)
- [System architecture](./docs/dev/ARCHITECTURE.md)
- [Changelog](./docs/dev/CHANGELOG.md)

</details>

---

## Acknowledgements

This tool stands on the shoulders of these open-source projects:

- [Velopack](https://github.com/velopack/velopack) (MIT) — Installer & auto-update framework
- [PyQt6](https://www.riverbankcomputing.com/software/pyqt/) (GPL) — GUI framework
- [RapidOCR](https://github.com/RapidAI/RapidOCR) (Apache-2.0) — OCR engine
- [OpenCV](https://opencv.org/) (Apache-2.0) — Image processing
- [Frida](https://frida.re) (wxWindows) — Background injection
- [mss](https://github.com/BoboTiG/python-mss) (MIT) — Screen capture
- [pynput](https://github.com/moses-palmer/pynput) (LGPL) — Input simulation

See [pyproject.toml](./pyproject.toml) for the full dependency list.

---

## Sponsor

<a href="https://p.ecpay.com.tw/E0E3A"><img src="https://img.shields.io/badge/ECPAY-Buy_me_a_coffee-238636?style=for-the-badge" alt="ECPAY"></a>
<a href="https://www.paypal.com/ncp/payment/9TGC4B3MYM9A6"><img src="https://img.shields.io/badge/PayPal-Buy_me_a_coffee-00457C?style=for-the-badge" alt="PayPal"></a>
<a href="https://afdian.com/a/sid-1996"><img src="https://img.shields.io/badge/Aifadian-Support-EA4AAA?style=for-the-badge" alt="Aifadian"></a>

---

<p align="center">
  Copyright (C) 2024-2026 Sid · <a href="LICENSE">AGPLv3</a>
</p>
