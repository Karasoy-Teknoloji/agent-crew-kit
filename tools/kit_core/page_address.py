"""page_address: which site an address belongs to, and whether two addresses are one page. Nothing is opened or looked up."""
import contextlib
import urllib.parse

DEFAULT_PORT = {"http": 80, "https": 443}


def origin(url):
    """The origin of an http(s) address as a browser writes it (scheme://host[:port]: lower case, without the default port, an international name as
    punycode), None for anything else. An address a browser reports has this form already; one that was asked for is brought to it here."""
    try:
        u = urllib.parse.urlsplit(str(url or ""))
        scheme, host, port = u.scheme.lower(), u.hostname, u.port
    except ValueError:
        return None
    if scheme not in DEFAULT_PORT or not host:
        return None
    with contextlib.suppress(UnicodeError):
        host = host.encode("idna").decode("ascii")
    if ":" in host:
        host = f"[{host}]"
    return f"{scheme}://{host}" + (f":{port}" if port and port != DEFAULT_PORT[scheme] else "")


def same_page(a, b):
    """Are two addresses one page (scheme and host in any case, an empty path is "/")? What has no origin is no page."""
    def parts(url):
        p = urllib.parse.urlsplit(url or "")
        return origin(url), p.path or "/", p.query, p.fragment
    return bool(origin(a)) and parts(a) == parts(b)
