# Khmer Word Navigation: an add-on for NVDA
# Copyright (C) 2026 Dorota Krać, Zvonimir Stanecic
# This file is covered by the GNU General Public License, version 2 or later.
# See the file COPYING.txt for more details.

"""Makes the word and character units of NVDA's text implementations aware of Khmer.

There are three groups of implementations, each of which needs its own approach:

* Browse mode documents on the web leave finding words to NVDA's word segmenter.
* Other implementations based on offsets usually ask the application for the word at an offset.
* The remaining implementations let the application expand and move ranges by word.

Some implementations consider an entire Khmer syllable, which can be a whole word, to be a character.
In that case, the character unit is limited to a single character, so that syllables can be explored.
"""

from collections.abc import Callable
from functools import wraps
from typing import Any, cast

import textInfos
import textUtils
from comtypes import COMError  # ty: ignore[import-not-found]
from logHandler import log
from NVDAObjects.UIA import UIATextInfo
from NVDAObjects.window.edit import ITextDocumentTextInfo
from NVDAObjects.window.winword import WordDocumentTextInfo
from textInfos.offsets import OffsetsTextInfo
from textUtils._wordSeg.wordSegmenter import WordSegmenter
from textUtils._wordSeg.wordSegStrategy import WordSegmentationStrategy
from virtualBuffers import VirtualBufferTextInfo

from .segmenter import containsKhmer, countClusters, getWordOffsets, getWordOffsetsWithFallback

#: Errors that text implementations raise when something is not supported or when the application misbehaves.
TEXT_INFO_ERRORS = (COMError, LookupError, NotImplementedError, OSError, RuntimeError, ValueError)

_isEnabled = False


class KhmerWordSegmentationStrategy(WordSegmentationStrategy):
	"""Finds Khmer words, while leaving text in other languages to another strategy."""

	def __init__(self, text: str, encoding: str | None, fallback: WordSegmentationStrategy):
		super().__init__(text, encoding)
		self._fallback = fallback
		self.wordEnds = fallback.wordEnds

	def getSegmentForOffset(self, offset: int) -> tuple[int, int] | None:
		fallback = self._fallback.getSegmentForOffset(offset)
		return _getEncodedWordOffsets(self.text, self.encoding, offset, fallback) or fallback

	def segmentedText(self, sep: str = " ", newSepIndex: list[int] | None = None) -> str:
		return self._fallback.segmentedText(sep, newSepIndex)


def _getStrOffset(converter: textUtils.OffsetConverter, offset: int) -> int:
	"""Converts an offset in encoded text to an offset in a string.
	When moving back, NVDA subtracts one from an offset, which can result in an offset within a UTF-8 character.
	In that case, this uses the start of the character.
	"""
	while True:
		try:
			return cast(tuple[int, int], converter.encodedToStrOffsets(offset, offset))[0]
		except UnicodeDecodeError:
			offset -= 1


def _getEncodedWordOffsets(
	text: str,
	encoding: str | None,
	offset: int,
	fallback: tuple[int, int] | None,
) -> tuple[int, int] | None:
	"""Like getWordOffsetsWithFallback, but for offsets in encoded text.
	:return: The offsets of the word, or C{None} if the offset is not within the text.
	"""
	converter = textUtils.getOffsetConverter(cast(str, encoding))(text)
	length = converter.encodedStringLength
	if not 0 <= offset < length:
		return None
	strOffset = _getStrOffset(converter, offset)
	if fallback is not None:
		start, end = (_getStrOffset(converter, min(max(offset, 0), length)) for offset in fallback)
		fallback = (start, end)
	start, end = getWordOffsetsWithFallback(text, strOffset, fallback)
	return cast(tuple[int, int], converter.strToEncodedOffsets(start, end))


def _getOffsetsInContext(info: OffsetsTextInfo, offset: int, original: tuple[int, int]) -> tuple[int, int]:
	"""Finds the word at an offset in a text implementation based on offsets."""
	length = info._getStoryLength()
	if offset >= length:
		return original
	start, end = info._getLineOffsets(offset)
	# What an application considers to be a word can span several lines, for example if the next line is blank.
	start = min(start, original[0])
	end = max(end, min(original[1], length))
	if not containsKhmer(info._getTextRange(start, end)):
		return original
	# If a line is wrapped, a word can start on the previous line or end on the next one.
	if start > 0:
		start = min(start, info._getLineOffsets(start - 1)[0])
	if end < length:
		end = max(end, info._getLineOffsets(end)[1])
	text = info._getTextRange(start, end)
	relativeOriginal = (original[0] - start, original[1] - start)
	relativeOffsets = _getEncodedWordOffsets(text, info.encoding, offset - start, relativeOriginal)
	if relativeOffsets is None:
		return original
	return (int(relativeOffsets[0] + start), int(relativeOffsets[1] + start))


