"""Arabic text handling: normalisation, tokenisation, light stemming.

The platform never relies on exact spelling. Egyptian outlets write the same
word several ways (غريق / غريّق, النيل / النّيل, إدكو / ادكو), so every text is
normalised before matching, and both the raw and the light-stemmed form of each
token are kept for search.
"""
from __future__ import annotations

import re
import unicodedata

# diacritics (tashkeel), Quranic marks, tatweel
_DIACRITICS = re.compile(r"[\u0610-\u061A\u064B-\u065F\u0670\u06D6-\u06ED\u0640]")
_NON_WORD = re.compile(r"[^\w\u0600-\u06FF]+", re.UNICODE)
_WHITESPACE = re.compile(r"\s+")

_CHAR_MAP = {
    "أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا", "ء": "",
    "ى": "ي", "ئ": "ي", "ؤ": "و", "ة": "ه",
    "٠": "0", "١": "1", "٢": "2", "٣": "3", "٤": "4",
    "٥": "5", "٦": "6", "٧": "7", "٨": "8", "٩": "9",
}

STOPWORDS = {
    "في", "من", "على", "عن", "الى", "إلى", "مع", "هذا", "هذه", "ذلك", "تلك",
    "التي", "الذي", "الذين", "كان", "كانت", "تم", "يتم", "قد", "ما", "لا", "لم",
    "ان", "أن", "إن", "او", "أو", "و", "ثم", "كل", "بعد", "قبل", "بين", "حيث",
    "كما", "ايضا", "أيضا", "حتى", "هو", "هي", "هم", "نحن", "انت", "أنا", "به",
    "بها", "له", "لها", "فيه", "فيها", "عليه", "عليها", "منه", "منها", "وقد",
    "وكان", "وتم", "ضد", "خلال", "دون", "نحو", "اليوم", "امس", "أمس", "الان",
    "الآن", "قال", "قالت", "أكد", "اكد", "أشار", "اشار", "تصريح", "صرح",
}

_SUFFIXES = ("كما", "هما", "ات", "ون", "ين", "ان", "ها", "هم", "هن", "ية", "ه")
_PREFIXES = ("وال", "بال", "كال", "فال", "لل", "ال")


def strip_diacritics(text: str) -> str:
    return _DIACRITICS.sub("", text or "")


def normalize(text: str) -> str:
    """Normalise Arabic text for matching and search."""
    if not text:
        return ""
    text = unicodedata.normalize("NFKC", text)
    text = strip_diacritics(text)
    text = "".join(_CHAR_MAP.get(ch, ch) for ch in text)
    text = _NON_WORD.sub(" ", text)
    text = _WHITESPACE.sub(" ", text)
    return text.strip().lower()


def stem(token: str) -> str:
    """Very light Arabic stemming: strip common prefixes/suffixes."""
    if len(token) <= 3:
        return token
    for prefix in _PREFIXES:
        if token.startswith(prefix) and len(token) - len(prefix) >= 3:
            token = token[len(prefix):]
            break
    for suffix in _SUFFIXES:
        if token.endswith(suffix) and len(token) - len(suffix) >= 3:
            token = token[: -len(suffix)]
            break
    return token


def tokens(text: str, *, keep_stopwords: bool = False) -> list[str]:
    norm = normalize(text)
    if not norm:
        return []
    out = []
    for word in norm.split():
        if len(word) < 2:
            continue
        if not keep_stopwords and word in STOPWORDS:
            continue
        out.append(word)
    return out


def search_tokens(text: str) -> list[str]:
    """Tokens used for full-text search: raw + stemmed, stopwords dropped."""
    result: list[str] = []
    for word in tokens(text):
        result.append(word)
        stemmed = stem(word)
        if stemmed != word:
            result.append(stemmed)
    return result


# Arabic glues the article and prepositions onto the word: الغريق، بالمعادي،
# والترع. A term match therefore allows one clitic before the term.
_CLITIC = r"(?:وبال|فبال|بال|كال|لل|وال|فال|و|ف|ب|ل|ك|ال)?"


def term_pattern(phrase: str) -> "re.Pattern[str] | None":
    needle = normalize(phrase)
    if not needle:
        return None
    return re.compile(
        r"(?<![\w\u0600-\u06FF])" + _CLITIC + re.escape(needle) + r"(?![\w\u0600-\u06FF])"
    )


def contains_phrase(haystack_normalized: str, phrase: str) -> bool:
    """Term match on already normalised text, tolerating Arabic clitics."""
    pattern = term_pattern(phrase)
    if pattern is None:
        return False
    return pattern.search(haystack_normalized) is not None


def strip_html(html: str) -> str:
    if not html:
        return ""
    text = re.sub(r"(?is)<(script|style).*?</\1>", " ", html)
    text = re.sub(r"(?i)<br\s*/?>", " ", text)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    text = (
        text.replace("&nbsp;", " ")
        .replace("&amp;", "&")
        .replace("&quot;", '"')
        .replace("&#39;", "'")
        .replace("&lt;", "<")
        .replace("&gt;", ">")
        .replace("&mdash;", "-")
        .replace("&ndash;", "-")
    )
    return _WHITESPACE.sub(" ", text).strip()


def clean_title(title: str) -> str:
    """Drop the outlet suffix Egyptian feeds append: 'عنوان - اليوم السابع'."""
    if not title:
        return ""
    title = strip_html(title)
    for sep in (" - ", " – ", " | ", " ـ "):
        if sep in title:
            head, tail = title.rsplit(sep, 1)
            if 0 < len(tail) <= 40 and len(head) > 12:
                return head.strip()
    return title.strip()


def first_sentences(text: str, max_chars: int = 320) -> str:
    """A summary built only from the text itself. Never invents anything."""
    text = strip_html(text)
    if not text:
        return ""
    if len(text) <= max_chars:
        return text
    cut = text[: max_chars]
    for mark in (".", "،", "؟", "!", "۔"):
        idx = cut.rfind(mark)
        if idx >= max_chars * 0.5:
            return cut[: idx + 1].strip()
    return cut.rsplit(" ", 1)[0].strip() + "…"
