# encoding: utf-8

###########################################################################################################
#
#
# File Format Plugin
# Implementation for exporting fonts through the Export dialog
#
# Read the docs:
# https://github.com/schriftgestalt/GlyphsSDK/tree/master/Python%20Templates/File%20Format
#
# For help on the use of Xcode:
# https://github.com/schriftgestalt/GlyphsSDK/tree/master/Python%20Templates
#
#
###########################################################################################################

import objc
import os
import subprocess
from fontTools import ttLib
from fontTools.ttLib.tables import otTables
from fontTools.ttLib.tables._g_l_y_f import flagOverlapSimple
from GlyphsApp import Glyphs, INSTANCETYPEVARIABLE, VARIABLE, PLAIN, WOFF, WOFF2
from GlyphsApp.plugins import FileFormatPlugin

openInFinderPref = "com.mekkablue.BetterVFExport.openInFinder"
axisValuesParameterName = "Axis Values"


@objc.python_method
def currentOTVarExportPath():
	if Glyphs.versionNumber >= 4:
		return Glyphs.defaults["GSVariableExportPath"]
	exportPath = Glyphs.defaults["GXExportPathManual"]
	if Glyphs.defaults["GXExportUseExportPath"]:
		exportPath = Glyphs.defaults["GXExportPath"]
	return exportPath


@objc.python_method
def exportsContainer(suffix):
	"""Returns True if the WOFF or WOFF2 checkbox of the Variable Font export is on."""
	prefix = "GSVariableExport" if Glyphs.versionNumber >= 4 else "GXExport"
	return bool(Glyphs.defaults[prefix + suffix])


@objc.python_method
def designAxisRecordDict(statTable):
	axes = []
	if statTable.DesignAxisRecord:
		for axis in statTable.DesignAxisRecord.Axis:
			axes.append({
				"nameID": axis.AxisNameID,
				"tag": axis.AxisTag,
				"ordering": axis.AxisOrdering,
			})
	return axes


@objc.python_method
def nameDictAndHighestNameID(nameTable):
	nameDict = {}
	highestID = 255
	for nameTableEntry in nameTable.names:
		nameID = nameTableEntry.nameID
		if nameID > highestID:
			highestID = nameID
		nameValue = nameTableEntry.toStr()
		if nameValue not in nameDict.keys():
			nameDict[nameValue] = nameID
	return nameDict, highestID


@objc.python_method
def reportProblems(problems, instanceName=None, fontPath=None):
	"""
	Lists the problems in the Macro Window and brings it to the front.
	"""
	print("⚠️ Better VF Export: %i problem%s in the ‘%s’ parameter%s%s:" % (
		len(problems),
		"" if len(problems) == 1 else "s",
		axisValuesParameterName,
		"" if len(problems) == 1 else "s",
		" of ‘%s’" % instanceName if instanceName else "",
	))
	for problem in problems:
		print("   • %s" % problem)
	if fontPath:
		print("   Left the STAT table of %s untouched. Fix the parameter in Font Info → Exports and export again." % os.path.basename(fontPath))
	Glyphs.showMacroWindow()


@objc.python_method
def floatsFromCode(code, separator=None, count=None):
	"""
	Turns code into a list of count numbers, split at separator,
	or a single number if no separator is given.
	Returns None if the code does not hold exactly count numbers.
	"""
	if count is None:
		return None
	particles = code.split(separator) if separator else [code]
	if len(particles) != count:
		return None
	numbers = []
	for particle in particles:
		try:
			numbers.append(float(particle.strip()))
		except ValueError:
			return None
	return numbers


