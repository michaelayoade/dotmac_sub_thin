"""Image binding refuses false provenance and changes only [image]."""

from __future__ import annotations

import importlib.util
import sys
import tomllib
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "bind_image.py"
spec = importlib.util.spec_from_file_location("bind_image", SCRIPT)
assert spec and spec.loader
bind_image = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bind_image)

DESCRIPTOR = '''[image]
# UNBOUND SENTINEL, deliberately. No CI build of this shell exists yet, and
# inventing a digest would be false provenance. The first test-server/CI
# build binds the real repo@sha256 digest together with source_revision.
reference = "ghcr.io/example/app@sha256:0000000000000000000000000000000000000000000000000000000000000000"
source_revision = "0000000000000000000000000000000000000000"
'''
DIGEST = "a" * 64
REVISION = "b" * 40


def test_bind_replaces_only_image_provenance() -> None:
    bound = bind_image.bind_descriptor(
        DESCRIPTOR,
        reference=f"ghcr.io/example/app@sha256:{DIGEST}",
        source_revision=REVISION,
    )
    assert f"@sha256:{DIGEST}" in bound
    assert f'source_revision = "{REVISION}"' in bound
    assert "UNBOUND SENTINEL" not in bound


@pytest.mark.parametrize(
    ("reference", "revision"),
    [
        (f"ghcr.io/example/app@sha256:{'0' * 64}", REVISION),
        ("ghcr.io/example/other@sha256:" + DIGEST, REVISION),
        ("ghcr.io/example/app@sha256:not-a-digest", REVISION),
        (f"ghcr.io/example/app@sha256:{DIGEST}", "0" * 40),
        (f"ghcr.io/example/app@sha256:{DIGEST}", "not-a-revision"),
    ],
)
def test_bind_refuses_sentinel_wrong_repo_and_bad_shapes(
    reference: str, revision: str
) -> None:
    with pytest.raises(bind_image.ImageBindingError):
        bind_image.bind_descriptor(
            DESCRIPTOR, reference=reference, source_revision=revision
        )


# Synthetic descriptors for the provenance and ambiguity cases below. Hosts
# are example.invalid and digests are obviously fake.
SENTINEL = (
    "# UNBOUND SENTINEL, deliberately. No CI build of this shell exists yet, and\n"
    "# inventing a digest would be false provenance. The first test-server/CI\n"
    "# build binds the real repo@sha256 digest together with source_revision.\n"
)
REPO = "registry.example.invalid/app"
ZERO_REF = f"{REPO}@sha256:{'0' * 64}"
NEW_REF = f"{REPO}@sha256:{DIGEST}"
IMAGE_PAIR = f'reference = "{ZERO_REF}"\nsource_revision = "{"0" * 40}"\n'
BACKUP_REF = f"{REPO}-backup@sha256:{'c' * 64}"


ImageBindingError = bind_image.ImageBindingError


def _expected(text: str, reference: str, revision: str) -> str:
    """Text with only the intended pair and its sentinel comment rewritten."""
    bound_pair = f'reference = "{reference}"\nsource_revision = "{revision}"\n'
    assert text.count(IMAGE_PAIR) == 1
    return text.replace(IMAGE_PAIR, bound_pair, 1)


def _bind(text: str, reference: str = NEW_REF, revision: str = REVISION) -> str:
    return bind_image.bind_descriptor(
        text, reference=reference, source_revision=revision
    )


def test_similar_key_in_other_table_is_left_untouched() -> None:
    """Falsifies: a [backup] table's own `reference` line being rewritten
    or counted as a second image pair."""
    other = f'\n[backup]\nreference = "{BACKUP_REF}"\n'
    text = f"[image]\n{SENTINEL}{IMAGE_PAIR}{other}"
    bound = _bind(text)
    assert bound.endswith(other)
    assert tomllib.loads(bound)["image"]["reference"] == NEW_REF
    assert tomllib.loads(bound)["backup"]["reference"] == BACKUP_REF


