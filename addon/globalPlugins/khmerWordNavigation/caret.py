# Khmer Word Navigation: an add-on for NVDA
# Copyright (C) 2026 Dorota Krać, Zvonimir Stanecic
# This file is covered by the GNU General Public License, version 2 or later.
# See the file COPYING.txt for more details.

"""Moving the caret by Khmer words and reporting Khmer characters in editable text.

Usually, the application moves the caret, after which NVDA reports where it is.
As applications do not know about Khmer words, NVDA has to move the caret instead.
When moving by character, applications skip a syllable at a time. NVDA spells what the caret is about to skip.
"""

import re
from ctypes import byref
from typing import TYPE_CHECKING, Any, cast

import speech
import textInfos
from appModules.soffice import SymphonyText
from comInterfaces.IAccessible2Lib import (  # ty: ignore[import-not-found]
	IA2TextSelection,
	IAccessibleText,
	IAccessibleTextSelectionContainer,
)
from comtypes import COMError  # ty: ignore[import-not-found]
from controlTypes import OutputReason
from IAccessibleHandler import RelationType
from inputCore import InputGesture
from logHandler import log
from NVDAObjects import NVDAObject
from NVDAObjects.IAccessible.chromium import EditorTextInfo as ChromiumEditorTextInfo
from NVDAObjects.IAccessible.ia2TextMozilla import MozillaCompoundTextInfo
from NVDAObjects.window.edit import EditTextInfo, ITextDocumentTextInfo
from NVDAObjects.window.scintilla import ScintillaTextInfo
from scriptHandler import isScriptWaiting, willSayAllResume

from .segmenter import containsKhmer, getSyllableEnd
from .wordUnit import TEXT_INFO_ERRORS, Position, getTextBefore

if TYPE_CHECKING:
	from NVDAObjects.behaviors import EditableTextWithoutAutoSelectDetection as _EditableText
else:
	# The other classes of the object provide editable text support.
	_EditableText = NVDAObject

_DIRECTIONS = {"leftArrow": -1, "rightArrow": 1}
#: Flag of ITextSelection: the start of the selection is the end that moves.
_TOM_SEL_START_ACTIVE = 1
#: How many characters of white space to skip when looking for Khmer text before a position.
_MAX_WHITE_SPACE = 10
#: The text before the caret that an application could consider to be a word.
_LAST_WORD_REGEX = re.compile(r"\S+\s*\Z")


def _getEnd(info: textInfos.TextInfo) -> textInfos.TextInfo:
	"""Gets a collapsed range at the end of a range."""
	end: textInfos.TextInfo = info.copy()
	if info.isCollapsed:  # ty: ignore[missing-attribute]
		return end
	end.collapse(end=True)
	if end.compareEndPoints(info, "startToEnd") < 0:
		# At the end of a rich text editor in Firefox, this tries to go to the next paragraph,
		# but ends up at the start of the current one.
		textEnd: textInfos.TextInfo = info.copy()
		textEnd.setEndPoint(info, "startToEnd")
		return textEnd
	return end


def _isAfterKhmer(position: textInfos.TextInfo) -> bool:
	"""Whether there is nothing but white space between Khmer text and a collapsed range.
	When moving back, applications could skip white space and blank lines and end up within a Khmer word.
	Chromium does not move at all in some of these cases.
	"""
	character: textInfos.TextInfo = position.copy()
	for _count in range(_MAX_WHITE_SPACE):
		character.collapse()
		if character.move(textInfos.UNIT_CHARACTER, -1) == 0:
			return False
		character.expand(textInfos.UNIT_CHARACTER)
		text = character.text or ""
		if text.strip():
			return containsKhmer(text)
	return False


def _getTarget(position: textInfos.TextInfo, direction: int) -> textInfos.TextInfo | None:
	"""Finds where the caret should move to from a collapsed range.
	:return: A collapsed range, or C{None} if the application should move the caret as there is no Khmer involved.
	"""
	target: textInfos.TextInfo = position.copy()
	moved = target.move(textInfos.UNIT_WORD, direction)
	# At the end of a rich text editor in Firefox, moving claims to succeed but goes back to the start of the paragraph.
	if moved == 0 or target.compareEndPoints(position, "startToStart") * direction <= 0:
		if direction < 0:
			return None
		# There is no next word. Move to the end of this one.
		# Do not reuse the range, as failing to move can still change it.
		textEnd: textInfos.TextInfo = position.copy()
		if textEnd.move(textInfos.UNIT_WORD, 1, endPoint="end") == 0:
			return None
		target = _getEnd(textEnd)
	passed = position.copy()
	passed.setEndPoint(target, "endToEnd" if direction > 0 else "startToStart")
	# Applications could skip the boundary between Khmer and other text, so look beyond that as well.
	following = (target if direction > 0 else position).copy()
	following.expand(textInfos.UNIT_CHARACTER)
	if containsKhmer(passed.text or "") or containsKhmer(following.text or ""):
		return target
	if direction < 0 and _isAfterKhmer(target):
		return target
	return None


