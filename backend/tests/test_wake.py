import re
from pathlib import Path

import pytest

from companion.wake import MODEL_RELEASE, normalize_phrase, to_tokens


def test_normalizes_phrase():
    assert normalize_phrase("  Hey   NOVA ") == "hey nova"


@pytest.mark.parametrize(
    "bad", ["", "   ", "hey nova bot two three", "hey-nova", "hey nova!", "héy nova"]
)
def test_rejects_bad_phrase(bad):
    with pytest.raises(ValueError):
        normalize_phrase(bad)


def test_accepts_apostrophe():
    assert normalize_phrase("Nova's here") == "nova's here"


def test_tokens_for_hey_nova():
    assert to_tokens("hey nova") == "▁HE Y ▁NO V A"


def test_release_matches_android_fetch_script():
    script = Path(__file__).parents[2] / "android" / "scripts" / "fetch-native.sh"
    match = re.search(r'^KWS_MODEL_RELEASE="([^"]+)"$', script.read_text(), re.M)
    assert match is not None
    assert MODEL_RELEASE == match.group(1)
