import ipaddress
import json
import os
import sys
import time
from typing import NotRequired, TypedDict

import dotenv
import requests

dotenv.load_dotenv(verbose=True)
dotenv.load_dotenv(os.path.join(".", ".env"))

api_endpoint = "https://api.coreserver.jp"
access_request_url = "/v1/tool/ssh_ip_allow"

# Coreserver is a shared server, so keep the retries few and far between.
MAX_ATTEMPTS = 3
RETRY_WAIT_SECONDS = 5 * 60
# (connect, read) in seconds
REQUEST_TIMEOUT = (10, 30)

REQUIRED_ENV = ("CS_USER", "CS_SERVER", "API_KEY")


class RegistrationError(Exception):
    """Coreserver answered, but did not accept the request."""


class ResultJson(TypedDict):
    status_code: int
    message: NotRequired[str]
    error_target: NotRequired[str]
    error_message: NotRequired[str]
    error_code: NotRequired[int]


def date_stamp() -> str:
    import datetime

    t_delta = datetime.timedelta(hours=9)
    JST = datetime.timezone(t_delta, "JST")
    now = datetime.datetime.now(JST)
    return now.strftime("%Y/%m/%d %H:%M:%S")


def log(file_name: str, message: str) -> None:
    with open(file_name, "a", encoding="utf8") as fp:
        fp.write(f"[{date_stamp()}] {message}\n")


def log_error(message: str) -> None:
    print(message, file=sys.stderr)
    log("err.log", message)


def get_own_ip() -> str:
    response = requests.get("https://api.ipify.org", timeout=REQUEST_TIMEOUT)
    response.raise_for_status()
    # Raises ValueError if we got anything other than an IP address.
    return str(ipaddress.ip_address(response.text.strip()))


def register_ip() -> None:
    body = {
        "account": os.environ["CS_USER"],
        "server_name": os.environ["CS_SERVER"],
        "api_secret_key": os.environ["API_KEY"],
        "param[addr]": get_own_ip(),
    }

    response = requests.post(
        api_endpoint + access_request_url,
        data=body,
        timeout=REQUEST_TIMEOUT,
    )
    response.raise_for_status()

    # WTF: Coreserver's HTTP status code is always 200,
    #      but the actual status code is within the JSON.
    result: ResultJson = response.json()
    if not isinstance(result, dict) or result.get("status_code") != 200:
        # Pick the fields by name so that nothing unexpected gets logged.
        fields = ResultJson.__annotations__
        detail = (
            {k: result[k] for k in fields if k in result}
            if isinstance(result, dict)
            else type(result).__name__
        )
        raise RegistrationError(json.dumps(detail, ensure_ascii=False))


def notify_monitor(succeeded: bool) -> None:
    """Report the result to the monitor, which alerts on failure or silence."""
    url = os.environ.get("HEALTHCHECK_URL", "").strip().rstrip("/")
    if not url:
        print("HEALTHCHECK_URL is not set; nobody gets alerted.", file=sys.stderr)
        return

    try:
        response = requests.get(
            url if succeeded else url + "/fail", timeout=REQUEST_TIMEOUT
        )
        response.raise_for_status()
        # The monitor answers 200 even for an unknown URL; the body tells.
        if response.text.strip() != "OK":
            raise ValueError("unexpected answer")
    except (requests.RequestException, ValueError) as e:
        # Leave the message out, as it can contain the URL, which is a secret.
        log_error(f"Could not report to the monitor: {type(e).__name__}")


def register_with_retries() -> bool:
    missing = [name for name in REQUIRED_ENV if not os.environ.get(name)]
    if missing:
        log_error(f"Missing settings in .env: {', '.join(missing)}")
        return False

    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            register_ip()
        # requests' own errors (including broken JSON) are RequestException;
        # ValueError means that we could not get a valid IP address.
        except (requests.RequestException, RegistrationError, ValueError) as e:
            log_error(
                f"Attempt {attempt}/{MAX_ATTEMPTS} failure: " f"{type(e).__name__}: {e}"
            )
            if attempt < MAX_ATTEMPTS:
                time.sleep(RETRY_WAIT_SECONDS)
        else:
            log("run.log", "Successfully sent API request for SSH permission")
            return True

    return False


def main() -> int:
    succeeded = False
    try:
        succeeded = register_with_retries()
    finally:
        # Also reached on an unexpected crash.
        notify_monitor(succeeded)
    return 0 if succeeded else 1


if __name__ == "__main__":
    exit(main())
