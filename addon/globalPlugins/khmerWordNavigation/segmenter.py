# Khmer Word Navigation: an add-on for NVDA
# Copyright (C) 2026 Dorota Krać, Zvonimir Stanecic
# This file is covered by the GNU General Public License, version 2 or later.
# See the file COPYING.txt for more details.

"""Word segmentation for Khmer text.

Khmer is written without spaces between words, so word boundaries have to be predicted.
This is a dependency free implementation of the word tokenizer of khmer-nltk
(https://github.com/VietHoang1512/khmer-nltk, Copyright Phan Viet Hoang, Apache License 2.0):
a conditional random field decides for each character cluster whether it starts a word.
In contrast to khmer-nltk, the text is never modified, so results are offsets in the original text.

This module does not depend on NVDA, which allows for testing it separately.
"""

import os
import re
import struct
import sys
import unicodedata
from array import array
from bisect import bisect_left, bisect_right
from collections.abc import Iterator
from functools import lru_cache
from hashlib import blake2b
from typing import NamedTuple

MODEL_PATH = os.path.join(os.path.dirname(__file__), "khmerWords.crf")
_MODEL_MAGIC = b"KHMCRF01"
_MODEL_HEADER = struct.Struct("<8sI4d")

_KHMER = re.compile("[\u1780-\u17ff\u19e0-\u19ff]")
_LINE_BREAKS = "\r\n\v\f\x1c\x1d\x1e\x85\u2028\u2029"
_WHITESPACE = re.compile(r"\s+")
#: Lines longer than this are segmented in several pieces, which are separated at whitespace.
_PIECE_LENGTH = 400

#: An invisible space, which authors use to mark word boundaries in Khmer text.
_ZERO_WIDTH_SPACE = "\u200b"
#: Invisible characters that only influence rendering: soft hyphen, (non-)joiners, word joiner and BOM.
_IGNORABLE = frozenset("\u00ad\u200c\u200d\u2060\ufeff")

# Character classes of the model.
_CONSONANTS = frozenset(map(chr, range(0x1780, 0x17B4)))
_VOWELS = frozenset(map(chr, range(0x17B4, 0x17C9)))
_DIACRITICS = frozenset(map(chr, range(0x17C9, 0x17D1)))
_SUBSCRIPT_SIGN = "\u17d2"
_SYMBOLS = frozenset("\u17d4\u17d5\u17d7\u17d8\u17d9\u17da\u17db,.? ")
_DIGITS = frozenset("\u17e0\u17e1\u17e2\u17e3\u17e4\u17e5\u17e6\u17e7\u17e8\u17e90123456789")
_LUNAR_DATES = frozenset(map(chr, range(0x19E0, 0x1A00)))
#: Characters that can follow a Khmer character as the first character of a new cluster.
_CLUSTER_STARTS = _CONSONANTS | _SYMBOLS | _DIGITS | _LUNAR_DATES
_CLUSTER_TYPES = {
	**dict.fromkeys(_CONSONANTS, "C"),
	**dict.fromkeys(_VOWELS, "W"),
	**dict.fromkeys(_DIACRITICS, "D"),
	_SUBSCRIPT_SIGN: "S",
}
_NO_SPACE = "NS"

# Features of the model, which are about the cluster to decide about (distance 0) and the clusters around it.
#: Distance, name of the feature for the cluster itself and name of the feature for its type.
_SINGLE_FEATURES = (
	(0, "kcc", "t"),
	*((distance, f"kcc[{distance:+}]", f"kcc[{distance:+}]t") for distance in (-3, -2, -1, 1, 2, 3)),
)
#: Distance and name of the feature for clusters that are not a Khmer letter.
_NO_SPACE_FEATURES = ((-1, "ns-1"), (0, "ns"), (1, "ns+1"), (2, "ns+2"))
#: Distance of the first and last cluster and name of the feature.
_SEQUENCE_FEATURES = (
	(-1, 0, "kcc[-1:0]"),
	(-2, -1, "kcc[-2:-1]"),
	(-2, 0, "kcc[-2:0]"),
	(-3, 0, "kcc[-3:0]"),
	(-3, -1, "kcc[-3:-1]"),
	(-3, -2, "kcc[-3:-2]"),
	(0, 1, "kcc[+1:0]"),
	(1, 2, "kcc[+1:+2]"),
	(0, 2, "kcc[0:+2]"),
	(2, 3, "kcc[+2:+3]"),
	(1, 3, "kcc[+1:+3]"),
	(0, 3, "kcc[0:+3]"),
)

