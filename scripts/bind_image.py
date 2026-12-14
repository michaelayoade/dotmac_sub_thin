"""Bind a pushed image digest + source revision into deploy/product.toml.

Accepts only the descriptor's existing repository, a non-zero sha256
digest, and a 40-hex source revision. Changes the two provenance lines
(and their sentinel comment) inside the [image] table and nothing else.

Usage:
    python scripts/bind_image.py \
        --image ghcr.io/michaelayoade/dotmac_sub_thin@sha256:<64-hex> \
        --source-revision <40-hex>
"""

from __future__ import annotations

import argparse
import re
import sys
import tomllib
from pathlib import Path

_REFERENCE_RE = re.compile(r"(?P<repo>[^\s@]+)@sha256:(?P<digest>[0-9a-f]{64})")
_REVISION_RE = re.compile(r"[0-9a-f]{40}")
_SENTINEL_COMMENT = (
    "# UNBOUND SENTINEL, deliberately. No CI build of this shell exists yet, and\n"
    "# inventing a digest would be false provenance. The first test-server/CI\n"
    "# build binds the real repo@sha256 digest together with source_revision.\n"
)
_BOUND_COMMENT = (
    "# Bound from a CI/test-server build of the source_revision below.\n"
    "# Rebind only through scripts/bind_image.py with the pushed digest.\n"
)
_IMAGE_HEADER_RE = re.compile(r"(?m)^\[image\][ \t]*(?:#[^\r\n]*)?\r?$")
_NEXT_TABLE_RE = re.compile(r"(?m)^[ \t]*\[")
_REFERENCE_LINE_RE = re.compile(r'(?m)^reference = "[^"]*"$')
_REVISION_LINE_RE = re.compile(r'(?m)^source_revision = "[^"]*"$')


class ImageBindingError(ValueError):
    """A refusal to write provenance the caller has not proven."""


def bind_descriptor(text: str, *, reference: str, source_revision: str) -> str:
    match = _REFERENCE_RE.fullmatch(reference)
    if match is None:
        raise ImageBindingError("image must be repo@sha256:<64 lowercase hex>")
    if set(match.group("digest")) == {"0"}:
        raise ImageBindingError("refusing the all-zero sentinel digest")
    if _REVISION_RE.fullmatch(source_revision) is None or set(source_revision) == {"0"}:
        raise ImageBindingError("source revision must be a non-zero 40-hex revision")

    parsed = tomllib.loads(text)
    image = parsed.get("image")
    if not isinstance(image, dict):
        raise ImageBindingError("descriptor [image] is missing or not a table")
    current = image.get("reference")
    current_revision = image.get("source_revision")
    if not isinstance(current, str) or not isinstance(current_revision, str):
        raise ImageBindingError(
            "[image] reference and source_revision must both be strings"
        )
    current_match = _REFERENCE_RE.fullmatch(current)
    if current_match is None or current_match.group("repo") != match.group("repo"):
        raise ImageBindingError("image repository differs from the descriptor repository")

    # Edit only inside the one literal [image] table (header to next table).
    headers = list(_IMAGE_HEADER_RE.finditer(text))
    if len(headers) != 1:
        raise ImageBindingError("descriptor must contain exactly one [image] header")
    start = headers[0].end()
    following = _NEXT_TABLE_RE.search(text, start)
    end = following.start() if following else len(text)
    section = text[start:end]
    # The line patterns are LF-only; refuse CRLF in [image] explicitly.
    if "\r" in text[headers[0].start():end]:
        raise ImageBindingError("the [image] table must use LF line endings")

    # Callable replacements: backslashes in the inputs are never expanded.
    bound, n_ref = _REFERENCE_LINE_RE.subn(
        lambda _: f'reference = "{reference}"', section
    )
    bound, n_rev = _REVISION_LINE_RE.subn(
        lambda _: f'source_revision = "{source_revision}"', bound
    )
    if n_ref != 1 or n_rev != 1:
        raise ImageBindingError("descriptor must contain exactly one image binding pair")
    if bound.count(_SENTINEL_COMMENT) > 1:
        raise ImageBindingError("descriptor must contain the sentinel comment at most once")
    bound = bound.replace(_SENTINEL_COMMENT, _BOUND_COMMENT)
    result = text[:start] + bound + text[end:]

    # Fail-closed post-condition: only the two image values changed.
    after = tomllib.loads(result)
    after_image = after.get("image")
    if (
        not isinstance(after_image, dict)
        or after_image.get("reference") != reference
        or after_image.get("source_revision") != source_revision
    ):
        raise ImageBindingError("bound descriptor does not carry the requested values")
    for doc in (parsed, after):
        doc["image"].pop("reference")
        doc["image"].pop("source_revision")
    if parsed != after:
        raise ImageBindingError("binding would change values outside the image pair")
    if _unedited(section) != _unedited(bound):
        raise ImageBindingError("binding would change text outside the image pair")
    return result


def _unedited(section: str) -> str:
    """Section text without the lines and comments the binder may rewrite."""
    section = section.replace(_SENTINEL_COMMENT, "").replace(_BOUND_COMMENT, "")
    section = _REFERENCE_LINE_RE.sub("", section)
    return _REVISION_LINE_RE.sub("", section)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True)
    parser.add_argument("--source-revision", required=True)
    parser.add_argument(
        "--descriptor",
        type=Path,
        default=Path(__file__).resolve().parents[1] / "deploy" / "product.toml",
    )
    args = parser.parse_args()

    try:
        text = args.descriptor.read_bytes().decode("utf-8")
        bound = bind_descriptor(
            text, reference=args.image, source_revision=args.source_revision
        )
    except (OSError, ValueError) as exc:
        print(f"image binding refused: {exc}", file=sys.stderr)
        return 2

    temporary = args.descriptor.with_suffix(".toml.tmp")
    temporary.write_bytes(bound.encode("utf-8"))
    temporary.replace(args.descriptor)
    print(f"bound {args.image} at {args.source_revision}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
