import os

# Tests run over plain http with Host "testserver". Production
# defaults (Secure cookie on non-loopback hosts, Host allowlist in
# local mode) are opted out of explicitly here.
os.environ.setdefault("COOKIE_SECURE", "0")
os.environ.setdefault("ALLOWED_HOSTS", "testserver,localhost,127.0.0.1")
