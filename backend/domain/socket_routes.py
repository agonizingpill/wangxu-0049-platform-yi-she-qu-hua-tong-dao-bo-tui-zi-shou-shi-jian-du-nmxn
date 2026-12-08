"""HTTP surface for physical socket replacement orders and traceability."""
from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field

from core.access import allow
from core.db import transaction
from domain.sockets import (
    ReviewInput,
    SocketRegisterInput,
    SocketReplacementInput,
    create_replacement,
    get_replacement,
    get_socket,
    handover_trace,
    impact_report,
    list_replacements,
    list_sockets,
    record_review,
    register_socket,
)
from domain.steps import Observation, Phase, record
from domain.channel_book import Ref

router = APIRouter(tags=["Socket replacement"])

# 同一资源的多组路径别名：代码库旧称 socket，任务叙述称插口/jack。
ORDER_PREFIXES = ("/socket-replacements", "/jack-replacements", "/socket-swaps")


@router.post("/broadcasts/{code}/sockets", status_code=201)
def register(code: str, body: SocketRegisterInput, _actor=Depends(allow("admin"))):
    with transaction() as conn:
        return register_socket(conn, code, body)


@router.get("/broadcasts/{code}/sockets")
def inventory(code: str, _actor=Depends(allow())):
    with transaction() as conn:
        return {"broadcast_code": code, "sockets": list_sockets(conn, code)}


@router.get("/broadcasts/{code}/sockets/{socket_ref}")
def detail(code: str, socket_ref: str, _actor=Depends(allow())):
    with transaction() as conn:
        return get_socket(conn, code, socket_ref)


@router.post(
    "/broadcasts/{code}/channels/{channel}/socket-replacements",
    status_code=201,
)
@router.post(
    "/broadcasts/{code}/channels/{channel}/jack-replacements",
    status_code=201,
)
@router.post(
    "/broadcasts/{code}/channels/{channel}/socket-swaps",
    status_code=201,
)
def replace_socket(
    code: str,
    channel: str,
    body: SocketReplacementInput,
    response: Response,
    actor=Depends(allow("operator", "admin")),
):
    with transaction() as conn:
        payload = create_replacement(conn, code, channel, body, actor["username"])
    if payload.get("replayed"):
        # 同一更换单重试：返回原单（200），不重复建交接、不重复占节目时段。
        response.status_code = 200
    return payload


@router.get("/broadcasts/{code}/socket-replacements")
@router.get("/broadcasts/{code}/jack-replacements")
def orders_for_broadcast(
    code: str, channel: str | None = None, _actor=Depends(allow())
):
    with transaction() as conn:
        return {"broadcast_code": code, "orders": list_replacements(conn, code, channel)}


@router.get("/handovers/{code}/trace")
def handover_trace_route(code: str, _actor=Depends(allow())):
    with transaction() as conn:
        return handover_trace(conn, code)


class RetestInput(BaseModel):
    """New-socket supplementary joint-test reading attached to an original handover."""

    handover_code: Ref
    phase: Phase
    source_ref: Ref
    measured_db: float = Field(ge=-120, le=25)
    measured_delay_ms: float = Field(ge=0, le=2000)
    artifact_ref: Ref
    socket_ref: Ref | None = None


def _order(order_code: str, _actor=Depends(allow())):
    with transaction() as conn:
        return get_replacement(conn, order_code)


def _impact(order_code: str, _actor=Depends(allow())):
    with transaction() as conn:
        return impact_report(conn, order_code)


def _trace(order_code: str, _actor=Depends(allow())):
    with transaction() as conn:
        report = impact_report(conn, order_code)
    return {
        "order": report["order"],
        "channel": report["channel"],
        "summary": report["summary"],
        "trace": report["items"],
    }


def _review(order_code: str, body: ReviewInput, actor=Depends(allow("operator", "admin"))):
    with transaction() as conn:
        return record_review(conn, order_code, body.handover_code, body, actor["username"])


def _retest(order_code: str, body: RetestInput, actor=Depends(allow("operator", "admin"))):
    with transaction() as conn:
        order = get_replacement(conn, order_code)
        observation = Observation(
            phase=body.phase,
            source_ref=body.source_ref,
            measured_db=body.measured_db,
            measured_delay_ms=body.measured_delay_ms,
            artifact_ref=body.artifact_ref,
            socket_ref=body.socket_ref,
        )
        return record(
            conn,
            body.handover_code,
            observation,
            actor["username"],
            expected_socket=order["new_socket_ref"],
        )


for _prefix in ORDER_PREFIXES:
    router.add_api_route(
        f"{_prefix}/{{order_code}}", _order, methods=["GET"], tags=["Socket replacement"]
    )
    router.add_api_route(
        f"{_prefix}/{{order_code}}/impact",
        _impact,
        methods=["GET"],
        tags=["Socket replacement"],
    )
    router.add_api_route(
        f"{_prefix}/{{order_code}}/trace",
        _trace,
        methods=["GET"],
        tags=["Socket replacement"],
    )
    router.add_api_route(
        f"{_prefix}/{{order_code}}/reviews",
        _review,
        methods=["POST"],
        status_code=201,
        tags=["Socket replacement"],
    )
    router.add_api_route(
        f"{_prefix}/{{order_code}}/retests",
        _retest,
        methods=["POST"],
        status_code=201,
        tags=["Socket replacement"],
    )