#: Khmer punctuation, which is always separate from the words around it.
_KHMER_PUNCTUATION = frozenset("\u17d4\u17d5\u17d6\u17d8\u17d9\u17da")
#: The repetition sign belongs to the word it repeats.
_REPETITION_SIGN = "\u17d7"
#: Sequences that are one word, regardless of what the model thinks:
#: numbers with separators and the Khmer abbreviation for "et cetera".
_UNBREAKABLE = re.compile("[0-9\u17e0-\u17e9]+(?:[.,][0-9\u17e0-\u17e9]+)+|\u17d4\u179b\u17d4")


class _Cluster(NamedTuple):
	"""A unit of text for which the model decides whether it starts a word."""

	#: The text as presented to the model.
	text: str
	start: int
	end: int


def containsKhmer(text: str) -> bool:
	return _KHMER.search(text) is not None


def countClusters(text: str) -> int:
	"""Estimates how many times one has to press an arrow key to pass a piece of text."""
	return sum(
		len(cluster.text) if cluster.text == " " or not containsKhmer(cluster.text) else 1
		for cluster in _iterClusters(text)
	)


def getSyllableEnd(text: str, offset: int, stopsAfterSubscriptSign: bool = False) -> int:
	"""Finds where the caret ends up when pressing right arrow in Khmer text.
	Most applications skip a consonant along with its subscripts, vowel and other signs, which is often a whole word.
	:param stopsAfterSubscriptSign: Whether the application also stops before a subscript consonant.
	"""
	end = offset + 1
	while end < len(text):
		isSubscript = text[end - 1] == _SUBSCRIPT_SIGN and "\u1780" <= text[end] <= "\u17b3"
		if isSubscript and stopsAfterSubscriptSign:
			break
		if (
			not isSubscript
			and text[end] not in _IGNORABLE
			and not unicodedata.category(text[end]).startswith("M")
		):
			break
		end += 1
	return end


def _isKhmerForModel(char: str) -> bool:
	# The model treats some general punctuation as if it is Khmer.
	return "\u1780" <= char <= "\u17ff" or "\u19e0" <= char <= "\u19ff" or char in _SYMBOLS


def _endsCluster(char: str, nextChar: str) -> bool:
	"""Whether there is a cluster boundary between two consecutive characters."""
	if not _isKhmerForModel(char):
		return _isKhmerForModel(nextChar)
	if char in _DIGITS and nextChar in _DIGITS:
		return False
	if char == _SUBSCRIPT_SIGN:
		return False
	return nextChar in _CLUSTER_STARTS or not _isKhmerForModel(nextChar)


def _iterClusters(text: str) -> Iterator[_Cluster]:
	"""Divides text in clusters. Zero width spaces are the only characters that are not part of a cluster."""
	chars: list[str] = []
	start = 0
	for offset, char in enumerate(text):
		if char in _IGNORABLE and chars:
			continue
		isSpace = char.isspace()
		if chars and (
			char == _ZERO_WIDTH_SPACE
			or isSpace != (chars[0] == " ")
			or (not isSpace and _endsCluster(chars[-1], char))
		):
			yield _Cluster("".join(chars), start, offset)
			chars = []
		if char == _ZERO_WIDTH_SPACE:
			continue
		if not chars:
			start = offset
			chars.append(" " if isSpace else char)
		elif not isSpace:
			chars.append(char)
	if chars:
		yield _Cluster("".join(chars), start, len(text))


def _isNoSpace(cluster: str) -> bool:
	return cluster[0] not in _CLUSTER_TYPES


def _clusterType(cluster: str) -> str:
	if len(cluster) == 1:
		return _CLUSTER_TYPES.get(cluster, _NO_SPACE)
	return f"K{len(cluster)}"


