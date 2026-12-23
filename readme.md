# Khmer Word Navigation

Khmer is written without spaces between words: a space usually marks the end of a phrase.
NVDA therefore does not know where words start and end, so navigating by word jumps over entire phrases or stops in the middle of words.
This add-on for [NVDA](https://www.nvaccess.org/) finds the words in Khmer text, so you can read it word by word.
See [NVDA issue 21286](https://github.com/nvaccess/nvda/issues/21286) for background.

NVDA 2026.3 or later is required.

## Installation

1. Go to the [latest release](https://github.com/zstanecic/khmerWordNavigation/releases/latest) and download the file whose name ends with `.nvda-addon`. It is in the Assets section.
1. Open the downloaded file while NVDA is running. Alternatively, open the NVDA menu, choose Tools, then Add-on Store, press the "Install from external source" button and select the file.
1. Confirm that you want to install the add-on.
1. Restart NVDA when it asks you to.

To install a newer version later, repeat these steps.

## Usage

There is nothing to configure. After installing the add-on, the usual commands work with Khmer words:

* In browse mode and in editable text, control+left arrow and control+right arrow move to the previous and next word.
* Control+shift+left arrow and control+shift+right arrow select by word.
* The review cursor commands for the previous, current and next word (numpad 4, 5 and 6 in the desktop layout) read Khmer words.
* In editable text, left arrow and right arrow spell the characters of a Khmer syllable. Most applications move the caret by syllable, which is often a whole word.
* In browse mode, left arrow and right arrow move by a single Khmer character. The review cursor commands for the previous, current and next character (numpad 1, 2 and 3 in the desktop layout) do so as well.

Text in other languages is handled as before, also when it is on the same line as Khmer text.
A zero width space, which some authors use to mark the end of a word, always ends a word.

## Known limitations

* Finding words is a matter of prediction, so mistakes are possible, especially in names. On the [khPOS corpus](https://github.com/ye-kyaw-thu/khPOS), which was segmented by hand, the F1 score for complete words is 94%, compared to 45% for the segmentation that is included in Windows (ICU).
* Control+backspace and control+delete still delete what the application considers to be a word. After control+backspace, NVDA reports the text that was really deleted.
* In LibreOffice, control+shift+left arrow and control+shift+right arrow select what LibreOffice considers to be a word, which can differ from the word that control+arrow moves to.
* In applications that use UI Automation, such as Notepad in Windows 11, NVDA cannot choose which end of a selection moves. When you select backwards by Khmer word and continue with shift+left arrow, the other end of the selection changes. Continuing with control+shift+left arrow works as expected.
* The caret cannot be moved by Khmer word in terminals, as they do not allow NVDA to move the caret.

## How it works

The add-on contains the word segmentation model of [khmer-nltk](https://github.com/VietHoang1512/khmer-nltk), a conditional random field.
Instead of the original dependencies, a small implementation in Python is used, which gives the same results.
Everything happens on your computer, no text is sent anywhere.

In browse mode and for the review cursor, the add-on extends the way NVDA finds words.
In editable text, applications normally move the caret themselves. If there is Khmer text near the caret, the add-on moves the caret instead.

## Development

This add-on is based on the [NVDA add-on template](https://github.com/nvaccess/addonTemplate).

* `scons` builds the add-on. This requires SCons, Markdown and the GNU Gettext tools.
* `python -m unittest discover -s tests` runs the tests, which do not require NVDA.
* `python tools/convertModel.py <sklearn_crf_ner_10000.sav> addon/globalPlugins/khmerWordNavigation/khmerWords.crf` converts the model of khmer-nltk to the format used by the add-on.

## Authors and contact

This add-on is made by Dorota Krać and Zvonimir Stanecic.
For questions, suggestions and problem reports, write to [zvonimirek222@yandex.com](mailto:zvonimirek222@yandex.com).

## License

This add-on is covered by the GNU General Public License, version 2 or later. See the file COPYING.txt.

The language model and the algorithm for finding words come from khmer-nltk by Phan Viet Hoang, which is licensed under the Apache License 2.0.
The model was converted to another format. See `LICENSE-khmer-nltk.txt` in the folder `addon/globalPlugins/khmerWordNavigation`.
