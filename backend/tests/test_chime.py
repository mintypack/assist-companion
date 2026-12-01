import io
import json
import wave
from pathlib import Path

import pytest
from conftest import app_client_with_paths
from fakes import FakeLLM

from companion.chime import (
    ChimeError,
    check_audio,
    current_chime,
    display_name,
    remove_chime,
    save_chime,
)

AUDIO = Path(__file__).parent / "fixtures" / "audio"


def wav_bytes(seconds: float, rate: int = 16_000) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(b"\x00\x00" * int(rate * seconds))
    return buffer.getvalue()


def test_check_audio_accepts_wav_mp3_and_ogg() -> None:
    assert check_audio(wav_bytes(1.5)) == ("wav", 1.5)
    ext, seconds = check_audio((AUDIO / "short.mp3").read_bytes())
    assert ext == "mp3"
    assert 0 < seconds < 1
    ext, seconds = check_audio((AUDIO / "short.ogg").read_bytes())
    assert ext == "ogg"
    assert seconds == pytest.approx(0.4)


def test_check_audio_allows_exactly_two_seconds() -> None:
    assert check_audio(wav_bytes(2.0)) == ("wav", 2.0)


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (b"", "The file is empty."),
        (b"x" * 1_000_001, "The file is over 1 MB."),
        (b"hello, not audio at all", "Use a WAV, MP3 or OGG file."),
        (wav_bytes(0), "The file holds no sound."),
        (wav_bytes(2.04), "The sound is 2.1 s long, the limit is 2 s."),
        ((AUDIO / "long.mp3").read_bytes(), "The sound is 3.1 s long, the limit is 2 s."),
    ],
)
def test_check_audio_rejects(data: bytes, message: str) -> None:
    with pytest.raises(ChimeError) as caught:
        check_audio(data)
    assert str(caught.value) == message


def test_check_audio_rejects_other_audio_formats() -> None:
    # A FLAC header is audio mutagen reads, but not a format the tablet is promised
    flac = b"fLaC\x80\x00\x00\x22" + b"\x00" * 34
    with pytest.raises(ChimeError, match=r"Use a WAV, MP3 or OGG file\."):
        check_audio(flac)


def test_display_name() -> None:
    assert display_name("C:\\sounds\\ding.mp3", "mp3") == "ding.mp3"
    assert display_name("a/b/bell\x07.wav", "wav") == "bell.wav"
    assert display_name("", "ogg") == "chime.ogg"
    assert display_name("x" * 300, "wav") == "x" * 100


def test_save_replaces_the_previous_chime(tmp_path: Path) -> None:
    first = save_chime(tmp_path, wav_bytes(0.5), "first.wav")
    assert (tmp_path / "chime.wav").is_file()
    second = save_chime(tmp_path, (AUDIO / "short.mp3").read_bytes(), "second.mp3")
    assert not (tmp_path / "chime.wav").exists()
    assert (tmp_path / "chime.mp3").read_bytes() == (AUDIO / "short.mp3").read_bytes()
    assert second.version != first.version
    assert current_chime(tmp_path) == second


def test_current_chime_ignores_missing_or_foreign_files(tmp_path: Path) -> None:
    assert current_chime(tmp_path) is None
    save_chime(tmp_path, wav_bytes(0.5), "a.wav")
    info = json.loads((tmp_path / "chime.json").read_text())
    info["file"] = "secrets.yaml"
    (tmp_path / "secrets.yaml").write_text("x: y")
    (tmp_path / "chime.json").write_text(json.dumps(info))
    assert current_chime(tmp_path) is None
    (tmp_path / "chime.json").write_text("not json")
    assert current_chime(tmp_path) is None


def test_remove_chime(tmp_path: Path) -> None:
    save_chime(tmp_path, wav_bytes(0.5), "a.wav")
    remove_chime(tmp_path)
    assert current_chime(tmp_path) is None
    assert not (tmp_path / "chime.wav").exists()
    remove_chime(tmp_path)


def test_chime_endpoints(tmp_path: Path) -> None:
    client, paths = app_client_with_paths(tmp_path, FakeLLM([]))
    data = (AUDIO / "short.ogg").read_bytes()
    with client:
        assert client.get("/api/stage/character").json()["chime"] is None
        assert client.get("/chime").status_code == 404
        assert client.get("/api/settings").json()["chime"] is None

        named = {"X-Chime-Name": "B%C3%A9ll.ogg"}
        response = client.put("/api/settings/chime", content=data, headers=named)
        assert response.status_code == 200
        saved = response.json()
        assert saved["name"] == "Béll.ogg"
        assert saved["file"] == "chime.ogg"
        assert client.get("/api/settings").json()["chime"] == saved
        stage_chime = client.get("/api/stage/character").json()["chime"]
        assert stage_chime == {"url": "/chime", "version": saved["version"]}

        served = client.get("/chime")
        assert served.status_code == 200
        assert served.content == data
        assert served.headers["cache-control"] == "no-cache"
        cached = {"If-None-Match": served.headers["etag"]}
        assert client.get("/chime", headers=cached).status_code == 304

        rejected = client.put("/api/settings/chime", content=(AUDIO / "long.mp3").read_bytes())
        assert rejected.status_code == 400
        assert rejected.json() == {"error": "The sound is 3.1 s long, the limit is 2 s."}
        too_big = client.put("/api/settings/chime", content=b"x" * 1_000_001)
        assert too_big.status_code == 413
        assert too_big.json() == {"error": "The file is over 1 MB."}
        # A rejected upload keeps the stored chime
        assert client.get("/api/stage/character").json()["chime"]["version"] == saved["version"]

        assert client.delete("/api/settings/chime").status_code == 204
        assert client.get("/api/stage/character").json()["chime"] is None
        assert client.get("/chime").status_code == 404
    assert not (paths.data / "chime.ogg").exists()
