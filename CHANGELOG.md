# Changelog

## 0.1.1 (2026-12-30)

If a variant, start or check folder of yours holds links, repeat comparisons made with 0.1.0.

- Relative links in those folders were left out of the copies without a word. A variant whose skill or CLAUDE.md was such a link tested nothing. They are now copied as the files they lead to.
- A change inside a linked folder was not noticed, so runs of the old and the new setup were mixed. It now counts as a change. Results made with 0.1.0 from folders with links are refused for both reasons.
- `report --html` replaced any file of that name. It now replaces only its own pages, and an unusable name no longer uses up a look.
- After a mistake such as a wrong model name, the correction was refused as a changed setup although no run had finished. Runs that ended in an error no longer count for this.
- `.DS_Store`, `Thumbs.db` and `__pycache__` no longer count as a changed setup.
- `check --canary` said that both CLAUDE.md and AGENTS.md had arrived when only one was known to. It now says at least one.
- A `work_dir` inside a copied folder and a link to a folder that holds it copied themselves over and over. Both are refused with a clear message.

## 0.1.0 (2026-12-30)

First release: repeated runs of each task with each variant in fresh copies, resumable, with time and cost limits, a run planner, a check of the tasks and of whether instruction files reach the agent, an exact stratified test with correction for several variants and several looks, and reports as text, JSON and a page.
