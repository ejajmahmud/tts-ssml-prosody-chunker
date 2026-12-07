"""Streams LLM text deltas into natural TTS chunks with SSML escaping and protection."""
import re
from dataclasses import dataclass
from html import escape as xml_escape
from typing import List, Optional, Tuple

_ABBREVIATIONS = {
    "dr.", "mr.", "mrs.", "ms.", "prof.", "sr.", "jr.", "st.", "vs.", "etc.",
    "e.g.", "i.e.", "fig.", "no.", "vol.", "approx.", "inc.", "ltd.", "u.s.", "u.k.",
}

_URL_RE = re.compile(r"https?://[^\s)\]>]+")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)]+)\)")
_MD_HEADING_RE = re.compile(r"(?m)^#{1,6}\s+")
_MD_INLINE_CODE_RE = re.compile(r"`([^`]+)`")
_MD_ITALIC_RE = re.compile(r"(?<!\*)\*([^*]+)\*(?!\*)")
_MULTI_SPACE_RE = re.compile(r"[ \t]{2,}")


@dataclass
class ProsodyConfig:
    """Configuration for TTFA flushing, chunk sizing, and SSML prosody tags."""

    first_chunk_min_chars: int = 24
    first_chunk_max_chars: int = 90
    chunk_min_chars: int = 50
    chunk_max_chars: int = 220
    rate: str = "1.0"
    pitch: str = "0st"
    pause_sentence_ms: int = 260
    pause_clause_ms: int = 120
    speak_code_summary: bool = True
    code_summary_text: str = "See the code snippet."
    emit_ssml: bool = True
    words_per_minute: int = 165


@dataclass
class TTSChunkResult:
    """Emitted TTS-ready text and escaped SSML chunk."""

    chunk_index: int
    plain_text: str
    ssml: str
    boundary_type: str  # "clause_ttfa", "sentence", "paragraph", "max_chars", "code_summary", "eof"
    char_count: int
    estimated_duration_ms: int


def _clean_markdown_inline(text: str) -> str:
    """Normalize inline markdown syntax while preserving **bold** markers for SSML emphasis."""
    out = _MD_LINK_RE.sub(r"\1", text)
    out = _MD_HEADING_RE.sub("", out)
    out = _MD_INLINE_CODE_RE.sub(r"\1", out)
    out = _MD_ITALIC_RE.sub(r"\1", out)
    out = _MULTI_SPACE_RE.sub(" ", out)
    return out


def _strip_bold_markers(text: str) -> str:
    return re.sub(r"\*\*([^*]+)\*\*", r"\1", text)


def _render_ssml(text_with_bold: str, config: ProsodyConfig, boundary_type: str) -> str:
    """Build XML-safe SSML with prosody, emphasis, and trailing pause break."""
    parts: List[str] = []
    pos = 0
    for match in re.finditer(r"\*\*([^*]+)\*\*", text_with_bold):
        if match.start() > pos:
            parts.append(xml_escape(text_with_bold[pos : match.start()], quote=True))
        inner = xml_escape(match.group(1), quote=True)
        parts.append(f'<emphasis level="moderate">{inner}</emphasis>')
        pos = match.end()
    if pos < len(text_with_bold):
        parts.append(xml_escape(text_with_bold[pos:], quote=True))

    body = "".join(parts).strip()
    break_ms = config.pause_clause_ms if boundary_type == "clause_ttfa" else config.pause_sentence_ms
    break_tag = f'<break time="{break_ms}ms"/>' if break_ms > 0 else ""
    return (
        f'<speak><prosody rate="{xml_escape(config.rate, quote=True)}" '
        f'pitch="{xml_escape(config.pitch, quote=True)}">{body}{break_tag}</prosody></speak>'
    )


def _is_protected_period(buf: str, dot_idx: int) -> bool:
    """Return True if '.' at dot_idx belongs to an abbreviation, decimal, version, ellipsis, or URL."""
    # Ellipsis
    if (dot_idx + 1 < len(buf) and buf[dot_idx + 1] == ".") or (dot_idx > 0 and buf[dot_idx - 1] == "."):
        return True
    # Decimal / version number (digit.digit)
    if dot_idx > 0 and dot_idx + 1 < len(buf) and buf[dot_idx - 1].isdigit() and buf[dot_idx + 1].isdigit():
        return True
    # Inside URL span
    for m in _URL_RE.finditer(buf):
        if m.start() <= dot_idx < m.end():
            return True
    # Abbreviation check on preceding token
    start = dot_idx - 1
    while start >= 0 and not buf[start].isspace() and buf[start] not in ("(", "[", '"', "'"):
        start -= 1
    token = buf[start + 1 : dot_idx + 1].lower()
    if token in _ABBREVIATIONS:
        return True
    # Single-letter initial like "J." or dotted acronym "U.S."
    if len(token) == 2 and token[0].isalpha():
        return True
    if token.count(".") >= 2:
        return True
    return False


