"""TTS SSML Prosody Chunker: low-TTFA streaming TTS segmentation and SSML builder."""
from .core import (
    ProsodyConfig,
    TTSChunkResult,
    TTSSSMLProsodyChunker,
)

__version__ = "0.1.0"
__all__ = [
    "ProsodyConfig",
    "TTSChunkResult",
    "TTSSSMLProsodyChunker",
]
