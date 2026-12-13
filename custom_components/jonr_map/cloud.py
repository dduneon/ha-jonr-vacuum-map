"""Xiaomi app cloud client: QR login and map file download.

Written for this house after reading moriceh/jonr-vac (MIT). Everything here is
blocking (requests) and runs in Home Assistant's executor.

The integration's own Xiaomi Home login (OAuth, ha.api.io.mi.com) cannot hand
out map files, so this uses the Mi Home app API (sid=xiaomiio) instead. The
user logs in by scanning a QR code with the Mi Home app; no password is ever
seen or stored. The long-lived passToken renews the session.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import random
import time
from urllib.parse import parse_qs, urlparse

import requests

LOGIN_URL = "https://account.xiaomi.com/pass/serviceLogin?sid=xiaomiio&_json=true"
QR_URL = "https://account.xiaomi.com/longPolling/loginUrl"
TIMEOUT = 15


class CloudError(Exception):
    """The cloud refused or did not answer."""


class AuthError(CloudError):
    """The session is no longer accepted and could not be renewed."""


def _json(text: str) -> dict:
    return json.loads(text.replace("&&&START&&&", ""))


def _rc4(key: bytes, data: bytes) -> bytes:
    """RC4 with the first 1024 key-stream bytes dropped (Xiaomi's variant)."""
    s = list(range(256))
    j = 0
    for i in range(256):
        j = (j + s[i] + key[i % len(key)]) % 256
        s[i], s[j] = s[j], s[i]
    i = j = 0
    out = bytearray()
    for n in range(1024 + len(data)):
        i = (i + 1) % 256
        j = (j + s[i]) % 256
        s[i], s[j] = s[j], s[i]
        if n >= 1024:
            out.append(data[n - 1024] ^ s[(s[i] + s[j]) % 256])
    return bytes(out)


def _signature(url: str, signed_nonce: str, params: dict) -> str:
    parts = ["POST", url.split("com", 1)[1].replace("/app/", "/")]
    parts += [f"{k}={v}" for k, v in params.items()]
    parts.append(signed_nonce)
    return base64.b64encode(hashlib.sha1("&".join(parts).encode()).digest()).decode()


class MiCloud:
    """One Mi Home app session."""

    def __init__(self, session: dict | None = None, server: str = "sg") -> None:
        session = session or {}
        self.server = server
        self.user_id = session.get("user_id")
        self.ssecurity = session.get("ssecurity")
        self.service_token = session.get("service_token")
        self.pass_token = session.get("pass_token")
        self.client_id = session.get("client_id") or "".join(
            random.choice("abcdefghijklmnopqrstuvwxyz") for _ in range(6)
        )
        self._agent = (
            "".join(random.choice("abcdefghijklmnopqrstuvwxyz") for _ in range(18))
            + "-"
            + "".join(random.choice("ABCDE") for _ in range(13))
            + " APP/com.xiaomi.mihome APPV/10.5.201"
        )
        self._http = requests.Session()
        self._lp_url: str | None = None
        for domain in ("mi.com", "xiaomi.com"):
            self._http.cookies.set("sdkVersion", "accountsdk-18.8.15", domain=domain)
            self._http.cookies.set("deviceId", self.client_id, domain=domain)

    @property
    def session(self) -> dict:
        """What the config entry keeps."""
        return {
            "user_id": self.user_id,
            "ssecurity": self.ssecurity,
            "service_token": self.service_token,
            "pass_token": self.pass_token,
            "client_id": self.client_id,
        }

    def _get(self, url: str, **kwargs) -> requests.Response:
        try:
            return self._http.get(url, headers={"User-Agent": self._agent}, timeout=TIMEOUT, **kwargs)
        except requests.RequestException as err:
            raise CloudError(str(err)) from err

    # -- QR login ------------------------------------------------------------

    def qr_begin(self) -> bytes:
        """Start a QR login. Returns Xiaomi's QR image (PNG)."""
        first = _json(self._get(LOGIN_URL).text)
        service_param = parse_qs(urlparse(first.get("location", "")).query).get("serviceParam", [""])[0]
        params = {
            "_qrsize": "480",
            "qs": first.get("qs", "%3Fsid%3Dxiaomiio%26_json%3Dtrue"),
            "bizDeviceType": "",
            "callback": first.get("callback", "https://sts.api.io.mi.com/sts"),
            "_json": "true",
            "theme": "",
            "sid": "xiaomiio",
            "needTheme": "false",
            "showActiveX": "false",
            "serviceParam": service_param,
            "_local": "ko_KR",
            "_sign": first["_sign"],
            "_dc": str(int(time.time() * 1000)),
        }
        answer = _json(self._get(QR_URL, params=params).text)
        self._lp_url = answer["lp"]
        return self._get(answer["qr"]).content

    def qr_wait(self) -> bool:
        """Wait (up to ~25 s) for the scan. True once logged in."""
        try:
            reply = self._http.get(self._lp_url, headers={"User-Agent": self._agent}, timeout=30)
        except requests.RequestException:
            return False
        if reply.status_code != 200:
            return False
        answer = _json(reply.text)
        if answer.get("code") != 0:
            return False
        self.user_id = answer["userId"]
        self.ssecurity = answer["ssecurity"]
        self.pass_token = answer.get("passToken") or self.pass_token
        self.service_token = self._get(answer["location"]).cookies.get("serviceToken")
        if not self.service_token:
            raise CloudError("로그인은 됐지만 serviceToken을 받지 못했습니다")
        return True

    def renew(self) -> None:
        """Get a fresh serviceToken from the passToken, without the user."""
        if not (self.pass_token and self.user_id):
            raise AuthError("저장된 로그인이 없습니다")
        self._http.cookies.set("userId", str(self.user_id), domain="xiaomi.com")
        self._http.cookies.set("passToken", self.pass_token, domain="xiaomi.com")
        answer = _json(self._get(LOGIN_URL).text)
        if "ssecurity" not in answer or not answer.get("location"):
            raise AuthError("샤오미가 로그인 갱신을 거절했습니다")
        self.ssecurity = answer["ssecurity"]
        self.pass_token = answer.get("passToken") or self.pass_token
        token = self._get(answer["location"]).cookies.get("serviceToken")
        if not token:
            raise AuthError("로그인 갱신에서 serviceToken을 받지 못했습니다")
        self.service_token = token

    # -- app API ---------------------------------------------------------------

    def _call_once(self, path: str, data: dict) -> dict | None:
        host = "api.io.mi.com" if self.server == "cn" else f"{self.server}.api.io.mi.com"
        url = f"https://{host}/app{path}"
        nonce = base64.b64encode(os.urandom(8) + int(time.time() / 60).to_bytes(4, "big")).decode()
        signed = base64.b64encode(
            hashlib.sha256(base64.b64decode(self.ssecurity) + base64.b64decode(nonce)).digest()
        ).decode()
        key = base64.b64decode(signed)
        params = {"data": json.dumps(data, separators=(",", ":"))}
        params["rc4_hash__"] = _signature(url, signed, params)
        params = {k: base64.b64encode(_rc4(key, v.encode())).decode() for k, v in params.items()}
        params.update(signature=_signature(url, signed, params), ssecurity=self.ssecurity, _nonce=nonce)
        cookies = {
            "userId": str(self.user_id),
            "serviceToken": str(self.service_token),
            "yetAnotherServiceToken": str(self.service_token),
            "locale": "ko_KR",
            "channel": "MI_APP_STORE",
        }
        headers = {
            "User-Agent": self._agent,
            "Accept-Encoding": "identity",
            "Content-Type": "application/x-www-form-urlencoded",
            "x-xiaomi-protocal-flag-cli": "PROTOCAL-HTTP2",
            "MIOT-ENCRYPT-ALGORITHM": "ENCRYPT-RC4",
        }
        try:
            reply = self._http.post(url, headers=headers, cookies=cookies, params=params, timeout=TIMEOUT)
        except requests.RequestException as err:
            raise CloudError(str(err)) from err
        if reply.status_code in (401, 403):
            return None
        if reply.status_code != 200:
            raise CloudError(f"HTTP {reply.status_code}")
        try:
            return json.loads(_rc4(key, base64.b64decode(reply.text)))
        except ValueError:
            return None  # an unencrypted error page: the session was refused

    def call(self, path: str, data: dict) -> dict:
        """Signed app API call; renews the session once if it was refused."""
        answer = self._call_once(path, data)
        if answer is None or answer.get("code") in (2, 3, 401):
            self.renew()
            answer = self._call_once(path, data)
            if answer is None:
                raise AuthError("샤오미가 요청을 거절했습니다")
        return answer

    def map_file(self, obj_name: str) -> bytes:
        """Download one map file by the name the robot reported."""
        url = None
        last = None
        for endpoint in ("get_interim_file_url_pro", "get_interim_file_url"):
            last = self.call(f"/v2/home/{endpoint}", {"obj_name": obj_name})
            url = (last.get("result") or {}).get("url")
            if url:
                break
        if not url:
            raise CloudError(f"지도 파일 주소를 받지 못했습니다 ({(last or {}).get('code')})")
        reply = self._get(url)
        if reply.status_code != 200:
            raise CloudError(f"지도 파일 다운로드 실패 HTTP {reply.status_code}")
        return reply.content
