---
name: readme-and-assets
description: Keep the README, screenshots, GIF, film and docs current and honest after a change to what the product does, how it is installed or how it looks. Use after a user-visible change, a new command or option, a new extra, a new port, or when someone asks to improve the README.
---

# README and assets

The README is the product's front door. It must say what Tessella does for a QA engineer in
plain words, be true today, and look good to a person skimming it.

## When a change needs README work

| The change | Update |
|---|---|
| a command or option added, renamed or removed | the command table and examples |
| a new extra, dependency or install step | the install section |
| a port, a listening rule, a deployment file | the options text and the container sections |
| a screen changed | the screenshot or GIF of it |
| a planned feature got built (or is still planned) | its line: built features are described; planned ones say "planned" |
| a new check or CI step | the CI section |

## Rules

- **Accurate first.** Run the commands you document, on the demo shop, and look at what they
  print. Out-of-date text is worse than none.
- **Plain English.** Short sentences, benefits in terms of the reader's day ("a failure becomes
  a ready ticket"), no internal nicknames.
- **No private data:** no personal email (the README uses a placeholder), no secrets, no real
  Jira or company names except the public project's own links.
- **Links point to** `github.com/sbqeng/tessella`.
- **No hints about the demo shop's defects** in the README, docs or demo files.
- **Planned features are marked planned**, not described as working.
- **Assets:** screenshots from the real dashboard on the demo data (use `dashboard-check`),
  light and dark if both matter; the GIF must show the whole flow and not crop it; the film is
  an MP4 in the repository.

## Check

```bash
git grep -n -i "gmail\|localhost:8484" -- README.md docs      # nothing private, no dead local links
```

Open the README as GitHub renders it (the owner's Chrome) and read it top to bottom once.
Report what changed and what you could not verify.
