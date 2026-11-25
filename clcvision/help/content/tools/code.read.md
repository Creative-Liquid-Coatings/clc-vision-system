---
id: tool.code.read
title: Code reader
kind: tool
tip: Reads 1-D and 2-D codes (Data Matrix, QR, Code 128 ...) and checks the text against a pattern.
keywords: data matrix, qr, barcode, code 128, decode, read, label, part number, traceability
---
Decodes the codes inside its window and reports the text, the code format, how many codes it read and the module size (how many pixels one black or white square of the code is). With **expected_regex** it also checks that the text is right, for example the right part number.

## When to use it
- Traceability labels, part-number labels, date codes printed as a code.
- To check the right label is on the right part: put the part number pattern in expected_regex.
- To find several codes on one part and judge them together, add one reader per label and a [Codes on the part](help:tool.code.summary) tool.

## Parameters
### formats
tip: The code types to try; fewer types read faster and avoid false reads.
- Typical: DataMatrix, QRCode, Code128. Add Code39, EAN13, PDF417 ... only when the part carries them.
- Names are the code-reader library's names (DataMatrix, QRCode, Code128, Code39, EAN13, ITF, PDF417, Aztec ...).

### expected_regex
tip: A pattern the whole text must match; empty means any readable code is OK.
- Example: `PT0\d{7}-[A-Z]` for a part number, `^RH` for a right-hand label.
- Too strict: good labels are NG (check the text the tool reads on the Judgement tab first).

### upscale_3x
tip: With search = anywhere, also try reading small code candidates enlarged three times.
- Only slower when a first read fails. Turn on when the code is small in the picture (module under about 3 px).
- Better fix: zoom in or move the camera closer.

### search
tip: Read the whole window as one image ("roi"), or first find labels and code-like patches anywhere in it.
- **roi**: fastest; the code must fill a good part of the window.
- **anywhere**: for a big window where the label can be anywhere.

### presence
tip: required: no code is NG. if_present: no code is OK (count 0), for one close-up of a label tour.
- Use if_present only together with [Codes on the part](help:tool.code.summary), which then judges the count.

## Common problems
- **No read on a good label**: module size under 3 px (move closer or zoom), glare on the label (move the light), blur (focus).
- **Wrong text**: check that only one code is inside the window, or narrow formats.
- **Slow**: narrow formats and use search = roi with a tight window.