@objc.python_method
def formatAndNumbersFromCode(valueCode):
	"""
	Interprets the value part of an axis value entry:
		700>400 → (3, [700.0, 400.0]), style linking
		100:400:900 → (2, [100.0, 400.0, 900.0]), range
		400 → (1, [400.0]), discrete spot
	Returns the numbers as None if the code does not hold the expected amount of numbers.
	"""
	if ">" in valueCode:
		return 3, floatsFromCode(valueCode, separator=">", count=2)
	elif ":" in valueCode:
		return 2, floatsFromCode(valueCode, separator=":", count=3)
	else:
		return 1, floatsFromCode(valueCode, count=1)


@objc.python_method
def newAxisValue(valueFormat=None, numbers=None, axisIndex=None, valueNameID=None, flags=0):
	"""
	Builds a fontTools AxisValue out of the pieces parsed from an axis value entry.
	Returns None if anything is missing or does not add up.
	"""
	numberCounts = {1: 1, 2: 3, 3: 2}
	if valueFormat not in numberCounts.keys() or axisIndex is None or valueNameID is None:
		return None
	if not numbers or len(numbers) != numberCounts[valueFormat]:
		return None

	axisValue = otTables.AxisValue()
	axisValue.Format = valueFormat
	axisValue.AxisIndex = axisIndex
	axisValue.ValueNameID = valueNameID
	axisValue.Flags = flags

	if valueFormat == 3:  # STYLE LINKING
		axisValue.Value, axisValue.LinkedValue = numbers
	elif valueFormat == 2:  # RANGE
		axisValue.RangeMinValue, axisValue.NominalValue, axisValue.RangeMaxValue = numbers
	else:  # DISCRETE SPOT
		axisValue.Value = numbers[0]

	return axisValue


@objc.python_method
def parseAxisValuesParameter(parameterValue, axisTags=None):
	"""
	Parses the value of an Axis Values parameter, e.g. `wght; 400=Regular, 700>400=Bold*`.
	Returns a list of entries and a list of problem descriptions.
	The entries only carry parsed numbers and names, so the caller can bail out
	before anything in the font is touched.
	"""
	entries = []
	problems = []

	code = str(parameterValue).strip() if parameterValue else ""
	if not code:
		return entries, ["The parameter is empty, expected something like ‘wght; 400=Regular’."]
	if not axisTags:
		return entries, ["‘%s’: the font has no STAT axes to attach the values to." % code]

	codeParticles = code.split(";")
	if len(codeParticles) != 2:
		return entries, ["‘%s’: expected exactly one semicolon, as in ‘wght; 400=Regular’." % code]

	axisTag = codeParticles[0].strip()[:4]
	if axisTag not in axisTags:
		return entries, ["‘%s’: the font has no ‘%s’ axis, only %s." % (code, axisTag, ", ".join(axisTags))]
	axisIndex = axisTags.index(axisTag)

	for entryCode in codeParticles[1].split(","):
		entryCode = entryCode.strip()
		if not entryCode:
			problems.append("‘%s’: empty entry, perhaps a stray comma." % code)
			continue

		entryParticles = entryCode.split("=")
		if len(entryParticles) != 2:
			problems.append("‘%s’: expected exactly one equals sign in ‘%s’, as in ‘400=Regular’." % (code, entryCode))
			continue

		entryValues, entryName = [particle.strip() for particle in entryParticles]
		entryFlags = 0
		if entryName.endswith("*"):
			entryFlags = 2
			entryName = entryName[:-1].strip()
		if not entryName:
			problems.append("‘%s’: missing name in ‘%s’." % (code, entryCode))
			continue

		valueFormat, numbers = formatAndNumbersFromCode(entryValues)
		if numbers is None:
			problems.append("‘%s’: cannot read the numbers in ‘%s’." % (code, entryCode))
			continue

		entries.append({
			"axisIndex": axisIndex,
			"format": valueFormat,
			"numbers": numbers,
			"name": entryName,
			"flags": entryFlags,
		})

	return entries, problems