def _getSyllable(caret: textInfos.TextInfo) -> textInfos.TextInfo | None:
	"""Gets the Khmer text that the caret skips when pressing right arrow.
	:return: C{None} if this is a single character or if it is not Khmer, as NVDA reports that correctly by itself.
	"""
	if isinstance(caret, ScintillaTextInfo):
		# The caret really moves by character.
		return None
	character = caret.copy()
	character.expand(textInfos.UNIT_CHARACTER)
	if not containsKhmer(character.text or ""):
		return None
	position = Position(caret)
	end = getSyllableEnd(
		position.text,
		position.offset,
		# Chromium tells accessibility clients that this is a single character, but its caret does stop there.
		stopsAfterSubscriptSign=isinstance(caret, ChromiumEditorTextInfo),
	)
	if end - position.offset < 2:
		return None
	syllable: textInfos.TextInfo = position.moveTo(position.offset).copy()
	syllable.setEndPoint(position.moveTo(end), "endToEnd")
	return syllable


def _isSameRange(first: textInfos.TextInfo, second: textInfos.TextInfo) -> bool:
	return all(first.compareEndPoints(second, which) == 0 for which in ("startToStart", "endToEnd"))


def _selectInBrowser(selection: MozillaCompoundTextInfo, isForward: bool) -> None:
	"""Selects text in a web browser in one go, even if it spans several paragraphs."""
	root = cast(Any, selection.obj)
	try:
		container = root.IAccessibleObject.QueryInterface(IAccessibleTextSelectionContainer)
	except COMError:
		document = root._getIA2RelationFirstTarget(RelationType.CONTAINING_DOCUMENT)
		if not document:
			raise
		container = document.IAccessibleObject.QueryInterface(IAccessibleTextSelectionContainer)
	ends = [
		(cast(Any, obj).IAccessibleTextObject.QueryInterface(IAccessibleText), offset)
		for obj, offset in (
			(selection._startObj, selection._start._startOffset),
			(selection._endObj, selection._end._endOffset),
		)
	]
	# Firefox ignores which end is active, but like Chromium, it accepts the anchor and the caret in this order.
	anchor, caret = ends if isForward else reversed(ends)
	container.SetSelections(1, byref(IA2TextSelection(*anchor, *caret, False)))


def _select(selection: textInfos.TextInfo, isForward: bool) -> None:
	"""Selects text with the caret at the given side, so that shift+arrows continue from there.
	NVDA itself always puts the caret at the end. This does so as well if there is no known alternative.
	"""
	if isinstance(selection, MozillaCompoundTextInfo):
		try:
			_selectInBrowser(selection, isForward)
			return
		except (AttributeError, COMError):
			log.debugWarning("Could not select text in one go", exc_info=True)
	elif not isForward and isinstance(selection, (EditTextInfo, ScintillaTextInfo)):
		# These accept the anchor and the caret, rather than just the start and the end.
		selection._setSelectionOffsets(selection._endOffset, selection._startOffset)
		return
	selection.updateSelection()
	if not isForward and isinstance(selection, ITextDocumentTextInfo):
		selection.obj.ITextSelectionObject.flags |= _TOM_SEL_START_ACTIVE  # ty: ignore[missing-attribute]


