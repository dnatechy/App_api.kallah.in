"""Dairy DEV shop pages. Nothing on a public route reads a private address or phone."""

import base64
import json
import re
import secrets
import string
from urllib.parse import urlsplit

from flask import request, render_template_string, make_response
from pymysql import IntegrityError
from .store import (
    CORE,
    SCOPE,
    authorize,
    encode,
    label,
    number,
    one,
    require,
    transaction,
    Problem,
)

BASE = "https://api.kallah.in/dev/api/v1/Dairy/m/"
ALPHABET = string.ascii_lowercase + string.digits
CUSTOM = re.compile(r"[a-z0-9](?:[a-z0-9]|-(?!-)){1,46}[a-z0-9]")
RANDOM = re.compile(r"[a-z0-9]{16}")


def ensure(c, scope):
    row = one(
        c,
        f"""SELECT public_slug,display_name FROM {CORE}branches
        WHERE {SCOPE} AND business_type='dairy' AND archived_at IS NULL FOR UPDATE""",
        scope,
    )
    require(row, "STORE_NOT_FOUND", 404)
    if row["public_slug"]:
        return row["public_slug"]
    for _ in range(10):
        slug = "".join(secrets.choice(ALPHABET) for _ in range(16))
        if slug.isdigit() or slug.isalpha():
            continue
        try:
            c.execute(
                f"""UPDATE {CORE}branches SET public_slug=%s, public_profile=%s,
                published_at=UTC_TIMESTAMP(6) WHERE {SCOPE} AND public_slug IS NULL""",
                (
                    slug,
                    encode(dict(name=row["display_name"], version=1, products=[])),
                    *scope,
                ),
            )
            return slug
        except IntegrityError as e:
            if e.args[0] != 1062:
                raise
    raise Problem("LINK_BUSY", 503)


def text_field(b, k, n):
    v = b.get(k, "")
    require(
        isinstance(v, str)
        and len(v) <= n
        and all(ch.isprintable() or ch in "\u200c\u200d" for ch in v),
        "CHECK_FIELDS",
    )
    return v.strip()


def safe_link(b, key, hosts=()):
    v = text_field(b, key, 350)
    if not v:
        return ""
    try:
        u = urlsplit(v)
        valid = (
            u.scheme == "https"
            and u.hostname
            and not u.username
            and not u.password
            and u.port in (443, None)
            and re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", u.hostname)
            and not re.search(r'[\s\\<>"\x00-\x1f]', v)
            and (not hosts or u.hostname in hosts)
        )
    except ValueError:
        valid = False
    require(valid, "CHECK_LINK")
    return v


def jpeg(encoded):
    if encoded == "":
        return ""
    require(isinstance(encoded, str) and len(encoded) <= 205000, "CHECK_PHOTO")
    try:
        data = base64.b64decode(encoded, validate=True)
        assert_jpg = data.startswith(b"\xff\xd8") and data.endswith(b"\xff\xd9")
        require(assert_jpg and len(data) <= 153600, "CHECK_PHOTO")
        # Accept a bounded, baseline JPEG re-encoded by Android without EXIF/GPS.
        i = 2
        frame = False
        while i + 4 < len(data) and data[i] == 255:
            marker = data[i + 1]
            size = int.from_bytes(data[i + 2 : i + 4], "big")
            require(
                2 <= size <= len(data) - i - 2
                and marker in (0xE0, 0xDB, 0xC0, 0xC4, 0xDD, 0xDA),
                "CHECK_PHOTO",
            )
            if marker == 0xC0:
                require(
                    size >= 8
                    and not frame
                    and all(
                        0 < int.from_bytes(data[j : j + 2], "big") <= 960
                        for j in (i + 5, i + 7)
                    ),
                    "CHECK_PHOTO",
                )
                frame = True
            if marker == 0xDA and frame and i + size + 4 < len(data):
                return encoded
            i += size + 2
    except ValueError:
        pass
    raise Problem("CHECK_PHOTO")


def details(b):
    whatsapp = text_field(b, "whatsapp", 10)
    require(not whatsapp or re.fullmatch("[6-9][0-9]{9}", whatsapp), "CHECK_WHATSAPP")
    items = b.get("products", [])
    require(isinstance(items, list) and len(items) <= 50, "PRODUCT_LIMIT")
    products = []
    for item in items:
        require(isinstance(item, dict))
        products.append(
            dict(
                name=label(item.get("name"), 100),
                unit=label(item.get("unit"), 20),
                paise=number(item.get("paise"), 0, 100000000),
            )
        )
    return dict(
        name=label(b.get("name"), 180),
        tagline=text_field(b, "tagline", 150),
        area=text_field(b, "area", 140),
        whatsapp=whatsapp,
        website=safe_link(b, "website"),
        maps=safe_link(
            b,
            "maps",
            (
                "maps.app.goo.gl",
                "goo.gl",
                "www.google.com",
                "maps.google.com",
                "maps.google.co.in",
                "www.google.co.in",
            ),
        ),
        instagram=safe_link(b, "instagram", ("instagram.com", "www.instagram.com")),
        photo=jpeg(b.get("photo", "")),
        products=products,
    )


