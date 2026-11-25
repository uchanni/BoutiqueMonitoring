"""Record the HTTP stage and outcome of the existing loopback demo order."""
import argparse
from http.cookiejar import CookieJar
import json
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import build_opener, HTTPCookieProcessor

from run_e1 import ROOT, now

sys.path.insert(0, str(ROOT))
from deploy.normal_order import place_order


def attempt(port):
    client = build_opener(HTTPCookieProcessor(CookieJar()))
    requests = []
    def observed(url, *args, **kwargs):
        entry = {"path": urlsplit(url).path, "start": now()}
        requests.append(entry)
        try:
            response = client.open(url, *args, **kwargs)
        except HTTPError as error:
            entry.update(result="http_error", http_status=error.code)
            raise
        except (TimeoutError, URLError, OSError) as error:
            reason = getattr(error, "reason", error)
            entry["result"] = "client_timeout" if isinstance(reason, TimeoutError) else "transport_error"
            raise
        else:
            entry.update(result="response", http_status=response.status)
            return response
        finally:
            entry["response_or_error_at"] = now()

    record = {"start": now(), "requests": requests}
    try:
        receipt = place_order(port, observed)
    except (HTTPError, URLError, OSError, SystemExit) as error:
        record.update(ok=False, exception_type=type(error).__name__, detail=str(error))
        if isinstance(error, TimeoutError) and requests:
            requests[-1]["result"] = "client_timeout"
    else:
        record.update(ok=True, receipt=receipt)
    record["end"] = now()
    return record


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    result = attempt(parser.parse_args().port)
    print(json.dumps(result))
    sys.exit(0 if result["ok"] else 1)