class TTSSSMLProsodyChunker:
    """Streaming LLM-to-TTS chunker with low-TTFA first flush and SSML generation."""

    def __init__(self, config: Optional[ProsodyConfig] = None) -> None:
        self.config = config or ProsodyConfig()
        self._raw_pending = ""
        self._text_buf = ""
        self._in_code_block = False
        self._chunk_index = 0

    def _estimate_duration_ms(self, plain_text: str) -> int:
        words = max(1, len(plain_text.split()))
        return int((words / float(max(60, self.config.words_per_minute))) * 60000.0)

    def _emit_chunk(self, raw_segment: str, boundary_type: str) -> Optional[TTSChunkResult]:
        cleaned = _clean_markdown_inline(raw_segment).strip()
        if not cleaned:
            return None
        plain = _strip_bold_markers(cleaned)
        ssml = _render_ssml(cleaned, self.config, boundary_type) if self.config.emit_ssml else ""
        res = TTSChunkResult(
            chunk_index=self._chunk_index,
            plain_text=plain,
            ssml=ssml,
            boundary_type=boundary_type,
            char_count=len(plain),
            estimated_duration_ms=self._estimate_duration_ms(plain),
        )
        self._chunk_index += 1
        return res

    def _find_split(self, buf: str, is_first: bool) -> Optional[Tuple[int, str]]:
        min_len = self.config.first_chunk_min_chars if is_first else self.config.chunk_min_chars
        max_len = self.config.first_chunk_max_chars if is_first else self.config.chunk_max_chars

        # Paragraph break
        para_idx = buf.find("\n\n")
        if para_idx != -1 and para_idx >= min_len // 2:
            return para_idx + 2, "paragraph"

        # Scan for sentence boundaries, keeping tail safety margin for URLs/abbrevs
        n = len(buf)
        for i in range(0, n):
            ch = buf[i]
            if ch in ("!", "?"):
                if i + 1 < n and buf[i + 1] in (" ", "\n", '"', "'", ")"):
                    if i + 1 >= (min_len if not is_first else 8):
                        return i + 1, "sentence"
            elif ch == ".":
                # Require lookahead whitespace so we don't split mid-decimal or mid-URL at delta edge
                if i + 1 < n and buf[i + 1] in (" ", "\n", "\t"):
                    if not _is_protected_period(buf, i) and i + 1 >= (min_len if not is_first else 8):
                        return i + 1, "sentence"

        # Low-TTFA first chunk clause flush
        if is_first and n >= min_len:
            for i in range(min_len - 1, min(n, max_len)):
                if buf[i] in (",", ";", ":", "—") and i + 1 < n and buf[i + 1] == " ":
                    # Avoid splitting inside a URL like https://... (colon followed by //)
                    if buf[i] == ":" and i + 2 < n and buf[i + 1 : i + 3] == "//":
                        continue
                    return i + 1, "clause_ttfa"

        # Hard max_chars fallback at clean whitespace outside URL
        if n >= max_len:
            cut = buf.rfind(" ", min_len // 2, max_len + 1)
            if cut == -1:
                cut = max_len
            return cut, "max_chars"

        return None

    def _process_fences(self, out: List[TTSChunkResult]) -> None:
        """Separate fenced ``` code blocks from spoken text."""
        while True:
            if not self._in_code_block:
                idx = self._raw_pending.find("```")
                if idx == -1:
                    # Keep up to 2 trailing backticks in case ``` spans a delta boundary
                    safe_end = len(self._raw_pending)
                    if self._raw_pending.endswith("``"):
                        safe_end -= 2
                    elif self._raw_pending.endswith("`"):
                        safe_end -= 1
                    if safe_end > 0:
                        self._text_buf += self._raw_pending[:safe_end]
                        self._raw_pending = self._raw_pending[safe_end:]
                    break
                self._text_buf += self._raw_pending[:idx]
                self._raw_pending = self._raw_pending[idx + 3 :]
                self._in_code_block = True
            else:
                end_idx = self._raw_pending.find("```")
                if end_idx == -1:
                    # Retain last 2 chars to catch split closing ```
                    if len(self._raw_pending) > 2:
                        self._raw_pending = self._raw_pending[-2:]
                    break
                self._raw_pending = self._raw_pending[end_idx + 3 :]
                self._in_code_block = False
                if self.config.speak_code_summary:
                    if self._text_buf.strip():
                        self._drain_text_buffer(out)
                    if self._text_buf.strip():
                        chunk = self._emit_chunk(self._text_buf, "sentence")
                        if chunk:
                            out.append(chunk)
                        self._text_buf = ""
                    summary_chunk = self._emit_chunk(self.config.code_summary_text, "code_summary")
                    if summary_chunk:
                        out.append(summary_chunk)

    def _drain_text_buffer(self, out: List[TTSChunkResult]) -> None:
        while True:
            split = self._find_split(self._text_buf, is_first=(self._chunk_index == 0))
            if split is None:
                break
            cut_idx, btype = split
            seg = self._text_buf[:cut_idx]
            self._text_buf = self._text_buf[cut_idx:].lstrip()
            chunk = self._emit_chunk(seg, btype)
            if chunk:
                out.append(chunk)

    def feed(self, delta: str) -> List[TTSChunkResult]:
        """Ingest an LLM text delta and return any ready TTS/SSML chunks."""
        if not delta:
            return []
        self._raw_pending += delta
        out: List[TTSChunkResult] = []
        self._process_fences(out)
        self._drain_text_buffer(out)
        return out

    def flush(self) -> List[TTSChunkResult]:
        """Flush all remaining buffered text at end of LLM generation."""
        out: List[TTSChunkResult] = []
        if not self._in_code_block and self._raw_pending:
            self._text_buf += self._raw_pending
            self._raw_pending = ""
        elif self._in_code_block:
            self._raw_pending = ""
            self._in_code_block = False
        self._drain_text_buffer(out)
        if self._text_buf.strip():
            chunk = self._emit_chunk(self._text_buf, "eof")
            if chunk:
                out.append(chunk)
            self._text_buf = ""
        return out
