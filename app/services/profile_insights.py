"""仅访问本地数据的群友画像聚合与可见性规则。"""
from collections import defaultdict

from app.config import AppConfig
from app.prompts.profile import PROFILE_DIMENSIONS
from app.storage.message_repo import MessageRepository


def visible_profile(cfg: AppConfig, item: dict, *, respect_allowed=False) -> bool:
    """总档案只有在每一个来源群都可见时才能参与检索。"""
    sid = item["sender_id"]
    groups = item.get("source_group_ids") or [item.get("group_id")]
    sources = {g["group_id"]: g for g in item.get("behavior_summary", {}).get("groups", [])}
    for gid in groups:
        group = cfg.get_group(gid)
        if not group or not group.enabled:
            return False
        source = sources.get(gid, item)
        name = source.get("display_name", "")
        names = {name, *(a.get("name", "") for a in source.get("aliases", []) if isinstance(a, dict))}
        identities = {sid, *(n for n in names if n and not n.isdigit())}
        if identities.intersection(group.blocked_senders):
            return False
        allowed = group.normalized_allowed_senders()
        if respect_allowed and allowed and sid not in allowed and (name.isdigit() or name not in allowed):
            return False
    return True


def profile_fields(profile):
    for dim, _, fields in PROFILE_DIMENSIONS:
        for key, label in fields:
            field = profile["card"].get(dim, {}).get(key, {})
            if field.get("value") and field.get("confidence") in ("fact", "inferred"):
                yield dict(field, label=label)


def mini_index(db, cfg, group_id):
    groups = [g.group_id for g in cfg.whitelist_groups if g.enabled and (not group_id or g.group_id == group_id)]
    by_sender_id, by_name = {}, {}
    cross = {p["sender_id"]: p["id"] for p in db.profiles.search_cross_group(
        [], limit=None, visible=lambda p: visible_profile(cfg, p))}
    for gid in groups:
        members, names = {}, {}
        for p in db.profiles.list_by_group(gid):
            if not visible_profile(cfg, p):
                continue
            sid = p["sender_id"]
            members[sid] = {
                "id": p["id"], "sender_id": sid, "group_id": gid, "display_name": p["display_name"],
                "one_liner": p["one_liner"], "tags": p["tags"], "user_tags": p["user_tags"],
                "user_note": p["user_note"][:120], "has_cross_group": sid in cross,
                "facts": [x for x in profile_fields(p) if x["confidence"] == "fact" and x.get("evidence")][:3],
            }
            for name in [p["display_name"], *(a.get("name") for a in p["aliases"] if isinstance(a, dict))]:
                if name:
                    names[name] = sid if names.get(name, sid) == sid else None
        # 未建档的同名成员也会导致署名不唯一。
        if not members:
            by_sender_id[gid], by_name[gid] = {}, {}
            continue
        with db.conn_mgr.read() as conn:
            for sid, name in conn.execute("SELECT DISTINCT sender_id,sender_name FROM messages WHERE group_id=?", (gid,)):
                if name in names and names[name] != (sid or name):
                    names[name] = None
        by_sender_id[gid] = members
        by_name[gid] = {name: sid for name, sid in names.items() if sid}
    return {"by_sender_id": by_sender_id, "by_name": by_name}


def compare_profiles(db, cfg, ids):
    if not 2 <= len(set(ids)) == len(ids) <= 4:
        raise ValueError("请选择 2 至 4 位不同群友")
    profiles = [db.profiles.get(pid) for pid in ids]
    if not all(p and visible_profile(cfg, p) for p in profiles):
        raise ValueError("部分画像不存在或不可见")
    tags = [set(p["tags"] + p["user_tags"]) for p in profiles]
    return {"profiles": profiles, "common_tags": sorted(set.intersection(*tags))}


