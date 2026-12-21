---
description: Review finOps code and Markdown with the finops-reviewer agent
argument-hint: [paths or "docs" | "code"]
---
Use the `finops-reviewer` subagent to review: $ARGUMENTS

If no argument is given, review the whole repository (code first, then all Markdown). Pass the agent
the exact scope, have it run pytest and ruff as evidence, and then show me its report unchanged
followed by a short list of the fixes you recommend making first. Do not edit any file until I say so.
