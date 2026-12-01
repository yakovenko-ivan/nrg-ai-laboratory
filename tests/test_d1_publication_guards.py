"""D1 narrow publication and extension-discovery regressions."""
from pathlib import Path
import pytest
from nrg_control.sanitize import SanitizationError, sanitize_text

ROOT = Path(__file__).resolve().parents[1]

def test_fine_grained_pat_rejected():
    with pytest.raises(SanitizationError):
        sanitize_text("github_pat_" + "x" * 40, 4096)

@pytest.mark.parametrize("name", ["nrg-local-lead", "nrg-local-continuation", "nrg-mission"])
def test_commissioning_extension_not_auto_discovered(name):
    assert not (ROOT / ".pi/extensions" / name).exists()
    assert (ROOT / "commissioning/pi-extensions" / name).is_dir()
