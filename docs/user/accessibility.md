# Tagged PDF and Accessibility

A tagged PDF file carries a *logical structure tree* next to its page content.
The tree describes the document as headings, paragraphs, lists, tables, figures
and so on. Screen readers and other assistive technology read a document through
this tree instead of the drawing operations on its pages.

pypdf gives read-only access to the structure tree. This allows you to check, for
example, whether the figures of a document have an alternate description, which
screen readers speak in place of the image.

Further details on tagged PDF files can be found in sections 14.7 to 14.9 of the
PDF 2.0 specification.

## Walk the structure tree

The `structure_tree` property is available on both {class}`~pypdf.PdfReader` and
{class}`~pypdf.PdfWriter`. It is `None` if the document is not tagged.

```{testsetup}
pypdf_test_setup("user/accessibility", {
    "git.pdf": "../resources/git.pdf",
    "word-document.pdf": "../resources/GeoBase_NHNC1_Data_Model_UML_EN.pdf",
})
```

```{testcode}
from pypdf import PdfReader

reader = PdfReader("git.pdf")
tree = reader.structure_tree

for element in tree.walk():
    print(element.type, element.page_number, element.alt)
```

```{testoutput}
/Document None None
/P 0 None
/Figure 0 Logo github - Icônes des médias sociaux gratuites
```

{meth}`~pypdf.generic.StructTree.walk` visits all structure elements, depth first
and in document order. Each {class}`~pypdf.generic.StructElement` provides:

* `type`: The structure type, with a leading slash, for example `/Figure`.
* `standard_type`: The structure type after resolving custom types through the
  role map (see below).
* `alt`: The alternate description. This is `None` if the element has none, and
  an empty string if the description is present but empty.
* `actual_text`: The replacement text of the content, or `None`.
* `page_number`: The zero-based number of the page the content of the element is
  rendered on, as given by its `/Pg` entry or else by its first content reference.
  This is `None` for elements which only group other elements, such as sections.
* `kids`: The direct child elements and the references to the page content of
  the element, in document order (see below).
* `children`: The direct child elements only.
* `pdf_object`: The underlying structure element dictionary.

## Custom structure types

Word processors often use their own structure types and map them to the
standard types in a *role map*. Microsoft Word, for example, maps `/Diagram` to
`/Figure`:

```{testcode}
from pypdf import PdfReader

reader = PdfReader("word-document.pdf")
tree = reader.structure_tree

print(tree.role_map["/Diagram"])
print(tree.role_map["/InlineShape"])
```

```{testoutput}
/Figure
/Sect
```

{meth}`~pypdf.generic.StructTree.find` matches both the type of an element and
the standard type it maps to. Looking for `Figure` thus finds `/Diagram`
elements as well. The leading slash is optional.

## Find figures without an alternate description

```{testcode}
from pypdf import PdfReader

reader = PdfReader("word-document.pdf")
figures = list(reader.structure_tree.find("Figure"))
missing = [figure for figure in figures if figure.alt is None]
empty = [figure for figure in figures if figure.alt == ""]

pages = {figure.page_number + 1 for figure in missing + empty if figure.page_number is not None}

print(f"{len(figures)} figures, {len(missing)} without /Alt, {len(empty)} with an empty /Alt")
print("Pages:", sorted(pages))
```

```{testoutput}
17 figures, 0 without /Alt, 17 with an empty /Alt
Pages: [6, 7]
```

## References to page content

Besides child elements, the kids of an element can refer to the page content
which belongs to it. The `kids` property lists these references together with
the child elements, in document order. In a paragraph containing a link, for
example, the references to the text before and after the link enclose the
`/Link` element.

The first link of this document consists of its link annotation and a `/Span`
element holding the link text:

```{testcode}
from pypdf import PdfReader

reader = PdfReader("word-document.pdf")
link = next(reader.structure_tree.find("Link"))
annotation, text = link.kids

print(annotation)
print(annotation.target["/Subtype"])
print(text, text.kids)
```

```{testoutput}
<StructObjectReference target=DictionaryObject 19 0 R page_number=0>
/Link
<StructElement /Span alt=None> [<MarkedContentReference mcid=31 page_number=0>]
```

There are two kinds of references:

* A {class}`~pypdf.generic.MarkedContentReference` refers to a *marked-content
  sequence*: the operators between a `BDC` operator whose properties hold the
  identifier `mcid` and the matching `EMC` operator. The sequence is part of the
  content stream of the page, or of the content stream given by `stream`, such
  as a form XObject.
* A {class}`~pypdf.generic.StructObjectReference` refers to a whole object, such
  as the link annotation above or an image XObject, given by `target`.

Both give the zero-based `page_number` of the page the content is rendered on,
or `None` if the file gives no page. `pdf_object` is the reference dictionary,
which is `None` for a marked-content identifier given as an integer.

## Limitations

* pypdf cannot change the structure tree.
* {meth}`~pypdf.generic.StructTree.walk` and {meth}`~pypdf.generic.StructTree.find`
  visit structure elements only. pypdf does not extract the text or graphics that
  references to page content point to. The `/ParentTree`, attributes, class maps
  and PDF 2.0 namespaces are not interpreted.
* {class}`~pypdf.PdfWriter` keeps the structure tree when cloning a document with
  `PdfWriter(clone_from=...)`, but not when appending or merging pages.
* To protect against malformed files, {meth}`~pypdf.generic.StructTree.walk`
  visits each element once and is bound by
  {py:attr}`~pypdf.Configuration.structure_tree_maximum_depth` and
  {py:attr}`~pypdf.Configuration.structure_tree_maximum_entries`. Exceeding them
  raises a {class}`~pypdf.errors.LimitReachedError`. `kids` and `children` are
  not bound by these limits. They read the whole `/K` entry of an element on each
  access, which is slow if many elements of a malformed file share one large
  `/K` entry.
