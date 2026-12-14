"""HTTP helper with retries for flaky TLS connections."""
import http.client
import ssl
import time
import urllib.error
import urllib.request


def open_url(url, timeout=60, attempts=4, headers=None):
    request_headers = {'User-Agent': 'UBI-Firmware-Repacker'}
    if headers:
        request_headers.update(headers)
    last = None
    for index in range(max(1, attempts)):
        try:
            request = urllib.request.Request(url, headers=request_headers)
            return urllib.request.urlopen(request, timeout=timeout)
        except urllib.error.HTTPError as error:
            last = error
            if error.code < 500:
                raise
        except (urllib.error.URLError, ssl.SSLError, http.client.HTTPException,
                TimeoutError, ConnectionError, OSError) as error:
            last = error
        if index + 1 < attempts:
            time.sleep(min(4, 1 + index))
    raise last