@objc.python_method
def parameterToSTAT(variableFontExport, font, fontPath):
	if "STAT" not in font:
		return

	statTable = font["STAT"].table
	axisTags = [axisInfo["tag"] for axisInfo in designAxisRecordDict(statTable)]

	# parse everything first, so a typo cannot cripple the STAT table:
	entries = []
	problems = []
	for parameter in variableFontExport.customParameters:
		if parameter.name == axisValuesParameterName and parameter.active:
			parameterEntries, parameterProblems = parseAxisValuesParameter(parameter.value, axisTags=axisTags)
			entries.extend(parameterEntries)
			problems.extend(parameterProblems)

	if problems:
		reportProblems(problems, instanceName=variableFontExport.name, fontPath=fontPath)
		return

	if not entries:
		# no active parameter, so keep the STAT table Glyphs built:
		return

	nameTable = font["name"]
	nameDict, highestID = nameDictAndHighestNameID(nameTable)

	# collect the names and build the axis values before we change anything:
	namesToAdd = []
	newAxisValues = []
	for entry in entries:
		entryName = entry["name"]
		if entryName not in nameDict.keys():
			highestID += 1
			nameDict[entryName] = highestID
			namesToAdd.append((highestID, entryName))

		axisValue = newAxisValue(
			valueFormat=entry["format"],
			numbers=entry["numbers"],
			axisIndex=entry["axisIndex"],
			valueNameID=nameDict[entryName],
			flags=entry["flags"],
		)
		if axisValue is None:
			reportProblems(
				["Cannot build an axis value for ‘%s’." % entryName],
				instanceName=variableFontExport.name,
				fontPath=fontPath,
			)
			return
		newAxisValues.append(axisValue)

	# now change the font:
	for nameID, entryName in namesToAdd:
		nameTable.addName(entryName, platforms=((3, 1, 1033), ), minNameID=nameID - 1)

	if statTable.AxisValueArray is None:
		statTable.AxisValueArray = otTables.AxisValueArray()
	statTable.AxisValueArray.AxisValue = newAxisValues
	font.save(fontPath, reorderTables=False)


@objc.python_method
def statAxisValueNameIDs(statTable, coordinates, axisTags):
	"""
	Finds the STAT axis values that describe a position in the design space, e.g. {"wght": 700.0, "ital": 1.0}.
	Returns a list of (ordering, nameID, elidable) tuples, or None if any axis of the position has no matching axis value.
	Format 4 (multi-axis) values are used first, if all of their records match. Format 1 and 3 match their Value
	exactly, Format 2 matches if the position is in the range (the nominal value wins).
	"""
	axisValues = statTable.AxisValueArray.AxisValue if statTable.AxisValueArray else []
	orderings = {index: record.AxisOrdering for index, record in enumerate(statTable.DesignAxisRecord.Axis)}
	remainingIndexes = {index for index, tag in enumerate(axisTags) if tag in coordinates}
	found = []

	for axisValue in axisValues:
		if axisValue.Format != 4:
			continue
		records = axisValue.AxisValueRecord
		recordIndexes = {record.AxisIndex for record in records}
		if not recordIndexes <= remainingIndexes or len(recordIndexes) < 2:
			continue
		if all(coordinates.get(axisTags[record.AxisIndex]) == record.Value for record in records):
			found.append((min(orderings[index] for index in recordIndexes), axisValue.ValueNameID, bool(axisValue.Flags & 2)))
			remainingIndexes -= recordIndexes

	for axisIndex in sorted(remainingIndexes):
		coordinate = coordinates[axisTags[axisIndex]]
		exactMatch = None
		rangeMatch = None
		for axisValue in axisValues:
			if axisValue.Format == 4 or axisValue.AxisIndex != axisIndex:
				continue
			if axisValue.Format == 2:
				if axisValue.NominalValue == coordinate:
					exactMatch = exactMatch or axisValue
				elif axisValue.RangeMinValue <= coordinate <= axisValue.RangeMaxValue:
					rangeMatch = rangeMatch or axisValue
			elif axisValue.Value == coordinate:
				exactMatch = exactMatch or axisValue
		axisValue = exactMatch or rangeMatch
		if axisValue is None:
			return None
		found.append((orderings[axisIndex], axisValue.ValueNameID, bool(axisValue.Flags & 2)))

	return found


