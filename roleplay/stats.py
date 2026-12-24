"""Report on a finished (or running) campaign: where the model calls and tokens went, and whether
the story really moved.

    python -m roleplay.stats --db live_demo.db [--campaign N]

Per round: model calls (game master / characters / failed), tokens, actions done, refused and
repeated, dice conflicts, concrete changes the master reported, and the share of actions that
only repeated what was done in the two rounds before.
"""
from __future__ import annotations

import argparse
import sqlite3
import sys

from .db import connect, repo
from .text import tokens

_IDLE = ("wait", "end_turn")


def _signature(action_type: str, target: str) -> tuple[str, str]:
    return action_type, next(iter(sorted(tokens(target))), "")[:5]


def compute_stats(conn: sqlite3.Connection, campaign_id: int) -> dict:
    rounds = [dict(r) for r in conn.execute(
        "SELECT id, number, status FROM rounds WHERE campaign_id = ? ORDER BY number", (campaign_id,))]
    seen: list[set] = []          # signatures of earlier rounds
    rows = []
    for rnd in rounds:
        rid = rnd["id"]
        q = lambda sql, *a: conn.execute(sql, (rid, *a)).fetchone()
        calls = q("SELECT COUNT(*), COALESCE(SUM(role = 'gm'), 0), COALESCE(SUM(role = 'character'), 0),"
                  " COALESCE(SUM(status = 'error'), 0), COALESCE(SUM(input_tokens), 0), COALESCE(SUM(output_tokens), 0)"
                  " FROM llm_requests WHERE round_id = ?")
        acts = [dict(a) for a in conn.execute(
            "SELECT action_type, target, status, note, ap_cost FROM actions WHERE round_id = ?", (rid,))]
        done = [a for a in acts if a["status"] in ("accepted", "pending_gm", "resolved") and a["action_type"] not in _IDLE]
        moves = [a for a in done if a["action_type"] != "talk"]
        sigs = {_signature(a["action_type"], a["target"]) for a in moves}
        earlier = set().union(*seen[-2:]) if seen else set()
        repeat_share = (len([a for a in moves if _signature(a["action_type"], a["target"]) in earlier]) / len(moves)
                        if moves and seen else None)
        seen.append(sigs)
        rows.append({
            "round": rnd["number"], "status": rnd["status"],
            "calls": calls[0], "calls_gm": calls[1], "calls_char": calls[2], "failed": calls[3],
            "tokens_in": calls[4], "tokens_out": calls[5],
            "actions": len(done), "refused": sum(a["status"] == "rejected" for a in acts),
            "repeats_blocked": sum(a["note"] in ("duplicate_post", "duplicate_action") for a in acts),
            "conflicts": q("SELECT COUNT(*) FROM conflicts WHERE round_id = ?")[0],
            "changes": q("SELECT COUNT(*) FROM facts WHERE round_id = ? AND kind = 'change'")[0],
            "repeat_share": repeat_share,
        })
    total = lambda key: sum(r[key] for r in rows)
    cost = conn.execute("SELECT COALESCE(SUM(cost), 0), COALESCE(SUM(1 - cost_known), 0) FROM llm_requests"
                        " WHERE campaign_id = ? AND status = 'ok'", (campaign_id,)).fetchone()
    n = len(rows) or 1
    char_calls_wasted = max(0, total("calls_char") - total("actions") - conn.execute(
        "SELECT COUNT(*) FROM actions a JOIN rounds r ON r.id = a.round_id WHERE r.campaign_id = ?"
        " AND a.action_type = 'end_turn'", (campaign_id,)).fetchone()[0])
    return {
        "campaign_id": campaign_id, "rounds": rows,
        "totals": {k: total(k) for k in ("calls", "calls_gm", "calls_char", "failed", "tokens_in", "tokens_out",
                                         "actions", "refused", "repeats_blocked", "conflicts", "changes")},
        "per_round": {"calls": total("calls") / n, "tokens_in": total("tokens_in") / n, "changes": total("changes") / n},
        "wasted_character_calls": char_calls_wasted,
        "cost_known": cost[0], "calls_without_price": cost[1],
        "clocks": {c["name"]: c["status"] for c in repo.list_clocks(conn, campaign_id)},
        "npcs": {n_["name"]: n_["status"] for n_ in repo.list_npcs(conn, campaign_id)},
        "facts": len(repo.list_facts(conn, campaign_id, "established")),
    }


def format_report(stats: dict) -> str:
    out = [f"Кампания {stats['campaign_id']}: раундов {len(stats['rounds'])}", "",
           "Раунд  вызовы(М/П)  ошиб  токены вх/исх   действий  отказов  повторов  споров  изменений  повтор целей"]
    for r in stats["rounds"]:
        share = "   —" if r["repeat_share"] is None else f"{r['repeat_share'] * 100:3.0f}%"
        out.append(f"{r['round']:>5}  {r['calls']:>4}({r['calls_gm']}/{r['calls_char']}){'':<3}{r['failed']:>4}  "
                   f"{r['tokens_in']:>7}/{r['tokens_out']:<6} {r['actions']:>8}  {r['refused']:>7}  {r['repeats_blocked']:>8}  "
                   f"{r['conflicts']:>6}  {r['changes']:>9}  {share:>11}")
    t, p = stats["totals"], stats["per_round"]
    out += ["", f"Итого: вызовов {t['calls']} (мастер {t['calls_gm']}, персонажи {t['calls_char']}, неудачных {t['failed']}), "
                f"токенов {t['tokens_in']} вх. / {t['tokens_out']} исх.",
            f"На раунд в среднем: {p['calls']:.1f} вызова, {p['tokens_in']:.0f} входных токенов, "
            f"{p['changes']:.1f} изменений мира в главе",
            f"Вызовов персонажей без полезного действия (повторы, ожидание, ошибки): {stats['wasted_character_calls']}"]
    if stats["calls_without_price"]:
        out.append(f"Стоимость неизвестна: для {stats['calls_without_price']} вызовов не заданы цены (prices_per_1m); "
                   f"известная часть {stats['cost_known']:.4f} USD")
    else:
        out.append(f"Стоимость: {stats['cost_known']:.4f} USD")
    if stats["clocks"]:
        out.append("Часы угроз: " + "; ".join(f"{n} [{s}]" for n, s in stats["clocks"].items()))
    out.append(f"NPC: {', '.join(f'{n} [{s}]' for n, s in stats['npcs'].items()) or 'нет'}; установленных фактов: {stats['facts']}")
    zero = [r["round"] for r in stats["rounds"] if r["changes"] == 0 and r["round"] > 1]
    if zero:
        out.append(f"Внимание: в главах раундов {', '.join(map(str, zero))} мастер не назвал ни одного изменения мира.")
    stuck = [r["round"] for r in stats["rounds"] if r["repeat_share"] is not None and r["repeat_share"] >= 0.6]
    if stuck:
        out.append(f"Внимание: в раундах {', '.join(map(str, stuck))} 60% и более действий повторяли прежние (топтание на месте).")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Отчёт по прогону")
    ap.add_argument("--db", default="live_demo.db")
    ap.add_argument("--campaign", type=int)
    args = ap.parse_args(argv)
    conn = connect(args.db)
    row = (conn.execute("SELECT id FROM campaigns WHERE id = ?", (args.campaign,)).fetchone() if args.campaign
           else conn.execute("SELECT id FROM campaigns ORDER BY id DESC LIMIT 1").fetchone())
    if row is None:
        print("В базе нет кампании.")
        return 2
    print(format_report(compute_stats(conn, row["id"])))
    return 0


if __name__ == "__main__":
    sys.exit(main())
