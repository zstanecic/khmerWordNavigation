# Khmer Word Navigation: an add-on for NVDA
# Copyright (C) 2026 Dorota Krać, Zvonimir Stanecic
# This file is covered by the GNU General Public License, version 2 or later.
# See the file COPYING.txt for more details.

"""Converts the khmer-nltk word segmentation model to the compact format used by the add-on.

Usage: python tools/convertModel.py path/to/sklearn_crf_ner_10000.sav path/to/khmerWords.crf

The khmer-nltk model is a pickled sklearn-crfsuite estimator which wraps a CRFsuite model.
The pickle is only scanned for the embedded CRFsuite data, it is never loaded,
so no code from the file is executed and neither khmer-nltk nor CRFsuite has to be installed.

As the model only has two labels ("1": a word starts at this cluster, "0": it does not),
only the difference between the weights of both labels matters when looking for the best labelling.
The output therefore stores one weight for each attribute:

* 8 bytes: magic, b"KHMCRF01"
* 4 bytes: number of attributes (unsigned, little endian, as is everything below)
* 4 * 8 bytes: transition weights 0->0, 0->1, 1->0 and 1->1 (double)
* 8 bytes for each attribute: BLAKE2b hash (8 byte digest) of the UTF-8 attribute name, sorted
* 4 bytes for each attribute: weight for label "1" minus weight for label "0" (float)
"""

import hashlib
import pickletools
import struct
import sys
from array import array

MAGIC = b"KHMCRF01"
_STATE_FEATURE = 0
_TRANSITION_FEATURE = 1


def extractCrfSuiteModel(pickled: bytes) -> bytes:
	"""Finds the CRFsuite model in a pickled sklearn-crfsuite estimator, without unpickling it."""
	for _opcode, arg, _pos in pickletools.genops(pickled):
		if isinstance(arg, bytes) and arg.startswith(b"lCRF"):
			return arg
	raise ValueError("No CRFsuite model found")


def readStringTable(model: bytes, start: int, count: int) -> list[str]:
	"""Reads the strings of a constant quark database (CQDB), ordered by identifier."""
	magic, _size, _flag, _byteOrder, bwdSize, bwdOffset = struct.unpack_from("<4s5I", model, start)
	if magic != b"CQDB" or bwdSize != count:
		raise ValueError("Unexpected string table")
	strings = []
	for identifier, offset in enumerate(struct.unpack_from(f"<{count}I", model, start + bwdOffset)):
		recordId, keySize = struct.unpack_from("<2I", model, start + offset)
		if recordId != identifier:
			raise ValueError("Corrupt string table")
		key = model[start + offset + 8 : start + offset + 8 + keySize]
		strings.append(key.rstrip(b"\0").decode("utf-8"))
	return strings


def convert(model: bytes) -> bytes:
	(
		magic,
		_size,
		_type,
		_version,
		_numFeatures,
		numLabels,
		numAttributes,
		featuresOffset,
		labelsOffset,
		attributesOffset,
		_labelRefsOffset,
		_attributeRefsOffset,
	) = struct.unpack_from("<4sI4s9I", model, 0)
	if magic != b"lCRF" or numLabels != 2:
		raise ValueError("Unexpected CRFsuite model")
	labels = readStringTable(model, labelsOffset, numLabels)
	attributes = readStringTable(model, attributesOffset, numAttributes)
	chunk, _chunkSize, featureCount = struct.unpack_from("<4s2I", model, featuresOffset)
	if chunk != b"FEAT":
		raise ValueError("Unexpected features chunk")
	weights = [0.0] * numAttributes
	transitions = {}
	features = struct.iter_unpack(
		"<3Id",
		model[featuresOffset + 12 : featuresOffset + 12 + featureCount * 20],
	)
	for featureType, source, target, weight in features:
		if featureType == _STATE_FEATURE:
			weights[source] += weight if labels[target] == "1" else -weight
		elif featureType == _TRANSITION_FEATURE:
			transitions[labels[source] + labels[target]] = weight
	entries = sorted(
		(int.from_bytes(hashlib.blake2b(name.encode("utf-8"), digest_size=8).digest(), "little"), weight)
		for name, weight in zip(attributes, weights, strict=True)
	)
	hashes = array("Q", (entry[0] for entry in entries))
	if len(set(hashes)) != len(hashes):
		raise ValueError("Hash collision")
	values = array("f", (entry[1] for entry in entries))
	if sys.byteorder == "big":
		hashes.byteswap()
		values.byteswap()
	return b"".join(
		(
			MAGIC,
			struct.pack(
				"<I4d",
				len(entries),
				*(transitions.get(key, 0.0) for key in ("00", "01", "10", "11")),
			),
			hashes.tobytes(),
			values.tobytes(),
		),
	)


def main() -> None:
	source, target = sys.argv[1:3]
	with open(source, "rb") as f:
		model = extractCrfSuiteModel(f.read())
	data = convert(model)
	with open(target, "wb") as f:
		f.write(data)
	print(f"{target}: {len(data)} bytes")


if __name__ == "__main__":
	main()
