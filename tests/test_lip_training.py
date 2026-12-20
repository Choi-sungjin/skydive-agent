"""Guided enrollment and blind verification using synthetic motion only."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skydive import lipreading
from skydive.lip_training import Study, sequence


WORDS = ("빨간 원", "파란 세모", "노란 네모")


def motion(word, take):
    """Distinct pulse frequencies with a small variation for each fresh take."""
    frequency = WORDS.index(word) + 1
    return [[(24 + take) * (-1 if (i * frequency * 2 // lipreading.STEPS) % 2 else 1)] * lipreading.DIMS
            for i in range(lipreading.STEPS)]


class StudyTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.book = lipreading.Lexicon(Path(temp.name) / "synthetic")
        # An accidental fallback to the default vocabulary must fail before any access.
        home = patch.object(Path, "home", side_effect=AssertionError("unexpected default vocabulary"))
        home.start()
        self.addCleanup(home.stop)

    def test_invalid_lessons_never_start(self):
        for words in (WORDS[:1], ("같은 말", "같은  말"), tuple(map(str, range(7))), ("가", " ")):
            with self.subTest(words=words), self.assertRaises(ValueError):
                Study(words, book=self.book)
        for repeats in (1, 6):
            with self.subTest(repeats=repeats), self.assertRaises(ValueError):
                sequence(WORDS, repeats=repeats)
        self.assertFalse(self.book.path.exists())

    def test_training_rounds_then_one_fresh_take_per_word(self):
        study = Study(WORDS, book=self.book)
        study.resume()
        count = 3 * len(WORDS)
        self.assertEqual(study.steps[:count], [(w, False) for w in WORDS * 3])
        self.assertCountEqual(study.steps[count:], [(w, True) for w in WORDS])
        self.assertNotEqual(study.steps[count - 1][0], study.steps[count][0])
        with patch.object(lipreading, "rank", wraps=lipreading.rank) as rank:
            for i, (word, _) in enumerate(study.steps[:count]):
                study.record(motion(word, i // len(WORDS)))
            rank.assert_not_called()
            self.assertEqual(study.report()["checked"], 0)
            saved = self.book.path.read_bytes()
            vocabulary = self.book.load()
            self.assertEqual(vocabulary, {w: [motion(w, i) for i in range(3)] for w in WORDS})
            with patch.object(self.book, "update") as update:
                for word, _ in study.steps[count:]:
                    query = motion(word, 4)
                    study.record(query)
                    rank.assert_called_with(query, vocabulary)
                    self.assertEqual(study.last_candidates, [word])
                    self.assertEqual(study.vocabulary, vocabulary)
                update.assert_not_called()
            self.assertEqual(self.book.path.read_bytes(), saved)
        self.assertEqual(study.report(), dict(completed=12, checked=3, baseline_checked=0,
                                              baseline=0, first=3, suggested=3))

    def test_resume_skips_only_saved_examples_and_restarts_verification(self):
        a, b, c = WORDS
        first = Study(WORDS, book=self.book)
        for i, word in enumerate((a, b, c, a)):
            first.record(motion(word, i // len(WORDS)))
        with self.assertRaisesRegex(ValueError, "already_started"):
            first.resume()
        resumed = Study(WORDS, book=self.book)
        resumed.resume()
        self.assertEqual(resumed.steps[:-3], [(w, False) for w in (b, c, a, b, c)])
        for word, _ in resumed.steps[:-3]:
            resumed.record(motion(word, len(self.book.load()[word])))
        enrolled = self.book.path.read_bytes()
        resumed.record(motion(resumed.steps[-3][0], 4))
        restarted = Study(WORDS, book=self.book)
        restarted.resume()
        self.assertCountEqual(restarted.steps, [(w, True) for w in WORDS])
        self.assertEqual(restarted.report()["checked"], 0)
        self.assertEqual(self.book.path.read_bytes(), enrolled)

    def test_only_first_two_suggestions_count_and_missing_baseline_is_excluded(self):
        study = Study(WORDS, repeats=2, book=self.book)
        for i, (word, _) in enumerate(study.steps[:-3]):
            study.record(motion(word, i // len(WORDS)))
        a, b, c = (word for word, _ in study.steps[-3:])
        ranked = [(a, .1), (b, .2), (c, .3)]
        with patch.object(lipreading, "rank", return_value=ranked):
            study.record(motion(a, 4), predictions=[a.replace(" ", "")])
            study.record(motion(b, 4), predictions=[])
            study.record(motion(c, 4))
        self.assertEqual(study.last_candidates, [a, b])
        self.assertEqual(study.report(), dict(completed=9, checked=3, baseline_checked=2,
                                              baseline=1, first=1, suggested=2))
