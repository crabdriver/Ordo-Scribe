import base64

from PIL import Image, ImageCms

from shared.cover_generation import ListenHubCoverClient, normalize_cover


def test_generate_cover_makes_one_request_and_writes_canonical_path(tmp_path):
    calls = []
    normalized = []

    def request_json(url, headers, payload):
        calls.append((url, headers, payload))
        return {
            "candidates": [
                {"content": {"parts": [{"inlineData": {"data": base64.b64encode(b"image").decode(), "mimeType": "image/png"}}]}}
            ]
        }

    def normalize(source, target):
        normalized.append(source.read_bytes())
        target.write_bytes(b"png")

    target = tmp_path / "assets" / "article-r1" / "cover.png"
    client = ListenHubCoverClient(api_key="key", request_json=request_json, normalize=normalize)

    result = client.generate_cover("no visible text", target)

    assert result == target
    assert len(calls) == 1
    assert calls[0][2]["provider"] == "openai"
    assert calls[0][2]["model"] == "gpt-image-2"
    assert calls[0][2]["imageConfig"] == {"imageSize": "4K", "aspectRatio": "21:9", "quality": "medium"}
    assert normalized == [b"image"]
    assert target.read_bytes() == b"png"


def test_normalize_cover_embeds_srgb_icc_profile(tmp_path):
    source = tmp_path / "source.png"
    target = tmp_path / "cover.png"
    Image.new("RGB", (3200, 1600), color=(90, 120, 150)).save(source)

    normalize_cover(source, target)

    with Image.open(target) as image:
        assert image.size == (2538, 1080)
        profile = ImageCms.ImageCmsProfile(
            __import__("io").BytesIO(image.info["icc_profile"])
        )
        assert "srgb" in ImageCms.getProfileDescription(profile).lower()
