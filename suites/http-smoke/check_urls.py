"""Request each URL in HOTEL_SMOKE_URLS (separated by spaces) and fail on any error status."""

import os
import sys
import urllib.error
import urllib.request

OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def main():
    urls = os.environ.get("HOTEL_SMOKE_URLS", "").split()
    if not urls:
        print('No URLs to check. In hotel.toml, give this suite: env = { HOTEL_SMOKE_URLS = "http://localhost:3000/" }')
        return 2
    failures = 0
    for url in urls:
        try:
            with OPENER.open(url, timeout=15) as response:
                print(f"ok    {response.status}  {url}")
        except urllib.error.HTTPError as error:
            failures += 1
            print(f"FAIL  {error.code}  {url}")
        except (OSError, ValueError) as error:
            failures += 1
            print(f"FAIL  no response  {url}  ({error})")
    print(f"{len(urls) - failures} of {len(urls)} URLs answered successfully")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
