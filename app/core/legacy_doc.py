"""Bounded Word 97–2003 body-text extraction using olefile and MS-DOC CLX.

Format reference: https://learn.microsoft.com/en-us/openspecs/office_file_formats/ms-doc/01d5d8c4-cf9c-4ef9-80fd-439e763cfe01
No Office automation, macro execution, subprocesses, or external link fetching.
"""

from pathlib import Path
import os
import struct


class LegacyDocError(ValueError):
    pass


def _number(data, offset, size=4):
    if offset < 0 or offset + size > len(data):
        raise LegacyDocError("The DOC document is damaged or incomplete.")
    return struct.unpack_from("<H" if size == 2 else "<I", data, offset)[0]


def _read_stream(ole, name, limit):
    if not ole.exists(name) or ole.get_size(name) > limit:
        raise LegacyDocError("The DOC document is damaged or exceeds the parsing limit.")
    with ole.openstream(name) as stream:
        return stream.read(limit + 1)


def _visible_text(text):
    result, fields, hidden = [], [], 0
    for character in text:
        if character == "\x13":
            fields.append(False)  # Expose saved field results, not instructions.
            hidden += 1
        elif character == "\x14" and fields:
            if not fields[-1]:
                hidden -= 1
            fields[-1] = True
        elif character == "\x15" and fields:
            if not fields.pop():
                hidden -= 1
        elif hidden == 0:
            if character in {"\r", "\x0b", "\x0c"}:
                result.append("\n")
            elif character == "\x07":
                result.append("\t")
            elif character in {"\t", "\n"} or ord(character) >= 32:
                result.append(character)
    return "".join(result)


def extract_doc_text(path: Path, max_chars=120000):
    """Validate the entire piece table, returning bounded main-document text."""
    import olefile

    limit = int(os.getenv("MAX_UPLOAD_BYTES", str(10 * 1024 * 1024)))
    path = Path(path)
    if limit <= 0 or path.stat().st_size > limit:
        raise LegacyDocError("The DOC document exceeds the allowed size.")
    try:
        with olefile.OleFileIO(str(path), raise_defects=olefile.DEFECT_INCORRECT) as ole:
            entries = ole.listdir(streams=True, storages=True)
            if len(entries) > 1000:
                raise LegacyDocError("The DOC document contains too many objects.")
            macros = {"macros", "vba", "_vba_project", "_vba_project_cur"}
            embedded = {"objectpool", "\x01ole10native", "package", "activex"}
            if (any(part.casefold() in macros for entry in entries for part in entry)
                    or any(part.casefold() in embedded for entry in ole.listdir() for part in entry)):
                raise LegacyDocError("DOC macros and embedded objects are not supported. Save a clean DOCX copy.")
            if ole.exists("EncryptedPackage"):
                raise LegacyDocError("Password-protected DOC documents are not supported.")
            word = _read_stream(ole, "WordDocument", limit)
            if _number(word, 0, 2) != 0xA5EC:
                raise LegacyDocError("The file content does not match a Word DOC document.")
            if _number(word, 2, 2) not in {0x00C1, 0x00D9, 0x0101, 0x010C, 0x0112}:
                raise LegacyDocError("This older DOC version is not supported. Save it as DOCX first.")
            flags = _number(word, 10, 2)
            if flags & 0x8100:
                raise LegacyDocError("Password-protected DOC documents are not supported.")
            table = _read_stream(ole, "1Table" if flags & 0x0200 else "0Table", limit)
            first_text = _number(word, 24)

            # Locate variable-length FIB arrays. fcClx/lcbClx is pair index 33
            # in FibRgFcLcb97, not pair 66 or a guessed byte in the Table stream.
            csw = _number(word, 32, 2)
            lw_count_offset = 34 + csw * 2
            cslw = _number(word, lw_count_offset, 2)
            lw_offset = lw_count_offset + 2
            pairs_count_offset = lw_offset + cslw * 4
            if csw < 14 or cslw < 22 or _number(word, pairs_count_offset, 2) < 34:
                raise LegacyDocError("The DOC document has an invalid Word header.")
            body_length = _number(word, lw_offset + 12)
            pairs_offset = pairs_count_offset + 2
            clx_start = _number(word, pairs_offset + 33 * 8)
            clx_length = _number(word, pairs_offset + 33 * 8 + 4)
            if clx_length < 5 or clx_start + clx_length > len(table):
                raise LegacyDocError("The DOC document has an invalid text table.")
            clx = table[clx_start:clx_start + clx_length]
            offset = 0
            while offset < len(clx) and clx[offset] == 1:
                offset += 3 + _number(clx, offset + 1, 2)
            if offset >= len(clx) or clx[offset] != 2:
                raise LegacyDocError("The DOC document has no readable text table.")
            length = _number(clx, offset + 1)
            if length < 4 or (length - 4) % 12 or offset + 5 + length != len(clx):
                raise LegacyDocError("The DOC text table is damaged.")
            pieces = clx[offset + 5:]
            count = (length - 4) // 12
            if count > 50000:
                raise LegacyDocError("The DOC document is too complex.")
            positions = [_number(pieces, index * 4) for index in range(count + 1)]
            if positions[0] != 0 or positions[-1] < body_length or positions[-1] > 2_000_000:
                raise LegacyDocError("The DOC text exceeds the parsing limit or is damaged.")
            chunks, remaining = [], max_chars
            for index in range(count):
                start, end = positions[index:index + 2]
                if end < start:
                    raise LegacyDocError("The DOC text table is out of order.")
                encoded = _number(pieces, 4 * (count + 1) + index * 8 + 2)
                compressed = bool(encoded & 0x40000000)
                location = encoded & 0x3FFFFFFF
                if encoded & 0x80000000 or (compressed and location % 2):
                    raise LegacyDocError("The DOC text location is invalid.")
                location = location // 2 if compressed else location
                size = (end - start) * (1 if compressed else 2)
                if location < first_text or location + size > len(word):
                    raise LegacyDocError("The DOC text references missing data.")
                if start >= body_length or remaining <= 0:
                    continue
                body_size = (min(end, body_length) - start) * (1 if compressed else 2)
                raw = word[location:location + body_size]
                # UTF-16 preserves Hindi and other non-Latin body text.
                text = raw.decode("cp1252" if compressed else "utf-16le", errors="replace")
                chunk = text[:remaining]
                chunks.append(chunk)
                remaining -= len(chunk)
            return _visible_text("".join(chunks))[:max_chars]
    except LegacyDocError:
        raise
    except Exception:
        raise LegacyDocError("The file is not a valid Word 97–2003 DOC document. Save it as DOCX if needed.") from None
