"""tests/fake_claude.py with the styles environment's players: plays a styles scripted player
(default style_reader) over real MCP stdio. FAKE_CLAUDE_STYLES holds the style filter, like
ONE_DEAL_STYLES (the driver strips ONE_DEAL_* from the child's environment)."""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fake_claude  # noqa: E402

from one_deal.styles.baselines import STYLE_PLAYERS  # noqa: E402
from one_deal.styles.env import RecordingStyledEpisode  # noqa: E402
from one_deal.styles.scenario import parse_styles  # noqa: E402

fake_claude.BASELINES = STYLE_PLAYERS
fake_claude._RecordingEpisode = lambda seed: RecordingStyledEpisode(
    seed, parse_styles(os.environ.get("FAKE_CLAUDE_STYLES")))

if __name__ == "__main__":
    fake_claude.main()
