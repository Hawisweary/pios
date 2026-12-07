#!/usr/bin/env python3
"""PIOS CLI — Phase 0.

Facts live in git-tracked text (events/*.jsonl, proposals/*.jsonl, vault/*.md).
pios.db is a derived index and can always be rebuilt (Constitution Article 9).

Usage:
  pios.py init                      create pios.db from schema.sql
  pios.py log KIND [options]        append an event (JSONL + db)
  pios.py events [--days N]         list recent events
  pios.py rebuild                   drop db, rebuild from JSONL + vault
"""
import argparse
import json
import re
import sqlite3
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "pios.db"


def now_iso():
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def connect():
    con = sqlite3.connect(DB)
    con.execute("PRAGMA journal_mode=WAL")
    return con


def init_db(con):
    con.executescript((ROOT / "schema.sql").read_text())
    con.commit()


def event_shard(ts: str) -> Path:
    d = datetime.fromisoformat(ts)
    p = ROOT / "vault" / "events" / f"{d.year}" / f"{d.month:02d}.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def insert_event(con, ev):
    con.execute(
        "INSERT OR REPLACE INTO events (id, ts, kind, source, entity_ids, depth, payload)"
        " VALUES (?,?,?,?,?,?,?)",
        (ev["id"], ev["ts"], ev["kind"], ev["source"],
         json.dumps(ev.get("entity_ids", []), ensure_ascii=False),
         ev.get("depth"),
         json.dumps(ev.get("payload", {}), ensure_ascii=False)),
    )


def append_event(ev):
    # 记录时刻（prop-20261207-002）：ts 是事情发生的时间，logged_at 是记下的时间，
    # 二者之差区分"当天记"与"事后补录"。只加在新事件上，旧事件不回填（Article 1）。
    ev.setdefault("payload", {}).setdefault("logged_at", now_iso())
    with event_shard(ev["ts"]).open("a") as f:
        f.write(json.dumps(ev, ensure_ascii=False) + "\n")
    con = connect()
    init_db(con)
    insert_event(con, ev)
    con.commit()
    print(f"logged {ev['kind']} {ev['id'][:8]} @ {ev['ts']}")


def cmd_log(args):
    append_event({
        "id": str(uuid.uuid4()),
        "ts": args.ts or now_iso(),
        "kind": args.kind,
        "source": args.source,
        "entity_ids": args.entity or [],
        "depth": args.depth,
        "payload": json.loads(args.payload),
    })


SAY_KINDS = "lecture|exercise|paper_read|project|teaching|quiz|journal|milestone"

SAY_PROMPT = """你是 PIOS 的学习事件解析器。把一句自然语言的学习记录解析成 JSON。
只输出一个 JSON 对象，不要输出任何其他文字、解释或 markdown 代码块。

字段：
- kind: {kinds} 之一（看课/泛读=lecture, 做题/lab=exercise, 精读+笔记=paper_read,
  写完项目=project, 教别人/写blog=teaching, 测验=quiz, 感想/日记=journal）
- entity_ids: 字符串数组，这件事关于哪些知识点/课程/项目。
  优先从下面的已有实体中精确选取；没有匹配的就新建，格式 "concept:english-kebab-slug"
- depth: 整数 1-5 或 null。1=听过/看过 2=读懂并总结 3=动手用过/做题 4=从零实现 5=教过别人。
  原文没有依据就填 null，不要猜高。
- date: 原文提到非今天的日期（如"昨天"、"周一"）则输出 "YYYY-MM-DD"，否则 null。今天是 {today}。
- note: 一句话保留原文关键信息。

已有实体：
{known}

记录原文：{text}"""


