"""Physical socket (插口) ledger, replacement orders and impact traceability.

The console channel name (``mixer_inputs.code``, e.g. CH-01) is stable across a
socket repair; ``mixer_inputs.socket_ref`` names the physical socket currently
patched to the channel. Every joint-test reading keeps the socket it was measured
on (``handover_observations.socket_ref``), so a replacement never rewrites the
provenance of earlier restore readings or signed receipts.
"""
from pydantic import BaseModel, Field
from typing import Literal

from core.errors import DomainError
from domain.allocations import allocation
from domain.channel_book import Ref, broadcast, channel
from domain.gesture_fits import fit_row
from domain.handovers import handover
from domain.steps import observations

# Director-facing classifications recorded against the ORIGINAL handover record.
CLASSIFICATION_PRESERVED = "preserved_receipt"
CLASSIFICATION_CONTINUE = "continue_original_advice"
CLASSIFICATION_AWAIT = "await_new_socket_retest"
CLASSIFICATION_VERIFIED = "new_socket_verified"
DECISIONS = (
    CLASSIFICATION_CONTINUE,
    CLASSIFICATION_AWAIT,
    CLASSIFICATION_VERIFIED,
    CLASSIFICATION_PRESERVED,
)


class SocketRegisterInput(BaseModel):
    socket_ref: Ref
    rated_gain_db: float = Field(ge=0, le=20)
    rated_delay_ms: float = Field(ge=5, le=2000)
    note: str | None = Field(default=None, max_length=200)


class SocketReplacementInput(BaseModel):
    # 更换单号即幂等键：同一单号重试只返回原单，不重复落库、不建交接、不占时段。
    order_code: Ref
    new_socket_ref: Ref
    old_socket_ref: Ref | None = None
    new_max_gain_db: float | None = Field(default=None, ge=0, le=20)
    new_max_delay_ms: float | None = Field(default=None, ge=5, le=2000)
    reason: str | None = Field(default=None, max_length=300)


class ReviewInput(BaseModel):
    handover_code: Ref
    decision: Literal[
        "continue_original_advice",
        "await_new_socket_retest",
        "new_socket_verified",
        "preserved_receipt",
    ]
    note: str | None = Field(default=None, max_length=300)


def socket_row(conn, socket_ref):
    return conn.execute(
        "SELECT * FROM physical_sockets WHERE socket_ref=%s", (socket_ref,)
    ).fetchone()


def register_socket(conn, show, body):
    broadcast(conn, show)
    return conn.execute(
        "INSERT INTO physical_sockets(socket_ref,broadcast_code,rated_gain_db,"
        "rated_delay_ms,state,note) VALUES (%s,%s,%s,%s,'active',%s) RETURNING *",
        (body.socket_ref, show, body.rated_gain_db, body.rated_delay_ms, body.note),
    ).fetchone()


def list_sockets(conn, show):
    broadcast(conn, show)
    return conn.execute(
        "SELECT s.*, m.code AS bound_channel_code "
        "FROM physical_sockets s "
        "LEFT JOIN mixer_inputs m ON m.socket_ref=s.socket_ref "
        "AND m.broadcast_code=s.broadcast_code "
        "WHERE s.broadcast_code=%s ORDER BY s.socket_ref",
        (show,),
    ).fetchall()


def get_socket(conn, show, socket_ref):
    row = socket_row(conn, socket_ref)
    if row is None or row["broadcast_code"] != show:
        raise DomainError(404, "Physical socket not found")
    bound = conn.execute(
        "SELECT code FROM mixer_inputs WHERE broadcast_code=%s AND socket_ref=%s",
        (show, socket_ref),
    ).fetchone()
    return {**row, "bound_channel_code": bound["code"] if bound else None}


def get_replacement(conn, order_code):
    row = conn.execute(
        "SELECT * FROM socket_replacements WHERE order_code=%s", (order_code,)
    ).fetchone()
    if row is None:
        raise DomainError(404, "Socket replacement order not found")
    return row


def list_replacements(conn, show, channel_code=None):
    broadcast(conn, show)
    if channel_code:
        return conn.execute(
            "SELECT * FROM socket_replacements WHERE broadcast_code=%s "
            "AND channel_code=%s ORDER BY applied_at, order_code",
            (show, channel_code),
        ).fetchall()
    return conn.execute(
        "SELECT * FROM socket_replacements WHERE broadcast_code=%s "
        "ORDER BY applied_at, order_code",
        (show,),
    ).fetchall()


