# Tagged PDF and Accessibility

A tagged PDF file has a *logical structure tree*, which describes the document as
headings, paragraphs, lists, tables, figures and so on. Screen readers and other
assistive technology rely on it.

With pypdf, you can read this tree, for example to check whether all figures have an
alternate description (alt text). The `structure_tree` property of {class}`~pypdf.PdfReader` and
{class}`~pypdf.PdfWriter` is `None` if the document has no structure tree.

```{testsetup}
pypdf_test_setup("user/accessibility", {
    "example.pdf": "../resources/git.pdf",
})
```

```{testcode}
from pypdf import PdfReader

reader = PdfReader("example.pdf")
for element in reader.structure_tree.walk():
    print(element.type, element.alt)
```

```{testoutput}
/Document None
/P None
/Figure Logo github - Icônes des médias sociaux gratuites
```

{meth}`~pypdf.generic.StructTree.walk` visits all structure elements, depth first
and in document order. See {class}`~pypdf.generic.StructElement` for the properties
of an element.

Files can use custom structure types, for example `/InlineShape` instead of `/Figure`.
pypdf returns them unchanged. It does not tell which part of the page content belongs
to an element.