def interaction_graph(db, group, min_weight, max_nodes):
    gid = group.group_id
    if not group.enabled:
        raise ValueError("群聊未启用")
    filters, params = [], [gid]
    for alias in ("a", "b"):
        sql, values = MessageRepository._sender_filter_clause(group.blocked_senders, alias)
        if sql:
            filters.append(f" AND NOT {sql}")
            params.extend(values)
    with db.conn_mgr.read() as conn:
        pairs = conn.execute(f"""
            SELECT coalesce(nullif(a.sender_id,''),a.sender_name) AS src,
                   coalesce(nullif(b.sender_id,''),b.sender_name) AS dst, count(*)
            FROM messages a JOIN messages b
              ON a.group_id=b.group_id AND a.reply_to_id=b.message_id
            WHERE a.group_id=? AND a.reply_to_id<>'' {''.join(filters)}
            GROUP BY src,dst
        """, params).fetchall()
        totals = conn.execute("""
            SELECT coalesce(nullif(sender_id,''),sender_name) AS sid, sender_name, count(*), max(timestamp)
            FROM messages WHERE group_id=? GROUP BY sid
        """, (gid,)).fetchall()
    members = {sid: (name, count) for sid, name, count, _ in totals}
    blocked = set(group.blocked_senders)
    edges, scores = {}, defaultdict(int)
    for src, dst, count in pairs:
        if not src or not dst or src == dst or any(
            s in blocked or (not members[s][0].isdigit() and members[s][0] in blocked) for s in (src, dst)
        ):
            continue
        a, b = sorted((src, dst))
        edge = edges.setdefault((a, b), {"source": a, "target": b, "weight": 0, "a_to_b": 0, "b_to_a": 0})
        edge["a_to_b" if src == a else "b_to_a"] += count
        edge["weight"] += count
    ranked = sorted((e for e in edges.values() if e["weight"] >= min_weight),
                    key=lambda e: (-e["weight"], e["source"], e["target"]))
    for e in ranked:
        for sid in (e["source"], e["target"]):
            scores[sid] += e["weight"]
    ids = sorted(scores, key=lambda s: (-scores[s], s))[:max_nodes]
    selected = set(ids)
    visible_edges = [e for e in ranked if {e["source"], e["target"]} <= selected]
    if not visible_edges and ranked:
        ids = [ranked[0]["source"], ranked[0]["target"]]
        visible_edges = ranked[:1]
    profiles = {p["sender_id"]: p for p in db.profiles.list_by_group(gid)
                if not any(a.get("name") in blocked for a in p["aliases"] if isinstance(a, dict))}
    nodes = []
    for sid in ids:
        p = profiles.get(sid, {})
        nodes.append({"id": sid, "sender_id": sid, "display_name": members[sid][0],
                      "total_msgs": members[sid][1], "weight": scores[sid],
                      "profile_id": p.get("id"), "has_profile": bool(p), "one_liner": p.get("one_liner", "")})
    return {"nodes": nodes, "edges": visible_edges, "group_id": gid}