def cmd_say(args):
    import subprocess

    con = connect()
    init_db(con)
    known = [f"{r[0]} ({r[1]})" for r in con.execute("SELECT id, name FROM entities")]
    prompt = SAY_PROMPT.format(
        kinds=SAY_KINDS,
        today=datetime.now().strftime("%Y-%m-%d %A"),
        known="\n".join(known) or "(暂无)",
        text=args.text,
    )
    r = subprocess.run(
        ["claude", "-p", prompt, "--model", args.model],
        capture_output=True, text=True, timeout=180,
    )
    raw = r.stdout.strip()
    if raw.startswith("```"):
        raw = re.sub(r"\A```[a-z]*\n|\n```\Z", "", raw)
    try:
        parsed = json.loads(raw)
    except (json.JSONDecodeError, ValueError):
        print(f"解析失败，模型输出：\n{raw or r.stderr}", file=sys.stderr)
        return 1

    ts = now_iso()
    if parsed.get("date"):
        local_tz = datetime.now().astimezone().tzinfo
        ts = datetime.fromisoformat(parsed["date"] + "T12:00:00").replace(tzinfo=local_tz).isoformat(timespec="seconds")
    ev = {
        "id": str(uuid.uuid4()),
        "ts": ts,
        "kind": parsed.get("kind", "journal"),
        "source": "say",
        "entity_ids": parsed.get("entity_ids", []),
        "depth": parsed.get("depth"),
        "payload": {"note": parsed.get("note", ""), "raw": args.text},
    }

    depth = f"depth {ev['depth']}" if ev["depth"] else "depth ?"
    print(f"\n  {ev['ts']}")
    print(f"  {ev['kind']}  [{depth}]  {', '.join(ev['entity_ids']) or '(无实体)'}")
    print(f"  {ev['payload']['note']}\n")

    if args.dry_run:
        print("(dry-run，未写入)")
        return
    if not args.yes:
        ans = input("写入事件流? [y/N] ").strip().lower()
        if ans not in ("y", "yes"):
            print("已取消")
            return
    append_event(ev)


def cmd_events(args):
    con = connect()
    init_db(con)
    since = (datetime.now(timezone.utc) - timedelta(days=args.days)).isoformat()
    rows = con.execute(
        "SELECT ts, kind, source, entity_ids, depth FROM events WHERE ts >= ? ORDER BY ts",
        (since,),
    ).fetchall()
    for ts, kind, source, ents, depth in rows:
        d = f" d{depth}" if depth else ""
        print(f"{ts}  {kind:<16} [{source}]{d}  {ents}")
    print(f"-- {len(rows)} events in last {args.days} days")


FRONTMATTER = re.compile(r"\A---\n(.*?)\n---", re.DOTALL)

# frontmatter keys that map to graph edges, and their relation names
EDGE_KEYS = {
    "prerequisites": "prerequisite_of",   # reversed: listed item -> this entity
    "sparked_by": "sparked_by",
    "spawned": "spawned",
    "superseded_by": "superseded_by",
    "alternative_to": "alternative_to",
    "evidence": "informed_decision",
    "idea": "motivated_by",
}


def parse_frontmatter(text):
    """Minimal YAML-ish frontmatter parser (flat keys + inline lists)."""
    m = FRONTMATTER.match(text)
    if not m:
        return {}
    meta = {}
    for line in m.group(1).splitlines():
        if ":" not in line or line.startswith((" ", "-", "#")):
            continue
        k, v = line.split(":", 1)
        v = v.strip()
        if " #" in v and not v.startswith("["):   # strip inline comment on scalar
            v = v.split(" #", 1)[0].strip()
        if v.startswith("[") and v.endswith("]"):
            v = [x.strip() for x in v[1:-1].split(",") if x.strip()]
        meta[k.strip()] = v
    return meta


