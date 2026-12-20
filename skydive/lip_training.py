"""Opt-in local guided calibration. Only word labels and motion signatures are saved."""
from secrets import SystemRandom

from . import lipreading

DEFAULT_WORDS = ("화면 요약", "브라우저 열어", "다음 페이지")


def sequence(words, repeats=3):
    words = tuple(lipreading.label(w) for w in words)
    if len(set(words)) != len(words) or not 2 <= len(words) <= 6:
        raise ValueError("서로 다른 문구를 2~6개 지정하세요.")
    if repeats not in (2, 3, 4, 5):
        raise ValueError("등록 횟수는 2~5회입니다.")
    held = list(words)
    SystemRandom().shuffle(held)
    if held[0] == words[-1]:
        held[0], held[1] = held[1], held[0]
    return [(w, False) for w in words * repeats] + [(w, True) for w in held]


def same(a, b):
    return "".join(a.split()).casefold() == "".join(b.split()).casefold()


class Study:
    """Blinded scoring: a target never enters either predictor and test takes never train."""
    def __init__(self, words, repeats=3, *, book=None):
        self.book = book or lipreading.Lexicon()
        self.steps = sequence(words, repeats)
        self.index = 0
        self.scores = []
        self.last_candidates = []
        self.vocabulary = None

    def resume(self):
        # Consume earlier examples round by round without saving duplicates.
        # Re-run every verification with a new utterance.
        if self.index:
            raise ValueError("already_started")
        names = {k: len(v) for k, v in self.book.load().items()}
        pending = []
        for word, testing in self.steps:
            if not testing and names.get(word,0):
                names[word] -= 1
            else:
                pending.append((word,testing))
        self.steps = pending

    def record(self, sample, predictions=None):
        word, testing = self.steps[self.index]
        if not testing:
            self.book.update(word, sample)
        else:
            if self.vocabulary is None:
                self.vocabulary = self.book.load()
            names = [name for name, _ in lipreading.rank(sample, self.vocabulary)[:2]]
            self.last_candidates = names
            before = same(word, predictions[0]) if predictions else False if predictions == [] else None
            self.scores.append(dict(baseline=before, first=bool(names and same(word, names[0])),
                                    suggested=any(same(word,n) for n in names)))
        self.index += 1

    def report(self):
        return dict(completed=self.index, checked=len(self.scores),
                    baseline_checked=sum(row["baseline"] is not None for row in self.scores),
                    baseline=sum(row["baseline"] is True for row in self.scores),
                    first=sum(row["first"] for row in self.scores),
                    suggested=sum(row["suggested"] for row in self.scores))
