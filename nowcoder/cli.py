"""牛客网自动投递 CLI。

用法：
  python -m nowcoder --cookies path/to/cookies.json collect
  python -m nowcoder --cookies path/to/cookies.json apply --dry-run
  python -m nowcoder --cookies path/to/cookies.json apply --limit 5
  python -m nowcoder --cookies path/to/cookies.json check
"""
from __future__ import annotations

import argparse
import json
import random
import sqlite3
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .api import Client, LoginRequired, NowcoderError, load_cookies

ROOT = Path(__file__).resolve().parent.parent
BJ = timezone(timedelta(hours=8))

SKILL_POINTS = [
    ("sql", 8), ("python", 6), ("ab实验", 8), ("ab测试", 8), ("a/b", 8),
    ("指标体系", 8), ("归因", 6), ("可视化", 5), ("tableau", 5), ("hive", 4),
    ("excel", 4), ("lightgbm", 5), ("机器学习", 5), ("统计分析", 4), ("异动", 4),
    ("用户分层", 4), ("实验设计", 6), ("psm", 4), ("did", 4), ("uplift", 8),
    ("cuped", 6),
]


def now_bj() -> datetime:
    return datetime.now(timezone.utc).astimezone(BJ)


def now_str() -> str:
    return now_bj().strftime("%Y-%m-%dT%H:%M:%S")


def today_str() -> str:
    return now_bj().strftime("%Y-%m-%d")


def ms_to_date(ms) -> str:
    try:
        return datetime.fromtimestamp(int(ms) / 1000, tz=BJ).strftime("%Y-%m-%d")
    except Exception:  # noqa: BLE001
        return ""


def days_since(ymd: str) -> int:
    try:
        d = datetime.strptime(ymd, "%Y-%m-%d").date()
        return (now_bj().date() - d).days
    except Exception:  # noqa: BLE001
        return -1


def load_config(path: str | Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def init_db(path: str | Path) -> sqlite3.Connection:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path))
    con.row_factory = sqlite3.Row
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS jobs (
            job_id TEXT PRIMARY KEY,
            title TEXT, company TEXT, city TEXT, salary TEXT,
            direction TEXT, publish_time TEXT, url TEXT,
            score REAL DEFAULT 0, verdict TEXT DEFAULT '', reasons TEXT DEFAULT '',
            description TEXT DEFAULT '', requirement TEXT DEFAULT '',
            deliver_id INTEGER DEFAULT 0, deliver_end INTEGER DEFAULT 0,
            first_seen TEXT, updated_at TEXT, has_applied INTEGER DEFAULT 0
        )
        """
    )
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS applications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            job_id TEXT, company TEXT, title TEXT,
            status TEXT, note TEXT, created_at TEXT
        )
        """
    )
    con.commit()
    return con


def _parse_ext(ext) -> tuple[str, str]:
    if isinstance(ext, dict):
        data = ext
    else:
        try:
            data = json.loads(ext or "{}")
        except Exception:  # noqa: BLE001
            data = {}
    if not isinstance(data, dict):
        data = {}
    return str(data.get("infos") or ""), str(data.get("requirements") or "")


def _salary(dd: dict) -> str:
    show = dd.get("salaryShow")
    if isinstance(show, str) and show.strip():
        return show.strip()
    lo, hi = dd.get("salaryMin"), dd.get("salaryMax")
    try:
        lo_i, hi_i = int(lo), int(hi)
    except Exception:  # noqa: BLE001
        return "薪资面议"
    if lo_i <= 0 and hi_i >= 9999999:
        return "薪资面议"
    if lo_i > 0 and hi_i > 0:
        return f"{lo_i}-{hi_i}元/天"
    if lo_i > 0:
        return f"{lo_i}元/天起"
    return "薪资面议"


