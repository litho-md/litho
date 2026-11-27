"""ISO 16684-1 XMP metadata embedding & byte-for-byte source extraction (FR-06..08, FR-12, NFR-05)."""

from __future__ import annotations

import base64
import hashlib
import re
import struct
import xml.etree.ElementTree as ET
import zlib
from dataclasses import dataclass
from datetime import datetime, timezone
from xml.sax.saxutils import escape as xml_escape

from ..diagnostics import Diagnostic, LithoError

LITHO_XMP_NS = "https://litho-md.github.io/ns/xmp/1.0/"
RDF_NS = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"

_XPACKET_RE = re.compile(
    rb"<\?xpacket\s+begin=.*?\?>.*?<\?xpacket\s+end=[\"'][wr][\"']\?>",
    re.DOTALL,
)
_STARTXREF_RE = re.compile(rb"startxref\s+(\d+)\s+%%EOF")
_TRAILER_RE = re.compile(rb"trailer\s*<<(.*?)>>\s*startxref", re.DOTALL)
_XREF_STREAM_OBJ_RE = re.compile(rb"\d+\s+\d+\s+obj\s*<<(.*?)>>\s*stream", re.DOTALL)
_OBJSTM_HDR_RE = re.compile(
    rb"(\d+)\s+\d+\s+obj\s*<<([^>]*?/Type\s*/ObjStm[^>]*?)>>\s*stream(?:\r\n|\n)",
    re.DOTALL,
)
_LENGTH_RE = re.compile(rb"/Length\s+(\d+)\b(?!\s+\d+\s+R)")
_SIZE_RE = re.compile(rb"/Size\s+(\d+)")
_ROOT_RE = re.compile(rb"/Root\s+(\d+)\s+(\d+)\s+R")
_INFO_RE = re.compile(rb"/Info\s+(\d+)\s+(\d+)\s+R")
_ID_RE = re.compile(rb"/ID\s*(\[[^\]]+\])")
_FIRST_RE = re.compile(rb"/First\s+(\d+)")
_METADATA_REF_RE = re.compile(rb"/Metadata\s+\d+\s+\d+\s+R")


@dataclass(frozen=True)
class PdfMetadata:
    markdown_source: str
    template_id: str
    template_version: str
    built_at: str = ""
    source_sha256: str = ""


def build_xmp_packet(meta: PdfMetadata) -> bytes:
    """Serialize PdfMetadata into an ISO 16684-1 compliant XMP XML packet."""
    raw_bytes = meta.markdown_source.encode("utf-8")
    digest = hashlib.sha256(raw_bytes).hexdigest()
    payload = base64.b64encode(zlib.compress(raw_bytes, level=9)).decode("ascii")
    built_at = meta.built_at or datetime.now(timezone.utc).isoformat()

    xml = (
        '<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?>\n'
        '<x:xmpmeta xmlns:x="adobe:ns:meta/">\n'
        f'  <rdf:RDF xmlns:rdf="{RDF_NS}">\n'
        f'    <rdf:Description rdf:about="" xmlns:litho="{LITHO_XMP_NS}">\n'
        "      <litho:schemaVersion>1</litho:schemaVersion>\n"
        f"      <litho:templateId>{xml_escape(meta.template_id)}</litho:templateId>\n"
        f"      <litho:templateVersion>{xml_escape(meta.template_version)}</litho:templateVersion>\n"
        f"      <litho:builtAt>{xml_escape(built_at)}</litho:builtAt>\n"
        f"      <litho:sourceSha256>{digest}</litho:sourceSha256>\n"
        "      <litho:sourceEncoding>zlib+base64</litho:sourceEncoding>\n"
        f"      <litho:sourcePayload>{payload}</litho:sourcePayload>\n"
        "    </rdf:Description>\n"
        "  </rdf:RDF>\n"
        "</x:xmpmeta>\n"
        '<?xpacket end="w"?>'
    )
    return xml.encode("utf-8")