def cmd_rebuild(args):
    if DB.exists():
        DB.unlink()
    con = connect()
    init_db(con)

    n_ev = 0
    for shard in sorted((ROOT / "vault" / "events").rglob("*.jsonl")):
        for line in shard.read_text().splitlines():
            if line.strip():
                insert_event(con, json.loads(line))
                n_ev += 1

    n_pr = 0
    for shard in sorted((ROOT / "vault" / "proposals").rglob("*.jsonl")):
        for line in shard.read_text().splitlines():
            if not line.strip():
                continue
            p = json.loads(line)
            con.execute(
                "INSERT OR REPLACE INTO proposals VALUES (?,?,?,?,?,?,?)",
                (p["id"], p["ts"], p["kind"], p["rationale"],
                 json.dumps(p.get("diff", {}), ensure_ascii=False),
                 p.get("status", "pending"), p.get("decided_ts")),
            )
            n_pr += 1

    n_ent, n_edge = 0, 0
    for md in sorted((ROOT / "vault").rglob("*.md")):
        if ".git" in md.parts or md.parent.name == "templates":
            continue
        meta = parse_frontmatter(md.read_text())
        etype = meta.get("type")
        if not etype:
            continue
        eid = meta.get("id") or f"{etype}:{md.stem}"
        con.execute(
            "INSERT OR REPLACE INTO entities VALUES (?,?,?,?,?)",
            (eid, etype, meta.get("name", md.stem),
             str(md.relative_to(ROOT)), json.dumps(meta, ensure_ascii=False)),
        )
        n_ent += 1
        for key, rel in EDGE_KEYS.items():
            vals = meta.get(key)
            if isinstance(vals, str):
                vals = [vals]
            for dst in vals or []:
                src, d = (dst, eid) if key == "prerequisites" else (eid, dst)
                con.execute("INSERT OR REPLACE INTO edges VALUES (?,?,?)", (src, d, rel))
                n_edge += 1

    con.commit()
    print(f"rebuilt: {n_ev} events, {n_pr} proposals, {n_ent} entities, {n_edge} edges")


def cmd_skills(args):
    sys.path.insert(0, str(ROOT / "engines"))
    import skill as engine
    con = connect()
    init_db(con)
    if args.why:
        rows = engine.why(con, args.why)
        cid = args.why if args.why.startswith("concept:") else "concept:" + args.why
        print(f"\n{cid} — 证据链（每条事件的贡献，半衰期 180 天）:")
        for r in rows:
            print(f"  {r['ts']}  {r['kind']:11} d{r['depth']}  贡献 {r['contrib']:.3f}  {r['note'][:46]}")
        print(f"  ── 合计 {len(rows)} 条事件 ──")
        return
    rows = engine.compute(con)
    from itertools import groupby
    rows.sort(key=lambda r: (r["domain"], -r["strength"]))
    marks = {"verified": "✓", "faded": "↓", "unverified": "⚠"}
    print("\n  能力地图（RFC-0001 · 未校准，非等级）")
    print("  峰值=最高深度(永久) · 当前=衰减加权强度 · 状态: ✓验证 / ↓存疑(验证<峰值) / ⚠仅自读没做\n")
    print(f"  {'':2}{'概念':<24}{'峰值':<14}{'当前':>6}  {'置信':<4}{'事件':>4}  最近")
    print("  " + "─" * 66)
    for dom, group in groupby(rows, key=lambda r: r["domain"]):
        print(f"\n  【{dom}】")
        for r in sorted(group, key=lambda r: -r["strength"]):
            bar = "█" * r["max_depth"] + "░" * (5 - r["max_depth"])
            tier = "高" if r["confidence"] >= 0.67 else ("中" if r["confidence"] >= 0.34 else "低")
            faded = f"→验证d{r['verified_depth']}" if r["status"] == "faded" else ""
            print(f"  {marks[r['status']]} {r['slug']:<24}d{r['max_depth']} {bar:<8}{r['strength']:>6.2f}  {tier:<4}{r['n']:>4}  {r['last']} {faded}")
    print()


