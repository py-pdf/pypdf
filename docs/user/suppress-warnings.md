# Exceptions, Warnings, and Log messages

pypdf makes use of three mechanisms to show if something went wrong:

* **Exceptions** are error cases that pypdf users should explicitly handle.
  In the `strict=True` mode, most log messages with the warning level will
  become exceptions. This can be useful in applications where you can require
  a user to fix the broken PDF.
* **Warnings** are avoidable issues, such as using deprecated classes /
  functions / parameters. Another example is missing capabilities of pypdf.
  In those cases, pypdf users should adjust their code. Warnings
  are issued by the `warnings` module - those are different from the log-level
  "warning."
* **Log messages** are informative messages that can be used for post-mortem
  analysis. Most of the time, users can ignore them. They come in different
  *levels*, such as info / warning / error indicating the severity.
  Examples are non-standard compliant PDF files which pypdf can deal with or
  a missing implementation that leads to a part of the text not being extracted.


## Exceptions

Exceptions need to be caught if you want to handle them. For example, you could
want to read the text from a PDF as a part of a search function.

Most PDF files do not follow the specification. In this case, pypdf needs to
guess which kinds of mistakes were potentially done when the PDF file was created.
See [the robustness page](robustness.md) for the related issues.

As a user, you likely do not care about it. If it is readable in any way, you
want the text. You might use pdfminer.six as a fallback and do this:

% We prefer not to execute doc examples for third-party package "pdfminer.six" used in one code snippet only
```{testcode}
:skipif: True

from pypdf import PdfReader
from pdfminer.high_level import extract_text as fallback_text_extraction

text = ""
try:
    reader = PdfReader("example.pdf")
    for page in reader.pages:
        text += page.extract_text()
except Exception as exc:
    text = fallback_text_extraction("example.pdf")
```

You could also capture [`pypdf.errors.PyPdfError`](https://github.com/py-pdf/pypdf/blob/main/pypdf/errors.py)
if you prefer something more specific.

## Warnings

The [`warnings` module](https://docs.python.org/3/library/warnings.html) allows
you to ignore warnings:

```{testcode}
import warnings

warnings.filterwarnings("ignore")
```

In many cases, you actually want to start Python with the `-W` flag so that you
see all warnings. This is especially true for Continuous Integration (CI).

## Log messages

Log messages can be noisy in some cases. pypdf hopefully has a reasonable
level of log messages, but you can reduce which types of messages you want to
see:

```{testcode}
import logging

logger = logging.getLogger("pypdf")
logger.setLevel(logging.ERROR)
```

The [`logging` module](https://docs.python.org/3/library/logging.html#logging-levels)
defines six log levels:

* CRITICAL
* ERROR
* WARNING
* INFO
* DEBUG
* NOTSET

### Changing the level of log messages temporarily

Setting a logger's level filters messages; it does not change a warning into
an informational message. The internal `logger_warning` helper is intended for
pypdf's own implementation and tests. Applications should configure Python's
logging system rather than patching that helper.

Starting with Python 3.12, a filter on a logging handler can return a replacement
[`LogRecord`](https://docs.python.org/3/library/logging.html#logrecord-objects).
For example, the following context manager lets a particular handler treat
pypdf's warning log records as informational messages, without changing the
record seen by other handlers. Exceptions and warnings from the `warnings`
module are unaffected.

```{testcode} log-level
:skipif: __import__("sys").version_info < (3, 12)

import logging
from contextlib import contextmanager
from copy import copy


@contextmanager
def pypdf_warnings_as_info(handler):
    def lower_level(record):
        if (
            (record.name == "pypdf" or record.name.startswith("pypdf."))
            and record.levelno == logging.WARNING
        ):
            record = copy(record)
            record.levelno = logging.INFO
            record.levelname = logging.getLevelName(logging.INFO)
        return record

    handler.addFilter(lower_level)
    try:
        yield
    finally:
        handler.removeFilter(lower_level)
```

Use the handler that already receives the application's pypdf log messages.
Make sure the logger and handler are configured to receive the relevant records.
Logging configuration is shared between threads, so the filter applies to all
matching records reaching that handler while the context manager is active.

Here is a self-contained example. We create a PDF in memory with a deliberately
invalid header to trigger a warning during reading. The same warning is logged
at its normal level once the context has ended.

```{testcode} log-level
:skipif: __import__("sys").version_info < (3, 12)

from io import BytesIO, StringIO
from pypdf import PdfReader, PdfWriter

pdf = BytesIO()
writer = PdfWriter()
writer.add_blank_page(width=100, height=100)
writer.write(pdf)
data = b"!" + pdf.getvalue()[1:]

output = StringIO()
handler = logging.StreamHandler(output)
handler.setFormatter(logging.Formatter("%(levelname)s: %(message)s"))
logger = logging.getLogger("pypdf")
old_level = logger.level
old_propagate = logger.propagate
logger.setLevel(logging.INFO)
logger.propagate = False
logger.addHandler(handler)
try:
    with pypdf_warnings_as_info(handler):
        PdfReader(BytesIO(data), strict=False)
    PdfReader(BytesIO(data), strict=False)
finally:
    logger.removeHandler(handler)
    logger.setLevel(old_level)
    logger.propagate = old_propagate

print(output.getvalue(), end="")
```

```{testoutput} log-level
:skipif: __import__("sys").version_info < (3, 12)

INFO: invalid pdf header: b'!PDF-'
WARNING: invalid pdf header: b'!PDF-'
```
