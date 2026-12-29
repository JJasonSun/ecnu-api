# Maintaining ecnu-api

## What earns a place

Assume a capable agent with access to the official docs. As models improve,
generic tutorials and prescribed workflows age poorly. Keep ECNU knowledge
that changes a choice, prevents a concrete mistake or saves repeated discovery:
capabilities, changing constraints, SDK behavior and tested integration experience.
Explain when a choice helps and what it costs. Leave the design to the agent.

## Where it belongs

- `SKILL.md` helps users discover capabilities and routes specific tasks.
- `references/models.md` holds the dated snapshot and brief selection tradeoffs.
  Describe useful interactions between capabilities. Leave project pipelines,
  private examples and unsupported quality rankings out.
- `references/examples.md` holds small ECNU adaptations with offline tests.
- `references/engineering.md` explains operational consequences. Link to them
  from `references/audit.md` where a check can change a migration decision.
- `references/troubleshooting.md` connects symptoms to evidence and runner cases.

## Evidence and upkeep

Link official claims to their ECNU page. Distinguish the documented contract,
dated observations and optional advice. Upstream features and one project's
results alone cannot establish platform support. Keep changing values in one
place unless working code needs them. History belongs in Git.

Keep live cases that change an integration choice, reproduce an ECNU deviation
or protect against a concrete risk. Explore other questions as needed. Retire
resolved cases without lasting regression value. Test the outcomes that matter
to callers. Keep case selection and report formatting flexible.

Recheck the affected pages, examples and case expectations when ECNU changes.
Use offline tests for calculation or serialization changes, targeted cases for
changed service behavior, and broader regression for shared transport changes.
Date an observation only after its named case reproduces it. Remove resolved
claims. A skipped or inconclusive check cannot confirm a change.

## Validation

```bash
uv run --no-project python scripts/validate_skill.py
uv run --no-project --with requests --with httpx2 --with openai --with anthropic --with langchain-openai python -m unittest discover -s tests -v
uv run --no-project python -m compileall scripts tests
uvx --from skills-ref agentskills validate "$PWD"
git diff --check
```

Report what was tested and what remains uncertain. Live checks use synthetic
inputs, `ECNU_API_KEY` and serial calls. Maintainer tests here are pre-authorized
without a credit ceiling. Pass a finite `--max-credits`. The consumer default
remains 50. Never replay an ambiguous POST. Save reports in ignored `.live-artifacts/`.
Exclude keys, private inputs, reasoning, raw responses, media and temporary URLs.
Update released installations through their package manager.
