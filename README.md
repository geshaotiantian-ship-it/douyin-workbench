# 抖音号 → 主页链接 解析服务

输入**抖音号**（unique_id），返回真实的主页地址 `https://www.douyin.com/user/{sec_uid}`。

## 为什么能这么快

实测（2026-12）：

| 通道 | 结果 | 耗时 |
|---|---|---|
| `iesdouyin.com/web/api/v2/user/info/?unique_id=XXX` | ✅ 精确命中，无需签名/登录 | **~400ms** |
| `douyin.com/aweme/v1/web/discover/search/` | ❌ 需 a_bogus，裸调返回空 body | — |
| `douyin.com/search/XXX?type=user` | ⚠️ 纯前端渲染，无 JS 拿不到数据 | — |
| `iesdouyin` 昵称搜索接口 | ❌ `Url doesn't match` | — |

**关键点**：那个 `iesdouyin` 老接口还活着，而且是**按抖音号精确匹配**的（`rmrb` → `unique_id=rmrb`，`xiaomisu7` → `Xiaomisu7`），
号不存在时返回 `{"status_code":5,"status_msg":"参数不合法"}`。

所以不需要浏览器，不需要逆向签名，`requests` 一行搞定，**400ms 级响应**。

## 用法

### 1. HTTP 接口

```bash
python3 server.py                 # 默认 0.0.0.0:8848
python3 server.py --port 9000
```

| 路由 | 说明 |
|---|---|
| `GET /` | 手机可用的搜索页（输入框 + 结果卡片） |
| `GET /api/resolve?q=抖音号` | JSON 接口 |
| `GET /open?q=抖音号` | 302 直接跳主页 |
| `GET /api/health` | 健康检查 |

```bash
curl "http://127.0.0.1:8848/api/resolve?q=douyin"
```

```json
{
  "ok": true,
  "query": "douyin",
  "backend": "iesdouyin",
  "ms": 435,
  "search_url": "https://www.douyin.com/search/douyin?type=user",
  "results": [{
    "nickname": "抖音小助手",
    "unique_id": "douyin",
    "sec_uid": "MS4wLjABAAAAGA9bHrExvrQmowuVfRZxjG4s07M7EUjf1PlaHRHqdls",
    "url": "https://www.douyin.com/user/MS4wLjABAAAAGA9bHrExvrQmowuVfRZxjG4s07M7EUjf1PlaHRHqdls",
    "avatar": "https://p3.douyinpic.com/...",
    "signature": "",
    "follower_count": 49047000,
    "aweme_count": 1279,
    "verified": "抖音官方账号",
    "match": "unique_id",
    "source": "iesdouyin"
  }]
}
```

号不存在时：`{"ok": false, "results": [], "error": "抖音号不存在；已退化搜索页直链"}`，
同时 `search_url` 仍然给你一个可直接打开的搜索页。

### 2. 命令行

```bash
python3 resolver.py douyin            # 查抖音号
python3 resolver.py douyin --json     # 输出 JSON
python3 resolver.py douyin --open     # 查完直接开浏览器
python3 resolver.py "https://www.douyin.com/user/MS4wLjABAAAA..."   # 传链接也能还原
```

### 3. 作为库调用

```python
from resolver import DouyinResolver

r = DouyinResolver()
try:
    out = r.resolve("douyin")
    print(out["results"][0]["url"])
finally:
    r.close()
```

## 支持哪些输入

| 输入 | 处理方式 | 耗时 |
|---|---|---|
| `douyin`（抖音号） | Route 1 精确查 | ~400ms |
| `82345678901`（数字 ID） | Route 1 | ~200ms |
| `https://www.douyin.com/user/MS4w...` | Route 0 直接还原 | 0ms |
| `MS4wLjABAAAA...`（裸 sec_uid） | Route 0 直接还原 | 0ms |
| 中文昵称 | 需 `--deep`，走浏览器 | 20~60s |

**注意**：昵称搜索在 `iesdouyin` 上没有接口，只能走真实浏览器（`--deep`）。
手机 proot 环境里 Chromium 冷启动很慢，所以默认关闭。抖音号查询完全不需要它。

## 文件

```
resolver.py    解析核心：三级降级 + 精确度校验
server.py      HTTP 服务 + 内嵌网页（只用标准库 http.server）
README.md      本文件
```

依赖：`requests`（必需）、`playwright`（仅 `--deep` 昵称搜索时需要）。

## 几个坑（都已处理）

1. **前缀匹配陷阱**：早期测试 `unique_id=rmrb` 一度返回 "大地之行"，容易被误认为是人民日报。
   代码里会拿返回的 `unique_id` 和输入做等值校验，不等就降级为 `fuzzy`，不当作精确结果。
2. **`status_code:5` 不是错误**，是"这个抖音号不存在"。要跟网络错误区分开。
3. **`follower_count` 经常是 `null`**，真实值在 `mplatform_followers_count`，代码里两个都取。
4. **无 cookie 访问 `douyin.com/user/...` 会命中验证码中间页**（约 6KB 的 HTML）。
   这只影响脚本抓取，真实浏览器打开正常，所以链接本身是有效的。
5. **接口参数名是 `unique_id`**，不是 `sec_uid`（用 `sec_uid=` 会返回 `参数不合法`）。

---

# 工作台版（网页）

`python3 server.py` 后打开 `http://127.0.0.1:8848/`，是一个**累积式**的工作台：

- 查过的记录**一直保留**，新查询往顶部追加，不覆盖旧的
- 一次性粘贴多个抖音号（换行 / 逗号 / 空格分隔），并发 3 个自动逐个查
- 每条右边有 `×`，**查错的（打错号的、不存在的）随时删掉**
- 同一个号重复查询只更新、不重复添加
- 数据存在浏览器 `localStorage`，刷新页面不丢
- 一键导出 CSV（带 BOM，Excel 直接打开不乱码）或 JSON
- 每条可直接「打开主页」或「复制链接」

统计条实时显示 共 N 条 / 成功 / 失败。

## 实测

| 场景 | 结果 |
|---|---|
| `douyin` | 抖音小助手 · 4904.7万粉 · 1279 作品 · 抖音官方账号 · 435ms |
| `rmrb` | 大地之行 · 精确 · 318ms |
| `23456789012`（打错的号） | 「抖音号不存在」· 223ms · 可一键删除 |
| 并发 3 个 | 全部成功，无超时（共享连接池 + 1 次重试） |

## 接口补充

```bash
GET /api/resolve?q=douyin      # 单条
GET /api/resolve?q=xxx&deep=1  # 强制走浏览器昵称搜索（慢，默认关）
GET /open?q=douyin             # 302 直达主页
```

## 目录

```
resolver.py        解析核心（共享 Session、精确度校验、友好错误）
server.py          HTTP 服务（标准库 http.server，无脚手架依赖）
web/index.html     工作台前端（单文件，无构建步骤）
README.md
```