def _getCharacterOffsets(info: OffsetsTextInfo, offset: int, original: tuple[int, int]) -> tuple[int, int]:
	"""Finds the character at an offset if the text implementation considers a Khmer syllable to be a character."""
	start, end = original
	if end - start < 2 or not start <= offset < end:
		return original
	text = info._getTextRange(start, end)
	# If the lengths differ, offsets are not about characters, for example because the text is encoded as UTF-8.
	if len(text) != end - start or not containsKhmer(text):
		return original
	return (offset, offset + 1)


class Position:
	"""The start of a range, relative to the paragraph it is in."""

	def __init__(self, info: textInfos.TextInfo):
		self._info: textInfos.TextInfo = info.copy()
		self._info.collapse()
		for unit in (textInfos.UNIT_PARAGRAPH, textInfos.UNIT_LINE):
			self._paragraph: textInfos.TextInfo = self._info.copy()
			try:
				self._paragraph.expand(unit)
			except TEXT_INFO_ERRORS:
				continue
			if not self._paragraph.isCollapsed:  # ty: ignore[missing-attribute]
				break
		else:
			raise LookupError("No paragraph")
		self.text: str = self._paragraph._getTextForCodepointMovement()
		before = self._paragraph.copy()
		before.setEndPoint(self._info, "endToStart")
		self.offset: int = 0 if before.isCollapsed else len(before._getTextForCodepointMovement())

	def moveTo(self, offset: int) -> textInfos.TextInfo:
		"""Gets a collapsed range at another offset in the text of the paragraph."""
		if offset == self.offset:
			return self._info
		# Applications have different ideas about what a character is. The generic way to deal with this is slow,
		# as it involves many calls to the application. As words are short, an educated guess is likely to be right.
		isForward = offset > self.offset
		start, end = sorted((offset, self.offset))
		passed = self.text[start:end]
		for count in dict.fromkeys((len(passed), countClusters(passed))):
			info: textInfos.TextInfo = self._info.copy()
			info.move(
				textInfos.UNIT_CHARACTER,
				count if isForward else -count,
				endPoint="end" if isForward else "start",
			)
			if info._getTextForCodepointMovement() == passed:
				info.collapse(end=isForward)
				return info
		return self._paragraph.moveToCodepointOffset(offset)


def getTextBefore(info: textInfos.TextInfo) -> str:
	"""Gets the text between the start of the paragraph and the start of a range."""
	try:
		position = Position(info)
	except LookupError:
		# There might not be a paragraph at the very end of the text, so use the one before that.
		previous = info.copy()
		previous.collapse()
		if previous.move(textInfos.UNIT_CHARACTER, -1) == 0:
			return ""
		text = Position(previous).text
		return "" if text.endswith(("\r", "\n")) else text
	return position.text[: position.offset]


def _getWordAt(info: textInfos.TextInfo) -> textInfos.TextInfo | None:
	"""Gets the word at the start of a range, if any."""
	position = Position(info)
	if not position.text:
		return None
	# At the end of the text, applications provide the last word.
	start, end = getWordOffsets(position.text, min(position.offset, len(position.text) - 1))
	word = position.moveTo(start)
	word.setEndPoint(position.moveTo(end), "endToEnd")
	return word


def _getAdjacentWordStart(info: textInfos.TextInfo, direction: int) -> textInfos.TextInfo | None:
	"""Finds where the next or previous word starts, or where the text ends if there is no next word.
	:return: A collapsed range, or C{None} if there is no Khmer between here and there.
	"""
	position = Position(info)
	if direction > 0:
		if position.offset >= len(position.text):
			return None
		_start, end = getWordOffsets(position.text, position.offset)
		if not containsKhmer(position.text[position.offset : end + 1]):
			return None
		return position.moveTo(end)
	following = position.text[position.offset : position.offset + 1]
	end = position.offset
	if end == 0:
		previous = info.copy()
		previous.collapse()
		if previous.move(textInfos.UNIT_CHARACTER, -1) == 0:
			return None
		position = Position(previous)
		if position.offset >= len(position.text):
			return None
		end = position.offset + 1
	start, _end = getWordOffsets(position.text, end - 1)
	if not containsKhmer(position.text[start:end] + following):
		return None
	return position.moveTo(start)