class CrfModel:
	"""A linear chain conditional random field with two labels.
	See tools/convertModel.py for the format of the file.
	"""

	def __init__(self, path: str = MODEL_PATH):
		with open(path, "rb") as f:
			data = f.read()
		magic, count, *self._transitions = _MODEL_HEADER.unpack_from(data)
		hashesEnd = _MODEL_HEADER.size + count * 8
		if magic != _MODEL_MAGIC or len(data) != hashesEnd + count * 4:
			raise ValueError(f"Invalid Khmer word segmentation model: {path}")
		self._hashes = array("Q", data[_MODEL_HEADER.size : hashesEnd])
		self._weights = array("f", data[hashesEnd:])
		if sys.byteorder == "big":
			self._hashes.byteswap()
			self._weights.byteswap()

	def _getWeight(self, attribute: str) -> float:
		digest = blake2b(attribute.encode("utf-8", "surrogatepass"), digest_size=8).digest()
		key = int.from_bytes(digest, "little")
		index = bisect_left(self._hashes, key)
		if index < len(self._hashes) and self._hashes[index] == key:
			return self._weights[index]
		return 0.0

	def _getScores(self, clusters: list[str]) -> list[float]:
		"""For each cluster, calculates how much more likely it is that it starts a word than that it does not,
		without taking the decision for other clusters into account.
		"""
		getWeight = self._getWeight
		noSpaceWeights = {distance: getWeight(name) for distance, name in _NO_SPACE_FEATURES}
		# The weight of the features about a single cluster only depends on that cluster and its distance.
		singleWeights: dict[tuple[int, str], float] = {}
		count = len(clusters)
		scores = []
		for i in range(count):
			score = 0.0
			for distance, name, typeName in _SINGLE_FEATURES:
				if not 0 <= i + distance < count:
					continue
				cluster = clusters[i + distance]
				weight = singleWeights.get((distance, cluster))
				if weight is None:
					weight = getWeight(f"{name}:{cluster}") + getWeight(f"{typeName}:{_clusterType(cluster)}")
					if _isNoSpace(cluster):
						weight += noSpaceWeights.get(distance, 0.0)
					singleWeights[distance, cluster] = weight
				score += weight
			for first, last, name in _SEQUENCE_FEATURES:
				if i + first >= 0 and i + last < count:
					score += getWeight(f"{name}:{''.join(clusters[i + first : i + last + 1])}")
			scores.append(score)
		scores[0] += getWeight("BOS")
		scores[-1] += getWeight("EOS")
		return scores

	def predict(self, clusters: list[str]) -> list[bool]:
		"""Decides for each cluster whether it starts a word (Viterbi algorithm)."""
		if not clusters:
			return []
		stayOut, enter, leave, stayIn = self._transitions
		scores = self._getScores(clusters)
		out, start = 0.0, scores[0]
		# For each cluster except the first: whether the previous cluster starts a word,
		# given that this cluster does not and does start a word respectively.
		history: list[tuple[bool, bool]] = []
		label: bool
		for score in scores[1:]:
			history.append((start + leave > out + stayOut, start + stayIn > out + enter))
			out, start = max(out + stayOut, start + leave), max(out + enter, start + stayIn) + score
		label = start > out
		labels: list[bool] = [label]
		for previous in reversed(history):
			label = previous[label]
			labels.append(label)
		labels.reverse()
		return labels


@lru_cache(maxsize=1)
def getModel() -> CrfModel:
	"""Gets the model, which is loaded when it is needed for the first time."""
	return CrfModel()


def _isWordChar(char: str) -> bool:
	return char.isalnum() or char == "_" or char in _IGNORABLE or unicodedata.category(char)[0] == "M"


def _iterStartsInOtherText(text: str, start: int, end: int) -> Iterator[int]:
	"""Finds where words and sequences of punctuation start in text that is not Khmer."""
	previous = None
	for offset in range(start, end):
		isWordChar = _isWordChar(text[offset])
		if isWordChar != previous:
			yield offset
		previous = isWordChar