@objc.python_method
def rebuildFvarInstances(font, fontPath):
	"""
	Renames the named instances of the fvar table after the STAT table (which should already be fixed):
	for every instance, the names of the STAT axis values at its design space coordinates are joined in the order
	of the STAT axes, without the elidable ones (e.g. no ‘Roman’ for ital=0). If all of them are elidable,
	the elided fallback name is used (‘Regular’). PostScript names are rebuilt from the same particles.
	Instances for which the STAT table has no axis value on one of the axes stay untouched.
	Nothing is changed if the new names would not be unique.
	"""
	if "STAT" not in font or "fvar" not in font or "name" not in font:
		return
	fvarTable = font["fvar"]
	statTable = font["STAT"].table
	if not fvarTable.instances or not statTable.DesignAxisRecord:
		return

	nameTable = font["name"]
	axisTags = [axisInfo["tag"] for axisInfo in designAxisRecordDict(statTable)]

	# collect all new names before anything is changed:
	newNames = []
	for instance in fvarTable.instances:
		foundValues = statAxisValueNameIDs(statTable, instance.coordinates, axisTags)
		if foundValues is None:
			newNames.append(None)
			continue
		particles = []
		for ordering, nameID, elidable in sorted(foundValues, key=lambda found: found[0]):
			particle = nameTable.getDebugName(nameID)
			if particle is None:
				particles = None
				break
			if not elidable:
				particles.append(particle)
		if particles is not None and not particles:
			fallbackName = nameTable.getDebugName(statTable.ElidedFallbackNameID)
			particles = [fallbackName] if fallbackName else None
		newNames.append(" ".join(particles) if particles else None)

	finalNames = [newName or nameTable.getDebugName(instance.subfamilyNameID) for newName, instance in zip(newNames, fvarTable.instances)]
	if len(set(finalNames)) != len(finalNames):
		print("⚠️ Better VF Export: the STAT table would give duplicate fvar instance names, left fvar untouched.")
		return

	# PostScript name prefix: name ID 25, or the part before the hyphen of an existing PostScript name
	postScriptPrefix = nameTable.getDebugName(25)
	if not postScriptPrefix:
		for instance in fvarTable.instances:
			existingName = nameTable.getDebugName(instance.postscriptNameID) if instance.postscriptNameID != 0xFFFF else None
			if existingName and "-" in existingName:
				postScriptPrefix = existingName.split("-")[0]
				break

	def nameIDFor(string):
		# reuse a name that is there already, otherwise add one
		for nameRecord in nameTable.names:
			if nameRecord.nameID in (2, 17) or nameRecord.nameID > 255:
				if nameRecord.toUnicode() == string:
					return nameRecord.nameID
		return nameTable.addName(string, platforms=((3, 1, 1033), ), minNameID=255)

	oldNameIDs = set()
	anythingChanged = False
	for newName, instance in zip(newNames, fvarTable.instances):
		if newName is None:
			continue
		oldNameIDs.add(instance.subfamilyNameID)
		newNameID = nameIDFor(newName)
		if newNameID != instance.subfamilyNameID:
			instance.subfamilyNameID = newNameID
			anythingChanged = True
		if instance.postscriptNameID != 0xFFFF and postScriptPrefix:
			oldNameIDs.add(instance.postscriptNameID)
			postScriptName = postScriptPrefix + "-" + "".join(character for character in newName if character.isalnum())
			newNameID = nameIDFor(postScriptName)
			if newNameID != instance.postscriptNameID:
				instance.postscriptNameID = newNameID
				anythingChanged = True

	if not anythingChanged:
		return

	# remove the old instance names that nothing refers to any more:
	usedNameIDs = {25, statTable.ElidedFallbackNameID}
	usedNameIDs.update(axis.axisNameID for axis in fvarTable.axes)
	usedNameIDs.update(record.AxisNameID for record in statTable.DesignAxisRecord.Axis)
	if statTable.AxisValueArray:
		usedNameIDs.update(axisValue.ValueNameID for axisValue in statTable.AxisValueArray.AxisValue)
	for instance in fvarTable.instances:
		usedNameIDs.add(instance.subfamilyNameID)
		usedNameIDs.add(instance.postscriptNameID)
	for oldNameID in oldNameIDs - usedNameIDs:
		if oldNameID > 255:
			nameTable.removeNames(nameID=oldNameID)

	font.save(fontPath, reorderTables=False)