def _extract_dict_body(data: bytes, start: int = 0) -> bytes | None:
    """Extract the inner bytes of the first balanced << ... >> PDF dictionary starting at `start`."""
    idx = data.find(b"<<", start)
    if idx == -1:
        return None
    depth = 0
    pos = idx
    n = len(data)
    while pos < n - 1:
        pair = data[pos : pos + 2]
        if pair == b"<<":
            depth += 1
            pos += 2
            continue
        if pair == b">>":
            depth -= 1
            if depth == 0:
                return data[idx + 2 : pos]
            pos += 2
            continue
        pos += 1
    return None


def _find_catalog_body(pdf_bytes: bytes, root_num: int, root_gen: int) -> bytes | None:
    """Locate the /Root Catalog dictionary in either uncompressed objects or PDF 1.5 /ObjStm streams."""
    # 1. Check uncompressed indirect object definitions (prefer latest occurrence)
    hdr_pat = re.compile(rf"(?:^|\r|\n){root_num}\s+{root_gen}\s+obj\b".encode("ascii"))
    matches = list(hdr_pat.finditer(pdf_bytes))
    if matches:
        body = _extract_dict_body(pdf_bytes, matches[-1].end())
        if body is not None:
            return body.strip()

    # 2. Fall back to scanning compressed /Type /ObjStm streams (respecting exact /Length bytes)
    for m in reversed(list(_OBJSTM_HDR_RE.finditer(pdf_bytes))):
        stm_dict = m.group(2)
        first_m = _FIRST_RE.search(stm_dict)
        if not first_m:
            continue
        first_offset = int(first_m.group(1))
        stream_start = m.end()
        len_m = _LENGTH_RE.search(stm_dict)
        if len_m:
            raw_stream = pdf_bytes[stream_start : stream_start + int(len_m.group(1))]
        else:
            end_pos = pdf_bytes.find(b"endstream", stream_start)
            if end_pos == -1:
                continue
            raw_stream = pdf_bytes[stream_start:end_pos]
            if raw_stream.endswith(b"\r\n"):
                raw_stream = raw_stream[:-2]
            elif raw_stream.endswith(b"\n"):
                raw_stream = raw_stream[:-1]
        try:
            decoded = zlib.decompress(raw_stream) if b"/FlateDecode" in stm_dict else raw_stream
        except zlib.error:
            continue
        header_tokens = decoded[:first_offset].split()
        pairs = [
            (int(header_tokens[i]), int(header_tokens[i + 1]))
            for i in range(0, len(header_tokens) - 1, 2)
        ]
        for idx, (obj_n, rel_off) in enumerate(pairs):
            if obj_n == root_num:
                obj_start = first_offset + rel_off
                obj_end = first_offset + pairs[idx + 1][1] if idx + 1 < len(pairs) else len(decoded)
                body = _extract_dict_body(decoded[obj_start:obj_end])
                if body is not None:
                    return body.strip()
    return None


