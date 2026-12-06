#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
抖音号 -> 主页链接 解析核心  v2

实测结论（2026-12 验证）
------------------------
1. https://www.iesdouyin.com/web/api/v2/user/info/?unique_id=XXX  **仍然可用**
   - 按抖音号【精确】命中（rmrb -> unique_id=rmrb，xiaomisu7 -> Xiaomisu7）
   - 号不存在返回 {"status_code":5,"status_msg":"参数不合法"}
   - 无需 a_bogus 签名、无需登录、响应 < 1s
   - 这是主力通道

2. www.douyin.com/aweme/v1/web/discover/search/  需要 a_bogus 签名
   - 裸调返回 200 但 body 为空
   - 只能靠真实浏览器上下文借签名，慢（手机 proot 下 20~60s）
   - 仅在需要按【昵称】搜索时使用

3. iesdouyin 上没有可用的昵称搜索接口（均 Url doesn't match）

所以三级降级：
    Route 0  输入本身就是 sec_uid / 主页链接   -> 直接还原
    Route 1  iesdouyin 精确查抖音号           -> < 1s，主力
    Route 2  真实浏览器搜昵称（可选，慢）      -> deep=True 才走
    Route 3  搜索页直链                        -> 永远有结果
"""
from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import dataclass, asdict
from typing import Any, Dict, List, Optional
from urllib.parse import quote

import requests

SEC_RE = re.compile(r"(MS4wLjABAAAA[\w\-]{10,})")
HREF_RE = re.compile(r"/user/(MS4wLjABAAAA[\w\-]{10,})")
NUMERIC_ID_RE = re.compile(r"^\d{4,}$")
ASCII_ID_RE = re.compile(r"^[A-Za-z0-9_.\-]{2,30}$")

UA_PC = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
API_URL = "https://www.iesdouyin.com/web/api/v2/user/info/?unique_id={}"

LAUNCH_ARGS = [
    "--no-sandbox", "--disable-setuid-sandbox", "--disable-dev-shm-usage",
    "--disable-gpu", "--disable-blink-features=AutomationControlled",
    "--no-first-run", "--lang=zh-CN",
]


@dataclass
class UserHit:
    nickname: str = ""
    unique_id: str = ""
    sec_uid: str = ""
    url: str = ""
    avatar: str = ""
    signature: str = ""
    follower_count: int = 0
    following_count: int = 0
    aweme_count: int = 0
    verified: str = ""
    match: str = "fuzzy"      # direct / unique_id / short_id / exact / fuzzy
    source: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def build_search_url(keyword: str, mode: str = "user") -> str:
    q = quote(keyword, safe="")
    return (f"https://www.douyin.com/search/{q}?type=user"
            if mode == "user" else f"https://www.douyin.com/search/{q}")


def home_url(sec_uid: str) -> str:
    return f"https://www.douyin.com/user/{sec_uid}"


def _int(v: Any) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


def _pick_avatar(info: Dict[str, Any]) -> str:
    for key in ("avatar_thumb", "avatar_medium", "avatar_larger"):
        urls = (info.get(key) or {}).get("url_list") or []
        if urls:
            return urls[0]
    return ""


def _hit_from_info(info: Dict[str, Any], match: str, source: str) -> Optional[UserHit]:
    sec = (info.get("sec_uid") or "").strip()
    if not sec.startswith("MS4w"):
        return None
    return UserHit(
        nickname=(info.get("nickname") or "").strip(),
        unique_id=(info.get("unique_id") or "").strip(),
        sec_uid=sec,
        url=home_url(sec),
        avatar=_pick_avatar(info),
        signature=(info.get("signature") or "").strip(),
        follower_count=_int(info.get("follower_count")
                            or info.get("mplatform_followers_count")),
        following_count=_int(info.get("following_count")),
        aweme_count=_int(info.get("aweme_count")),
        verified=(info.get("custom_verify") or info.get("enterprise_verify_reason") or "").strip(),
        match=match,
        source=source,
    )


# ---------------------------------------------------------------- Route 1
_SESSION = None
_SESSION_LOCK = threading.Lock()


def _session() -> requests.Session:
    """共享 Session：复用连接池，批量查询时不再每次 TCP+TLS 握手。"""
    global _SESSION
    if _SESSION is not None:
        return _SESSION
    with _SESSION_LOCK:
        if _SESSION is None:
            sess = requests.Session()
            sess.headers.update({
                "User-Agent": UA_PC,
                "Referer": "https://www.iesdouyin.com/",
                "Accept": "application/json, text/plain, */*",
                "Accept-Language": "zh-CN,zh;q=0.9",
                "Connection": "keep-alive",
            })
            ad = requests.adapters.HTTPAdapter(
                pool_connections=8, pool_maxsize=16, max_retries=0)
            sess.mount("https://", ad)
            sess.mount("http://", ad)
            _SESSION = sess
    return _SESSION


def _friendly_error(exc: Exception) -> str:
    name = type(exc).__name__
    text = str(exc)
    if "Timeout" in name or "timeout" in text.lower():
        return "网络超时，请重试"
    if "Connection" in name or "Connection" in text:
        return "连接失败，检查网络后重试"
    if "JSON" in name:
        return "接口返回异常（可能被限流），稍后重试"
    return f"请求失败（{name}）"


def lookup_by_douyin_id(keyword: str, timeout: float = 8.0,
                        retries: int = 1) -> Dict[str, Any]:
    """iesdouyin 精确查抖音号。返回 {status, hit, msg}"""
    kw = keyword.strip().lstrip("@")
    if not kw:
        return {"status": -1, "hit": None, "msg": "empty"}

    url = API_URL.format(quote(kw, safe=""))
    last = ""
    for attempt in range(retries + 1):
        try:
            r = _session().get(url, timeout=timeout)
            data = r.json()
            break
        except Exception as exc:  # noqa: BLE001
            last = _friendly_error(exc)
            if attempt < retries:
                time.sleep(0.4)
                continue
            return {"status": -2, "hit": None, "msg": last,
                    "soft": last.startswith("网络") or last.startswith("连接")}
    else:  # pragma: no cover
        return {"status": -2, "hit": None, "msg": last or "unknown"}

    if data.get("status_code") != 0:
        return {"status": data.get("status_code", -3), "hit": None,
                "msg": data.get("status_msg", "not found")}

    info = data.get("user_info") or {}
    uid = (info.get("unique_id") or "")
    # 精确度校验：接口虽是精确命中，仍再确认一次，避免前缀匹配给出别人的主页
    if uid and uid.lower() != kw.lower():
        hit = _hit_from_info(info, "fuzzy", "iesdouyin")
        return {"status": 0, "hit": hit, "msg": f"unique_id 实际为 {uid}"}

    match = "unique_id" if uid else ("short_id" if kw.isdigit() else "unique_id")
    hit = _hit_from_info(info, match, "iesdouyin")
    return {"status": 0, "hit": hit, "msg": ""}


# ---------------------------------------------------------------- Route 2
def _walk_user_infos(node: Any, out: List[Dict[str, Any]], depth: int = 0):
    if depth > 12 or node is None:
        return
    if isinstance(node, dict):
        if "sec_uid" in node and ("nickname" in node or "unique_id" in node):
            out.append(node)
        for v in node.values():
            _walk_user_infos(v, out, depth + 1)
    elif isinstance(node, list):
        for v in node:
            _walk_user_infos(v, out, depth + 1)


class BrowserSearcher:
    """只在需要按昵称搜索时启动的慢通道。"""

    def __init__(self, headless: bool = True, timeout: float = 25.0):
        self.headless = headless
        self.timeout = timeout
        self._lock = threading.Lock()
        self._pw = self._browser = self._ctx = None

    def _ctx_or_none(self):
        from playwright.sync_api import sync_playwright
        try:
            self._ctx.cookies()
            return self._ctx
        except Exception:
            self._kill()
        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.launch(headless=self.headless, args=LAUNCH_ARGS)
        self._ctx = self._browser.new_context(
            user_agent=UA_PC, locale="zh-CN",
            viewport={"width": 1440, "height": 900}, timezone_id="Asia/Shanghai",
        )
        self._ctx.add_init_script(
            "Object.defineProperty(navigator,'webdriver',{get:()=>undefined});"
            "window.chrome={runtime:{}};"
        )
        return self._ctx

    def _kill(self):
        for o in (self._ctx, self._browser):
            try:
                o and o.close()
            except Exception:
                pass
        try:
            self._pw and self._pw.stop()
        except Exception:
            pass
        self._pw = self._browser = self._ctx = None

    def close(self):
        with self._lock:
            self._kill()

    def search_user(self, keyword: str, scrolls: int = 3) -> List[UserHit]:
        with self._lock:
            try:
                return self._do_search(keyword, scrolls)
            except Exception:
                self._kill()
                return []

    def _do_search(self, keyword: str, scrolls: int) -> List[UserHit]:
        ctx = self._ctx_or_none()
        page = ctx.new_page()
        page.set_default_timeout(12000)
        page.set_default_navigation_timeout(self.timeout * 1000)
        payloads: List[Any] = []

        def on_resp(resp):
            if "search" not in resp.url:
                return
            try:
                if "json" in (resp.headers.get("content-type") or ""):
                    payloads.append(resp.json())
            except Exception:
                pass

        page.on("response", on_resp)
        try:
            page.goto(build_search_url(keyword, "user"),
                      wait_until="domcontentloaded", timeout=self.timeout * 1000)
            page.wait_for_timeout(2000)
            for _ in range(scrolls):
                page.mouse.wheel(0, 1800)
                page.wait_for_timeout(1300)
            hrefs = page.eval_on_selector_all(
                'a[href*="/user/"]',
                "els => [...new Set(els.map(e => e.getAttribute('href')))]") or []
        finally:
            try:
                page.close()
            except Exception:
                pass

        hits: List[UserHit] = []
        infos: List[Dict[str, Any]] = []
        for p in payloads:
            _walk_user_infos(p, infos)
        for info in infos:
            h = _hit_from_info(info, "fuzzy", "browser")
            if h:
                hits.append(h)

        seen = {h.sec_uid for h in hits}
        for href in hrefs:
            m = HREF_RE.search(href or "")
            if m and m.group(1) not in seen:
                seen.add(m.group(1))
                hits.append(UserHit(sec_uid=m.group(1), url=home_url(m.group(1)),
                                    match="fuzzy", source="browser-dom"))

        kw = keyword.strip().lower()
        for h in hits:
            if h.unique_id and h.unique_id.lower() == kw:
                h.match = "unique_id"
            elif h.nickname.lower() == kw:
                h.match = "exact"
        return hits


# ---------------------------------------------------------------- 门面
def _sort_hits(hits: List[UserHit]) -> List[UserHit]:
    order = {"direct": 0, "unique_id": 1, "short_id": 2, "exact": 3, "fuzzy": 4}
    dedup: Dict[str, UserHit] = {}
    for h in hits:
        cur = dedup.get(h.sec_uid)
        if cur is None or order.get(h.match, 9) < order.get(cur.match, 9):
            dedup[h.sec_uid] = h
    return sorted(dedup.values(),
                  key=lambda h: (order.get(h.match, 9), -h.follower_count))


class DouyinResolver:
    def __init__(self, headless: bool = True, timeout: float = 25.0):
        self.browser = BrowserSearcher(headless=headless, timeout=timeout)

    def close(self):
        self.browser.close()

    def resolve(self, keyword: str, mode: str = "user", deep: bool = False) -> Dict[str, Any]:
        kw = (keyword or "").strip()
        started = time.time()
        out: Dict[str, Any] = {
            "ok": False, "query": kw, "mode": mode,
            "search_url": build_search_url(kw, mode),
            "results": [], "backend": "", "error": "", "ms": 0,
        }
        if not kw:
            out["error"] = "keyword 为空"
            return out

        def finish(hits: List[UserHit], backend: str, err: str = ""):
            hits = _sort_hits(hits)
            out["results"] = [h.to_dict() for h in hits]
            out["backend"] = backend
            out["ok"] = bool(hits)
            out["error"] = err if not hits else ""
            out["ms"] = int((time.time() - started) * 1000)
            return out

        # Route 0：输入本身就是 sec_uid / 主页链接
        m = SEC_RE.search(kw)
        if m:
            sec = m.group(1)
            return finish([UserHit(sec_uid=sec, url=home_url(sec),
                                   match="direct", source="input")], "direct-secuid")

        # Route 1：精确查抖音号（秒回）
        r1 = lookup_by_douyin_id(kw)
        if r1["status"] == 0 and r1["hit"]:
            out_hit = r1["hit"]
            if out_hit.match == "fuzzy":
                # 不是精确命中，不当作结果直接返回
                pass
            else:
                return finish([out_hit], "iesdouyin")

        # Route 2：昵称搜索（慢，需显式开启或输入不像抖音号）
        # 只有显式 deep=True 才启动浏览器（手机 proot 下很慢，默认关闭）
        want_deep = deep
        if want_deep and mode in ("user", "all"):
            hits = self.browser.search_user(kw)
            if hits:
                return finish(hits, "browser")
            if r1.get("hit"):
                return finish([r1["hit"]], "iesdouyin-fuzzy",
                              f"仅模糊命中（{r1['msg']}）")
            return finish([], "browser", "浏览器也未搜到用户")

        # Route 3：直链兜底
        if r1.get("soft"):
            msg = r1["msg"]                       # 网络类问题，可重试
        elif r1["status"] == 5:
            msg = "抖音号不存在"                   # 接口明确说没有这个号
        else:
            msg = r1.get("msg") or "未解析到用户"
        return finish([], "iesdouyin", msg)


# ---------------------------------------------------------------- CLI
def _main():
    import argparse
    ap = argparse.ArgumentParser(description="抖音号 -> 主页链接")
    ap.add_argument("keyword", nargs="?", help="抖音号 / 昵称 / sec_uid / 主页链接")
    ap.add_argument("--mode", default="user", choices=["user", "all"])
    ap.add_argument("--deep", action="store_true", help="强制走浏览器昵称搜索")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--open", action="store_true")
    ap.add_argument("--headed", action="store_true")
    args = ap.parse_args()

    kw = args.keyword or input("请输入抖音号: ").strip()
    r = DouyinResolver(headless=not args.headed)
    try:
        out = r.resolve(kw, args.mode, deep=args.deep)
    finally:
        r.close()

    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        print(f"查询 {out['query']}  后端 {out['backend']}  {out['ms']}ms")
        if out["results"]:
            for i, h in enumerate(out["results"][:10], 1):
                tag = {"unique_id": " ★精确", "exact": " ★昵称精确",
                       "direct": " ★直给"}.get(h.get("match", ""), "")
                print(f"{i:>2}. {h.get('nickname') or '(未知)'}{tag}")
                print(f"    抖音号 {h.get('unique_id') or '-'}  粉丝 {h.get('follower_count') or 0}"
                      f"  作品 {h.get('aweme_count') or 0}")
                if h.get("verified"):
                    print(f"    认证 {h['verified']}")
                print(f"    {h.get('url')}")
        else:
            print(f"未解析到用户：{out['error']}")
            print(f"搜索页兜底：{out['search_url']}")

    if args.open and out["results"]:
        import webbrowser
        webbrowser.open(out["results"][0]["url"])
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(_main())