def latest_order_for_channel(conn, show, channel_code):
    return conn.execute(
        "SELECT * FROM socket_replacements WHERE broadcast_code=%s AND channel_code=%s "
        "ORDER BY applied_at DESC, order_code DESC LIMIT 1",
        (show, channel_code),
    ).fetchone()


def create_replacement(conn, show, channel_code, body: SocketReplacementInput, actor):
    """Apply a socket replacement exactly once per order code.

    The channel code is never changed; only the physical socket binding and the
    channel's authorized ceilings move to the new socket. Existing handovers,
    observations and signed receipts are never touched.
    """
    broadcast(conn, show)
    current = channel(conn, show, channel_code, lock=True)

    prior = conn.execute(
        "SELECT * FROM socket_replacements WHERE order_code=%s", (body.order_code,)
    ).fetchone()
    if prior is not None:
        return {
            "replayed": True,
            "order": prior,
            "channel": channel(conn, show, channel_code),
            "old_socket": socket_row(conn, prior["old_socket_ref"]),
            "new_socket": socket_row(conn, prior["new_socket_ref"]),
        }

    old_ref = body.old_socket_ref or current["socket_ref"]
    if old_ref != current["socket_ref"]:
        raise DomainError(
            409, "Replacement order names an old socket that is not currently bound to this channel"
        )
    old_socket = socket_row(conn, old_ref)
    if old_socket is None or old_socket["broadcast_code"] != show:
        raise DomainError(409, "The current bound socket has no physical socket ledger entry")
    if body.new_socket_ref == old_ref:
        raise DomainError(422, "Replacement must install a different physical socket")

    new_socket = socket_row(conn, body.new_socket_ref)
    if new_socket is None:
        if body.new_max_gain_db is None or body.new_max_delay_ms is None:
            raise DomainError(
                422,
                "New socket is not registered; supply new_max_gain_db and new_max_delay_ms "
                "to register it with the replacement order",
            )
        conn.execute(
            "INSERT INTO physical_sockets(socket_ref,broadcast_code,rated_gain_db,"
            "rated_delay_ms,state,note) VALUES (%s,%s,%s,%s,'active',%s) RETURNING *",
            (body.new_socket_ref, show, body.new_max_gain_db, body.new_max_delay_ms,
             "registered by replacement order " + body.order_code),
        )
        new_socket = socket_row(conn, body.new_socket_ref)
    elif new_socket["broadcast_code"] != show:
        raise DomainError(409, "New socket is registered to another broadcast run")
    elif new_socket["state"] == "retired":
        raise DomainError(409, "Retired socket cannot be installed as the replacement")

    already_bound = conn.execute(
        "SELECT code FROM mixer_inputs WHERE broadcast_code=%s AND socket_ref=%s "
        "AND code <> %s",
        (show, body.new_socket_ref, channel_code),
    ).fetchone()
    if already_bound:
        raise DomainError(409, f"New socket is already bound to channel {already_bound['code']}")

    new_gain = new_socket["rated_gain_db"]
    new_delay = new_socket["rated_delay_ms"]
    order = conn.execute(
        "INSERT INTO socket_replacements (order_code,broadcast_code,channel_code,"
        "old_socket_ref,new_socket_ref,old_max_gain_db,old_max_delay_ms,"
        "new_max_gain_db,new_max_delay_ms,reason,status,created_by,applied_at) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'applied',%s,now()) RETURNING *",
        (body.order_code, show, channel_code, old_ref, body.new_socket_ref,
         old_socket["rated_gain_db"], old_socket["rated_delay_ms"],
         new_gain, new_delay, body.reason, actor),
    ).fetchone()

    updated_channel = conn.execute(
        "UPDATE mixer_inputs SET socket_ref=%s, max_gain_db=%s, max_delay_ms=%s "
        "WHERE broadcast_code=%s AND code=%s RETURNING *",
        (body.new_socket_ref, new_gain, new_delay, show, channel_code),
    ).fetchone()

    conn.execute(
        "UPDATE physical_sockets SET state='replaced', replaced_by=%s WHERE socket_ref=%s",
        (body.new_socket_ref, old_ref),
    )
    conn.execute(
        "UPDATE physical_sockets SET state='active' WHERE socket_ref=%s",
        (body.new_socket_ref,),
    )

    return {
        "replayed": False,
        "order": order,
        "channel": updated_channel,
        "old_socket": socket_row(conn, old_ref),
        "new_socket": socket_row(conn, body.new_socket_ref),
    }


