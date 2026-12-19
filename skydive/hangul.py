"""Repair committed modern Hangul Jamo without normalizing unrelated text."""
import re
import unicodedata


_LEAD = "ㄱㄲㄴㄷㄸㄹㅁㅂㅃㅅㅆㅇㅈㅉㅊㅋㅌㅍㅎ"
_VOWEL = "ㅏㅐㅑㅒㅓㅔㅕㅖㅗㅘㅙㅚㅛㅜㅝㅞㅟㅠㅡㅢㅣ"
_TAIL = " ㄱㄲㄳㄴㄵㄶㄷㄹㄺㄻㄼㄽㄾㄿㅀㅁㅂㅄㅅㅆㅇㅈㅊㅋㅌㅍㅎ"
_VOWELS = {"ㅗㅏ": "ㅘ", "ㅗㅐ": "ㅙ", "ㅗㅣ": "ㅚ", "ㅜㅓ": "ㅝ", "ㅜㅔ": "ㅞ",
           "ㅜㅣ": "ㅟ", "ㅡㅣ": "ㅢ", "ㅘㅣ": "ㅙ", "ㅝㅣ": "ㅞ"}
_FINALS = {"ㄱㅅ": "ㄳ", "ㄴㅈ": "ㄵ", "ㄴㅎ": "ㄶ", "ㄹㄱ": "ㄺ", "ㄹㅁ": "ㄻ",
           "ㄹㅂ": "ㄼ", "ㄹㅅ": "ㄽ", "ㄹㅌ": "ㄾ", "ㄹㅍ": "ㄿ", "ㄹㅎ": "ㅀ",
           "ㅂㅅ": "ㅄ", "ㄱㄱ": "ㄲ", "ㅅㅅ": "ㅆ"}
_COMPAT = {base + i: c for base, letters in
           ((0x1100, _LEAD), (0x1161, _VOWEL), (0x11A8, _TAIL[1:])) for i, c in enumerate(letters)}
_JAMO = r"[ᄀ-하-ᅵᆨ-ᇂㄱ-ㅣ]"
_END = re.compile("(?<!" + _JAMO + ")" + _JAMO + "+$")
_TOKENS = re.compile(r"(?i)(?:[a-z][a-z0-9+.-]{0,31}://|www\.)\S+|([가-힣][ᆨ-ᇂ])|(" + _JAMO + "+)")


def _compose(match):
    raw = match[0]
    if match[1]:
        return unicodedata.normalize("NFC", raw)
    if not match[2]:  # URLs stay byte-for-byte identical.
        return raw
    letters = raw.translate(_COMPAT) + "\0\0\0"
    result = []
    i = 0
    while i < len(raw):
        lead, vowel = letters[i:i + 2]
        if lead not in _LEAD or vowel not in _VOWEL:
            result.append(raw[i])
            i += 1
            continue
        i += 2
        while (pair := vowel + letters[i]) in _VOWELS:
            vowel = _VOWELS[pair]
            i += 1
        tail = " "
        # Reserve a consonant before a vowel for the next syllable. An
        # explicit Unicode jongseong, unlike compatibility Jamo, is final.
        laughter = letters[i:i+2] in ("ㅋㅋ", "ㅎㅎ") and letters[i + 2] not in _VOWEL
        if not laughter and letters[i] in _TAIL and (letters[i + 1] not in _VOWEL or "ᆨ" <= raw[i] <= "ᇂ"):
            tail = letters[i]
            i += 1
            if (pair := tail + letters[i]) in _FINALS and letters[i + 1] not in _VOWEL:
                tail = _FINALS[pair]
                i += 1
        result.append(chr(0xAC00 + (_LEAD.index(lead) * 21 + _VOWEL.index(vowel)) * 28 + _TAIL.index(tail)))
    return "".join(result)


def compose(text):
    return _TOKENS.sub(_compose, text)


class CommittedText:
    """Keep the raw Jamo suffix only while the same run is being extended."""

    def __init__(self):
        self.tail = None

    def edit(self, text, cursor, anchor):
        previous, self.tail = self.tail, None
        if cursor == anchor and previous:
            end, raw, shown = previous
            if (end < cursor and text[:end].endswith(shown)
                    and _END.fullmatch(text[end:cursor])):
                text = text[:end-len(shown)] + raw + text[end:]
                cursor = anchor = cursor + len(raw) - len(shown)
        fixed = compose(text)
        if fixed == text:
            return fixed, cursor, anchor
        new_cursor = len(compose(text[:cursor]))
        if anchor == cursor and (match := _END.search(text[:cursor])):
            self.tail = (new_cursor, match[0], compose(match[0]))
        return fixed, new_cursor, len(compose(text[:anchor])) if anchor != cursor else new_cursor
