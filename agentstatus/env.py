"""Resolved filesystem locations for every provider.

Every path is overridable through an environment variable so the test-suite
(and manual debugging) never touches a real home directory.  This mirrors the
``CODEX_HOME`` / ``CLAUDE_STATUS_*`` override pattern the sibling tools use.
Z.ai has no local files; ``AGENT_STATUS_ZAI=0`` switches its row (and its
network calls) off. Ergo has no provider data at all: its row comes from the
local usage log the poortwachter and opencode-ergo append to, and the
reviewer order from the poortwachter's config file; the last review (who
reviewed and why) from its uitslagen.jsonl. The poortwachter's "Claude API"
reviewer (the Messages API on the Max plan's monthly API credit) has no row of
its own: its spend, from the log the poortwachter appends to, goes on the
Claude row. ``None`` for any of these paths
(the test default) means "not there".
"""

from __future__ import annotations

import dataclasses
import os
from pathlib import Path


@dataclasses.dataclass(frozen=True)
class Env:
    codex_home: Path
    claude_home: Path
    claude_json: Path
    claude_projects: Path
    omarchy_claude_cache: Path
    zai_enabled: bool = True
    ergo_usage: Path | None = None
    poortwachter_config: Path | None = None
    poortwachter_verdicts: Path | None = None
    claude_api_usage: Path | None = None

    @classmethod
    def resolve(cls) -> "Env":
        home = Path.home()

        def env_path(name: str, default: Path) -> Path:
            value = os.environ.get(name)
            return Path(value) if value else default

        claude_home = env_path("AGENT_STATUS_CLAUDE_HOME", home / ".claude")
        return cls(
            codex_home=env_path("AGENT_STATUS_CODEX_HOME", home / ".codex"),
            claude_home=claude_home,
            claude_json=env_path("AGENT_STATUS_CLAUDE_JSON", home / ".claude.json"),
            claude_projects=env_path(
                "AGENT_STATUS_CLAUDE_PROJECTS", claude_home / "projects"
            ),
            omarchy_claude_cache=env_path(
                "AGENT_STATUS_OMARCHY_CACHE",
                home / ".cache/omarchy/agent-usage/claude-limits.json",
            ),
            zai_enabled=os.environ.get("AGENT_STATUS_ZAI", "").strip().lower()
            not in ("0", "off", "no", "false"),
            ergo_usage=env_path(
                "AGENT_STATUS_ERGO_USAGE", home / ".local/state/ergo-gebruik.jsonl"
            ),
            poortwachter_config=env_path(
                "AGENT_STATUS_POORTWACHTER_CONFIG",
                home / ".config/poortwachter/config.toml",
            ),
            claude_api_usage=env_path(
                "AGENT_STATUS_CLAUDE_API_USAGE", home / ".local/state/claude-api-gebruik.jsonl"
            ),
            poortwachter_verdicts=env_path(
                "AGENT_STATUS_POORTWACHTER_UITSLAGEN",
                home / ".local/state/poortwachter/codex-claude/uitslagen.jsonl",
            ),
        )