def owner(save=False):
    b = request.get_json()
    require(isinstance(b, dict))
    try:
        with transaction() as c:
            u = authorize(c, request.headers.get("Authorization", ""), write=True)
            scope = u["scope"]
            row = one(
                c,
                f"""SELECT b.public_slug,b.public_profile,b.published_at,d.plan_code
              FROM {CORE}branches b JOIN {CORE}device_licences d USING(tenant_uid,branch_uid)
              WHERE b.tenant_uid=%s AND b.branch_uid=%s AND d.licence_uid=%s AND d.active_flag=1
              AND d.app_code='dairy' AND b.business_type='dairy' FOR UPDATE""",
                (*scope, u["licence_uid"]),
            )
            require(row, "STORE_NOT_FOUND", 404)
            if not row["public_slug"]:
                ensure(c, scope)
                row = one(
                    c,
                    f"""SELECT public_slug,public_profile,published_at,%s AS plan_code
                      FROM {CORE}branches WHERE {SCOPE}""",
                    (row["plan_code"], *scope),
                )
            p = json.loads(row["public_profile"] or "{}")
            slug = row["public_slug"]
            published = row["published_at"] is not None
            paid = row["plan_code"] == "monthly"
            version = p.get("version", 0)
            if save:
                require(b.get("version") == version, "REFRESH_PAGE", 409)
                requested = text_field(b, "slug", 48).lower()
                if requested != slug:
                    require(paid, "PAID_LINK_ONLY", 403)
                    require(
                        CUSTOM.fullmatch(requested) and not RANDOM.fullmatch(requested),
                        "CHECK_SLUG",
                    )
                    slug = requested
                published = b.get("published")
                require(type(published) is bool)
                p = details(b)
                p["version"] = version + 1
                c.execute(
                    f"""UPDATE {CORE}branches SET public_slug=%s,public_profile=%s,
                    published_at=IF(%s,UTC_TIMESTAMP(6),NULL) WHERE {SCOPE}""",
                    (slug, encode(p), published, *scope),
                )
            return dict(
                p, slug=slug, published=published, can_customize=paid, url=BASE + slug
            )
    except IntegrityError as e:
        if e.args[0] == 1062:
            raise Problem("LINK_TAKEN", 409) from None
        raise


def public(slug):
    if not CUSTOM.fullmatch(slug):
        return None
    with transaction() as c:
        row = one(
            c,
            f"""SELECT b.public_profile,b.public_slug,d.plan_code FROM {CORE}branches b
              JOIN {CORE}tenants t USING(tenant_uid)
              JOIN {CORE}device_licences d USING(tenant_uid,branch_uid)
              JOIN {CORE}principals p ON p.principal_uid=d.principal_uid
              JOIN {CORE}branch_memberships m ON m.tenant_uid=b.tenant_uid AND m.branch_uid=b.branch_uid
                AND m.principal_uid=d.principal_uid
              WHERE b.public_slug=%s AND b.published_at<=UTC_TIMESTAMP(6) AND b.business_type='dairy'
                AND b.archived_at IS NULL AND t.archived_at IS NULL AND d.app_code='dairy'
                AND d.active_flag=1 AND d.starts_at<=UTC_TIMESTAMP(6) AND d.expires_at>UTC_TIMESTAMP(6)
                AND d.plan_code IN ('dev_trial','monthly') AND m.role_code='owner'
                AND m.revoked_at IS NULL AND p.disabled_at IS NULL LIMIT 1""",
            (slug,),
        )
    if not row or (row["plan_code"] != "monthly" and not RANDOM.fullmatch(slug)):
        return None
    data = json.loads(row["public_profile"] or "{}")
    if not data.get("name"):
        return None
    return dict(details(data), slug=slug, business_name=data["name"])