def cmd_calibrate(args):
    sys.path.insert(0, str(ROOT / "engines"))
    import skill as engine
    con = connect()
    init_db(con)
    cands = engine.calibrate_candidates(con)
    if not cands:
        print("\n  没有需要校准的概念——所有有分量的概念都已有外部验证 ✓\n")
        return
    print("\n  待校准 ⚠（自报强度高，但从未被外部验证 → 可能通胀）")
    print("  优先校准表上方的（强度越高、若名不副实风险越大）\n")
    print(f"  {'概念':<26}{'当前':>6}  {'峰值':<5}{'事件':>4}  最近")
    print("  " + "─" * 52)
    for r in cands:
        print(f"  {r['slug']:<26}{r['strength']:>6.2f}  d{r['max_depth']}   {r['n']:>2}   {r['last']}")
    print("""
  怎么校准（自学概念，非课程作业）：
    1. 挑一个 → 让我(Claude)出几道费曼式题考你，或找一道真题自测
    2. 诚实判分后记结果：
         pios log quiz --entity concept:X --depth <你真实答出的深度>
       （比如自以为 d3 但只答得出定义 → 记 d1，地图就诚实回落）
    3. 记完它就从 ⚠ 变 ✓，不再被标为"可能通胀"
""")


def cmd_exams(args):
    """考试日历（projection）：从各课 frontmatter 的 exams 编排，标已考 + 撞车周。"""
    from datetime import date
    con = connect()
    init_db(con)
    today = datetime.now().strftime("%Y-%m-%d")
    items = []
    for cid, meta in con.execute("SELECT id, meta FROM entities WHERE type='course'"):
        for e in (json.loads(meta).get("exams") or []):
            if ":" in e:
                name, d = e.split(":", 1)
                items.append((d.strip(), cid.split(":", 1)[1], name.strip()))
    isdate = lambda d: len(d) >= 10 and d[:4].isdigit()
    items.sort(key=lambda x: (not isdate(x[0]), x[0]))
    print("\n  📅 考试日历\n")
    up = []
    for d, course, name in items:
        if isdate(d):
            mark = " ✓已考" if d < today else ""
            print(f"  {d}  {course:12} {name}{mark}")
            if d >= today:
                up.append((d, course, name))
        else:
            print(f"  待定        {course:12} {name}")
    pd = lambda s: date(int(s[:4]), int(s[5:7]), int(s[8:10]))
    groups, seen = [], set()
    for d, c, n in up:
        near = [x for x in up if 0 <= (pd(x[0]) - pd(d)).days <= 8]
        key = tuple(sorted(x[0] + x[1] for x in near))
        if len(near) >= 2 and key not in seen:
            seen.add(key)
            groups.append(near)
    if groups:
        print("\n  ⚠ 撞车周（9 天内 ≥2 门大考）:")
        for g in groups:
            print("    " + " · ".join(f"{x[1]} {x[2]}({x[0][5:]})" for x in g))
    print()


