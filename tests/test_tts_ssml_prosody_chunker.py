import contextlib
import io
import json
import unittest
import xml.etree.ElementTree as ET
from tts_ssml_prosody_chunker import ProsodyConfig, TTSSSMLProsodyChunker
from tts_ssml_prosody_chunker.cli import main


class TestTTSSSMLProsodyChunker(unittest.TestCase):
    def test_low_ttfa_flushes_first_chunk_at_clause_boundary(self):
        chunker = TTSSSMLProsodyChunker(ProsodyConfig(first_chunk_min_chars=20, first_chunk_max_chars=80))
        out = chunker.feed("Welcome to our real-time voice agent, let us check your account right now.")
        self.assertGreaterEqual(len(out), 1)
        self.assertEqual(out[0].chunk_index, 0)
        self.assertEqual(out[0].boundary_type, "clause_ttfa")
        self.assertTrue(out[0].plain_text.endswith(","))

    def test_protects_abbreviations_decimals_and_urls(self):
        chunker = TTSSSMLProsodyChunker(ProsodyConfig(first_chunk_min_chars=200, chunk_min_chars=10))
        text = "Dr. Lin measured 3.14 ms on https://api.example.com/v1.0/run today. Next sentence!"
        out = chunker.feed(text) + chunker.flush()
        self.assertEqual(len(out), 2)
        self.assertIn("Dr. Lin measured 3.14 ms on https://api.example.com/v1.0/run today.", out[0].plain_text)
        self.assertEqual(out[1].plain_text, "Next sentence!")

    def test_fenced_code_block_not_read_verbatim(self):
        chunker = TTSSSMLProsodyChunker(ProsodyConfig(speak_code_summary=True))
        stream = [
            "Here is the fix. ``",
            "`python\nfor i in range(10):\n    print(i)\n``",
            "`\nTry running it.",
        ]
        out = []
        for d in stream:
            out.extend(chunker.feed(d))
        out.extend(chunker.flush())
        joined = " ".join(c.plain_text for c in out)
        self.assertNotIn("range(10)", joined)
        self.assertIn("See the code snippet.", joined)
        self.assertIn("Try running it.", joined)

    def test_ssml_is_valid_xml_with_escaped_chars_and_emphasis(self):
        chunker = TTSSSMLProsodyChunker()
        out = chunker.feed("Use A & B < C for **fast** results.") + chunker.flush()
        self.assertEqual(len(out), 1)
        root = ET.fromstring(out[0].ssml)
        self.assertEqual(root.tag, "speak")
        self.assertIn("&amp;", out[0].ssml)
        self.assertIn("&lt;", out[0].ssml)
        self.assertIn('<emphasis level="moderate">fast</emphasis>', out[0].ssml)

    def test_markdown_links_and_inline_code_cleaned(self):
        chunker = TTSSSMLProsodyChunker()
        out = chunker.feed("## Summary\nRead [the guide](https://docs.example.com) and run `pytest`.") + chunker.flush()
        self.assertEqual(out[0].plain_text, "Summary\nRead the guide and run pytest.")

    def test_cli_streams_and_outputs_json(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = main(["--delta-size", "10", "--rate", "1.1"])
        self.assertEqual(rc, 0)
        data = json.loads(buf.getvalue())
        self.assertGreaterEqual(len(data["chunks"]), 3)
        self.assertTrue(all(c["ssml"].startswith("<speak>") for c in data["chunks"]))