@objc.python_method
def fixItalicFvar(font, fontPath):
	anythingChanged = False

	nameTable = font["name"]
	for nameTableEntry in nameTable.names:
		nameID = nameTableEntry.nameID
		nameValue = nameTableEntry.toStr()
		oldName = nameValue
		if nameID in (4, 6, 17):
			for oldParticle in ("Regular Italic", "RegularItalic"):
				if oldParticle in nameValue:
					nameValue = nameValue.replace(oldParticle, "Italic")
		if nameID in (3, 6) or nameID > 255:
			oldName = nameValue
			if "Italic-" in nameValue and nameValue.count("Italic") > 1:
				particles = nameValue.split("-")
				for i in range(1, len(particles)):
					particles[i] = particles[i].replace("Italic", "").strip()
					if len(particles[i]) == 0:
						particles[i] = "Regular"
				nameValue = "-".join(particles)
		if nameValue != oldName:
			nameTableEntry.string = nameValue
			anythingChanged = True

	if anythingChanged:
		font.save(fontPath, reorderTables=False)


@objc.python_method
def fixVersionString(font, fontPath):
	"""
	Reduces the version string (name ID 5) to ‘Version X.XXX’, with the three decimals of head.fontRevision,
	e.g. ‘Version 1.000;Glyphs 4.2 (4208)’ becomes ‘Version 1.000’.
	"""
	if "head" not in font or "name" not in font:
		return

	versionString = "Version %.3f" % font["head"].fontRevision
	anythingChanged = False
	for nameRecord in font["name"].names:
		if nameRecord.nameID == 5 and nameRecord.toUnicode() != versionString:
			nameRecord.string = versionString
			anythingChanged = True

	if anythingChanged:
		font.save(fontPath, reorderTables=False)


@objc.python_method
def setOverlapSimpleFlag(font, fontPath):
	"""
	Sets the OVERLAP_SIMPLE bit (0x40) on the first point of every simple glyph in TrueType-flavored
	fonts (.ttf, .woff, .woff2 with a glyf table), so that rasterizers that honor it, like Apple's, render
	the overlaps of variable fonts correctly. Does not apply to CFF2 (no glyf table).
	See https://github.com/google/fonts/issues/11120
	"""
	if not fontPath.lower().endswith((".ttf", ".woff", ".woff2")) or "glyf" not in font:
		return

	anythingChanged = False
	glyfTable = font["glyf"]
	for glyphName in font.getGlyphOrder():
		glyph = glyfTable[glyphName]
		if glyph.numberOfContours > 0 and not glyph.flags[0] & flagOverlapSimple:
			glyph.flags[0] |= flagOverlapSimple
			anythingChanged = True

	if anythingChanged:
		font.save(fontPath, reorderTables=False)


@objc.python_method
def nameIDOf(nameTable, string):
	"""Returns the ID of the first name table entry with that string (Windows entries first), or None."""
	candidates = [nameRecord for nameRecord in nameTable.names if nameRecord.toUnicode() == string]
	candidates.sort(key=lambda nameRecord: nameRecord.platformID != 3)
	return candidates[0].nameID if candidates else None


