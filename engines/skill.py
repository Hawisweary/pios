"""PIOS Skill Engine v1 — RFC-0001.

概念强度 = 事件的（深度加权 × 外部验证加成 × 时间衰减）之和。纯投影：
不存任何分数，每次现算（Article 9）；每分可钻到证据（Article 7，见 why()）；
只读事实（Article 3）；确定性、stdlib-only、零 LLM。v1 只算概念（capability 聚合=Phase 2）。
"""
import json
from collections import Counter, defaultdict
from datetime import datetime, timezone

DEPTH_WEIGHT = {1: 0.1, 2: 0.3, 3: 0.6, 4: 1.0, 5: 1.3}
# 外部检查过对错的证据（autograder/考试/评分项目）——对错被验证，非纯自报
VERIFYING_KINDS = {"quiz", "exam", "project", "exercise"}
BONUS_KINDS = {"quiz", "exam"}          # 考试条件下的验证 → 额外加成
VERIFY_BONUS = 1.2
HALF_LIFE_DAYS = 180


def _days_ago(ts):
    try:
        t = datetime.fromisoformat(ts)
    except ValueError:
        return 0.0
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    d = (datetime.now(timezone.utc) - t.astimezone(timezone.utc)).total_seconds() / 86400
    return max(0.0, d)


def _contrib(kind, depth, ts):
    if not depth:
        return 0.0
    w = DEPTH_WEIGHT.get(depth, 0.0)
    if kind in BONUS_KINDS:
        w *= VERIFY_BONUS
    return w * (0.5 ** (_days_ago(ts) / HALF_LIFE_DAYS))


def _links(con):
    """link 事件（kind=link，本身无深度）：把已有事件追加计入别的概念。

    事件不可改（Article 1），拆分/补挂概念只能追加事实。返回 原事件id -> [追加的概念]。
    """
    extra = defaultdict(list)
    for (payload,) in con.execute("SELECT payload FROM events WHERE kind='link'"):
        for l in json.loads(payload).get("links", []):
            extra[l["event"]].extend(l["add"])
    return extra


def _retracted(con):
    """retract 事件（kind=retract，本身无深度）：撤销已有事件的计分。

    事件不可改（Article 1），记错的证据只能追加一条撤销事实；原事件保留可审计。
    返回 被撤销的事件id -> 撤销理由。
    """
    out = {}
    for (payload,) in con.execute("SELECT payload FROM events WHERE kind='retract'"):
        p = json.loads(payload)
        for eid in p.get("retracts", []):
            out[eid] = p.get("reason", "")
    return out


def compute(con):
    """Return a list of per-concept dicts, sorted by current strength desc."""
    ev = defaultdict(list)           # concept -> [(ts, kind, depth)]
    dom = defaultdict(Counter)       # concept -> Counter(course)
    extra = _links(con)
    retracted = _retracted(con)
    for eid, ts, kind, depth, eids in con.execute(
            "SELECT id, ts, kind, depth, entity_ids FROM events WHERE depth IS NOT NULL"):
        if eid in retracted:
            continue
        ids = json.loads(eids)
        concepts = [e for e in ids if e.startswith("concept:")]
        concepts += [c for c in extra.get(eid, []) if c not in concepts]
        courses = [e for e in ids if e.startswith("course:")]
        for c in concepts:
            ev[c].append((ts, kind, depth))
            for co in courses:
                dom[c][co] += 1

    names = dict(con.execute("SELECT id, name FROM entities WHERE type='concept'"))
    rows = []
    for cid, evs in ev.items():
        depths = {d for _, _, d in evs}
        kinds = {k for _, k, _ in evs}
        n = len(evs)
        conf = min(1.0, n / 5 * 0.5 + len(depths) / 3 * 0.3 + len(kinds) / 3 * 0.2)
        peak = max(depths)
        # 外部验证过的最高深度（autograder/考试/项目）→ 与峰值对比判断状态
        verifying_max = max((d for _, k, d in evs if k in VERIFYING_KINDS), default=0)
        if verifying_max >= peak:
            status = "verified"            # 峰值本身被验证过 → 可信
        elif verifying_max > 0:
            status = "faded"               # 有验证但低于自报峰值 → 峰值存疑
        else:
            status = "unverified"          # 纯自报（只读没做/没考）
        rows.append({
            "id": cid,
            "slug": cid.split(":", 1)[1],
            "name": names.get(cid, cid.split(":", 1)[1]),
            "strength": round(sum(_contrib(k, d, t) for t, k, d in evs), 2),
            "max_depth": peak,
            "verified_depth": verifying_max or None,   # 外部验证到的最高深度
            "confidence": round(conf, 2),
            "n": n,
            "last": max(t for t, _, _ in evs)[:10],
            "domain": dom[cid].most_common(1)[0][0].split(":", 1)[1] if dom[cid] else "其他",
            "status": status,
        })
    rows.sort(key=lambda r: -r["strength"])
    return rows


def calibrate_candidates(con, min_depth=2):
    """待校准：从未被外部验证（status=unverified）的概念，按强度降序（通胀风险最高在前）。"""
    return [r for r in compute(con) if r["status"] == "unverified" and r["max_depth"] >= min_depth]


def why(con, concept_id):
    """Article 7 drill-down: every depth-bearing event tagging concept_id, with its contribution."""
    if not concept_id.startswith("concept:"):
        concept_id = "concept:" + concept_id
    out = []
    extra = _links(con)
    retracted = _retracted(con)
    for eid, ts, kind, depth, eids, payload in con.execute(
            "SELECT id, ts, kind, depth, entity_ids, payload FROM events ORDER BY ts"):
        if depth and (concept_id in json.loads(eids) or concept_id in extra.get(eid, [])):
            note = json.loads(payload).get("note", "")
            if eid in retracted:
                out.append({"ts": ts[:10], "kind": kind, "depth": depth, "contrib": 0.0,
                            "note": f"[已撤销：{retracted[eid]}] {note}"})
                continue
            out.append({"ts": ts[:10], "kind": kind, "depth": depth,
                        "contrib": round(_contrib(kind, depth, ts), 3), "note": note})
    return out