def cmd_dashboard(args):
    """生成一个自包含 HTML 只读状态页（projection）。无框架/无服务器，随时可重生成/删除。"""
    sys.path.insert(0, str(ROOT / "engines"))
    import skill as engine
    con = connect()
    init_db(con)
    rows = engine.compute(con)
    ev = con.execute("SELECT count(*) FROM events").fetchone()[0]
    when = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")
    mark = {"verified": ("✓", "#2e7d32"), "faded": ("↓", "#c98a00"), "unverified": ("⚠", "#b0b0b0")}
    from itertools import groupby
    rows.sort(key=lambda r: (r["domain"], -r["strength"]))

    cards = []
    for dom, group in groupby(rows, key=lambda r: r["domain"]):
        items = ""
        for r in sorted(group, key=lambda r: -r["strength"]):
            m, c = mark[r["status"]]
            fill = int(r["max_depth"]) * 20
            items += (f'<div class=row><span class=st style="color:{c}">{m}</span>'
                      f'<span class=nm>{r["slug"]}</span>'
                      f'<span class=bar><i style="width:{fill}%"></i></span>'
                      f'<span class=meta>d{r["max_depth"]} · {r["strength"]:.2f} · {r["n"]}证据</span></div>')
        cards.append(f'<section><h2>{dom}</h2>{items}</section>')

    recent = ""
    for ts, kind, depth, eids in con.execute(
            "SELECT ts,kind,depth,entity_ids FROM events ORDER BY ts DESC LIMIT 12"):
        d = f"d{depth}" if depth else ""
        # 实体 id 不一定带前缀（如 transfer-credit），无冒号时原样取用
        ids = ", ".join(e.split(":", 1)[-1] for e in json.loads(eids))[:50]
        recent += f'<div class=ev><span class=dt>{ts[:10]}</span> <b>{kind}</b> {d} — {ids}</div>'

    html = f"""<!doctype html><meta charset=utf-8><title>PIOS Dashboard</title>
<style>
:root{{--bg:#fff;--fg:#1a1a1a;--mut:#777;--line:#eee;--barbg:#eee;--bar:#4a7}}
@media(prefers-color-scheme:dark){{:root{{--bg:#161616;--fg:#e8e8e8;--mut:#999;--line:#2a2a2a;--barbg:#2a2a2a;--bar:#5b9}}}}
body{{font:14px/1.5 -apple-system,system-ui,sans-serif;max-width:760px;margin:2rem auto;padding:0 1rem;background:var(--bg);color:var(--fg)}}
h1{{font-size:1.4rem;margin:0}} .sub{{color:var(--mut);margin:.2rem 0 1.5rem}}
h2{{font-size:.8rem;text-transform:uppercase;letter-spacing:.05em;color:var(--mut);margin:1.4rem 0 .4rem;border-bottom:1px solid var(--line);padding-bottom:.2rem}}
.row{{display:flex;align-items:center;gap:.5rem;padding:.15rem 0}}
.st{{width:1rem;text-align:center;font-weight:700}} .nm{{width:12rem;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}}
.bar{{flex:1;height:8px;background:var(--barbg);border-radius:4px;overflow:hidden}} .bar i{{display:block;height:100%;background:var(--bar)}}
.meta{{color:var(--mut);font-size:.8rem;width:11rem;text-align:right}}
.ev{{padding:.15rem 0;color:var(--fg);font-size:.85rem}} .dt{{color:var(--mut)}}
.legend{{color:var(--mut);font-size:.8rem;margin-top:2rem;border-top:1px solid var(--line);padding-top:.6rem}}
</style>
<h1>PIOS · 能力地图</h1>
<div class=sub>{ev} 条事件 · {len(rows)} 个概念 · 生成于 {when}（只读投影，重跑 <code>pios dashboard</code> 刷新）</div>
{''.join(cards)}
<h2>本周近况</h2>{recent}
<div class=legend>峰值深度=永久 · 强度=衰减加权 · 状态 ✓已验证 / ↓存疑(验证&lt;峰值) / ⚠仅自读没做</div>
"""
    out = ROOT / "dashboard.html"
    out.write_text(html)
    print(f"已生成 {out}")
    print(f"浏览器打开：  open {out}")


