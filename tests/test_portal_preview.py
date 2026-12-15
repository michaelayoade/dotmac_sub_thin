"""Synthetic preview tests, not substitutes for gated portal/RLS/file proofs."""
from html.parser import HTMLParser
from uuid import UUID
import base64
import hashlib

import pytest
from dotmac_brand_profiles import DISPLAY_FIELDS, IDENTITY_FIELDS, ResolvedBrand

from sub_thin.portal_preview import (
    AssetUnavailable, BrandEvidence, ImageEvidence, PreviewRefused,
    TenantBrandReader, VerifiedHost, render_portal_preview,
)

TENANT = UUID(int=10)
OTHER = UUID(int=11)
LOGO = UUID(int=20)
ICON = UUID(int=21)
HOST = "portal-a.example"


RELEASED_FIELDS = frozenset(DISPLAY_FIELDS) | frozenset(IDENTITY_FIELDS)
# Keys a hostile or unreleased upstream might carry; the preview must ignore
# them. Any OTHER key outside the released a1 field set is a fixture error.
HOSTILE_OR_UNRELEASED = frozenset(
    {"tagline", "semantic_success_color", "custom_css", "app_url"})


class RecordingValues(dict):
    """Records every key the preview asks the resolved brand for."""

    def __init__(self, values, sink):
        super().__init__(values)
        self._sink = sink

    def get(self, key, default=None):
        self._sink.add(key)
        return super().get(key, default)

    def __getitem__(self, key):
        self._sink.add(key)
        return super().__getitem__(key)


class Sources:
    def __init__(self, values=None, *, tagline_supported=False):
        self.host = VerifiedHost(HOST, TENANT, True)
        self.values = values or {"display_name": "Synthetic Internet"}
        self.read_keys = set()
        self.brand_tenant = TENANT
        self.fields = frozenset(DISPLAY_FIELDS) | ({"tagline"} if tagline_supported else set())
        self.images = {
            LOGO: ImageEvidence(TENANT, LOGO, "image/png", True),
            ICON: ImageEvidence(TENANT, ICON, "image/x-icon", True),
        }
        self.reads = []

    def verified_host(self, host):
        self.reads.append(("host", host))
        return self.host if self.host is not None and self.host.host == host else None

    def read_brand(self, tenant_id):
        self.reads.append(("brand", tenant_id))
        # Checked on every read, so tests that mutate source.values afterwards
        # are covered too.
        unknown = set(self.values) - RELEASED_FIELDS - HOSTILE_OR_UNRELEASED
        assert not unknown, f"fake field not in released brand-profiles a1: {sorted(unknown)}"
        return BrandEvidence(self.brand_tenant, ResolvedBrand(
            RecordingValues(self.values, self.read_keys),
            {key: "platform" for key in self.values}, frozenset(),
        ), frozenset(self.fields))

    def read_image(self, tenant_id, file_id):
        self.reads.append(("image", tenant_id, file_id))
        if file_id not in self.images:
            raise AssetUnavailable("do not expose storage diagnostic")
        return self.images[file_id]


def render(source, *, host=HOST, tenant_id=TENANT):
    return render_portal_preview(host=host, tenant_id=tenant_id,
                                 hosts=source, brands=source, images=source)


class Tags(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.tags = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))


def test_native_page_uses_profile_and_published_colors_only():
    source = Sources({"display_name": "Synthetic Net", "primary_hex": "#206a07",
                      "accent_hex": "#06b6d4", "logo_file_ref": str(LOGO),
                      "icon_file_ref": str(ICON), "support_email": "care@isp.example",
                      "semantic_success_color": "#abcdef", "custom_css": "evil-css",
                      "app_url": "https://external.example"})
    result = render(source)
    assert '<h1>Synthetic Net</h1>' in result.html
    assert "care@isp.example" in result.html
    assert f'src="/portal-preview/assets/{LOGO}"' in result.html
    assert f'href="/portal-preview/assets/{ICON}"' in result.html
    assert "#206a07" in result.html
    assert "evil-css" not in result.html and "external.example" not in result.html
    assert "#abcdef" not in result.html
    assert source.reads[:2] == [("host", HOST), ("brand", TENANT)]
    assert ("image", TENANT, LOGO) in source.reads
    assert not [tag for tag, _ in Tags(result.html).tags if tag in {"script", "form", "iframe"}]


@pytest.mark.parametrize("host", [
    "unknown.example", "PORTAL-A.EXAMPLE", "portal-a.example.",
    "portal-a.example:443", "https://portal-a.example", "portal-a.example/evil",
    "portal-a.example\r\nX-Injected: yes", "portal-a.example@evil.example",
    "portal-a.example,evil.example", "", "localhost", "192.0.2.1",
])
def test_unknown_and_noncanonical_host_never_falls_through_to_default_brand(host):
    source = Sources()
    with pytest.raises(PreviewRefused, match="tenant_not_found"):
        render(source, host=host)
    assert not [read for read in source.reads if read[0] in {"brand", "image"}]


