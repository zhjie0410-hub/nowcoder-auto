"""牛客网招聘 API 客户端（只用标准库 urllib，不需要浏览器）。

已实测的接口（2026-12）：
  POST /np-api/u/job/square-search        岗位搜索（表单）
  GET  /np-api/u/resume/job-resume        投递弹窗里的简历列表（需要登录）
  POST /np-api/u/resume-deliver/deliver   投递（表单，需要登录）
"""
from __future__ import annotations

import json
import os
import time
import urllib.parse
import urllib.request
from pathlib import Path

BASE = "https://www.nowcoder.com"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


class NowcoderError(RuntimeError):
    pass


class LoginRequired(NowcoderError):
    pass


def load_cookies(value: str | None = None, path: str | Path | None = None) -> list[dict]:
    """从环境变量 NOWCODER_COOKIES（JSON 字符串/文件路径）或 --cookies 文件读取 Cookie。"""
    raw = (value or os.environ.get("NOWCODER_COOKIES", "")).strip()
    if not raw and path:
        raw = str(path)
    if not raw:
        raise NowcoderError("缺少 Cookie：请设置环境变量 NOWCODER_COOKIES，或传入 --cookies 文件")
    if raw.startswith("[") or raw.startswith("{"):
        data = json.loads(raw)
    else:
        p = Path(raw)
        if not p.exists():
            raise NowcoderError(f"Cookie 文件不存在: {p}")
        data = json.loads(p.read_text(encoding="utf-8"))
    if isinstance(data, dict):
        data = data.get("cookies") or data.get("items") or []
    if not isinstance(data, list) or not data:
        raise NowcoderError("Cookie 格式不对：需要 Playwright/Chrome 的 cookies 数组")
    return data


class Client:
    def __init__(self, cookies: list[dict]):
        self.cookies = cookies
        self.cookie = "; ".join(
            f"{c.get('name')}={c.get('value')}"
            for c in cookies
            if "nowcoder.com" in (c.get("domain") or "").lower() and c.get("name")
        )
        if not self.cookie:
            raise NowcoderError("Cookie 里没有 nowcoder.com 的条目")
        # 不走系统代理（Windows 上的科学上网代理经常会把脚本请求带偏）
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _headers(self, referer: str, form: bool = False) -> dict:
        h = {
            "User-Agent": UA,
            "Cookie": self.cookie,
            "Referer": referer,
            "Origin": BASE,
            "Accept": "application/json, text/plain, */*",
            "X-Requested-With": "XMLHttpRequest",
        }
        if form:
            h["Content-Type"] = "application/x-www-form-urlencoded"
        return h

    def _json(self, req: urllib.request.Request) -> dict:
        try:
            with self.opener.open(req, timeout=40) as resp:
                txt = resp.read().decode("utf-8", "ignore")
        except Exception as exc:  # noqa: BLE001
            raise NowcoderError(f"请求失败: {type(exc).__name__}: {exc}") from exc
        try:
            data = json.loads(txt)
        except Exception as exc:  # noqa: BLE001
            raise NowcoderError(f"响应不是 JSON: {txt[:160]}") from exc
        code = data.get("code")
        msg = str(data.get("msg") or "")
        if code in (401, 40121) or "需要登录" in msg or "请先登录" in msg:
            raise LoginRequired(f"牛客登录态失效: {msg or code}")
        return data

    def search(self, query: str, page: int = 1, page_size: int = 50, city: str = "全国") -> dict:
        fields = {
            "requestFrom": "1",
            "page": str(page),
            "pageSize": str(page_size),
            "pageSource": "5001",
            "query": query,
            "jobCity": city,
            "recruitType": "2",  # 2 = 实习
        }
        url = f"{BASE}/np-api/u/job/square-search?_={int(time.time() * 1000)}"
        req = urllib.request.Request(
            url,
            data=urllib.parse.urlencode(fields).encode(),
            headers=self._headers(f"{BASE}/jobs/intern/center", form=True),
            method="POST",
        )
        return self._json(req)

    def job_resumes(self) -> dict:
        url = f"{BASE}/np-api/u/resume/job-resume?_={int(time.time() * 1000)}"
        req = urllib.request.Request(url, headers=self._headers(f"{BASE}/jobs/intern/center"))
        return self._json(req)

    def deliver(self, job_id: str | int, city: str, resume_id: str | int) -> dict:
        ext = json.dumps(
            {"livePlace": "", "jobId": int(job_id), "quickestEntryType": 1},
            ensure_ascii=False,
            separators=(",", ":"),
        )
        fields = {
            "resumeId": str(resume_id),
            "clientSystem": "1",
            "channel": "",
            "activityId": "0",
            "recordField": "1",
            "intentionCity": city,
            "paramResumeStrExt": '{"customMenuList":[]}',
            "deliverType": "1",
            "deliverStrExt": ext,
            "selfDeliverInfo": "{}",
            "originResumeId": str(resume_id),
            "campusput": "",
        }
        url = f"{BASE}/np-api/u/resume-deliver/deliver?_={int(time.time() * 1000)}"
        req = urllib.request.Request(
            url,
            data=urllib.parse.urlencode(fields).encode(),
            headers=self._headers(f"{BASE}/jobs/detail/{job_id}", form=True),
            method="POST",
        )
        return self._json(req)
