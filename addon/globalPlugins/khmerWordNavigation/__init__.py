# Khmer Word Navigation: an add-on for NVDA
# Copyright (C) 2026 Dorota Krać, Zvonimir Stanecic
# This file is covered by the GNU General Public License, version 2 or later.
# See the file COPYING.txt for more details.

"""Makes it possible to navigate by word in Khmer text, which is written without spaces between words."""

import globalPluginHandler
from editableText import EditableText
from NVDAObjects import NVDAObject
from NVDAObjects.behaviors import Terminal

from . import wordUnit
from .caret import KhmerEditableText


class GlobalPlugin(globalPluginHandler.GlobalPlugin):
	def __init__(self) -> None:
		super().__init__()
		wordUnit.install()

	def terminate(self) -> None:
		wordUnit.uninstall()
		super().terminate()

	def chooseNVDAObjectOverlayClasses(self, obj: NVDAObject, clsList: list[type[NVDAObject]]) -> None:
		if any(issubclass(cls, EditableText) for cls in clsList) and not any(
			# The caret of a terminal can only be moved by the program that runs in it.
			issubclass(cls, Terminal)
			for cls in clsList
		):
			clsList.insert(0, KhmerEditableText)