def _upsert_job(con: sqlite3.Connection, job: dict) -> None:
    exists = con.execute("SELECT 1 FROM jobs WHERE job_id=?", (job["job_id"],)).fetchone()
    if exists:
        con.execute(
            """
            UPDATE jobs SET title=?, company=?, city=?, salary=?, direction=?, publish_time=?,
                url=?, description=?, requirement=?, deliver_id=?, deliver_end=?, updated_at=?
            WHERE job_id=?
            """,
            (
                job["title"], job["company"], job["city"], job["salary"], job["direction"],
                job["publish_time"], job["url"], job["description"], job["requirement"],
                job["deliver_id"], job["deliver_end"], job["updated_at"], job["job_id"],
            ),
        )
    else:
        con.execute(
            """
            INSERT INTO jobs (job_id, title, company, city, salary, direction, publish_time,
                url, description, requirement, deliver_id, deliver_end, first_seen, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                job["job_id"], job["title"], job["company"], job["city"], job["salary"],
                job["direction"], job["publish_time"], job["url"], job["description"],
                job["requirement"], job["deliver_id"], job["deliver_end"],
                job["updated_at"], job["updated_at"],
            ),
        )


def collect(client: Client, con: sqlite3.Connection, cfg: dict, pages: int | None = None,
            only: list[str] | None = None) -> None:
    s = cfg["search"]
    m = cfg["match"]
    keywords = list(s["keywords"])
    excludes = list(s.get("exclude_title_words") or [])
    page_size = int(s.get("page_size", 50))
    max_pages = int(pages or s.get("max_pages", 5))
    city = str(s.get("city", "全国"))
    delay_lo, delay_hi = float(s.get("delay_min", 0.6)), float(s.get("delay_max", 1.2))

    companies = s["companies"]
    if only:
        companies = [c for c in companies if any(o in c["name"] or c["name"] in o for o in only)]

    for ci, co in enumerate(companies, 1):
        q = co["query"]
        terms = [t.lower() for t in co.get("match") or [co["name"]]]
        total = matched = kept = new = 0
        page = 1
        while page <= max_pages:
            try:
                resp = client.search(q, page=page, page_size=page_size, city=city)
            except NowcoderError as exc:
                print(f"  ! [{co['name']}] 第 {page} 页失败: {exc}")
                break
            data = resp.get("data") or {}
            rows = data.get("datas") or []
            if page == 1:
                total = int(data.get("totalCount") or 0)
            for item in rows:
                dd = item.get("data") or {}
                comp = str((dd.get("recommendInternCompany") or {}).get("companyName") or "").strip()
                if not comp:
                    for ident in ((dd.get("user") or {}).get("identity") or []):
                        comp = str(ident.get("companyName") or "").strip()
                        if comp:
                            break
                if not comp or not any(t in comp.lower() for t in terms):
                    continue
                matched += 1
                title = str(dd.get("jobName") or "").strip()
                if not title:
                    continue
                direction = next((k for k in keywords if k in title), "")
                if not direction:
                    continue
                if any(w in title for w in excludes):
                    continue
                job_id = str(dd.get("id") or "")
                if not job_id:
                    continue
                desc, req = _parse_ext(dd.get("ext"))
                cities = dd.get("jobCityList") or []
                job_city = "/".join(str(c) for c in cities if c) or str(dd.get("jobCity") or "").strip()
                pub = ms_to_date(dd.get("refreshTime") or dd.get("updateTime") or dd.get("createTime"))
                job = {
                    "job_id": job_id,
                    "title": title,
                    "company": comp,
                    "city": job_city,
                    "salary": _salary(dd),
                    "direction": direction,
                    "publish_time": pub,
                    "url": f"https://www.nowcoder.com/jobs/detail/{job_id}",
                    "description": desc[:4000],
                    "requirement": req[:4000],
                    "deliver_id": int(dd.get("deliverId") or 0),
                    "deliver_end": int(dd.get("deliverEnd") or 0),
                    "updated_at": now_str(),
                }
                existed = con.execute("SELECT 1 FROM jobs WHERE job_id=?", (job_id,)).fetchone()
                _upsert_job(con, job)
                kept += 1
                if not existed:
                    new += 1
            if not rows or (total and page * page_size >= total):
                break
            page += 1
            time.sleep(random.uniform(delay_lo, delay_hi))
        con.commit()
        print(f"[{ci:>2}/{len(companies)}] {co['name']:<8} 搜索 {total:>4} | 公司匹配 {matched:>3} | 方向保留 {kept:>3} | 新增 {new}")
        time.sleep(random.uniform(delay_lo, delay_hi))


def _score(job: sqlite3.Row, cfg: dict) -> tuple[float, list[str]]:
    title = job["title"] or ""
    blob = (title + " " + (job["description"] or "") + " " + (job["requirement"] or "")).lower()
    reasons: list[str] = []
    total = 60.0
    if job["direction"]:
        total += 20
        reasons.append(f"标题命中方向「{job['direction']}」")
    for word, pts in SKILL_POINTS:
        if word in blob:
            total += pts
            reasons.append(f"{word}+{pts}")
    city = job["city"] or ""
    pref = cfg["match"].get("city_preference") or []
    if any(c in city for c in pref[:4]):
        total += 6
        reasons.append("一线城市+6")
    elif any(c in city for c in pref):
        total += 3
        reasons.append("目标城市+3")
    days = days_since(job["publish_time"] or "")
    if 0 <= days <= 7:
        total += 8
        reasons.append("近7天+8")
    elif 0 <= days <= 30:
        total += 4
        reasons.append("近30天+4")
    total += 6
    reasons.append("重点公司+6")
    return round(total, 1), reasons


def finalize(con: sqlite3.Connection, cfg: dict) -> None:
    m = cfg["match"]
    exc = [x.lower() for x in (m.get("exclude_companies") or [])]
    threshold = float(m.get("score_threshold", 80))
    dedupe = bool(m.get("dedupe_title", False))
    now_ms = int(time.time() * 1000)
    rows = con.execute("SELECT * FROM jobs").fetchall()

    # 先算分
    scores: dict[str, tuple[float, list[str]]] = {}
    for r in rows:
        scores[r["job_id"]] = _score(r, cfg)

    groups: dict[tuple[str, str], list[sqlite3.Row]] = {}
    if dedupe:
        for r in rows:
            if any(x in (r["company"] or "").lower() for x in exc):
                continue
            if r["deliver_end"] and int(r["deliver_end"]) < now_ms:
                continue
            groups.setdefault((r["company"], r["title"]), []).append(r)

    keep: set[str] = set()
    pref = m.get("city_preference") or []
    for _, items in groups.items():
        def rank(r: sqlite3.Row):
            city = r["city"] or ""
            ci = next((i for i, c in enumerate(pref) if c in city), len(pref))
            return (scores[r["job_id"]][0], -ci, r["publish_time"] or "")
        keep.add(max(items, key=rank)["job_id"])

    for r in rows:
        jid = r["job_id"]
        score, why = scores[jid]
        verdict = "推荐"
        reasons = list(why)
        comp_low = (r["company"] or "").lower()
        if any(x in comp_low for x in exc):
            verdict = "跳过"
            reasons.append("公司在排除名单")
        elif r["deliver_end"] and int(r["deliver_end"]) < now_ms:
            verdict = "跳过"
            reasons.append("投递已截止")
        elif dedupe and jid not in keep:
            verdict = "跳过"
            reasons.append("同角色多城市，保留最优城市")
        elif score < threshold:
            verdict = "跳过"
            reasons.append(f"分数低于阈值 {threshold:g}")
        if r["has_applied"]:
            reasons.append("已投递")
        con.execute(
            "UPDATE jobs SET score=?, verdict=?, reasons=? WHERE job_id=?",
            (score, verdict, "；".join(reasons), jid),
        )
    con.commit()


def find_resume(client: Client, cfg: dict) -> dict:
    """只选附件简历（例如「张浩杰-28届-实习六个月.pdf」），绝不回退到在线简历。"""
    resp = client.job_resumes()
    items = resp.get("data") or []
    if not isinstance(items, list) or not items:
        raise NowcoderError("牛客没有返回简历列表，可能登录态失效")
    want = str(cfg.get("apply", {}).get("resume_name") or "").strip()
    attachments = [r for r in items if r.get("attachment") == 1 or r.get("attachment") is True]
    if want:
        hits = [r for r in attachments if want in str(r.get("resumeName") or "")]
        if not hits:
            names = "、".join(str(r.get("resumeName") or "") for r in items)
            raise NowcoderError(
                f"没有找到附件简历「{want}」；不会改用在线简历。当前简历列表：{names}"
            )
        return max(hits, key=lambda r: int(r.get("updateTime") or 0))
    if not attachments:
        names = "、".join(str(r.get("resumeName") or "") for r in items)
        raise NowcoderError(f"没有可用的附件简历（不会使用在线简历）；当前简历列表：{names}")
    return max(attachments, key=lambda r: int(r.get("updateTime") or 0))


def cmd_check(client: Client, con: sqlite3.Connection, cfg: dict) -> int:
    resp = client.job_resumes()
    items = resp.get("data") or []
    print(f"登录正常，简历 {len(items)} 份：")
    for r in items:
        kind = "附件" if (r.get("attachment") == 1) else "在线"
        print(f"  - id={r.get('id')} | {r.get('resumeName')} | {kind} | default={r.get('defaultResume')} | update={ms_to_date(r.get('updateTime'))}")
    chosen = find_resume(client, cfg)
    print(f"将使用：id={chosen.get('id')} | {chosen.get('resumeName')}")
    total = con.execute("SELECT count(*) FROM jobs").fetchone()[0]
    sent = con.execute("SELECT count(*) FROM applications WHERE status='sent'").fetchone()[0]
    today = con.execute(
        "SELECT count(*) FROM applications WHERE status='sent' AND substr(created_at,1,10)=?", (today_str(),)
    ).fetchone()[0]
    print(f"岗位库 {total} 条 | 累计成功 {sent} | 今日成功 {today}")
    return 0


def cmd_collect(client: Client, con: sqlite3.Connection, cfg: dict, args) -> int:
    collect(client, con, cfg, pages=args.pages, only=args.company)
    finalize(con, cfg)
    total = con.execute("SELECT count(*) FROM jobs").fetchone()[0]
    rec = con.execute("SELECT count(*) FROM jobs WHERE verdict='推荐' AND has_applied=0").fetchone()[0]
    print(f"\n采集完成：岗位库 {total} 条 | 当前可投（推荐未投）{rec} 条")
    for r in con.execute(
        "SELECT company, count(*) c FROM jobs WHERE verdict='推荐' AND has_applied=0 GROUP BY company ORDER BY c DESC"
    ):
        print(f"  {r['company']}: {r['c']}")
    return 0


def cmd_apply(client: Client, con: sqlite3.Connection, cfg: dict, args) -> int:
    a = cfg.get("apply", {})
    limit = int(args.limit if args.limit is not None else a.get("max_per_run", 5))
    max_per_day = int(a.get("max_per_day", 20))
    min_score = float(args.min_score if args.min_score is not None else cfg["match"].get("score_threshold", 80))
    today = today_str()
    done_today = con.execute(
        "SELECT count(*) FROM applications WHERE status='sent' AND substr(created_at,1,10)=?", (today,)
    ).fetchone()[0]
    remaining_today = max(0, max_per_day - done_today)
    limit = min(limit, remaining_today)
    rows = con.execute(
        """
        SELECT j.* FROM jobs j
        WHERE j.verdict='推荐' AND j.has_applied=0 AND j.score>=?
          AND NOT EXISTS (
            SELECT 1 FROM applications ap WHERE ap.job_id=j.job_id AND ap.status='sent'
          )
        ORDER BY j.score DESC, j.publish_time DESC, j.job_id
        """,
        (min_score,),
    ).fetchall()
    print(f"候选 {len(rows)} 个 | 本次上限 {limit}（今日已投 {done_today}/{max_per_day}）")
    if limit <= 0:
        print("今日已达上限或上限为 0，停止。")
        return 0
    if not rows:
        print("没有符合条件的待投岗位。")
        return 0

    chosen = find_resume(client, cfg)
    resume_id = chosen.get("id")
    if not (chosen.get("attachment") == 1 or chosen.get("attachment") is True):
        print("❌ 选中的不是附件简历，停止投递（不会使用在线简历）")
        return 3
    print(f"使用简历（附件）：{chosen.get('resumeName')} (id={resume_id})")

    sent = already = failed = 0
    for idx, r in enumerate(rows, 1):
        if sent + already >= limit:
            break
        city = (r["city"] or "").split("/")[0].split("·")[0].strip()
        if not city:
            city = "北京"
        print(f"\n[{idx}/{len(rows)}] {r['score']:5.1f} 分 | {r['company']} | {r['title']} | {r['city']} | {r['salary']}")
        print(f"  链接：{r['url']}")
        print(f"  理由：{r['reasons']}")
        if args.dry_run:
            print("  试运行：不投递")
            continue
        try:
            resp = client.deliver(r["job_id"], city, resume_id)
        except LoginRequired as exc:
            print(f"  ! 登录失效：{exc}")
            return 2
        except NowcoderError as exc:
            failed += 1
            note = f"{type(exc).__name__}: {exc}"
            con.execute(
                "INSERT INTO applications (job_id, company, title, status, note, created_at) VALUES (?,?,?,?,?,?)",
                (r["job_id"], r["company"], r["title"], "failed", note[:500], now_str()),
            )
            con.commit()
            print(f"  ! 投递异常：{note[:160]}")
            time.sleep(2)
            continue
        if resp.get("code") == 0:
            status = "sent"
            already_flag = bool(resp.get("alreadyDelivered"))
            if already_flag:
                already += 1
                note = f"已投递过：{resp.get('submittedResumeName', '')}"
                print(f"  结果：已经投递过（{resp.get('submittedResumeName', '')}）")
            else:
                sent += 1
                note = f"投递成功 deliverId={resp.get('data')}；简历={resp.get('submittedResumeName', '')}"
                print(f"  结果：投递成功（{resp.get('submittedResumeName', '')}）")
            con.execute(
                "INSERT INTO applications (job_id, company, title, status, note, created_at) VALUES (?,?,?,?,?,?)",
                (r["job_id"], r["company"], r["title"], "sent", note[:500], now_str()),
            )
            con.execute("UPDATE jobs SET has_applied=1 WHERE job_id=?", (r["job_id"],))
            con.commit()
        else:
            msg = str(resp.get("msg") or resp.get("message") or "")
            if any(k in msg for k in ("已投递", "已经投递", "重复", "无需重复", "请勿重复")):
                already += 1
                status = "sent"
                note = f"已投递过：{msg}"
                con.execute(
                    "INSERT INTO applications (job_id, company, title, status, note, created_at) VALUES (?,?,?,?,?,?)",
                    (r["job_id"], r["company"], r["title"], "sent", note[:500], now_str()),
                )
                con.execute("UPDATE jobs SET has_applied=1 WHERE job_id=?", (r["job_id"],))
                con.commit()
                print(f"  结果：{note}")
            else:
                failed += 1
                con.execute(
                    "INSERT INTO applications (job_id, company, title, status, note, created_at) VALUES (?,?,?,?,?,?)",
                    (r["job_id"], r["company"], r["title"], "failed", msg[:500], now_str()),
                )
                con.commit()
                print(f"  失败：{msg[:200]}")
        time.sleep(random.uniform(2.0, 4.0))

    total_sent = con.execute("SELECT count(*) FROM applications WHERE status='sent'").fetchone()[0]
    print(f"\n本次结果：成功 {sent} 份，已投过 {already} 份，失败 {failed} 份。")
    print(f"累计投递成功：{total_sent} 份 | 今日 {done_today + sent + already} 份")
    return 0


def cmd_report(con: sqlite3.Connection, cfg: dict) -> int:
    print("== 牛客自动投递 · 数据库概览 ==")
    for r in con.execute("SELECT verdict, count(*) c FROM jobs GROUP BY verdict ORDER BY c DESC"):
        print(f"  {r['verdict'] or '(空)'}: {r['c']}")
    print("== 最近成功投递 ==")
    for r in con.execute(
        "SELECT created_at, company, title FROM applications WHERE status='sent' ORDER BY id DESC LIMIT 10"
    ):
        print(f"  {r['created_at']} | {r['company']} | {r['title']}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="nowcoder")
    ap.add_argument("--db", default=str(ROOT / "data" / "jobs.db"), help="SQLite 路径")
    ap.add_argument("--config", default=str(ROOT / "config.json"), help="配置文件")
    ap.add_argument("--cookies", default="", help="Cookie JSON 文件（或设置 NOWCODER_COOKIES）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_check = sub.add_parser("check", help="检查登录态与简历")
    p_check.set_defaults(func=lambda c, con, cfg, a: cmd_check(c, con, cfg))

    p_col = sub.add_parser("collect", help="采集岗位并打分")
    p_col.add_argument("--pages", type=int, default=None, help="每个公司最多翻几页")
    p_col.add_argument("--company", action="append", help="只采集指定公司（可重复）")
    p_col.set_defaults(func=cmd_collect)

    p_apply = sub.add_parser("apply", help="投递候选岗位")
    p_apply.add_argument("--limit", type=int, default=None, help="本次最多投几份")
    p_apply.add_argument("--min-score", type=float, default=None)
    p_apply.add_argument("--dry-run", action="store_true", help="只列出候选，不投递")
    p_apply.set_defaults(func=cmd_apply)

    p_rep = sub.add_parser("report", help="打印数据库概览")
    p_rep.set_defaults(func=lambda c, con, cfg, a: cmd_report(con, cfg))

    args = ap.parse_args(argv)
    cfg = load_config(args.config)
    con = init_db(args.db)
    cookies = load_cookies(path=args.cookies or None)
    client = Client(cookies)
    try:
        return int(args.func(client, con, cfg, args) or 0)
    except LoginRequired as exc:
        print(f"❌ {exc}")
        return 2
    except NowcoderError as exc:
        print(f"❌ {exc}")
        return 1
    finally:
        con.close()


if __name__ == "__main__":
    raise SystemExit(main())
