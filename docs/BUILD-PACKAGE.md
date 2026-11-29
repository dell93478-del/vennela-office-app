# Vennela Associates — Ravi agent + office app (build package)

This folder is everything Claude Code needs to build the project.

```
CLAUDE.md              ← build instructions (Claude Code reads this automatically)
docs/00 … 08           ← full specification
design/mockup/         ← clickable mockup screens (reference only)
```

Live mockup: https://claude.ai/artifact/7D749N5hgKdW3DwxxjJsYn

## How to start Claude Code

1. Unzip this folder somewhere, e.g. `C:\projects\vennela-office`.
2. (Optional) `git init` so every step is saved.
3. Open a terminal in the folder and run `claude`.
4. Paste:

> Read CLAUDE.md and every file in docs/ (00 to 08), and look at design/mockup/ for the screens. Then build the project in the order given in CLAUDE.md. Start with steps 1–3 (skeleton, login, Register page) using demo data, and run it so I can open it in my browser. After each step, run the tests, commit, and tell me what works and what is still a stub. Ask me before anything the docs leave open.

5. When it says the app is running, open the address it gives (usually http://localhost:8000) and log in with the demo user it prints.

## Still open (see docs/05 and docs/06)
- Voice platform final choice (HuskyVoice preferred) and whether it can call our API during calls.
- WhatsApp provider and Meta verification.
- Owner's real RTO offices, document lists, timelines, FAQ answers.
- Portal Helper flows (needs a screen recording of each portal flow).