def record_review(conn, order_code, handover_code, body: ReviewInput, actor):
    get_replacement(conn, order_code)
    handover(conn, handover_code)
    return conn.execute(
        "INSERT INTO socket_replacement_reviews "
        "(replacement_code,handover_code,decision,note,reviewed_by,reviewed_at) "
        "VALUES (%s,%s,%s,%s,%s,now()) "
        "ON CONFLICT (replacement_code,handover_code) DO UPDATE SET "
        "decision=EXCLUDED.decision, note=EXCLUDED.note, reviewed_by=EXCLUDED.reviewed_by, "
        "reviewed_at=now() RETURNING *",
        (order_code, handover_code, body.decision, body.note, actor),
    ).fetchone()


def _partition_evidence(obs, old_ref, new_ref):
    old, new, other = [], [], []
    for step in obs:
        ref = step.get("socket_ref")
        if ref == new_ref:
            new.append(step)
        elif ref == old_ref:
            old.append(step)
        else:
            other.append(step)
    return old, new, other


def _assess(conn, h, channel_row, order):
    """Build the traceable assessment of one original handover."""
    from_code = allocation(conn, h["from_code"])
    to_code = allocation(conn, h["to_code"])
    advice = fit_row(conn, h["to_code"], h["fit_id"])
    obs = observations(conn, h["code"])
    receipt = conn.execute(
        "SELECT * FROM ready_handovers WHERE handover_code=%s", (h["code"],)
    ).fetchone()
    review = conn.execute(
        "SELECT * FROM socket_replacement_reviews "
        "WHERE replacement_code=%s AND handover_code=%s",
        (order["order_code"], h["code"]),
    ).fetchone()

    if order is not None:
        old_ref, new_ref = order["old_socket_ref"], order["new_socket_ref"]
        limit_gain, limit_delay = order["new_max_gain_db"], order["new_max_delay_ms"]
        applied_at = order["applied_at"]
    else:
        old_ref, new_ref = None, channel_row["socket_ref"]
        limit_gain, limit_delay = channel_row["max_gain_db"], channel_row["max_delay_ms"]
        applied_at = None

    old_evidence, new_evidence, other_evidence = _partition_evidence(obs, old_ref, new_ref)

    restore = next((step for step in obs if step["phase"] == "restore"), None)
    used_socket = None
    if restore is not None and restore.get("socket_ref"):
        used_socket = restore["socket_ref"]
    else:
        used_socket = next((step["socket_ref"] for step in obs if step.get("socket_ref")), None)

    new_restore = any(
        step["phase"] == "restore" and step.get("socket_ref") == new_ref for step in obs
    )
    advice_fits = (
        advice["suggested_gain_db"] <= limit_gain
        and advice["suggested_delay_ms"] <= limit_delay
    )

    late_old = [
        step for step in old_evidence
        if applied_at is not None and step.get("recorded_at") is not None
        and step["recorded_at"] > applied_at
    ]

    if receipt is not None:
        computed = (
            CLASSIFICATION_VERIFIED if used_socket == new_ref else CLASSIFICATION_PRESERVED
        )
    elif new_restore:
        computed = CLASSIFICATION_VERIFIED
    elif not advice_fits:
        computed = CLASSIFICATION_AWAIT
    else:
        computed = CLASSIFICATION_CONTINUE

    warnings = []
    if late_old:
        artifacts = ", ".join(step["artifact_ref"] for step in late_old)
        warnings.append(
            f"晚到联测记录 {artifacts} 归属旧插口 {old_ref}（到达时间晚于更换单 "
            f"{order['order_code']} 的 applied_at），只能作为旧插口读数留痕，"
            f"不能冒充新插口 {new_ref} 的补测证据"
        )
    if computed == CLASSIFICATION_AWAIT:
        if not advice_fits:
            warnings.append(
                f"原手势建议 +{advice['suggested_gain_db']:.1f} dB / "
                f"{advice['suggested_delay_ms']:.0f} ms 超出新插口 {new_ref} 限值 "
                f"+{limit_gain:.1f} dB / {limit_delay:.0f} ms，须按新插口补测后再签认"
            )
        elif not new_restore:
            warnings.append(f"缺少新插口 {new_ref} 的复声补测记录")
    if receipt is not None and used_socket != new_ref:
        warnings.append(
            f"换麦回执 {receipt['certificate_ref']} 已按旧插口 {used_socket or old_ref} "
            "及当时读数签出并封存，后续换修不改写该回执"
        )

    basis = [
        f"原手势建议 fit#{advice['id']}：+{advice['suggested_gain_db']:.2f} dB / "
        f"{advice['suggested_delay_ms']:.1f} ms（训练摘要 {advice['training_digest'][:12]}…）",
    ]
    for step in obs:
        basis.append(
            f"{step['phase']} 实测 {step['measured_db']:.1f} dB / "
            f"{step['measured_delay_ms']:.0f} ms，插口 {step.get('socket_ref') or '未标注'}，"
            f"凭证 {step['artifact_ref']}，记录人 {step['recorded_by']}"
        )
    if receipt is not None:
        basis.append(
            f"已签出换麦回执 {receipt['certificate_ref']}（{receipt['signed_by']} 于 "
            f"{receipt['signed_at'].isoformat()} 签认，{len(receipt['tested_steps'])} 个冻结步骤）"
        )
    if not new_restore:
        basis.append(f"余下依据缺口：尚无新插口 {new_ref} 的 restore 复声量读")

    final = review["decision"] if review is not None else computed
    return {
        "handover_code": h["code"],
        "from_code": h["from_code"],
        "to_code": h["to_code"],
        "program": {
            "allocation_code": to_code["code"],
            "broadcast_code": to_code["broadcast_code"],
            "channel_code": to_code["channel_code"],
            "performer_out": from_code["performer_ref"],
            "performer_in": to_code["performer_ref"],
            "starts_at": to_code["starts_at"],
            "ends_at": to_code["ends_at"],
        },
        "used_socket_ref": used_socket,
        "current_socket_ref": channel_row["socket_ref"],
        "original_advice": advice,
        "observations": obs,
        "receipt": receipt,
        "review": review,
        "computed_classification": computed,
        "classification": final,
        "advice_within_new_quota": advice_fits,
        "new_socket_evidence": new_evidence,
        "old_socket_evidence": old_evidence,
        "other_socket_evidence": other_evidence,
        "late_old_socket_records": late_old,
        "warnings": warnings,
        "remaining_basis": basis,
        "basis": basis,
    }


