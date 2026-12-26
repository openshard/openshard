"""Opening a URL with a credential attached."""
from __future__ import annotations

import urllib.request
from typing import Any


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        return None


def open_without_redirects(request: urllib.request.Request, *, timeout: float) -> Any:
    """``urlopen`` that never follows a redirect: it raises ``HTTPError`` for a 3xx answer.

    urllib repeats the request's headers, the Authorization header included, at
    whatever host a redirect names, and that host's 200 is not the answer asked for.
    """
    return urllib.request.build_opener(_NoRedirect).open(request, timeout=timeout)  # noqa: S310 - callers validate