def _iterRawStarts(text: str) -> Iterator[int]:
	"""Generates the offsets in a piece of text at which a word starts, apart from exceptions."""
	clusters = list(_iterClusters(text))
	labels = getModel().predict([cluster.text for cluster in clusters])
	previous: _Cluster | None = None
	for cluster, startsWord in zip(clusters, labels, strict=True):
		if cluster.text == " ":
			# Whitespace belongs to the word before it.
			previous = cluster
			continue
		isForced = (
			previous is None
			or previous.text == " "
			# There is a zero width space between the clusters.
			or previous.end != cluster.start
			or previous.text[-1] in _KHMER_PUNCTUATION
			or containsKhmer(previous.text) != containsKhmer(cluster.text)
		)
		if not containsKhmer(cluster.text):
			starts = list(_iterStartsInOtherText(text, cluster.start, cluster.end))
			if not isForced and _isWordChar(text[cluster.start - 1]) == _isWordChar(text[cluster.start]):
				del starts[0]
			yield from starts
		elif isForced or cluster.text[0] in _KHMER_PUNCTUATION:
			yield cluster.start
		elif startsWord and cluster.text[0] != _REPETITION_SIGN:
			yield cluster.start
		if len(cluster.text) > 1 and cluster.text[-1] in _KHMER_PUNCTUATION:
			# The model does not separate this punctuation from the cluster before it.
			yield text.rindex(cluster.text[-1], cluster.start, cluster.end)
		previous = cluster


@lru_cache(maxsize=256)
def _getStartsInPiece(text: str) -> tuple[int, ...]:
	starts = {0, *_iterRawStarts(text)}
	for match in _UNBREAKABLE.finditer(text):
		starts.difference_update(range(match.start() + 1, match.end()))
	return tuple(sorted(starts))


def _getPiece(text: str, offset: int) -> tuple[int, int]:
	"""Finds the bounds of the piece of text to segment in order to know the word at an offset.
	This is a line break, a line or a part of a long line.
	"""
	if text[offset] in _LINE_BREAKS:
		if text[offset] == "\n" and text[offset - 1 : offset] == "\r":
			return (offset - 1, offset + 1)
		return (offset, offset + (2 if text.startswith("\r\n", offset) else 1))
	start = offset
	while start > 0 and text[start - 1] not in _LINE_BREAKS:
		start -= 1
	end = offset + 1
	while end < len(text) and text[end] not in _LINE_BREAKS:
		end += 1
	while end - start > _PIECE_LENGTH:
		match = _WHITESPACE.search(text, start + _PIECE_LENGTH, end)
		if not match:
			break
		if offset < match.end():
			return (start, match.end())
		start = match.end()
	return (start, end)


def getWordOffsets(text: str, offset: int) -> tuple[int, int]:
	"""Gets the start and end of the word at an offset.
	Whitespace belongs to the word before it. Line breaks are separate.
	"""
	if not 0 <= offset < len(text):
		raise IndexError(f"Offset {offset} is out of range for text with length {len(text)}")
	pieceStart, pieceEnd = _getPiece(text, offset)
	if text[pieceStart] in _LINE_BREAKS:
		return (pieceStart, pieceEnd)
	starts = _getStartsInPiece(text[pieceStart:pieceEnd])
	index = bisect_right(starts, offset - pieceStart)
	end = starts[index] + pieceStart if index < len(starts) else pieceEnd
	return (starts[index - 1] + pieceStart, end)


def getWordOffsetsWithFallback(text: str, offset: int, fallback: tuple[int, int] | None) -> tuple[int, int]:
	"""Gets the start and end of the word at an offset, for text that may contain other languages than Khmer.

	:param fallback: The offsets of the word according to something that is better at other languages,
		which are respected as long as they do not include any Khmer and do not split a line break.
	"""
	start, end = getWordOffsets(text, offset)
	if fallback is None or containsKhmer(text[start:end]) or text[start] in _LINE_BREAKS:
		return (start, end)
	fallbackStart, fallbackEnd = fallback
	if not fallbackStart <= offset < fallbackEnd:
		return (start, end)
	while start > fallbackStart:
		previousStart = getWordOffsets(text, start - 1)[0]
		if containsKhmer(text[previousStart:start]):
			break
		start = previousStart
	while end < min(fallbackEnd, len(text)):
		nextEnd = getWordOffsets(text, end)[1]
		if containsKhmer(text[end:nextEnd]):
			break
		end = nextEnd
	return (max(start, fallbackStart), min(end, fallbackEnd))


def segment(text: str) -> list[str]:
	"""Divides text in words. Joining the result gives the original text."""
	words = []
	offset = 0
	while offset < len(text):
		start, offset = getWordOffsets(text, offset)
		words.append(text[start:offset])
	return words