def page(slug):
    data = public(slug)
    result = make_response(render_template_string(HTML, s=data), 200 if data else 404)
    result.headers["Content-Security-Policy"] = (
        "default-src 'none'; img-src data:; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    )
    result.headers["Referrer-Policy"] = "no-referrer"
    result.headers["X-Robots-Tag"] = "noindex, nofollow, noarchive"
    return result


def register(app, prefix):
    app.add_url_rule(prefix + "/storefront/read", "shop_load", owner, methods=["POST"])
    app.add_url_rule(
        prefix + "/storefront/save", "shop_save", lambda: owner(True), methods=["POST"]
    )
    app.add_url_rule(prefix + "/m/<slug>", "shop_page", page)

    @app.get(prefix + "/portal/m/<slug>")
    def public_json(slug):
        data = public(slug)
        require(data, "STORE_NOT_FOUND", 404)
        return data


HTML = """<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{{ s.name if s else 'Page unavailable' }} · KALLAH Dairy</title>
<style>
*{box-sizing:border-box}body{margin:0;padding:clamp(12px,4vw,40px);font:16px/1.55 system-ui,sans-serif;color:#143a35;background:#f7f5ef}
main{max-width:720px;margin:auto;overflow-wrap:anywhere}header,footer,article,nav{display:flex;align-items:center;justify-content:space-between;gap:12px}header{padding:0 6px 20px;font-size:15px}
header strong{letter-spacing:.04em}header span,footer{font-size:13px;color:#526b63}
section{border-radius:26px;background:#fff;overflow:hidden;box-shadow:0 8px 28px #164c3710}
img,svg{display:block;width:100%;aspect-ratio:3/1;object-fit:cover}img{aspect-ratio:16/8;object-fit:contain;background:#103e38}
div{padding:clamp(20px,5vw,36px)}h1,h2,p{margin:0}h1{font-size:clamp(28px,6vw,43px);line-height:1.2;letter-spacing:-.025em}
p{margin-top:10px;color:#48625c}small{display:inline-block;margin-top:12px;border-radius:12px;padding:5px 12px;background:#e5f6ec;color:#155445}
nav{flex-wrap:wrap;justify-content:flex-start;margin-top:22px}a{display:inline-block;background:#e1efe9;color:#12473d;text-decoration:none;padding:12px 17px;border-radius:15px;font-weight:600}a:first-child{background:#086355;color:white}
h2{font-size:20px;padding:26px 4px 10px}article{padding:18px 20px;border-bottom:1px solid #ecf1ef}article strong{flex-shrink:0}footer{padding:24px 4px}
</style><main><header><strong>KALLAH Dairy</strong><span>Local dairy</span></header>
{% if s %}<section>{% if s.photo %}<img alt="{{ s.name }}" src="data:image/jpeg;base64,{{ s.photo }}">{% else %}
<svg viewBox="0 0 720 240" aria-hidden="true"><path fill="#073f41" d="M0 0h720v240H0z"/><circle cx="510" cy="116" r="69" fill="#ffce67"/>
<path fill="#76cf9c" d="M0 210Q180 185 362 137T720 108V240H0Z"/><path fill="#2f977b" d="M0 138Q172 108 410 179T720 169V240H0Z"/>
<path fill="#115d55" d="M0 202Q240 260 480 182T720 150V240H0Z"/>
<g fill="#fff8e7"><path d="M300 89h52v30q0 6 14 18t9 32v43q0 10-10 10h-78q-10 0-10-10v-50q0-17 13-27t10-17z"/><rect x="296" y="74" width="60" height="18" fill="#ff986a" rx="5"/><circle cx="326" cy="174" r="23" fill="#0e5950"/><path d="M326 158q-20 23 0 28q20-5 0-28"/></g></svg>{% endif %}
<div><h1>{{ s.name }}</h1>{% if s.tagline %}<p>{{ s.tagline }}</p>{% endif %}
{% if s.area %}<small>Serving {{ s.area }}</small>{% endif %}
{% if s.whatsapp or s.maps or s.instagram or s.website %}<nav>
{% if s.whatsapp %}<a href="https://wa.me/91{{ s.whatsapp }}">WhatsApp</a>{% endif %}
{% for link,title in [(s.maps,'Directions'),(s.instagram,'Instagram'),(s.website,'Website')] %}{% if link %}<a href="{{ link }}" rel="noreferrer nofollow">{{ title }}</a>{% endif %}{% endfor %}
</nav>{% endif %}</div></section>
{% if s.products %}<h2>Our products</h2><section>{% for item in s.products %}
<article><b>{{ item.name }}</b><strong>₹{{ '%.2f'|format(item.paise / 100) }} / {{ item.unit }}</strong></article>{% endfor %}</section>{% endif %}
{% else %}<section><div><h1>Page unavailable</h1><p>Please contact the dairy directly.</p></div></section>{% endif %}
<footer>Powered by KALLAH Dairy</footer></main></html>"""
