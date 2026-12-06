"""Convert a portal message to plain data without rendering HTML or fetching links."""

from html.parser import HTMLParser


class _MessageParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.ignored = 0

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag in ("script", "style", "head"):
            self.ignored += 1
        elif tag in ("p", "br", "div", "li", "tr") and not self.ignored:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style", "head"):
            self.ignored = max(0, self.ignored - 1)

    def handle_data(self, data: str) -> None:
        if not self.ignored:
            self.parts.append(data)


def message_text(html: str) -> str:
    parser = _MessageParser()
    parser.feed(html)
    return "\n".join(
        line.strip() for line in "".join(parser.parts).splitlines() if line.strip()
    )
