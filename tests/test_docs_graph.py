"""The Mermaid diagram in docs/milestone2.md matches the graph's path maps."""

import re
from pathlib import Path

from src.graph import AFTER_DECIDE, AFTER_NEXT, AFTER_TOOL, EDGES

DOC = Path(__file__).resolve().parent.parent / "docs" / "milestone2.md"


def _diagram_edges():
    text = DOC.read_text(encoding="utf-8")
    diagram = text.split("```mermaid", 1)[1].split("```", 1)[0]
    edges = {}
    for line in diagram.splitlines():
        m = re.match(r"\s*(\w+) -- ([A-Z_ /]+) --> (\w+)", line)
        if m:
            for event in m[2].split("/"):
                edges[(m[1], event.strip())] = m[3]
    return edges


def _graph_edges():
    edges = {("next_email", e): n for e, n in AFTER_NEXT.items()}
    edges |= {("decide", e): n for e, n in AFTER_DECIDE.items()}
    edges |= {("run_tool", e): n for e, n in AFTER_TOOL.items()}
    fixed = dict(EDGES)
    edges[("ask_user", "USER_REPLIED")] = fixed["ask_user"]
    edges[("finish_email", "EMAIL_DONE")] = fixed["finish_email"]
    edges[("email_stopped", "EMAIL_DONE")] = fixed["email_stopped"]
    return edges


def test_mermaid_diagram_matches_the_graph():
    assert _diagram_edges() == _graph_edges()
