import base64
from datetime import datetime
import json
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from django.conf import settings


class DarajaError(Exception):
    pass


def normalize_phone(value):
    digits = re.sub(r"\D", "", value)
    if digits.startswith("0") and len(digits) == 10:
        digits = "254" + digits[1:]
    elif len(digits) == 9 and digits[0] in "17":
        digits = "254" + digits
    if not re.fullmatch(r"254[17]\d{8}", digits):
        raise ValueError("Enter a valid Kenyan mobile number.")
    return digits


def _base_url():
    if settings.MPESA_ENVIRONMENT == "sandbox":
        return "https://sandbox.safaricom.co.ke"
    if settings.MPESA_ENVIRONMENT == "production":
        return "https://api.safaricom.co.ke"
    raise DarajaError("M-Pesa environment must be sandbox or production.")


def _request_json(url, *, method="GET", headers=None, body=None):
    request = Request(
        url,
        data=None if body is None else json.dumps(body).encode("utf-8"),
        headers=headers or {},
        method=method,
    )
    try:
        with urlopen(request, timeout=15) as result:
            return json.loads(result.read().decode("utf-8"))
    except (HTTPError, URLError, TimeoutError, json.JSONDecodeError) as error:
        raise DarajaError("Could not complete the M-Pesa request.") from error


def _access_token():
    if not settings.MPESA_CONSUMER_KEY or not settings.MPESA_CONSUMER_SECRET:
        raise DarajaError("M-Pesa credentials are not configured.")
    credentials = f"{settings.MPESA_CONSUMER_KEY}:{settings.MPESA_CONSUMER_SECRET}"
    encoded = base64.b64encode(credentials.encode("utf-8")).decode("ascii")
    result = _request_json(
        f"{_base_url()}/oauth/v1/generate?grant_type=client_credentials",
        headers={"Authorization": f"Basic {encoded}"},
    )
    token = result.get("access_token")
    if not token:
        raise DarajaError("M-Pesa did not return an access token.")
    return token


def _callback_url(endpoint):
    base = settings.MPESA_CALLBACK_BASE_URL.strip().rstrip("/")
    token = settings.MPESA_CALLBACK_TOKEN
    if not base.startswith("https://") or not token:
        raise DarajaError("A public HTTPS callback URL and callback token are required.")
    return f"{base}/api/payments/callbacks/{endpoint}/?{urlencode({'token': token})}"


def request_stk_push(*, sale, payment, phone_number):
    required = (
        settings.MPESA_SHORTCODE,
        settings.MPESA_PASSKEY,
    )
    if not all(required):
        raise DarajaError("M-Pesa shortcode and passkey are not configured.")
    phone = normalize_phone(phone_number)
    timestamp = datetime.now(ZoneInfo("Africa/Nairobi")).strftime("%Y%m%d%H%M%S")
    password_source = f"{settings.MPESA_SHORTCODE}{settings.MPESA_PASSKEY}{timestamp}"
    password = base64.b64encode(password_source.encode("utf-8")).decode("ascii")
    payload = {
        "BusinessShortCode": settings.MPESA_SHORTCODE,
        "Password": password,
        "Timestamp": timestamp,
        "TransactionType": getattr(
            settings,
            "MPESA_TRANSACTION_TYPE",
            "CustomerPayBillOnline",
        ),
        "Amount": payment.amount_cents // 100,
        "PartyA": phone,
        "PartyB": settings.MPESA_SHORTCODE,
        "PhoneNumber": phone,
        "CallBackURL": _callback_url("stk"),
        "AccountReference": sale.payment_reference,
        "TransactionDesc": f"Sale {sale.payment_reference}",
    }
    result = _request_json(
        f"{_base_url()}/mpesa/stkpush/v1/processrequest",
        method="POST",
        headers={
            "Authorization": f"Bearer {_access_token()}",
            "Content-Type": "application/json",
        },
        body=payload,
    )
    if str(result.get("ResponseCode")) != "0":
        raise DarajaError("M-Pesa did not accept the STK Push request.")
    return result


def register_c2b_urls(*, shortcode):
    if not shortcode:
        raise DarajaError("A shop M-Pesa shortcode is required.")
    result = _request_json(
        f"{_base_url()}/mpesa/c2b/v1/registerurl",
        method="POST",
        headers={
            "Authorization": f"Bearer {_access_token()}",
            "Content-Type": "application/json",
        },
        body={
            "ShortCode": shortcode,
            "ResponseType": "Completed",
            "ConfirmationURL": _callback_url("c2b/confirmation"),
            "ValidationURL": _callback_url("c2b/validation"),
        },
    )
    if result.get("ResponseDescription") is None and result.get("OriginatorCoversationID") is None:
        raise DarajaError("M-Pesa did not confirm C2B callback registration.")
    return result