@objc.python_method
def fixStyleLinking(font, fontPath):
	"""
	Adds an elidable ital=0 → 1 entry if STAT has an ital axis but no axis value for it.
	Makes the STAT axis value of wdth=100 elidable. Turns the axis value of wght=400 and ital=0 (or, if there is no ital axis, slnt=0)
	into a Format 3 (style linking) entry that is elidable (Flags=2), linked to wght=700,
	ital=1 or the most negative value of the slnt axis. Keeps AxisIndex, ValueNameID and Value.
	"""
	if "STAT" not in font:
		return

	statTable = font["STAT"].table
	axisTags = [axisInfo["tag"] for axisInfo in designAxisRecordDict(statTable)]
	axisValueArray = getattr(statTable, "AxisValueArray", None)
	if axisValueArray is None:
		axisValueArray = statTable.AxisValueArray = otTables.AxisValueArray()
		axisValueArray.AxisValue = []
	if not axisValueArray.AxisValue and "ital" not in axisTags:
		return
	fvarAxes = {axis.axisTag: axis for axis in font["fvar"].axes} if "fvar" in font else {}

	regularValues = {"wght": 400, "ital": 0, "slnt": 0}
	targetTags = [tag for tag in ("wght",) if tag in axisTags]
	if "ital" in axisTags:
		targetTags.append("ital")
	elif "slnt" in axisTags:
		targetTags.append("slnt")

	anythingChanged = False

	# ital axis without any axis value: add a single elidable style linking entry ital=0 → 1
	if "ital" in axisTags:
		italIndex = axisTags.index("ital")
		hasItalValue = False
		for axisValue in axisValueArray.AxisValue:
			if axisValue.Format == 4:
				hasItalValue = hasItalValue or any(record.AxisIndex == italIndex for record in axisValue.AxisValueRecord)
			elif axisValue.AxisIndex == italIndex:
				hasItalValue = True
		if not hasItalValue:
			nameTable = font["name"]
			nameID = nameIDOf(nameTable, "Roman")
			if nameID is None:
				nameID = nameIDOf(nameTable, "Regular")
			if nameID is None:
				nameID = statTable.ElidedFallbackNameID
			romanValue = otTables.AxisValue()
			romanValue.Format = 3
			romanValue.AxisIndex = italIndex
			romanValue.Flags = 2
			romanValue.ValueNameID = nameID
			romanValue.Value = 0.0
			romanValue.LinkedValue = 1.0
			axisValueArray.AxisValue.append(romanValue)
			anythingChanged = True

	# wdth=100 is made elidable, whatever its format (other flag bits are kept):
	for axisValue in axisValueArray.AxisValue:
		if axisValue.AxisIndex >= len(axisTags) or axisTags[axisValue.AxisIndex] != "wdth" or axisValue.Format == 4:
			continue
		value = axisValue.NominalValue if axisValue.Format == 2 else axisValue.Value
		if value == 100 and not axisValue.Flags & 2:
			axisValue.Flags |= 2
			anythingChanged = True

	def linkedValueFor(axisTag):
		if axisTag == "wght":
			return 700
		if axisTag == "ital":
			return 1
		fvarAxis = fvarAxes.get(axisTag)
		if fvarAxis is not None and fvarAxis.minValue < 0:
			return fvarAxis.minValue
		return None

	handledTags = set()
	newAxisValues = []
	for axisValue in axisValueArray.AxisValue:
		axisTag = axisTags[axisValue.AxisIndex] if axisValue.AxisIndex < len(axisTags) else None
		isTarget = axisTag in targetTags and axisValue.Format in (1, 3) and axisValue.Value == regularValues[axisTag]
		if not isTarget:
			newAxisValues.append(axisValue)
			continue

		if axisTag in handledTags:
			# duplicate of the style linking entry
			anythingChanged = True
			continue

		linkedValue = linkedValueFor(axisTag)
		if linkedValue is None:
			print("⚠️ Better VF Export: no negative value on the ‘%s’ axis, cannot style-link %s=%s." % (axisTag, axisTag, axisValue.Value))
			newAxisValues.append(axisValue)
			continue

		handledTags.add(axisTag)
		if axisValue.Format != 3 or axisValue.Flags != 2 or getattr(axisValue, "LinkedValue", None) != linkedValue:
			axisValue.Format = 3
			axisValue.Flags = 2
			axisValue.LinkedValue = linkedValue
			anythingChanged = True
		newAxisValues.append(axisValue)

	if anythingChanged:
		axisValueArray.AxisValue = newAxisValues
		statTable.AxisValueCount = len(newAxisValues)
		if statTable.Version < 0x00010001:  # Format 3 needs STAT 1.1
			statTable.Version = 0x00010001
		font.save(fontPath, reorderTables=False)


