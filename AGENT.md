# AGENT.md

GoalFlow keeps its repository-level agent guidance in **[CLAUDE.md](CLAUDE.md)**.

Claude Code loads `CLAUDE.md` automatically; other agents should read it too. Keeping one canonical copy stops the two files from drifting apart. This singular `AGENT.md` is only a source pointer: it is not an `AGENTS.md` context file, is not deployed by Pi or Codex installation, and must not be confused with the optional downstream template.

- Working **on this repository**: read [CLAUDE.md](CLAUDE.md).
- Optional guidance GoalFlow ships **for explicit downstream Pi deployment**: [`templates/pi/AGENTS.md`](templates/pi/AGENTS.md) and its [deployment guide](templates/pi/README.md).
- The runtime contract itself: [`skills/goalflow/SKILL.md`](skills/goalflow/SKILL.md) and [`skills/goalflow/references/`](skills/goalflow/references/).