def test_image_digest_key_in_other_table_is_untouched() -> None:
    """Falsifies: a differently named `image`/`image_digest`/indented
    `reference` key in another table being edited along with the pair."""
    other = (
        "\n[backup]\n"
        f'image = "{BACKUP_REF}"\n'
        f'image_digest = "sha256:{"c" * 64}"\n'
        f'  reference = "{BACKUP_REF}"\n'
    )
    text = f"[image]\n{SENTINEL}{IMAGE_PAIR}{other}"
    bound = _bind(text)
    parsed = tomllib.loads(bound)
    assert parsed["image"] == {"reference": NEW_REF, "source_revision": REVISION}
    assert parsed["backup"] == tomllib.loads(text)["backup"]
    assert bound.endswith(other)
    assert bound == _expected(text, NEW_REF, REVISION).replace(SENTINEL, BOUND)


BOUND = (
    "# Bound from a CI/test-server build of the source_revision below.\n"
    "# Rebind only through scripts/bind_image.py with the pushed digest.\n"
)


def test_sentinel_text_in_other_table_is_not_rewritten() -> None:
    """Falsifies: the sentinel-comment replacement touching text outside the
    image section (all text outside the intended pair stays identical)."""
    other = f"\n[backup]\n{SENTINEL}note = \"kept\"\n"
    text = f"[image]\n{SENTINEL}{IMAGE_PAIR}{other}"
    bound = _bind(text)
    assert bound.endswith(other)


def test_reference_without_digest_is_rejected_unchanged() -> None:
    """Falsifies: binding when the image reference has no sha256 digest."""
    text = f'[image]\nreference = "{REPO}"\nsource_revision = "{"0" * 40}"\n'
    # bind_image.py:49-50, current reference does not match repo@sha256:<digest>.
    with pytest.raises(ImageBindingError, match="image repository differs"):
        _bind(text)


def test_reference_without_source_revision_is_rejected_unchanged() -> None:
    """Falsifies: writing a reference while the revision half of the pair
    is absent, leaving a half-bound descriptor."""
    text = f'[image]\nreference = "{ZERO_REF}"\n'
    # bind_image.py: [image] source_revision must be a string.
    with pytest.raises(ImageBindingError, match="must both be strings"):
        _bind(text)


def test_source_revision_without_reference_is_rejected_unchanged() -> None:
    """Falsifies: binding when the image table has a revision but no
    reference key at all."""
    text = f'[image]\nsource_revision = "{"0" * 40}"\n'
    # Controlled refusal that main() catches (exit 2), not a KeyError.
    assert not issubclass(ImageBindingError, KeyError)
    with pytest.raises(ImageBindingError, match="must both be strings"):
        _bind(text)


def test_reference_key_only_in_other_table_is_rejected_unchanged() -> None:
    """Falsifies: another table's `reference` key standing in for the
    missing image reference."""
    text = (
        f'[image]\nsource_revision = "{"0" * 40}"\n'
        f'\n[backup]\nreference = "{ZERO_REF}"\n'
    )
    assert not issubclass(ImageBindingError, KeyError)
    with pytest.raises(ImageBindingError, match="must both be strings"):
        _bind(text)


def test_source_revision_only_in_other_table_is_rejected_unchanged() -> None:
    """Falsifies: another table's `source_revision` key standing in for the
    image table's missing one (image half-bound, other table corrupted)."""
    text = (
        f'[image]\nreference = "{ZERO_REF}"\n'
        f'\n[backup]\nsource_revision = "{"0" * 40}"\n'
    )
    with pytest.raises(ImageBindingError, match="must both be strings"):
        _bind(text)


def test_repeated_bind_same_input_is_idempotent_single_pair() -> None:
    """Falsifies: a second identical bind duplicating, reordering or
    corrupting the pair or the bound comment."""
    text = f"[image]\n{SENTINEL}{IMAGE_PAIR}\n[backup]\nkeep = 1\n"
    once = _bind(text)
    twice = _bind(once)
    assert twice == once
    assert once.count("reference = ") == 1
    assert once.count("source_revision = ") == 1
    assert once.count(BOUND) == 1
    assert tomllib.loads(once)["image"] == {
        "reference": NEW_REF,
        "source_revision": REVISION,
    }


