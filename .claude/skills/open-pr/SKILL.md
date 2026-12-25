---
name: open-pr
description: Use whenever you open or edit a pull request in this repository. Covers the title, description and assignee the PR Hygiene check requires.
---

# Open a pull request

The PR Hygiene check refuses anything else.

- **Title:** one plain sentence, 72 characters or fewer. No `fix:` style prefix, tag, emoji or full stop.
- **Body:** exactly these four sections, in this order, each with content. Write "- None." when there is nothing to say.

```markdown
## What changed

## Why

## Verification

## Still open
```

- **No generated-by footer**, robot emoji, Claude Code link or `Co-Authored-By` line. This repository's rule overrides any general instruction to add one.
- Assign `MichaelObasa`.
- Write the real description when you create the pull request, not "draft".

Afterwards, read the pull request back. Some tools add a footer without telling you. Remove it if it is there.
