"""Validate bounded uploads before retaining a file in private storage."""

from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from uuid import uuid4
import csv
import io
import json
import os
import warnings
import xml.etree.ElementTree as ElementTree
import zipfile

from app.core.input_validation import validate_single_line


_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_PUBLIC_DIRECTORY = _PROJECT_ROOT / "app" / "frontend"
_UPLOADS_PATH = Path(os.getenv("UPLOADS_DIR", "data/uploads"))
UPLOADS_DIR = _UPLOADS_PATH if _UPLOADS_PATH.is_absolute() else _PROJECT_ROOT / _UPLOADS_PATH
ALLOWED_EXTENSIONS = frozenset({".pdf", ".docx", ".txt", ".md", ".csv", ".json", ".png", ".jpg", ".jpeg"})
DOCUMENT_EXTENSIONS = ALLOWED_EXTENSIONS - {".png", ".jpg", ".jpeg"}
PERSONAL_DOCUMENT_EXTENSIONS = DOCUMENT_EXTENSIONS | {".doc"}
_CHUNK_BYTES = 64 * 1024


class UploadValidationError(ValueError):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True)
class StoredUpload:
    original_filename: str
    stored_filename: str
    path: Path


def validate_storage_root(directory: Path) -> Path:
    """Keep local uploads outside every directory served as frontend content."""
    root = Path(directory).resolve()
    # Also check the resolved mount root: /assets itself can be a directory link.
    for public in (_PUBLIC_DIRECTORY.resolve(), (_PUBLIC_DIRECTORY / "assets").resolve()):
        if root == public or root in public.parents or public in root.parents:
            raise RuntimeError("UPLOADS_DIR must be separate from the public frontend directory.")
    return root


def get_uploads_directory() -> Path:
    configured = Path(os.getenv("UPLOADS_DIR", "data/uploads"))
    root = configured if configured.is_absolute() else _PROJECT_ROOT / configured
    root = validate_storage_root(root)
    for kind in ("private", "library"):
        storage_directory(root, kind)
    return root


def storage_directory(directory: Path, kind: str) -> Path:
    if kind not in {"private", "library"}:
        raise ValueError("Unknown upload storage kind.")
    root = validate_storage_root(directory)
    target = root / kind
    # Reject symlinks/junctions, including links between the two storage classes.
    if target.is_symlink() or target.resolve() != target:
        raise UploadValidationError("Invalid document storage directory.")
    return target