def interaction_replies(db, group, member_a: str, member_b: str, *, limit: int = 100, offset: int = 0, order: str = "asc"):
    """按双向 reply_to_id 查询同群两位成员之间的互相引用回复原话（纯本地只读，0 Token）。"""
    gid = group.group_id
    if not group.enabled:
        raise ValueError("群聊未启用")
    a_id = str(member_a or "").strip()
    b_id = str(member_b or "").strip()
    if not a_id or not b_id or a_id == b_id:
        raise ValueError("请选择两位不同的群成员")
    if order not in ("asc", "desc"):
        raise ValueError("排序方式仅支持 asc 或 desc")

    blocked = set(group.blocked_senders)
    if a_id in blocked or b_id in blocked:
        raise ValueError("所选成员已被屏蔽，无法查看互动原话")

    filters, filter_params = [], []
    for alias in ("a", "b"):
        sql, values = MessageRepository._sender_filter_clause(group.blocked_senders, alias)
        if sql:
            filters.append(f" AND NOT {sql}")
            filter_params.extend(values)
    blocked_sql = "".join(filters)
    order_dir = "ASC" if order == "asc" else "DESC"

    with db.conn_mgr.read() as conn:
        # 解析两位成员的最新显示名，并校验非数字昵称是否命中屏蔽名单
        name_rows = conn.execute(
            """
            SELECT coalesce(nullif(sender_id, ''), sender_name) AS sid, sender_name, max(timestamp)
            FROM messages
            WHERE group_id = ? AND coalesce(nullif(sender_id, ''), sender_name) IN (?, ?)
            GROUP BY sid
            """,
            (gid, a_id, b_id),
        ).fetchall()
        names = {row[0]: row[1] for row in name_rows}
        for sid in (a_id, b_id):
            dname = names.get(sid, sid)
            if dname and not dname.isdigit() and dname in blocked:
                raise ValueError("所选成员已被屏蔽，无法查看互动原话")

        where_sql = f"""
            FROM messages a
            JOIN messages b
              ON a.group_id = b.group_id AND a.reply_to_id = b.message_id
            WHERE a.group_id = ?
              AND a.reply_to_id IS NOT NULL AND a.reply_to_id <> ''
              AND (
                (coalesce(nullif(a.sender_id, ''), a.sender_name) = ?
                 AND coalesce(nullif(b.sender_id, ''), b.sender_name) = ?)
                OR
                (coalesce(nullif(a.sender_id, ''), a.sender_name) = ?
                 AND coalesce(nullif(b.sender_id, ''), b.sender_name) = ?)
              )
              {blocked_sql}
        """
        base_params = [gid, a_id, b_id, b_id, a_id, *filter_params]

        counts = conn.execute(
            f"""
            SELECT
                count(*) AS total,
                sum(CASE WHEN coalesce(nullif(a.sender_id, ''), a.sender_name) = ? THEN 1 ELSE 0 END) AS a_to_b,
                sum(CASE WHEN coalesce(nullif(a.sender_id, ''), a.sender_name) = ? THEN 1 ELSE 0 END) AS b_to_a
            {where_sql}
            """,
            [a_id, b_id, *base_params],
        ).fetchone()
        total = int(counts["total"] or 0)
        a_to_b = int(counts["a_to_b"] or 0)
        b_to_a = int(counts["b_to_a"] or 0)

        rows = conn.execute(
            f"""
            SELECT
                a.id,
                a.message_id,
                coalesce(nullif(a.sender_id, ''), a.sender_name) AS from_id,
                a.sender_name AS from_name,
                a.content,
                a.msg_type,
                a.timestamp,
                a.reply_to_id,
                a.reply_preview,
                b.id AS target_row_id,
                b.message_id AS target_message_id,
                coalesce(nullif(b.sender_id, ''), b.sender_name) AS to_id,
                b.sender_name AS to_name,
                b.content AS target_content,
                b.timestamp AS target_timestamp
            {where_sql}
            ORDER BY a.timestamp {order_dir}, a.id {order_dir}
            LIMIT ? OFFSET ?
            """,
            [*base_params, int(limit), int(offset)],
        ).fetchall()

    items = []
    for r in rows:
        from_id = r["from_id"]
        items.append({
            "id": r["id"],
            "message_id": r["message_id"],
            "timestamp": r["timestamp"],
            "from_id": from_id,
            "from_name": r["from_name"] or names.get(from_id, from_id),
            "to_id": r["to_id"],
            "to_name": r["to_name"] or names.get(r["to_id"], r["to_id"]),
            "direction": "a_to_b" if from_id == a_id else "b_to_a",
            "content": r["content"],
            "msg_type": r["msg_type"],
            "reply_to_id": r["reply_to_id"],
            "reply_preview": r["reply_preview"] or "",
            "target_row_id": r["target_row_id"],
            "target_message_id": r["target_message_id"],
            "target_timestamp": r["target_timestamp"],
            "target_content": r["target_content"],
        })

    return {
        "group_id": gid,
        "group_name": group.name,
        "member_a": {"id": a_id, "sender_id": a_id, "display_name": names.get(a_id, a_id)},
        "member_b": {"id": b_id, "sender_id": b_id, "display_name": names.get(b_id, b_id)},
        "total": total,
        "a_to_b": a_to_b,
        "b_to_a": b_to_a,
        "limit": int(limit),
        "offset": int(offset),
        "order": order,
        "has_more": (int(offset) + len(items)) < total,
        "items": items,
    }
