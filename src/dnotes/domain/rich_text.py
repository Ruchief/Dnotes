"""Allow-listed rich text for local clipboard, persistence, and rendering."""

import html
import re
from html.parser import HTMLParser


_TAGS = frozenset({
    "p", "div", "span", "strong", "b", "em", "i", "u", "ul", "ol", "li", "sub", "sup", "br",
})
_DISCARD = frozenset({"head", "script", "style", "iframe", "object", "svg", "template"})
_STYLES = {
    "font-family": r"[\w\s,'\".-]{1,160}",
    "font-size": r"[0-9]{1,3}(?:\.[0-9]{1,2})?(?:pt|px)",
    "font-weight": r"(?:[1-9]00|bold|normal)",
    "font-style": r"(?:normal|italic|oblique)",
    "color": r"(?:#[0-9a-f]{3,8}|[a-z]{1,24})",
    "text-decoration": r"(?:underline|none)",
    "text-align": r"(?:left|center|right|justify)",
    "list-style-type": r"(?:disc|circle|square|decimal|lower-alpha|upper-alpha)",
}
_FORMATTING = re.compile(r'<(?:strong|b|em|i|u|ul|ol|sub|sup)(?:\s|>)| style="')


class _RichTextParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.output: list[str] = []
        self.open_tags: list[str] = []
        self.discarded: list[str] = []

    def handle_starttag(self, tag, attrs) -> None:
        if tag in _DISCARD:
            self.discarded.append(tag)
        if self.discarded or tag not in _TAGS:
            return
        if tag == "br":
            self.output.append("<br>")
            return
        attrs = dict(attrs)
        rules = (attrs.get("style") or "").split(";")
        if attrs.get("align"):
            rules.append(f"text-align:{attrs['align']}")
        permitted = {}
        for rule in rules:
            name, _, value = rule.partition(":")
            name, value = name.strip().lower(), value.strip()
            if name in _STYLES and re.fullmatch(_STYLES[name], value, re.IGNORECASE):
                permitted[name] = value
            elif tag in ("p", "li") and name == "-qt-paragraph-type" and value == "empty":
                # Qt writes an empty paragraph as <br>. Without this flag it loads as two lines.
                permitted[name] = value
            elif tag == "li" and name == "margin-left" and re.fullmatch(r"[1-9][0-9]{0,2}px", value):
                permitted[name] = value
        styles = "; ".join(f"{name}: {value}" for name, value in sorted(permitted.items()))
        attributes = f' style="{html.escape(styles, quote=True)}"' if styles else ""
        if tag == "li" and attrs.get("class") in ("checked", "unchecked"):
            attributes = f' class="{attrs["class"]}"' + attributes
        self.output.append(f"<{tag}{attributes}>")
        self.open_tags.append(tag)

    def handle_endtag(self, tag) -> None:
        if self.discarded:
            if self.discarded[-1] == tag:
                self.discarded.pop()
            return
        if tag in self.open_tags:
            while self.open_tags:
                current = self.open_tags.pop()
                self.output.append(f"</{current}>")
                if current == tag:
                    break

    def handle_data(self, data) -> None:
        if not self.discarded:
            self.output.append(html.escape(data))

    def fragment(self) -> str:
        return "".join(self.output + [f"</{tag}>" for tag in reversed(self.open_tags)])


def sanitize_html(markup: str) -> str:
    parser = _RichTextParser()
    parser.feed(markup)
    parser.close()
    return parser.fragment()


def formatted_fragment(markup: str) -> str | None:
    safe = sanitize_html(markup)
    return safe if _FORMATTING.search(safe.replace(' style="-qt-paragraph-type: empty"', "")) else None