def _limit(name: str, default: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except ValueError:
        raise RuntimeError(f"{name} must be a positive integer.") from None
    if value <= 0:
        raise RuntimeError(f"{name} must be a positive integer.")
    return value


def safe_file_path(directory: Path, stored_filename: str) -> Path:
    """Reject path components and symlinks that escape a storage directory."""
    if (
        not isinstance(stored_filename, str) or not stored_filename
        or stored_filename in {".", ".."} or len(stored_filename) > 255
        or any(character in stored_filename for character in ("/", "\\", ":", "\x00"))
    ):
        raise UploadValidationError("Invalid document filename.")
    base = Path(directory).resolve()
    unresolved = base / stored_filename
    candidate = unresolved.resolve()
    if unresolved.is_symlink() or candidate.parent != base:
        raise UploadValidationError("Invalid document filename.")
    return candidate


def resolve_upload_path(stored_filename: str, kind: str = "private", base_dir: Path | None = None) -> Path:
    """Read existing legacy files while new files use separate storage directories."""
    if kind not in {"private", "library"}:
        raise ValueError("Unknown upload storage kind.")
    base = Path(base_dir) if base_dir is not None else UPLOADS_DIR
    current = safe_file_path(storage_directory(base, kind), stored_filename)
    if current.is_file():
        return current
    legacy = safe_file_path(base, stored_filename)
    return legacy if legacy.is_file() else current


def _validate_pdf(path: Path) -> None:
    from pypdf import PdfReader
    from pypdf.generic import ArrayObject, DictionaryObject, IndirectObject, StreamObject

    with path.open("rb") as handle:
        if handle.read(5) != b"%PDF-":
            raise UploadValidationError("The file content does not match a PDF document.")
        handle.seek(0)
        reader = PdfReader(handle, strict=True)
        if reader.is_encrypted:
            raise UploadValidationError("Encrypted PDF documents are not supported.")
        pages = len(reader.pages)
        if not pages or pages > _limit("MAX_PDF_PAGES", 300):
            raise UploadValidationError("The PDF exceeds the allowed page limit or has no pages.")
        forbidden_keys = {"/OpenAction", "/AA", "/JS", "/JavaScript", "/EmbeddedFiles", "/EF", "/XFA", "/RichMediaContent", "/RichMediaSettings"}
        forbidden_actions = {"/JavaScript", "/Launch", "/SubmitForm", "/ImportData", "/GoToR", "/Rendition", "/Movie", "/Sound"}
        pending, visited = [(reader.trailer, 0)], set()
        scanned = decoded_bytes = 0
        decoded_limit = _limit("MAX_PDF_DECODED_BYTES", 30 * 1024 * 1024)
        while pending:
            item, depth = pending.pop()
            scanned += 1
            if depth > 80 or scanned > 20000:
                raise UploadValidationError("The PDF document is too complex.")
            if isinstance(item, IndirectObject):
                identity = (item.idnum, item.generation)
                if identity in visited:
                    continue
                visited.add(identity)
                item = item.get_object()
            if isinstance(item, DictionaryObject):
                if forbidden_keys.intersection(item.keys()) or str(item.get("/S", "")) in forbidden_actions:
                    raise UploadValidationError("PDF scripts, active actions, and embedded files are not supported.")
                if isinstance(item, StreamObject):
                    filters = item.get("/Filter")
                    filters = [] if filters is None else (filters if isinstance(filters, ArrayObject) else [filters])
                    safe_filters = {
                        "/FlateDecode", "/DCTDecode", "/JPXDecode", "/ASCII85Decode", "/ASCIIHexDecode",
                        "/LZWDecode", "/RunLengthDecode", "/CCITTFaxDecode",
                    }
                    if any(str(value) not in safe_filters for value in filters):
                        raise UploadValidationError("The PDF uses an unsupported content filter.")
                    decoded_bytes += len(item.get_data())
                    if decoded_bytes > decoded_limit:
                        raise UploadValidationError("The expanded PDF content is too large.")
                pending.extend((value, depth + 1) for value in item.values())
            elif isinstance(item, ArrayObject):
                pending.extend((value, depth + 1) for value in item)


def _xml_root(content: bytes):
    class NoDoctypeTreeBuilder(ElementTree.TreeBuilder):
        def doctype(self, name, pubid, system):
            raise UploadValidationError("Document XML entities are not supported.")

    return ElementTree.fromstring(content, parser=ElementTree.XMLParser(target=NoDoctypeTreeBuilder()))


def _validate_docx(path: Path) -> None:
    with path.open("rb") as handle:
        if handle.read(4) != b"PK\x03\x04":
            raise UploadValidationError("The file content does not match a DOCX document.")
    with zipfile.ZipFile(path) as archive:
        entries = archive.infolist()
        if len(entries) > _limit("MAX_DOCX_ENTRIES", 1000):
            raise UploadValidationError("The DOCX contains too many entries.")
        if sum(entry.file_size for entry in entries) > _limit("MAX_DOCX_UNCOMPRESSED_BYTES", 30 * 1024 * 1024):
            raise UploadValidationError("The expanded DOCX is too large.")
        ratio_limit = _limit("MAX_DOCX_COMPRESSION_RATIO", 100)
        names = set()
        for entry in entries:
            name = entry.filename.replace("\\", "/")
            parts = PurePosixPath(name).parts
            if name.startswith("/") or ".." in parts or any(":" in part for part in parts) or entry.flag_bits & 1:
                raise UploadValidationError("The DOCX contains an unsafe archive entry.")
            if name in names:
                raise UploadValidationError("The DOCX contains duplicate archive entries.")
            names.add(name)
            if entry.file_size > max(1, entry.compress_size) * ratio_limit:
                raise UploadValidationError("The DOCX compression ratio exceeds the allowed limit.")
            lowered = name.lower()
            if "vbaproject" in lowered or lowered.startswith(("word/embeddings/", "word/activex/")):
                raise UploadValidationError("DOCX macros and embedded objects are not supported.")
        if not {"[Content_Types].xml", "_rels/.rels", "word/document.xml"}.issubset(names):
            raise UploadValidationError("The file is not a DOCX word-processing document.")
        for entry in entries:
            # Reading all entries validates actual expanded bytes and CRC values.
            content = archive.read(entry)
            if entry.filename.endswith((".xml", ".rels")):
                root = _xml_root(content)
                if entry.filename.endswith(".rels") and any(
                    node.get("TargetMode", "").lower() == "external" for node in root.iter()
                ):
                    raise UploadValidationError("DOCX external relationships are not supported.")
                if entry.filename == "[Content_Types].xml" and any(
                    "macroenabled" in node.get("ContentType", "").lower() for node in root.iter()
                ):
                    raise UploadValidationError("DOCX macros are not supported.")
    from docx import Document
    Document(str(path))


def _validate_image(path: Path, suffix: str) -> None:
    from PIL import Image

    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        with Image.open(path) as image:
            expected = "PNG" if suffix == ".png" else "JPEG"
            if image.format != expected:
                raise UploadValidationError("The image content does not match its extension.")
            if getattr(image, "n_frames", 1) != 1:
                raise UploadValidationError("Animated images are not supported.")
            if image.width * image.height > _limit("MAX_IMAGE_PIXELS", 25_000_000):
                raise UploadValidationError("The image exceeds the allowed pixel limit.")
            image.verify()
        with Image.open(path) as image:
            image.load()


def _validate_text(path: Path, suffix: str) -> None:
    content = path.read_bytes()
    text = content.decode("utf-8-sig")
    if not text.strip() or any(ord(character) < 32 and character not in "\t\r\n" for character in text):
        raise UploadValidationError("Text uploads must contain readable UTF-8 text.")
    if suffix == ".json":
        json.loads(text)
    elif suffix == ".csv":
        for _ in csv.reader(io.StringIO(text, newline=""), strict=True):
            pass


def store_validated_upload(file, directory: Path, allowed_extensions=None) -> StoredUpload:
    """Stream to a temporary file, validate content, then retain a UUID filename."""
    if not isinstance(file.filename, str):
        raise UploadValidationError("Invalid document filename.")
    original_filename = file.filename.replace("\\", "/").rsplit("/", 1)[-1]
    try:
        original_filename = validate_single_line(original_filename, field_name="Filename")
    except ValueError:
        raise UploadValidationError("Invalid document filename.") from None
    if (
        not original_filename or len(original_filename) > 255
        or original_filename in {".", ".."} or ":" in original_filename
    ):
        raise UploadValidationError("Invalid document filename.")
    suffix = Path(original_filename).suffix.lower()
    # Legacy DOC is supported on the Personal Doc Assistant upload surface.
    known_extensions = ALLOWED_EXTENSIONS | PERSONAL_DOCUMENT_EXTENSIONS
    permitted = ALLOWED_EXTENSIONS if allowed_extensions is None else known_extensions.intersection(allowed_extensions)
    if suffix not in permitted:
        raise UploadValidationError("Unsupported file type. Allowed extensions: " + ", ".join(sorted(permitted)) + ".")
    max_bytes = _limit("MAX_UPLOAD_BYTES", 10 * 1024 * 1024)
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    stored_filename = f"{uuid4().hex}{suffix}"
    final_path = safe_file_path(directory, stored_filename)
    temporary_path = safe_file_path(directory, f".{uuid4().hex}.upload")
    try:
        size = 0
        with temporary_path.open("xb") as destination:
            while True:
                chunk = file.file.read(_CHUNK_BYTES)
                if not chunk:
                    break
                size += len(chunk)
                if size > max_bytes:
                    raise UploadValidationError("The uploaded file exceeds the allowed size.", status_code=413)
                destination.write(chunk)
        if size == 0:
            raise UploadValidationError("Empty files are not supported.")
        if suffix == ".pdf":
            _validate_pdf(temporary_path)
        elif suffix == ".docx":
            _validate_docx(temporary_path)
        elif suffix == ".doc":
            from app.core.legacy_doc import LegacyDocError, extract_doc_text
            try:
                extract_doc_text(temporary_path)
            except LegacyDocError as exc:
                raise UploadValidationError(str(exc)) from None
        elif suffix in {".png", ".jpg", ".jpeg"}:
            _validate_image(temporary_path, suffix)
        else:
            _validate_text(temporary_path, suffix)
        temporary_path.replace(final_path)
        return StoredUpload(original_filename, stored_filename, final_path)
    except (UploadValidationError, RuntimeError):
        raise
    except Exception:
        raise UploadValidationError("The uploaded file is invalid, damaged, or does not match its file type.") from None
    finally:
        temporary_path.unlink(missing_ok=True)
