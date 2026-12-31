# Branch Status: fix/e2e-reload-race

**Created:** 2026-12-31
**Design Doc:** none (test-only fix)
**Current Stage:** review

## Done

- [x] Reproduced: with `/api/use-it-up` slowed by 4 s the test failed 2 of 2 times
- [x] Fixed: same slowdown, passed 2 of 2; the whole file passed 3 of 3 at normal speed
- [x] Checked the other browser tests for the same race: none found

## Left

- [ ] Merge (nothing to deploy: no app code changed)
