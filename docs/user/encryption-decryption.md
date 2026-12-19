# Encryption and Decryption of PDFs

PDF encryption makes use of [`RC4`](https://en.wikipedia.org/wiki/RC4) and
[`AES`](https://en.wikipedia.org/wiki/Advanced_Encryption_Standard) algorithms
with different key length. `pypdf` supports all of them until `PDF-2.0`, which
is the latest PDF standard.

`pypdf` use an extra dependency to do encryption or decryption for `AES` algorithms.
We recommend [`pyca/cryptography`](https://cryptography.io/en/latest/). Alternatively,
you can use [`pycryptodome`](https://pypi.org/project/pycryptodome/).

```{note}
Please see the note in the [installation guide](installation.md)
for installing the extra dependencies if interacting with PDFs that use AES.
```

## Encrypt

You can encrypt a PDF by using a password:

```{testsetup}
pypdf_test_setup("user/encryption-decryption", {
    "example.pdf": "../resources/example.pdf",
    "encrypted-file.pdf": "../resources/encrypted-file.pdf",
})
```

```{testcode}
from pypdf import PdfReader, PdfWriter

reader = PdfReader("example.pdf")
writer = PdfWriter(clone_from=reader)

# Add a password to the new PDF
writer.encrypt("my-secret-password", algorithm="AES-256")

# Save the new PDF to a file
writer.write("out-encrypt.pdf")
```

The algorithm can be one of `RC4-40`, `RC4-128`, `AES-128`, `AES-256-R5`, `AES-256`.
We recommend using `AES-256-R5`.

```{warning}
pypdf uses `RC4` by default for compatibility if you omit the "algorithm" parameter.
Since `RC4` is insecure, you should use `AES` algorithms.
```

## Decrypt

You can decrypt a PDF using the appropriate password:

```{testcode}
from pypdf import PdfReader, PdfWriter

reader = PdfReader("encrypted-file.pdf")

if reader.is_encrypted:
    reader.decrypt("test")  # secret password

writer = PdfWriter(clone_from=reader)

# Save the new PDF to a file
writer.write("out-decrypt.pdf")
```

## FIPS mode

The standard security handler up to revision 4 (`RC4-40`, `RC4-128` and `AES-128`) derives its keys with `MD5`.
Systems running in FIPS mode usually block `MD5`, which makes reading and writing such files fail with a
`ValueError`. If you need to work with these files anyway, you can allow `MD5` for these key derivations:

```python
from pypdf import PdfReader, apply_configuration

with apply_configuration(allow_md5_for_encryption_in_fips_mode=True):
    reader = PdfReader("encrypted-file.pdf")
    reader.decrypt("test")
```

This requests `MD5` with `usedforsecurity=False`. The default is `False`, it does not make the files
FIPS-compliant, and it has no effect on systems which do not block `MD5`. `AES-256` does not need `MD5` and
should be preferred for new files.

`RC4` is usually unavailable in FIPS mode as well. With [`pyca/cryptography`](https://cryptography.io/en/latest/),
working with `RC4` encrypted files still fails there, so we recommend installing
[`pycryptodome`](https://pypi.org/project/pycryptodome/) in that case.
The option is described at {py:class}`~pypdf._configuration.Configuration`.
