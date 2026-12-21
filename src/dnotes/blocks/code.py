"""Optional syntax coloring. Source text is handled solely as text."""

import keyword
import re

from PySide6.QtGui import QColor, QTextCharFormat, QSyntaxHighlighter


_SQL = (
    "SELECT FROM WHERE JOIN INNER LEFT RIGHT FULL OUTER ON GROUP BY ORDER HAVING LIMIT OFFSET "
    "INSERT INTO VALUES UPDATE SET DELETE CREATE TABLE ALTER DROP AS DISTINCT UNION ALL AND OR "
    "NOT NULL IS IN EXISTS BETWEEN CASE WHEN THEN ELSE END ASC DESC WITH OVER PARTITION"
).split()


class CodeHighlighter(QSyntaxHighlighter):
    def __init__(self, document, language: str) -> None:
        super().__init__(document)
        words = keyword.kwlist if language == "python" else _SQL
        comment = r"\#" if language == "python" else "--"
        self._tokens = re.compile(
            rf"(?P<comment>{comment}.*$)|(?P<string>'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\")"
            rf"|(?P<keyword>\b(?:{'|'.join(words)})\b)|(?P<number>\b\d+(?:\.\d+)?\b)",
            re.IGNORECASE if language == "sql" else 0,
        )
        self._formats = {}
        for name, color in (
            ("keyword", "#7136a3"), ("string", "#1b6b43"), ("comment", "#667080"), ("number", "#8a470a"),
        ):
            style = QTextCharFormat()
            style.setForeground(QColor(color))
            self._formats[name] = style

    def highlightBlock(self, text: str) -> None:
        for token in self._tokens.finditer(text):
            start = len(text[:token.start()].encode("utf-16-le", errors="surrogatepass")) // 2
            length = len(token.group().encode("utf-16-le", errors="surrogatepass")) // 2
            self.setFormat(start, length, self._formats[token.lastgroup])
