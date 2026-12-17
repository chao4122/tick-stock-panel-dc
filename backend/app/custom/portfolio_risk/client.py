"""PC connector. The server URL is operator configured, never taken from a browser."""

import os
import threading
from pathlib import Path

import httpx
from fastapi import HTTPException

ROOT = "/api/custom/portfolio-risk"


class CloudClient:
    def __init__(self, directory: Path):
        self.directory = directory
        url = httpx.URL(os.getenv("TSP_CLOUD_URL", "").strip())
        if (
            not url.host
            or url.path != "/"
            or url.userinfo
            or url.query
            or url.fragment
            or (
                url.scheme != "https"
                and not (url.scheme == "http" and url.host in ("127.0.0.1", "localhost", "::1"))
            )
        ):
            raise RuntimeError("请使用云端 HTTPS 根地址，或指向本机的 SSH 转发地址")
        if not os.getenv("TSP_CLOUD_PASSWORD"):
            raise RuntimeError("请设置 TSP_CLOUD_PASSWORD")
        self.http = httpx.Client(base_url=url, timeout=12, trust_env=False, follow_redirects=False)
        self.lock = threading.Lock()

    def close(self):
        if self.http.cookies.get("tf_session"):
            try:
                self.http.post("/api/auth/logout", timeout=3)
            except httpx.HTTPError:
                pass
        self.http.close()

    def call(self, path, method="GET", body=None, headers=None):
        try:
            with self.lock:
                if not self.http.cookies.get("tf_session"):
                    self.login()
                response = self.http.request(method, path, json=body, headers=headers)
                if response.status_code == 401:
                    self.login()
                    response = self.http.request(method, path, json=body, headers=headers)
            if response.status_code in (400, 404, 409, 422, 428):
                detail = response.json().get("detail")
                raise HTTPException(
                    response.status_code,
                    detail if isinstance(detail, str) else "请核对买入日期、整股数量及止损比例",
                )
            response.raise_for_status()
            data = response.json()
            if not isinstance(data, dict):
                raise ValueError
            return data
        except (httpx.HTTPError, ValueError, KeyError, AttributeError):
            raise HTTPException(503, "云端服务暂不可用，请检查连接后刷新。未写入本地。") from None

    def login(self):
        self.http.cookies.clear()
        status = self.http.get("/health")
        status.raise_for_status()
        if status.json().get("storage") != "mysql":
            raise HTTPException(503, "请先升级云端，已暂停本地写入")
        response = self.http.post(
            "/api/auth/login", json={"password": os.environ["TSP_CLOUD_PASSWORD"]}
        )
        if response.status_code in (401, 403, 429):
            raise HTTPException(503, "云端登录失败，请核对凭据或稍后再试")
        response.raise_for_status()
        if not self.http.cookies.get("tf_session"):
            raise ValueError

    def snapshot(self, now):
        data = self.call(ROOT)
        if data.get("storage") != "mysql":
            raise HTTPException(503, "远端尚未升级到共享版")
        data["mode"] = "local"
        return data

    def save(self, request, payload=None, lot_id=None):
        headers = {
            k: request.headers[k]
            for k in ("Idempotency-Key", "X-Lot-Version")
            if k in request.headers
        }
        if lot_id is not None:
            return self.call("/api/lots/" + lot_id, "DELETE", headers=headers)
        return self.call("/api/lots", "POST", payload, headers)

    def load(self):
        return self.snapshot(None)["research"]

    def publish(self, report):
        return self.call(ROOT + "/report", "POST", report.model_dump(mode="json"))["updated"]


def transfer_run(directory, run_id, result=None):
    import json
    from dataclasses import asdict

    client = CloudClient(directory)
    try:
        if result is None:
            return client.call(ROOT + "/runs/" + run_id)["evidence"]
        payload = json.loads(json.dumps(asdict(result), default=str, allow_nan=False))
        saved = client.call(ROOT + "/runs", "POST", payload)
        if saved.get("run_id") != run_id:
            raise ValueError("回测上传校验失败")
    except HTTPException as exc:
        raise OSError("云端回测记录读写失败") from exc
    finally:
        client.close()
