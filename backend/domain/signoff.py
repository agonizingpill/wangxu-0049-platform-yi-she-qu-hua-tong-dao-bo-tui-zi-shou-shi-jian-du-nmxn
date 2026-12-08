"""Freeze physical mixer evidence after a separate supervisor reviews all steps."""
from datetime import datetime
from pydantic import BaseModel
from psycopg.types.json import Jsonb
from core.errors import DomainError
from domain.channel_book import Ref
from domain.handovers import changing
from domain.steps import observations


class SignInput(BaseModel):
    certificate_ref:Ref


def _json_safe_steps(steps):
    # 回执快照必须是纯 JSON：把时间戳转成 ISO 字符串，插口归属等字段原样冻结。
    safe = []
    for step in steps:
        safe.append({
            key: (value.isoformat() if isinstance(value, datetime) else value)
            for key, value in step.items()
        })
    return safe


def receipt(conn,code):
    row=conn.execute("SELECT * FROM ready_handovers WHERE handover_code=%s",(code,)).fetchone()
    if not row:
        raise DomainError(404,"No signed handover certificate")
    return row


def sign(conn,code,form,actor):
    changing(conn,code)
    actual=observations(conn,code)
    if len(actual)!=3:
        raise DomainError(409,"All three physical handover observations are required")
    if any(step["recorded_by"]==actor for step in actual):
        raise DomainError(409,"The supervisor must be separate from the step witnesses")
    return conn.execute("INSERT INTO ready_handovers(handover_code,certificate_ref,tested_steps,signed_by) "
                        "VALUES (%s,%s,%s,%s) RETURNING *",
                        (code,form.certificate_ref,Jsonb(_json_safe_steps(actual)),actor)).fetchone()