class KhmerEditableText(_EditableText):
	"""Overlay class for editable text, which moves the caret by Khmer words."""

	#: The last selection made by this class, and whether its start is the end that does not move.
	_lastKhmerSelection: tuple[textInfos.TextInfo, bool] | None = None

	def initOverlayClass(self) -> None:
		if isinstance(self, SymphonyText):
			# LibreOffice does not report selections made by means of its accessibility API, and extending those with
			# shift+arrows starts a new selection. It can select Khmer words by itself, so leave this to LibreOffice.
			return
		for key in _DIRECTIONS:
			self.bindGesture(f"kb:control+shift+{key}", "khmerSelectByWord")

	def _caretScriptPostMovedHelper(
		self,
		speakUnit: str | None,
		gesture: InputGesture,
		info: textInfos.TextInfo | None = None,
	) -> None:
		syllable = None
		if speakUnit == textInfos.UNIT_CHARACTER and info and not isScriptWaiting():
			try:
				syllable = _getSyllable(info)
			except TEXT_INFO_ERRORS:
				log.debugWarning("Could not get Khmer syllable", exc_info=True)
		if not syllable:
			super()._caretScriptPostMovedHelper(speakUnit, gesture, info)
			return
		super()._caretScriptPostMovedHelper(None, gesture, info)
		if willSayAllResume(gesture):
			return
		speech.speakTextInfo(
			syllable,
			unit=textInfos.UNIT_CHARACTER,
			reason=OutputReason.CARET,
			onlyInitialFields=True,
		)
		speech.spellTextInfo(syllable)

	def script_caret_moveByWord(self, gesture: InputGesture) -> None:
		if not self._moveCaretByKhmerWord(gesture):
			super().script_caret_moveByWord(gesture)

	def _moveCaretByKhmerWord(self, gesture: InputGesture) -> bool:
		"""Moves the caret and reports the new word.
		:return: Whether this succeeded. If not, the application should handle the gesture.
		"""
		direction = _DIRECTIONS.get(getattr(gesture, "mainKeyName", None))
		if not direction:
			return False
		try:
			selection = self.makeTextInfo(textInfos.POSITION_SELECTION)
			caret = self.makeTextInfo(textInfos.POSITION_CARET)
			bookmark = caret.bookmark  # ty: ignore[missing-attribute]
			hasSelection = not selection.isCollapsed  # ty: ignore[missing-attribute]
			target = _getTarget(self._getActiveEnd(selection) if hasSelection else caret, direction)
			if not target:
				return False
			target.updateCaret()
		except TEXT_INFO_ERRORS:
			log.debugWarning("Could not move by Khmer word", exc_info=True)
			return False
		caretMoved, newInfo = self._hasCaretMoved(bookmark)
		if not caretMoved and newInfo and not hasSelection:
			log.debugWarning("Moving the caret by Khmer word had no effect")
			return False
		self._caretScriptPostMovedHelper(textInfos.UNIT_WORD, gesture, newInfo)
		return True

	def _isAnchoredAtStart(self, selection: textInfos.TextInfo) -> bool:
		"""Whether the end of the selection moves when changing the selection, rather than the start."""
		if self._lastKhmerSelection and _isSameRange(selection, self._lastKhmerSelection[0]):
			return self._lastKhmerSelection[1]
		return bool(getattr(self, "isTextSelectionAnchoredAtStart", True))

	def _getActiveEnd(self, selection: textInfos.TextInfo) -> textInfos.TextInfo:
		"""Gets the end of the selection that moves when changing the selection."""
		if self._isAnchoredAtStart(selection):
			return _getEnd(selection)
		activeEnd: textInfos.TextInfo = selection.copy()
		activeEnd.collapse()
		return activeEnd

	def script_khmerSelectByWord(self, gesture: InputGesture) -> None:
		if self._selectByKhmerWord(gesture):
			return
		try:
			script = super().script_caret_changeSelection
		except AttributeError:
			# This object reports selection changes by means of events.
			gesture.send()
		else:
			script(gesture)

	def _selectByKhmerWord(self, gesture: InputGesture) -> bool:
		"""Extends or reduces the selection by a word.
		:return: Whether this succeeded. If not, the application should handle the gesture.
		"""
		direction = _DIRECTIONS.get(getattr(gesture, "mainKeyName", None))
		if not direction:
			return False
		try:
			oldSelection = self.makeTextInfo(textInfos.POSITION_SELECTION)
			target = _getTarget(self._getActiveEnd(oldSelection), direction)
			if not target:
				return False
			if self._isAnchoredAtStart(oldSelection):
				anchor = oldSelection.copy()
				anchor.collapse()
			else:
				anchor = _getEnd(oldSelection)
			isForward = target.compareEndPoints(anchor, "startToStart") >= 0
			if isForward:
				newSelection = anchor
				newSelection.setEndPoint(target, "endToEnd")
			else:
				newSelection = target
				newSelection.setEndPoint(anchor, "endToEnd")
			_select(newSelection, isForward)
			self._lastKhmerSelection = (newSelection.copy(), isForward)
		except TEXT_INFO_ERRORS:
			log.debugWarning("Could not select by Khmer word", exc_info=True)
			return False
		if hasattr(self, "reportSelectionChange"):
			try:
				self.reportSelectionChange(oldSelection)
			except TEXT_INFO_ERRORS:
				log.debugWarning("Could not report selection change", exc_info=True)
		return True

	def script_caret_backspaceWord(self, gesture: InputGesture) -> None:
		if not self._backspaceKhmerWord(gesture):
			super().script_caret_backspaceWord(gesture)

	def _backspaceKhmerWord(self, gesture: InputGesture) -> bool:
		"""Lets the application delete a word and reports what it deleted.
		As the idea of a Khmer word differs per application, compare the text instead of predicting what gets deleted.
		:return: Whether this handled the gesture.
		"""
		try:
			if not self.makeTextInfo(textInfos.POSITION_SELECTION).isCollapsed:  # ty: ignore[missing-attribute]
				return False
			caret = self.makeTextInfo(textInfos.POSITION_CARET)
			bookmark = caret.bookmark  # ty: ignore[missing-attribute]
			oldText = getTextBefore(caret)
		except TEXT_INFO_ERRORS:
			log.debugWarning("Could not get text before the caret", exc_info=True)
			return False
		lastWord = _LAST_WORD_REGEX.search(oldText)
		if not lastWord or not containsKhmer(lastWord.group()):
			return False
		gesture.send()
		caretMoved, newInfo = self._hasCaretMoved(bookmark)
		if not caretMoved or not newInfo:
			return True
		try:
			newText = getTextBefore(newInfo)
		except TEXT_INFO_ERRORS:
			log.debugWarning("Could not get text before the caret", exc_info=True)
			newText = None
		if newText is not None and oldText.startswith(newText):
			deleted = oldText[len(newText) :]
			if len(deleted) > 1:
				speech.speakMessage(deleted)
			else:
				speech.speakSpelling(deleted)
		self._caretScriptPostMovedHelper(None, gesture, newInfo)
		return True
