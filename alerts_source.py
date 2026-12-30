from datetime import datetime
from html.parser import HTMLParser

import aiohttp

SOURCE = "https://t.me/s/kpszsu"


class ChannelParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.posts = []
        self.post_id = None
        self.parts = []
        self.depth = 0

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "div" and attrs.get("data-post"):
            self.post_id = int(attrs["data-post"].rsplit("/", 1)[1])
            self.parts = []
        elif tag == "div" and (self.depth or "js-message_text" in (attrs.get("class") or "").split()):
            self.depth += 1
        elif tag == "br" and self.depth:
            self.parts.append("\n")
        elif tag == "time" and attrs.get("datetime") and self.post_id:
            text = "".join(self.parts).strip()
            if text:
                sent_at = int(datetime.fromisoformat(attrs["datetime"]).timestamp())
                self.posts.append((self.post_id, sent_at, text))
            self.post_id = None

    def handle_endtag(self, tag):
        if tag == "div" and self.depth:
            self.depth -= 1

    def handle_data(self, data):
        if self.depth:
            self.parts.append(data)


def parse_posts(html):
    parser = ChannelParser()
    parser.feed(html)
    return parser.posts


async def fetch_posts():
    timeout = aiohttp.ClientTimeout(total=15)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.get(SOURCE, headers={"User-Agent": "Mozilla/5.0"}) as response:
            response.raise_for_status()
            posts = parse_posts(await response.text())
    if not posts:
        raise RuntimeError("На сторінці каналу не знайдено жодного повідомлення.")
    return posts
