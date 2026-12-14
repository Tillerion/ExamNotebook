"""Incremental extractor for streaming ``markdown`` prose out of strict JSON answer streams.

Both AnswerDraft (v2: ``{"parts":[{"markdown":...}]}``) and AnswerDraftV3
(v3: ``{"blocks":[{"kind":"markdown","markdown":...}]}``) emit strict JSON over
OpenAI Responses ``response.output_text.delta`` events. This finite-state
extractor decodes JSON string values belonging to ``"markdown"`` keys on the
fly — handling arbitrary chunk splits, JSON escapes, and UTF-16 surrogate pairs
— so the workbench can stream readable prose to the user immediately while
preserving full post-completion schema and citation validation.
"""

from __future__ import annotations

_SIMPLE_ESCAPES: dict[str, str] = {
    '"': '"',
    "\\": "\\",
    "/": "/",
    "b": "\b",
    "f": "\f",
    "n": "\n",
    "r": "\r",
    "t": "\t",
}

_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")


class MarkdownJsonStreamExtractor:
    """Incrementally extract decoded text from ``"markdown"`` JSON string fields."""

    __slots__ = (
        "_in_string",
        "_is_key",
        "_expect_key_or_end",
        "_after_key_colon",
        "_capturing_markdown",
        "_escape",
        "_unicode_buf",
        "_high_surrogate",
        "_key_buf",
        "_last_key",
        "_emitted_any",
        "_need_block_separator",
        "_stack",
    )

    def __init__(self) -> None:
        self._in_string = False
        self._is_key = False
        self._expect_key_or_end = False
        self._after_key_colon = False
        self._capturing_markdown = False
        self._escape = False
        self._unicode_buf: list[str] | None = None
        self._high_surrogate: int | None = None
        self._key_buf: list[str] = []
        self._last_key: str | None = None
        self._emitted_any = False
        self._need_block_separator = False
        # Track container types: "{" for object, "[" for array
        self._stack: list[str] = []

    def _emit_char(self, ch: str, out: list[str]) -> None:
        if self._is_key:
            if len(self._key_buf) < 64:
                self._key_buf.append(ch)
            return
        if self._capturing_markdown:
            if self._need_block_separator:
                out.append("\n\n")
                self._need_block_separator = False
            out.append(ch)
            self._emitted_any = True

    def _flush_pending_surrogate(self, out: list[str]) -> None:
        if self._high_surrogate is not None:
            self._emit_char("\ufffd", out)
            self._high_surrogate = None

    def _emit_codepoint(self, code: int, out: list[str]) -> None:
        if 0xD800 <= code <= 0xDBFF:
            self._flush_pending_surrogate(out)
            self._high_surrogate = code
            return
        if 0xDC00 <= code <= 0xDFFF and self._high_surrogate is not None:
            combined = (
                0x10000
                + ((self._high_surrogate - 0xD800) << 10)
                + (code - 0xDC00)
            )
            self._high_surrogate = None
            self._emit_char(chr(combined), out)
            return
        self._flush_pending_surrogate(out)
        self._emit_char(chr(code), out)

    def feed(self, raw_delta: str) -> str:
        """Consume a raw JSON text delta and return newly decoded markdown prose (may be empty)."""
        if not raw_delta:
            return ""
        out: list[str] = []

        for ch in raw_delta:
            if self._in_string:
                if self._unicode_buf is not None:
                    if ch in _HEX_DIGITS:
                        self._unicode_buf.append(ch)
                        if len(self._unicode_buf) == 4:
                            code = int("".join(self._unicode_buf), 16)
                            self._unicode_buf = None
                            self._emit_codepoint(code, out)
                    else:
                        # Malformed escape: bail out of unicode escape gracefully.
                        self._unicode_buf = None
                        self._flush_pending_surrogate(out)
                    continue

                if self._escape:
                    self._escape = False
                    if ch == "u":
                        self._unicode_buf = []
                    else:
                        self._flush_pending_surrogate(out)
                        mapped = _SIMPLE_ESCAPES.get(ch)
                        if mapped is not None:
                            self._emit_char(mapped, out)
                    continue

                if ch == "\\":
                    self._escape = True
                    continue

                if ch == '"':
                    self._flush_pending_surrogate(out)
                    self._in_string = False
                    if self._is_key:
                        self._last_key = "".join(self._key_buf)
                        self._key_buf.clear()
                        self._is_key = False
                    elif self._capturing_markdown:
                        self._capturing_markdown = False
                        if self._emitted_any:
                            self._need_block_separator = True
                    continue

                self._flush_pending_surrogate(out)
                self._emit_char(ch, out)
                continue

            # Outside any JSON string literal
            if ch in " \t\r\n":
                continue

            if ch == "{":
                self._stack.append("{")
                self._expect_key_or_end = True
                self._after_key_colon = False
                self._last_key = None
            elif ch == "}":
                if self._stack and self._stack[-1] == "{":
                    self._stack.pop()
                self._expect_key_or_end = False
                self._after_key_colon = False
                self._last_key = None
            elif ch == "[":
                self._stack.append("[")
                self._expect_key_or_end = False
                self._after_key_colon = False
                self._last_key = None
            elif ch == "]":
                if self._stack and self._stack[-1] == "[":
                    self._stack.pop()
                self._expect_key_or_end = False
                self._after_key_colon = False
                self._last_key = None
            elif ch == ":":
                self._after_key_colon = True
                self._expect_key_or_end = False
            elif ch == ",":
                self._after_key_colon = False
                self._last_key = None
                self._expect_key_or_end = bool(self._stack and self._stack[-1] == "{")
            elif ch == '"':
                self._in_string = True
                self._escape = False
                self._unicode_buf = None
                self._high_surrogate = None
                if self._expect_key_or_end:
                    self._is_key = True
                    self._key_buf.clear()
                    self._expect_key_or_end = False
                    self._capturing_markdown = False
                else:
                    self._is_key = False
                    self._capturing_markdown = (
                        self._after_key_colon and self._last_key == "markdown"
                    )
                    self._after_key_colon = False
                    self._last_key = None
            else:
                # Primitive literal value (number, true, false, null)
                if self._after_key_colon:
                    self._after_key_colon = False
                    self._last_key = None

        return "".join(out)
