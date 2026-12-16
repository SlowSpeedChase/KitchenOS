# Obsidian parity — design

## Goal

Open KitchenOS in Obsidian on any device, the iPad first, and see what the website shows:
current, led by photos, and able to change the plan.

## What was wrong (measured 2026-12-15)

- The server and Obsidian on the Mac mini use the **same folder** (`KITCHENOS_VAULT`). The
  mini's copy was current; `Adobo Chicken Enchiladas.md` had been updated that day.
- Obsidian was **not running** on the mini. Its KitchenOS window state was last written
  Oct 9, and the app log ends Oct 17. Obsidian Sync only transfers files while the app runs.
- Nothing reported the gap.

Not confirmed until the first login: that the account's Sync plan is active, and what the
cloud copy holds.

## Decisions the user made (2026-12-15)

| Decision | Choice |
|---|---|
| How files reach other devices | **Obsidian Sync** (not iCloud) |
| Browsing | Fun, easy to explore, photos wherever possible |
| Main device | iPad |
| Planning from Obsidian | Must change the same plan the website shows |

## Who owns what

| Data | Owner | Edit in Obsidian? |
|---|---|---|
| Recipes, `My Macros`, `My Meal System` | the Markdown file | Yes. The website reads the same file. |
| Meal plans | the serving ledger | Only through the web planner or its buttons. Never by parsing typed text. |
| Inventory, Cook Now, Use It Up, Price Tracker | `data/kitchenos.db` | No. Generated; the server overwrites them. |

## Slice 1: always-on sync

`obsidian-headless` (official, open beta) runs on the mini as a LaunchAgent. The version is
pinned and installed under `~/Library/Application Support/KitchenOS Sync/`.

Read from the 0.0.14 source, because its docs do not say:

- Dot folders and dot files are skipped, except the config folder. `.history` and `.lock`
  files stay on the mini. `.json` sidecars are skipped unless "unsupported" types are on.
  **Leave that off.**
- It holds a lock (`.obsidian/.sync.lock`) and refreshes it every second.
- Its state database records the hash of every file the cloud holds.
- On the first connection it **downloads cloud files that are missing locally**, so recipes
  renamed or deleted since October can come back.
- Afterwards a file missing locally is **deleted from the cloud**. An empty or unmounted
  vault would therefore empty the cloud copy.

So:

1. **Rehearsal first.** Pull the cloud copy into an empty folder (`pull-only`) and compare it
   with the live vault. Nothing live is touched. The report lists files only in the cloud,
   only on the mini, and different. The user decides about cloud-only files before go-live.
2. **Start guard.** The job refuses to start when the vault has no `Recipes/` or fewer than
   half the recipes it had at the last good start.
3. **Daily backup** of the vault, the newest 14 kept, taken before the first connection too.
4. **Parity check, not a process check.** Healthy means the lock is fresh **and** every
   syncable file older than 10 minutes has the same hash in the cloud record. It shows on
   `/system-health` and sends one Reminder per outage, not one per run.

The desktop app on the mini must have Sync disconnected for this vault. Obsidian warns that
two sync methods on one device can conflict.

## Slice 2: photos and Home

- A `Home` note with photo cards (Obsidian Bases, cards view): This Week, Cook Now, Quick, In
  Season, Freezer, By Cuisine. Bases is built in, works offline and works on iPad.
- 135 of 488 recipes have a photo. 155 more have a YouTube or web link to try. The other 198
  get a generated cuisine card until a photo is added.
- Retire the stale table dashboards and the dead `kitchenos://` buttons.

## Slice 3: planning on the iPad

- A large **Plan it** button on each recipe, and the live planner embedded in a note. Both go
  through the existing ledger API, so the website and shopping list agree.
- Needs Tailscale on. Browsing does not.
- Test the embed on the real iPad first. If it is clumsy, build a small Obsidian plugin that
  calls the same API.
- Re-render generated notes that were edited by hand on another device.

## Done means

- Slice 1: a recipe saved on the website appears on the iPad without anyone opening Obsidian
  on the mini, and stopping the job raises an alert.
- Slice 2: Home shows a picture on every recipe card, on the iPad, with Wi-Fi off.
- Slice 3: planning a recipe from Obsidian on the iPad shows on `/meal-planner`.
