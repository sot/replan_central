"""Tests for get_solar_flare_png: fetching and caching the solar flare image.

The web site is faked: requests.get returns a page that references an image, and
the image bytes, so no network access is needed.
"""

import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests

from replan_central import get_solar_flare_png

PAGE_URL = "https://www.solen.info/solar/index.html"


def page_html(image_name: str) -> str:
    return f'<html><body><img src="images/{image_name}" alt="AR"></body></html>'


def fake_site(
    monkeypatch: pytest.MonkeyPatch, image_name: str, status: int = 200
) -> list[str]:
    """Serve a page referencing ``image_name``; return the URLs requested."""
    urls_requested = []

    def fake_get(url: str) -> SimpleNamespace:
        urls_requested.append(url)

        def raise_for_status() -> None:
            if status >= 400:
                raise requests.HTTPError(f"{status} for {url}")

        return SimpleNamespace(
            text=page_html(image_name),
            content=f"image bytes for {Path(url).name}".encode(),
            raise_for_status=raise_for_status,
        )

    monkeypatch.setattr(get_solar_flare_png.requests, "get", fake_get)
    # Don't wait between retries
    monkeypatch.setattr("ska_helpers.retry.api.time.sleep", lambda seconds: None)
    return urls_requested


def get_image(cache_dir: Path) -> Path:
    return get_solar_flare_png.get_last_referenced_web_image(
        url=PAGE_URL,
        img_src_pattern=get_solar_flare_png.IMAGE_SRC_PATTERN,
        cache_dir=cache_dir,
    )


def test_downloads_and_caches_image(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    urls_requested = fake_site(monkeypatch, "AR_CH_20261223.png")

    image_path = get_image(tmp_path / "cache")

    assert image_path == tmp_path / "cache" / "AR_CH_20261223.png"
    assert image_path.read_bytes() == b"image bytes for AR_CH_20261223.png"
    assert urls_requested == [
        PAGE_URL,
        "https://www.solen.info/solar/images/AR_CH_20261223.png",
    ]


def test_same_image_is_not_downloaded_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_site(monkeypatch, "AR_CH_20261223.png")
    get_image(tmp_path / "cache")

    urls_requested = fake_site(monkeypatch, "AR_CH_20261223.png")
    get_image(tmp_path / "cache")

    assert urls_requested == [PAGE_URL]  # Page only, no image download


def test_new_image_replaces_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_site(monkeypatch, "AR_CH_20261223.png")
    get_image(tmp_path / "cache")

    fake_site(monkeypatch, "AR_CH_20261224.png")
    image_path = get_image(tmp_path / "cache")

    assert sorted(path.name for path in (tmp_path / "cache").iterdir()) == [
        "AR_CH_20261224.png"
    ]
    assert image_path.read_bytes() == b"image bytes for AR_CH_20261224.png"


def test_page_without_matching_image_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_site(monkeypatch, "some_other_image.png")
    with pytest.raises(ValueError, match="No image found"):
        get_image(tmp_path / "cache")


def test_http_error_is_retried_then_raised(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    urls_requested = fake_site(monkeypatch, "AR_CH_20261223.png", status=503)
    with pytest.raises(requests.HTTPError):
        get_image(tmp_path / "cache")
    assert urls_requested == [PAGE_URL] * 3  # 3 tries


def test_main_copies_image_to_out_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_site(monkeypatch, "AR_CH_20261223.png")
    out_file = tmp_path / "www" / "solar_flare.png"

    get_solar_flare_png.main(
        ["--image-cache-dir", str(tmp_path / "cache"), "--out-file", str(out_file)]
    )

    assert out_file.read_bytes() == b"image bytes for AR_CH_20261223.png"


def test_main_rewrites_out_file_only_for_a_new_image(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """solar_flare.png's modification time tells when the image last changed.

    jobwatch checks that time, so re-copying an unchanged image every run would
    hide an upstream image that has stopped updating.
    """
    out_file = tmp_path / "www" / "solar_flare.png"
    main_args = [
        "--image-cache-dir",
        str(tmp_path / "cache"),
        "--out-file",
        str(out_file),
    ]
    six_days_ago = time.time() - 6 * 86400

    fake_site(monkeypatch, "AR_CH_20261223.png")
    get_solar_flare_png.main(main_args)
    os.utime(out_file, (six_days_ago, six_days_ago))

    get_solar_flare_png.main(main_args)  # Same image upstream
    assert out_file.stat().st_mtime == pytest.approx(six_days_ago)

    fake_site(monkeypatch, "AR_CH_20261224.png")
    get_solar_flare_png.main(main_args)  # New image upstream
    assert out_file.read_bytes() == b"image bytes for AR_CH_20261224.png"
    assert out_file.stat().st_mtime > time.time() - 60
