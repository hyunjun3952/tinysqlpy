import re

ESCAPED = re.compile("[\udc80-\udcff]")


def encode_text(text: str) -> bytes:
    try: return text.encode(errors="surrogateescape")
    except UnicodeEncodeError:
        return b"".join(char.encode(errors="surrogateescape" if ESCAPED.match(char) else "surrogatepass") for char in text)


def decode_text(data: bytes) -> str:
    try: text = data.decode(errors="surrogatepass")
    except UnicodeDecodeError: return data.decode(errors="surrogateescape")
    return data.decode(errors="surrogateescape") if ESCAPED.search(text) else text
