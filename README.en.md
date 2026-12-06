# Agent Hub

**Three agents, one hub.** A local web hub for the three command-line coding agents — Claude Code, Codex and Antigravity: see at a glance who is working and who is waiting for you; find every project, session and deliverable; and when you're away from your desk, keep going from your phone through your own relay, end-to-end encrypted.

[中文](README.md) · Deploy (written for your AI): [DEPLOY.md](DEPLOY.md) (Chinese) · Security: [SECURITY.md](SECURITY.md) (Chinese) · License: MIT

> A personal tool, cleaned up and open-sourced. **It is not a one-click installer.** Give this repository to your own AI agent and ask it to read DEPLOY.md and set things up for your machine — your OS, which agents you use, whether you want remote access. The docs are in Chinese; current agents read them fine.

## What it does

- **Live panel** — one card per running agent: waiting for you / done / working / idle, prompt-cache countdown, context size; click to jump back to that terminal.
- **Projects are folders** — any folder with an `AGENTS.md` becomes a project; sessions from all three agents are grouped by project and full-text searchable.
- **Deliverables, one click away** — agents run `hub add` and hand you a link: images, galleries, PDFs, web pages, video, Markdown — viewable and annotatable.
- **One set of rules and skills for all three agents** — a single `AGENTS.md` and one skills folder ([agents-md/](agents-md/)).
- **Notifications** — desktop and phone push when an agent finishes or needs you.
- **Remote control of real terminals** — sessions started through `hub run` can be watched and driven from your phone.
- **Works on any device** — iPhone, Android, Windows, Mac browsers; installable as a web app.
- **Remote big files** — PDFs page by page, image previews, 720p video previews, streamed; built-in speed test.
- **End-to-end encrypted remote** — device pairing plus a password; the relay only forwards ciphertext.
- **Your data stays local** — the index is just a cache; the truth lives in your project folders and the agents' own records.
- **Session summaries (optional)** — off by default; bring your own API key.

## Platforms

macOS: full support. Windows / Linux: the core is pure Python standard library and portable; OS-specific pieces (service, notifications, terminal jump, crypto library, pty) come with porting notes, **not tested**. Relay: Cloudflare Worker (ready); a self-hosted Node relay is planned.

## Principles

Reads only the agents' local session records, never their credentials. Never spends your subscription in the background (no unattended `claude -p`). Forwards only what you type or tap — never auto-answers or auto-approves. Zero third-party dependencies for the hub itself.

---

MIT License © 2026 ArchGeek
