# Calm focus dashboard: design

Date: 2026-12-03 · Size: small change (one file, `frontend/index.html`) · Status: awaiting approval

## Intent
During a talk the presenter glances at NEX for three things: is it listening, which slide am I on, did it hear my last command. Today those are spread across eight header chips and a right column that runs off the screen. Calm focus puts those three in one centered column and tucks everything else one click away.

## Goals
- One centered column (max ~720 px) on every screen size.
- A status hero at the top of the column: state dot + "Mendengarkan · slide 4 dari 12", a live voice wave, and the last command right under it.
- The transcript in a single card below the hero.
- Controls in one centered bottom bar.
- Header reduced to: logo, app dropdown, "? Perintah", "⚙".

## Non-goals
- No backend or API changes, no new features (no slide timeline, no time-per-slide chart).
- No change to how commands, undo, wake word, or profiles behave.

## Anti-goals
- Anything needed mid-talk (state, slide, last command, pause, next/prev/undo) hidden behind a click.

## Approaches considered
A · Stage (giant slide number), B · Command center (three columns, everything visible), C · Timeline (slide strip + per-slide transcript), D · Calm focus. **D chosen by the user.**

## Where each current part goes (my calls, correct any)
| Today | Calm focus |
|---|---|
| Header state pill, Slide chip | Hero status line ("Mendengarkan · slide 4 dari 12") |
| Mic level bar + % | Voice wave in the hero, driven by the same `level` events |
| "Perintah terakhir" card | One line under the wave; rejected commands in a warning tone |
| Timer, Latensi, RTF chips | One small muted line under the hero: "12:40 · latensi 0.8 s · RTF 0.4" (kept visible for the evaluation demo) |
| "Sesi" card (judul, jumlah slide) | Before a session: a setup card in the column above the start button. During: a one-line summary ("Latihan presentasi · 12 slide") |
| "Perintah aktif" cheat sheet | A side sheet opened by "? Perintah" (same content, same NEX prefixing) |
| "Pintasan" button | "⚙" icon button, same settings drawer |
| DRY RUN, wake-word chips | Stay in the header, small, only when on |
| Session summary | Shown in the column in place of the setup card |
| Footer | Centered bar: ↶ Batalkan · ← Mundur · [Mulai sesi / Jeda] · Berikutnya → · Akhiri sesi |

## Constraints
- Keep every element id the JS uses (`state`, `slide`, `latency`, `rtf`, `timer`, `level`, `lastCmd`, `lastCmdInfo`, `transcript`, `title`, `total`, `cmdList`, `summary`, buttons) or update the JS that reads them; behaviour must not change.
- Keep the orange brand, Inter font, Indonesian copy, and the existing drawer pattern.
- `tests/test_api.py::test_live_page_is_served` expects the text "Transkrip live" on the page.

## Left to the builder
Exact spacing, number of wave bars and their animation, the side-sheet width, and the phone breakpoints.