def test_repeated_bind_different_input_replaces_single_pair() -> None:
    """Falsifies: a rebind appending a second pair or leaving stale
    provenance from the first bind."""
    text = f"[image]\n{SENTINEL}{IMAGE_PAIR}\n[backup]\nkeep = 1\n"
    first = _bind(text)
    new_ref = f"{REPO}@sha256:{'d' * 64}"
    new_rev = "e" * 40
    second = _bind(first, reference=new_ref, revision=new_rev)
    assert second.count("reference = ") == 1
    assert second.count("source_revision = ") == 1
    assert DIGEST not in second and REVISION not in second
    parsed = tomllib.loads(second)
    assert parsed["image"] == {"reference": new_ref, "source_revision": new_rev}
    assert parsed["backup"] == {"keep": 1}
    assert second == first.replace(NEW_REF, new_ref).replace(REVISION, new_rev)


def test_fake_pair_lines_inside_multiline_string_are_untouched() -> None:
    """Falsifies: `reference =` / `source_revision =` lines inside another
    table's multiline string supplying or receiving a value."""
    other = (
        "\n[backup]\nnote = \"\"\"\n"
        f'reference = "{BACKUP_REF}"\n'
        f'source_revision = "{"c" * 40}"\n'
        '"""\n'
    )
    text = f"[image]\n{SENTINEL}{IMAGE_PAIR}{other}"
    bound = _bind(text)
    assert bound.endswith(other)
    assert tomllib.loads(bound)["backup"] == tomllib.loads(text)["backup"]
    assert tomllib.loads(bound)["image"] == {
        "reference": NEW_REF,
        "source_revision": REVISION,
    }


def test_fake_image_header_inside_multiline_string_is_rejected() -> None:
    """Falsifies: a `[image]` line inside a multiline string being taken as
    the image table (or ignored while the real one is edited)."""
    other = f'\n[backup]\nnote = """\n[image]\n{IMAGE_PAIR}"""\n'
    text = f"[image]\n{SENTINEL}{IMAGE_PAIR}{other}"
    with pytest.raises(ImageBindingError, match="exactly one .image. header"):
        _bind(text)


def test_fake_image_header_in_string_with_inline_image_is_rejected() -> None:
    """Falsifies: the pair inside a string after a fake `[image]` header
    being edited while the real inline `image` table keeps its old values."""
    text = (
        f'image = {{ reference = "{ZERO_REF}", source_revision = "{"0" * 40}" }}\n'
        f'[backup]\nnote = """\n[image]\n{IMAGE_PAIR}"""\n'
    )
    with pytest.raises(ImageBindingError):
        _bind(text)


def test_inline_image_table_without_header_is_rejected() -> None:
    """Falsifies: binding a descriptor that has no literal [image] table."""
    text = f'image = {{ reference = "{ZERO_REF}", source_revision = "{"0" * 40}" }}\n'
    with pytest.raises(ImageBindingError, match="exactly one .image. header"):
        _bind(text)


def test_missing_image_table_is_rejected() -> None:
    """Falsifies: a KeyError (or a bind) when [image] is absent."""
    with pytest.raises(ImageBindingError, match="missing or not a table"):
        _bind('[backup]\nkeep = 1\n')


def test_non_string_reference_is_rejected() -> None:
    """Falsifies: a TypeError or bind when `reference` is not a string."""
    text = f'[image]\nreference = 5\nsource_revision = "{"0" * 40}"\n'
    with pytest.raises(ImageBindingError, match="must both be strings"):
        _bind(text)


@pytest.mark.parametrize(
    "text",
    [
        "[backup]\nkeep = 1\n",
        f'[image]\nreference = "{ZERO_REF}"\n',
        f'[image]\n{IMAGE_PAIR}\n[backup]\nnote = """\n[image]\n"""\n',
    ],
)
def test_main_refuses_ambiguous_descriptor_with_exit_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str
) -> None:
    """Falsifies: main() crashing, exiting non-2, rewriting the descriptor
    or leaving a .tmp file on a controlled refusal."""
    descriptor = tmp_path / "product.toml"
    descriptor.write_bytes(text.encode())
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "bind_image.py",
            "--image",
            NEW_REF,
            "--source-revision",
            REVISION,
            "--descriptor",
            str(descriptor),
        ],
    )
    assert bind_image.main() == 2
    assert descriptor.read_bytes() == text.encode()
    assert sorted(path.name for path in tmp_path.iterdir()) == ["product.toml"]


