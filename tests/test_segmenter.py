# Khmer Word Navigation: an add-on for NVDA
# Copyright (C) 2026 Dorota Krać, Zvonimir Stanecic
# This file is covered by the GNU General Public License, version 2 or later.
# See the file COPYING.txt for more details.

"""Tests for finding words in Khmer text."""

import importlib.util
import unittest
from pathlib import Path

# Do not import the package, as that requires NVDA.
_PATH = Path(__file__).parent.parent / "addon/globalPlugins/khmerWordNavigation/segmenter.py"
_spec = importlib.util.spec_from_file_location("segmenter", _PATH)
segmenter = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(segmenter)

ZWSP = "\u200b"


class TestSegment(unittest.TestCase):
	def _test(self, *words: str) -> None:
		self.assertEqual(segmenter.segment("".join(words)), list(words))

	def test_empty(self):
		self._test()

	def test_khmer(self):
		self._test("ខ្ញុំ", "ទៅ", "សាលារៀន", "ថ្ងៃ", "នេះ")

	def test_spaceBelongsToPreviousWord(self):
		self._test("ខ្ញុំ  ", "ទៅ ", "ផ្ទះ ")

	def test_punctuation(self):
		self._test("លោក", "បាន", "បន្ថែម", "ថា", "៖ ", "«", "បើ", "ប្រៀបធៀប", "»", "។")

	def test_repetitionSign(self):
		self._test("ផ្ទះ", "ធំៗ ", "ក្មេងៗ", "លេង", "បាល់")

	def test_etCetera(self):
		self._test("ឆ្កែ ", "ឆ្មា ", "។ល។")

	def test_numbers(self):
		self._test("តម្លៃ ", "១,០០០.៥០ ", "រៀល ", "1,000.50 ", "ដុល្លារ")

	def test_zeroWidthSpace(self):
		self._test("ខ្មែរ" + ZWSP, "យើង" + ZWSP, "ស្រឡាញ់")

	def test_zeroWidthNonJoiner(self):
		self._test("ប៊\u200cី", "ស្រា")

	def test_otherLanguages(self):
		self._test("abc", "ខ្ញុំ", "def ", "ខ្ញុំ", "😀", "ទៅ ", "Phnom ", "Penh", "។")

	def test_lineBreaks(self):
		self._test("ខ្ញុំ", "\r\n", "\r\n", "ទៅ", "\n", "\n", "ផ្ទះ", "\r", "abc")

	def test_incompleteClusters(self):
		for text in (
			"\u17d2",
			"\u17b6",
			"ក\u17d2",
			"\u17d2\u17d2 \u17d2",
			ZWSP,
			ZWSP * 2,
			"\u200c",
			"\ud83d",
		):
			with self.subTest(text=ascii(text)):
				self.assertEqual("".join(segmenter.segment(text)), text)

	def test_longLine(self):
		words = ["ខ្ញុំ", "ទៅ", "សាលារៀន", "ថ្ងៃ", "នេះ "] * 200
		self._test(*words)


class TestGetWordOffsets(unittest.TestCase):
	def test_consistentWithinWord(self):
		text = "Hello ខ្ញុំទៅសាលារៀន 😀។\r\nថ្ងៃនេះ" + " ខ្ញុំទៅផ្ទះ" * 100
		start = 0
		for word in segmenter.segment(text):
			end = start + len(word)
			for offset in range(start, end):
				self.assertEqual(segmenter.getWordOffsets(text, offset), (start, end))
			start = end

	def test_outOfRange(self):
		for offset in (-1, 2):
			with self.assertRaises(IndexError):
				segmenter.getWordOffsets("កក", offset)


class TestGetWordOffsetsWithFallback(unittest.TestCase):
	text = "it's ខ្ញុំទៅ"

	def test_fallbackForOtherLanguages(self):
		self.assertEqual(segmenter.getWordOffsetsWithFallback(self.text, 1, (0, 5)), (0, 5))

	def test_fallbackDoesNotIncludeKhmer(self):
		self.assertEqual(segmenter.getWordOffsetsWithFallback(self.text, 1, (0, len(self.text))), (0, 5))

	def test_fallbackIsIgnoredForKhmer(self):
		self.assertEqual(segmenter.getWordOffsetsWithFallback(self.text, 6, (5, len(self.text))), (5, 10))

	def test_fallbackDoesNotSplitLineBreak(self):
		self.assertEqual(segmenter.getWordOffsetsWithFallback("ក\r\nខ", 2, (2, 3)), (1, 3))

	def test_noFallback(self):
		self.assertEqual(segmenter.getWordOffsetsWithFallback("abc", 1, None), (0, 3))


class TestGetSyllableEnd(unittest.TestCase):
	def _test(self, *syllables: str, **kwargs) -> None:
		text = "".join(syllables)
		found = []
		start = 0
		while start < len(text):
			end = segmenter.getSyllableEnd(text, start, **kwargs)
			found.append(text[start:end])
			start = end
		self.assertEqual(found, list(syllables))

	def test_syllables(self):
		self._test("ខ្ញុំ", "ច", "ង់", "រៀ", "ន", "នៅ", "ខ្មែ", "រ")

	def test_stopsAfterSubscriptSign(self):
		self._test("ខ្", "ញុំ", "ច", "ង់", "ខ្", "មែ", "រ", stopsAfterSubscriptSign=True)

	def test_severalSubscripts(self):
		self._test("ស្ត្រី")

	def test_otherCharacters(self):
		self._test("ធំ", "ៗ", " ", "១", "២", "។", "a", "ទៅ", "\n", "ក")

	def test_incomplete(self):
		self._test("ក្", " ", "ក្")
		self._test("ប៊\u200cី")

	def test_withinSyllable(self):
		self.assertEqual(segmenter.getSyllableEnd("ខ្ញុំទៅ", 2), 5)
		self.assertEqual(segmenter.getSyllableEnd("ខ្ញុំទៅ", 4), 5)


if __name__ == "__main__":
	unittest.main()