@pytest.mark.parametrize("binding", [
    None, VerifiedHost(HOST, TENANT, False), VerifiedHost(HOST, OTHER, True),
])
def test_unknown_unverified_and_other_tenant_domain_returns_no_brand(binding):
    source = Sources()
    source.host = binding
    with pytest.raises(PreviewRefused, match="tenant_not_found"):
        render(source)
    assert not [read for read in source.reads if read[0] == "brand"]


def test_verified_host_does_not_override_trusted_selected_tenant():
    source = Sources()
    with pytest.raises(PreviewRefused, match="tenant_not_found"):
        render(source, tenant_id=OTHER)
    assert source.reads == [("host", HOST)]


def test_wrong_brand_tenant_refuses_before_reading_files():
    source = Sources({"display_name": "Do not leak", "logo_file_ref": str(LOGO)})
    source.brand_tenant = OTHER
    with pytest.raises(PreviewRefused, match="brand_tenant_mismatch"):
        render(source)
    assert not [read for read in source.reads if read[0] == "image"]


@pytest.mark.parametrize("field", ["display_name", "support_email", "tagline"])
def test_markup_is_escaped_as_text(field):
    attack = '<img src=x onerror="alert(1)"><script>alert(2)</script>'
    source = Sources({field: attack}, tagline_supported=True)
    result = render(source)
    assert attack not in result.html
    assert "&lt;img" in result.html and "&lt;script&gt;" in result.html
    assert not [tag for tag, _ in Tags(result.html).tags if tag in {"script", "img"}]


@pytest.mark.parametrize("value", ["javascript:alert(1)", "red;}</style><script>x</script>",
                                  "url(https://evil.example)", "#12345", 10])
def test_invalid_color_cannot_insert_css(value):
    source = Sources({"display_name": "Safe", "primary_hex": value})
    result = render(source)
    assert "brand_color_invalid" in result.warnings
    assert '<h1>Safe</h1>' in result.html
    assert "evil.example" not in result.html and "<script>" not in result.html


def test_tagline_is_named_and_omitted_when_locked_contract_has_no_home():
    source = Sources({"display_name": "ISP", "tagline": "Unreleased copy"})
    source.fields = frozenset(field for field in DISPLAY_FIELDS if field != "tagline")
    result = render(source)
    assert "tagline_not_in_pinned_contract" in result.warnings
    assert "Unreleased copy" not in result.html
    assert "portal-tagline" not in result.html
    assert "tagline" not in source.read_keys


@pytest.mark.parametrize("values", [{}, {"tagline": ""}, {"tagline": "   "}])
def test_supported_missing_or_blank_tagline_has_no_element(values):
    # Explicit synthetic successor capability; does not qualify a release.
    source = Sources({"display_name": "ISP", **values}, tagline_supported=True)
    result = render(source)
    assert "portal-tagline" not in result.html
    assert "tagline_not_in_pinned_contract" not in result.warnings


def test_changed_tagline_is_read_fresh_without_a_second_store_or_cache():
    source = Sources({"tagline": "First"}, tagline_supported=True)
    assert '<p class="portal-tagline">First</p>' in render(source).html
    source.values["tagline"] = "Second"
    changed = render(source)
    assert '<p class="portal-tagline">Second</p>' in changed.html
    assert '>First<' not in changed.html
    del source.values["tagline"]
    assert "portal-tagline" not in render(source).html


@pytest.mark.parametrize("reference", [
    "https://evil.example/logo.png", "javascript:alert(1)",
    '/portal-preview/assets/../../secret', '<img src=x onerror="x">', "not-uuid",
])
def test_arbitrary_logo_references_are_not_resolved_or_rendered(reference):
    source = Sources({"logo_file_ref": reference})
    result = render(source)
    assert "logo_file_ref:invalid_reference" in result.warnings
    assert not [read for read in source.reads if read[0] == "image"]
    assert not [tag for tag, _ in Tags(result.html).tags if tag == "img"]


@pytest.mark.parametrize("image", [
    ImageEvidence(OTHER, LOGO, "image/png", True),
    ImageEvidence(TENANT, ICON, "image/png", True),
    ImageEvidence(TENANT, LOGO, "image/png", False),
    ImageEvidence(TENANT, LOGO, "image/svg+xml", True),
    ImageEvidence(TENANT, LOGO, "text/html", True),
])
def test_cross_tenant_purged_mismatched_or_executable_asset_is_omitted(image):
    source = Sources({"display_name": "ISP", "logo_file_ref": str(LOGO)})
    source.images[LOGO] = image
    result = render(source)
    assert "logo_file_ref:unavailable" in result.warnings
    assert '<h1>ISP</h1>' in result.html
    assert not [tag for tag, _ in Tags(result.html).tags if tag == "img"]


