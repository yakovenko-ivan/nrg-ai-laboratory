"""Regression contract for the generalized mission role definitions.

The three NRG AI Laboratory roles must stay mission-general (not hardwired to
a single historical campaign such as E0 TP/HP) and must keep the intended
separation of duties:

* ``nrg-evidence`` and ``nrg-scientist`` are strictly read-only.
* ``nrg-architect`` may implement, but only within the candidate development
  scope; its tool list carries the write tools that make that possible.
* None of the roles is a scientific acceptance or production promotion
  authority.
"""

from pathlib import Path

import pytest

AGENTS_DIR = Path(__file__).resolve().parents[1] / ".pi" / "agents"

EXPECTED_ROLES = ("nrg-evidence", "nrg-scientist", "nrg-architect")

READ_ONLY_TOOLS = {"read", "grep", "find", "ls"}


def _parse_frontmatter(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    assert text.startswith("---\n"), f"{path.name} must start with frontmatter"
    end = text.index("\n---\n", 4)
    header = {}
    for line in text[4:end].splitlines():
        if ":" not in line:
            continue
        key, _, value = line.partition(":")
        header[key.strip()] = value.strip()
    return header


def _body(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    end = text.index("\n---\n", 4) + len("\n---\n")
    return text[end:]


@pytest.mark.parametrize("role", EXPECTED_ROLES)
def test_role_file_exists(role):
    path = AGENTS_DIR / f"{role}.md"
    assert path.is_file(), f"missing role definition {path}"


@pytest.mark.parametrize("role", EXPECTED_ROLES)
def test_role_frontmatter(role):
    header = _parse_frontmatter(AGENTS_DIR / f"{role}.md")
    assert header["name"] == role
    assert header["model"], f"{role} must declare a model"
    tools = {t.strip() for t in header["tools"].split(",") if t.strip()}
    assert tools, f"{role} must declare a tool allowlist"
    assert tools <= (READ_ONLY_TOOLS | {"edit", "write", "bash"})


def test_evidence_and_scientist_are_read_only():
    for role in ("nrg-evidence", "nrg-scientist"):
        header = _parse_frontmatter(AGENTS_DIR / f"{role}.md")
        tools = {t.strip() for t in header["tools"].split(",") if t.strip()}
        assert tools <= READ_ONLY_TOOLS, (
            f"{role} must remain read-only; got {sorted(tools)}"
        )


def test_architect_may_implement_within_candidate_scope():
    header = _parse_frontmatter(AGENTS_DIR / "nrg-architect.md")
    tools = {t.strip() for t in header["tools"].split(",") if t.strip()}
    assert READ_ONLY_TOOLS <= tools, "architect must keep its read tools"
    assert {"edit", "write", "bash"} <= tools, (
        "architect must be able to implement within candidate scope; got "
        f"{sorted(tools)}"
    )


@pytest.mark.parametrize("role", EXPECTED_ROLES)
def test_roles_are_mission_general(role):
    body = _body(AGENTS_DIR / f"{role}.md")
    # The roles serve the active mission supplied at invocation time...
    assert "currently active" in body or "active mission" in body, (
        f"{role} must reference the active mission rather than one frozen "
        "historical campaign"
    )
    # ...and must not be hardwired to a single historical campaign. The only
    # permitted "E0" mention is the documented negative example.
    e0_mentions = [
        line.strip() for line in body.splitlines() if "E0" in line
    ]
    allowed = (
        "example E0 TP/HP chemical",
        "example E0 TP/HP chemical equilibrium",
    )
    for line in e0_mentions:
        assert any(a in line for a in allowed), (
            f"{role} contains hardwired E0 text: {line!r}"
        )


def test_independence_boundaries():
    evidence = _body(AGENTS_DIR / "nrg-evidence.md")
    scientist = _body(AGENTS_DIR / "nrg-scientist.md")
    architect = _body(AGENTS_DIR / "nrg-architect.md")
    assert "Do not make the final scientific acceptance decision" in evidence
    assert "approve source changes" in scientist
    assert "approve your own architectural proposal" in architect
    assert "review" in architect.lower()


def test_architect_never_promotes_or_runs_lab_tools():
    header = _parse_frontmatter(AGENTS_DIR / "nrg-architect.md")
    tools = {t.strip() for t in header["tools"].split(",") if t.strip()}
    assert not any(t.startswith("nrg_") for t in tools), (
        "architect must not carry state-changing lab tools"
    )
    body = _body(AGENTS_DIR / "nrg-architect.md")
    assert "Do not push commits" in body
    assert "merge" in body


def test_no_stray_role_files():
    expected = {f"{role}.md" for role in EXPECTED_ROLES}
    actual = {p.name for p in AGENTS_DIR.glob("*.md")}
    assert actual == expected, f"unexpected role files: {actual ^ expected}"