def cmd_week(args):
    """回顾式周报（projection）：照见本周做了什么、技能推进、vs 上周、待裁决。不指挥。"""
    con = connect()
    init_db(con)
    now = datetime.now(timezone.utc)

    def parse(ts):
        t = datetime.fromisoformat(ts)
        return (t if t.tzinfo else t.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)

    this_wk, last_wk = [], []
    for ts, kind, depth, eids, payload in con.execute(
            "SELECT ts, kind, depth, entity_ids, payload FROM events ORDER BY ts"):
        days = (now - parse(ts)).days
        rec = (ts, kind, depth, json.loads(eids), json.loads(payload))
        if days < 7:
            this_wk.append(rec)
        elif days < 14:
            last_wk.append(rec)

    end = now.astimezone().strftime("%m/%d")
    start = (now.astimezone() - timedelta(days=6)).strftime("%m/%d")
    print(f"\n  📅 周报 {start}–{end}\n  " + "─" * 50)
    if not this_wk:
        print("  本周暂无记录。做了什么就记一条 :)\n")
        return

    # 按方向（course / 其他）分组
    from collections import defaultdict
    by_dom = defaultdict(list)
    for ts, kind, depth, ids, pl in this_wk:
        course = next((e.split(":", 1)[1] for e in ids if e.startswith("course:")), "其他/自学")
        by_dom[course].append((ts, kind, depth, pl.get("note", "")))
    print(f"\n  本周记了 {len(this_wk)} 条，覆盖 {len(by_dom)} 个方向：")
    for dom, evs in sorted(by_dom.items(), key=lambda x: -len(x[1])):
        print(f"\n  【{dom}】{len(evs)} 条")
        for ts, kind, depth, note in evs:
            d = f"d{depth}" if depth else "  "
            print(f"    {ts[5:10]} {kind:10} {d}  {note[:44]}")

    # 本周的高光：depth 3/4
    highs = [(ts, note, depth) for ts, kind, depth, ids, pl in this_wk
             if depth and depth >= 4 for note in [pl.get("note", "")]]
    if highs:
        print("\n  ⭐ 本周硬证据（depth 4 · 造过）:")
        for ts, note, depth in highs:
            print(f"    {note[:60]}")

    # vs 上周
    arrow = "↑" if len(this_wk) > len(last_wk) else ("↓" if len(this_wk) < len(last_wk) else "→")
    print(f"\n  vs 上周: {len(this_wk)} vs {len(last_wk)} 条 {arrow}")

    # 待你裁决
    today = now.astimezone().strftime("%Y-%m-%d")
    due = con.execute(
        "SELECT id FROM entities WHERE type='decision' AND meta->>'review_at' <= ? "
        "AND (meta->>'outcome' IS NULL OR meta->>'outcome'='null')", (today,)).fetchall()
    pend = con.execute("SELECT count(*) FROM proposals WHERE status='pending'").fetchone()[0]
    if due or pend:
        print("\n  待你裁决:")
        for (did,) in due:
            print(f"    ⏰ 决策复盘到期: {did.split(':', 1)[1]}")
        if pend:
            print(f"    📮 {pend} 条 pending 提案")
    print()


def main():
    ap = argparse.ArgumentParser(prog="pios")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init")

    p = sub.add_parser("log")
    p.add_argument("kind")
    p.add_argument("--source", default="manual")
    p.add_argument("--entity", action="append", metavar="ENTITY_ID")
    p.add_argument("--depth", type=int, choices=range(1, 6))
    p.add_argument("--payload", default="{}")
    p.add_argument("--ts")

    p = sub.add_parser("say", help="自然语言记录事件：pios say '看完了CS61A第一讲'")
    p.add_argument("text")
    p.add_argument("--model", default="haiku")
    p.add_argument("--yes", action="store_true", help="跳过确认直接写入")
    p.add_argument("--dry-run", action="store_true", help="只解析不写入")

    p = sub.add_parser("events")
    p.add_argument("--days", type=int, default=7)

    p = sub.add_parser("skills", help="能力地图（Skill Engine v1, RFC-0001）")
    p.add_argument("--why", metavar="CONCEPT", help="钻取某概念的证据链")

    sub.add_parser("calibrate", help="列出待校准概念（自报强度高但无外部验证）")

    sub.add_parser("week", help="回顾式周报：照见本周做了什么")

    sub.add_parser("exams", help="考试日历（从各课 frontmatter 编排）")

    sub.add_parser("dashboard", help="生成自包含 HTML 只读状态页")

    sub.add_parser("rebuild")

    args = ap.parse_args()
    if args.cmd == "init":
        init_db(connect())
        print(f"initialized {DB}")
    elif args.cmd == "log":
        cmd_log(args)
    elif args.cmd == "say":
        return cmd_say(args)
    elif args.cmd == "events":
        cmd_events(args)
    elif args.cmd == "skills":
        cmd_skills(args)
    elif args.cmd == "calibrate":
        cmd_calibrate(args)
    elif args.cmd == "week":
        cmd_week(args)
    elif args.cmd == "exams":
        cmd_exams(args)
    elif args.cmd == "dashboard":
        cmd_dashboard(args)
    elif args.cmd == "rebuild":
        cmd_rebuild(args)


if __name__ == "__main__":
    sys.exit(main())