class BetterVFExport(FileFormatPlugin):
	# Definitions of IBOutlets
	dialog = objc.IBOutlet()
	openInFinderCheckBox = objc.IBOutlet()

	@objc.python_method
	def settings(self):
		self.name = Glyphs.localize({
			'en': 'Better VF Export',
		})
		self.icon = 'IconTemplate'
		self.toolbarPosition = 100

		# Load .nib dialog (with .extension)
		self.loadNib('IBdialog', __file__)


	@objc.python_method
	def start(self):
		Glyphs.registerDefault(openInFinderPref, True)
		self.openInFinderCheckBox.setState_(Glyphs.defaults[openInFinderPref])


	@objc.IBAction
	def setOpenInFinder_(self, sender):
		Glyphs.defaults[openInFinderPref] = bool(sender.intValue())


	@objc.python_method
	def export(self, glyphsFont):
		currentExportPath = currentOTVarExportPath()
		variableFontSettings = []
		for instance in glyphsFont.instances:
			if instance.type == INSTANCETYPEVARIABLE and instance.active:
				variableFontSettings.append(instance)
		if not variableFontSettings:
			return False, "No VF Setting found in Font Info → Exports."

		for i in variableFontSettings:
			filePath = currentExportPath
			subFolder = i.customParameters["Export Folder"]
			if subFolder:
				filePath = os.path.join(filePath, subFolder)
			filePath = os.path.join(filePath, i.fileName())
			filePath, _ = os.path.splitext(filePath)

			containers = [PLAIN]
			checkPaths = [filePath + ".ttf"]
			if exportsContainer("WOFF"):
				containers.append(WOFF)
				checkPaths.append(filePath + ".woff")
			if exportsContainer("WOFF2"):
				containers.append(WOFF2)
				checkPaths.append(filePath + ".woff2")

			# GENERATE VF
			i.generate(
				format=VARIABLE,
				fontPath=currentExportPath,
				autoHint=False,
				removeOverlap=False,
				useSubroutines=False,
				useProductionNames=True,
				containers=containers,
				decomposeSmartStuff=True,
			)

			for fontPath in checkPaths:
				font = ttLib.TTFont(fontPath)

				# FIX STAT
				parameterToSTAT(i, font, fontPath)

				# FIX STYLE LINKING
				fixStyleLinking(font, fontPath)

				# REBUILD FVAR INSTANCES FROM STAT
				rebuildFvarInstances(font, fontPath)

				# FIX FVAR
				fixItalicFvar(font, fontPath)

				# FIX VERSION STRING (NAME ID 5)
				fixVersionString(font, fontPath)

				# SET OVERLAP_SIMPLE FLAG
				setOverlapSimpleFlag(font, fontPath)


		if Glyphs.defaults[openInFinderPref] and os.path.exists(currentExportPath):
			subprocess.call(["open", currentExportPath])

		return True, "VF exported successfully."

	@objc.python_method
	def __file__(self):
		"""Please leave this method unchanged"""
		return __file__