class MetadataEmbedder:
    """Embeds and extracts Litho XMP metadata via PDF incremental updates (supports classic xref & XRef streams)."""

    def embed(self, pdf_bytes: bytes, meta: PdfMetadata) -> bytes:
        if not pdf_bytes.startswith(b"%PDF-"):
            raise LithoError(
                "Input is not a valid PDF document.",
                [Diagnostic("error", "META_INVALID_PDF", "Missing %PDF- header.")],
            )

        startxref_matches = list(_STARTXREF_RE.finditer(pdf_bytes))
        if not startxref_matches:
            raise LithoError(
                "PDF lacks startxref marker.",
                [Diagnostic("error", "META_UNSUPPORTED_XREF", "Could not locate PDF startxref.")],
            )
        prev_xref = int(startxref_matches[-1].group(1))

        # Detect whether PDF uses classic trailer or PDF 1.5+ /Type /XRef stream
        trailer_matches = list(_TRAILER_RE.finditer(pdf_bytes))
        use_xref_stream = False
        if trailer_matches and trailer_matches[-1].start() > prev_xref:
            trailer_dict = trailer_matches[-1].group(1)
        else:
            xref_m = _XREF_STREAM_OBJ_RE.match(pdf_bytes, prev_xref)
            if not xref_m or b"/XRef" not in xref_m.group(1):
                raise LithoError(
                    "PDF lacks recognizable xref trailer or XRef stream.",
                    [Diagnostic("error", "META_UNSUPPORTED_XREF", "Could not parse PDF xref structure.")],
                )
            trailer_dict = xref_m.group(1)
            use_xref_stream = True

        size_m = _SIZE_RE.search(trailer_dict)
        root_m = _ROOT_RE.search(trailer_dict)
        if not size_m or not root_m:
            raise LithoError(
                "PDF trailer missing /Size or /Root.",
                [Diagnostic("error", "META_TRAILER_INCOMPLETE", "Trailer lacks /Size or /Root.")],
            )

        old_size = int(size_m.group(1))
        root_num = int(root_m.group(1))
        root_gen = int(root_m.group(2))

        old_catalog_body = _find_catalog_body(pdf_bytes, root_num, root_gen)
        if old_catalog_body is None:
            raise LithoError(
                f"Could not locate PDF Catalog object {root_num} {root_gen} obj.",
                [Diagnostic("error", "META_CATALOG_MISSING", "PDF /Root Catalog object not found.")],
            )

        meta_obj_num = old_size
        meta_ref = f"/Metadata {meta_obj_num} 0 R".encode("ascii")
        if _METADATA_REF_RE.search(old_catalog_body):
            new_catalog_body = _METADATA_REF_RE.sub(meta_ref, old_catalog_body)
        else:
            new_catalog_body = old_catalog_body + b"\n" + meta_ref

        xmp_bytes = build_xmp_packet(meta)

        out = bytearray(pdf_bytes)
        if not out.endswith(b"\n"):
            out.extend(b"\n")

        # 1. Append XMP metadata stream object
        meta_offset = len(out)
        out.extend(
            f"{meta_obj_num} 0 obj\n<< /Type /Metadata /Subtype /XML /Length {len(xmp_bytes)} >>\nstream\n".encode(
                "ascii"
            )
        )
        out.extend(xmp_bytes)
        out.extend(b"\nendstream\nendobj\n")

        # 2. Append updated Catalog object referencing /Metadata
        root_offset = len(out)
        out.extend(f"{root_num} {root_gen} obj\n<<\n".encode("ascii"))
        out.extend(new_catalog_body)
        out.extend(b"\n>>\nendobj\n")

        # Preserve /Info and /ID if present
        extra_trailer = bytearray()
        if info_m := _INFO_RE.search(trailer_dict):
            extra_trailer.extend(
                f" /Info {info_m.group(1).decode()} {info_m.group(2).decode()} R".encode("ascii")
            )
        if id_m := _ID_RE.search(trailer_dict):
            extra_trailer.extend(b" /ID " + id_m.group(1))

        # 3. Write matching incremental xref section (XRef stream or classic xref table)
        xref_offset = len(out)
        if use_xref_stream:
            xref_obj_num = meta_obj_num + 1
            new_size = xref_obj_num + 1
            entries = sorted(
                [
                    (root_num, root_offset, root_gen),
                    (meta_obj_num, meta_offset, 0),
                    (xref_obj_num, xref_offset, 0),
                ]
            )
            index_parts = " ".join(f"{obj_n} 1" for obj_n, _, _ in entries)
            stream_data = b"".join(struct.pack(">BIB", 1, offset, gen) for _, offset, gen in entries)
            out.extend(
                (
                    f"{xref_obj_num} 0 obj\n"
                    f"<< /Type /XRef /Size {new_size} /Index [{index_parts}] /W [1 4 1]"
                    f" /Root {root_num} {root_gen} R /Prev {prev_xref}"
                ).encode("ascii")
            )
            out.extend(extra_trailer)
            out.extend(f" /Length {len(stream_data)} >>\nstream\n".encode("ascii"))
            out.extend(stream_data)
            out.extend(f"\nendstream\nendobj\nstartxref\n{xref_offset}\n%%EOF\n".encode("ascii"))
        else:
            out.extend(b"xref\n")
            entries = sorted([(root_num, root_offset, root_gen), (meta_obj_num, meta_offset, 0)])
            for obj_num, offset, gen in entries:
                out.extend(f"{obj_num} 1\n{offset:010d} {gen:05d} n \n".encode("ascii"))
            out.extend(
                f"trailer\n<< /Size {meta_obj_num + 1} /Root {root_num} {root_gen} R /Prev {prev_xref}".encode(
                    "ascii"
                )
            )
            out.extend(extra_trailer)
            out.extend(f" >>\nstartxref\n{xref_offset}\n%%EOF\n".encode("ascii"))

        return bytes(out)

    def extract(self, pdf_bytes: bytes) -> PdfMetadata:
        if not pdf_bytes.startswith(b"%PDF-"):
            raise LithoError(
                "Input is not a valid PDF document.",
                [Diagnostic("error", "META_INVALID_PDF", "Missing %PDF- header.")],
            )

        packets = list(_XPACKET_RE.finditer(pdf_bytes))
        for match in reversed(packets):
            raw_packet = match.group(0)
            if LITHO_XMP_NS.encode("ascii") not in raw_packet:
                continue
            return self._parse_packet(raw_packet)

        raise LithoError(
            "PDF does not contain Litho provenance metadata.",
            [
                Diagnostic(
                    "error",
                    "META_NOT_FOUND",
                    "No Litho XMP metadata packet found (not built with Litho or metadata stripped).",
                )
            ],
        )

    def _parse_packet(self, raw_packet: bytes) -> PdfMetadata:
        xml_text = raw_packet.decode("utf-8", errors="strict")
        xml_clean = re.sub(r"<\?xpacket[^>]*\?>", "", xml_text).strip()
        try:
            root = ET.fromstring(xml_clean)
        except ET.ParseError as exc:
            raise LithoError(
                f"Corrupted Litho XMP metadata XML: {exc}",
                [Diagnostic("error", "META_XML_CORRUPT", str(exc))],
            ) from exc

        def get_field(local: str) -> str:
            el = root.find(f".//{{{LITHO_XMP_NS}}}{local}")
            return (el.text or "").strip() if el is not None else ""

        template_id = get_field("templateId")
        template_version = get_field("templateVersion")
        built_at = get_field("builtAt")
        expected_sha = get_field("sourceSha256")
        encoding = get_field("sourceEncoding")
        payload_b64 = get_field("sourcePayload")

        if not template_id or not payload_b64 or encoding != "zlib+base64":
            raise LithoError(
                "Incomplete or unsupported Litho XMP metadata fields.",
                [Diagnostic("error", "META_INCOMPLETE", "Missing templateId, payload, or valid encoding.")],
            )

        try:
            compressed = base64.b64decode(payload_b64, validate=True)
            raw_md_bytes = zlib.decompress(compressed)
        except Exception as exc:
            raise LithoError(
                f"Failed to decompress embedded Markdown payload: {exc}",
                [Diagnostic("error", "META_PAYLOAD_CORRUPT", str(exc))],
            ) from exc

        actual_sha = hashlib.sha256(raw_md_bytes).hexdigest()
        if expected_sha and actual_sha != expected_sha:
            raise LithoError(
                "Embedded Markdown source failed SHA-256 integrity verification.",
                [
                    Diagnostic(
                        "error",
                        "META_CHECKSUM_MISMATCH",
                        f"Expected SHA-256 {expected_sha}, got {actual_sha}.",
                    )
                ],
            )

        return PdfMetadata(
            markdown_source=raw_md_bytes.decode("utf-8"),
            template_id=template_id,
            template_version=template_version,
            built_at=built_at,
            source_sha256=actual_sha,
        )