def impact_report(conn, order_code):
    order = get_replacement(conn, order_code)
    channel_row = channel(conn, order["broadcast_code"], order["channel_code"])
    handover_rows = conn.execute(
        "SELECT h.* FROM handovers h "
        "JOIN input_allocations a ON a.code = h.to_code "
        "WHERE a.broadcast_code=%s AND a.channel_code=%s ORDER BY h.code",
        (order["broadcast_code"], order["channel_code"]),
    ).fetchall()
    items = [_assess(conn, h, channel_row, order) for h in handover_rows]
    summary = {key: 0 for key in DECISIONS + ("new_socket_receipt",)}
    for item in items:
        summary[item["computed_classification"]] = summary.get(item["computed_classification"], 0) + 1
    return {
        "order": order,
        "channel": channel_row,
        "old_socket": socket_row(conn, order["old_socket_ref"]),
        "new_socket": socket_row(conn, order["new_socket_ref"]),
        "summary": summary,
        "items": items,
    }


def handover_trace(conn, code):
    h = handover(conn, code)
    to_code = allocation(conn, h["to_code"])
    channel_row = channel(conn, to_code["broadcast_code"], to_code["channel_code"])
    order = latest_order_for_channel(
        conn, to_code["broadcast_code"], to_code["channel_code"]
    )
    item = _assess(conn, h, channel_row, order)
    return {"handover": h, "channel": channel_row, "replacement": order, "trace": item}
