---
id: tool.text.read
title: Text reader (OCR)
kind: tool
tip: Reads printed text such as label dates and checks it against a pattern (date, time or your own pattern).
keywords: ocr, text, date, sticker, label, read, tesseract, print
---
Finds and reads printed text in its window (or on each paper label in it), and checks the form: a date, a time, both, or your own pattern. It can check that the date is not in the future and not too old, and can read twice at two print sizes to be sure.

## When to use it
- Date stickers, lot numbers, printed text on labels.
- Codes (Data Matrix, barcodes) are read better by the [Code reader](help:tool.code.read).

## Parameters
### search
tip: Read the window as one block of text, or find paper labels in it and read each.

### orientation
tip: auto: along the text line, both ways; upright: as seen; all: try 0, 90, 180 and 270 degrees.
- all is the slowest; use upright when the text is always straight.

### charset
tip: Which characters may come back (any, dates, digits, letters and digits, label characters).
- Narrower sets avoid misreads such as O for 0.

### allow
tip: Your own list of allowed characters; overrides charset.

### pattern
tip: The form the text must have: any, a date, a time, a date and time, or your own regular expression.

### expected_regex
tip: Regular expression searched in the text when pattern is regex.

### presence
tip: required: no text is NG; if_present: no text is OK.

### char_height_px
tip: The height capital letters are scaled to before reading (pixels).
- Typical: 32. Raise for thin print, lower for bold print.

### min_label_px
tip: Smallest label (short side, pixels) looked at in labels mode.

### max_labels
tip: The most labels read in one window.

### psm
tip: Page layout mode of the OCR engine: 6 = one block of text, 11 = scattered text.
- Typical: 6 for a sticker, 11 for scattered words.

### timeout_s
tip: Longest time (seconds) one reading may take before it fails.
- Typical: 3-5 s. A long read slows the line.

### paper_only
tip: Sticker mode: blanks out what lies outside the paper before reading, and checks the sticker's rounded corners show.
- For die-cut stickers on a dark part. NG 26 when print runs off the paper or a corner is hidden.

### all_labels_read
tip: Every label at least half the size of the largest must give a reading in the expected form.
- Stops an unreadable new sticker from hiding behind an old one (NG 21).

### date_max_future_days
tip: A date more than this many days after today is NG (a misread or a wrong sticker); empty = no check.
- Typical: 1 (allows tomorrow's date over midnight). Needs pattern date or date_time.

### date_max_age_days
tip: A date more than this many days before today is NG; empty = no check.
- Example: 30 for stickers that must be from this month.

### confirm
tip: How many readings must agree: 2 reads every region also at a second print size, and both must match.
- 2 is safer against misreads, about twice as slow.

## Common problems
- **Reads nothing**: the print is too small (letters under about 15 px high): zoom in or move closer; check focus and glare.
- **Wrong digits**: narrow the charset, use confirm = 2.
- **Timeout**: tighten the window around the text.
