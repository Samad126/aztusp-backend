import copy
import json
from http.cookiejar import CookieJar

from requests.cookies import RequestsCookieJar, create_cookie


def dump_cookies(jar: RequestsCookieJar) -> str:
    return json.dumps(
        [
            {k: getattr(c, k) for k in ("name", "value", "domain", "path", "secure", "expires")}
            for c in jar
        ]
    )


def load_cookies(jar: RequestsCookieJar, data: str) -> None:
    for item in json.loads(data):
        jar.set_cookie(create_cookie(**item))


def share_cookies_across_subdomains(jar: CookieJar, base_domain: str) -> None:
    """Rewrite cookies scoped to one subdomain (e.g. login.example.com) so they
    are scoped to .example.com and get sent to every subdomain of the base domain.

    Cookies set without a Domain attribute are host-only, so the cookie jar would
    never send them to dashboard.example.com after logging in on login.example.com.
    """
    shared_domain = "." + base_domain
    for cookie in list(jar):
        bare_domain = cookie.domain.lstrip(".")
        if bare_domain != base_domain and not bare_domain.endswith("." + base_domain):
            continue
        if cookie.domain == shared_domain:
            continue

        jar.clear(cookie.domain, cookie.path, cookie.name)
        shared = copy.copy(cookie)
        shared.domain = shared_domain
        shared.domain_specified = True
        shared.domain_initial_dot = True
        jar.set_cookie(shared)
