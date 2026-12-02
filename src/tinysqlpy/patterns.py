import re

NEVER = re.compile(r"(?!)")
GLOB_TOKEN = re.compile(r"\[\^?+\]?+[^\]]*\]|.", re.DOTALL)
CLASS_ITEM = re.compile(r"(.)-(.)|(.)", re.DOTALL)


def join(segments: list[str], flags: int = 0) -> re.Pattern[str]:
    first, *rest = segments
    if not rest: return re.compile(first, re.DOTALL | flags)
    *middle, last = rest
    return re.compile(first + "".join(f"(?>.*?{segment})" for segment in middle) + ".*" + last, re.DOTALL | flags)


def like_pattern(pattern: str, escape: str | None) -> re.Pattern[str]:
    segments = [""]; chars = iter(pattern)
    for char in chars:
        if char == escape:
            if (literal := next(chars, None)) is None: return NEVER
            segments[-1] += re.escape(literal); continue
        if char == "%": segments.append(""); continue
        segments[-1] += "." if char == "_" else re.escape(char)
    return join(segments, re.IGNORECASE | re.ASCII)


def char_class(body: str) -> str:
    negation = "^" if body.startswith("^") else ""
    body = body.removeprefix("^")
    items = [re.escape("]")] if body.startswith("]") else []
    for low, high, single in CLASS_ITEM.findall(body.removeprefix("]")):
        if single: items.append(re.escape(single)); continue
        items.append(re.escape(low) + (f"-{re.escape(high)}" if low <= high else ""))
    return f"[{negation}{''.join(items)}]"


def glob_pattern(pattern: str) -> re.Pattern[str]:
    segments = [""]
    for token in GLOB_TOKEN.findall(pattern):
        if token == "[": return NEVER
        if token == "*": segments.append(""); continue
        if token == "?": segments[-1] += "."; continue
        segments[-1] += char_class(token[1:-1]) if len(token) > 1 else re.escape(token)
    return join(segments)
