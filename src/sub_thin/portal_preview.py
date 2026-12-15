"""Native read-only portal preview; deliberately unmounted.

Host verification/domain policy and tenant-scoped file delivery are binding
ports, not claims that those waves are composed. No platform brand mirror,
legacy fallback, environment brand or profile writer participates. The existing
pending integration tests still require their real release and deployment gates.
"""
from __future__ import annotations

import base64
import hashlib
import re
from dataclasses import dataclass
from html import escape
from typing import Protocol
from uuid import UUID

from dotmac_brand_profiles import (
    BRAND_OVERRIDE_INPUTS,
    DISPLAY_FIELDS,
    ResolvedBrand,
    resolve_for_tenant,
)
from dotmac_ui import BrandOverride, render_brand_css, stylesheet_path


class PreviewRefused(ValueError):
    """Unknown/unverified host or mismatched tenant; return no brand body."""


class AssetUnavailable(LookupError):
    """Adapter maps StoredFileNotFound/InvalidFileState to safe omission."""


@dataclass(frozen=True)
class VerifiedHost:
    host: str
    tenant_id: UUID
    verified: bool


@dataclass(frozen=True)
class BrandEvidence:
    tenant_id: UUID
    resolved: ResolvedBrand
    display_fields: frozenset[str]


@dataclass(frozen=True)
class ImageEvidence:
    tenant_id: UUID
    file_id: UUID
    media_type: str
    available: bool


class HostReader(Protocol):
    def verified_host(self, host: str) -> VerifiedHost | None:
        """Read the chosen domain authority; no default for unknown hosts."""
        ...


class BrandReader(Protocol):
    def read_brand(self, tenant_id: UUID) -> BrandEvidence: ...


class ImageReader(Protocol):
    def read_image(self, tenant_id: UUID, file_id: UUID) -> ImageEvidence:
        """Use get_file/download_target under TenantScope(tenant_id).

        Check AVAILABLE state and verified media type. The eventual local
        asset endpoint MUST repeat tenant/host/state checks and use private
        no-store delivery; this preview does not serve file bytes or issue
        external storage URLs. No fallback to the platform security plane.
        """
        ...


class TenantBrandReader:
    """Real locked Brand Profiles read API; hierarchy is explicit product input.

    The caller supplies an authorized tenant DB session and approved scope
    chain. This adapter never opens another session or a platform brand store.
    """

    def __init__(self, db, *, chain: tuple[tuple[str, UUID | None], ...]):
        self.db = db
        self.chain = chain

    def read_brand(self, tenant_id: UUID) -> BrandEvidence:
        return BrandEvidence(
            tenant_id,
            resolve_for_tenant(self.db, tenant_id=tenant_id, chain=self.chain),
            frozenset(DISPLAY_FIELDS),
        )


@dataclass(frozen=True)
class PortalPreview:
    html: str
    warnings: tuple[str, ...]
    headers: tuple[tuple[str, str], ...]


_HOST = re.compile(r"(?=.{1,253}\Z)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}\Z")
_HEX = re.compile(r"#[0-9a-fA-F]{6}\Z")
_IMAGE_TYPES = frozenset({"image/png", "image/jpeg", "image/webp", "image/gif", "image/x-icon"})
_LAYOUT = """
body { margin: 0; font-family: system-ui, sans-serif; }
main { max-width: 54rem; margin: 3rem auto; padding: 1.5rem; }
header { border-bottom: 3px solid var(--dmui-color-brand-500); padding-bottom: 1rem; }
.portal-logo { max-width: 15rem; max-height: 5rem; }
.portal-notice { padding: 1rem 0; }
"""


def _text(brand: ResolvedBrand, field: str, *, limit: int = 255) -> str:
    value = brand.get(field)
    if value is None:
        return ""
    if not isinstance(value, str) or len(value) > limit:
        raise PreviewRefused("invalid_brand_text")
    return escape(value, quote=True)