def test_main_binds_and_leaves_no_tmp_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Falsifies: main() leaving a .tmp file or an unbound descriptor."""
    descriptor = tmp_path / "product.toml"
    descriptor.write_text(f"[image]\n{SENTINEL}{IMAGE_PAIR}")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "bind_image.py",
            "--image",
            NEW_REF,
            "--source-revision",
            REVISION,
            "--descriptor",
            str(descriptor),
        ],
    )
    assert bind_image.main() == 0
    assert tomllib.loads(descriptor.read_text())["image"] == {
        "reference": NEW_REF,
        "source_revision": REVISION,
    }
    assert sorted(path.name for path in tmp_path.iterdir()) == ["product.toml"]


def test_sentinel_inside_image_string_value_is_rejected() -> None:
    """Kills mutant M3 (dropping the `parsed != after` check). Falsifies: the
    sentinel text inside a multiline string value in [image] being rewritten
    to the bound comment, changing a string value."""
    text = f'[image]\n{IMAGE_PAIR}note = """\n{SENTINEL}"""\n'
    with pytest.raises(ImageBindingError, match="values outside"):
        _bind(text)


def test_two_sentinel_comments_in_image_are_rejected() -> None:
    """Kills mutant M5 (dropping the sentinel-count refusal). Falsifies: two
    sentinel comments in [image] both being rewritten and the bind accepted."""
    text = f"[image]\n{SENTINEL}{SENTINEL}{IMAGE_PAIR}"
    with pytest.raises(ImageBindingError, match="at most once"):
        _bind(text)


# No test for mutant M4 (dropping `_unedited`): the only edits are the two
# pair lines and the sentinel comment, and `_unedited` strips exactly those
# from both sides, so no input reaches it independently of the earlier checks.


def test_backslashes_in_reference_are_not_expanded() -> None:
    """Falsifies: a string subn template expanding backslash sequences from
    the reference. The repository is shared with the descriptor and written
    raw, so the bind is refused (the TOML value would differ). Only a
    callable replacement reaches that ImageBindingError; a template turns
    `\\g<0>` into an invalid TOML escape and raises TOMLDecodeError."""
    repo = "registry.example.invalid/app\\\\g<0>"  # two literal backslashes
    text = f'[image]\nreference = "{repo.replace(chr(92), chr(92) * 2)}@sha256:{"0" * 64}"\nsource_revision = "{"0" * 40}"\n'
    assert tomllib.loads(text)["image"]["reference"].startswith(repo)
    with pytest.raises(ImageBindingError, match="requested values"):
        _bind(text, reference=f"{repo}@sha256:{DIGEST}")


def _run_main(monkeypatch: pytest.MonkeyPatch, descriptor: Path) -> int:
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "bind_image.py",
            "--image",
            NEW_REF,
            "--source-revision",
            REVISION,
            "--descriptor",
            str(descriptor),
        ],
    )
    return bind_image.main()


def test_main_refuses_crlf_descriptor_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Falsifies: a CRLF descriptor being silently converted to LF with exit
    0. CRLF in [image] is refused explicitly (the line regexes are LF-only)."""
    original = f"[image]\n{SENTINEL}{IMAGE_PAIR}".replace("\n", "\r\n").encode()
    descriptor = tmp_path / "product.toml"
    descriptor.write_bytes(original)
    assert _run_main(monkeypatch, descriptor) == 2
    assert descriptor.read_bytes() == original
    assert sorted(path.name for path in tmp_path.iterdir()) == ["product.toml"]


def test_crlf_image_table_is_rejected_with_its_own_message() -> None:
    """Falsifies: CRLF in [image] being refused only by accident (a generic
    header or pair-count error) instead of the explicit line-ending check."""
    text = f"[image]\n{SENTINEL}{IMAGE_PAIR}".replace("\n", "\r\n")
    with pytest.raises(ImageBindingError, match="must use LF line endings"):
        _bind(text)


def test_main_preserves_crlf_bytes_outside_the_edit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Falsifies: main() translating newlines (universal-newline read/write)
    in text outside the edited [image] lines."""
    prefix = "[backup]\r\nkeep = 1\r\n"
    descriptor = tmp_path / "product.toml"
    descriptor.write_bytes((prefix + f"[image]\n{SENTINEL}{IMAGE_PAIR}").encode())
    assert _run_main(monkeypatch, descriptor) == 0
    expected = (
        prefix
        + f'[image]\n{BOUND}reference = "{NEW_REF}"\nsource_revision = "{REVISION}"\n'
    )
    assert descriptor.read_bytes() == expected.encode()
