"""Container readiness check. Does not print environment values or credentials."""
import os
import sys
import urllib.parse
import urllib.request

try:
    host = urllib.parse.urlsplit(os.environ.get('PUBLIC_BASE_URL', '')).netloc
    request = urllib.request.Request('http://127.0.0.1:8080/healthz', headers={'Host': host} if host else {})
    with urllib.request.urlopen(request, timeout=3) as response:
        sys.exit(0 if response.status == 200 else 1)
except Exception:
    sys.exit(1)
