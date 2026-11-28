---
id: tool.label.read
title: Label contents
kind: tool
tip: Reads a part label - its printed lines and its code - checks the fields that must match and cross-checks the label with the part and its paint.
keywords: label, ocr, text, print, part number, hand, rh, lh, colour name, serial, date, lot, data matrix, read, contents
---
Finds the paper label in its window, reads every printed line (OCR) and the code on it (Data Matrix, QR, Code 128), and splits what it reads into fields: **part_number**, **hand** (RH / LH), **colour_name**, **prod_date**, **serial**, **lot**, **tool**, **mfg** and, from the code, **code_part**, **code_paint**, **code_date**, **code_serial**. The fields in **expected** must match; date, lot and serial are read and recorded but never judged. The text read is shown on the result, in the report and in the CSV export.

Compare rule: capitals; spaces and - _ . / : are ignored; the look-alike characters O=0, Q=0, I=1, B=8, S=5 count as the same. Nothing else is forgiven - one wrong digit is a wrong part number. A field matches when any of the tool's reads of the label gives it.

## When to use it
- To check the right label is on the right part: part number, hand and colour name must match.
- To record what the label says (production date, serial) with every result.
- To catch a label that belongs to the other hand or another colour: the cross-checks compare the label with the part the locator found and the colour the paint tool measured.
- The one-click builder adds it to the label close-up and teaches the expected fields from the good rounds.

## Parameters
### expected
tip: The fields that must match, one 'field=value' per line, e.g. part_number=PT01216409-B-002, hand=RH, colour_name=MIDNIGHT.
- Taught by the one-click builder from the good rounds (a field read the same on every round); an engineer can change them here.
- Field names: part_number, hand, colour_name, tool, mfg, code_part, code_paint, code_plant (and prod_date, serial, lot, code_date, code_serial, which are never judged while they are in not_judged).

### not_judged
tip: Fields that are read and recorded but never judged, because they change from part to part.
- Default: prod_date, serial, lot, code_date, code_serial, code.
- Remove a field here only when it really is the same on every part.

### unreadable
tip: What happens when there is no label or nothing on it is legible: ng = NG 'Label not readable', not_evaluated = the part is NOT EVALUATED.
- ng is the safe default: a missing or unreadable label is a rejected part, with the picture shown.
- not_evaluated sends the part to manual check instead (the PLC sees NOT EVALUATED).

### read_code
tip: Also decode the code on the label and add its fields (code, code_part, code_paint ...).
- The code reads at much less zoom than the print; its date and serial are only recorded.

### formats
tip: The code types tried on the label (code-reader library names).
- Typical: DataMatrix, QRCode, Code128. Fewer types read faster.

### part_tool
tip: The earlier tool that found the part (the drawing locator); the label's hand must be the part's hand.
- Empty = no hand / part number cross-check.
- The label part number is checked against part_labels for the drawing the locator found.

### part_labels
tip: Which part number the label of each drawing carries, one 'drawing=label part number' per line.
- The label's part number is often not the drawing number (an assembly or customer number): the builder pairs them from the good part.
- A label whose part number belongs to another drawing is NG 'Label is for another part'.

### colour_tool
tip: The earlier colour tool (Paint colour) whose measured colour the label's colour name must match.
- Only the colour family is compared (black, grey, white, red, blue ...), so the station light does not matter.
- Empty = no colour cross-check.

### colour_families
tip: Colour name = colour family pairs (e.g. MIDNIGHT=black), taught on the good part.
- Common words (BLACK, WHITE, SILVER, GREY, RED ...) are known already; add a pair for a trade name the tool does not know.
- A colour name with no known family is not cross-checked (the values say so).

### char_height_px
tip: Letter height the print is enlarged to before it is read.
- 30 px is the reader's sweet spot; change only when reads are poor on sharp, large print.

### min_letter_px
tip: Smallest printed letter height (in the picture) that is read; smaller print is 'not readable: zoom in'.
- Measured on the station: 15 px letters read every judged field, 10-12 px misread the part number or colour, 8 px read only the hand, 6 px nothing. The builder plans 18 px and only judges fields that read the same on every good round.
- Lowering it does not make small print readable; zoom in instead.

### min_label_px
tip: Smallest label size (its short side, in px) searched for in the window.
- Lower it only for a very small label far from the camera.

### psm
tip: How the reader lays out the text of the main read (6 = one block of lines).
- Leave at 6 for labels with lines of text; the tool reads once more in sparse mode when a field is missing.

### timeout_s
tip: Longest time one read may take before the tool stops it.
- Normal reads take 0.1-0.3 s; the first read after a start can take about 1 s.

## Common problems
- **Label not readable (letters too small)**: zoom the label close-up in (the builder plans 18 px letters); check focus.
- **A field reads wrong on a good label**: look at the text read on the result; glare, a crease or a covered field are the usual causes. Change the expected value only when the label itself is right and different.
- **Colour cross-check NG on a good part**: the label's colour name has no family yet or a wrong one: set the pair in colour_families.
- **Slow**: a field that must match is missing and the tool tries extra reads; zoom in so the first read gets it.
