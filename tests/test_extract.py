import base64
import io
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from app.extract import READ_FIELDS
from app.extract import ClaudeExtractor, ExtractionError, clean, image_block

SAMPLE_PDF = Path(__file__).parent.parent / "eval" / "samples" / "s07.pdf"


class StubClient:
    def __init__(self, reply, stop_reason="end_turn"):
        self.calls = []
        self.reply, self.stop_reason = reply, stop_reason
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(stop_reason=self.stop_reason,
                               content=[SimpleNamespace(type="text", text=json.dumps(self.reply))])


def full_reply(**values):
    reply = {f: 0 if f.endswith(("_occurrence", "_aggregate", "_single", "_accident")) else "" for f in READ_FIELDS}
    reply.update(values)
    return reply


def png_bytes(size=(3000, 1000)):
    buf = io.BytesIO()
    Image.new("RGB", size, "white").save(buf, "PNG")
    return buf.getvalue()


def test_request_shape_and_cleaning():
    client = StubClient(full_reply(insured_name=" ABC Construction ", gl_expires="2020-04-01",
                                   gl_effective="04/01/2019", gl_each_occurrence=1000000))
    fields = ClaudeExtractor(client=client).extract(png_bytes(), "png")

    call = client.calls[0]
    assert call["model"] == "claude-sonnet-5-5"
    assert call["output_config"]["format"]["schema"]["required"] == READ_FIELDS
    assert call["fallbacks"] == "default"
    image = call["messages"][0]["content"][0]
    assert image["source"]["media_type"] == "image/jpeg"
    assert max(Image.open(io.BytesIO(base64.b64decode(image["source"]["data"]))).size) == 2000

    assert fields["insured_name"] == "ABC Construction"
    assert fields["gl_expires"] == "2020-04-01"
    assert fields["gl_effective"] is None  # not ISO, so dropped rather than guessed
    assert fields["gl_each_occurrence"] == 1000000
    assert fields["auto_combined_single"] is None and fields["auto_policy"] is None


@pytest.mark.skipif(not SAMPLE_PDF.exists(), reason="sample PDFs not downloaded")
def test_pdf_modes():
    client = StubClient(full_reply())
    ClaudeExtractor(client=client).extract(SAMPLE_PDF.read_bytes(), "pdf")
    assert client.calls[0]["messages"][0]["content"][0]["type"] == "document"
    ClaudeExtractor(client=client, pdf_mode="text").extract(SAMPLE_PDF.read_bytes(), "pdf")
    sent = client.calls[1]["messages"][0]["content"][0]
    assert sent["type"] == "text" and "GL 123456789" in sent["text"]


def test_refusal_or_cutoff_becomes_extraction_error():
    with pytest.raises(ExtractionError):
        ClaudeExtractor(client=StubClient(full_reply(), stop_reason="refusal")).extract(png_bytes(), "png")


def test_heic_is_converted_to_jpeg():
    pillow_heif = pytest.importorskip("pillow_heif")
    buf = io.BytesIO()
    pillow_heif.from_pillow(Image.new("RGB", (40, 20), "white")).save(buf, quality=50)
    block = image_block(buf.getvalue(), "heic")
    assert block["source"]["media_type"] == "image/jpeg"


def test_clean_rejects_negative_and_non_int_limits():
    assert clean({"gl_aggregate": -5, "auto_combined_single": "1000000"})["gl_aggregate"] is None
    assert clean({"auto_combined_single": "1000000"})["auto_combined_single"] is None


def test_clean_additional_insured_is_strictly_boolean():
    out = clean({"gl_addl_insd": True, "auto_addl_insd": "Y"})
    assert (out["gl_addl_insd"], out["auto_addl_insd"], out["umb_addl_insd"]) == (True, False, False)


def test_read_gaps():
    from app.extract import read_gaps
    full = {"insured_name": "ABC", "gl_expires": "2027-01-01", "unreadable": None}
    assert read_gaps(full) == []
    assert read_gaps(full | {"unreadable": "stamp over limits"}) == ["part of the file couldn't be read (stamp over limits)"]
    assert read_gaps({}) == ["the insured name couldn't be read", "no policy end date could be read"]
