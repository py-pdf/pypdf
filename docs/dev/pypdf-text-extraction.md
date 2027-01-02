# How pypdf extracts text

A PDF page has no lines, words or paragraphs. Its content stream places strings
of character codes at positions. {py:meth}`extract_text() <pypdf._page.PageObject.extract_text>`
turns them into text in one of two modes, `plain` and `layout`. Both modes read the
content stream with the same code. They only differ in how they build the text.

```{figure} pypdf-text-extraction.*
:alt: extract_text() calls interpret_content(), which feeds one TextInterpreter. It measures strings with the Font and passes each one as a TextRun to the PlainTextAssembler or the LayoutTextAssembler.

One interpreter reads the content stream for both modes. An assembler per mode
builds the text.
```

## The steps

1. **Read**: `interpret_content()` reads the resources of the page, creates its
   fonts and loops over the operators of the content stream. For a `Do` operator
   that paints a form XObject, it does the same with the content stream of the form.
   A `FontCache` keeps the fonts, so that pages and forms that share a font do not
   parse it again.
2. **Interpret**: `TextInterpreter` has a handler for every operator that matters for
   text. The handler changes the `TextState`: the text matrix, the current
   transformation matrix, the font and the text state parameters such as the
   character spacing. `q` saves this state and `Q` restores it, except for the text
   matrix.
3. **Measure**: For each shown string, the `Font` gives the character codes and how
   far they move the text position. The result is a `TextRun`.
4. **Assemble**: The interpreter passes each `TextRun`, and every other event such as
   a move of the text position, to a `TextAssembler`. This is a protocol with one
   class per mode:
   * `PlainTextAssembler` adds the strings in the order of the content stream. It
     decides for each string if a line break or a space belongs before it. When a line
     with right-to-left text ends, `get_line_in_reading_order()` orders its characters.
   * `LayoutTextAssembler` collects the strings with their positions. When the page is
     read, `y_coordinate_groups()` sorts them into lines, and `fixed_width_page()`
     writes the lines with spaces in between, so that columns stay columns.

## Where to look

* **Wrong characters**: `Font` in `pypdf/generic/_font.py`
* **Wrong width of a string**: `Font.get_advance()` in `pypdf/generic/_font.py`
* **An operator is handled wrong, or the text of a form XObject is missing**:
  `pypdf/_text_extraction/_interpreter.py`
* **Missing or additional spaces and line breaks in plain mode**:
  `PlainTextAssembler` in `pypdf/_text_extraction/_text_extractor.py` and
  `crlf_space_check()` in `pypdf/_text_extraction/__init__.py`
* **Wrong order or spaces in a line with right-to-left text in plain mode**:
  `pypdf/_text_extraction/_reading_order.py`
* **Lines or columns in the wrong place in layout mode**:
  `pypdf/_text_extraction/_layout_mode/_fixed_width_page.py`

A fix for the first three changes both modes. If the characters or the widths are
wrong, fix them there instead of adjusting a threshold in one of the assemblers.

PDF files place text in many ways, so a change that helps one file can make others
worse. The [text extraction corpus benchmark](https://github.com/py-pdf/benchmarks/tree/main/text-extraction-corpus)
compares the text of a pull request with the one of `main` for several hundred files.

## References

ISO 32000-2:2020:
* 7.8 Content streams and resources
* 8.4.2 Graphics state stack
* 8.10 Form XObjects
* 9.3 Text state parameters and operators
* 9.4 Text objects
