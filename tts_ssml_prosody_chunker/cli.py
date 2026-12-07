"""CLI for TTS SSML Prosody Chunker."""
import argparse
import json
from dataclasses import asdict
from typing import List, Optional
from .core import ProsodyConfig, TTSSSMLProsodyChunker

_DEMO_TEXT = (
    "Dr. Ada reviewed v2.4 today, and latency dropped by 40%! "
    "See https://example.com/bench?v=1.2 for full charts.\n\n"
    "```python\nprint('ignored raw syntax')\n```\n"
    "Everything is **ready** for production."
)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Stream LLM deltas into low-TTFA TTS SSML chunks")
    parser.add_argument("--text", default=_DEMO_TEXT, help="Input text to stream")
    parser.add_argument("--delta-size", type=int, default=12, help="Simulated LLM stream delta size")
    parser.add_argument("--rate", default="1.05", help="SSML prosody rate")
    args = parser.parse_args(argv)

    chunker = TTSSSMLProsodyChunker(ProsodyConfig(rate=args.rate))
    chunks = []
    step = max(1, args.delta_size)
    for idx in range(0, len(args.text), step):
        chunks.extend(chunker.feed(args.text[idx : idx + step]))
    chunks.extend(chunker.flush())

    print(json.dumps({"chunks": [asdict(c) for c in chunks]}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
