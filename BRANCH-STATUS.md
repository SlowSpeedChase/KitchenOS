# Branch Status: obsidian-parity

**Created:** 2026-12-15
**Design Doc:** docs/superpowers/specs/2026-12-15-obsidian-parity-design.md
**Current Stage:** testing
**Last Rebased:** 2026-12-15

## Overview

Slice 1: the vault reaches other devices without the Obsidian app open, with a parity check,
a daily backup and an alert.

## Done

- [x] Design approved, spec written
- [x] Tests first, implementation, full unit suite passing
- [x] Tool installed, first vault backup taken
- [x] Docs

## Blocked Items

- BLOCKED: rehearsal and go-live need the user's Obsidian login
- [ ] A recipe saved on the website reaches the iPad
- [ ] Stopping the job raises one Reminder (checks the Reminders permission under launchd)
- [ ] Review, merge, deploy the API so /system-health shows the check