def _isAtEnd(info: textInfos.TextInfo) -> bool:
	"""Whether there is no text after a collapsed range."""
	character = info.copy()
	character.expand(textInfos.UNIT_CHARACTER)
	return bool(character.compareEndPoints(info, "endToEnd") <= 0)


def _wrapChooseStrategy(original: Callable[..., WordSegmentationStrategy]):
	@wraps(original)
	def _chooseStrategy(self: WordSegmenter) -> WordSegmentationStrategy:
		strategy = original(self)
		if _isEnabled and containsKhmer(self.text):
			return KhmerWordSegmentationStrategy(self.text, self.encoding, strategy)
		return strategy

	return _chooseStrategy


def _wrapGetUnitOffsets(original: Callable[..., tuple[int, int]]):
	@wraps(original)
	def _getUnitOffsets(self: OffsetsTextInfo, unit: str, offset: int) -> tuple[int, int]:
		offsets = original(self, unit, offset)
		if not _isEnabled:
			return offsets
		try:
			if unit == textInfos.UNIT_CHARACTER:
				return _getCharacterOffsets(self, offset, offsets)
			# Browse mode uses the segmentation strategy and limits words to a single field.
			if unit == textInfos.UNIT_WORD and not isinstance(self, VirtualBufferTextInfo):
				return _getOffsetsInContext(self, offset, offsets)
		except TEXT_INFO_ERRORS:
			log.debugWarning(f"Could not find Khmer {unit}", exc_info=True)
		return offsets

	return _getUnitOffsets


def _wrapExpand(original: Callable[..., None]):
	@wraps(original)
	def expand(self: textInfos.TextInfo, unit: str) -> None:
		if not _isEnabled or unit != textInfos.UNIT_WORD:
			return original(self, unit)
		position = self.copy()
		position.collapse()
		original(self, unit)
		try:
			word = _getWordAt(position) if containsKhmer(self.text) else None
			if word:
				self.setEndPoint(word, "startToStart")
				self.setEndPoint(word, "endToEnd")
		except TEXT_INFO_ERRORS:
			log.debugWarning("Could not find Khmer word", exc_info=True)

	return expand


def _wrapMove(original: Callable[..., int]):
	def moveOnce(info: textInfos.TextInfo, direction: int, endPoint: str | None) -> int:
		position = info.copy()
		position.collapse(end=endPoint == "end")
		try:
			target = _getAdjacentWordStart(position, direction)
			if target and direction > 0 and endPoint != "end" and _isAtEnd(target):
				return 0
		except TEXT_INFO_ERRORS:
			log.debugWarning("Could not find adjacent Khmer word", exc_info=True)
			target = None
		if not target:
			return original(info, textInfos.UNIT_WORD, direction, endPoint)
		if endPoint != "end":
			info.setEndPoint(target, "startToStart")
		if endPoint != "start":
			info.setEndPoint(target, "endToEnd")
		return direction

	@wraps(original)
	def move(self: textInfos.TextInfo, unit: str, direction: int, endPoint: str | None = None) -> int:
		if not _isEnabled or unit != textInfos.UNIT_WORD or direction == 0:
			return original(self, unit, direction, endPoint)
		step = 1 if direction > 0 else -1
		moved = 0
		while moved != direction and moveOnce(self, step, endPoint) != 0:
			moved += step
		return moved

	return move


_WRAPPERS: tuple[tuple[type, str, Callable[..., Callable[..., Any]]], ...] = (
	(WordSegmenter, "_chooseStrategy", _wrapChooseStrategy),
	(OffsetsTextInfo, "_getUnitOffsets", _wrapGetUnitOffsets),
	*(
		(cls, name, wrapper)
		for cls in (UIATextInfo, ITextDocumentTextInfo, WordDocumentTextInfo)
		for name, wrapper in (("expand", _wrapExpand), ("move", _wrapMove))
	),
)


def install() -> None:
	"""Starts taking Khmer words into account."""
	global _isEnabled
	for cls, name, wrapper in _WRAPPERS:
		setattr(cls, name, wrapper(cls.__dict__[name]))
	_isEnabled = True


def uninstall() -> None:
	"""Restores the original behavior."""
	global _isEnabled
	# If something else replaced a method in the meantime, it still calls ours, which does nothing from now on.
	_isEnabled = False
	for cls, name, _wrapper in _WRAPPERS:
		method = cls.__dict__[name]
		if getattr(method, "__globals__", None) is globals():
			setattr(cls, name, method.__wrapped__)