def render_portal_preview(
    *, host: str, tenant_id: UUID, hosts: HostReader,
    brands: BrandReader, images: ImageReader,
) -> PortalPreview:
    """Render only after host and selected tenant agree, without writes.

    The trusted caller obtains tenant_id from verified context, never a raw
    query parameter. Strict canonical host input prevents proxy/port/URL
    ambiguity; an HTTP adapter must use its trusted forwarded-host policy.
    """
    if not isinstance(host, str) or _HOST.fullmatch(host) is None:
        raise PreviewRefused("tenant_not_found")
    binding = hosts.verified_host(host)
    if (binding is None or not binding.verified or binding.host != host
            or binding.tenant_id != tenant_id):
        raise PreviewRefused("tenant_not_found")
    evidence = brands.read_brand(tenant_id)
    if evidence.tenant_id != tenant_id:
        raise PreviewRefused("brand_tenant_mismatch")
    brand = evidence.resolved
    warnings: list[str] = []
    css = stylesheet_path().read_text(encoding="utf-8") + "\n" + _LAYOUT
    # The published allowlist is the sole bridge into the UI overrides.
    overrides = {}
    for field, target in BRAND_OVERRIDE_INPUTS.items():
        value = brand.get(field)
        if value is not None:
            if not isinstance(value, str) or _HEX.fullmatch(value) is None:
                warnings.append("brand_color_invalid")
                overrides = {}
                break
            overrides[target] = value
    if overrides.get("primary"):
        generated = render_brand_css(BrandOverride(**overrides))
        css += "\n" + generated.css
        if not generated.is_clean:
            warnings.append("brand_contrast_review_required")
    elif overrides:
        warnings.append("brand_primary_missing")

    def image(field: str) -> str | None:
        raw = brand.get(field)
        if raw is None:
            return None
        try:
            file_id = UUID(str(raw))
        except (ValueError, TypeError, AttributeError):
            warnings.append(f"{field}:invalid_reference")
            return None
        try:
            item = images.read_image(tenant_id, file_id)
        except AssetUnavailable:
            warnings.append(f"{field}:unavailable")
            return None
        if (item.tenant_id != tenant_id or item.file_id != file_id
                or not item.available or item.media_type not in _IMAGE_TYPES):
            warnings.append(f"{field}:unavailable")
            return None
        # UUID-only, same-origin, product-owned path. No URL from brand/file
        # metadata is ever inserted into markup or fetched by the renderer.
        return f"/portal-preview/assets/{file_id}"

    logo = image("logo_file_ref")
    icon = image("favicon_file_ref")
    name = _text(brand, "display_name") or "Customer portal"
    tagline = ""
    if "tagline" in evidence.display_fields:
        text = _text(brand, "tagline")
        if text.strip():
            tagline = f'<p class="portal-tagline">{text}</p>'
    else:
        warnings.append("tagline_not_in_pinned_contract")
    logo_html = f'<img class="portal-logo" src="{logo}" alt="">' if logo else ""
    icon_html = f'<link rel="icon" href="{icon}">' if icon else ""
    support = _text(brand, "support_email")
    contact = f'<p class="portal-support">Support: {support}</p>' if support else ""
    # Copy is data escaped above. Compiled package CSS and generated ramps
    # are the only unescaped content; reject a style terminator defensively.
    if "</style" in css.lower():
        raise PreviewRefused("unsafe_stylesheet")
    html = (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f'<title>{name} · Portal preview</title>{icon_html}<style>{css}</style>'
        '</head><body><main><header>'
        f'{logo_html}<h1>{name}</h1>{tagline}</header>'
        '<section aria-label="Portal preview" class="portal-notice">'
        '<h2>Customer portal preview</h2>'
        '<p>This read-only preview shows your portal branding.</p>'
        '</section>' + contact + '</main></body></html>'
    )
    style_hash = base64.b64encode(hashlib.sha256(css.encode()).digest()).decode()
    return PortalPreview(html, tuple(warnings), (
        ("Content-Type", "text/html; charset=utf-8"),
        ("Cache-Control", "private, no-store"),
        ("X-Content-Type-Options", "nosniff"),
        ("Referrer-Policy", "no-referrer"),
        ("Content-Security-Policy", "default-src 'none'; "
         f"style-src 'sha256-{style_hash}'; img-src 'self'; "
         "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"),
    ))