def test_failed_resolution_omits_asset_without_exposing_backend_error():
    source = Sources({"logo_file_ref": str(LOGO)})
    del source.images[LOGO]
    result = render(source)
    assert "logo_file_ref:unavailable" in result.warnings
    assert "storage diagnostic" not in result.html


def test_changed_logo_uses_new_verified_file_reference_without_caching_old_one():
    source = Sources({"logo_file_ref": str(LOGO)})
    assert f'/assets/{LOGO}' in render(source).html
    source.values["logo_file_ref"] = str(ICON)
    changed = render(source)
    assert f'/assets/{ICON}' in changed.html and f'/assets/{LOGO}' not in changed.html


def test_response_is_private_and_csp_hash_matches_exact_style_bytes():
    result = render(Sources())
    headers = dict(result.headers)
    assert headers["Cache-Control"] == "private, no-store"
    assert headers["X-Content-Type-Options"] == "nosniff"
    style = result.html.split('<style>', 1)[1].split('</style>', 1)[0]
    digest = base64.b64encode(hashlib.sha256(style.encode()).digest()).decode()
    assert f"style-src 'sha256-{digest}'" in headers["Content-Security-Policy"]
    assert "default-src 'none'" in headers["Content-Security-Policy"]
    assert "img-src 'self'" in headers["Content-Security-Policy"]


def test_real_brand_adapter_uses_tenant_service_and_explicit_chain(monkeypatch):
    import sub_thin.portal_preview as preview
    calls = []
    resolved = ResolvedBrand({"display_name": "ISP"}, {"display_name": "platform"}, frozenset())
    db = object()
    chain = (("platform", None),)

    def resolve(actual_db, *, tenant_id, chain):
        calls.append((actual_db, tenant_id, chain))
        return resolved

    monkeypatch.setattr(preview, "resolve_for_tenant", resolve)
    result = TenantBrandReader(db, chain=chain).read_brand(TENANT)
    assert result.tenant_id == TENANT and result.resolved is resolved
    assert result.display_fields == frozenset(DISPLAY_FIELDS)
    assert calls == [(db, TENANT, chain)]


def test_environment_brand_is_not_a_second_copy_source(monkeypatch):
    monkeypatch.setenv("BRAND_NAME", "Environment Brand Must Not Appear")
    monkeypatch.setenv("BRAND_PRIMARY_COLOR", "#aabbcc")
    source = Sources({"display_name": "Profile Brand"})
    result = render(source)
    assert "Profile Brand" in result.html
    assert "Environment Brand Must Not Appear" not in result.html
    assert "#aabbcc" not in result.html


def test_unexpected_asset_failure_is_not_hidden_as_success():
    class Failed(Sources):
        def read_image(self, tenant_id, file_id):
            raise ConnectionError("file service unavailable")

    with pytest.raises(ConnectionError):
        render(Failed({"logo_file_ref": str(LOGO)}))


def test_overlong_tagline_is_refused_instead_of_rendered():
    source = Sources({"tagline": "x" * 256}, tagline_supported=True)
    with pytest.raises(PreviewRefused, match="invalid_brand_text"):
        render(source)


def test_every_key_the_preview_reads_is_a_released_a1_field():
    source = Sources({"display_name": "N", "primary_hex": "#206a07", "accent_hex": "#06b6d4",
                      "logo_file_ref": str(LOGO), "icon_file_ref": str(ICON),
                      "support_email": "care@isp.example"}, tagline_supported=True)
    render(source)
    assert source.read_keys
    # tagline is gated by display_fields and is not an a1 field.
    assert source.read_keys - {"tagline"} <= RELEASED_FIELDS


def test_fake_field_set_mirrors_released_brand_profiles_a1():
    # A fixture key outside the released a1 set (e.g. the old favicon_file_ref)
    # fails at construction instead of silently hiding a preview/API mismatch.
    with pytest.raises(AssertionError, match="not in released brand-profiles a1"):
        render(Sources({"display_name": "N", "favicon_file_ref": str(ICON)}))


def test_icon_is_read_from_released_icon_file_ref():
    source = Sources({"display_name": "N", "icon_file_ref": str(ICON)})
    assert f'href="/portal-preview/assets/{ICON}"' in render(source).html


def test_released_a1_field_list_without_tagline_support_never_reads_tagline():
    source = Sources({"display_name": "N", "primary_hex": "#206a07",
                      "accent_hex": "#06b6d4", "logo_file_ref": str(LOGO),
                      "icon_file_ref": str(ICON), "support_email": "care@isp.example"})
    assert source.fields == frozenset(DISPLAY_FIELDS)  # no tagline support
    result = render(source)  # no exception
    assert source.read_keys <= RELEASED_FIELDS
    assert "tagline" not in source.read_keys
    assert "portal-tagline" not in result.html
